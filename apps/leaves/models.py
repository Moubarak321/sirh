"""Congés, permissions, absences et soldes.

Le solde de congés n'est JAMAIS stocké : il est la somme du journal ``LeaveLedgerEntry`` (acquisitions, utilisations,
ajustements). Règles issues du manuel RH ESA-MRH-01 v10.4 (§7) ; les paramètres restent modifiables et marqués « à valider RH ».
"""
from decimal import Decimal

from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import RangeOperators
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Func, Q, Value
from django.db.models.functions import Coalesce
from django.urls import reverse
from simple_history.models import HistoricalRecords

from apps.core.models import BaseModel
from apps.core.storage import get_private_storage

DAYS = dict(max_digits=6, decimal_places=2)


class LeaveKind(models.TextChoices):
    ANNUAL = "annual", "Congé payé annuel"
    EXCEPTIONAL = "exceptional", "Permission exceptionnelle (événement familial)"
    UNPAID = "unpaid", "Congé sans solde"
    MATERNITY = "maternity", "Congé de maternité"
    SHORT = "short", "Permission de courte durée"


class PayRule(models.TextChoices):
    FULL = "employer_full", "Rémunéré par l'employeur"
    NONE = "none", "Non rémunéré"
    SPECIAL = "special", "Règle particulière (CNSS / maintien de salaire — moteur de paie)"


class Settlement(models.TextChoices):
    DEDUCT = "deduct", "Décomptée des congés payés"
    RECOVER = "recover", "Récupérée"
    UNPAID = "unpaid", "Non rémunérée"


class LeaveType(BaseModel):
    code = models.SlugField(max_length=40, unique=True)
    label = models.CharField("libellé", max_length=150)
    kind = models.CharField("nature", max_length=20, choices=LeaveKind.choices)
    pay_rule = models.CharField("rémunération", max_length=20, choices=PayRule.choices, default=PayRule.FULL)
    deducts_balance = models.BooleanField("décompté du solde de congés", default=False)
    requires_proof = models.BooleanField("justificatif obligatoire", default=False)
    proof_deadline_days = models.PositiveSmallIntegerField("délai du justificatif (jours après la fin)", null=True, blank=True)
    max_days = models.DecimalField("durée maximale (jours)", null=True, blank=True, **DAYS)
    min_notice_days = models.PositiveSmallIntegerField("préavis minimal (jours ouvrés ; vide = paramètre global)", null=True, blank=True)
    allow_retroactive = models.BooleanField("demande rétroactive admise", default=False)
    allow_negative = models.BooleanField("solde négatif admis", default=False)
    suspends_accrual = models.BooleanField("suspend l'acquisition de congés", default=False)
    flow_key = models.CharField("circuit d'approbation", max_length=60, default="leaves.standard")
    notes = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["label"]
        verbose_name = "type de congé"

    def __str__(self):
        return self.label


class LeavePolicy(BaseModel):
    """Droits à congés : taux d'acquisition mensuel, par entité (vide = politique par défaut), daté."""

    entity = models.ForeignKey("core.Entity", on_delete=models.PROTECT, null=True, blank=True, related_name="+", verbose_name="entité (vide = défaut)")
    accrual_days_per_month = models.DecimalField("jours acquis par mois de service", max_digits=4, decimal_places=2)
    valid_from = models.DateField("en vigueur le")
    valid_to = models.DateField("jusqu'au", null=True, blank=True)
    source = models.CharField("source", max_length=300, blank=True)
    validated_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, null=True, blank=True, editable=False, related_name="+")
    validated_at = models.DateTimeField(null=True, blank=True, editable=False)

    history = HistoricalRecords()

    class Meta:
        ordering = ["entity_id", "-valid_from"]
        verbose_name = "politique de congés"
        constraints = [
            models.CheckConstraint(condition=Q(valid_to__isnull=True) | Q(valid_to__gte=F("valid_from")), name="leavepolicy_valid_period"),
            models.CheckConstraint(condition=Q(accrual_days_per_month__gt=0), name="leavepolicy_positive_rate"),
            ExclusionConstraint(
                name="leavepolicy_no_overlap_per_entity",
                expressions=[
                    (Func(F("valid_from"), F("valid_to"), Value("[]"), function="daterange"), RangeOperators.OVERLAPS),
                    (Coalesce("entity", Value(0)), RangeOperators.EQUAL),
                ],
                condition=Q(archived_at__isnull=True),
            ),
        ]

    def __str__(self):
        return f"{self.accrual_days_per_month} j/mois ({self.entity or 'défaut'}) dès {self.valid_from}"

    @property
    def is_validated(self):
        return self.validated_at is not None


