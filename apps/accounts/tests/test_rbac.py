import datetime

from django.test import TestCase
from django.utils import timezone

from apps.accounts import rbac
from apps.accounts.catalogue import all_permissions
from apps.accounts.defaults import ROLES, default_permissions
from apps.accounts.models import PermissionDef, Role, RolePermission, UserRole
from apps.accounts.seed import ensure_roles
from apps.accounts.tests.factories import make_department, make_entity, make_user, seed
from apps.core.models import Department, Entity


class CatalogueTests(TestCase):
    def test_every_default_permission_exists_in_catalogue(self):
        known = {code for code, *_ in all_permissions()}
        for role in ROLES:
            self.assertFalse(default_permissions(role) - known, role)

    def test_separation_of_duties_for_super_admin(self):
        sa = default_permissions("SA")
        for forbidden in ("payroll.view", "payroll.validate", "disciplinary.view", "employees.view_salary", "loans.view"):
            self.assertNotIn(forbidden, sa)
        self.assertIn("access.update", sa)

    def test_matrix_spot_checks(self):
        self.assertIn("payroll.validate", default_permissions("GP"))
        self.assertNotIn("payroll.validate", default_permissions("GRH"))
        self.assertIn("payroll_params.validate", default_permissions("RCF"))
        self.assertNotIn("payroll_params.validate", default_permissions("GP"))  # quatre yeux : GP crée, RRH/RCF valident
        self.assertEqual({p for p in default_permissions("AUD") if not p.endswith((".view", ".export", ".view_salary", ".view_bank"))}, set())
        self.assertFalse(any(p.startswith("disciplinary.") for p in default_permissions("GRH")))


class SeedTests(TestCase):
    def test_seed_is_idempotent_and_non_destructive(self):
        seed()
        n_roles, n_perms = Role.objects.count(), PermissionDef.objects.count()
        gp = Role.objects.get(code="GP")
        extra = PermissionDef.objects.get(code="reporting.view")
        RolePermission.objects.get_or_create(role=gp, permission=extra)
        before = set(gp.role_permissions.values_list("permission__code", flat=True))
        self.assertEqual(ensure_roles(), [])  # rien à créer
        self.assertEqual((Role.objects.count(), PermissionDef.objects.count()), (n_roles, n_perms))
        self.assertEqual(set(gp.role_permissions.values_list("permission__code", flat=True)), before)

    def test_reset_role_restores_defaults_explicitly(self):
        seed()
        gp = Role.objects.get(code="GP")
        gp.role_permissions.get(permission__code="payroll.validate").archive()
        ensure_roles(reset=("GP",))
        self.assertIn("payroll.validate", set(gp.role_permissions.values_list("permission__code", flat=True)))


class ScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.a = make_entity("a", "A")
        cls.b = make_entity("b", "B")
        cls.root = make_department(cls.a, "Racine")
        cls.child = make_department(cls.a, "Enfant", parent=cls.root)
        cls.other = make_department(cls.b, "Autre")

    def test_default_deny(self):
        u = make_user("none@esa.test")
        self.assertFalse(rbac.has_perm(u, "entities.view"))
        self.assertFalse(rbac.has_perm(None, "entities.view"))
        self.assertEqual(rbac.scope_queryset(u, "entities.view", Entity.objects.all(), entity="pk").count(), 0)

    def test_global_scope(self):
        u = make_user("g@esa.test", [("RRH", "global", None)])
        self.assertTrue(rbac.has_perm(u, "entities.update", self.a))
        self.assertTrue(rbac.has_perm(u, "entities.update", self.b))
        self.assertEqual(rbac.scope_queryset(u, "entities.view", Entity.objects.all(), entity="pk").count(), 2)

    def test_entity_scope(self):
        u = make_user("e@esa.test", [("RRH", "entity", self.a)])
        self.assertTrue(rbac.has_perm(u, "entities.update", self.a))
        self.assertTrue(rbac.has_perm(u, "entities.update", self.child))
        self.assertFalse(rbac.has_perm(u, "entities.update", self.b))
        self.assertFalse(rbac.has_perm(u, "entities.update", self.other))
        qs = rbac.scope_queryset(u, "entities.view", Department.objects.all(), entity="entity")
        self.assertEqual(set(qs), {self.root, self.child})

    def test_department_scope_includes_subtree(self):
        u = make_user("d@esa.test", [("RE", "department", None, self.root)])
        self.assertTrue(rbac.has_perm(u, "entities.view", self.root))
        self.assertTrue(rbac.has_perm(u, "entities.view", self.child))
        self.assertFalse(rbac.has_perm(u, "entities.view", self.other))
        qs = rbac.scope_queryset(u, "entities.view", Department.objects.all(), entity="entity", department="pk")
        self.assertEqual(set(qs), {self.root, self.child})

    def test_self_scope_only_matches_own_user(self):
        u = make_user("s@esa.test", [("EMP", "self", None)])
        other = make_user("o@esa.test")
        self.assertTrue(rbac.has_perm(u, "contracts.view"))  # module-level
        self.assertFalse(rbac.has_perm(u, "contracts.view", self.a))  # objet sans contexte employé : refus
        self.assertFalse(rbac.has_perm(other, "contracts.view", u))

    def test_validity_period_and_archive_are_enforced(self):
        today = timezone.localdate()
        u = make_user("v@esa.test")
        role = Role.objects.get(code="RRH")
        ur = UserRole.objects.create(user=u, role=role, scope_type="global", valid_to=today - datetime.timedelta(days=1))
        self.assertFalse(rbac.has_perm(u, "entities.view"))
        ur.valid_to = today + datetime.timedelta(days=1)
        ur.save()
        rbac.clear_cache(u)
        self.assertTrue(rbac.has_perm(u, "entities.view"))
        ur.archive()
        rbac.clear_cache(u)
        self.assertFalse(rbac.has_perm(u, "entities.view"))

    def test_inactive_user_has_no_permission(self):
        u = make_user("i@esa.test", [("RRH", "global", None)])
        u.is_active = False
        rbac.clear_cache(u)
        self.assertFalse(rbac.has_perm(u, "entities.view"))

    def test_revoked_permission_takes_effect(self):
        u = make_user("r@esa.test", [("RRH", "global", None)])
        self.assertTrue(rbac.has_perm(u, "entities.create"))
        Role.objects.get(code="RRH").role_permissions.get(permission__code="entities.create").archive()
        rbac.clear_cache(u)
        self.assertFalse(rbac.has_perm(u, "entities.create"))

    def test_user_model_has_perm_delegates_to_rbac(self):
        u = make_user("m@esa.test", [("RRH", "global", None)])
        self.assertTrue(u.has_perm("entities.view"))
        self.assertFalse(u.has_perm("payroll.validate"))
