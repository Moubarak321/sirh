import datetime
from decimal import Decimal
from unittest import mock

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase

from apps.accounts.tests.factories import make_contract, make_employee, make_entity, make_team, make_user, seed
from apps.contracts import services as contract_services
from apps.core import approvals
from apps.core import services as core_services
from apps.loans import eligibility, services
from apps.loans.models import InstallmentStatus, Loan, LoanCategory, LoanPolicy, LoanStatus

D = datetime.date
NOW = D(2026, 3, 20)  # vendredi : date figée pour des tests déterministes


def at_now(fn):
    return mock.patch("apps.loans.services._today", return_value=NOW)(fn)


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.t = make_team()
        cls.t.emp.hire_date = D(2024, 6, 1)
        cls.t.emp.save()
        cls.contract = make_contract(cls.t.emp, status="active", start=D(2025, 1, 1), salary=Decimal("300000"))
        cls.gp = make_user("gp@team.test", [("GP", "entity", cls.t.entity)])

    def policy(self, category):
        return LoanPolicy.objects.get(category=category)

    def checks(self, category="student", amount=Decimal("900000"), duration=12, deferral=0, **kw):
        kw.setdefault("today", NOW)
        return {c.code: c for c in eligibility.evaluate(self.t.emp, category, self.policy(category), Decimal(amount), duration, deferral, **kw)}

    def approve_loan(self, loan, net="400000"):
        approvals.decide(self.t.rrh, loan.approval, "approved", data={"net_salary_reference": net})
        approvals.decide(self.t.rcf, loan.approval, "approved")
        approvals.decide(self.t.dg, loan.approval, "approved")
        loan.refresh_from_db()
        return loan

    def grant(self, loan, **kw):
        kw.setdefault("signed_on", D(2026, 3, 22))
        kw.setdefault("disbursed_on", D(2026, 3, 25))
        kw.setdefault("disbursement_reference", "VIR-001")
        return services.grant_loan(self.t.rrh, loan, **kw)


class DefaultPoliciesTests(Base):
    def test_seeded_from_the_hr_manual_and_not_yet_validated(self):
        student, school, other, advance = (self.policy(c) for c in ("student", "school", "other", "advance"))
        self.assertEqual((student.min_seniority_months, school.min_seniority_months, other.min_seniority_months), (6, 12, 6))
        self.assertEqual((student.max_net_salary_months, other.max_net_salary_months), (Decimal("3"), Decimal("1")))
        self.assertEqual((student.annual_interest_pct, student.setup_fee, student.max_deferral_months, student.max_duration_months),
                         (Decimal("2"), Decimal("10000"), 3, 12))
        self.assertEqual(student.max_installment_pct_net, Decimal("25"))
        self.assertEqual((advance.max_base_salary_pct, advance.min_days_worked_in_month), (Decimal("50"), 15))
        self.assertFalse(any(p.is_validated for p in (student, school, other, advance)))


