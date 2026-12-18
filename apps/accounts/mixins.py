"""Mixins de vues : contrôle d'accès côté serveur (jamais seulement un bouton masqué)."""
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied

from . import rbac


class RbacRequiredMixin(LoginRequiredMixin):
    """Exige ``permission_required`` (module-level) ; contrôle aussi le périmètre de l'objet pour les vues détail/édition."""

    permission_required: str = ""
    # chemins de lookup pour restreindre la liste au périmètre, ex. {"entity": "pk"}
    scope_lookups: dict = {}

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not rbac.has_perm(request.user, self.permission_required):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self):
        qs = super().get_queryset()
        if self.scope_lookups:
            qs = rbac.scope_queryset(self.request.user, self.permission_required, qs, **self.scope_lookups)
        return qs

    def get_object(self, queryset=None):
        obj = super().get_object(queryset)
        rbac.require(self.request.user, self.permission_required, obj)
        return obj
