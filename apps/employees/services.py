"""Services du dossier employé : toutes les écritures passent ici (droits, validations, historique)."""
import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from apps.accounts import rbac
from apps.audit import services as audit
from apps.core.files import validate_upload

from .models import (
    DocumentCategory, EmergencyContact, Employee, EmployeeBankAccount, EmployeeDocument, EmployeeStatus,
)

EDITABLE = (
    "matricule", "last_name", "first_names", "birth_date", "birth_place", "sex", "nationality", "address", "phone",
    "email", "home_entity", "department", "job_function", "position", "manager", "hire_date", "worker_type",
    "professional_status", "cnss_number",
)


def _apply(instance, fields, allowed=EDITABLE):
    for name, value in fields.items():
        if name in allowed:
            setattr(instance, name, value)
    instance.full_clean()
    instance.save()
    return instance


# --- Dossier ------------------------------------------------------------------------------------------------------

@transaction.atomic
def create_employee(actor, **fields):
    candidate = Employee(**{k: v for k, v in fields.items() if k in ("home_entity", "department")})
    rbac.require(actor, "employees.create", candidate)
    return _apply(Employee(), fields)


@transaction.atomic
def update_employee(actor, employee, **fields):
    rbac.require(actor, "employees.update", employee)
    _apply(employee, fields)
    rbac.require(actor, "employees.update", employee)  # le nouveau rattachement doit rester dans le périmètre
    return employee


@transaction.atomic
def record_exit(actor, employee, *, exit_date, reason=""):
    """Enregistre la sortie : statut « sorti », date et motif. Le dossier reste consultable et historisé."""
    rbac.require(actor, "employees.update", employee)
    if employee.status == EmployeeStatus.EXITED:
        raise ValidationError("Cet employé est déjà enregistré comme sorti.")
    employee.status = EmployeeStatus.EXITED
    employee.exit_date = exit_date
    employee.exit_reason = reason
    employee.full_clean()
    employee.save()
    return employee


@transaction.atomic
def reinstate(actor, employee):
    rbac.require(actor, "employees.update", employee)
    employee.status = EmployeeStatus.ACTIVE
    employee.exit_date = None
    employee.exit_reason = ""
    employee.full_clean()
    employee.save()
    return employee


@transaction.atomic
def archive_employee(actor, employee):
    rbac.require(actor, "employees.archive", employee)
    if employee.reports.exists():
        raise ValidationError("Cet employé est responsable hiérarchique d'autres dossiers actifs : réaffectez-les d'abord.")
    if employee.managed_departments.exists():
        raise ValidationError("Cet employé est responsable d'un département : désignez un autre responsable d'abord.")
    employee.archive()
    return employee


@transaction.atomic
def restore_employee(actor, employee):
    rbac.require(actor, "employees.archive", employee)
    employee.restore()
    return employee


@transaction.atomic
def link_user(actor, user, employee):
    """Relie un compte à un dossier employé (fonde les périmètres « soi-même » et « équipe »)."""
    rbac.require(actor, "access.update")
    if employee is not None and hasattr(employee, "user_account") and employee.user_account.pk != user.pk:
        raise ValidationError("Ce dossier est déjà relié à un autre compte.")
    user.employee = employee
    user.save(update_fields=["employee", "updated_at"])
    rbac.clear_cache(user)
    return user


# --- Coordonnées bancaires (permission champ : employees.view_bank) ---------------------------------------------

def can_view_bank(actor, employee):
    return rbac.has_perm(actor, "employees.view_bank", employee)


def bank_accounts_for(actor, employee):
    """Comptes bancaires visibles par l'acteur ; la consultation est tracée dans le journal d'audit."""
    if not can_view_bank(actor, employee):
        return EmployeeBankAccount.objects.none()
    audit.log_event("employees", "Consultation des coordonnées bancaires", instance=employee)
    return employee.bank_accounts.all()


@transaction.atomic
def add_bank_account(actor, employee, *, bank_name, account_number, valid_from, account_holder=""):
    """Ajoute un compte et clôture le précédent (la veille de la date d'effet) : l'historique est conservé."""
    rbac.require(actor, "employees.update", employee)
    rbac.require(actor, "employees.view_bank", employee)
    current = employee.bank_accounts.filter(valid_to__isnull=True).first()
    if current is not None:
        if valid_from <= current.valid_from:
            raise ValidationError("La date d'effet doit être postérieure au début du compte actuel.")
        current.valid_to = valid_from - datetime.timedelta(days=1)
        current.save(update_fields=["valid_to", "updated_at"])
    account = EmployeeBankAccount(
        employee=employee, bank_name=bank_name, account_number=account_number.strip(),
        account_holder=account_holder, valid_from=valid_from,
    )
    account.full_clean()
    account.save()
    return account


# --- Personnes à contacter en cas d'urgence -----------------------------------------------------------------------

@transaction.atomic
def add_emergency_contact(actor, employee, *, name, phone, relationship="", email=""):
    rbac.require(actor, "employees.update", employee)
    contact = EmergencyContact(employee=employee, name=name, phone=phone, relationship=relationship, email=email)
    contact.full_clean()
    contact.save()
    return contact


@transaction.atomic
def remove_emergency_contact(actor, contact):
    rbac.require(actor, "employees.update", contact.employee)
    contact.archive()


# --- Documents ---------------------------------------------------------------------------------------------------

def _require_category(actor, employee, category, write):
    rbac.require(actor, "employees.update" if write else "employees.view", employee)
    if category.is_sensitive:
        rbac.require(actor, "employees.view_bank", employee)


@transaction.atomic
def upload_document(actor, employee, category, uploaded_file, *, title="", document_date=None, expires_on=None, notes="", replaces=None):
    """Téléverse un document après contrôle d'extension, taille et signature réelle. Stockage privé, nom aléatoire."""
    _require_category(actor, employee, category, write=True)
    meta = validate_upload(uploaded_file)
    version = 1
    if replaces is not None:
        if replaces.employee_id != employee.pk:
            raise ValidationError("Le document remplacé n'appartient pas à ce dossier.")
        version = replaces.version + 1
    doc = EmployeeDocument(
        employee=employee, category=category, title=title or uploaded_file.name,
        original_name=uploaded_file.name[:255], content_type=meta["content_type"], size=meta["size"],
        checksum=meta["checksum"], document_date=document_date, expires_on=expires_on, notes=notes,
        version=version, replaces=replaces,
    )
    doc.file = uploaded_file
    doc.full_clean(exclude=["file"])
    doc.save()
    if replaces is not None:
        replaces.archive()  # l'ancienne version reste en base et sur disque, hors des listes courantes
    return doc


@transaction.atomic
def archive_document(actor, doc):
    _require_category(actor, doc.employee, doc.category, write=True)
    doc.archive()


def open_document(actor, doc):
    """Ouvre un document pour téléchargement après contrôle de droits ; l'accès est tracé."""
    _require_category(actor, doc.employee, doc.category, write=False)
    audit.log_event("employees", f"Téléchargement du document « {doc.title} » v{doc.version}", instance=doc)
    return doc.file.open("rb")


def current_documents(employee, actor):
    """Documents courants du dossier, hors catégories sensibles si l'acteur n'a pas le droit correspondant."""
    qs = employee.documents.select_related("category")
    if not can_view_bank(actor, employee):
        qs = qs.filter(category__is_sensitive=False)
    return qs
