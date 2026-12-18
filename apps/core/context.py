"""Contexte de requête (utilisateur, IP, identifiant de requête) accessible hors des vues.

Alimenté par ``RequestContextMiddleware`` ; permet à l'audit et aux modèles de savoir qui agit
sans passer l'utilisateur partout. Hors requête (commande, tâche), les valeurs sont vides.
"""
import contextvars
import uuid
from dataclasses import dataclass, field


@dataclass
class RequestContext:
    user: object = None
    ip: str | None = None
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)


_ctx: contextvars.ContextVar[RequestContext | None] = contextvars.ContextVar("request_ctx", default=None)


def set_context(ctx: RequestContext | None):
    return _ctx.set(ctx)


def reset_context(token):
    _ctx.reset(token)


def get_context() -> RequestContext | None:
    return _ctx.get()


def current_user():
    """Utilisateur authentifié de la requête courante, ou None."""
    ctx = _ctx.get()
    user = getattr(ctx, "user", None)
    if user is not None and getattr(user, "is_authenticated", False):
        return user
    return None


class override_context:
    """Gestionnaire de contexte pour scripts, commandes et tests : ``with override_context(user=u): ...``"""

    def __init__(self, user=None, ip=None):
        self.ctx = RequestContext(user=user, ip=ip)

    def __enter__(self):
        self._token = set_context(self.ctx)
        return self.ctx

    def __exit__(self, *exc):
        reset_context(self._token)
