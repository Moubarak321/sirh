"""Dossier numérique de l'employé : identité, situation professionnelle, coordonnées bancaires, urgence, documents, import."""
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from simple_history.models import HistoricalRecords

from apps.core.models import BaseModel, Sequence
from apps.core.storage import get_private_storage


class WorkerType(models.TextChoices):
    PERMANENT = "permanent", "Employé permanent"
    CDI = "cdi", "Employé en CDI"
    CDD = "cdd", "Employé en CDD"
    INTERN = "intern", "Stagiaire"
    CONSULTANT = "consultant", "Consultant"
    PORTAGE = "portage", "Collaborateur en portage"
    TEMP = "temp", "Intérimaire"
    CONTRACTOR = "contractor", "Prestataire externe"


class EmployeeStatus(models.TextChoices):
    ACTIVE = "active", "Actif"
    SUSPENDED = "suspended", "Suspendu"
    EXITED = "exited", "Sorti"


class Sex(models.TextChoices):
    MALE = "M", "Masculin"
    FEMALE = "F", "Féminin"


def next_matricule():
    """Prochain matricule libre selon ``EMPLOYEE_MATRICULE_FORMAT`` (saute les numéros déjà pris, archivés inclus)."""
    while True:
        candidate = settings.EMPLOYEE_MATRICULE_FORMAT.format(Sequence.next("employee_matricule"))
        if not Employee.all_objects.filter(matricule=candidate).exists():
            return candidate


class Employee(BaseModel):
    """Dossier d'un collaborateur.

    ``home_entity`` est l'entité de rattachement. L'employeur juridique, l'entité de gestion et le client
    bénéficiaire sont portés par le contrat (étape 4a). Le salaire est porté par le contrat, pas par le dossier.
    """

    masked_audit_fields = ()

    matricule = models.CharField("matricule", max_length=30, unique=True, blank=True)
    last_name = models.CharField("nom", max_length=120)
    first_names = models.CharField("prénoms", max_length=150)
    birth_date = models.DateField("date de naissance", null=True, blank=True)
    birth_place = models.CharField("lieu de naissance", max_length=120, blank=True)
    sex = models.CharField("sexe", max_length=1, choices=Sex.choices, blank=True)
    nationality = models.CharField("nationalité", max_length=80, blank=True)
    address = models.TextField("adresse", blank=True)
    phone = models.CharField("téléphone", max_length=40, blank=True)
    email = models.EmailField("email", blank=True)

    home_entity = models.ForeignKey("core.Entity", on_delete=models.PROTECT, related_name="employees", verbose_name="entité de rattachement")
    department = models.ForeignKey(
        "core.Department", on_delete=models.PROTECT, null=True, blank=True, related_name="employees", verbose_name="département / service",
    )
    job_function = models.CharField("fonction", max_length=120, blank=True)
    position = models.CharField("poste occupé", max_length=120, blank=True)
    manager = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="reports", verbose_name="responsable hiérarchique",
    )
    hire_date = models.DateField("date d'embauche", null=True, blank=True)
    worker_type = models.CharField("type de collaborateur", max_length=20, choices=WorkerType.choices, default=WorkerType.PERMANENT)
    professional_status = models.CharField("statut professionnel", max_length=80, blank=True)
    cnss_number = models.CharField("n° CNSS", max_length=40, blank=True)
    status = models.CharField("statut", max_length=20, choices=EmployeeStatus.choices, default=EmployeeStatus.ACTIVE)
    exit_date = models.DateField("date de sortie", null=True, blank=True)
    exit_reason = models.CharField("motif de sortie", max_length=200, blank=True)

    history = HistoricalRecords()

    class Meta:
        ordering = ["last_name", "first_names"]
        verbose_name = "employé"
        verbose_name_plural = "employés"
        constraints = [
            models.UniqueConstraint(
                fields=["cnss_number"], condition=Q(archived_at__isnull=True) & ~Q(cnss_number=""),
                name="uniq_active_employee_cnss",
            ),
            models.CheckConstraint(condition=~Q(manager=models.F("id")), name="employee_not_own_manager"),
        ]
        indexes = [models.Index(fields=["last_name", "first_names"]), models.Index(fields=["status"])]

    def __str__(self):
        return f"{self.full_name} ({self.matricule})" if self.matricule else self.full_name

    @property
    def full_name(self):
        return f"{self.last_name.upper()} {self.first_names}".strip()

    def get_rbac_context(self):
        return {"entity_id": self.home_entity_id, "department_id": self.department_id, "employee_id": self.pk}

    def save(self, *args, **kwargs):
        if not self.matricule:
            self.matricule = next_matricule()
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        errors = {}
        if self.department_id and self.home_entity_id and self.department.entity_id != self.home_entity_id:
            errors["department"] = "Le département doit appartenir à l'entité de rattachement."
        if self.status == EmployeeStatus.EXITED and not self.exit_date:
            errors["exit_date"] = "Une date de sortie est obligatoire pour un employé sorti."
        if self.exit_date and self.hire_date and self.exit_date < self.hire_date:
            errors["exit_date"] = "La date de sortie ne peut pas précéder la date d'embauche."
        if self.manager_id:
            node, seen = self.manager, set()
            while node is not None and node.pk not in seen:
                if self.pk and node.pk == self.pk:
                    errors["manager"] = "Rattachement hiérarchique circulaire interdit."
                    break
                seen.add(node.pk)
                node = node.manager
        if errors:
            raise ValidationError(errors)

    def validate_unique(self, exclude=None):
        super().validate_unique(exclude)
        if self.matricule and (exclude is None or "matricule" not in exclude):
            if Employee.all_objects.filter(matricule=self.matricule).exclude(pk=self.pk).exists():
                raise ValidationError({"matricule": "Ce matricule existe déjà (y compris parmi les dossiers archivés)."})


