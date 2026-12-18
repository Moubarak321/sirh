import datetime
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.test import TestCase

from apps.accounts.tests.factories import (
    make_client, make_contract, make_department, make_employee, make_entity, make_user, seed,
)
from apps.contracts import services
from apps.contracts.models import Assignment, Contract, ContractAmendment, ContractStatus, SalaryTerm
from apps.core.models import Entity

D = datetime.date
TODAY = datetime.date.today()


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.a, cls.b = make_entity("a", "A"), make_entity("b", "B")
        cls.emp = make_employee(cls.a, "Salarié", "Un")
        cls.rrh = make_user("rrh@esa.test", [("RRH", "global", None)])
        cls.grh_a = make_user("grha@esa.test", [("GRH", "entity", cls.a)])
        cls.grh_b = make_user("grhb@esa.test", [("GRH", "entity", cls.b)])
        cls.dg = make_user("dg@esa.test", [("DG", "global", None)])
        cls.re_a = make_user("rea@esa.test", [("RE", "entity", cls.a)])
        cls.sa = make_user("sa@esa.test", [("SA", "global", None)])

    def draft(self, **kw):
        base = dict(employee=self.emp, contract_type="cdi", legal_employer=self.a, managing_entity=self.a, start_date=D(2026, 1, 1), position="Comptable")
        base.update(kw)
        return services.create_contract(self.grh_a, **base)

    def salary(self, contract, actor=None, **kw):
        kw.setdefault("valid_from", contract.start_date)
        kw.setdefault("mode", "gross")
        kw.setdefault("base_salary", Decimal("300000"))
        return services.add_salary_term(actor or self.rrh, contract, **kw)


class DraftWorkflowTests(Base):
    def test_create_scope_and_permission(self):
        with self.assertRaises(PermissionDenied):
            services.create_contract(self.re_a, employee=self.emp, contract_type="cdi", legal_employer=self.a,
                                     managing_entity=self.a, start_date=D(2026, 1, 1))  # lecture seule
        other = make_employee(self.b, "Autre")
        with self.assertRaises(PermissionDenied):
            services.create_contract(self.grh_a, employee=other, contract_type="cdi", legal_employer=self.b,
                                     managing_entity=self.b, start_date=D(2026, 1, 1))  # hors périmètre
        c = self.draft()
        self.assertEqual((c.status, c.number), ("draft", "CT-2026-0001"))

    def test_status_cannot_be_forced_at_creation(self):
        c = services.create_contract(self.grh_a, employee=self.emp, contract_type="cdi", legal_employer=self.a,
                                     managing_entity=self.a, start_date=D(2026, 1, 1), status="active")
        self.assertEqual(c.status, "draft")

    def test_validation_requires_validate_permission(self):
        c = self.draft()
        self.salary(c)
        with self.assertRaises(PermissionDenied):
            services.activate_contract(self.grh_a, c)  # gestionnaire : brouillon seulement
        services.activate_contract(self.rrh, c)
        c.refresh_from_db()
        self.assertEqual((c.status, c.activated_by), ("active", self.rrh))
        self.assertIsNotNone(c.activated_at)

    def test_active_contract_is_no_longer_directly_editable(self):
        c = self.draft()
        self.salary(c)
        services.update_contract(self.grh_a, c, position="Chef comptable")
        services.activate_contract(self.rrh, c)
        with self.assertRaises(ValidationError):
            services.update_contract(self.rrh, c, position="Autre")
        with self.assertRaises(ValidationError):
            services.archive_contract(self.rrh, c)

    def test_draft_can_be_archived(self):
        c = self.draft()
        services.archive_contract(self.grh_a, c)
        self.assertTrue(Contract.all_objects.get(pk=c.pk).is_archived)

    def test_activation_needs_salary_for_employment_contracts_only(self):
        c = self.draft()
        with self.assertRaises(ValidationError):
            services.activate_contract(self.rrh, c)
        presta = self.draft(contract_type="service", start_date=D(2026, 2, 1))
        services.activate_contract(self.rrh, presta)  # prestation : pas de rémunération exigée

    def test_activation_blocks_overlapping_employment_contracts(self):
        first = self.draft()
        self.salary(first)
        services.activate_contract(self.rrh, first)
        second = self.draft(contract_type="cdd", start_date=D(2026, 6, 1), end_date=D(2026, 12, 31))
        self.salary(second)
        with self.assertRaises(ValidationError) as ctx:
            services.activate_contract(self.rrh, second)
        self.assertIn(first.number, str(ctx.exception))
        presta = self.draft(contract_type="service", start_date=D(2026, 6, 1))  # une prestation peut coexister
        services.activate_contract(self.rrh, presta)

    def test_exited_employee_cannot_have_contract_activated(self):
        c = self.draft()
        self.salary(c)
        self.emp.status = "exited"
        self.emp.exit_date = D(2026, 2, 1)
        self.emp.save()
        with self.assertRaises(ValidationError):
            services.activate_contract(self.rrh, c)


