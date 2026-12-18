"""Utilisateurs, rôles, permissions et périmètres (RBAC).

Modèle : ``User`` —< ``UserRole`` >— ``Role`` —< ``RolePermission`` >— ``PermissionDef``.
Chaque attribution de rôle (``UserRole``) porte son périmètre : global, entité, département, équipe ou soi-même.
"""
from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.core.models import BaseModel


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create(self, email, password, **extra):
        if not email:
            raise ValueError("L'email est obligatoire.")
        user = self.model(email=self.normalize_email(email).lower(), **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra):
        return self._create(email, password, **extra)

    def create_superuser(self, email, password=None, **extra):
        """Crée un compte d'administration et lui attribue le rôle SA (global). Utilisé par ``createsuperuser``."""
        from .rbac import grant_system_admin

        extra.setdefault("is_staff", True)
        user = self._create(email, password, **extra)
        grant_system_admin(user)
        return user


class User(AbstractBaseUser):
    """Compte de connexion. L'identifiant est l'email.

    Aucun droit n'est porté par le compte lui-même : tout passe par les rôles (voir ``rbac``).
    ``employee`` relie le compte à un dossier employé : il fonde les périmètres « soi-même » et « équipe ».
    """

    audited = True
    masked_audit_fields = ("password",)
    audit_exclude = ("last_login", "updated_at")

    email = models.EmailField("email", max_length=254, unique=True)
    first_name = models.CharField("prénoms", max_length=120, blank=True)
    last_name = models.CharField("nom", max_length=120, blank=True)
    is_active = models.BooleanField("actif", default=True)
    is_staff = models.BooleanField("accès administration technique", default=False)
    must_change_password = models.BooleanField("doit changer son mot de passe", default=False)
    employee = models.OneToOneField(
        "employees.Employee", on_delete=models.PROTECT, null=True, blank=True, related_name="user_account",
        verbose_name="dossier employé",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = UserManager()
    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    class Meta:
        ordering = ["last_name", "first_name", "email"]
        verbose_name = "utilisateur"
        verbose_name_plural = "utilisateurs"

    def __str__(self):
        return self.get_full_name() or self.email

    def save(self, *args, **kwargs):
        self.email = (self.email or "").strip().lower()  # unicité insensible à la casse garantie par normalisation
        super().save(*args, **kwargs)

    def get_full_name(self):
        return f"{self.first_name} {self.last_name}".strip()

    def get_short_name(self):
        return self.first_name or self.email

    def get_rbac_context(self):
        return {"user_id": self.pk}

    def has_perm(self, perm, obj=None):
        from . import rbac

        return rbac.has_perm(self, perm, obj)

    def has_module_perms(self, app_label):
        return self.is_active and self.is_staff


class PermissionDef(models.Model):
    """Permission du catalogue (synchronisée par ``seed_rbac`` depuis ``catalogue.py``)."""

    code = models.CharField(max_length=80, unique=True)
    module = models.CharField(max_length=40, db_index=True)
    action = models.CharField(max_length=40)
    label = models.CharField(max_length=200)
    is_sensitive = models.BooleanField(default=False)

    class Meta:
        ordering = ["module", "code"]
        verbose_name = "permission"

    def __str__(self):
        return self.code


class Role(BaseModel):
    code = models.SlugField(max_length=30, unique=True)
    label = models.CharField("libellé", max_length=120)
    description = models.TextField(blank=True)
    default_scope_type = models.CharField("périmètre par défaut", max_length=20, default="global")
    is_system = models.BooleanField("rôle système", default=False)
    permissions = models.ManyToManyField(PermissionDef, through="RolePermission", related_name="roles")

    class Meta:
        ordering = ["label"]
        verbose_name = "rôle"

    def __str__(self):
        return self.label


class RolePermission(BaseModel):
    """Lien rôle-permission. Retirer une permission l'archive (historique conservé)."""

    role = models.ForeignKey(Role, on_delete=models.PROTECT, related_name="role_permissions")
    permission = models.ForeignKey(PermissionDef, on_delete=models.PROTECT, related_name="role_permissions")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["role", "permission"], condition=Q(archived_at__isnull=True), name="uniq_active_role_permission",
            )
        ]

    def __str__(self):
        return f"{self.role.code}:{self.permission.code}"


class ScopeType(models.TextChoices):
    GLOBAL = "global", "Global"
    ENTITY = "entity", "Une entité"
    DEPARTMENT = "department", "Un département (et ses sous-services)"
    TEAM = "team", "Son équipe (subordonnés)"
    SELF = "self", "Ses propres données"


class UserRole(BaseModel):
    """Attribution d'un rôle à un utilisateur, avec son périmètre et sa période de validité."""

    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="user_roles")
    role = models.ForeignKey(Role, on_delete=models.PROTECT, related_name="user_roles")
    scope_type = models.CharField("périmètre", max_length=20, choices=ScopeType.choices, default=ScopeType.GLOBAL)
    entity = models.ForeignKey("core.Entity", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    department = models.ForeignKey("core.Department", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    valid_from = models.DateField("valide à partir du", null=True, blank=True)
    valid_to = models.DateField("valide jusqu'au", null=True, blank=True)

    class Meta:
        ordering = ["user", "role"]
        verbose_name = "attribution de rôle"
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(scope_type="entity", entity__isnull=False, department__isnull=True)
                    | Q(scope_type="department", department__isnull=False, entity__isnull=True)
                    | Q(scope_type__in=["global", "team", "self"], entity__isnull=True, department__isnull=True)
                ),
                name="userrole_scope_consistent",
            ),
            models.CheckConstraint(
                condition=Q(valid_to__isnull=True) | Q(valid_from__isnull=True) | Q(valid_to__gte=models.F("valid_from")),
                name="userrole_valid_period",
            ),
        ]

    def __str__(self):
        return f"{self.user} — {self.role.code} ({self.get_scope_type_display()})"

    def clean(self):
        super().clean()
        if self.scope_type == ScopeType.ENTITY and not self.entity_id:
            raise ValidationError({"entity": "Une entité est obligatoire pour ce périmètre."})
        if self.scope_type == ScopeType.DEPARTMENT and not self.department_id:
            raise ValidationError({"department": "Un département est obligatoire pour ce périmètre."})
        if self.scope_type not in (ScopeType.ENTITY, ScopeType.DEPARTMENT) and (self.entity_id or self.department_id):
            raise ValidationError("Ce périmètre n'accepte ni entité ni département.")

    def is_current(self, today=None):
        today = today or timezone.localdate()
        if self.archived_at is not None:
            return False
        return (self.valid_from is None or self.valid_from <= today) and (self.valid_to is None or self.valid_to >= today)
