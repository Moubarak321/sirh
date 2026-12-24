import datetime
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.accounts.tests.factories import (
    PDF_BYTES, last_weekday, make_contract, make_employee, make_entity, make_team, make_user, next_weekday, seed, soon_weekday,
    temp_private_storage,
)
from apps.contracts import services as contract_services
from apps.core import approvals, params
from apps.core import services as core_services
from apps.leaves import services
from apps.leaves.models import (
    Absence, Holiday, LeaveLedgerEntry, LeavePolicy, LeaveRequest, LeaveType, LedgerKind, RequestStatus,
)

D = datetime.date
TODAY = datetime.date.today()


def lt(code):
    return LeaveType.objects.get(code=code)


class DayCountTests(TestCase):
    def test_modes_and_holidays_and_halves(self):
        mon, sat, sun, nxt = D(2026, 3, 2), D(2026, 3, 7), D(2026, 3, 8), D(2026, 3, 9)
        self.assertEqual(services.count_days(mon, sat, mode="ouvrables"), 6)
        self.assertEqual(services.count_days(mon, sat, mode="ouvres"), 5)
        self.assertEqual(services.count_days(mon, nxt, mode="ouvrables"), 7)  # le dimanche ne compte jamais
        self.assertEqual(services.count_days(sun, sun, mode="ouvrables"), 0)
        Holiday.objects.create(date=D(2026, 3, 4), label="Férié test")
        self.assertEqual(services.count_days(mon, sat, mode="ouvrables"), 5)
        self.assertEqual(services.count_days(mon, sat, mode="ouvres"), 4)
        # demi-journées
        self.assertEqual(services.count_days(mon, mon, start_half=True, mode="ouvres"), Decimal("0.5"))
        self.assertEqual(services.count_days(mon, D(2026, 3, 3), start_half=True, end_half=True, mode="ouvres"), 1)
        # un jour férié demi-journée ne retire rien
        self.assertEqual(services.count_days(D(2026, 3, 4), D(2026, 3, 5), start_half=True, mode="ouvres"), 1)

    def test_entity_specific_holiday(self):
        a, b = make_entity("a", "A"), make_entity("b", "B")
        Holiday.objects.create(date=D(2026, 3, 3), label="Fête de l'entité A", entity=a)
        self.assertEqual(services.count_days(D(2026, 3, 3), D(2026, 3, 3), entity_id=a.pk, mode="ouvres"), 0)
        self.assertEqual(services.count_days(D(2026, 3, 3), D(2026, 3, 3), entity_id=b.pk, mode="ouvres"), 1)

    def test_working_days_between_for_notice(self):
        self.assertEqual(services.working_days_between(D(2026, 3, 2), D(2026, 3, 9)), 5)  # lundi → lundi suivant


class RequestRulesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.t = make_team()
        services.adjust_balance(cls.t.rrh, cls.t.emp, Decimal("10"), "Solde d'ouverture")

    def req(self, code="annual", start=None, end=None, actor=None, **kw):
        start = start or next_weekday(21)
        end = end or start + datetime.timedelta(days=1)
        return services.request_leave(actor or self.t.emp_user, self.t.emp, lt(code), start, end, **kw)

    def test_annual_leave_submitted_with_approval_and_days(self):
        start = next_weekday(21)
        leave = self.req(start=start, end=start + datetime.timedelta(days=2))
        self.assertEqual((leave.status, leave.days), ("submitted", 3))
        self.assertEqual(leave.approval.flow.key, "leaves.standard")
        self.assertEqual(services.reserved(self.t.emp), 3)
        self.assertEqual(services.available(self.t.emp), 7)

    def test_notice_period_is_enforced_for_the_employee_but_not_for_hr(self):
        soon = soon_weekday()
        with self.assertRaises(ValidationError) as ctx:
            self.req(start=soon, end=soon)
        self.assertIn("Préavis", str(ctx.exception))
        leave = self.req(start=soon, end=soon, actor=self.t.rrh)  # saisie RH : pas de préavis
        self.assertEqual(leave.status, "submitted")

    def test_no_retroactive_annual_leave_but_exceptional_allowed(self):
        past = last_weekday(3)
        with self.assertRaises(ValidationError):
            self.req(start=past, end=past)
        leave = self.req(code="deces_proche", start=past, end=past)
        self.assertEqual(leave.proof_due_on, past + datetime.timedelta(days=8))
        self.assertEqual(leave.approval.flow.key, "leaves.standard")

    def test_exceptional_permission_is_capped_and_not_deducted(self):
        start = next_weekday(21)
        with self.assertRaises(ValidationError):
            self.req(code="mariage_proche", start=start, end=start + datetime.timedelta(days=3))  # max 1 jour
        leave = self.req(code="mariage", start=start, end=start + datetime.timedelta(days=2))
        self.assertEqual(leave.days, 3)
        self.assertEqual(services.reserved(self.t.emp), 0)  # non décompté du solde

    def test_insufficient_balance(self):
        start = next_weekday(21)
        with self.assertRaises(ValidationError) as ctx:
            self.req(start=start, end=start + datetime.timedelta(days=11))
        self.assertIn("Solde insuffisant", str(ctx.exception))

    def test_validation_errors(self):
        start = next_weekday(21)
        with self.assertRaises(ValidationError):
            self.req(start=start, end=start - datetime.timedelta(days=1))
        # le dimanche n'est jamais décompté
        sunday = start + datetime.timedelta(days=6)
        with self.assertRaises(ValidationError):
            self.req(start=sunday, end=sunday)

    def test_overlap_is_refused_by_the_database_and_the_service_layer(self):
        start = next_weekday(21)
        self.req(start=start, end=start + datetime.timedelta(days=1))
        with self.assertRaises((ValidationError, IntegrityError)):
            with transaction.atomic():
                self.req(start=start + datetime.timedelta(days=1), end=start + datetime.timedelta(days=2))

    def test_permission_courte_duree(self):
        start = next_weekday(10)
        with self.assertRaises(ValidationError):
            self.req(code="permission", start=start, end=start, hours=Decimal("1.5"), settlement="deduct")  # ≤ 2 h : pas de demande
        with self.assertRaises(ValidationError):
            self.req(code="permission", start=start, end=start, hours=Decimal("4"))  # imputation manquante
        with self.assertRaises(ValidationError):
            self.req(code="permission", start=start, end=start + datetime.timedelta(days=1), hours=Decimal("4"), settlement="deduct")
        leave = self.req(code="permission", start=start, end=start, hours=Decimal("4"), settlement="deduct")
        self.assertEqual(leave.days, Decimal("0.50"))
        self.assertEqual(leave.approval.flow.key, "leaves.permission")
        self.assertEqual(services.reserved(self.t.emp), Decimal("0.5"))  # imputée sur les congés

    def test_permissions_by_role(self):
        other = make_employee(self.t.entity, "Autre")
        start = next_weekday(21)
        with self.assertRaises(PermissionDenied):
            services.request_leave(self.t.emp_user, other, lt("annual"), start, start)  # pas pour un tiers
        with self.assertRaises(PermissionDenied):
            services.request_leave(self.t.re, self.t.emp, lt("annual"), start, start)  # lecture/validation seulement

    def test_exited_employee_cannot_request(self):
        self.t.emp.status = "exited"
        self.t.emp.exit_date = TODAY
        self.t.emp.save()
        with self.assertRaises(ValidationError):
            self.req(actor=self.t.rrh)  # la copie de test est isolée : les autres tests ne sont pas affectés


class ApprovalAndLedgerTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.t = make_team()
        services.adjust_balance(cls.t.rrh, cls.t.emp, Decimal("3"), "N-1", year=2025)
        services.adjust_balance(cls.t.rrh, cls.t.emp, Decimal("4"), "N", year=2026)

    def approve_all(self, leave):
        for who in (self.t.rrh, self.t.mgr, self.t.re):
            approvals.decide(who, leave.approval, "approved")
        leave.refresh_from_db()

    def test_consumption_is_fifo_by_acquisition_year(self):
        start = next_weekday(21)
        leave = services.request_leave(self.t.emp_user, self.t.emp, lt("annual"), start, start + datetime.timedelta(days=4))  # 5 jours
        self.approve_all(leave)
        self.assertEqual(leave.status, RequestStatus.APPROVED)
        self.assertEqual(services.balance_by_year(self.t.emp), {2025: Decimal("0"), 2026: Decimal("2")})
        uses = list(leave.ledger_entries.order_by("id").values_list("year", "delta"))
        self.assertEqual(uses, [(2025, Decimal("-3")), (2026, Decimal("-2"))])

    def test_cancel_before_approval_releases_reservation(self):
        start = next_weekday(21)
        leave = services.request_leave(self.t.emp_user, self.t.emp, lt("annual"), start, start + datetime.timedelta(days=1))
        self.assertEqual(services.available(self.t.emp), 5)
        services.cancel_leave(self.t.emp_user, leave, "Annulation")
        leave.refresh_from_db()
        self.assertEqual((leave.status, services.available(self.t.emp)), ("cancelled", 7))

    def test_cancel_after_approval_refunds_the_days(self):
        start = next_weekday(21)
        leave = services.request_leave(self.t.emp_user, self.t.emp, lt("annual"), start, start + datetime.timedelta(days=1))
        self.approve_all(leave)
        self.assertEqual(services.balance(self.t.emp), 5)
        services.cancel_leave(self.t.emp_user, leave, "Report")  # avant le début : l'employé peut annuler
        self.assertEqual(services.balance(self.t.emp), 7)
        self.assertEqual(leave.ledger_entries.filter(kind=LedgerKind.REFUND).count(), 1)
        with self.assertRaises(ValidationError):
            services.cancel_leave(self.t.rrh, leave)  # déjà annulée

    def test_cancel_permissions(self):
        start = next_weekday(21)
        leave = services.request_leave(self.t.emp_user, self.t.emp, lt("annual"), start, start)
        other = make_user("other@team.test", [("EMP", "self", None)])
        with self.assertRaises(PermissionDenied):
            services.cancel_leave(other, leave)
        with self.assertRaises(PermissionDenied):
            services.cancel_leave(self.t.mgr, leave)  # RO : avis seulement, pas de droit d'annulation

    def test_refused_request_consumes_nothing(self):
        start = next_weekday(21)
        leave = services.request_leave(self.t.emp_user, self.t.emp, lt("annual"), start, start)
        approvals.decide(self.t.rrh, leave.approval, "refused", "Effectif insuffisant")
        self.assertEqual(services.balance(self.t.emp), 7)

    def test_adjustments_require_reason_and_permission(self):
        with self.assertRaises(ValidationError):
            services.adjust_balance(self.t.rrh, self.t.emp, Decimal("1"), "  ")
        with self.assertRaises(ValidationError):
            services.adjust_balance(self.t.rrh, self.t.emp, Decimal("0"), "rien")
        with self.assertRaises(PermissionDenied):
            services.adjust_balance(self.t.emp_user, self.t.emp, Decimal("5"), "je me crédite")
        with self.assertRaises(PermissionDenied):
            services.adjust_balance(self.t.re, self.t.emp, Decimal("5"), "x")  # RE : valide des demandes, n'ajuste pas les soldes
        services.adjust_balance(self.t.rrh, self.t.emp, Decimal("-1"), "Correction")
        self.assertEqual(services.balance(self.t.emp), 6)


class AccrualTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.a = make_entity("a", "A")

    def emp(self, name="Acquis", start=D(2026, 1, 1), end=None, ctype="cdi", entity=None):
        e = make_employee(entity or self.a, name)
        make_contract(e, ctype=ctype, status="active", start=start, end=end, salary=None)
        return e

    def test_two_days_per_month_confirmed_default(self):
        e = self.emp()
        policy = LeavePolicy.objects.get(entity__isnull=True)
        self.assertEqual(policy.accrual_days_per_month, Decimal("2.00"))
        self.assertFalse(policy.is_validated)  # à valider RH
        self.assertEqual(services.accrue_month(D(2026, 3, 1)), 1)
        self.assertEqual(services.balance(e), Decimal("2"))

    def test_accrual_is_idempotent_and_ledger_unique_in_database(self):
        e = self.emp()
        services.accrue_month(D(2026, 3, 1))
        self.assertEqual(services.accrue_month(D(2026, 3, 15)), 0)
        self.assertEqual(services.balance(e), 2)
        with self.assertRaises(IntegrityError), transaction.atomic():
            LeaveLedgerEntry.objects.create(employee=e, kind="accrual", year=2026, delta=2, period=D(2026, 3, 1), effective_date=D(2026, 3, 31))

    def test_full_month_mode_ignores_partial_months(self):
        e = self.emp(start=D(2026, 3, 10))
        self.assertEqual(services.accrue_month(D(2026, 3, 1)), 0)  # mois d'arrivée incomplet
        self.assertEqual(services.accrue_month(D(2026, 4, 1)), 1)
        self.assertEqual(services.balance(e), 2)

    def test_prorata_mode(self):
        core_services.set_parameter(make_user("sa@a.test", [("SA", "global", None)]), "leaves.partial_month_mode", "prorata")
        e = self.emp(start=D(2026, 3, 16))  # 16 jours sur 31
        services.accrue_month(D(2026, 3, 1))
        self.assertEqual(services.balance(e), (Decimal("2") * 16 / 31).quantize(Decimal("0.01")))

    def test_contract_end_and_non_employment_contracts(self):
        e = self.emp(end=D(2026, 3, 15), ctype="cdd")
        presta = make_employee(self.a, "Presta")
        make_contract(presta, ctype="service", status="active", start=D(2026, 1, 1), salary=None)
        services.accrue_month(D(2026, 2, 1))
        services.accrue_month(D(2026, 3, 1))  # contrat terminé le 15 : mois incomplet
        self.assertEqual(services.balance(e), 2)
        self.assertEqual(services.balance(presta), 0)  # prestataire : pas de congés

    def test_unpaid_suspension_and_unpaid_leave_stop_accrual(self):
        e = self.emp("Suspendu")
        c = e.contracts.get()
        rrh = make_user("rrh@a.test", [("RRH", "global", None)])
        contract_services.suspend_contract(rrh, c, start_date=D(2026, 5, 10), end_date=D(2026, 5, 20), reason="Convenance", is_paid=False)
        services.accrue_month(D(2026, 5, 1))
        self.assertEqual(services.balance(e), 0)
        # un congé sans solde approuvé suspend aussi l'acquisition
        e2 = self.emp("SansSolde")
        LeaveRequest.objects.create(employee=e2, leave_type=lt("unpaid"), start_date=D(2026, 6, 1), end_date=D(2026, 6, 5), days=5, status="approved")
        services.accrue_month(D(2026, 6, 1))
        self.assertEqual(services.balance(e2), 0)
        self.assertEqual(services.balance(e), 2)  # juin : e a bien acquis

    def test_entity_specific_policy_overrides_default(self):
        b = make_entity("b", "B")
        e_a, e_b = self.emp("A"), self.emp("B", entity=b)
        rrh = make_user("rrh@a.test", [("RRH", "global", None)])
        services.save_policy(rrh, entity=b, accrual_days_per_month=Decimal("2.5"), valid_from=D(2026, 1, 1), source="Droit local")
        services.accrue_month(D(2026, 3, 1))
        self.assertEqual((services.balance(e_a), services.balance(e_b)), (Decimal("2"), Decimal("2.5")))

    def test_policy_overlap_validation_and_validation_workflow(self):
        rrh = make_user("rrh@a.test", [("RRH", "global", None)])
        with self.assertRaises(ValidationError):
            services.save_policy(rrh, entity=None, accrual_days_per_month=Decimal("2.5"), valid_from=D(2026, 6, 1))  # chevauche le défaut
        policy = LeavePolicy.objects.get(entity__isnull=True)
        with self.assertRaises(PermissionDenied):
            services.validate_policy(make_user("emp@a.test", [("EMP", "self", None)]), policy)
        services.validate_policy(rrh, policy)
        self.assertTrue(LeavePolicy.objects.get(pk=policy.pk).is_validated)
        with self.assertRaises(ValidationError):
            services.validate_policy(rrh, policy)

    def test_command_catches_up_missing_months(self):
        e = self.emp(start=D(2026, 1, 1))
        call_command("accrue_leave", "--from-month", "2026-01", stdout=open("/dev/null", "w"))
        months = LeaveLedgerEntry.objects.filter(employee=e, kind="accrual").count()
        last = (TODAY.replace(day=1) - datetime.timedelta(days=1)).replace(day=1)
        self.assertEqual(months, (last.year - 2026) * 12 + last.month)  # un crédit par mois écoulé depuis janvier 2026


class AbsenceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.t = make_team()
        services.adjust_balance(cls.t.rrh, cls.t.emp, Decimal("10"), "ouverture")

    def rec(self, kind, start=D(2026, 3, 2), end=D(2026, 3, 3), **kw):
        return services.record_absence(self.t.rrh, self.t.emp, kind, start, end, **kw)

    def test_sick_leave_rules(self):
        with self.assertRaises(ValidationError):
            self.rec("sick_short")  # justificatif obligatoire
        a = self.rec("sick_short", proof_received=True)
        self.assertEqual((a.pay_treatment, a.days), ("paid", 2))
        with self.assertRaises(ValidationError):
            self.rec("sick_short", start=D(2026, 4, 1), end=D(2026, 4, 11), proof_received=True)  # > 8 jours de repos sanitaire
        self.rec("sick_certified", start=D(2026, 4, 1), end=D(2026, 4, 11), proof_received=True)

    def test_unjustified_absence_is_unpaid_or_charged_on_request(self):
        a = self.rec("unjustified", explanation_requested=True)
        self.assertEqual(a.pay_treatment, "unpaid")
        with self.assertRaises(ValidationError):
            self.rec("unjustified", start=D(2026, 5, 4), end=D(2026, 5, 4), pay_treatment="paid")
        b = self.rec("unjustified", start=D(2026, 5, 4), end=D(2026, 5, 5), pay_treatment="charged_to_leave")
        self.assertEqual(services.balance(self.t.emp), 8)
        self.assertEqual(b.ledger_entries.count(), 1)

    def test_unforeseen_absence_requires_a_choice(self):
        with self.assertRaises(ValidationError):
            self.rec("unforeseen")
        self.rec("unforeseen", pay_treatment="unpaid")

    def test_overlap_and_permissions(self):
        self.rec("unjustified")
        with self.assertRaises(ValidationError):
            self.rec("unjustified", start=D(2026, 3, 3), end=D(2026, 3, 4))
        with self.assertRaises(PermissionDenied):
            services.record_absence(self.t.emp_user, self.t.emp, "unjustified", D(2026, 6, 1), D(2026, 6, 1))
        with self.assertRaises(PermissionDenied):
            services.record_absence(self.t.mgr, self.t.emp, "unjustified", D(2026, 6, 1), D(2026, 6, 1))

    def test_unpaid_days_selector_feeds_payroll(self):
        self.rec("unjustified")  # 2 jours non rémunérés
        self.rec("sick_short", start=D(2026, 3, 10), end=D(2026, 3, 11), proof_received=True)  # rémunérée : exclue
        LeaveRequest.objects.create(employee=self.t.emp, leave_type=lt("unpaid"), start_date=D(2026, 3, 16), end_date=D(2026, 3, 20), days=5, status="approved")
        LeaveRequest.objects.create(employee=self.t.emp, leave_type=lt("annual"), start_date=D(2026, 3, 23), end_date=D(2026, 3, 24), days=2, status="approved")
        got = services.unpaid_days(self.t.emp, D(2026, 3, 1), D(2026, 3, 31))
        self.assertEqual(got, Decimal("2") + services.count_days(D(2026, 3, 16), D(2026, 3, 20)))
        self.assertEqual(services.unpaid_days(self.t.emp, D(2026, 4, 1), D(2026, 4, 30)), 0)


class AttachmentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.t = make_team()

    def setUp(self):
        ctx = temp_private_storage()
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        start = last_weekday(2)
        self.leave = services.request_leave(self.t.emp_user, self.t.emp, lt("deces_proche"), start, start)

    def test_upload_validation_and_access(self):
        att = services.add_attachment(self.t.emp_user, self.leave, SimpleUploadedFile("acte.pdf", PDF_BYTES))
        with self.assertRaises(ValidationError):
            services.add_attachment(self.t.emp_user, self.leave, SimpleUploadedFile("virus.pdf", b"MZ\x90"))
        with self.assertRaises(PermissionDenied):
            services.add_attachment(make_user("o@team.test", [("EMP", "self", None)]), self.leave, SimpleUploadedFile("a.pdf", PDF_BYTES))
        for who in (self.t.emp_user, self.t.rrh):
            self.assertEqual(services.open_attachment(who, att).read(), PDF_BYTES)
        with self.assertRaises(PermissionDenied):
            services.open_attachment(make_user("x@team.test"), att)
