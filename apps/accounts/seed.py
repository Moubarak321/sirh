"""Synchronisation du catalogue de permissions et création des rôles par défaut (idempotent, non destructif)."""
from django.db import transaction

from .catalogue import all_permissions
from .defaults import ROLES, default_permissions
from .models import PermissionDef, Role, RolePermission


@transaction.atomic
def sync_permissions():
    """Crée/met à jour les ``PermissionDef`` d'après le catalogue. Ne supprime rien."""
    created = 0
    for code, module, action, label, sensitive in all_permissions():
        _, was_created = PermissionDef.objects.update_or_create(
            code=code, defaults={"module": module, "action": action, "label": label, "is_sensitive": sensitive},
        )
        created += was_created
    return created


@transaction.atomic
def ensure_roles(reset=()):
    """Crée les rôles manquants avec leurs permissions par défaut.

    Un rôle EXISTANT n'est jamais modifié, sauf s'il figure dans ``reset`` (réinitialisation explicite).
    Retourne la liste des codes créés ou réinitialisés.
    """
    sync_permissions()
    perms = {p.code: p for p in PermissionDef.objects.all()}
    touched = []
    for code, (label, scope) in ROLES.items():
        role = Role.all_objects.filter(code=code).first()
        if role is not None and code not in reset:
            continue
        if role is None:
            role = Role.objects.create(code=code, label=label, default_scope_type=scope, is_system=True)
        wanted = default_permissions(code)
        current = {rp.permission.code: rp for rp in role.role_permissions.select_related("permission")}
        for pcode in wanted - set(current):
            RolePermission.objects.create(role=role, permission=perms[pcode])
        for pcode in set(current) - wanted:
            current[pcode].archive()
        touched.append(code)
    return touched
