import datetime
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse

from apps.accounts.tests.factories import make_employee, make_entity, make_team, make_user, next_weekday, seed
from apps.contracts.models import Contract  # noqa: F401
from apps.core import approvals, services
from apps.core.models import ApprovalDecision, ApprovalFlow, ApprovalRequest, ApprovalStep
from apps.leaves import services as leave_services
from apps.leaves.models import LeaveRequest, LeaveType, RequestStatus


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.t = make_team()
        leave_services.adjust_balance(cls.t.rrh, cls.t.emp, Decimal("20"), "Solde d'ouverture")

    def submit(self, **kw):
        start = next_weekday(21)
        return leave_services.request_leave(
            self.t.emp_user, self.t.emp, LeaveType.objects.get(code="annual"), start, start + datetime.timedelta(days=2), **kw,
        )


class DefaultFlowTests(TestCase):
    def test_default_flows_are_seeded_from_the_hr_manual(self):
        keys = set(ApprovalFlow.objects.values_list("key", flat=True))
        self.assertEqual(keys, {"leaves.standard", "leaves.unpaid", "leaves.permission", "loans.loan", "loans.advance"})
        loan = ApprovalFlow.objects.get(key="loans.loan")
        self.assertEqual([s.role_codes for s in loan.steps.order_by("position")], [["RRH"], ["RCF"], ["DG"]])
        self.assertEqual(ApprovalFlow.objects.get(key="leaves.standard").steps.count(), 3)


class EngineTests(Base):
    def test_full_approval_in_order_and_callbacks(self):
        leave = self.submit()
        req = leave.approval
        self.assertEqual((req.status, req.current_position), ("pending", 1))
        # seule l'étape courante est décidable, et uniquement par ses approbateurs
        self.assertTrue(approvals.can_decide(self.t.rrh, req))
        self.assertFalse(approvals.can_decide(self.t.mgr, req))
        self.assertFalse(approvals.can_decide(self.t.re, req))
        approvals.decide(self.t.rrh, req, "approved")
        req.refresh_from_db()
        self.assertEqual(req.current_position, 2)
        self.assertTrue(approvals.can_decide(self.t.mgr, req))  # responsable direct / RO d'équipe
        approvals.decide(self.t.mgr, req, "approved", "Vu")
        approvals.decide(self.t.re, req, "approved")
        req.refresh_from_db()
        leave.refresh_from_db()
        self.assertEqual((req.status, leave.status), ("approved", "approved"))
        self.assertEqual(list(req.decisions.values_list("decision", flat=True)), ["approved"] * 3)

    def test_requester_and_employee_never_approve_their_own_request(self):
        leave = self.submit()
        self.assertFalse(approvals.can_decide(self.t.emp_user, leave.approval))
        with self.assertRaises(PermissionDenied):
            approvals.decide(self.t.emp_user, leave.approval, "approved")
        # un RRH qui dépose la demande n'approuve pas non plus sa propre saisie
        start = next_weekday(40)
        on_behalf = leave_services.request_leave(self.t.rrh, self.t.emp, LeaveType.objects.get(code="annual"), start, start)
        self.assertFalse(approvals.can_decide(self.t.rrh, on_behalf.approval))

    def test_refusal_requires_comment_and_closes_the_request(self):
        leave = self.submit()
        with self.assertRaises(ValidationError):
            approvals.decide(self.t.rrh, leave.approval, "refused", "  ")
        approvals.decide(self.t.rrh, leave.approval, "refused", "Période de clôture")
        leave.refresh_from_db()
        self.assertEqual(leave.status, RequestStatus.REFUSED)
        self.assertEqual(leave.approval.status, "refused")
        with self.assertRaises(PermissionDenied):
            approvals.decide(self.t.mgr, leave.approval, "approved")  # demande close

    def test_invalid_decision_and_double_decision(self):
        leave = self.submit()
        with self.assertRaises(ValidationError):
            approvals.decide(self.t.rrh, leave.approval, "maybe")
        approvals.decide(self.t.rrh, leave.approval, "approved")
        leave.approval.refresh_from_db()
        self.assertFalse(approvals.can_decide(self.t.rrh, leave.approval))  # étape 2 : le RRH n'y est pas habilité

    def test_wrong_scope_cannot_decide(self):
        other_entity = make_entity("other", "Autre entité")
        stranger = make_user("re2@team.test", [("RE", "entity", other_entity)])
        leave = self.submit()
        approvals.decide(self.t.rrh, leave.approval, "approved")
        approvals.decide(self.t.mgr, leave.approval, "approved")
        leave.approval.refresh_from_db()
        self.assertFalse(approvals.can_decide(stranger, leave.approval))
        self.assertTrue(approvals.can_decide(self.t.dg, leave.approval))  # DG : étape « Associé » (global)

    def test_step_without_approver_is_skipped_and_traced(self):
        team = make_team(make_entity("solo", "Sans responsable"), tag="solo")
        team.emp.manager = None
        team.emp.save()
        # on retire le responsable hiérarchique ET les RO : l'étape « avis du responsable » n'a plus d'approbateur
        from apps.accounts.models import UserRole

        UserRole.objects.filter(role__code="RO").update(archived_at="2020-01-01T00:00:00Z")
        leave_services.adjust_balance(team.rrh, team.emp, Decimal("10"), "ouverture")
        start = next_weekday(30)
        leave = leave_services.request_leave(team.emp_user, team.emp, LeaveType.objects.get(code="annual"), start, start)
        req = leave.approval
        approvals.decide(team.rrh, req, "approved")
        req.refresh_from_db()
        self.assertEqual(req.current_position, 3)  # l'étape 2 a été ignorée
        self.assertTrue(req.decisions.filter(decision="skipped", step_position=2).exists())

    def test_missing_approver_on_last_step_blocks_submission(self):
        team = make_team(make_entity("noassoc", "Sans associé"), tag="noassoc")
        from apps.accounts.models import UserRole

        UserRole.objects.filter(role__code__in=["RE", "DG"]).update(archived_at="2020-01-01T00:00:00Z")
        leave_services.adjust_balance(team.rrh, team.emp, Decimal("10"), "ouverture")
        start = next_weekday(30)
        with self.assertRaises(ValidationError) as ctx:
            leave_services.request_leave(team.emp_user, team.emp, LeaveType.objects.get(code="annual"), start, start)
        self.assertIn("Aucun approbateur", str(ctx.exception))
        self.assertEqual(LeaveRequest.objects.filter(employee=team.emp).count(), 0)  # rien d'enregistré (transaction)

    def test_cancel_and_pending_for(self):
        leave = self.submit()
        self.assertEqual([r.pk for r in approvals.pending_for(self.t.rrh)], [leave.approval.pk])
        self.assertEqual(approvals.pending_for(self.t.re), [])  # pas encore son étape
        approvals.cancel(self.t.emp_user, leave.approval, "Changement de plan")
        leave.refresh_from_db()
        self.assertEqual(leave.status, RequestStatus.CANCELLED)
        self.assertEqual(approvals.pending_for(self.t.rrh), [])
        with self.assertRaises(ValidationError):
            approvals.cancel(self.t.emp_user, leave.approval)


