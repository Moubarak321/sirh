import os

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts.tests.factories import (
    PDF_BYTES, PNG_BYTES, docx_bytes, make_employee, make_entity, make_user, make_zip, seed, temp_private_storage,
)
from apps.audit.models import AuditLog
from apps.core.files import validate_upload
from apps.employees import services
from apps.employees.models import DocumentCategory


def upload(name, content):
    return SimpleUploadedFile(name, content)


class FileValidationTests(TestCase):
    def test_accepts_real_files(self):
        self.assertEqual(validate_upload(upload("cv.pdf", PDF_BYTES))["content_type"], "application/pdf")
        self.assertEqual(validate_upload(upload("photo.PNG", PNG_BYTES))["ext"], "png")
        self.assertEqual(validate_upload(upload("lettre.docx", docx_bytes()))["ext"], "docx")
        self.assertEqual(len(validate_upload(upload("cv.pdf", PDF_BYTES))["checksum"]), 64)

    def test_rejects_disallowed_extensions(self):
        for name in ("virus.exe", "script.js", "page.html", "macro.docm", "ancien.doc", "tableau.xls", "sans_extension"):
            with self.assertRaises(ValidationError, msg=name):
                validate_upload(upload(name, PDF_BYTES))

    def test_rejects_content_not_matching_extension(self):
        with self.assertRaises(ValidationError):
            validate_upload(upload("faux.pdf", b"MZ\x90\x00 not a pdf"))
        with self.assertRaises(ValidationError):
            validate_upload(upload("faux.png", PDF_BYTES))
        with self.assertRaises(ValidationError):
            validate_upload(upload("faux.docx", make_zip(["autre/fichier.txt"])))  # zip quelconque
        with self.assertRaises(ValidationError):
            validate_upload(upload("macro.xlsx", make_zip(["[Content_Types].xml", "xl/workbook.xml", "xl/vbaProject.bin"])))

    def test_rejects_empty_and_oversized(self):
        with self.assertRaises(ValidationError):
            validate_upload(upload("vide.pdf", b""))
        with self.assertRaises(ValidationError):
            validate_upload(upload("gros.pdf", PDF_BYTES + b"0" * 2048), max_bytes=1024)


class DocumentServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.a, cls.b = make_entity("a", "A"), make_entity("b", "B")
        cls.emp = make_employee(cls.a, "Docs")
        cls.cv = DocumentCategory.objects.get(code="cv")
        cls.rib = DocumentCategory.objects.get(code="rib")
        cls.rrh = make_user("rrh@esa.test", [("RRH", "global", None)])
        cls.grh_a = make_user("grha@esa.test", [("GRH", "entity", cls.a)])
        cls.grh_b = make_user("grhb@esa.test", [("GRH", "entity", cls.b)])
        cls.emp_user = make_user("emp@esa.test", [("EMP", "self", None)], employee=cls.emp)

    def setUp(self):
        ctx = temp_private_storage()
        self.tmp = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def test_upload_is_stored_privately_with_random_name(self):
        doc = services.upload_document(self.rrh, self.emp, self.cv, upload("Mon CV secret.pdf", PDF_BYTES), title="CV 2026")
        self.assertTrue(os.path.exists(doc.file.path))
        self.assertTrue(doc.file.path.startswith(self.tmp))
        self.assertFalse(doc.file.path.startswith(str(settings.MEDIA_ROOT)))
        self.assertNotIn("secret", doc.file.name)
        self.assertEqual((doc.original_name, doc.version, doc.size), ("Mon CV secret.pdf", 1, len(PDF_BYTES)))

    def test_replace_creates_new_version_and_archives_old(self):
        v1 = services.upload_document(self.rrh, self.emp, self.cv, upload("cv.pdf", PDF_BYTES), title="CV")
        v2 = services.upload_document(self.rrh, self.emp, self.cv, upload("cv2.pdf", PDF_BYTES + b"x"), title="CV", replaces=v1)
        v1.refresh_from_db()
        self.assertEqual(v2.version, 2)
        self.assertTrue(v1.is_archived)
        self.assertTrue(os.path.exists(v1.file.path))  # jamais supprimé du disque
        other = make_employee(self.a, "Autre")
        with self.assertRaises(ValidationError):
            services.upload_document(self.rrh, other, self.cv, upload("c.pdf", PDF_BYTES), replaces=v2)

    def test_scope_and_permissions(self):
        with self.assertRaises(PermissionDenied):
            services.upload_document(self.grh_b, self.emp, self.cv, upload("c.pdf", PDF_BYTES))  # autre entité
        with self.assertRaises(PermissionDenied):
            services.upload_document(self.emp_user, self.emp, self.cv, upload("c.pdf", PDF_BYTES))  # lecture seule
        services.upload_document(self.grh_a, self.emp, self.cv, upload("c.pdf", PDF_BYTES))

    def test_sensitive_category_requires_bank_permission(self):
        with self.assertRaises(PermissionDenied):
            services.upload_document(self.grh_a, self.emp, self.rib, upload("rib.pdf", PDF_BYTES))
        doc = services.upload_document(self.rrh, self.emp, self.rib, upload("rib.pdf", PDF_BYTES))
        with self.assertRaises(PermissionDenied):
            services.open_document(self.grh_a, doc)
        self.assertNotIn(doc, services.current_documents(self.emp, self.grh_a))
        self.assertIn(doc, services.current_documents(self.emp, self.rrh))

    def test_open_document_is_authorised_and_audited(self):
        doc = services.upload_document(self.rrh, self.emp, self.cv, upload("c.pdf", PDF_BYTES), title="CV")
        for ok_user in (self.rrh, self.grh_a, self.emp_user):  # l'employé voit ses propres pièces non sensibles
            handle = services.open_document(ok_user, doc)
            self.assertEqual(handle.read(), PDF_BYTES)
            handle.close()
        with self.assertRaises(PermissionDenied):
            services.open_document(self.grh_b, doc)
        self.assertEqual(AuditLog.objects.filter(action="event", object_repr__startswith="Téléchargement").count(), 3)


class DocumentViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.a = make_entity("a", "A")
        cls.emp = make_employee(cls.a, "Docs")
        cls.cv = DocumentCategory.objects.get(code="cv")
        cls.rrh = make_user("rrh@esa.test", [("RRH", "global", None)])
        cls.other = make_user("other@esa.test", [("EMP", "self", None)])

    def setUp(self):
        ctx = temp_private_storage()
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.doc = services.upload_document(self.rrh, self.emp, self.cv, upload("cv.pdf", PDF_BYTES), title="CV")

    def test_download_view_serves_attachment_with_nosniff(self):
        self.client.force_login(self.rrh)
        r = self.client.get(reverse("employees:document_download", args=[self.emp.pk, self.doc.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertIn("attachment", r["Content-Disposition"])
        self.assertEqual(r["X-Content-Type-Options"], "nosniff")
        self.assertEqual(b"".join(r.streaming_content), PDF_BYTES)

    def test_download_denied_for_unauthorised_and_anonymous(self):
        url = reverse("employees:document_download", args=[self.emp.pk, self.doc.pk])
        self.assertEqual(self.client.get(url).status_code, 302)  # anonyme → connexion
        self.client.force_login(self.other)  # employé sans lien avec ce dossier
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_no_public_url_for_private_files(self):
        self.client.force_login(self.rrh)
        self.assertEqual(self.client.get("/media/" + self.doc.file.name).status_code, 404)

    def test_upload_view_rejects_disguised_executable(self):
        self.client.force_login(self.rrh)
        r = self.client.post(
            reverse("employees:document_upload", args=[self.emp.pk]),
            {"category": self.cv.pk, "file": upload("malware.pdf", b"MZ\x90\x00evil")}, follow=True,
        )
        self.assertContains(r, "ne correspond pas")
        self.assertEqual(self.emp.documents.count(), 1)  # seul le document initial
