from django.test import TestCase
from django.urls import reverse

from apps.accounts.tests.factories import make_department, make_entity, make_user, seed
from apps.core.models import Entity


class EntityViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.a = make_entity("a", "Entité A")
        cls.b = make_entity("b", "Entité B")
        cls.sa = make_user("sa@esa.test", [("SA", "global", None)])
        cls.rrh = make_user("rrh@esa.test", [("RRH", "global", None)])
        cls.re_a = make_user("rea@esa.test", [("RE", "entity", cls.a)])
        cls.emp = make_user("emp@esa.test", [("EMP", "self", None)])

    def test_anonymous_is_redirected_to_login(self):
        r = self.client.get(reverse("core:entity_list"))
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse("accounts:login"), r["Location"])

    def test_employee_is_denied_server_side(self):
        self.client.force_login(self.emp)
        self.assertEqual(self.client.get(reverse("core:entity_list")).status_code, 403)
        # un POST direct (sans passer par l'interface) est refusé aussi
        r = self.client.post(reverse("core:entity_create"), {"code": "z", "name": "Z", "is_active": "on"})
        self.assertEqual(r.status_code, 403)
        self.assertFalse(Entity.objects.filter(code="z").exists())

    def test_list_is_scoped_to_user_perimeter(self):
        self.client.force_login(self.re_a)
        r = self.client.get(reverse("core:entity_list"))
        self.assertContains(r, "Entité A")
        self.assertNotContains(r, "Entité B")

    def test_detail_outside_perimeter_is_denied(self):
        self.client.force_login(self.re_a)
        self.assertEqual(self.client.get(reverse("core:entity_detail", args=[self.b.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("core:entity_detail", args=[self.a.pk])).status_code, 200)

    def test_create_and_update_roundtrip(self):
        self.client.force_login(self.rrh)
        r = self.client.post(reverse("core:entity_create"), {"code": "Nouvelle", "name": "Nouvelle", "is_active": "on"})
        e = Entity.objects.get(code="nouvelle")
        self.assertRedirects(r, reverse("core:entity_detail", args=[e.pk]))
        self.client.post(reverse("core:entity_update", args=[e.pk]), {"code": "nouvelle", "name": "Renommée", "is_active": "on"})
        e.refresh_from_db()
        self.assertEqual(e.name, "Renommée")

    def test_duplicate_code_shows_form_error(self):
        self.client.force_login(self.rrh)
        r = self.client.post(reverse("core:entity_create"), {"code": "a", "name": "Doublon", "is_active": "on"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "déjà utilisé")

    def test_archive_is_post_only_and_permission_checked(self):
        e = make_entity("tmp", "Temporaire")
        self.client.force_login(self.sa)
        self.assertEqual(self.client.get(reverse("core:entity_archive", args=[e.pk])).status_code, 405)
        self.client.post(reverse("core:entity_archive", args=[e.pk]))
        self.assertTrue(Entity.all_objects.get(pk=e.pk).is_archived)
        self.client.force_login(self.rrh)  # RRH n'a pas l'archivage
        self.assertEqual(self.client.post(reverse("core:entity_restore", args=[e.pk])).status_code, 403)

    def test_archive_refused_with_departments_shows_message(self):
        make_department(self.b, "Compta")
        self.client.force_login(self.sa)
        r = self.client.post(reverse("core:entity_archive", args=[self.b.pk]), follow=True)
        self.assertContains(r, "départements de cette entité")
        self.assertFalse(Entity.all_objects.get(pk=self.b.pk).is_archived)

    def test_htmx_search_returns_partial(self):
        self.client.force_login(self.rrh)
        r = self.client.get(reverse("core:entity_list"), {"q": "Entité A"}, HTTP_HX_REQUEST="true")
        self.assertTemplateUsed(r, "core/_entity_table.html")
        self.assertTemplateNotUsed(r, "base.html")
        self.assertContains(r, "Entité A")
        self.assertNotContains(r, "Entité B")

    def test_dashboard_counts_are_scoped(self):
        make_department(self.a, "D1")
        make_department(self.b, "D2")
        self.client.force_login(self.re_a)
        r = self.client.get(reverse("core:dashboard"))
        self.assertEqual(r.context["entity_count"], 1)
        self.assertEqual(r.context["department_count"], 1)
        self.assertIsNone(r.context["user_count"])  # RE n'a pas access.view

    def test_menu_hides_modules_but_server_still_enforces(self):
        self.client.force_login(self.emp)
        # Le tableau de bord est ouvert à tout connecté, sans chiffre hors périmètre ; les listes restent refusées.
        r = self.client.get(reverse("core:dashboard"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["entity_count"], 0)
        self.assertNotContains(r, reverse("core:entity_list"))
        self.assertEqual(self.client.get(reverse("core:entity_list")).status_code, 403)
