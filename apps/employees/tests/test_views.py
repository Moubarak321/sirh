from django.test import TestCase
from django.urls import reverse

from apps.accounts.tests.factories import make_department, make_employee, make_entity, make_user, seed
from apps.core.models import Client
from apps.employees.models import Employee


class EmployeeViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.a, cls.b = make_entity("a", "A"), make_entity("b", "B")
        cls.dept_a = make_department(cls.a, "Compta")
        cls.emp_a = make_employee(cls.a, "Alpha", "Anne")
        cls.emp_b = make_employee(cls.b, "Beta", "Bob")
        cls.rrh = make_user("rrh@esa.test", [("RRH", "global", None)])
        cls.grh_a = make_user("grha@esa.test", [("GRH", "entity", cls.a)])
        cls.re_a = make_user("rea@esa.test", [("RE", "entity", cls.a)])
        cls.emp_user = make_user("emp@esa.test", [("EMP", "self", None)], employee=cls.emp_a)
        cls.nobody = make_user("nobody@esa.test")

    def test_anonymous_and_unprivileged_users(self):
        url = reverse("employees:list")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.nobody)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.get(reverse("employees:detail", args=[self.emp_a.pk])).status_code, 403)

    def test_list_is_scoped(self):
        self.client.force_login(self.grh_a)
        r = self.client.get(reverse("employees:list"))
        self.assertContains(r, "ALPHA")
        self.assertNotContains(r, "BETA")
        self.client.force_login(self.emp_user)  # l'employé ne voit que son propre dossier
        r = self.client.get(reverse("employees:list"))
        self.assertContains(r, "ALPHA")
        self.assertNotContains(r, "BETA")

    def test_detail_outside_perimeter_is_denied(self):
        self.client.force_login(self.grh_a)
        self.assertEqual(self.client.get(reverse("employees:detail", args=[self.emp_b.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("employees:update", args=[self.emp_b.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("employees:archive", args=[self.emp_b.pk])).status_code, 403)

    def test_filters_and_htmx(self):
        self.client.force_login(self.rrh)
        r = self.client.get(reverse("employees:list"), {"entity": self.b.pk}, HTTP_HX_REQUEST="true")
        self.assertTemplateUsed(r, "employees/_employee_table.html")
        self.assertTemplateNotUsed(r, "base.html")
        self.assertContains(r, "BETA")
        self.assertNotContains(r, "ALPHA")
        r = self.client.get(reverse("employees:list"), {"q": "anne"})
        self.assertContains(r, "ALPHA")

    def test_create_update_flow(self):
        self.client.force_login(self.grh_a)
        data = {"last_name": "Nouveau", "first_names": "Test", "home_entity": self.a.pk, "worker_type": "cdi", "department": self.dept_a.pk}
        r = self.client.post(reverse("employees:create"), data)
        e = Employee.objects.get(last_name="Nouveau")
        self.assertRedirects(r, reverse("employees:detail", args=[e.pk]))
        self.assertTrue(e.matricule)
        self.client.post(reverse("employees:update", args=[e.pk]), {**data, "position": "Comptable", "matricule": e.matricule})
        e.refresh_from_db()
        self.assertEqual(e.position, "Comptable")

    def test_form_entity_choices_limited_to_scope(self):
        self.client.force_login(self.grh_a)
        form = self.client.get(reverse("employees:create")).context["form"]
        self.assertEqual(list(form.fields["home_entity"].queryset), [self.a])
        # un POST forgé vers l'autre entité est refusé
        r = self.client.post(reverse("employees:create"), {"last_name": "Forgé", "first_names": "X", "home_entity": self.b.pk, "worker_type": "cdi"})
        self.assertFalse(Employee.objects.filter(last_name="Forgé").exists())

    def test_bank_tab_hidden_and_inaccessible_without_permission(self):
        self.client.force_login(self.grh_a)
        page = self.client.get(reverse("employees:detail", args=[self.emp_a.pk]), {"tab": "bank"})
        self.assertEqual(page.context["tab"], "identity")  # onglet refusé : retour à l'identité
        self.assertNotContains(page, "?tab=bank")
        r = self.client.post(reverse("employees:bank_add", args=[self.emp_a.pk]),
                             {"bank_name": "BOA", "account_number": "123", "valid_from": "2026-01-01"})
        self.assertEqual(r.status_code, 403)
        self.client.force_login(self.rrh)
        page = self.client.get(reverse("employees:detail", args=[self.emp_a.pk]), {"tab": "bank"})
        self.assertEqual(page.context["tab"], "bank")

    def test_bank_flow_for_authorised_user(self):
        self.client.force_login(self.rrh)
        self.client.post(reverse("employees:bank_add", args=[self.emp_a.pk]),
                         {"bank_name": "BOA", "account_number": "BJ99 0000", "valid_from": "2026-01-01"})
        page = self.client.get(reverse("employees:detail", args=[self.emp_a.pk]), {"tab": "bank"})
        self.assertContains(page, "BJ99 0000")

    def test_exit_and_archive_actions_are_post_only(self):
        self.client.force_login(self.rrh)
        self.assertEqual(self.client.get(reverse("employees:exit", args=[self.emp_a.pk])).status_code, 405)
        self.client.post(reverse("employees:exit", args=[self.emp_a.pk]), {"exit_date": "2026-06-30", "reason": "Fin de contrat"})
        self.emp_a.refresh_from_db()
        self.assertEqual(self.emp_a.status, "exited")
        self.client.post(reverse("employees:archive", args=[self.emp_a.pk]))
        self.assertTrue(Employee.all_objects.get(pk=self.emp_a.pk).is_archived)

    def test_link_user_from_user_page(self):
        sa = make_user("sa@esa.test", [("SA", "global", None)])
        target = make_user("target@esa.test")
        self.client.force_login(sa)
        self.client.post(reverse("employees:link_user", args=[target.pk]), {"employee": self.emp_b.pk})
        target.refresh_from_db()
        self.assertEqual(target.employee, self.emp_b)
        self.assertContains(self.client.get(reverse("accounts:user_detail", args=[target.pk])), "BETA Bob")
        self.client.force_login(self.rrh)  # sans access.update
        self.assertEqual(self.client.post(reverse("employees:link_user", args=[target.pk]), {"employee": ""}).status_code, 403)


class ClientViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.a = make_entity("a", "A")
        cls.rcf = make_user("rcf@esa.test", [("RCF", "global", None)])
        cls.re_a = make_user("rea@esa.test", [("RE", "entity", cls.a)])
        cls.emp_user = make_user("emp@esa.test", [("EMP", "self", None)])
        cls.client_obj = Client.objects.create(code="acme", name="ACME SA", tax_id="123")

    def test_permissions_by_role(self):
        self.client.force_login(self.emp_user)
        self.assertEqual(self.client.get(reverse("core:client_list")).status_code, 403)
        self.client.force_login(self.re_a)  # lecture seule, malgré un périmètre « entité » (donnée de référence)
        self.assertContains(self.client.get(reverse("core:client_list")), "ACME SA")
        self.assertEqual(self.client.get(reverse("core:client_detail", args=[self.client_obj.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("core:client_create")).status_code, 403)
        self.assertEqual(self.client.post(reverse("core:client_update", args=[self.client_obj.pk]), {"name": "Hack"}).status_code, 403)

    def test_crud_flow_and_contacts(self):
        self.client.force_login(self.rcf)
        r = self.client.post(reverse("core:client_create"), {
            "code": "Nouveau", "name": "Nouveau SARL", "payment_terms_days": 45, "vat_applicable": "on", "is_active": "on",
        })
        c = Client.objects.get(code="nouveau")
        self.assertRedirects(r, reverse("core:client_detail", args=[c.pk]))
        self.client.post(reverse("core:client_contact_add", args=[c.pk]), {"name": "Aïcha", "is_primary": "on"})
        self.client.post(reverse("core:client_contact_add", args=[c.pk]), {"name": "Bruno", "is_primary": "on"})
        self.assertEqual(list(c.contacts.filter(is_primary=True).values_list("name", flat=True)), ["Bruno"])  # un seul principal
        contact = c.contacts.first()
        self.client.post(reverse("core:client_contact_archive", args=[c.pk, contact.pk]))
        self.assertEqual(c.contacts.count(), 1)
        self.client.post(reverse("core:client_archive", args=[c.pk]))
        self.assertTrue(Client.all_objects.get(pk=c.pk).is_archived)
        # code d'un client archivé non réutilisable
        r = self.client.post(reverse("core:client_create"), {"code": "nouveau", "name": "Autre", "payment_terms_days": 30})
        self.assertContains(r, "déjà utilisé")

    def test_htmx_search(self):
        self.client.force_login(self.rcf)
        r = self.client.get(reverse("core:client_list"), {"q": "acme"}, HTTP_HX_REQUEST="true")
        self.assertTemplateUsed(r, "core/_client_table.html")
        self.assertContains(r, "ACME SA")
