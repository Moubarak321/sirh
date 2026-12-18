"""Modèles de l'organisation : entités et départements, et briques de base communes à toute l'application."""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone
from simple_history.models import HistoricalRecords

from .context import current_user


class ProtectedDeletionError(Exception):
    """Levée à toute tentative de suppression physique : on archive, on ne supprime pas."""


class BaseQuerySet(models.QuerySet):
    def active(self):
        return self.filter(archived_at__isnull=True)

    def archived(self):
        return self.filter(archived_at__isnull=False)

    def delete(self):
        raise ProtectedDeletionError("Suppression physique interdite : utilisez archive().")


class ActiveManager(models.Manager.from_queryset(BaseQuerySet)):
    """Manager par défaut : exclut les enregistrements archivés."""

    def get_queryset(self):
        return super().get_queryset().filter(archived_at__isnull=True)


class AllManager(models.Manager.from_queryset(BaseQuerySet)):
    """Inclut les enregistrements archivés (écrans d'archives, audit, contrôles d'unicité)."""


class BaseModel(models.Model):
    """Socle commun : horodatage, auteur, archivage logique, suppression physique interdite.

    - ``objects`` ne renvoie que les enregistrements actifs ; ``all_objects`` renvoie tout.
    - ``masked_audit_fields`` : champs dont la valeur est masquée dans le journal d'audit.
    - ``audit_exclude`` : champs ignorés par le journal d'audit.
    """

    created_at = models.DateTimeField("créé le", auto_now_add=True)
    updated_at = models.DateTimeField("modifié le", auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        editable=False, related_name="+", verbose_name="créé par",
    )
    archived_at = models.DateTimeField("archivé le", null=True, blank=True, editable=False)

    objects = ActiveManager()
    all_objects = AllManager()

    masked_audit_fields: tuple = ()
    audit_exclude: tuple = ("updated_at",)

    class Meta:
        abstract = True
        base_manager_name = "all_objects"
        default_manager_name = "objects"

    @property
    def is_archived(self):
        return self.archived_at is not None

    def save(self, *args, **kwargs):
        if self._state.adding and self.created_by_id is None:
            user = current_user()
            if user is not None:
                self.created_by = user
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ProtectedDeletionError("Suppression physique interdite : utilisez archive().")

    def archive(self):
        if self.archived_at is None:
            self.archived_at = timezone.now()
            self.save(update_fields=["archived_at", "updated_at"])

    def restore(self):
        if self.archived_at is not None:
            self.archived_at = None
            self.save(update_fields=["archived_at", "updated_at"])


class Entity(BaseModel):
    """Entité de gestion de l'organisation (Audit & Expertise, Advisory, Recrutement & Intérim, …).

    Les employés, contrats, périodes de paie et modèles de documents s'y rattacheront (étapes suivantes).
    ``is_active`` désactive temporairement ; ``archived_at`` retire l'entité des usages courants sans la supprimer.
    """

    code = models.SlugField("code", max_length=30, unique=True)
    name = models.CharField("nom", max_length=150)
    legal_name = models.CharField("dénomination légale", max_length=200, blank=True)
    logo = models.ImageField("logo", upload_to="entities/logos/", blank=True)
    address = models.TextField("adresse", blank=True)
    phone = models.CharField("téléphone", max_length=40, blank=True)
    email = models.EmailField("email", blank=True)
    tax_id = models.CharField("IFU", max_length=40, blank=True)
    trade_register = models.CharField("RCCM", max_length=60, blank=True)
    cnss_employer_number = models.CharField("n° employeur CNSS", max_length=40, blank=True)
    is_active = models.BooleanField("active", default=True)

    history = HistoricalRecords()

    class Meta:
        ordering = ["name"]
        verbose_name = "entité"
        verbose_name_plural = "entités"

    def __str__(self):
        return self.name

    def get_rbac_context(self):
        return {"entity_id": self.pk}

    def validate_unique(self, exclude=None):
        super().validate_unique(exclude)
        # Le manager par défaut masque les archivées : on vérifie l'unicité du code sur l'ensemble.
        if (exclude is None or "code" not in exclude) and self.code:
            if Entity.all_objects.filter(code=self.code).exclude(pk=self.pk).exists():
                raise ValidationError({"code": "Ce code est déjà utilisé (y compris par une entité archivée)."})