class Holiday(BaseModel):
    """Jour férié (chômé et payé). Saisi par les RH : le calendrier légal n'est pas pré-rempli (dates mobiles à confirmer)."""

    date = models.DateField()
    label = models.CharField("libellé", max_length=150)
    entity = models.ForeignKey("core.Entity", on_delete=models.PROTECT, null=True, blank=True, related_name="+", verbose_name="entité (vide = toutes)")

    class Meta:
        ordering = ["date"]
        verbose_name = "jour férié"
        constraints = [
            models.UniqueConstraint(fields=["date"], condition=Q(entity__isnull=True, archived_at__isnull=True), name="uniq_global_holiday_date"),
            models.UniqueConstraint(fields=["date", "entity"], condition=Q(entity__isnull=False, archived_at__isnull=True), name="uniq_entity_holiday_date"),
        ]

    def __str__(self):
        return f"{self.date:%d/%m/%Y} {self.label}"


class RequestStatus(models.TextChoices):
    SUBMITTED = "submitted", "En cours de validation"
    APPROVED = "approved", "Approuvée"
    REFUSED = "refused", "Refusée"
    CANCELLED = "cancelled", "Annulée"


class LeaveRequest(BaseModel):
    employee = models.ForeignKey("employees.Employee", on_delete=models.PROTECT, related_name="leave_requests", verbose_name="employé")
    leave_type = models.ForeignKey(LeaveType, on_delete=models.PROTECT, related_name="requests", verbose_name="type")
    start_date = models.DateField("du")
    end_date = models.DateField("au")
    start_half = models.BooleanField("débute l'après-midi", default=False)
    end_half = models.BooleanField("se termine à midi", default=False)
    hours = models.DecimalField("heures (permission de courte durée)", null=True, blank=True, max_digits=4, decimal_places=1)
    days = models.DecimalField("jours décomptés", **DAYS)
    settlement = models.CharField("imputation (permission)", max_length=10, choices=Settlement.choices, blank=True)
    reason = models.TextField("motif", blank=True)
    status = models.CharField(max_length=10, choices=RequestStatus.choices, default=RequestStatus.SUBMITTED, db_index=True)
    proof_due_on = models.DateField(null=True, blank=True)
    approval = models.OneToOneField("core.ApprovalRequest", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)

    history = HistoricalRecords()

    class Meta:
        ordering = ["-start_date", "-id"]
        verbose_name = "demande de congé"
        constraints = [
            models.CheckConstraint(condition=Q(end_date__gte=F("start_date")), name="leave_valid_period"),
            models.CheckConstraint(condition=Q(days__gt=0), name="leave_positive_days"),
            ExclusionConstraint(
                name="leave_no_overlap_per_employee",
                expressions=[
                    (Func(F("start_date"), F("end_date"), Value("[]"), function="daterange"), RangeOperators.OVERLAPS),
                    ("employee", RangeOperators.EQUAL),
                ],
                condition=Q(status__in=["submitted", "approved"], archived_at__isnull=True),
            ),
        ]

    def __str__(self):
        return f"{self.leave_type} {self.start_date:%d/%m/%Y}–{self.end_date:%d/%m/%Y} ({self.days} j)"

    def get_absolute_url(self):
        return reverse("leaves:request_detail", args=[self.pk])

    def get_rbac_context(self):
        return self.employee.get_rbac_context()

    # --- rappels du moteur d'approbation ---
    def approval_approved(self, actor):
        from .services import finalize_approved

        finalize_approved(self)

    def approval_refused(self, actor, comment):
        from django.utils import timezone

        self.status, self.decided_at = RequestStatus.REFUSED, timezone.now()
        self.save(update_fields=["status", "decided_at", "updated_at"])

    def approval_cancelled(self, actor):
        self.status = RequestStatus.CANCELLED
        self.save(update_fields=["status", "updated_at"])


