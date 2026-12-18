from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.accounts.tests.factories import make_department, make_employee, make_entity, make_user, seed
from apps.core.models import ProtectedDeletionError
from apps.employees.models import Employee


class EmployeeModelTests(TestCase):
    def setUp(self):
        self.a = make_entity("a", "A")
        self.b = make_entity("b", "B")

    def test_matricule_is_generated_unique_and_sequential(self):
        e1, e2 = make_employee(self.a, "Un"), make_employee(self.a, "Deux")
        self.assertRegex(e1.matricule, r"^ESA-\d{5}$")
        self.assertNotEqual(e1.matricule, e2.matricule)
        self.assertLess(e1.matricule, e2.matricule)

    def test_generator_skips_taken_matricules_including_archived(self):
        e = make_employee(self.a, "Pris")
        e.archive()
        from apps.core.models import Sequence

        Sequence.objects.filter(key="employee_matricule").update(last_value=int(e.matricule[-5:]) - 1)
        nxt = make_employee(self.a, "Suivant")
        self.assertNotEqual(nxt.matricule, e.matricule)

    def test_explicit_matricule_must_be_unique_even_if_archived(self):
        e = make_employee(self.a, "X", matricule="M-1")
        e.archive()
        clone = Employee(home_entity=self.a, last_name="Y", first_names="Z", matricule="M-1")
        with self.assertRaises(ValidationError):
            clone.full_clean()

    def test_department_must_belong_to_home_entity(self):
        d = make_department(self.b, "Compta")
        e = Employee(home_entity=self.a, last_name="X", first_names="Y", department=d)
        with self.assertRaises(ValidationError):
            e.full_clean()

    def test_exit_requires_date_and_order(self):
        import datetime

        e = make_employee(self.a, "Sortie", hire_date=datetime.date(2024, 5, 1))
        e.status = "exited"
        with self.assertRaises(ValidationError):
            e.full_clean()
        e.exit_date = datetime.date(2024, 1, 1)
        with self.assertRaises(ValidationError):
            e.full_clean()
        e.exit_date = datetime.date(2025, 1, 1)
        e.full_clean()

    def test_manager_cycle_and_self_manager_rejected(self):
        boss = make_employee(self.a, "Boss")
        mid = make_employee(self.a, "Mid", manager=boss)
        boss.manager = mid
        with self.assertRaises(ValidationError):
            boss.full_clean()
        boss.manager = boss
        with self.assertRaises(ValidationError):
            boss.full_clean()

    def test_cnss_unique_among_active_only(self):
        e1 = make_employee(self.a, "C1", cnss_number="123456")
        dup = Employee(home_entity=self.a, last_name="C2", first_names="Z", cnss_number="123456")
        with self.assertRaises(ValidationError):
            dup.full_clean()
        e1.archive()
        dup.full_clean()  # l'ancien dossier est archivé : permis

    def test_delete_is_forbidden(self):
        e = make_employee(self.a, "Garde")
        with self.assertRaises(ProtectedDeletionError):
            e.delete()