class EligibilityTests(Base):
    def test_eligible_employee_passes_static_checks(self):
        c = self.checks()
        self.assertFalse(eligibility.blocking(c.values()))
        self.assertEqual(c["max_amount"].status, "pending")  # net de référence à saisir par le RRH

    def test_intern_and_trial_period_are_excluded(self):
        self.contract.contract_type = "intern"
        self.contract.end_date = D(2026, 12, 31)
        self.contract.save()
        self.assertEqual(self.checks()["not_intern"].status, "fail")
        self.contract.contract_type = "cdd"
        self.contract.trial_end_date = D(2026, 4, 30)
        self.contract.save()
        self.assertEqual(self.checks()["not_trial"].status, "fail")

    def test_seniority_by_category(self):
        self.t.emp.hire_date = D(2025, 12, 1)  # ~3 mois
        self.t.emp.save()
        Mon = make_contract  # noqa: F841
        self.contract.start_date = D(2025, 12, 1)
        self.contract.save()
        self.assertEqual(self.checks("student")["seniority"].status, "fail")
        self.t.emp.hire_date = D(2025, 6, 1)  # ~9 mois : étudiant OK, scolaire (12) KO
        self.t.emp.save()
        self.contract.start_date = D(2025, 6, 1)
        self.contract.save()
        self.assertEqual(self.checks("student")["seniority"].status, "ok")
        self.assertEqual(self.checks("school")["seniority"].status, "fail")

    def test_remaining_contract_duration(self):
        self.contract.contract_type = "cdd"
        self.contract.end_date = D(2026, 6, 30)  # ~3 mois restants
        self.contract.save()
        self.assertEqual(self.checks()["remaining"].status, "fail")
        self.contract.end_date = D(2026, 12, 31)
        self.contract.save()
        self.assertEqual(self.checks()["remaining"].status, "ok")

    def test_prior_loan_rules(self):
        self.assertEqual(self.checks("school")["prior_running"].status, "ok")
        other_loan = Loan.objects.create(
            employee=self.t.emp, category="other", policy=self.policy("other"), requested_amount=100000, granted_amount=100000,
            duration_months=4, status=LoanStatus.SETTLED, requested_on=D(2024, 6, 1), disbursed_on=D(2024, 6, 10), number="PR-2024-0001",
        )
        self.assertEqual(self.checks("school")["prior_previous_year"].status, "ok")  # décaissé en 2024 : pas l'année précédente de 2026
        other_loan.disbursed_on = D(2025, 9, 1)
        other_loan.save()
        self.assertEqual(self.checks("school")["prior_previous_year"].status, "fail")  # prêt décaissé l'année précédente (2025)
        self.assertNotIn("prior_previous_year", self.checks("student"))  # prêt étudiant : seulement « aucun prêt en cours »
        other_loan.status = LoanStatus.ACTIVE
        other_loan.save()
        self.assertEqual(self.checks("student")["prior_running"].status, "fail")

    def test_duration_and_deferral_bounds(self):
        self.assertEqual(self.checks(duration=9, deferral=3)["duration"].status, "ok")
        self.assertEqual(self.checks(duration=10, deferral=3)["duration"].status, "fail")  # 13 mois au total
        self.assertEqual(self.checks(duration=6, deferral=4)["duration"].status, "fail")  # différé > 3 mois
        self.assertEqual(self.checks(duration=0)["duration"].status, "fail")

    def test_amount_and_installment_caps_use_the_net_reference(self):
        ok = self.checks(amount="1000000", net_reference=Decimal("400000"))
        self.assertEqual((ok["max_amount"].status, ok["installment"].status), ("ok", "ok"))
        too_much = self.checks(amount="1300000", net_reference=Decimal("400000"))  # > 3 mois de net
        self.assertEqual(too_much["max_amount"].status, "fail")
        heavy = self.checks(amount="1000000", duration=6, net_reference=Decimal("400000"))  # échéance ~168 k > 25 % de 400 k
        self.assertEqual(heavy["installment"].status, "fail")
        other = self.checks("other", amount="500000", net_reference=Decimal("400000"))  # plafond d'un mois de net
        self.assertEqual(other["max_amount"].status, "fail")

    def test_legal_garnishable_portion_caps_the_installment_when_configured(self):
        sa = make_user("sa@team.test", [("SA", "global", None)])
        self.assertEqual(self.checks(net_reference=Decimal("400000"))["cessible"].status, "info")  # non paramétrée : à vérifier
        core_services.set_parameter(sa, "loans.quotite_cessible_pct", "10")
        c = self.checks(amount="1000000", net_reference=Decimal("400000"))
        self.assertNotIn("cessible", c)
        self.assertEqual(c["installment"].status, "fail")  # 84 k > 10 % de 400 k

    def test_annual_envelope(self):
        sa = make_user("sa@team.test", [("SA", "global", None)])
        core_services.set_parameter(sa, "loans.annual_envelope", "1500000")
        other_emp = make_employee(self.t.entity, "Autre")
        Loan.objects.create(employee=other_emp, category="other", policy=self.policy("other"), requested_amount=900000, granted_amount=900000,
                            duration_months=6, status=LoanStatus.ACTIVE, requested_on=D(2026, 2, 1), number="PR-2026-0090")
        self.assertEqual(self.checks(amount="500000", net_reference=Decimal("400000"))["envelope"].status, "ok")
        self.assertEqual(self.checks(amount="700000", net_reference=Decimal("400000"))["envelope"].status, "fail")

    def test_advance_rules(self):
        c = self.checks("advance", amount="100000", duration=1, today=D(2026, 3, 20))
        self.assertEqual((c["days_worked"].status, c["max_amount"].status), ("ok", "ok"))  # base 300 000 → plafond 150 000
        self.assertEqual(self.checks("advance", amount="160000", duration=1, today=D(2026, 3, 20))["max_amount"].status, "fail")
        self.assertEqual(self.checks("advance", amount="100000", duration=1, today=D(2026, 3, 10))["days_worked"].status, "fail")


