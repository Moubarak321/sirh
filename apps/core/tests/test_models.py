from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.accounts.tests.factories import make_department, make_entity, make_user, seed
from apps.core.context import override_context
from apps.core.models import Department, Entity, ProtectedDeletionError


class SoftDeleteTests(TestCase):
    def test_physical_delete_is_forbidden(self):
        e = make_entity()
        with self.assertRaises(ProtectedDeletionError):
            e.delete()
        with self.assertRaises(ProtectedDeletionError):
            Entity.objects.all().delete()
        with self.assertRaises(ProtectedDeletionError):
            Entity.all_objects.all().delete()
        self.assertTrue(Entity.all_objects.filter(pk=e.pk).exists())

    def test_archive_hides_from_default_manager_but_keeps_row(self):
        e = make_entity()
        e.archive()
        self.assertFalse(Entity.objects.filter(pk=e.pk).exists())
        self.assertTrue(Entity.all_objects.filter(pk=e.pk).exists())
        e.restore()
        self.assertTrue(Entity.objects.filter(pk=e.pk).exists())

    def test_archived_code_cannot_be_reused(self):
        e = make_entity(code="adv")
        e.archive()
        clone = Entity(code="adv", name="Autre")
        with self.assertRaises(ValidationError):
            clone.full_clean()

    def test_created_by_comes_from_request_context(self):
        seed()
        u = make_user()
        with override_context(user=u):
            e = make_entity()
        self.assertEqual(e.created_by, u)
        self.assertIsNone(make_entity(code="x2", name="X2").created_by)


class DepartmentTests(TestCase):
    def setUp(self):
        self.a = make_entity("a", "A")
        self.b = make_entity("b", "B")

    def test_parent_must_share_entity(self):
        parent = make_department(self.a, "Parent")
        child = Department(entity=self.b, name="Enfant", parent=parent)
        with self.assertRaises(ValidationError):
            child.full_clean()

    def test_cycle_is_rejected(self):
        root = make_department(self.a, "Racine")
        child = make_department(self.a, "Enfant", parent=root)
        root.parent = child
        with self.assertRaises(ValidationError):
            root.full_clean()

    def test_name_unique_per_entity_only_among_active(self):
        d = make_department(self.a, "Finance")
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_department(self.a, "Finance")
        make_department(self.b, "Finance")  # autre entité : permis
        d.archive()
        make_department(self.a, "Finance")  # l'ancien est archivé : permis

    def test_department_cannot_be_its_own_parent(self):
        d = make_department(self.a, "Solo")
        d.parent = d
        with self.assertRaises(IntegrityError), transaction.atomic():
            d.save()
