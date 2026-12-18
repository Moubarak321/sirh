from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase

from apps.accounts import rbac, services
from apps.accounts.models import Role, UserRole
from apps.accounts.tests.factories import PASSWORD, make_entity, make_user, seed


class UserServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.entity = make_entity()
        cls.sa = make_user("sa@esa.test", [("SA", "global", None)])
        cls.sa2 = make_user("sa2@esa.test", [("SA", "global", None)])
        cls.rrh = make_user("rrh@esa.test", [("RRH", "global", None)])

    def test_create_user_requires_permission(self):
        with self.assertRaises(PermissionDenied):
            services.create_user(self.rrh, email="x@esa.test", last_name="X")

    def test_create_user_generates_temp_password_and_forces_change(self):
        user, temp = services.create_user(self.sa, email="New@ESA.test", last_name="Nouveau")
        self.assertEqual(user.email, "new@esa.test")
        self.assertTrue(user.check_password(temp))
        self.assertTrue(user.must_change_password)

    def test_create_user_rejects_duplicate_email_case_insensitive(self):
        with self.assertRaises(ValidationError):
            services.create_user(self.sa, email="SA@esa.test", last_name="Dup")

    def test_cannot_assign_role_to_self(self):
        with self.assertRaises(PermissionDenied):
            services.assign_role(self.sa, self.sa, Role.objects.get(code="GP"), scope_type="entity", entity=self.entity)

    def test_assign_role_validates_scope_and_duplicates(self):
        target = make_user("t@esa.test")
        gp = Role.objects.get(code="GP")
        with self.assertRaises(ValidationError):
            services.assign_role(self.sa, target, gp, scope_type="entity")  # entité manquante
        with self.assertRaises(ValidationError):
            services.assign_role(self.sa, target, gp, scope_type="global", entity=self.entity)  # entité interdite
        services.assign_role(self.sa, target, gp, scope_type="entity", entity=self.entity)
        with self.assertRaises(ValidationError):
            services.assign_role(self.sa, target, gp, scope_type="entity", entity=self.entity)
        self.assertTrue(rbac.has_perm(target, "payroll.validate", self.entity))

    def test_non_admin_cannot_assign(self):
        target = make_user("t2@esa.test")
        with self.assertRaises(PermissionDenied):
            services.assign_role(self.rrh, target, Role.objects.get(code="GP"), scope_type="global")

    def test_revoke_role_archives_and_takes_effect(self):
        target = make_user("t3@esa.test", [("GP", "entity", self.entity)])
        ur = target.user_roles.get()
        services.revoke_role(self.sa, ur)
        self.assertTrue(UserRole.all_objects.get(pk=ur.pk).is_archived)
        self.assertFalse(rbac.has_perm(target, "payroll.view"))

    def test_last_super_admin_is_protected(self):
        # deux SA : on peut en retirer un
        services.revoke_role(self.sa, self.sa2.user_roles.get())
        # le dernier SA actif ne peut plus être retiré ni désactivé (par un autre acteur disposant d'access.update)
        other_admin = make_user("adm@esa.test", [("RRH", "global", None)])
        services.set_role_permissions(self.sa, Role.objects.get(code="RRH"), {"access.update", "access.view"})
        rbac.clear_cache(other_admin)
        with self.assertRaises(ValidationError):
            services.revoke_role(other_admin, self.sa.user_roles.get())
        with self.assertRaises(ValidationError):
            services.set_user_active(other_admin, self.sa, False)

    def test_cannot_deactivate_self(self):
        with self.assertRaises(PermissionDenied):
            services.set_user_active(self.sa, self.sa, False)

    def test_set_role_permissions_diffs_and_validates(self):
        role = Role.objects.get(code="GRH")
        services.set_role_permissions(self.sa, role, {"entities.view", "employees.view"})
        codes = set(role.role_permissions.values_list("permission__code", flat=True))
        self.assertEqual(codes, {"entities.view", "employees.view"})
        with self.assertRaises(ValidationError):
            services.set_role_permissions(self.sa, role, {"bogus.perm"})

    def test_sa_keeps_access_update(self):
        sa_role = Role.objects.get(code="SA")
        with self.assertRaises(ValidationError):
            services.set_role_permissions(self.sa, sa_role, {"access.view"})
