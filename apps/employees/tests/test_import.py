import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts.tests.factories import (
    make_department, make_employee, make_entity, make_user, seed, temp_private_storage, xlsx_table,
)
from apps.core.context import override_context
from apps.employees import imports
from apps.employees.models import Employee, ImportBatch, ImportRow

HEADERS = ["Nom", "Prénoms", "Date de naissance", "Sexe", "N° CNSS", "Email", "Département", "Poste", "Date d'embauche", "Type de contrat"]


def make_batch(user, entity, rows, name="employes.xlsx", default_type="permanent"):
    batch = ImportBatch(entity=entity, original_name=name, default_worker_type=default_type)
    batch.file = SimpleUploadedFile(name, xlsx_table([HEADERS] + rows))
    with override_context(user=user):
        batch.save()
    return batch


class ImportTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.a, cls.b = make_entity("a", "A"), make_entity("b", "B")
        cls.compta = make_department(cls.a, "Comptabilité")
        cls.rrh = make_user("rrh@esa.test", [("RRH", "global", None)])
        cls.grh_a = make_user("grha@esa.test", [("GRH", "entity", cls.a)])
        cls.grh_b = make_user("grhb@esa.test", [("GRH", "entity", cls.b)])

    def setUp(self):
        ctx = temp_private_storage()
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def preview(self, rows, user=None, **kw):
        batch = make_batch(user or self.rrh, self.a, rows, **kw)
        headers, _ = imports.read_table(batch)
        imports.build_preview(batch, imports.suggest_mapping(headers))
        return batch

    def row(self, batch, n):
        return batch.rows.get(row_number=n)


class ParsingTests(ImportTestBase):
    def test_read_table_and_automatic_mapping(self):
        batch = make_batch(self.rrh, self.a, [["Doe", "Jane", "1990-05-12", "F", "C1", "j@x.bj", "Comptabilité", "Comptable", "2024-01-02", "CDI"]])
        headers, rows = imports.read_table(batch)
        self.assertEqual(headers, HEADERS)
        self.assertEqual(len(rows), 1)
        mapping = imports.suggest_mapping(headers)
        self.assertEqual(set(mapping.values()), {
            "last_name", "first_names", "birth_date", "sex", "cnss_number", "email", "department", "position", "hire_date", "worker_type",
        })

    def test_csv_is_supported(self):
        batch = ImportBatch(entity=self.a, original_name="liste.csv")
        batch.file = SimpleUploadedFile("liste.csv", "Nom;Prénoms\nKoné;Awa\nDiallo;Ibrahim\n".encode("utf-8"))
        batch.save()
        headers, rows = imports.read_table(batch)
        self.assertEqual((headers, len(rows)), (["Nom", "Prénoms"], 2))

    def test_dates_in_all_supported_formats(self):
        for text, expected in (("2024-03-05", datetime.date(2024, 3, 5)), ("05/03/2024", datetime.date(2024, 3, 5)),
                               ("05-03-2024", datetime.date(2024, 3, 5)), ("05.03.2024", datetime.date(2024, 3, 5)),
                               ("45356", datetime.date(2024, 3, 5)), ("n'importe quoi", None), ("", None)):
            self.assertEqual(imports.parse_date(text), expected, text)

    @override_settings(IMPORT_MAX_ROWS=2)
    def test_row_limit(self):
        batch = make_batch(self.rrh, self.a, [["A", "a"], ["B", "b"], ["C", "c"]])
        with self.assertRaises(ValidationError):
            imports.read_table(batch)

    def test_corrupt_file_is_refused_cleanly(self):
        batch = ImportBatch(entity=self.a, original_name="casse.xlsx")
        batch.file = SimpleUploadedFile("casse.xlsx", b"PK\x03\x04 pas un vrai classeur")
        batch.save()
        with self.assertRaises(ValidationError):
            imports.read_table(batch)