class RequestAndApprovalFlowTests(Base):
    @at_now
    def request(self, _mock=None, amount="900000", category="student", **kw):
        return services.request_loan(self.t.emp_user, self.t.emp, category, Decimal(amount), duration_months=12, **kw)

    def test_request_creates_numbered_loan_with_snapshot_and_circuit(self):
        loan = self.request()
        self.assertEqual((loan.number, loan.status), ("PR-2026-0001", "requested"))
        self.assertEqual((loan.annual_rate_pct, loan.setup_fee), (Decimal("2"), Decimal("10000")))
        self.assertEqual([s.label[:12] for s in loan.approval.flow.steps.order_by("position")], ["Vérification", "Capacité de ", "Décision de "])
        self.assertEqual(loan.approval.flow.key, "loans.loan")

    @at_now
    def test_ineligible_request_is_refused_with_reasons(self, _m):
        self.contract.contract_type = "intern"
        self.contract.end_date = D(2026, 12, 31)
        self.contract.save()
        with self.assertRaises(ValidationError) as ctx:
            services.request_loan(self.t.emp_user, self.t.emp, "student", Decimal("500000"), duration_months=12)
        self.assertIn("Hors stage", str(ctx.exception))
        self.assertEqual(Loan.objects.count(), 0)

    @at_now
    def test_permissions_on_request(self, _m):
        other = make_employee(self.t.entity, "Autre")
        with self.assertRaises(PermissionDenied):
            services.request_loan(self.t.emp_user, other, "other", Decimal("100000"), duration_months=3)  # pas pour un tiers
        with self.assertRaises(PermissionDenied):
            services.request_loan(self.t.re, self.t.emp, "other", Decimal("100000"), duration_months=3)  # RE : consultation/validation

    def test_first_step_requires_the_net_reference_and_checks_caps(self):
        loan = self.request()
        with self.assertRaises(ValidationError) as ctx:
            approvals.decide(self.t.rrh, loan.approval, "approved")
        self.assertIn("salaire de référence", str(ctx.exception))
        with self.assertRaises(ValidationError) as ctx:
            approvals.decide(self.t.rrh, loan.approval, "approved", data={"net_salary_reference": "200000"})  # plafond 600 k < 900 k
        self.assertIn("Approbation impossible", str(ctx.exception))
        with self.assertRaises(ValidationError):
            approvals.decide(self.t.rrh, loan.approval, "approved", data={"net_salary_reference": "abc"})
        self.assertEqual(loan.approval.decisions.count(), 0)  # aucune décision enregistrée sur échec
        approvals.decide(self.t.rrh, loan.approval, "approved", data={"net_salary_reference": "400 000"})
        loan.refresh_from_db()
        self.assertEqual(loan.net_salary_reference, Decimal("400000"))

    def test_circuit_order_and_final_approval(self):
        loan = self.request()
        self.assertEqual([approvals.can_decide(u, loan.approval) for u in (self.t.rrh, self.t.rcf, self.t.dg)], [True, False, False])
        approvals.decide(self.t.rrh, loan.approval, "approved", data={"net_salary_reference": "400000"})
        loan.approval.refresh_from_db()
        self.assertTrue(approvals.can_decide(self.t.rcf, loan.approval))
        approvals.decide(self.t.rcf, loan.approval, "approved")
        approvals.decide(self.t.dg, loan.approval, "approved")
        loan.refresh_from_db()
        self.assertEqual((loan.status, loan.granted_amount), (LoanStatus.APPROVED, Decimal("900000")))

    def test_refusal_closes_the_loan(self):
        loan = self.request()
        approvals.decide(self.t.rrh, loan.approval, "refused", "Dossier incomplet")
        loan.refresh_from_db()
        self.assertEqual(loan.status, LoanStatus.REJECTED)

    def test_borrower_cannot_approve_own_loan(self):
        loan = self.request()
        self.assertFalse(approvals.can_decide(self.t.emp_user, loan.approval))