class FlowConfigTests(Base):
    def test_update_step_rules(self):
        sa = make_user("sa@team.test", [("SA", "global", None)])
        step = ApprovalFlow.objects.get(key="leaves.standard").steps.get(position=3)
        with self.assertRaises(PermissionDenied):
            services.update_approval_step(self.t.rrh, step, role_codes=["DG"], include_direct_manager=False, is_active=True)
        with self.assertRaises(ValidationError):
            services.update_approval_step(sa, step, role_codes=["ZZZ"], include_direct_manager=False, is_active=True)
        with self.assertRaises(ValidationError):
            services.update_approval_step(sa, step, role_codes=[], include_direct_manager=False, is_active=True)
        services.update_approval_step(sa, step, role_codes=["DG"], include_direct_manager=False, is_active=True)
        step.refresh_from_db()
        self.assertEqual(step.role_codes, ["DG"])

    def test_cannot_deactivate_the_last_active_step(self):
        sa = make_user("sa@team.test", [("SA", "global", None)])
        flow = ApprovalFlow.objects.get(key="loans.advance")
        first, second = list(flow.steps.order_by("position"))
        services.update_approval_step(sa, first, role_codes=first.role_codes, include_direct_manager=False, is_active=False)
        with self.assertRaises(ValidationError):
            services.update_approval_step(sa, second, role_codes=second.role_codes, include_direct_manager=False, is_active=False)

    def test_a_reconfigured_flow_is_used_by_new_requests(self):
        sa = make_user("sa@team.test", [("SA", "global", None)])
        step = ApprovalFlow.objects.get(key="leaves.standard").steps.get(position=3)
        services.update_approval_step(sa, step, role_codes=["DG"], include_direct_manager=False, is_active=True)
        leave = self.submit()
        approvals.decide(self.t.rrh, leave.approval, "approved")
        approvals.decide(self.t.mgr, leave.approval, "approved")
        leave.approval.refresh_from_db()
        self.assertFalse(approvals.can_decide(self.t.re, leave.approval))  # RE n'est plus habilité à l'étape 3
        self.assertTrue(approvals.can_decide(self.t.dg, leave.approval))


class ApprovalViewTests(Base):
    def test_pending_page_and_decision_endpoint(self):
        leave = self.submit()
        self.client.force_login(self.t.rrh)
        page = self.client.get(reverse("core:approvals"))
        self.assertContains(page, "AGENT")
        r = self.client.post(reverse("core:approval_decide", args=[leave.approval.pk]), {"decision": "approved", "next": "/conges/"})
        self.assertRedirects(r, "/conges/", fetch_redirect_response=False)
        leave.approval.refresh_from_db()
        self.assertEqual(leave.approval.current_position, 2)

    def test_unauthorised_decision_is_forbidden_and_open_redirect_is_ignored(self):
        leave = self.submit()
        self.client.force_login(self.t.emp_user)
        self.assertEqual(self.client.post(reverse("core:approval_decide", args=[leave.approval.pk]), {"decision": "approved"}).status_code, 403)
        self.client.force_login(self.t.rrh)
        r = self.client.post(reverse("core:approval_decide", args=[leave.approval.pk]), {"decision": "approved", "next": "https://evil.example/"})
        self.assertRedirects(r, reverse("core:approvals"), fetch_redirect_response=False)

    def test_flow_admin_page_permissions(self):
        sa = make_user("sa2@team.test", [("SA", "global", None)])
        self.client.force_login(self.t.rrh)
        self.assertEqual(self.client.get(reverse("core:approval_flows")).status_code, 403)
        self.client.force_login(sa)
        self.assertContains(self.client.get(reverse("core:approval_flows")), "Prêt au personnel")
        step = ApprovalFlow.objects.get(key="leaves.standard").steps.get(position=1)
        self.client.post(reverse("core:approval_step_update", args=[step.pk]), {"roles": ["RRH"], "active": "on"})
        step.refresh_from_db()
        self.assertEqual(step.role_codes, ["RRH"])