class PreviewTests(ImportTestBase):
    def test_row_statuses(self):
        make_employee(self.a, "Existant", "Paul", cnss_number="CNSS-9", email="paul@x.bj")
        batch = self.preview([
            ["Koné", "Awa", "1990-05-12", "F", "CNSS-1", "awa@x.bj", "Comptabilité", "Comptable", "2024-01-02", "CDI"],  # 2 : valide
            ["", "Sans nom", "", "", "", "", "", "", "", ""],  # 3 : erreur (nom manquant)
            ["Diallo", "Ibra", "date bizarre", "X", "", "pas-un-email", "Service inconnu", "", "", ""],  # 4 : avertissements
            ["Autre", "Paul", "", "", "CNSS-9", "", "", "", "", ""],  # 5 : doublon (CNSS)
            ["Typo", "Type", "", "", "", "", "", "", "", "Chauffeur"],  # 6 : type inconnu
            ["Koné", "Awa", "", "", "CNSS-1", "", "", "", "", ""],  # 7 : doublon dans le fichier
        ])
        status = {r.row_number: r.status for r in batch.rows.all()}
        self.assertEqual(status, {2: "ok", 3: "error", 4: "warning", 5: "duplicate", 6: "error", 7: "error"})
        r4 = self.row(batch, 4)
        self.assertEqual(len(r4.warnings), 4)  # date, sexe, email, département
        self.assertNotIn("email", r4.data)
        self.assertEqual(self.row(batch, 2).data["department_id"], self.compta.pk)
        self.assertIn("ligne 2", " ".join(self.row(batch, 7).errors))
        self.assertEqual(self.row(batch, 5).duplicate_of.last_name, "Existant")
        self.assertEqual(self.row(batch, 5).decision, "skip")
        self.assertEqual(batch.summary["total"], 6)

    def test_default_worker_type_applies_only_when_blank(self):
        batch = self.preview([["A", "a", "", "", "", "", "", "", "", ""], ["B", "b", "", "", "", "", "", "", "", "CDD"]], default_type="consultant")
        self.assertEqual(self.row(batch, 2).data["worker_type"], "consultant")
        self.assertEqual(self.row(batch, 3).data["worker_type"], "cdd")

    def test_duplicate_by_identity_and_homonym_warning(self):
        make_employee(self.a, "Martin", "Luc", birth_date=datetime.date(1985, 1, 1))
        batch = self.preview([
            ["martin", "LUC", "01/01/1985", "", "", "", "", "", "", ""],  # même identité → doublon
            ["Martin", "Luc", "1999-09-09", "", "", "", "", "", "", ""],  # homonyme seulement → avertissement
        ])
        self.assertEqual(self.row(batch, 2).status, "duplicate")
        self.assertEqual(self.row(batch, 3).status, "warning")
        self.assertIn("Homonyme", self.row(batch, 3).warnings[0])

    def test_archived_employees_still_count_as_duplicates(self):
        e = make_employee(self.a, "Ancien", "Jean", matricule="OLD-1")
        e.archive()
        # même nom sans clé forte : simple homonyme (avertissement), pas un doublon
        homonym = self.preview([["Ancien", "Jean", "", "", "", "", "", "", "", ""]]).rows.get()
        self.assertEqual(homonym.status, "warning")
        # même matricule qu'un dossier archivé : doublon, signalé comme archivé
        b = ImportBatch(entity=self.a, original_name="m.xlsx")
        b.file = SimpleUploadedFile("m.xlsx", xlsx_table([["Matricule", "Nom", "Prénoms"], ["OLD-1", "X", "Y"]]))
        b.save()
        imports.build_preview(b, imports.suggest_mapping(imports.read_table(b)[0]))
        row = b.rows.get()
        self.assertEqual(row.status, "duplicate")
        self.assertIn("archivé", " ".join(row.warnings))

    def test_mapping_validation(self):
        batch = make_batch(self.rrh, self.a, [["A", "a"]])
        with self.assertRaises(ValidationError):
            imports.build_preview(batch, {"0": "last_name"})  # prénoms non associés
        with self.assertRaises(ValidationError):
            imports.build_preview(batch, {"0": "last_name", "1": "last_name"})  # champ en double
        self.assertEqual(Employee.objects.count(), 0)  # rien n'est écrit en prévisualisation