class GrantAndRepaymentTests(Base):
    def approved_loan(self, amount="900000"):
        with mock.patch("apps.loans.services._today", return_value=NOW):
            loan = services.request_loan(self.t.emp_user, self.t.emp, "student", Decimal(amount), duration_months=12)
            return self.approve_loan(loan)

    def test_grant_builds_the_schedule_and_activates(self):
        loan = self.approved_loan()
        with self.assertRaises(PermissionDenied):
            services.grant_loan(self.gp, loan, signed_on=NOW, disbursed_on=NOW, disbursement_reference="X")  # GP : pas de validation
        with self.assertRaises(ValidationError):
            self.grant(loan, disbursement_reference=" ")
        loan = self.grant(loan)
        self.assertEqual((loan.status, loan.first_due_period), (LoanStatus.ACTIVE, D(2026, 4, 1)))  # versé le 25/03 → première retenue en avril
        rows = list(loan.installments.all())
        self.assertEqual((len(rows), rows[0].due_period, rows[-1].due_period), (12, D(2026, 4, 1), D(2027, 3, 1)))
        self.assertEqual(sum(r.principal for r in rows), Decimal("900000"))
        self.assertEqual(loan.net_disbursed, Decimal("890000"))  # frais de mise en place déduits
        with self.assertRaises(ValidationError):
            self.grant(loan)  # déjà décaissé

    def test_only_approved_loans_can_be_granted(self):
        with mock.patch("apps.loans.services._today", return_value=NOW):
            loan = services.request_loan(self.t.emp_user, self.t.emp, "student", Decimal("900000"), duration_months=12)
        with self.assertRaises(ValidationError):
            self.grant(loan)

    def test_deferral_shifts_the_first_deduction(self):
        with mock.patch("apps.loans.services._today", return_value=NOW):
            loan = services.request_loan(self.t.emp_user, self.t.emp, "student", Decimal("600000"), duration_months=9, deferral_months=3)
            loan = self.approve_loan(loan)
        loan = self.grant(loan, disbursed_on=D(2026, 3, 25))
        self.assertEqual(loan.first_due_period, D(2026, 7, 1))  # avril + 3 mois de différé

    def test_first_deduction_cannot_precede_the_end_of_deferral(self):
        with mock.patch("apps.loans.services._today", return_value=NOW):
            loan = services.request_loan(self.t.emp_user, self.t.emp, "student", Decimal("600000"), duration_months=9, deferral_months=3)
            loan = self.approve_loan(loan)
        with self.assertRaises(ValidationError):
            self.grant(loan, first_due_period=D(2026, 4, 1))

    def test_repayments_are_allocated_in_order_and_settle_the_loan(self):
        loan = self.grant(self.approved_loan())
        first = loan.installments.order_by("number").first()
        with self.assertRaises(PermissionDenied):
            services.record_repayment(self.t.emp_user, loan, Decimal("1000"), NOW)
        services.record_repayment(self.gp, loan, first.amount, D(2026, 4, 30), mode="payroll", period=first.due_period)
        first.refresh_from_db()
        self.assertEqual((first.status, first.paid_amount), (InstallmentStatus.PAID, first.amount))
        second = loan.installments.order_by("number")[1]
        services.record_repayment(self.gp, loan, Decimal("1000"), D(2026, 5, 5))  # remboursement partiel
        second.refresh_from_db()
        self.assertEqual((second.status, second.paid_amount), (InstallmentStatus.PLANNED, Decimal("1000")))
        due = services.remaining_due(loan)
        with self.assertRaises(ValidationError):
            services.record_repayment(self.gp, loan, due + 1, NOW)  # dépasse le reste dû
        services.record_repayment(self.t.rrh, loan, due, D(2026, 6, 1), mode="settlement")
        loan.refresh_from_db()
        self.assertEqual((loan.status, services.remaining_due(loan)), (LoanStatus.SETTLED, 0))
        with self.assertRaises(ValidationError):
            services.record_repayment(self.gp, loan, Decimal("1"), NOW)

    def test_balances(self):
        loan = self.grant(self.approved_loan())
        total = services.total_due(loan)
        self.assertGreater(total, Decimal("900000"))
        self.assertEqual(services.outstanding_principal(loan), Decimal("900000"))
        services.record_repayment(self.gp, loan, loan.installments.first().amount, NOW)
        self.assertEqual(services.remaining_due(loan), total - loan.installments.first().amount)
        self.assertLess(services.outstanding_principal(loan), Decimal("900000"))

    def test_payroll_interfaces(self):
        loan = self.grant(self.approved_loan())
        due = list(services.installments_due(loan.first_due_period))
        self.assertEqual([i.loan for i in due], [loan])
        self.assertEqual(list(services.installments_due(loan.first_due_period, entity_id=make_entity("zz", "Zz").pk)), [])
        outstanding = services.outstanding_for_employee(self.t.emp)
        self.assertEqual(len(outstanding), 1)
        self.assertEqual(outstanding[0][1], services.remaining_due(loan))

    def test_cancel_rules(self):
        with mock.patch("apps.loans.services._today", return_value=NOW):
            loan = services.request_loan(self.t.emp_user, self.t.emp, "student", Decimal("900000"), duration_months=12)
        other = make_user("o@team.test", [("EMP", "self", None)])
        with self.assertRaises(PermissionDenied):
            services.cancel_loan(other, loan)
        services.cancel_loan(self.t.emp_user, loan, "Plus besoin")  # le demandeur, avant approbation
        loan.refresh_from_db()
        self.assertEqual(loan.status, LoanStatus.CANCELLED)
        active = self.grant(self.approved_loan())
        with self.assertRaises(ValidationError):
            services.cancel_loan(self.t.rrh, active)  # décaissé : on solde, on n'annule pas