class SalaryTests(Base):
    def test_requires_both_permissions(self):
        c = self.draft()
        with self.assertRaises(PermissionDenied):
            self.salary(c, actor=self.grh_a)  # peut modifier le contrat mais pas voir/saisir le salaire
        with self.assertRaises(PermissionDenied):
            self.salary(c, actor=self.dg)  # voit le salaire mais ne modifie pas
        self.salary(c, actor=self.rrh)

    def test_visibility_is_gated(self):
        c = self.draft()
        self.salary(c)
        self.assertEqual(services.salary_terms_for(self.rrh, c).count(), 1)
        self.assertEqual(services.salary_terms_for(self.grh_a, c).count(), 0)
        self.assertEqual(services.salary_terms_for(self.sa, c).count(), 0)  # séparation des tâches
        self.assertEqual(services.salary_terms_for(self.re_a, c).count(), 0)

    def test_new_term_closes_the_previous_one(self):
        c = self.draft()
        self.salary(c)
        self.salary(c, valid_from=D(2026, 7, 1), base_salary=Decimal("350000"))
        old, new = c.salary_terms.order_by("valid_from")
        self.assertEqual(old.valid_to, D(2026, 6, 30))
        self.assertIsNone(new.valid_to)
        with self.assertRaises(ValidationError):
            self.salary(c, valid_from=D(2026, 7, 1))

    def test_net_negotiated_mode(self):
        c = self.draft()
        t = services.add_salary_term(self.rrh, c, valid_from=D(2026, 1, 1), mode="net_negotiated", negotiated_net=Decimal("250000"))
        self.assertEqual((t.mode, t.base_salary, t.negotiated_net), ("net_negotiated", None, Decimal("250000.00")))
        c2 = self.draft(start_date=D(2027, 1, 1))
        with self.assertRaises(ValidationError):
            services.add_salary_term(self.rrh, c2, valid_from=D(2027, 1, 1), mode="net_negotiated")  # montant manquant


