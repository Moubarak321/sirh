from apps.accounts.models import Role, User, UserRole
from apps.accounts.seed import ensure_roles
from apps.core.models import Department, Entity

PASSWORD = "Str0ng-Passw0rd!x"


def seed():
    ensure_roles()


def make_entity(code="audit", name="Audit & Expertise", **kw):
    return Entity.objects.create(code=code, name=name, **kw)


def make_department(entity, name="Finance", parent=None, kind="department"):
    return Department.objects.create(entity=entity, name=name, parent=parent, kind=kind)


def make_user(email="user@esa.test", roles=(), **kw):
    """``roles`` : itérable de (code_rôle, type_périmètre, entité|None[, département|None])."""
    user = User.objects.create_user(email, PASSWORD, first_name=kw.pop("first_name", "Test"), last_name=kw.pop("last_name", "User"), **kw)
    for item in roles:
        code, scope, entity = item[0], item[1], item[2]
        dept = item[3] if len(item) > 3 else None
        UserRole.objects.create(user=user, role=Role.objects.get(code=code), scope_type=scope, entity=entity, department=dept)
    return user