class EmployeeChild(BaseModel):
    """Base des éléments rattachés à un employé : le périmètre d'accès est celui du dossier."""

    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="+")

    class Meta:
        abstract = True

    def get_rbac_context(self):
        return self.employee.get_rbac_context()


class EmployeeBankAccount(EmployeeChild):
    """Coordonnées bancaires datées : un seul compte principal en cours à la fois, l'historique est conservé."""

    masked_audit_fields = ("account_number", "account_holder")

    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="bank_accounts")
    bank_name = models.CharField("banque", max_length=120)
    account_holder = models.CharField("titulaire", max_length=150, blank=True)
    account_number = models.CharField("RIB / IBAN", max_length=60)
    valid_from = models.DateField("valable à partir du")
    valid_to = models.DateField("valable jusqu'au", null=True, blank=True)

    class Meta:
        ordering = ["-valid_from"]
        verbose_name = "compte bancaire"
        constraints = [
            models.UniqueConstraint(
                fields=["employee"], condition=Q(valid_to__isnull=True, archived_at__isnull=True),
                name="uniq_current_bank_account_per_employee",
            ),
            models.CheckConstraint(
                condition=Q(valid_to__isnull=True) | Q(valid_to__gte=models.F("valid_from")), name="bank_valid_period",
            ),
        ]

    def __str__(self):
        return f"{self.bank_name} — ***{self.account_number[-4:]}"

    @property
    def masked_number(self):
        n = self.account_number
        return f"{'•' * max(len(n) - 4, 0)}{n[-4:]}"