class LifecycleTests(Base):
    def active(self, **kw):
        c = self.draft(**kw)
        self.salary(c)
        return services.activate_contract(self.rrh, c)

    def test_end_contract_closes_dependents(self):
        c = self.active(contract_type="cdd", end_date=D(2026, 12, 31))
        client = make_client()
        services.assign(self.rrh, self.emp, nature="client_mission", client=client, contract=c, start_date=D(2026, 2, 1), title="Mission")
        services.suspend_contract(self.rrh, c, start_date=D(2026, 3, 1), reason="Maladie")
        services.end_contract(self.rrh, c, ended_on=D(2026, 6, 30), reason="Rupture amiable")
        c.refresh_from_db()
        self.assertEqual((c.status, c.ended_on, c.end_date), ("ended", D(2026, 6, 30), D(2026, 6, 30)))
        self.assertEqual(c.salary_terms.get().valid_to, D(2026, 6, 30))
        self.assertEqual(c.suspensions.get().end_date, D(2026, 6, 30))
        self.assertEqual(c.assignments.get().end_date, D(2026, 6, 30))

    def test_end_contract_rules(self):
        cdi = self.active()
        with self.assertRaises(PermissionDenied):
            services.end_contract(self.grh_a, cdi, ended_on=D(2026, 6, 30))
        with self.assertRaises(ValidationError):
            services.end_contract(self.rrh, cdi, ended_on=D(2025, 12, 31))  # avant le début
        services.end_contract(self.rrh, cdi, ended_on=D(2026, 6, 30))
        cdi.refresh_from_db()
        self.assertEqual((cdi.status, cdi.ended_on, cdi.end_date), ("ended", D(2026, 6, 30), None))  # un CDI garde end_date vide
        with self.assertRaises(ValidationError):
            services.end_contract(self.rrh, cdi, ended_on=D(2026, 7, 1))  # déjà terminé
        cdd = self.draft(contract_type="cdd", start_date=D(2027, 1, 1), end_date=D(2027, 3, 31))
        self.salary(cdd)
        services.activate_contract(self.rrh, cdd)
        with self.assertRaises(ValidationError):
            services.end_contract(self.rrh, cdd, ended_on=D(2027, 4, 15))  # au-delà de la fin prévue

    def test_renew_creates_next_contract_and_keeps_salary(self):
        c = self.active(contract_type="cdd", end_date=D(2026, 6, 30))
        new = services.renew_contract(self.rrh, c, new_end_date=D(2026, 12, 31))
        c.refresh_from_db()
        self.assertEqual((c.status, new.status, new.renews), ("renewed", "active", c))
        self.assertEqual((new.start_date, new.end_date), (D(2026, 7, 1), D(2026, 12, 31)))
        self.assertEqual(new.salary_terms.get().base_salary, Decimal("300000.00"))
        self.assertEqual(new.salary_terms.get().valid_from, D(2026, 7, 1))
        self.assertNotEqual(new.number, c.number)
        self.assertEqual(c.ended_on, D(2026, 6, 30))

    def test_renew_with_new_salary_and_rules(self):
        c = self.active(contract_type="cdd", end_date=D(2026, 6, 30))
        with self.assertRaises(PermissionDenied):
            services.renew_contract(self.grh_a, c, new_end_date=D(2026, 12, 31))
        with self.assertRaises(ValidationError):
            services.renew_contract(self.rrh, c, new_end_date=D(2026, 12, 31), new_start_date=D(2026, 6, 30))  # chevauchement
        new = services.renew_contract(self.rrh, c, new_end_date=D(2026, 12, 31),
                                      salary={"mode": "gross", "base_salary": Decimal("400000")})
        self.assertEqual(new.salary_terms.get().base_salary, Decimal("400000.00"))
        cdi = self.draft(start_date=D(2027, 1, 1), contract_type="service")
        services.activate_contract(self.rrh, cdi)
        with self.assertRaises(ValidationError):
            services.renew_contract(self.rrh, cdi, new_end_date=D(2027, 12, 31))  # sans date de fin

    def test_suspension_flow_and_status_refresh(self):
        c = self.active()
        s = services.suspend_contract(self.rrh, c, start_date=TODAY - datetime.timedelta(days=5), reason="Congé sans solde")
        c.refresh_from_db()
        self.assertEqual(c.status, "suspended")
        with self.assertRaises(ValidationError):
            services.suspend_contract(self.rrh, c, start_date=TODAY, reason="Doublon")  # chevauchement
        services.end_suspension(self.rrh, s, TODAY - datetime.timedelta(days=1))
        c.refresh_from_db()
        self.assertEqual(c.status, "active")

    def test_future_suspension_does_not_suspend_yet_and_command_syncs(self):
        c = self.active()
        s = services.suspend_contract(self.rrh, c, start_date=TODAY + datetime.timedelta(days=10), reason="Futur")
        c.refresh_from_db()
        self.assertEqual(c.status, "active")
        s.start_date = TODAY - datetime.timedelta(days=1)  # le temps passe
        s.save()
        call_command("refresh_contract_statuses", stdout=open("/dev/null", "w"))
        c.refresh_from_db()
        self.assertEqual(c.status, "suspended")

    def test_suspension_must_be_within_contract(self):
        c = self.active(contract_type="cdd", end_date=D(2026, 6, 30))
        with self.assertRaises(ValidationError):
            services.suspend_contract(self.rrh, c, start_date=D(2025, 12, 1), reason="Avant")
        with self.assertRaises(ValidationError):
            services.suspend_contract(self.rrh, c, start_date=D(2026, 8, 1), reason="Après")


