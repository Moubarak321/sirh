from django.db import DatabaseError, connection, transaction
from django.test import TestCase
from django.urls import reverse

from apps.accounts.tests.factories import PASSWORD, make_department, make_entity, make_user, seed
from apps.audit import services
from apps.audit.models import AuditImmutableError, AuditLog
from apps.core.context import override_context
from apps.core.models import Entity


class CaptureTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.user = make_user("actor@esa.test", [("RRH", "global", None)])

    def _last(self, **filters):
        return AuditLog.objects.filter(**filters).first()

    def test_create_update_archive_restore_are_logged_with_before_after(self):
        with override_context(user=self.user, ip="10.0.0.5"):
            e = make_entity("cap", "Capture")
            e.name = "Capture 2"
            e.save()
            e.archive()
            e.restore()
        entries = list(AuditLog.objects.filter(model="core.Entity", object_id=e.pk).order_by("id"))
        self.assertEqual([x.action for x in entries], ["create", "update", "archive", "restore"])
        create, update = entries[0], entries[1]
        self.assertEqual(create.after["name"], "Capture")
        self.assertEqual(update.before, {"name": "Capture"})
        self.assertEqual(update.after, {"name": "Capture 2"})  # seulement les champs modifiés
        self.assertEqual((update.user, update.user_label, update.ip), (self.user, "actor@esa.test", "10.0.0.5"))

    def test_noop_save_writes_nothing(self):
        e = make_entity("noop", "Noop")
        n = AuditLog.objects.count()
        e.save()
        self.assertEqual(AuditLog.objects.count(), n)

    def test_password_is_masked(self):
        u = make_user("masked@esa.test")
        self.assertEqual(self._last(model="accounts.User", object_id=u.pk, action="create").after["password"], "***")
        u.set_password("Un-Autre-Mot-De-Passe-9!")
        u.save()
        entry = self._last(model="accounts.User", object_id=u.pk, action="update")
        self.assertEqual(entry.after, {"password": "***"})
        self.assertNotIn("pbkdf2", str(entry.before) + str(entry.after))

    def test_permission_changes_are_audited(self):
        from apps.accounts import services as acc
        from apps.accounts.models import Role

        admin = make_user("adm@esa.test", [("SA", "global", None)])
        grh = Role.objects.get(code="GRH")
        with override_context(user=admin):
            acc.set_role_permissions(admin, grh, {"entities.view"})
        self.assertTrue(AuditLog.objects.filter(model="accounts.RolePermission", action="archive", user=admin).exists())

    def test_login_logout_and_failed_login_are_logged(self):
        self.client.post(reverse("accounts:login"), {"username": "actor@esa.test", "password": "faux"})
        self.assertTrue(AuditLog.objects.filter(action="login_failed", object_repr="actor@esa.test").exists())
        self.client.post(reverse("accounts:login"), {"username": "actor@esa.test", "password": PASSWORD})
        self.assertTrue(AuditLog.objects.filter(action="login", user=self.user).exists())
        self.client.post(reverse("accounts:logout"))
        self.assertTrue(AuditLog.objects.filter(action="logout", user=self.user).exists())

    def test_request_context_is_recorded_for_view_actions(self):
        self.client.force_login(self.user)
        self.client.post(reverse("core:entity_create"), {"code": "viaview", "name": "Via vue", "is_active": "on"},
                         REMOTE_ADDR="192.0.2.7")
        entry = AuditLog.objects.get(model="core.Entity", action="create")
        self.assertEqual(entry.user, self.user)
        self.assertEqual(entry.ip, "192.0.2.7")
        self.assertTrue(entry.request_id)

    def test_explicit_event(self):
        e = make_entity("ev", "Event")
        services.log_event("employees", "Consultation du dossier", instance=e, extra={"motif": "contrôle"})
        entry = self._last(action="event")
        self.assertEqual(entry.object_repr, "Consultation du dossier")
        self.assertEqual(entry.after, {"motif": "contrôle"})


class ImmutabilityTests(TestCase):
    def setUp(self):
        self.entry = services.write(action="event", module="test", object_repr="x")

    def test_orm_refuses_update_delete(self):
        self.entry.object_repr = "modifié"
        with self.assertRaises(AuditImmutableError):
            self.entry.save()
        with self.assertRaises(AuditImmutableError):
            self.entry.delete()
        with self.assertRaises(AuditImmutableError):
            AuditLog.objects.all().update(object_repr="x")
        with self.assertRaises(AuditImmutableError):
            AuditLog.objects.all().delete()

    def test_database_trigger_refuses_raw_sql(self):
        if connection.vendor != "postgresql":
            self.skipTest("Trigger d'immutabilité : PostgreSQL uniquement")
        for sql in ("UPDATE audit_auditlog SET object_repr = 'hack'", "DELETE FROM audit_auditlog", "TRUNCATE audit_auditlog"):
            with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
                cur.execute(sql)
        self.assertTrue(AuditLog.objects.filter(pk=self.entry.pk, object_repr="x").exists())


class AuditViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.aud = make_user("aud@esa.test", [("AUD", "global", None)])
        cls.rrh = make_user("rrh@esa.test", [("RRH", "global", None)])
        with override_context(user=cls.rrh):
            make_entity("zz", "Entité visible dans le journal")

    def test_only_authorised_roles_can_read(self):
        self.client.force_login(self.rrh)
        self.assertEqual(self.client.get(reverse("audit:list")).status_code, 403)
        self.client.force_login(self.aud)
        r = self.client.get(reverse("audit:list"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Entité visible dans le journal")

    def test_filters_and_htmx_partial(self):
        self.client.force_login(self.aud)
        r = self.client.get(reverse("audit:list"), {"module": "core", "action": "create", "q": "visible"}, HTTP_HX_REQUEST="true")
        self.assertTemplateUsed(r, "audit/_auditlog_table.html")
        self.assertTemplateNotUsed(r, "base.html")
        self.assertContains(r, "Entité visible dans le journal")
        r = self.client.get(reverse("audit:list"), {"module": "accounts", "action": "archive"}, HTTP_HX_REQUEST="true")
        self.assertNotContains(r, "Entité visible dans le journal")

    def test_no_write_endpoint_exposed(self):
        self.client.force_login(self.aud)
        self.assertEqual(self.client.post(reverse("audit:list"), {}).status_code, 405)
