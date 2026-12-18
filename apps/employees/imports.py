"""Importation massive d'employés depuis Excel (.xlsx) ou CSV.

Étapes : fichier reçu → correspondance des colonnes → prévisualisation (validation, doublons) → décision de
l'utilisateur → importation atomique → rapport. Règle absolue : aucune donnée existante n'est jamais écrasée.
Au pire, l'utilisateur peut choisir, doublon par doublon, de COMPLÉTER les champs VIDES d'un dossier existant.
"""
import csv
import datetime
import io
import re
import unicodedata

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone

from apps.accounts import rbac

from . import services
from .models import Employee, ImportBatch, ImportRow, Sex, WorkerType

# clé -> (libellé, obligatoire)
FIELDS = {
    "matricule": ("Matricule", False),
    "last_name": ("Nom", True),
    "first_names": ("Prénoms", True),
    "birth_date": ("Date de naissance", False),
    "birth_place": ("Lieu de naissance", False),
    "sex": ("Sexe", False),
    "nationality": ("Nationalité", False),
    "address": ("Adresse", False),
    "phone": ("Téléphone", False),
    "email": ("Email", False),
    "cnss_number": ("N° CNSS", False),
    "department": ("Département / service", False),
    "job_function": ("Fonction", False),
    "position": ("Poste occupé", False),
    "hire_date": ("Date d'embauche", False),
    "worker_type": ("Type de collaborateur", False),
    "professional_status": ("Statut professionnel", False),
}
MAX_LEN = {
    "matricule": 30, "last_name": 120, "first_names": 150, "birth_place": 120, "nationality": 80, "phone": 40,
    "cnss_number": 40, "job_function": 120, "position": 120, "professional_status": 80,
}

SYNONYMS = {
    "matricule": ["matricule", "mat", "n matricule", "numero matricule", "id employe", "code employe"],
    "last_name": ["nom", "noms", "nom de famille", "last name", "surname", "nom employe"],
    "first_names": ["prenoms", "prenom", "first name", "firstname", "given name"],
    "birth_date": ["date de naissance", "naissance", "date naissance", "ne le", "birth date", "dob"],
    "birth_place": ["lieu de naissance", "lieu naissance", "ne a"],
    "sex": ["sexe", "genre", "sex", "gender"],
    "nationality": ["nationalite", "nationality", "pays"],
    "address": ["adresse", "domicile", "residence", "address"],
    "phone": ["telephone", "tel", "n tel", "numero de telephone", "contact", "mobile", "phone"],
    "email": ["email", "e mail", "mail", "adresse email", "courriel"],
    "cnss_number": ["cnss", "n cnss", "numero cnss", "num cnss", "n securite sociale", "numero securite sociale"],
    "department": ["departement", "service", "direction", "departement service", "dept"],
    "job_function": ["fonction", "profession", "titre"],
    "position": ["poste", "poste occupe", "intitule du poste", "position", "emploi"],
    "hire_date": ["date d embauche", "date embauche", "embauche", "date d entree", "date entree", "date de recrutement", "hire date"],
    "worker_type": ["type de contrat", "type contrat", "contrat", "type de collaborateur", "categorie", "type d employe", "nature du contrat"],
    "professional_status": ["statut professionnel", "statut", "categorie professionnelle", "classification"],
}
WORKER_TYPES = {
    "permanent": WorkerType.PERMANENT, "employe permanent": WorkerType.PERMANENT, "titulaire": WorkerType.PERMANENT,
    "cdi": WorkerType.CDI, "employe en cdi": WorkerType.CDI,
    "cdd": WorkerType.CDD, "employe en cdd": WorkerType.CDD,
    "stagiaire": WorkerType.INTERN, "stage": WorkerType.INTERN,
    "consultant": WorkerType.CONSULTANT,
    "portage": WorkerType.PORTAGE, "portage salarial": WorkerType.PORTAGE, "collaborateur en portage": WorkerType.PORTAGE,
    "interimaire": WorkerType.TEMP, "interim": WorkerType.TEMP,
    "prestataire": WorkerType.CONTRACTOR, "prestataire externe": WorkerType.CONTRACTOR,
}


def norm(value):
    """Minuscules, sans accents ni ponctuation, espaces réduits : base de toutes les comparaisons."""
    text = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


# --- Lecture du fichier -----------------------------------------------------------------------------------------