class CommitTests(ImportTestBase):
    def commit(self, batch, user=None, decisions=None):
        if decisions:
            imports.set_decisions(batch, decisions)
        with override_context(user=user or self.rrh):
            return imports.commit_batch(user or self.rrh, batch)

    def test_creates_valid_rows_skips_duplicates_and_errors(self):
        make_employee(self.a, "Existant", "Paul", cnss_number="CNSS-9")
        batch = self.preview([
            ["Koné", "Awa", "1990-05-12", "F", "CNSS-1", "awa@x.bj", "Comptabilité", "Comptable", "2024-01-02", "CDI"],
            ["", "Sans nom", "", "", "", "", "", "", "", ""],
            ["Autre", "Paul", "", "", "CNSS-9", "", "", "", "", ""],
        ])
        before = Employee.objects.count()
        self.commit(batch)
        self.assertEqual(Employee.objects.count(), before + 1)
        awa = Employee.objects.get(last_name="Koné")
        self.assertEqual((awa.home_entity, awa.department, awa.worker_type, awa.birth_date), (self.a, self.compta, "cdi", datetime.date(1990, 5, 12)))
        self.assertTrue(awa.matricule)
        outcomes = {r.row_number: r.outcome for r in batch.rows.all()}
        self.assertEqual(outcomes, {2: "created", 3: "skipped", 4: "skipped"})
        batch.refresh_from_db()
        self.assertEqual((batch.status, batch.summary["created"], batch.summary["skipped"]), ("committed", 1, 2))
        self.assertFalse(batch.file)  # le fichier source est supprimé

    def test_existing_data_is_never_overwritten(self):
        existing = make_employee(self.a, "Existant", "Paul", cnss_number="CNSS-9", phone="+229 111", position="Directeur")
        batch = self.preview([["Existant", "Paul", "1980-02-02", "M", "CNSS-9", "paul@x.bj", "", "Stagiaire", "", ""]])
        row = batch.rows.get()
        self.assertEqual(row.status, "duplicate")
        self.assertEqual(row.diff["conflicts"]["position"], ["Directeur", "Stagiaire"])
        self.commit(batch)  # décision par défaut : ignorer
        existing.refresh_from_db()
        self.assertEqual((existing.position, existing.phone, existing.email, existing.birth_date), ("Directeur", "+229 111", "", None))
        self.assertEqual(batch.rows.get().outcome, "skipped")

    def test_fill_blanks_completes_only_empty_fields(self):
        existing = make_employee(self.a, "Existant", "Paul", cnss_number="CNSS-9", position="Directeur")
        batch = self.preview([["Existant", "Paul", "1980-02-02", "M", "CNSS-9", "paul@x.bj", "Comptabilité", "Stagiaire", "", ""]])
        row = batch.rows.get()
        self.commit(batch, decisions={row.pk: "fill_blanks"})
        existing.refresh_from_db()
        self.assertEqual(existing.position, "Directeur")  # champ rempli : jamais modifié
        self.assertEqual((existing.birth_date, existing.email, existing.sex, existing.department), (datetime.date(1980, 2, 2), "paul@x.bj", "M", self.compta))
        row.refresh_from_db()
        self.assertEqual(row.outcome, "filled")
        self.assertNotIn("position", row.outcome_detail)

    def test_fill_blanks_rechecks_fields_filled_since_preview(self):
        existing = make_employee(self.a, "Existant", "Paul", cnss_number="CNSS-9")
        batch = self.preview([["Existant", "Paul", "", "", "CNSS-9", "", "", "Stagiaire", "", ""]])
        existing.position = "Saisi entre-temps"
        existing.save()
        row = batch.rows.get()
        self.commit(batch, decisions={row.pk: "fill_blanks"})
        existing.refresh_from_db()
        self.assertEqual(existing.position, "Saisi entre-temps")

    def test_row_that_became_duplicate_after_preview_is_skipped(self):
        batch = self.preview([["Neuf", "Ligne", "", "", "CNSS-5", "", "", "", "", ""]])
        make_employee(self.a, "Concurrent", "Dossier", cnss_number="CNSS-5")  # créé après la prévisualisation
        self.commit(batch)
        self.assertFalse(Employee.objects.filter(last_name="Neuf").exists())
        self.assertIn("doublon", batch.rows.get().outcome_detail.lower())

    def test_one_failing_row_does_not_block_the_others(self):
        batch = self.preview([["Bon", "Un", "", "", "", "", "", "", "", ""], ["Bon", "Deux", "", "", "", "", "", "", "", ""]])
        r2 = self.row(batch, 3)
        r2.data["hire_date"] = "1900-01-01"
        r2.data["birth_date"] = "2000-01-01"
        r2.save()
        # provoque un échec de validation sur la ligne 3 : date de sortie antérieure impossible → on force une valeur invalide
        r2.data["last_name"] = "X" * 500
        r2.save()
        self.commit(batch)
        outcomes = {r.row_number: r.outcome for r in batch.rows.all()}
        self.assertEqual(outcomes[2], "created")
        self.assertEqual(outcomes[3], "skipped")
        self.assertTrue(Employee.objects.filter(first_names="Un").exists())

    def test_decisions_are_validated(self):
        batch = self.preview([["Valide", "Ligne", "", "", "", "", "", "", "", ""], ["", "Erreur", "", "", "", "", "", "", "", ""]])
        ok_row, err_row = self.row(batch, 2), self.row(batch, 3)
        with self.assertRaises(ValidationError):
            imports.set_decisions(batch, {err_row.pk: "create"})  # une erreur ne peut pas être importée
        with self.assertRaises(ValidationError):
            imports.set_decisions(batch, {ok_row.pk: "fill_blanks"})  # pas de doublon à compléter
        imports.set_decisions(batch, {ok_row.pk: "skip"})
        self.commit(batch)
        self.assertEqual(Employee.objects.count(), 0)

    def test_permissions_scope_and_state(self):
        batch = self.preview([["Valide", "Ligne", "", "", "", "", "", "", "", ""]])
        with self.assertRaises(PermissionDenied):
            imports.commit_batch(self.grh_b, batch)  # GRH de l'entité B ne peut pas importer dans A
        self.commit(batch)
        with self.assertRaises(ValidationError):
            self.commit(batch)  # déjà importé : pas de double import

    def test_import_is_audited_with_user(self):
        from apps.audit.models import AuditLog

        batch = self.preview([["Tracé", "Ligne", "", "", "", "", "", "", "", ""]])
        self.commit(batch)
        e = Employee.objects.get(last_name="Tracé")
        entry = AuditLog.objects.get(model="employees.Employee", object_id=e.pk, action="create")
        self.assertEqual(entry.user, self.rrh)

    def test_reject_discards_file_and_creates_nothing(self):
        batch = self.preview([["Rejeté", "Ligne", "", "", "", "", "", "", "", ""]])
        imports.reject_batch(batch)
        batch.refresh_from_db()
        self.assertEqual((batch.status, bool(batch.file)), ("rejected", False))
        self.assertEqual(Employee.objects.count(), 0)


