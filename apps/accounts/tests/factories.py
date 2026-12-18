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


# --- Employés, fichiers, classeurs -------------------------------------------------------------------------------
import contextlib  # noqa: E402
import io  # noqa: E402
import tempfile  # noqa: E402
import zipfile  # noqa: E402

PDF_BYTES = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def make_employee(entity, last_name="Doe", first_names="Jane", **kw):
    from apps.employees.models import Employee

    return Employee.objects.create(home_entity=entity, last_name=last_name, first_names=first_names, **kw)


def make_zip(names):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n in names:
            z.writestr(n, "<x/>")
    return buf.getvalue()


def docx_bytes():
    return make_zip(["[Content_Types].xml", "word/document.xml"])


def xlsx_table(rows):
    """Classeur .xlsx en mémoire à partir d'une liste de lignes (la première = en-têtes)."""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@contextlib.contextmanager
def temp_private_storage():
    """Redirige les stockages privés vers un dossier temporaire le temps d'un test."""
    from apps.employees.models import EmployeeDocument, ImportBatch

    tmp = tempfile.mkdtemp(prefix="sirh_test_")
    saved = []
    for model in (EmployeeDocument, ImportBatch):
        storage = model._meta.get_field("file").storage
        saved.append((storage, storage._location, storage.__dict__.pop("base_location", None), storage.__dict__.pop("location", None)))
        storage._location = tmp
    try:
        yield tmp
    finally:
        for storage, loc, base, absolute in saved:
            storage._location = loc
            storage.__dict__.pop("base_location", None)
            storage.__dict__.pop("location", None)
