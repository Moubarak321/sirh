import datetime
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from apps.accounts.tests.factories import (
    make_client, make_contract, make_employee, make_entity, make_user, seed,
)
from apps.audit.models import AuditLog
from apps.contracts import services
from apps.contracts.models import Assignment, Contract, ContractStatus
from apps.core.context import override_context
from apps.core.models import GlobalParameter

D = datetime.date
TODAY = datetime.date.today()


class ContractViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.a, cls.b = make_entity("a", "A"), make_entity("b", "B")
        cls.emp = make_employee(cls.a, "Dossier", "Paul")
        cls.other_emp = make_employee(cls.b, "Ailleurs")
        cls.rrh = make_user("rrh@esa.test", [("RRH", "global", None)])
        cls.grh_a = make_user("grha@esa.test", [("GRH", "entity", cls.a)])
        cls.re_a = make_user("rea@esa.test", [("RE", "entity", cls.a)])
        cls.emp_user = make_user("emp@esa.test", [("EMP", "self", None)], employee=cls.emp)
        cls.nobody = make_user("nobody@esa.test")
        cls.sa = make_user("sa@esa.test", [("SA", "global", None)])
        cls.aud = make_user("aud@esa.test", [("AUD", "global", None)])
        cls.client_co = make_client()

    def form(self, **kw):
        data = {"employee": self.emp.pk, "contract_type": "cdi", "legal_employer": self.a.pk, "managing_entity": self.a.pk,
                "position": "Comptable", "start_date": "2026-01-01"}
        data.update(kw)
        return data

    def test_access_control(self):
        url = reverse("contracts:list")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.nobody)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.get(reverse("contracts:alerts")).status_code, 403)
        self.assertEqual(self.client.get(reverse("contracts:create")).status_code, 403)

    def test_list_is_scoped(self):
        c1 = make_contract(self.emp, salary=None)
        c2 = make_contract(self.other_emp, salary=None)
        self.client.force_login(self.grh_a)
        r = self.client.get(reverse("contracts:list"))
        self.assertContains(r, c1.number)
        self.assertNotContains(r, c2.number)
        self.client.force_login(self.emp_user)  # l'employé ne voit que ses propres contrats
        self.assertContains(self.client.get(reverse("contracts:list")), c1.number)
        self.assertNotContains(self.client.get(reverse("contracts:list")), c2.number)
        self.assertEqual(self.client.get(reverse("contracts:detail", args=[c2.pk])).status_code, 403)

    def test_draft_to_active_flow_through_views(self):
        self.client.force_login(self.grh_a)
        r = self.client.post(reverse("contracts:create"), self.form())
        c = Contract.objects.get()
        self.assertRedirects(r, reverse("contracts:detail", args=[c.pk]))
        self.assertEqual(c.status, "draft")
        # le gestionnaire ne peut ni saisir le salaire ni valider
        self.assertEqual(self.client.post(reverse("contracts:salary_add", args=[c.pk]), {"valid_from": "2026-01-01", "mode": "gross", "base_salary": "300000"}).status_code, 403)
        self.assertEqual(self.client.post(reverse("contracts:activate", args=[c.pk])).status_code, 403)
        self.client.force_login(self.rrh)
        self.client.post(reverse("contracts:activate", args=[c.pk]), follow=True)
        c.refresh_from_db()
        self.assertEqual(c.status, "draft")  # refusé : pas de rémunération
        self.client.post(reverse("contracts:salary_add", args=[c.pk]), {"valid_from": "2026-01-01", "mode": "gross", "base_salary": "300000"})
        self.client.post(reverse("contracts:activate", args=[c.pk]))
        c.refresh_from_db()
        self.assertEqual(c.status, "active")
        self.assertEqual(self.client.get(reverse("contracts:update", args=[c.pk])).status_code, 200)  # la page s'ouvre…
        r = self.client.post(reverse("contracts:update", args=[c.pk]), self.form(position="Modifié"), follow=True)
        self.assertContains(r, "avenant")  # … mais l'enregistrement direct est refusé
        c.refresh_from_db()
        self.assertEqual(c.position, "Comptable")

    def test_salary_visibility_in_detail_page(self):
        c = make_contract(self.emp, salary=Decimal("412345"))
        for user, visible in ((self.rrh, True), (self.grh_a, False), (self.sa, False), (self.emp_user, True)):
            self.client.force_login(user)
            page = self.client.get(reverse("contracts:detail", args=[c.pk]))
            self.assertEqual("412345" in page.content.decode() or "412 345" in page.content.decode(), visible, user.email)

    def test_end_renew_amend_suspend_views(self):
        c = make_contract(self.emp, ctype="cdd", status="active", start=D(2026, 1, 1), end=D(2026, 6, 30))
        self.client.force_login(self.rrh)
        self.client.post(reverse("contracts:amend", args=[c.pk]), {"effective_date": "2026-02-01", "subject": "Nouveau poste", "position": "Senior",
                                                                    "mode": "", "salary_valid_from": ""})
        c.refresh_from_db()
        self.assertEqual(c.position, "Senior")
        self.assertEqual(c.amendments.count(), 1)
        self.client.post(reverse("contracts:suspend", args=[c.pk]), {"start_date": "2026-03-01", "end_date": "2026-03-15", "reason": "Congé"})
        self.assertEqual(c.suspensions.count(), 1)
        r = self.client.post(reverse("contracts:renew", args=[c.pk]), {"new_end_date": "2026-12-31", "mode": "", "base_salary": "", "negotiated_net": ""})
        new = Contract.objects.get(renews=c)
        self.assertRedirects(r, reverse("contracts:detail", args=[new.pk]))
        c.refresh_from_db()
        self.assertEqual(c.status, "renewed")
        self.client.post(reverse("contracts:end", args=[new.pk]), {"ended_on": "2026-09-30", "reason": "Démission"})
        new.refresh_from_db()
        self.assertEqual((new.status, new.ended_on), ("ended", D(2026, 9, 30)))

    def test_actions_are_post_only(self):
        c = make_contract(self.emp, salary=None)
        self.client.force_login(self.rrh)
        for name in ("activate", "end", "renew", "suspend", "amend", "archive"):
            self.assertEqual(self.client.get(reverse(f"contracts:{name}", args=[c.pk])).status_code, 405, name)

    def test_filters_and_htmx(self):
        make_contract(self.emp, ctype="cdd", status="active", start=D(2026, 1, 1), end=TODAY + datetime.timedelta(days=20), salary=None)
        make_contract(self.other_emp, status="active", salary=None)
        self.client.force_login(self.rrh)
        r = self.client.get(reverse("contracts:list"), {"type": "cdd"}, HTTP_HX_REQUEST="true")
        self.assertTemplateUsed(r, "contracts/_contract_table.html")
        self.assertContains(r, "DOSSIER")
        self.assertNotContains(r, "AILLEURS")
        self.assertContains(self.client.get(reverse("contracts:list"), {"ending": "30"}), "DOSSIER")
        self.assertNotContains(self.client.get(reverse("contracts:list"), {"ending": "10"}), "DOSSIER")

    def test_alerts_page_and_dashboard_badge(self):
        make_contract(self.emp, ctype="cdd", status="active", start=D(2026, 1, 1), end=TODAY + datetime.timedelta(days=5), salary=None)
        self.client.force_login(self.rrh)
        page = self.client.get(reverse("contracts:alerts"))
        self.assertContains(page, "DOSSIER")
        self.assertContains(page, "dans 5 j")
        self.assertEqual(self.client.get(reverse("core:dashboard")).context["alert_counts"]["critical"], 1)
        self.client.force_login(self.nobody)
        self.assertIsNone(self.client.get(reverse("core:dashboard")).context["alert_counts"])

    def test_assignment_views(self):
        self.client.force_login(self.rrh)
        r = self.client.post(reverse("contracts:assignment_create"), {
            "employee": self.emp.pk, "nature": "client_mission", "client": self.client_co.pk, "title": "Mission audit",
            "start_date": "2026-01-01",
        })
        self.assertRedirects(r, reverse("contracts:assignment_list"))
        a = Assignment.objects.get()
        self.assertContains(self.client.get(reverse("contracts:assignment_list")), "Mission audit")
        self.client.post(reverse("contracts:assignment_end", args=[a.pk]), {"end_date": "2026-02-01"})
        a.refresh_from_db()
        self.assertEqual(a.end_date, D(2026, 2, 1))
        self.assertNotContains(self.client.get(reverse("contracts:assignment_list")), "Mission audit")  # filtre « en cours »
        self.assertContains(self.client.get(reverse("contracts:assignment_list"), {"scope": "all"}), "Mission audit")
        self.client.force_login(self.re_a)
        self.assertEqual(self.client.get(reverse("contracts:assignment_create")).status_code, 403)

    def test_assignment_form_limits_employee_choices(self):
        self.client.force_login(self.grh_a)
        form = self.client.get(reverse("contracts:assignment_create")).context["form"]
        self.assertEqual(list(form.fields["employee"].queryset), [self.emp])


class IntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.a = make_entity("a", "A")
        cls.emp = make_employee(cls.a, "Intégré", "Awa")
        cls.mission = make_employee(cls.a, "Enmission")
        cls.rrh = make_user("rrh@esa.test", [("RRH", "global", None)])
        cls.sa = make_user("sa@esa.test", [("SA", "global", None)])
        cls.aud = make_user("aud@esa.test", [("AUD", "global", None)])
        cls.client_co = make_client()

    def test_employee_list_filters_by_contract_type_and_mission(self):
        make_contract(self.emp, ctype="cdi", status="active", salary=None)
        make_contract(self.mission, ctype="portage", status="active", client=self.client_co, salary=None)
        services.assign(self.rrh, self.mission, nature="client_mission", client=self.client_co, start_date=D(2026, 1, 1))
        self.client.force_login(self.rrh)
        url = reverse("employees:list")
        self.assertContains(self.client.get(url, {"contract_type": "cdi"}), "INTÉGRÉ")
        self.assertNotContains(self.client.get(url, {"contract_type": "cdi"}), "ENMISSION")
        r = self.client.get(url, {"in_mission": "1"})
        self.assertContains(r, "ENMISSION")
        self.assertNotContains(r, "INTÉGRÉ")

    def test_employee_contracts_tab(self):
        c = make_contract(self.emp, status="active", salary=None)
        self.client.force_login(self.rrh)
        page = self.client.get(reverse("employees:detail", args=[self.emp.pk]), {"tab": "contracts"})
        self.assertEqual(page.context["tab"], "contracts")
        self.assertContains(page, c.number)
        self.client.force_login(make_user("nobody@esa.test"))  # sans contracts.view : onglet refusé (et dossier aussi)
        self.assertEqual(self.client.get(reverse("employees:detail", args=[self.emp.pk]), {"tab": "contracts"}).status_code, 403)

    def test_salary_amounts_are_masked_in_audit_for_users_without_salary_permission(self):
        c = make_contract(self.emp, salary=None)
        with override_context(user=self.rrh):
            services.add_salary_term(self.rrh, c, valid_from=D(2026, 1, 1), mode="gross", base_salary=Decimal("987654"))
        entry = AuditLog.objects.get(model="contracts.SalaryTerm", action="create")
        self.assertEqual(Decimal(entry.after["base_salary"]), Decimal("987654"))  # le journal conserve la valeur (traçabilité)
        self.client.force_login(self.sa)  # SA lit l'audit mais pas les salaires
        page = self.client.get(reverse("audit:list"), {"module": "contracts"})
        self.assertContains(page, "[masqué]")
        self.assertNotContains(page, "987654")
        self.client.force_login(self.aud)  # l'auditeur dispose de view_salary
        self.assertContains(self.client.get(reverse("audit:list"), {"module": "contracts"}), "987654")

    def test_salary_changes_are_traceable_with_before_and_after(self):
        c = make_contract(self.emp, status="active", salary=Decimal("300000"))
        with override_context(user=self.rrh):
            services.apply_amendment(self.rrh, c, effective_date=D(2026, 3, 1), subject="Augmentation",
                                     salary={"mode": "gross", "base_salary": Decimal("350000"), "valid_from": D(2026, 3, 1)})
        closed = AuditLog.objects.filter(model="contracts.SalaryTerm", action="update").first()
        self.assertEqual(closed.before, {"valid_to": None})
        self.assertEqual(closed.after, {"valid_to": "2026-02-28"})
        self.assertEqual(closed.user, self.rrh)

    def test_parameters_page_permissions_and_audit(self):
        url = reverse("core:parameters")
        self.client.force_login(self.rrh)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.sa)
        self.assertContains(self.client.get(url), "contracts.alert_days")
        self.client.post(reverse("core:parameter_update"), {"key": "contracts.alert_days", "value": "90,45,15"})
        self.assertEqual(GlobalParameter.objects.get(key="contracts.alert_days").value, "90,45,15")
        self.assertTrue(AuditLog.objects.filter(model="core.GlobalParameter", user=self.sa).exists())
        r = self.client.post(reverse("core:parameter_update"), {"key": "contracts.alert_days", "value": "abc"}, follow=True)
        self.assertContains(r, "invalide")
        self.assertEqual(GlobalParameter.objects.get(key="contracts.alert_days").value, "90,45,15")