def _cell(value):
    if value is None:
        return ""
    if isinstance(value, datetime.datetime):
        return value.date().isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def read_table(batch):
    """Retourne ``(en-têtes, lignes)`` ; lève ``ValidationError`` si le fichier est inexploitable ou trop gros."""
    limit = settings.IMPORT_MAX_ROWS
    batch.file.open("rb")
    try:
        if batch.original_name.lower().endswith(".csv"):
            raw = batch.file.read()
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("latin-1")
            try:
                dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
            except csv.Error:
                dialect = csv.excel
            table = [[_cell(c) for c in row] for row in csv.reader(io.StringIO(text), dialect)]
        else:
            from openpyxl import load_workbook

            try:
                wb = load_workbook(batch.file, read_only=True, data_only=True)
            except Exception as exc:  # fichier corrompu, mot de passe, format invalide
                raise ValidationError("Impossible de lire ce fichier Excel (corrompu ou protégé).") from exc
            ws = wb.worksheets[0]
            table = []
            for row in ws.iter_rows(values_only=True):
                table.append([_cell(c) for c in row])
                if len(table) > limit + 50:
                    break
            wb.close()
    finally:
        batch.file.close()
    table = [r for r in table if any(c for c in r)]
    if len(table) < 2:
        raise ValidationError("Le fichier ne contient ni en-têtes ni données.")
    headers, rows = table[0], table[1:]
    if len(rows) > limit:
        raise ValidationError(f"Trop de lignes ({len(rows)}). Maximum : {limit} par importation.")
    return [h or f"Colonne {i + 1}" for i, h in enumerate(headers)], rows


def suggest_mapping(headers):
    """Associe automatiquement les colonnes reconnues (indice de colonne → champ). Chaque champ n'est associé qu'une fois."""
    lookup = {}
    for key, names in SYNONYMS.items():
        for name in names:
            lookup.setdefault(name, key)
    mapping, used = {}, set()
    for idx, header in enumerate(headers):
        key = lookup.get(norm(header))
        if key and key not in used:
            mapping[str(idx)] = key
            used.add(key)
    return mapping


# --- Normalisation des valeurs ------------------------------------------------------------------------------------

