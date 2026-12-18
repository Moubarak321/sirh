import datetime
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.accounts.tests.factories import make_client, make_contract, make_department, make_employee, make_entity, seed
from apps.contracts.models import Assignment, Contract, SalaryTerm

D = datetime.date


class ContractModelTests(TestCase):
    def setUp(self):
        self.a, self.b = make_entity("a", "A"), make_entity("b", "B")
        self.emp = make_employee(self.a, "Contrat")
        self.client_co = make_client()

    def build(self, **kw):
        base = dict(employee=self.emp, contract_type="cdi", legal_employer=self.a, managing_entity=self.a, start_date=D(2026, 1, 1))
        base.update(kw)
        return Contract(**base)

    def test_valid_contract_types(self):
        self.build().full_clean(exclude=["number"])
        self.build(contract_type="cdd", end_date=D(2026, 12, 31)).full_clean(exclude=["number"])
        self.build(contract_type="portage", client=self.client_co).full_clean(exclude=["number"])
        self.build(contract_type="service").full_clean(exclude=["number"])

    def test_business_rules_in_clean(self):
        cases = [
            dict(contract_type="cdi", end_date=D(2026, 12, 31)),  # un CDI n'a pas de fin
            dict(contract_type="cdd"),  # CDD : fin obligatoire
            dict(contract_type="intern"),  # stage : fin obligatoire
            dict(contract_type="temp", end_date=D(2026, 3, 1)),  # intérim : client obligatoire
            dict(contract_type="portage"),  # portage : client obligatoire
            dict(contract_type="cdd", end_date=D(2025, 12, 1)),  # fin avant début
            dict(trial_end_date=D(2025, 12, 1)),  # essai avant début
            dict(contract_type="cdd", end_date=D(2026, 6, 1), trial_end_date=D(2026, 7, 1)),  # essai après fin
        ]
        for kw in cases:
            with self.assertRaises(ValidationError, msg=str(kw)):
                self.build(**kw).full_clean(exclude=["number"])

    def test_database_constraints_back_up_the_rules(self):
        for kw in (dict(contract_type="cdi", end_date=D(2026, 12, 31)), dict(contract_type="cdd"),
                   dict(contract_type="portage"), dict(contract_type="cdd", end_date=D(2025, 1, 1))):
            with self.assertRaises(IntegrityError, msg=str(kw)), transaction.atomic():
                self.build(number=f"X-{kw['contract_type']}-{kw.get('end_date')}", **kw).save()

    def test_number_is_generated_per_year(self):
        c1 = make_contract(self.emp, start=D(2026, 3, 1), salary=None)
        c2 = make_contract(self.emp, ctype="service", start=D(2026, 4, 1), salary=None)
        c3 = make_contract(self.emp, ctype="service", start=D(2027, 1, 1), salary=None)
        self.assertEqual((c1.number, c2.number, c3.number), ("CT-2026-0001", "CT-2026-0002", "CT-2027-0001"))

    def test_exited_employee_cannot_get_new_contract(self):
        self.emp.status = "exited"
        self.emp.exit_date = D(2026, 1, 1)
        self.emp.save()
        with self.assertRaises(ValidationError):
            self.build().full_clean(exclude=["number"])

    def test_rbac_context_covers_all_related_entities(self):
        c = make_contract(self.emp, entity=self.b, managing=self.a, salary=None)
        self.assertEqual(c.get_rbac_context()["entity_ids"], {self.a.pk, self.b.pk})
        self.assertEqual(c.get_rbac_context()["employee_id"], self.emp.pk)


class SalaryTermTests(TestCase):
    def setUp(self):
        self.a = make_entity("a", "A")
        self.contract = make_contract(make_employee(self.a, "Salaire"), salary=None)

    def test_mode_requires_matching_amount(self):
        with self.assertRaises(ValidationError):
            SalaryTerm(contract=self.contract, valid_from=D(2026, 1, 1), mode="gross").full_clean()
        with self.assertRaises(ValidationError):
            SalaryTerm(contract=self.contract, valid_from=D(2026, 1, 1), mode="net_negotiated", base_salary=Decimal("1000")).full_clean()
        SalaryTerm(contract=self.contract, valid_from=D(2026, 1, 1), mode="net_negotiated", negotiated_net=Decimal("250000")).full_clean()

    def test_overlapping_periods_are_refused_by_the_database(self):
        SalaryTerm.objects.create(contract=self.contract, valid_from=D(2026, 1, 1), valid_to=D(2026, 6, 30), mode="gross", base_salary=1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            SalaryTerm.objects.create(contract=self.contract, valid_from=D(2026, 6, 30), mode="gross", base_salary=2)
        SalaryTerm.objects.create(contract=self.contract, valid_from=D(2026, 7, 1), mode="gross", base_salary=2)  # contigu : permis
        # même validation côté formulaire/service
        with self.assertRaises(ValidationError):
            SalaryTerm(contract=self.contract, valid_from=D(2026, 8, 1), mode="gross", base_salary=3).full_clean()

    def test_amount_must_be_positive(self):
        with self.assertRaises(ValidationError):
            SalaryTerm(contract=self.contract, valid_from=D(2026, 1, 1), mode="gross", base_salary=Decimal("0")).full_clean()


class AssignmentModelTests(TestCase):
    def setUp(self):
        self.a, self.b = make_entity("a", "A"), make_entity("b", "B")
        self.emp = make_employee(self.a, "Affecté")
        self.client_co = make_client()

    def test_target_rules(self):
        Assignment(employee=self.emp, nature="internal", entity=self.a, start_date=D(2026, 1, 1)).full_clean()
        Assignment(employee=self.emp, nature="client_mission", client=self.client_co, start_date=D(2026, 1, 1)).full_clean()
        for kw in (dict(nature="internal"), dict(nature="internal", entity=self.a, client=self.client_co), dict(nature="client_mission")):
            with self.assertRaises(ValidationError, msg=str(kw)):
                Assignment(employee=self.emp, start_date=D(2026, 1, 1), **kw).full_clean()

    def test_department_must_belong_to_entity_and_contract_to_employee(self):
        dept = make_department(self.b, "Autre")
        with self.assertRaises(ValidationError):
            Assignment(employee=self.emp, nature="internal", entity=self.a, department=dept, start_date=D(2026, 1, 1)).full_clean()
        other_contract = make_contract(make_employee(self.a, "Autre"), salary=None)
        with self.assertRaises(ValidationError):
            Assignment(employee=self.emp, nature="internal", entity=self.a, contract=other_contract, start_date=D(2026, 1, 1)).full_clean()

    def test_one_assignment_at_a_time_enforced_in_database(self):
        Assignment.objects.create(employee=self.emp, nature="internal", entity=self.a, start_date=D(2026, 1, 1), end_date=D(2026, 3, 31))
        with self.assertRaises(IntegrityError), transaction.atomic():
            Assignment.objects.create(employee=self.emp, nature="client_mission", client=self.client_co, start_date=D(2026, 3, 1))
        Assignment.objects.create(employee=self.emp, nature="client_mission", client=self.client_co, start_date=D(2026, 4, 1))
        other = make_employee(self.a, "Autre")  # un autre employé n'est pas concerné
        Assignment.objects.create(employee=other, nature="internal", entity=self.a, start_date=D(2026, 1, 1))