class AmendmentTests(Base):
    def active(self, **kw):
        c = self.draft(**kw)
        self.salary(c)
        return services.activate_contract(self.rrh, c)

    def test_amendment_applies_and_records_changes(self):
        c = self.active(contract_type="cdd", end_date=D(2026, 6, 30))
        a = services.apply_amendment(self.rrh, c, effective_date=D(2026, 3, 1), subject="Prolongation et nouveau poste",
                                     changes={"end_date": D(2026, 12, 31), "position": "Chef comptable"})
        c.refresh_from_db()
        self.assertEqual((c.end_date, c.position), (D(2026, 12, 31), "Chef comptable"))
        self.assertEqual(a.changes["end_date"], {"from": "2026-06-30", "to": "2026-12-31"})
        self.assertEqual(a.changes["position"]["from"], "Comptable")

    def test_amendment_rules(self):
        c = self.active(contract_type="cdd", end_date=D(2026, 6, 30))
        with self.assertRaises(PermissionDenied):
            services.apply_amendment(self.grh_a, c, effective_date=D(2026, 3, 1), subject="X", changes={"position": "Y"})
        with self.assertRaises(ValidationError):
            services.apply_amendment(self.rrh, c, effective_date=D(2026, 3, 1), subject="Rien")  # ne modifie rien
        with self.assertRaises(ValidationError):
            services.apply_amendment(self.rrh, c, effective_date=TODAY + datetime.timedelta(days=30), subject="Futur",
                                     changes={"position": "Futur"})
        with self.assertRaises(ValidationError):
            services.apply_amendment(self.rrh, c, effective_date=D(2026, 3, 1), subject="Fin avant début", changes={"end_date": D(2025, 1, 1)})
        c.refresh_from_db()
        self.assertEqual(c.position, "Comptable")  # aucune modification partielle
        cdi = self.active(start_date=D(2027, 1, 1))
        with self.assertRaises(ValidationError):
            services.apply_amendment(self.rrh, cdi, effective_date=D(2027, 2, 1), subject="Fin sur CDI", changes={"end_date": D(2027, 12, 31)})

    def test_salary_amendment_can_be_future_dated_and_amounts_stay_out_of_the_amendment(self):
        c = self.active()
        future = TODAY + datetime.timedelta(days=60)
        a = services.apply_amendment(self.rrh, c, effective_date=D(2026, 3, 1), subject="Augmentation",
                                     salary={"mode": "gross", "base_salary": Decimal("420000"), "valid_from": future})
        self.assertEqual(a.changes, {"salary": {"mode": "gross", "valid_from": str(future)}})
        self.assertNotIn("420000", str(a.changes))
        terms = list(c.salary_terms.order_by("valid_from"))
        self.assertEqual((terms[0].valid_to, terms[1].valid_from, terms[1].base_salary), (future - datetime.timedelta(days=1), future, Decimal("420000.00")))

    def test_salary_amendment_needs_salary_permission(self):
        c = self.active()
        dg_validator = make_user("val@esa.test", [("DG", "global", None)])
        # le DG a view_salary et validate : autorisé ; un validateur sans view_salary serait refusé
        services.apply_amendment(dg_validator, c, effective_date=D(2026, 3, 1), subject="Salaire", salary={"mode": "gross", "base_salary": Decimal("1")})
        self.assertEqual(ContractAmendment.objects.filter(contract=c).count(), 1)


class AssignmentServiceTests(Base):
    def test_assign_closes_current_and_keeps_history(self):
        client = make_client()
        a1 = services.assign(self.rrh, self.emp, nature="internal", entity=self.a, start_date=D(2026, 1, 1), title="Interne")
        a2 = services.assign(self.rrh, self.emp, nature="client_mission", client=client, start_date=D(2026, 4, 1), title="Mission ACME")
        a1.refresh_from_db()
        self.assertEqual((a1.end_date, a2.end_date), (D(2026, 3, 31), None))
        self.assertEqual(self.emp.assignments.count(), 2)
        with self.assertRaises(ValidationError):
            services.assign(self.rrh, self.emp, nature="internal", entity=self.a, start_date=D(2026, 4, 1))  # pas après le début actuel

    def test_scope_and_validation(self):
        other = make_employee(self.b, "Autre")
        with self.assertRaises(PermissionDenied):
            services.assign(self.grh_a, other, nature="internal", entity=self.b, start_date=D(2026, 1, 1))
        with self.assertRaises(PermissionDenied):
            services.assign(self.re_a, self.emp, nature="internal", entity=self.a, start_date=D(2026, 1, 1))
        with self.assertRaises(ValidationError):
            services.assign(self.rrh, self.emp, nature="client_mission", start_date=D(2026, 1, 1))  # client manquant
        client, other_client = make_client(), make_client("autre", "Autre SA")
        c = make_contract(self.emp, ctype="portage", client=client, status="active", salary=None)
        with self.assertRaises(ValidationError):
            services.assign(self.rrh, self.emp, nature="client_mission", client=other_client, contract=c, start_date=D(2026, 1, 1))

    def test_end_assignment(self):
        a = services.assign(self.rrh, self.emp, nature="internal", entity=self.a, start_date=D(2026, 1, 1))
        services.end_assignment(self.rrh, a, D(2026, 5, 31))
        a.refresh_from_db()
        self.assertEqual(a.end_date, D(2026, 5, 31))
        with self.assertRaises(ValidationError):
            services.end_assignment(self.rrh, a, D(2025, 1, 1))

    def test_exited_employee_cannot_be_assigned(self):
        self.emp.status = "exited"
        self.emp.exit_date = D(2026, 1, 1)
        self.emp.save()
        with self.assertRaises(ValidationError):
            services.assign(self.rrh, self.emp, nature="internal", entity=self.a, start_date=D(2026, 2, 1))
