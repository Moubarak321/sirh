import datetime
from decimal import Decimal
from unittest import mock

from django.test import TestCase
from django.urls import reverse

from apps.accounts.tests.factories import make_contract, make_employee, make_entity, make_team, make_user, seed
from apps.contracts.models import Contract
from apps.core import approvals
from apps.loans import services
from apps.loans.models import Loan, LoanPolicy, LoanStatus

D = datetime.date
NOW = D(2026, 3, 20)


class LoanViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.t = make_team()
        cls.t.emp.hire_date = D(2024, 6, 1)
        cls.t.emp.save()
        cls.contract = make_contract(cls.t.emp, status="active", start=D(2025, 1, 1), salary=Decimal("300000"))
        cls.gp = make_user("gp@team.test", [("GP", "entity", cls.t.entity)])
        cls.nobody = make_user("nobody@team.test")

    def new_loan(self, amount="600000", months=12):
        with mock.patch("apps.loans.services._today", return_value=NOW):
            return services.request_loan(self.t.emp_user, self.t.emp, "student", Decimal(amount), duration_months=months)

    def test_access_control(self):
        self.assertEqual(self.client.get(reverse("loans:list")).status_code, 302)
        self.client.force_login(self.nobody)
        for name in ("loans:list", "loans:request", "loans:policies"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403, name)

    def test_list_scope_and_filters(self):
        loan = self.new_loan()
        other_team = make_team(make_entity("o2", "Autre"), tag="o2")
        make_contract(other_team.emp, status="active", start=D(2025, 1, 1), salary=Decimal("300000"))
        with mock.patch("apps.loans.services._today", return_value=NOW):
            other_team.emp.hire_date = D(2024, 6, 1)
            other_team.emp.save()
            services.request_loan(other_team.emp_user, other_team.emp, "other", Decimal("100000"), duration_months=3)
        self.client.force_login(self.t.emp_user)
        page = self.client.get(reverse("loans:list"))
        self.assertContains(page, loan.number)
        self.assertNotContains(page, "o2")  # prêt d'un autre employé masqué
        self.assertEqual(len(page.context["object_list"]), 1)
        self.client.force_login(self.t.rrh)
        self.assertEqual(len(self.client.get(reverse("loans:list")).context["object_list"]), 2)
        self.assertEqual(len(self.client.get(reverse("loans:list"), {"category": "other"}).context["object_list"]), 1)

    def test_request_form_and_rule_errors(self):
        self.client.force_login(self.t.emp_user)
        page = self.client.get(reverse("loans:request"))
        self.assertEqual(list(page.context["form"].fields["employee"].queryset), [self.t.emp])
        self.assertContains(page, "Conditions en vigueur")
        # un prêt non éligible affiche les motifs dans le formulaire (contrat de stage)
        Contract.objects.filter(pk=self.contract.pk).update(contract_type="intern", end_date=D(2026, 12, 31))
        with mock.patch("apps.loans.services._today", return_value=NOW):
            r = self.client.post(reverse("loans:request"), {"employee": self.t.emp.pk, "category": "student", "amount": "500000", "duration_months": 12, "deferral_months": 0})
        self.assertContains(r, "Hors stage")
        self.assertEqual(Loan.objects.count(), 0)

    def test_request_and_detail_page(self):
        with mock.patch("apps.loans.services._today", return_value=NOW):
            self.client.force_login(self.t.emp_user)
            r = self.client.post(reverse("loans:request"), {"employee": self.t.emp.pk, "category": "student", "amount": "600000", "duration_months": 12, "deferral_months": 0, "purpose": "Scolarité"})
            loan = Loan.objects.get()
            self.assertRedirects(r, reverse("loans:detail", args=[loan.pk]))
            page = self.client.get(reverse("loans:detail", args=[loan.pk]))
        self.assertContains(page, "Échéancier prévisionnel")
        self.assertContains(page, "Contrôles d'éligibilité")
        self.assertFalse(page.context["can_decide"])
        self.assertTrue(page.context["can_cancel"])

    def test_detail_denied_outside_scope(self):
        loan = self.new_loan()
        other_team = make_team(make_entity("o3", "Autre"), tag="o3")
        self.client.force_login(other_team.emp_user)
        self.assertEqual(self.client.get(reverse("loans:detail", args=[loan.pk])).status_code, 403)

    def test_full_flow_through_the_views(self):
        loan = self.new_loan()
        self.client.force_login(self.t.rrh)
        with mock.patch("apps.loans.services._today", return_value=NOW):
            page = self.client.get(reverse("loans:detail", args=[loan.pk]))
            self.assertTrue(page.context["first_step"])
            self.assertContains(page, "Salaire net de référence")
            # sans référence : refus de l'approbation, avec message
            r = self.client.post(reverse("core:approval_decide", args=[loan.approval.pk]), {"decision": "approved", "next": loan.get_absolute_url()}, follow=True)
            self.assertContains(r, "salaire de référence")
            self.client.post(reverse("core:approval_decide", args=[loan.approval.pk]), {"decision": "approved", "net_salary_reference": "400000", "next": loan.get_absolute_url()})
            self.client.force_login(self.t.rcf)
            self.client.post(reverse("core:approval_decide", args=[loan.approval.pk]), {"decision": "approved"})
            self.client.force_login(self.t.dg)
            self.client.post(reverse("core:approval_decide", args=[loan.approval.pk]), {"decision": "approved"})
        loan.refresh_from_db()
        self.assertEqual(loan.status, LoanStatus.APPROVED)
        # décaissement : réservé aux profils habilités
        data = {"signed_on": "2026-03-22", "disbursed_on": "2026-03-25", "disbursement_reference": "VIR-77"}
        self.client.force_login(self.gp)
        self.assertEqual(self.client.post(reverse("loans:grant", args=[loan.pk]), data).status_code, 403)
        self.client.force_login(self.t.rrh)
        self.client.post(reverse("loans:grant", args=[loan.pk]), data)
        loan.refresh_from_db()
        self.assertEqual(loan.status, LoanStatus.ACTIVE)
        page = self.client.get(reverse("loans:detail", args=[loan.pk]))
        self.assertContains(page, "Reste dû")
        # remboursement par le gestionnaire de paie
        self.client.force_login(self.gp)
        amount = loan.installments.first().amount
        self.client.post(reverse("loans:repay", args=[loan.pk]), {"amount": str(int(amount)), "date": "2026-04-30", "mode": "payroll"})
        self.assertEqual(loan.repayments.count(), 1)
        self.assertEqual(self.client.post(reverse("loans:repay", args=[loan.pk]), {"amount": "1", "date": "2026-04-30", "mode": "direct"}).status_code, 302)

    def test_cancel_view(self):
        loan = self.new_loan()
        self.client.force_login(self.t.emp_user)
        self.assertEqual(self.client.get(reverse("loans:cancel", args=[loan.pk])).status_code, 405)
        self.client.post(reverse("loans:cancel", args=[loan.pk]), {"reason": "Renoncement"})
        loan.refresh_from_db()
        self.assertEqual((loan.status, loan.cancel_reason), (LoanStatus.CANCELLED, "Renoncement"))

    def test_policy_page_permissions_and_edit(self):
        policy = LoanPolicy.objects.get(category="other")
        self.client.force_login(self.t.emp_user)
        self.assertEqual(self.client.get(reverse("loans:policies")).status_code, 200)  # consultation
        self.assertEqual(self.client.post(reverse("loans:policy_update", args=[policy.pk]), {"action": "validate"}).status_code, 403)
        self.client.force_login(self.t.rrh)
        page = self.client.get(reverse("loans:policies"))
        self.assertContains(page, "Valider cette politique")
        self.client.post(reverse("loans:policy_update", args=[policy.pk]), {"action": "validate"})
        policy.refresh_from_db()
        self.assertTrue(policy.is_validated)
        r = self.client.post(reverse("loans:policy_update", args=[policy.pk]), {"action": "new_version"}, follow=True)
        self.assertContains(r, "Nouvelle version")
        self.assertEqual(LoanPolicy.objects.filter(category="other").count(), 2)


class CrossModuleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.t = make_team()
        cls.t.emp.hire_date = D(2024, 6, 1)
        cls.t.emp.save()
        cls.contract = make_contract(cls.t.emp, status="active", start=D(2025, 1, 1), salary=Decimal("300000"))

    def test_ending_a_contract_warns_about_outstanding_loans(self):
        with mock.patch("apps.loans.services._today", return_value=NOW):
            loan = services.request_loan(self.t.emp_user, self.t.emp, "student", Decimal("600000"), duration_months=12)
            for user, data in ((self.t.rrh, {"net_salary_reference": "400000"}), (self.t.rcf, None), (self.t.dg, None)):
                approvals.decide(user, loan.approval, "approved", data=data or {})
                loan.approval.refresh_from_db()
        loan.refresh_from_db()
        services.grant_loan(self.t.rrh, loan, signed_on=NOW, disbursed_on=NOW, disbursement_reference="V1")
        self.client.force_login(self.t.rrh)
        r = self.client.post(reverse("contracts:end", args=[self.contract.pk]), {"ended_on": "2026-04-30", "reason": "Démission"}, follow=True)
        self.assertContains(r, loan.number)
        self.assertContains(r, "exigibles")

    def test_dashboard_counts_pending_approvals_for_the_approver(self):
        with mock.patch("apps.loans.services._today", return_value=NOW):
            services.request_loan(self.t.emp_user, self.t.emp, "student", Decimal("600000"), duration_months=12)
        self.client.force_login(self.t.rrh)
        self.assertEqual(self.client.get(reverse("core:dashboard")).context["pending_approvals"], 1)
        self.client.force_login(self.t.rcf)
        self.assertEqual(self.client.get(reverse("core:dashboard")).context["pending_approvals"], 0)  # pas encore son étape
        self.client.force_login(self.t.rrh)
        self.assertContains(self.client.get(reverse("core:approvals")), "Prêt au personnel")
