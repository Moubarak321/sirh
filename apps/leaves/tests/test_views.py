import datetime
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from apps.accounts.tests.factories import (
    PDF_BYTES, last_weekday, make_employee, make_entity, make_team, make_user, next_weekday, seed, soon_weekday, temp_private_storage,
)
from apps.leaves import services
from apps.leaves.models import Absence, Holiday, LeavePolicy, LeaveRequest, LeaveType

TODAY = datetime.date.today()


class LeaveViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.t = make_team()
        services.adjust_balance(cls.t.rrh, cls.t.emp, Decimal("15"), "ouverture")
        cls.annual = LeaveType.objects.get(code="annual")
        cls.nobody = make_user("nobody@team.test")

    def form(self, start, end=None, **kw):
        data = {"employee": self.t.emp.pk, "leave_type": self.annual.pk, "start_date": start.isoformat(), "end_date": (end or start).isoformat()}
        data.update(kw)
        return data

    def test_access_control(self):
        self.assertEqual(self.client.get(reverse("leaves:request_list")).status_code, 302)
        self.client.force_login(self.nobody)
        for name in ("leaves:request_list", "leaves:request_create", "leaves:balances", "leaves:absence_list", "leaves:config"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403, name)

    def test_employee_creates_and_follows_a_request(self):
        start = next_weekday(21)
        self.client.force_login(self.t.emp_user)
        r = self.client.post(reverse("leaves:request_create"), self.form(start, start + datetime.timedelta(days=1), reason="Famille"))
        leave = LeaveRequest.objects.get()
        self.assertRedirects(r, reverse("leaves:request_detail", args=[leave.pk]))
        page = self.client.get(reverse("leaves:request_detail", args=[leave.pk]))
        self.assertContains(page, "Vérification du solde")
        self.assertEqual(page.context["can_decide"], False)  # l'employé ne valide pas sa propre demande
        self.assertEqual(page.context["can_cancel"], True)
        self.assertContains(self.client.get(reverse("leaves:request_list")), "AGENT")

    def test_form_limits_employee_choices_and_shows_rule_errors(self):
        self.client.force_login(self.t.emp_user)
        form = self.client.get(reverse("leaves:request_create")).context["form"]
        self.assertEqual(list(form.fields["employee"].queryset), [self.t.emp])  # soi-même uniquement
        r = self.client.post(reverse("leaves:request_create"), self.form(soon_weekday()))
        self.assertContains(r, "Préavis")
        self.assertEqual(LeaveRequest.objects.count(), 0)

    def test_list_is_scoped(self):
        other = make_employee(self.t.entity, "Voisin", "Paul")
        LeaveRequest.objects.create(employee=other, leave_type=self.annual, start_date=next_weekday(60), end_date=next_weekday(60), days=1)
        LeaveRequest.objects.create(employee=self.t.emp, leave_type=self.annual, start_date=next_weekday(30), end_date=next_weekday(30), days=1)
        self.client.force_login(self.t.emp_user)
        page = self.client.get(reverse("leaves:request_list"))
        self.assertContains(page, "AGENT")
        self.assertNotContains(page, "VOISIN")
        self.client.force_login(self.t.rrh)
        self.assertContains(self.client.get(reverse("leaves:request_list")), "VOISIN")
        # manager : voit son équipe seulement (via le périmètre « équipe »)
        self.client.force_login(self.t.mgr)
        page = self.client.get(reverse("leaves:request_list"))
        self.assertContains(page, "AGENT")

    def test_detail_denied_outside_scope(self):
        other_team = make_team(make_entity("other", "Autre"), tag="other")
        leave = LeaveRequest.objects.create(employee=other_team.emp, leave_type=self.annual, start_date=next_weekday(30), end_date=next_weekday(30), days=1)
        self.client.force_login(self.t.emp_user)
        self.assertEqual(self.client.get(reverse("leaves:request_detail", args=[leave.pk])).status_code, 403)

    def test_decision_buttons_follow_the_workflow(self):
        start = next_weekday(21)
        leave = services.request_leave(self.t.emp_user, self.t.emp, self.annual, start, start)
        self.client.force_login(self.t.rrh)
        page = self.client.get(reverse("leaves:request_detail", args=[leave.pk]))
        self.assertTrue(page.context["can_decide"])
        self.client.post(reverse("core:approval_decide", args=[leave.approval.pk]), {"decision": "approved", "next": leave.get_absolute_url()})
        self.assertFalse(self.client.get(reverse("leaves:request_detail", args=[leave.pk])).context["can_decide"])  # étape suivante : manager
        self.client.force_login(self.t.mgr)
        self.assertTrue(self.client.get(reverse("leaves:request_detail", args=[leave.pk])).context["can_decide"])

    def test_cancel_view(self):
        start = next_weekday(21)
        leave = services.request_leave(self.t.emp_user, self.t.emp, self.annual, start, start)
        self.client.force_login(self.t.emp_user)
        self.assertEqual(self.client.get(reverse("leaves:request_cancel", args=[leave.pk])).status_code, 405)
        self.client.post(reverse("leaves:request_cancel", args=[leave.pk]), {"reason": "Plus besoin"})
        leave.refresh_from_db()
        self.assertEqual(leave.status, "cancelled")

    def test_balances_pages_and_adjustment_permissions(self):
        self.client.force_login(self.t.emp_user)
        self.assertContains(self.client.get(reverse("leaves:balances")), "AGENT")
        page = self.client.get(reverse("leaves:balance_detail", args=[self.t.emp.pk]))
        self.assertFalse(page.context["can_adjust"])
        r = self.client.post(reverse("leaves:balance_adjust", args=[self.t.emp.pk]), {"days": "50", "reason": "je me crédite"})
        self.assertEqual(r.status_code, 403)
        self.client.force_login(self.t.rrh)
        self.client.post(reverse("leaves:balance_adjust", args=[self.t.emp.pk]), {"days": "-2", "reason": "Régularisation"})
        self.assertEqual(services.balance(self.t.emp), 13)

    def test_absences_are_recorded_by_hr_only(self):
        data = {"employee": self.t.emp.pk, "kind": "unjustified", "start_date": "2026-03-02", "end_date": "2026-03-02"}
        self.client.force_login(self.t.emp_user)
        self.assertEqual(self.client.post(reverse("leaves:absence_create"), data).status_code, 403)
        self.client.force_login(self.t.rrh)
        self.client.post(reverse("leaves:absence_create"), data)
        self.assertEqual(Absence.objects.get().pay_treatment, "unpaid")
        self.assertContains(self.client.get(reverse("leaves:absence_list")), "Non rémunérée")

    def test_configuration_is_reserved_to_global_hr(self):
        for user in (self.t.grh, self.t.re, self.t.dg, self.t.emp_user):
            self.client.force_login(user)
            r = self.client.post(reverse("leaves:holiday_add"), {"date": "2026-08-01", "label": "Fête"})
            self.assertEqual(r.status_code, 403, user.email)
        self.client.force_login(self.t.rrh)
        self.client.post(reverse("leaves:holiday_add"), {"date": "2026-08-01", "label": "Fête nationale"})
        self.assertEqual(Holiday.objects.get().label, "Fête nationale")
        self.assertContains(self.client.get(reverse("leaves:holidays"), {"year": "2026"}), "Fête nationale")
        self.client.post(reverse("leaves:holiday_remove", args=[Holiday.objects.get().pk]))
        self.assertEqual(Holiday.objects.count(), 0)

    def test_policy_and_accrual_pages(self):
        self.client.force_login(self.t.rrh)
        page = self.client.get(reverse("leaves:config"))
        self.assertContains(page, "Valider")
        policy = LeavePolicy.objects.get()
        self.client.post(reverse("leaves:policy_validate", args=[policy.pk]))
        policy.refresh_from_db()
        self.assertTrue(policy.is_validated)
        r = self.client.post(reverse("leaves:run_accrual"), {"month": "2026-03"}, follow=True)
        self.assertContains(r, "crédit")
        self.client.force_login(self.t.emp_user)
        self.assertContains(self.client.get(reverse("leaves:config")), "Acquisition des congés")  # lecture seule
        self.assertEqual(self.client.post(reverse("leaves:run_accrual"), {"month": "2026-03"}).status_code, 403)


class AttachmentViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.t = make_team()

    def setUp(self):
        ctx = temp_private_storage()
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        start = last_weekday()
        self.leave = services.request_leave(self.t.emp_user, self.t.emp, LeaveType.objects.get(code="deces_proche"), start, start)

    def test_upload_download_and_access(self):
        self.client.force_login(self.t.emp_user)
        self.client.post(reverse("leaves:attachment_upload", args=[self.leave.pk]), {"file": SimpleUploadedFile("acte.pdf", PDF_BYTES)})
        att = self.leave.attachments.get()
        r = self.client.get(reverse("leaves:attachment_download", args=[self.leave.pk, att.pk]))
        self.assertEqual(b"".join(r.streaming_content), PDF_BYTES)
        self.assertEqual(r["X-Content-Type-Options"], "nosniff")
        self.client.force_login(make_user("o@team.test", [("EMP", "self", None)]))
        self.assertEqual(self.client.get(reverse("leaves:attachment_download", args=[self.leave.pk, att.pk])).status_code, 403)
        r = self.client.post(reverse("leaves:attachment_upload", args=[self.leave.pk]), {"file": SimpleUploadedFile("x.pdf", b"MZ")})
        self.assertEqual(r.status_code, 403)