class AdvanceTests(Base):
    def advance(self, amount="100000", today=D(2026, 3, 20)):
        with mock.patch("apps.loans.services._today", return_value=today):
            return services.request_loan(self.t.emp_user, self.t.emp, "advance", Decimal(amount))

    def test_advance_flow_repaid_on_the_same_month_payroll(self):
        loan = self.advance()
        self.assertEqual((loan.number, loan.approval.flow.key, loan.duration_months), ("AC-2026-0001", "loans.advance", 1))
        approvals.decide(self.t.rrh, loan.approval, "approved")  # base de référence connue par le contrat : aucune saisie requise
        approvals.decide(self.t.dg, loan.approval, "approved")
        loan.refresh_from_db()
        self.assertEqual(loan.status, LoanStatus.APPROVED)
        loan = services.grant_loan(self.t.rrh, loan, signed_on=D(2026, 3, 20), disbursed_on=D(2026, 3, 20), disbursement_reference="VIR-AC1")
        inst = loan.installments.get()
        self.assertEqual((inst.due_period, inst.amount, inst.interest), (D(2026, 3, 1), Decimal("100000"), 0))

    def test_advance_conditions_block_the_request(self):
        with self.assertRaises(ValidationError) as ctx:
            self.advance("200000")  # > 50 % du salaire de base (300 000)
        self.assertIn("50", str(ctx.exception))
        with self.assertRaises(ValidationError) as ctx:
            self.advance("100000", today=D(2026, 3, 10))  # avant 15 jours de travail effectif
        self.assertIn("15", str(ctx.exception))


class PolicyAdminTests(Base):
    def test_edit_validate_and_version(self):
        policy = self.policy("other")
        with self.assertRaises(PermissionDenied):
            services.update_policy(self.t.grh, policy, max_duration_months=6)  # GRH n'a pas loans.validate
        services.update_policy(self.t.rrh, policy, max_duration_months=10)
        policy.refresh_from_db()
        self.assertEqual(policy.max_duration_months, 10)
        services.validate_policy(self.t.rrh, policy)
        with self.assertRaises(ValidationError):
            services.update_policy(self.t.rrh, policy, max_duration_months=8)  # figée une fois validée
        with self.assertRaises(ValidationError):
            services.validate_policy(self.t.dg, policy)
        new = services.new_policy_version(self.t.dg, policy, valid_from=D(2027, 1, 1))
        policy.refresh_from_db()
        self.assertEqual((policy.valid_to, new.valid_from, new.max_duration_months, new.is_validated), (D(2026, 12, 31), D(2027, 1, 1), 10, False))
        self.assertEqual(services.policy_for("other", D(2026, 6, 1)), policy)
        self.assertEqual(services.policy_for("other", D(2027, 6, 1)), new)
        with self.assertRaises(ValidationError):
            services.new_policy_version(self.t.rrh, new, valid_from=D(2026, 6, 1))