class Department(BaseModel):
    """Département ou service, rattaché à une entité et éventuellement à un parent.

    Le responsable est un employé (``manager``).
    """

    class Kind(models.TextChoices):
        DEPARTMENT = "department", "Département"
        SERVICE = "service", "Service"

    entity = models.ForeignKey(Entity, on_delete=models.PROTECT, related_name="departments", verbose_name="entité")
    parent = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="children", verbose_name="rattaché à",
    )
    name = models.CharField("nom", max_length=150)
    kind = models.CharField("type", max_length=20, choices=Kind.choices, default=Kind.DEPARTMENT)
    manager = models.ForeignKey(
        "employees.Employee", on_delete=models.PROTECT, null=True, blank=True,
        related_name="managed_departments", verbose_name="responsable",
    )

    history = HistoricalRecords()

    class Meta:
        ordering = ["entity__name", "name"]
        verbose_name = "département / service"
        verbose_name_plural = "départements et services"
        constraints = [
            models.UniqueConstraint(
                fields=["entity", "name"], condition=Q(archived_at__isnull=True), name="uniq_active_department_name_per_entity",
            ),
            models.CheckConstraint(condition=~Q(parent=models.F("id")), name="department_not_own_parent"),
        ]

    def __str__(self):
        return f"{self.name} ({self.entity.code})"

    def get_rbac_context(self):
        return {"entity_id": self.entity_id, "department_id": self.pk}

    def clean(self):
        super().clean()
        if self.parent_id:
            if self.parent.entity_id != self.entity_id:
                raise ValidationError({"parent": "Le parent doit appartenir à la même entité."})
            node = self.parent
            seen = set()
            while node is not None:
                if self.pk and node.pk == self.pk:
                    raise ValidationError({"parent": "Rattachement circulaire interdit."})
                if node.pk in seen:
                    break
                seen.add(node.pk)
                node = node.parent


class Client(BaseModel):
    """Entreprise cliente (portage, intérim, prestations). Donnée de référence commune à toutes les entités :
    l'accès est contrôlé par la permission ``clients.*`` sans restriction d'entité (``unscoped``)."""

    code = models.SlugField("code", max_length=30, unique=True)
    name = models.CharField("raison sociale", max_length=200)
    tax_id = models.CharField("IFU", max_length=40, blank=True)
    trade_register = models.CharField("RCCM", max_length=60, blank=True)
    address = models.TextField("adresse", blank=True)
    phone = models.CharField("téléphone", max_length=40, blank=True)
    email = models.EmailField("email", blank=True)
    payment_terms_days = models.PositiveSmallIntegerField("délai de paiement (jours)", default=30)
    vat_applicable = models.BooleanField("assujetti à la TVA", default=True)
    notes = models.TextField("conditions commerciales / notes", blank=True)
    is_active = models.BooleanField("actif", default=True)

    history = HistoricalRecords()

    class Meta:
        ordering = ["name"]
        verbose_name = "client"

    def __str__(self):
        return self.name

    def get_rbac_context(self):
        return {"unscoped": True}

    def validate_unique(self, exclude=None):
        super().validate_unique(exclude)
        if (exclude is None or "code" not in exclude) and self.code:
            if Client.all_objects.filter(code=self.code).exclude(pk=self.pk).exists():
                raise ValidationError({"code": "Ce code est déjà utilisé (y compris par un client archivé)."})


class ClientContact(BaseModel):
    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="contacts")
    name = models.CharField("nom", max_length=150)
    role = models.CharField("fonction", max_length=120, blank=True)
    email = models.EmailField("email", blank=True)
    phone = models.CharField("téléphone", max_length=40, blank=True)
    is_primary = models.BooleanField("contact principal", default=False)

    class Meta:
        ordering = ["-is_primary", "name"]
        verbose_name = "contact client"

    def __str__(self):
        return f"{self.name} ({self.client.code})"

    def get_rbac_context(self):
        return {"unscoped": True}


class Sequence(models.Model):
    """Compteur nommé, incrémenté de façon atomique (matricules, numéros de pièces)."""

    key = models.CharField(max_length=60, unique=True)
    last_value = models.PositiveBigIntegerField(default=0)

    @classmethod
    def next(cls, key):
        from django.db import transaction

        with transaction.atomic():
            seq, _ = cls.objects.select_for_update().get_or_create(key=key)
            seq.last_value += 1
            seq.save(update_fields=["last_value"])
            return seq.last_value


class GlobalParameter(BaseModel):
    """Paramètre de configuration modifiable sans toucher au code (délais d'alerte, etc.).

    Les valeurs sont stockées en texte ; ``apps.core.params`` fournit les accès typés avec valeur par défaut.
    Ne contient PAS les paramètres légaux de paie (cotisations, barèmes) : ils ont leur propre modèle daté.
    """

    key = models.CharField("clé", max_length=100, unique=True)
    value = models.CharField("valeur", max_length=500)
    description = models.CharField(max_length=300, blank=True)

    history = HistoricalRecords()

    class Meta:
        ordering = ["key"]
        verbose_name = "paramètre"

    def __str__(self):
        return f"{self.key} = {self.value}"
