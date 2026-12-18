"""Services métier des comptes et accès. Toutes les écritures passent ici : contrôle de droits côté serveur."""
import secrets

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from . import rbac
from .models import PermissionDef, Role, RolePermission, ScopeType, User, UserRole


def _generate_password():
    return secrets.token_urlsafe(12) + "aA1"


def _active_sa_assignments():
    return UserRole.objects.filter(role__code="SA", user__is_active=True)


@transaction.atomic
def create_user(actor, *, email, first_name="", last_name="", password=None):
    """Crée un compte. Sans mot de passe fourni, un mot de passe temporaire est généré et le changement est imposé."""
    rbac.require(actor, "access.create")
    email = (email or "").strip().lower()
    if User.objects.filter(email__iexact=email).exists():
        raise ValidationError({"email": "Un compte existe déjà avec cet email."})
    temp = password or _generate_password()
    user = User(email=email, first_name=first_name, last_name=last_name, must_change_password=True)
    user.set_password(temp)
    user.full_clean(exclude=["password"])
    user.save()
    return user, temp


@transaction.atomic
def set_user_active(actor, user, active):
    rbac.require(actor, "access.update")
    if not active:
        if actor.pk == user.pk:
            raise PermissionDenied("Vous ne pouvez pas désactiver votre propre compte.")
        if user.user_roles.filter(role__code="SA", archived_at__isnull=True).exists():
            others = _active_sa_assignments().exclude(user=user).count()
            if others == 0:
                raise ValidationError("Impossible de désactiver le dernier super administrateur.")
    user.is_active = active
    user.save(update_fields=["is_active", "updated_at"])
    return user


@transaction.atomic
def assign_role(actor, user, role, *, scope_type, entity=None, department=None, valid_from=None, valid_to=None):
    """Attribue un rôle avec son périmètre. Un utilisateur ne peut pas s'attribuer un rôle à lui-même."""
    rbac.require(actor, "access.update")
    if actor.pk == user.pk:
        raise PermissionDenied("Vous ne pouvez pas modifier vos propres habilitations.")
    ur = UserRole(
        user=user, role=role, scope_type=scope_type, entity=entity, department=department,
        valid_from=valid_from, valid_to=valid_to,
    )
    ur.full_clean()
    duplicate = UserRole.objects.filter(
        user=user, role=role, scope_type=scope_type, entity=entity, department=department,
    ).exists()
    if duplicate:
        raise ValidationError("Cette attribution existe déjà.")
    ur.save()
    rbac.clear_cache(user)
    return ur


@transaction.atomic
def revoke_role(actor, user_role):
    rbac.require(actor, "access.update")
    if actor.pk == user_role.user_id:
        raise PermissionDenied("Vous ne pouvez pas modifier vos propres habilitations.")
    if user_role.role.code == "SA" and user_role.user.is_active:
        if _active_sa_assignments().exclude(pk=user_role.pk).count() == 0:
            raise ValidationError("Impossible de retirer le dernier super administrateur.")
    user_role.archive()
    rbac.clear_cache(user_role.user)


@transaction.atomic
def set_role_permissions(actor, role, codes):
    """Remplace l'ensemble des permissions actives d'un rôle (ajoute les manquantes, archive les retirées)."""
    rbac.require(actor, "access.update")
    codes = set(codes)
    known = {p.code: p for p in PermissionDef.objects.all()}
    unknown = codes - set(known)
    if unknown:
        raise ValidationError(f"Permissions inconnues : {', '.join(sorted(unknown))}")
    current = {rp.permission.code: rp for rp in role.role_permissions.select_related("permission")}
    for code in codes - set(current):
        RolePermission.objects.create(role=role, permission=known[code])
    for code in set(current) - codes:
        current[code].archive()
    # Garde-fou : le SA doit toujours pouvoir administrer les accès (évite de se verrouiller hors du système)
    if role.code == "SA" and "access.update" not in codes:
        raise ValidationError("Le rôle SA doit conserver « Utilisateurs et rôles — Modification ».")
    return role
