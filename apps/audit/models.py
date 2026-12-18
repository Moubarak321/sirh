"""Journal d'audit en ajout seul.

Garanties : (1) l'ORM refuse toute modification/suppression ; (2) sur PostgreSQL, un trigger (migration 0002)
refuse UPDATE, DELETE et TRUNCATE au niveau base, même hors ORM.
"""
from django.conf import settings
from django.db import models
from django.utils import timezone


class AuditImmutableError(Exception):
    pass


class AuditQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise AuditImmutableError("Le journal d'audit est en ajout seul.")

    def delete(self):
        raise AuditImmutableError("Le journal d'audit est en ajout seul.")

    def bulk_update(self, *a, **k):
        raise AuditImmutableError("Le journal d'audit est en ajout seul.")


class AuditLog(models.Model):
    class Action(models.TextChoices):
        CREATE = "create", "Création"
        UPDATE = "update", "Modification"
        ARCHIVE = "archive", "Archivage"
        RESTORE = "restore", "Restauration"
        LOGIN = "login", "Connexion"
        LOGOUT = "logout", "Déconnexion"
        LOGIN_FAILED = "login_failed", "Échec de connexion"
        EVENT = "event", "Événement"

    at = models.DateTimeField("date et heure", default=timezone.now, db_index=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    user_label = models.CharField("utilisateur", max_length=254, blank=True)
    ip = models.GenericIPAddressField("adresse IP", null=True, blank=True)
    request_id = models.CharField(max_length=40, blank=True)
    module = models.CharField("module", max_length=40, db_index=True)
    action = models.CharField("opération", max_length=20, choices=Action.choices, db_index=True)
    model = models.CharField("modèle", max_length=80, blank=True)
    object_id = models.CharField("identifiant", max_length=40, blank=True)
    object_repr = models.CharField("enregistrement", max_length=255, blank=True)
    before = models.JSONField("ancienne valeur", null=True, blank=True)
    after = models.JSONField("nouvelle valeur", null=True, blank=True)

    objects = AuditQuerySet.as_manager()

    class Meta:
        ordering = ["-at", "-id"]
        verbose_name = "entrée d'audit"
        verbose_name_plural = "journal d'audit"
        indexes = [models.Index(fields=["model", "object_id"], name="audit_model_object_idx")]

    def __str__(self):
        return f"{self.at:%Y-%m-%d %H:%M} {self.user_label or 'système'} {self.action} {self.model} {self.object_id}"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AuditImmutableError("Le journal d'audit est en ajout seul.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AuditImmutableError("Le journal d'audit est en ajout seul.")