class ImportViewFlowTests(ImportTestBase):
    def test_full_flow_through_views(self):
        self.client.force_login(self.rrh)
        content = xlsx_table([HEADERS, ["Koné", "Awa", "1990-05-12", "F", "C-1", "awa@x.bj", "Comptabilité", "Comptable", "2024-01-02", "CDI"],
                              ["Diallo", "Ibra", "", "", "", "", "", "", "", ""]])
        r = self.client.post(reverse("employees:import_upload"), {
            "entity": self.a.pk, "default_worker_type": "permanent", "file": SimpleUploadedFile("liste.xlsx", content),
        })
        batch = ImportBatch.objects.get()
        self.assertRedirects(r, reverse("employees:import_mapping", args=[batch.pk]))
        page = self.client.get(reverse("employees:import_mapping", args=[batch.pk]))
        self.assertContains(page, "Correspondance des colonnes")
        post = {f"col_{c['index']}": c["selected"] for c in page.context["columns"]}
        r = self.client.post(reverse("employees:import_mapping", args=[batch.pk]), post)
        self.assertRedirects(r, reverse("employees:import_preview", args=[batch.pk]))
        prev = self.client.get(reverse("employees:import_preview", args=[batch.pk]))
        self.assertContains(prev, "KONÉ")
        self.assertEqual(Employee.objects.count(), 0)  # prévisualisation : rien en base
        no_confirm = self.client.post(reverse("employees:import_preview", args=[batch.pk]), {"action": "commit"}, follow=True)
        self.assertContains(no_confirm, "confirmation")
        self.assertEqual(Employee.objects.count(), 0)
        r = self.client.post(reverse("employees:import_preview", args=[batch.pk]), {"action": "commit", "confirm": "on"})
        self.assertRedirects(r, reverse("employees:import_report", args=[batch.pk]))
        self.assertEqual(Employee.objects.count(), 2)
        report = self.client.get(reverse("employees:import_report", args=[batch.pk]))
        self.assertContains(report, "Dossiers créés")
        csv_resp = self.client.get(reverse("employees:import_report_csv", args=[batch.pk]))
        self.assertIn("text/csv", csv_resp["Content-Type"])
        self.assertIn("created", csv_resp.content.decode("utf-8-sig"))

    def test_upload_rejects_bad_files(self):
        self.client.force_login(self.rrh)
        for name, content in (("virus.exe", b"MZ"), ("faux.xlsx", b"pas un zip"), ("vide.xlsx", b"")):
            r = self.client.post(reverse("employees:import_upload"), {
                "entity": self.a.pk, "default_worker_type": "permanent", "file": SimpleUploadedFile(name, content),
            })
            self.assertEqual(r.status_code, 200, name)
        self.assertEqual(ImportBatch.objects.count(), 0)

    def test_only_the_author_can_access_a_batch(self):
        batch = make_batch(self.rrh, self.a, [["A", "a"]])
        other = make_user("autre@esa.test", [("RRH", "global", None)])
        self.client.force_login(other)
        for name in ("import_mapping", "import_preview", "import_report", "import_report_csv"):
            self.assertEqual(self.client.get(reverse(f"employees:{name}", args=[batch.pk])).status_code, 404, name)

    def test_users_without_create_permission_are_denied(self):
        self.client.force_login(make_user("emp@esa.test", [("EMP", "self", None)]))
        self.assertEqual(self.client.get(reverse("employees:import_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("employees:import_upload")).status_code, 403)

    def test_entity_choice_is_limited_to_scope(self):
        self.client.force_login(self.grh_a)
        page = self.client.get(reverse("employees:import_upload"))
        self.assertEqual(list(page.context["form"].fields["entity"].queryset), [self.a])

    def test_csv_export_neutralises_formula_injection(self):
        batch = self.preview([["@cmd", "+x", "", "", "", "", "", "", "", ""]])  # « =… » serait écrit comme formule par Excel
        self.client.force_login(self.rrh)
        imports.set_decisions(batch, {})
        with override_context(user=self.rrh):
            imports.commit_batch(self.rrh, batch)
        text = self.client.get(reverse("employees:import_report_csv", args=[batch.pk])).content.decode("utf-8-sig")
        self.assertNotIn(";@cmd", text)
        self.assertIn("'@cmd", text)
        self.assertIn("'+x", text)
