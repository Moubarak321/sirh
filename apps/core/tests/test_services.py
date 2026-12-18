from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase

from apps.accounts.tests.factories import make_department, make_entity, make_user, seed
from apps.core import services
from apps.core.models import Entity


class EntityServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.a = make_entity("a", "Entité A")
        cls.b = make_entity("b", "Entité B")
        cls.rrh = make_user("rrh@esa.test", [("RRH", "global", None)])
        cls.gp = make_user("gp@esa.test", [("GP", "entity", cls.a)])
        cls.re_a = make_user("rea@esa.test", [("RE", "entity", cls.a)])
        cls.sa = make_user("sa@esa.test", [("SA", "global", None)])

    def test_create_requires_permission(self):
        with self.assertRaises(PermissionDenied):
            services.create_entity(self.gp, code="n", name="N")
        e = services.create_entity(self.rrh, code="n", name="N")
        self.assertEqual(e.created_by, None)  # hors requête : pas de contexte
        self.assertTrue(Entity.objects.filter(code="n").exists())

    def test_create_validates(self):
        with self.assertRaises(ValidationError):
            services.create_entity(self.rrh, code="a", name="Doublon")

    def test_scope_limits_update_to_own_entity(self):
        # RE peut consulter mais pas modifier ; RRH global peut modifier ; SA (LCMS) aussi
        with self.assertRaises(PermissionDenied):
            services.update_entity(self.re_a, self.a, name="Hack")
        services.update_entity(self.rrh, self.a, name="Entité A bis")
        self.a.refresh_from_db()
        self.assertEqual(self.a.name, "Entité A bis")

    def test_archive_blocked_while_departments_exist(self):
        make_department(self.b, "Compta")
        with self.assertRaises(ValidationError):
            services.archive_entity(self.sa, self.b)
        services.archive_department(self.sa, self.b.departments.get())
        services.archive_entity(self.sa, self.b)
        self.assertTrue(Entity.all_objects.get(pk=self.b.pk).is_archived)

    def test_archive_requires_permission(self):
        with self.assertRaises(PermissionDenied):
            services.archive_entity(self.rrh, self.a)  # RRH : LCM, pas S


class DepartmentServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.a = make_entity("a", "A")
        cls.b = make_entity("b", "B")
        cls.rrh = make_user("rrh@esa.test", [("RRH", "global", None)])
        cls.rrh_a = make_user("rrha@esa.test", [("RRH", "entity", cls.a)])
        cls.sa = make_user("sa@esa.test", [("SA", "global", None)])

    def test_scoped_user_cannot_create_in_other_entity(self):
        with self.assertRaises(PermissionDenied):
            services.create_department(self.rrh_a, entity=self.b, name="X", kind="department")
        d = services.create_department(self.rrh_a, entity=self.a, name="X", kind="department")
        self.assertEqual(d.entity, self.a)

    def test_scoped_user_cannot_move_department_out_of_scope(self):
        d = make_department(self.a, "Mobile")
        with self.assertRaises(PermissionDenied):
            services.update_department(self.rrh_a, d, entity=self.b)

    def test_archive_blocked_with_children_then_ok(self):
        parent = make_department(self.a, "Parent")
        child = make_department(self.a, "Enfant", parent=parent)
        with self.assertRaises(ValidationError):
            services.archive_department(self.sa, parent)
        services.archive_department(self.sa, child)
        services.archive_department(self.sa, parent)
