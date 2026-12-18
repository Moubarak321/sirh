from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts import rbac
from apps.accounts.models import Role, User
from apps.accounts.tests.factories import PASSWORD, make_entity, make_user, seed


class AuthViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.user = make_user("login@esa.test", [("RRH", "global", None)])

    def test_login_success_and_logout_requires_post(self):
        r = self.client.post(reverse("accounts:login"), {"username": "login@esa.test", "password": PASSWORD})
        self.assertRedirects(r, reverse("core:dashboard"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("accounts:logout")).status_code, 405)
        self.client.post(reverse("accounts:logout"))
        self.assertEqual(self.client.get(reverse("core:dashboard")).status_code, 302)

    def test_lockout_after_repeated_failures(self):
        url = reverse("accounts:login")
        for _ in range(5):
            self.client.post(url, {"username": "login@esa.test", "password": "mauvais"})
        r = self.client.post(url, {"username": "login@esa.test", "password": PASSWORD})
        self.assertIn(r.status_code, (403, 429))
        self.assertFalse("_auth_user_id" in self.client.session)

    def test_temp_password_forces_change_before_anything_else(self):
        u = make_user("tmp@esa.test", [("RRH", "global", None)], must_change_password=True)
        self.client.force_login(u)
        r = self.client.get(reverse("core:entity_list"))
        self.assertRedirects(r, reverse("accounts:password_change"), fetch_redirect_response=False)
        new = "Nouveau-Mot-De-Passe-2026!"
        r = self.client.post(reverse("accounts:password_change"),
                             {"old_password": PASSWORD, "new_password1": new, "new_password2": new})
        self.assertEqual(r.status_code, 302)
        u.refresh_from_db()
        self.assertFalse(u.must_change_password)
        self.assertEqual(self.client.get(reverse("core:entity_list")).status_code, 200)

    def test_weak_password_is_rejected(self):
        self.client.force_login(self.user)
        r = self.client.post(reverse("accounts:password_change"),
                             {"old_password": PASSWORD, "new_password1": "court1", "new_password2": "court1"})
        self.assertEqual(r.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))


class AccessAdminViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.entity = make_entity()
        cls.sa = make_user("sa@esa.test", [("SA", "global", None)])
        cls.rrh = make_user("rrh@esa.test", [("RRH", "global", None)])

    def test_non_admins_are_denied(self):
        self.client.force_login(self.rrh)
        for name in ("accounts:user_list", "accounts:role_list", "accounts:user_create"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403, name)

    def test_create_user_flow_shows_temp_password_once(self):
        self.client.force_login(self.sa)
        r = self.client.post(reverse("accounts:user_create"),
                             {"email": "nouveau@esa.test", "last_name": "Nouveau", "first_name": "Jean"}, follow=True)
        self.assertContains(r, "Mot de passe temporaire")
        u = User.objects.get(email="nouveau@esa.test")
        self.assertTrue(u.must_change_password)
        r2 = self.client.get(reverse("accounts:user_detail", args=[u.pk]))
        self.assertNotContains(r2, "Mot de passe temporaire")

    def test_assign_and_revoke_role_via_views(self):
        target = make_user("t@esa.test")
        self.client.force_login(self.sa)
        gp = Role.objects.get(code="GP")
        self.client.post(reverse("accounts:user_assign_role", args=[target.pk]),
                         {"role": gp.pk, "scope_type": "entity", "entity": self.entity.pk})
        ur = target.user_roles.get()
        self.assertEqual(ur.entity, self.entity)
        self.client.post(reverse("accounts:user_revoke_role", args=[target.pk, ur.pk]))
        ur.refresh_from_db()
        self.assertTrue(ur.is_archived)

    def test_assign_to_self_is_refused(self):
        self.client.force_login(self.sa)
        r = self.client.post(reverse("accounts:user_assign_role", args=[self.sa.pk]),
                             {"role": Role.objects.get(code="GP").pk, "scope_type": "global"})
        self.assertEqual(r.status_code, 403)

    def test_role_matrix_edit_roundtrip(self):
        grh = Role.objects.get(code="GRH")
        self.client.force_login(self.sa)
        page = self.client.get(reverse("accounts:role_detail", args=[grh.pk]))
        self.assertContains(page, 'value="employees.view"')
        self.client.post(reverse("accounts:role_update_permissions", args=[grh.pk]),
                         {"perm": ["employees.view", "entities.view"]})
        self.assertEqual(set(grh.role_permissions.values_list("permission__code", flat=True)), {"employees.view", "entities.view"})
        # un non-admin ne peut pas modifier une matrice
        self.client.force_login(self.rrh)
        r = self.client.post(reverse("accounts:role_update_permissions", args=[grh.pk]), {"perm": ["payroll.validate"]})
        self.assertEqual(r.status_code, 403)
