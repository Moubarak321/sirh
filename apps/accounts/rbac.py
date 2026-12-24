"""Moteur d'autorisation : rôles + permissions + périmètres.

API :
  - ``has_perm(user, "payroll.view", obj=None)``  : module-level si ``obj`` est None, sinon contrôle du périmètre sur l'objet.
  - ``require(user, code, obj=None)``              : lève ``PermissionDenied`` (à utiliser dans les services et API).
  - ``scope_queryset(user, code, qs, entity=..., department=..., employee=...)`` : restreint un queryset au périmètre.

Un objet expose son contexte via ``get_rbac_context()`` → ``{"entity_id" | "entity_ids", "department_id", "employee_id", "user_id"}``.
Règle par défaut : DENY. Le rôle SA n'a aucun passe-droit : seules ses permissions comptent (séparation des tâches).
"""
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.utils import timezone


@dataclass(frozen=True)
class Grant:
    scope_type: str
    entity_id: int | None = None
    department_id: int | None = None


def _load_grants(user):
    from .models import RolePermission, UserRole

    today = timezone.localdate()
    user_roles = list(
        UserRole.objects.filter(user=user, role__archived_at__isnull=True)
        .filter(Q(valid_from__isnull=True) | Q(valid_from__lte=today))
        .filter(Q(valid_to__isnull=True) | Q(valid_to__gte=today))
    )
    by_role = {}
    role_ids = {ur.role_id for ur in user_roles}
    for rp in RolePermission.objects.filter(role_id__in=role_ids).select_related("permission"):
        by_role.setdefault(rp.role_id, set()).add(rp.permission.code)
    grants = {}
    for ur in user_roles:
        grant = Grant(ur.scope_type, ur.entity_id, ur.department_id)
        for code in by_role.get(ur.role_id, ()):
            grants.setdefault(code, set()).add(grant)
    return grants


def get_grants(user):
    """Dictionnaire ``code -> {Grant}`` mis en cache sur l'instance utilisateur (une requête = une résolution)."""
    if user is None or not getattr(user, "is_authenticated", False) or not user.is_active:
        return {}
    cached = getattr(user, "_rbac_grants", None)
    if cached is None:
        cached = _load_grants(user)
        user._rbac_grants = cached
    return cached


def get_user_roles(user):
    """Liste de ``(code_rôle, Grant)`` pour les attributions en cours de l'utilisateur (mise en cache sur l'instance)."""
    if user is None or not getattr(user, "is_authenticated", False) or not user.is_active:
        return []
    cached = getattr(user, "_rbac_roles", None)
    if cached is None:
        from .models import UserRole

        today = timezone.localdate()
        qs = (
            UserRole.objects.filter(user=user, role__archived_at__isnull=True).select_related("role")
            .filter(Q(valid_from__isnull=True) | Q(valid_from__lte=today))
            .filter(Q(valid_to__isnull=True) | Q(valid_to__gte=today))
        )
        cached = [(ur.role.code, Grant(ur.scope_type, ur.entity_id, ur.department_id)) for ur in qs]
        user._rbac_roles = cached
    return cached


def matches_scope(user, grant, obj):
    """Le périmètre de ``grant`` couvre-t-il ``obj`` ? (réservé aux moteurs de circuits d'approbation)"""
    ctx = obj.get_rbac_context() if hasattr(obj, "get_rbac_context") else {}
    return _match(grant, ctx, user)


def clear_cache(user):
    for attr in ("_rbac_grants", "_rbac_team", "_rbac_roles"):
        if hasattr(user, attr):
            delattr(user, attr)


def department_subtree_ids(department_id):
    from apps.core.models import Department

    ids, frontier = {department_id}, [department_id]
    while frontier:
        children = list(Department.all_objects.filter(parent_id__in=frontier).values_list("pk", flat=True))
        frontier = [c for c in children if c not in ids]
        ids.update(frontier)
    return ids