def parse_date(text):
    text = (text or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y"):
        try:
            return datetime.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    if re.fullmatch(r"\d{5}", text):  # numéro de série Excel
        try:
            return datetime.date(1899, 12, 30) + datetime.timedelta(days=int(text))
        except (ValueError, OverflowError):
            return None
    return None


def _clean_text(value):
    return re.sub(r"\s+", " ", value or "").strip()


def validate_row(raw_by_field, departments):
    """Normalise et valide une ligne. Retourne ``(data, errors, warnings)``. Rien n'est écrit en base."""
    data, errors, warnings = {}, [], []
    for key, value in raw_by_field.items():
        value = _clean_text(value) if key != "address" else (value or "").strip()
        if not value:
            continue
        if key in ("birth_date", "hire_date"):
            d = parse_date(value)
            if d is None:
                warnings.append(f"{FIELDS[key][0]} illisible (« {value} ») : valeur ignorée.")
            else:
                data[key] = d.isoformat()
        elif key == "sex":
            n = norm(value)
            if n in ("m", "h", "masculin", "homme", "male"):
                data[key] = Sex.MALE
            elif n in ("f", "feminin", "femme", "female"):
                data[key] = Sex.FEMALE
            else:
                warnings.append(f"Sexe non reconnu (« {value} ») : valeur ignorée.")
        elif key == "email":
            try:
                validate_email(value)
                data[key] = value.lower()
            except ValidationError:
                warnings.append(f"Email invalide (« {value} ») : valeur ignorée.")
        elif key == "worker_type":
            code = WORKER_TYPES.get(norm(value))
            if code is None:
                errors.append(f"Type de collaborateur non reconnu : « {value} ».")
            else:
                data[key] = code
        elif key == "department":
            dept = departments.get(norm(value))
            data["department"] = value
            if dept is None:
                warnings.append(f"Département « {value} » introuvable dans l'entité : laissé vide.")
            else:
                data["department_id"] = dept
        else:
            limit = MAX_LEN.get(key)
            if limit and len(value) > limit:
                errors.append(f"{FIELDS[key][0]} trop long (maximum {limit} caractères).")
            else:
                data[key] = value
    for key, (label, required) in FIELDS.items():
        if required and not data.get(key):
            errors.append(f"{label} obligatoire.")
    return data, errors, warnings


# --- Détection des doublons ---------------------------------------------------------------------------------------

class DuplicateIndex:
    """Index des dossiers existants (archivés inclus) pour détecter les doublons sur clés fortes."""

    def __init__(self):
        self.by_matricule, self.by_cnss, self.by_email, self.by_identity, self.by_name = {}, {}, {}, {}, {}
        for e in Employee.all_objects.all():
            self.by_matricule[norm(e.matricule)] = e
            if e.cnss_number:
                self.by_cnss[norm(e.cnss_number)] = e
            if e.email:
                self.by_email[e.email.lower()] = e
            name = (norm(e.last_name), norm(e.first_names))
            if e.birth_date:
                self.by_identity[name + (e.birth_date.isoformat(),)] = e
            self.by_name.setdefault(name, []).append(e)

    def find(self, data):
        """Retourne ``(dossier existant, raison)`` sur clé forte, ou ``(None, "")``."""
        if data.get("matricule") and norm(data["matricule"]) in self.by_matricule:
            return self.by_matricule[norm(data["matricule"])], "même matricule"
        if data.get("cnss_number") and norm(data["cnss_number"]) in self.by_cnss:
            return self.by_cnss[norm(data["cnss_number"])], "même numéro CNSS"
        if data.get("email") and data["email"] in self.by_email:
            return self.by_email[data["email"]], "même email"
        name = (norm(data.get("last_name")), norm(data.get("first_names")))
        if data.get("birth_date") and name + (data["birth_date"],) in self.by_identity:
            return self.by_identity[name + (data["birth_date"],)], "même nom, prénoms et date de naissance"
        return None, ""

    def homonyms(self, data):
        return self.by_name.get((norm(data.get("last_name")), norm(data.get("first_names"))), [])


FILLABLE = [
    "birth_date", "birth_place", "sex", "nationality", "address", "phone", "email", "cnss_number",
    "job_function", "position", "hire_date", "professional_status",
]


def _compute_diff(existing, data):
    """Champs vides du dossier existant que la ligne peut compléter, et conflits (jamais appliqués)."""
    fill, conflicts = {}, {}
    for field in FILLABLE:
        new = data.get(field)
        if not new:
            continue
        current = getattr(existing, field)
        current = current.isoformat() if isinstance(current, datetime.date) else (current or "")
        if not current:
            fill[field] = new
        elif current != new:
            conflicts[field] = [current, new]
    if data.get("department_id") and not existing.department_id and existing.home_entity_id:
        fill["department_id"] = data["department_id"]
    return {"fill": fill, "conflicts": conflicts}


# --- Cycle de vie du lot ------------------------------------------------------------------------------------------

def _departments_of(entity):
    from apps.core.models import Department

    return {norm(d.name): d.pk for d in Department.objects.filter(entity=entity)}


@transaction.atomic
def build_preview(batch, mapping):
    """Construit (ou reconstruit) les lignes validées à partir de la correspondance choisie."""
    mapped_fields = list(mapping.values())
    if len(set(mapped_fields)) != len(mapped_fields):
        raise ValidationError("Un même champ ne peut pas être associé à plusieurs colonnes.")
    missing = [FIELDS[k][0] for k, (_, req) in FIELDS.items() if req and k not in mapped_fields]
    if missing:
        raise ValidationError(f"Colonnes obligatoires non associées : {', '.join(missing)}.")
    headers, rows = read_table(batch)
    departments = _departments_of(batch.entity)
    index = DuplicateIndex()
    batch.rows.all().delete()
    seen = {}
    out = []
    for n, cells in enumerate(rows, start=2):  # n = numéro de ligne dans le fichier (en-têtes en ligne 1)
        raw = {headers[i]: (cells[i] if i < len(cells) else "") for i in range(len(headers))}
        by_field = {field: (cells[int(i)] if int(i) < len(cells) else "") for i, field in mapping.items()}
        data, errors, warnings = validate_row(by_field, departments)
        if "worker_type" not in data and not any("Type de collaborateur" in e for e in errors):
            data["worker_type"] = batch.default_worker_type
        status, dup, diff, decision = ImportRow.RowStatus.OK, None, {}, ImportRow.Decision.CREATE
        if errors:
            status, decision = ImportRow.RowStatus.ERROR, ImportRow.Decision.SKIP
        else:
            keys = [k for k in (
                ("m", norm(data.get("matricule"))) if data.get("matricule") else None,
                ("c", norm(data.get("cnss_number"))) if data.get("cnss_number") else None,
                ("e", data.get("email")) if data.get("email") else None,
            ) if k]
            clash = next((seen[k] for k in keys if k in seen), None)
            if clash:
                status, decision = ImportRow.RowStatus.ERROR, ImportRow.Decision.SKIP
                errors.append(f"Doublon dans le fichier (même valeur qu'à la ligne {clash}).")
            else:
                for k in keys:
                    seen[k] = n
                dup, reason = index.find(data)
                if dup is not None:
                    status, decision = ImportRow.RowStatus.DUPLICATE, ImportRow.Decision.SKIP
                    diff = _compute_diff(dup, data)
                    warnings.append(f"Dossier existant détecté ({reason}) : {dup}" + (" [archivé]" if dup.is_archived else ""))
                else:
                    homonyms = index.homonyms(data)
                    if homonyms:
                        warnings.append(f"Homonyme possible : {homonyms[0]}. Vérifiez qu'il ne s'agit pas de la même personne.")
                    if warnings:
                        status = ImportRow.RowStatus.WARNING
        out.append(ImportRow(
            batch=batch, row_number=n, raw=raw, data=data, status=status, errors=errors, warnings=warnings,
            duplicate_of=dup, diff=diff, decision=decision,
        ))
    ImportRow.objects.bulk_create(out)
    batch.mapping = mapping
    batch.status = ImportBatch.Status.PREVIEWED
    batch.summary = summarize(batch)
    batch.save(update_fields=["mapping", "status", "summary", "updated_at"])
    return batch


def summarize(batch):
    rows = list(batch.rows.values_list("status", "decision", "outcome"))
    return {
        "total": len(rows),
        "ok": sum(1 for s, *_ in rows if s == "ok"),
        "warning": sum(1 for s, *_ in rows if s == "warning"),
        "error": sum(1 for s, *_ in rows if s == "error"),
        "duplicate": sum(1 for s, *_ in rows if s == "duplicate"),
        "to_create": sum(1 for s, d, _ in rows if d == "create" and s in ("ok", "warning")),
        "to_fill": sum(1 for s, d, _ in rows if d == "fill_blanks" and s == "duplicate"),
        "created": sum(1 for *_, o in rows if o == "created"),
        "filled": sum(1 for *_, o in rows if o == "filled"),
        "skipped": sum(1 for *_, o in rows if o == "skipped"),
    }


@transaction.atomic
def set_decisions(batch, decisions):
    """``decisions`` : ``{row_id: 'create'|'skip'|'fill_blanks'}``. Les décisions incohérentes sont refusées."""
    if batch.status != ImportBatch.Status.PREVIEWED:
        raise ValidationError("Cet import n'est plus modifiable.")
    for row in batch.rows.filter(pk__in=list(decisions)):
        wanted = decisions[row.pk]
        allowed = {
            ImportRow.RowStatus.OK: {"create", "skip"}, ImportRow.RowStatus.WARNING: {"create", "skip"},
            ImportRow.RowStatus.DUPLICATE: {"skip", "fill_blanks"}, ImportRow.RowStatus.ERROR: {"skip"},
        }[row.status]
        if wanted not in allowed:
            raise ValidationError(f"Ligne {row.row_number} : décision « {wanted} » impossible pour une ligne {row.get_status_display().lower()}.")
        row.decision = wanted
        row.save(update_fields=["decision"])
    batch.summary = summarize(batch)
    batch.save(update_fields=["summary", "updated_at"])


def _date(value):
    return datetime.date.fromisoformat(value) if value else None


def _row_fields(data):
    fields = {k: v for k, v in data.items() if k in FIELDS and k not in ("department", "birth_date", "hire_date")}
    fields["birth_date"] = _date(data.get("birth_date"))
    fields["hire_date"] = _date(data.get("hire_date"))
    if data.get("department_id"):
        from apps.core.models import Department

        fields["department"] = Department.objects.filter(pk=data["department_id"]).first()
    return fields


@transaction.atomic
def commit_batch(actor, batch):
    """Importe les lignes décidées. Chaque ligne est isolée : une erreur n'empêche pas les autres et est reportée."""
    if batch.status != ImportBatch.Status.PREVIEWED:
        raise ValidationError("Cet import n'est pas prêt à être validé.")
    rbac.require(actor, "employees.create", Employee(home_entity=batch.entity))
    index = DuplicateIndex()  # recalculé : des dossiers ont pu être créés depuis la prévisualisation
    for row in batch.rows.select_related("duplicate_of"):
        outcome, detail = "skipped", ""
        if row.status == ImportRow.RowStatus.ERROR:
            detail = "Erreur de validation : " + " ".join(row.errors)
        elif row.decision == ImportRow.Decision.SKIP:
            detail = "Doublon ignoré." if row.status == ImportRow.RowStatus.DUPLICATE else "Ignorée par l'utilisateur."
        elif row.decision == ImportRow.Decision.CREATE:
            dup, reason = index.find(row.data)
            if dup is not None:
                detail = f"Devenu doublon depuis la prévisualisation ({reason}) : ignorée."
            else:
                try:
                    with transaction.atomic():
                        fields = _row_fields(row.data)
                        emp = services.create_employee(actor, home_entity=batch.entity, **fields)
                    row.created_employee = emp
                    outcome, detail = "created", emp.matricule
                    index.by_matricule[norm(emp.matricule)] = emp
                    if emp.cnss_number:
                        index.by_cnss[norm(emp.cnss_number)] = emp
                    if emp.email:
                        index.by_email[emp.email.lower()] = emp
                except ValidationError as exc:
                    detail = "Refusée : " + " ".join(exc.messages)
        elif row.decision == ImportRow.Decision.FILL_BLANKS and row.duplicate_of is not None:
            target = Employee.all_objects.get(pk=row.duplicate_of_id)
            try:
                if target.is_archived:
                    raise ValidationError("Le dossier existant est archivé : restaurez-le d'abord.")
                changes = {}
                for field, value in row.diff.get("fill", {}).items():
                    attr = "department_id" if field == "department_id" else field
                    current = getattr(target, attr)
                    if current in (None, ""):  # re-contrôle : on ne remplit jamais un champ devenu non vide
                        changes[field] = value
                if not changes:
                    detail = "Rien à compléter."
                else:
                    kwargs = {}
                    for field, value in changes.items():
                        if field in ("birth_date", "hire_date"):
                            kwargs[field] = _date(value)
                        elif field == "department_id":
                            from apps.core.models import Department

                            kwargs["department"] = Department.objects.get(pk=value)
                        else:
                            kwargs[field] = value
                    with transaction.atomic():
                        services.update_employee(actor, target, **kwargs)
                    outcome, detail = "filled", f"Champs complétés : {', '.join(sorted(changes))}"
            except ValidationError as exc:
                detail = "Refusée : " + " ".join(exc.messages)
            except PermissionDenied:
                detail = "Refusée : droits insuffisants sur ce dossier."
        row.outcome, row.outcome_detail = outcome, detail[:255]
        row.save(update_fields=["outcome", "outcome_detail", "created_employee"])
    batch.summary = summarize(batch)
    batch.status = ImportBatch.Status.COMMITTED
    batch.committed_at = timezone.now()
    batch.save(update_fields=["summary", "status", "committed_at", "updated_at"])
    _discard_file(batch)
    return batch


def reject_batch(batch):
    if batch.status == ImportBatch.Status.COMMITTED:
        raise ValidationError("Cet import a déjà été validé.")
    batch.status = ImportBatch.Status.REJECTED
    batch.save(update_fields=["status", "updated_at"])
    _discard_file(batch)


def _discard_file(batch):
    """Le fichier source contient des données personnelles : il est supprimé une fois l'import terminé ou abandonné."""
    if batch.file:
        batch.file.delete(save=False)
        batch.file = ""
        batch.save(update_fields=["file", "updated_at"])


def report_rows(batch):
    """Lignes du rapport (pour l'écran et l'export CSV)."""
    for row in batch.rows.all():
        yield [
            row.row_number, row.data.get("last_name", ""), row.data.get("first_names", ""), row.get_status_display(),
            row.get_decision_display(), row.outcome, row.outcome_detail, " | ".join(row.errors + row.warnings),
        ]