class EmergencyContact(EmployeeChild):
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="emergency_contacts")
    name = models.CharField("nom", max_length=150)
    relationship = models.CharField("lien", max_length=80, blank=True)
    phone = models.CharField("téléphone", max_length=40)
    email = models.EmailField("email", blank=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "personne à contacter en cas d'urgence"

    def __str__(self):
        return f"{self.name} ({self.relationship})" if self.relationship else self.name


class DocumentCategory(BaseModel):
    code = models.SlugField(max_length=40, unique=True)
    label = models.CharField("libellé", max_length=120)
    is_sensitive = models.BooleanField(
        "sensible (exige la permission « informations bancaires »)", default=False,
    )
    validity_months = models.PositiveSmallIntegerField("durée de validité (mois)", null=True, blank=True)

    class Meta:
        ordering = ["label"]
        verbose_name = "catégorie de document"

    def __str__(self):
        return self.label


def _document_path(instance, filename):
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "bin"
    return f"employees/{instance.employee_id}/{uuid.uuid4().hex}.{ext}"  # nom aléatoire : jamais le nom d'origine


class EmployeeDocument(EmployeeChild):
    """Pièce du dossier. Un remplacement crée une nouvelle version ; l'ancienne est archivée, jamais supprimée."""

    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="documents")
    category = models.ForeignKey(DocumentCategory, on_delete=models.PROTECT, related_name="documents")
    title = models.CharField("intitulé", max_length=200)
    file = models.FileField("fichier", upload_to=_document_path, storage=get_private_storage, max_length=255)
    original_name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=100)
    size = models.PositiveIntegerField()
    checksum = models.CharField("empreinte SHA-256", max_length=64)
    document_date = models.DateField("date du document", null=True, blank=True)
    expires_on = models.DateField("date d'expiration", null=True, blank=True)
    version = models.PositiveSmallIntegerField(default=1)
    replaces = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="replaced_by")
    notes = models.TextField("notes", blank=True)

    class Meta:
        ordering = ["category__label", "-version"]
        verbose_name = "document employé"

    def __str__(self):
        return f"{self.title} v{self.version}"


class ImportBatch(BaseModel):
    """Opération d'importation Excel/CSV : fichier → correspondance → prévisualisation → validation → rapport."""

    class Status(models.TextChoices):
        UPLOADED = "uploaded", "Fichier reçu"
        MAPPED = "mapped", "Colonnes associées"
        PREVIEWED = "previewed", "Prévisualisé"
        COMMITTED = "committed", "Importé"
        REJECTED = "rejected", "Abandonné"

    entity = models.ForeignKey("core.Entity", on_delete=models.PROTECT, related_name="+", verbose_name="entité de rattachement")
    default_worker_type = models.CharField("type par défaut", max_length=20, choices=WorkerType.choices, default=WorkerType.PERMANENT)
    original_name = models.CharField(max_length=255)
    file = models.FileField(upload_to="imports/%Y/%m/", storage=get_private_storage, max_length=255, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.UPLOADED)
    mapping = models.JSONField(default=dict, blank=True)
    summary = models.JSONField(default=dict, blank=True)
    committed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "import d'employés"

    def __str__(self):
        return f"Import {self.original_name} ({self.get_status_display()})"

    def get_rbac_context(self):
        return {"entity_id": self.entity_id}


class ImportRow(models.Model):
    class RowStatus(models.TextChoices):
        OK = "ok", "Valide"
        WARNING = "warning", "Avertissement"
        ERROR = "error", "Erreur"
        DUPLICATE = "duplicate", "Doublon"

    class Decision(models.TextChoices):
        CREATE = "create", "Créer"
        SKIP = "skip", "Ignorer"
        FILL_BLANKS = "fill_blanks", "Compléter les champs vides du dossier existant"

    batch = models.ForeignKey(ImportBatch, on_delete=models.CASCADE, related_name="rows")
    row_number = models.PositiveIntegerField()
    raw = models.JSONField(default=dict)
    data = models.JSONField(default=dict)
    status = models.CharField(max_length=10, choices=RowStatus.choices)
    errors = models.JSONField(default=list)
    warnings = models.JSONField(default=list)
    duplicate_of = models.ForeignKey(Employee, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    diff = models.JSONField(default=dict, blank=True)
    decision = models.CharField(max_length=12, choices=Decision.choices, default=Decision.SKIP)
    outcome = models.CharField(max_length=20, blank=True)
    outcome_detail = models.CharField(max_length=255, blank=True)
    created_employee = models.ForeignKey(Employee, on_delete=models.PROTECT, null=True, blank=True, related_name="+")

    class Meta:
        ordering = ["row_number"]
        unique_together = [("batch", "row_number")]
