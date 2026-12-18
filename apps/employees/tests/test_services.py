import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase

from apps.accounts import rbac
from apps.accounts.tests.factories import make_department, make_employee, make_entity, make_user, seed
from apps.audit.models import AuditLog
from apps.core.context import override_context
from apps.employees import services
from apps.employees.models import EmployeeBankAccount


class EmployeeServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.a, cls.b = make_entity("a", "A"), make_entity("b", "B")
        cls.rrh = make_user("rrh@esa.test", [("RRH", "global", None)])
        cls.grh_a = make_user("grha@esa.test", [("GRH", "entity", cls.a)])
        cls.re_a = make_user("rea@esa.test", [("RE", "entity", cls.a)])
        cls.sa = make_user("sa@esa.test", [("SA", "global", None)])

    def test_create_respects_permission_and_scope(self):
        with self.assertRaises(PermissionDenied):
            services.create_employee(self.re_a, home_entity=self.a, last_name="X", first_names="Y")  # RE : lecture seule
        with self.assertRaises(PermissionDenied):
            services.create_employee(self.grh_a, home_entity=self.b, last_name="X", first_names="Y")  # hors périmètre
        e = services.create_employee(self.grh_a, home_entity=self.a, last_name="Ok", first_names="Y")
        self.assertTrue(e.matricule)

    def test_update_denied_outside_scope_and_cannot_move_out(self):
        e = make_employee(self.a, "Mobile")
        other = make_employee(self.b, "Autre")
        with self.assertRaises(PermissionDenied):
            services.update_employee(self.grh_a, other, last_name="Hack")
        with self.assertRaises(PermissionDenied):
            services.update_employee(self.grh_a, e, home_entity=self.b)
        e.refresh_from_db()
        self.assertEqual(e.home_entity, self.a)

    def test_exit_and_reinstate(self):
        e = make_employee(self.a, "Partant")
        services.record_exit(self.rrh, e, exit_date=datetime.date(2026, 6, 30), reason="Démission")
        e.refresh_from_db()
        self.assertEqual((e.status, e.exit_reason), ("exited", "Démission"))
        with self.assertRaises(ValidationError):
            services.record_exit(self.rrh, e, exit_date=datetime.date(2026, 7, 1))
        services.reinstate(self.rrh, e)
        e.refresh_from_db()
        self.assertEqual((e.status, e.exit_date), ("active", None))

    def test_archive_requires_permission_and_blocks_managers(self):
        boss = make_employee(self.a, "Chef")
        make_employee(self.a, "Equipier", manager=boss)
        with self.assertRaises(PermissionDenied):
            services.archive_employee(self.grh_a, boss)  # GRH : LCME, pas d'archivage
        with self.assertRaises(ValidationError):
            services.archive_employee(self.rrh, boss)  # a des subordonnés actifs
        dept = make_department(self.a, "Compta")
        dept.manager = boss
        dept.save()
        boss.reports.all().update(manager=None)
        with self.assertRaises(ValidationError):
            services.archive_employee(self.rrh, boss)  # responsable de département
        dept.manager = None
        dept.save()
        services.archive_employee(self.rrh, boss)
        self.assertTrue(type(boss).all_objects.get(pk=boss.pk).is_archived)


class BankServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.a, cls.b = make_entity("a", "A"), make_entity("b", "B")
        cls.emp = make_employee(cls.a, "Banque")
        cls.gp_a = make_user("gpa@esa.test", [("GP", "entity", cls.a)])
        cls.gp_b = make_user("gpb@esa.test", [("GP", "entity", cls.b)])
        cls.grh_a = make_user("grha@esa.test", [("GRH", "entity", cls.a)])
        cls.rrh = make_user("rrh@esa.test", [("RRH", "global", None)])

    def test_field_permission_is_separate_from_dossier_access(self):
        self.assertTrue(rbac.has_perm(self.grh_a, "employees.view", self.emp))
        self.assertFalse(services.can_view_bank(self.grh_a, self.emp))
        self.assertEqual(services.bank_accounts_for(self.grh_a, self.emp).count(), 0)
        self.assertFalse(services.can_view_bank(self.gp_b, self.emp))  # autre entité

    def test_add_requires_update_and_bank_permissions(self):
        kw = dict(bank_name="BOA", account_number="BJ0000111122223333", valid_from=datetime.date(2026, 1, 1))
        with self.assertRaises(PermissionDenied):
            services.add_bank_account(self.grh_a, self.emp, **kw)  # update oui, view_bank non
        with self.assertRaises(PermissionDenied):
            services.add_bank_account(self.gp_a, self.emp, **kw)  # view_bank oui, update non
        services.add_bank_account(self.rrh, self.emp, **kw)
        self.assertEqual(self.emp.bank_accounts.count(), 1)

    def test_history_is_kept_and_only_one_current(self):
        services.add_bank_account(self.rrh, self.emp, bank_name="BOA", account_number="AAA111", valid_from=datetime.date(2026, 1, 1))
        services.add_bank_account(self.rrh, self.emp, bank_name="UBA", account_number="BBB222", valid_from=datetime.date(2026, 7, 1))
        old, new = self.emp.bank_accounts.order_by("valid_from")
        self.assertEqual(old.valid_to, datetime.date(2026, 6, 30))
        self.assertIsNone(new.valid_to)
        with self.assertRaises(ValidationError):
            services.add_bank_account(self.rrh, self.emp, bank_name="X", account_number="CCC333", valid_from=datetime.date(2026, 7, 1))

    def test_consultation_is_audited_and_number_never_stored_in_clear(self):
        with override_context(user=self.rrh):
            services.add_bank_account(self.rrh, self.emp, bank_name="BOA", account_number="SECRET-RIB-123456", valid_from=datetime.date(2026, 1, 1))
            list(services.bank_accounts_for(self.rrh, self.emp))
        self.assertTrue(AuditLog.objects.filter(action="event", object_repr__contains="coordonnées bancaires", user=self.rrh).exists())
        dump = " ".join(str(x.before) + str(x.after) for x in AuditLog.objects.filter(model="employees.EmployeeBankAccount"))
        self.assertNotIn("SECRET-RIB-123456", dump)
        self.assertIn("***", dump)

    def test_masked_number_helper(self):
        acc = EmployeeBankAccount(account_number="BJ123456789")
        self.assertTrue(acc.masked_number.endswith("6789"))
        self.assertNotIn("BJ12", acc.masked_number)


class EmergencyAndLinkTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.a = make_entity("a", "A")
        cls.emp = make_employee(cls.a, "Urgence")
        cls.rrh = make_user("rrh@esa.test", [("RRH", "global", None)])
        cls.sa = make_user("sa@esa.test", [("SA", "global", None)])
        cls.re_a = make_user("rea@esa.test", [("RE", "entity", cls.a)])

    def test_emergency_contact_add_remove(self):
        c = services.add_emergency_contact(self.rrh, self.emp, name="Parent", phone="+22900000000", relationship="Mère")
        self.assertEqual(self.emp.emergency_contacts.count(), 1)
        services.remove_emergency_contact(self.rrh, c)
        self.assertEqual(self.emp.emergency_contacts.count(), 0)
        with self.assertRaises(PermissionDenied):
            services.add_emergency_contact(self.re_a, self.emp, name="X", phone="1")

    def test_link_user_rules(self):
        u1, u2 = make_user("u1@esa.test"), make_user("u2@esa.test")
        with self.assertRaises(PermissionDenied):
            services.link_user(self.rrh, u1, self.emp)
        services.link_user(self.sa, u1, self.emp)
        with self.assertRaises(ValidationError):
            services.link_user(self.sa, u2, self.emp)  # déjà lié à un autre compte
        services.link_user(self.sa, u1, None)
        u1.refresh_from_db()
        self.assertIsNone(u1.employee)


class TeamAndSelfScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.a = make_entity("a", "A")
        cls.boss = make_employee(cls.a, "Chef")
        cls.mid = make_employee(cls.a, "Mid", manager=cls.boss)
        cls.leaf = make_employee(cls.a, "Feuille", manager=cls.mid)
        cls.peer = make_employee(cls.a, "Pair")
        cls.ro = make_user("ro@esa.test", [("RO", "team", None)], employee=cls.boss)
        cls.emp_user = make_user("emp@esa.test", [("EMP", "self", None)], employee=cls.leaf)

    def test_team_scope_covers_direct_and_indirect_reports_only(self):
        self.assertEqual(rbac.subordinate_employee_ids(self.ro), {self.mid.pk, self.leaf.pk})
        for e, expected in ((self.mid, True), (self.leaf, True), (self.peer, False), (self.boss, False)):
            self.assertEqual(rbac.has_perm(self.ro, "employees.view", e), expected, e.last_name)
        from apps.employees.models import Employee

        qs = rbac.scope_queryset(self.ro, "employees.view", Employee.objects.all(), employee="pk")
        self.assertEqual(set(qs), {self.mid, self.leaf})

    def test_self_scope_sees_only_own_dossier(self):
        self.assertTrue(rbac.has_perm(self.emp_user, "employees.view", self.leaf))
        self.assertFalse(rbac.has_perm(self.emp_user, "employees.view", self.mid))
        from apps.employees.models import Employee

        qs = rbac.scope_queryset(self.emp_user, "employees.view", Employee.objects.all(), employee="pk")
        self.assertEqual(list(qs), [self.leaf])

    def test_employee_can_view_own_bank_but_not_edit(self):
        self.assertTrue(services.can_view_bank(self.emp_user, self.leaf))
        self.assertFalse(services.can_view_bank(self.emp_user, self.mid))
        with self.assertRaises(PermissionDenied):
            services.add_bank_account(self.emp_user, self.leaf, bank_name="X", account_number="1", valid_from=datetime.date(2026, 1, 1))
