"""Capture automatique des créations/modifications/archivages et des événements d'authentification."""
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from apps.core.models import BaseModel

from . import services
from .models import AuditLog

MAX_REPR = 255


def is_audited(model):
    return issubclass(model, BaseModel) or getattr(model, "audited", False)


def snapshot(instance):
    """Valeurs réelles des champs concrets, hors exclusions (le masquage se fait à l'écriture : un changement de
    champ masqué doit rester détectable sans jamais exposer sa valeur)."""
    exclude = set(getattr(instance, "audit_exclude", ()))
    data = {}
    for field in instance._meta.concrete_fields:
        if field.name in exclude:
            continue
        data[field.attname if field.is_relation else field.name] = field.value_from_object(instance)
    return services._clean(data)


def mask(instance, values):
    masked = set(getattr(instance, "masked_audit_fields", ()))
    return {k: (services.MASK if k in masked else v) for k, v in values.items()}


@receiver(pre_save, dispatch_uid="audit_pre_save")
def capture_before(sender, instance, raw=False, **kwargs):
    if raw or not is_audited(sender) or instance.pk is None:
        return
    old = sender._base_manager.filter(pk=instance.pk).first()
    instance._audit_before = snapshot(old) if old is not None else None


@receiver(post_save, dispatch_uid="audit_post_save")
def record_change(sender, instance, created, raw=False, **kwargs):
    if raw or not is_audited(sender):
        return
    after = snapshot(instance)
    before = None if created else getattr(instance, "_audit_before", None)
    if created:
        action = AuditLog.Action.CREATE
        b, a = None, after
    else:
        if before is None:
            return
        changed = {k for k in after if before.get(k) != after.get(k)}
        if not changed:
            return
        b = {k: before.get(k) for k in changed}
        a = {k: after.get(k) for k in changed}
        action = AuditLog.Action.UPDATE
        if "archived_at" in changed:
            action = AuditLog.Action.ARCHIVE if after.get("archived_at") else AuditLog.Action.RESTORE
    instance._audit_before = None
    services.write(
        action=action, module=sender._meta.app_label, model=sender._meta.label,
        object_id=instance.pk, object_repr=str(instance)[:MAX_REPR],
        before=mask(instance, b) if b is not None else None, after=mask(instance, a),
    )


def _login_label(credentials):
    return (credentials or {}).get("username") or (credentials or {}).get("email") or ""


@receiver(user_logged_in, dispatch_uid="audit_login")
def on_login(sender, request, user, **kwargs):
    services.write(action=AuditLog.Action.LOGIN, module="accounts", model="accounts.User",
                   object_id=user.pk, object_repr=user.email, user=user)


@receiver(user_logged_out, dispatch_uid="audit_logout")
def on_logout(sender, request, user, **kwargs):
    if user is not None:
        services.write(action=AuditLog.Action.LOGOUT, module="accounts", model="accounts.User",
                       object_id=user.pk, object_repr=user.email, user=user)


@receiver(user_login_failed, dispatch_uid="audit_login_failed")
def on_login_failed(sender, credentials, request=None, **kwargs):
    services.write(action=AuditLog.Action.LOGIN_FAILED, module="accounts", model="accounts.User",
                   object_repr=str(_login_label(credentials))[:MAX_REPR])