def subordinate_employee_ids(user):
    """Identifiants des employés placés sous la responsabilité de l'utilisateur (subordonnés directs et indirects).

    Résolu par la hiérarchie ``Employee.manager`` à partir du dossier lié au compte ; mis en cache sur l'instance.
    """
    cached = getattr(user, "_rbac_team", None)
    if cached is not None:
        return cached
    from apps.employees.models import Employee

    root = getattr(user, "employee_id", None)
    team, frontier = set(), [root] if root else []
    while frontier:
        children = list(Employee.all_objects.filter(manager_id__in=frontier).values_list("pk", flat=True))
        frontier = [c for c in children if c not in team and c != root]
        team.update(frontier)
    user._rbac_team = team
    return team


def _match(grant, ctx, user):
    if grant.scope_type == "global" or ctx.get("unscoped"):
        return True  # donnée de référence (clients…) : toute attribution de la permission suffit
    if grant.scope_type == "entity":
        ids = set(ctx.get("entity_ids") or ())
        if ctx.get("entity_id") is not None:
            ids.add(ctx["entity_id"])
        return grant.entity_id in ids
    if grant.scope_type == "department":
        dept = ctx.get("department_id")
        return dept is not None and dept in department_subtree_ids(grant.department_id)
    if grant.scope_type == "team":
        emp = ctx.get("employee_id")
        return emp is not None and emp in subordinate_employee_ids(user)
    if grant.scope_type == "self":
        if ctx.get("user_id") is not None and ctx["user_id"] == user.pk:
            return True
        emp = ctx.get("employee_id")
        return emp is not None and emp == getattr(user, "employee_id", None)
    return False


def has_perm(user, code, obj=None):
    grants = get_grants(user).get(code)
    if not grants:
        return False
    if obj is None:
        return True
    ctx = obj.get_rbac_context() if hasattr(obj, "get_rbac_context") else {}
    return any(_match(g, ctx, user) for g in grants)


def has_global_perm(user, code):
    """La permission est-elle détenue en périmètre GLOBAL ? (réglages communs à toutes les entités)"""
    return any(g.scope_type == "global" for g in get_grants(user).get(code, ()))


def require(user, code, obj=None):
    if not has_perm(user, code, obj):
        raise PermissionDenied(f"Permission requise : {code}")


def visible_modules(user):
    """Modules pour lesquels l'utilisateur a au moins la consultation (pour le menu)."""
    return {code.split(".")[0] for code in get_grants(user) if code.endswith(".view")}


def scope_queryset(user, code, qs, *, entity=None, department=None, employee=None, unscoped=False):
    """Restreint ``qs`` aux objets du périmètre de l'utilisateur pour la permission ``code``.

    ``entity`` / ``department`` / ``employee`` : chemins de lookup vers ces champs (ex. ``"entity"``, ``"pk"``).
    Un type de périmètre sans chemin correspondant ne donne accès à rien (refus par défaut).
    """
    grants = get_grants(user).get(code)
    if not grants:
        return qs.none()
    if unscoped:
        return qs
    q = Q()
    for g in grants:
        if g.scope_type == "global":
            return qs
        if g.scope_type == "entity" and entity:
            # ``entity`` peut être un chemin ou un tuple de chemins (objet rattaché à plusieurs entités)
            for path in ((entity,) if isinstance(entity, str) else entity):
                q |= Q(**{path: g.entity_id})
        elif g.scope_type == "department" and department:
            q |= Q(**{f"{department}__in": department_subtree_ids(g.department_id)})
        elif g.scope_type == "team" and employee:
            q |= Q(**{f"{employee}__in": subordinate_employee_ids(user)})
        elif g.scope_type == "self" and employee and getattr(user, "employee_id", None):
            q |= Q(**{employee: user.employee_id})
    return qs.filter(q) if q else qs.none()


def grant_system_admin(user):
    """Attribue le rôle SA en périmètre global (amorçage / ``createsuperuser``). Sans acteur, volontairement."""
    from .models import Role, ScopeType, UserRole
    from .seed import ensure_roles

    ensure_roles()
    role = Role.objects.get(code="SA")
    if not UserRole.objects.filter(user=user, role=role, scope_type=ScopeType.GLOBAL).exists():
        UserRole.objects.create(user=user, role=role, scope_type=ScopeType.GLOBAL)
    clear_cache(user)