class LeaveAttachment(BaseModel):
    """Justificatif d'une demande (acte, certificat…). Stockage privé, accès contrôlé."""

    request = models.ForeignKey(LeaveRequest, on_delete=models.PROTECT, related_name="attachments")
    file = models.FileField(upload_to="leaves/%Y/%m/", storage=get_private_storage, max_length=255)
    original_name = models.CharField(max_length=255)
    checksum = models.CharField(max_length=64)

    def get_rbac_context(self):
        return self.request.get_rbac_context()


class LedgerKind(models.TextChoices):
    ACCRUAL = "accrual", "Acquisition"
    USE = "use", "Utilisation"
    REFUND = "refund", "Restitution (annulation)"
    ADJUSTMENT = "adjustment", "Ajustement manuel"


class LeaveLedgerEntry(BaseModel):
    """Écriture du journal des soldes. Jamais modifiée : une correction passe par une écriture inverse."""

    employee = models.ForeignKey("employees.Employee", on_delete=models.PROTECT, related_name="leave_entries")
    kind = models.CharField(max_length=12, choices=LedgerKind.choices)
    year = models.PositiveSmallIntegerField("année d'acquisition")
    delta = models.DecimalField("variation (jours)", **DAYS)
    period = models.DateField("mois d'acquisition", null=True, blank=True)
    effective_date = models.DateField()
    request = models.ForeignKey(LeaveRequest, on_delete=models.PROTECT, null=True, blank=True, related_name="ledger_entries")
    absence = models.ForeignKey("leaves.Absence", on_delete=models.PROTECT, null=True, blank=True, related_name="ledger_entries")
    reason = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["effective_date", "id"]
        verbose_name = "écriture de solde de congés"
        constraints = [
            models.UniqueConstraint(
                fields=["employee", "period"], condition=Q(kind="accrual", archived_at__isnull=True), name="uniq_accrual_per_month",
            ),
        ]
        indexes = [models.Index(fields=["employee", "year"])]

    def __str__(self):
        return f"{self.employee} {self.get_kind_display()} {self.delta:+}"

    def get_rbac_context(self):
        return self.employee.get_rbac_context()


class AbsenceKind(models.TextChoices):
    SICK_SHORT = "sick_short", "Maladie — repos sanitaire (sans arrêt de travail)"
    SICK_CERTIFIED = "sick_certified", "Maladie — arrêt de travail / hospitalisation"
    UNFORESEEN = "unforeseen", "Absence imprévue justifiée (non médicale)"
    UNJUSTIFIED = "unjustified", "Absence non justifiée"


class Absence(BaseModel):
    """Absence constatée (déclarée après coup). Les absences non rémunérées alimentent la paie (étape 4c)."""

    employee = models.ForeignKey("employees.Employee", on_delete=models.PROTECT, related_name="absences")
    kind = models.CharField(max_length=20, choices=AbsenceKind.choices)
    start_date = models.DateField("du")
    end_date = models.DateField("au")
    days = models.DecimalField("jours", **DAYS)
    pay_treatment = models.CharField("traitement", max_length=20, choices=[("paid", "Rémunérée"), ("unpaid", "Non rémunérée"), ("charged_to_leave", "Imputée sur les congés")])
    proof_received = models.BooleanField("justificatif reçu", default=False)
    explanation_requested = models.BooleanField("demande d'explication adressée (F-RH-29)", default=False)
    reason = models.TextField("motif / observations", blank=True)

    history = HistoricalRecords()

    class Meta:
        ordering = ["-start_date"]
        verbose_name = "absence"
        constraints = [
            models.CheckConstraint(condition=Q(end_date__gte=F("start_date")), name="absence_valid_period"),
            models.CheckConstraint(condition=Q(days__gt=0), name="absence_positive_days"),
        ]

    def __str__(self):
        return f"{self.employee} {self.get_kind_display()} {self.start_date:%d/%m/%Y}"

    def get_rbac_context(self):
        return self.employee.get_rbac_context()
