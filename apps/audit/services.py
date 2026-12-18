import json

from django.core.serializers.json import DjangoJSONEncoder

from apps.core.context import get_context

from .models import AuditLog

MASK = "***"


def _clean(value):
    """Rend une valeur sérialisable en JSON (dates, décimaux, fichiers)."""
    return json.loads(json.dumps(value, cls=DjangoJSONEncoder, default=str))


def write(*, action, module, model="", object_id="", object_repr="", before=None, after=None, user=None):
    """Écrit une entrée d'audit en reprenant automatiquement utilisateur, IP et requête du contexte courant."""
    ctx = get_context()
    if user is None and ctx is not None and getattr(ctx.user, "is_authenticated", False):
        user = ctx.user
    return AuditLog.objects.create(
        user=user,
        user_label=(getattr(user, "email", "") if user else "")[:254],
        ip=getattr(ctx, "ip", None),
        request_id=getattr(ctx, "request_id", "") or "",
        module=module, action=action, model=model, object_id=str(object_id)[:40],
        object_repr=str(object_repr)[:255],
        before=_clean(before) if before is not None else None,
        after=_clean(after) if after is not None else None,
    )


def log_event(module, message, *, instance=None, extra=None):
    """Événement métier explicite (ex. consultation d'un dossier sensible, génération d'un document)."""
    return write(
        action=AuditLog.Action.EVENT, module=module,
        model=instance._meta.label if instance is not None else "",
        object_id=getattr(instance, "pk", "") or "",
        object_repr=message, after=extra,
    )
