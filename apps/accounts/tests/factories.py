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


# --- Contrats -----------------------------------------------------------------------------------------------------
import datetime  # noqa: E402
from decimal import Decimal  # noqa: E402


def make_contract(employee, entity=None, ctype="cdi", start=None, end=None, status="draft", client=None, salary=Decimal("300000"),
                  trial_end=None, managing=None, **kw):
    """Contrat de test créé directement (sans passer par les services) ; rémunération brute optionnelle."""
    from apps.contracts.models import Contract, SalaryTerm

    entity = entity or employee.home_entity
    start = start or datetime.date(2026, 1, 1)
    contract = Contract.objects.create(
        employee=employee, contract_type=ctype, legal_employer=entity, managing_entity=managing or entity, client=client,
        start_date=start, end_date=end, trial_end_date=trial_end, status=status, position=kw.pop("position", "Poste"), **kw,
    )
    if salary is not None:
        SalaryTerm.objects.create(contract=contract, valid_from=start, mode="gross", base_salary=salary)
    return contract


def make_client(code="acme", name="ACME SA"):
    from apps.core.models import Client

    return Client.objects.create(code=code, name=name)


# --- Congés, prêts, circuits ----------------------------------------------------------------------------------------

def next_weekday(days_ahead, weekday=0):
    """Premier jour de semaine ``weekday`` (0 = lundi) au moins ``days_ahead`` jours après aujourd'hui."""
    d = datetime.date.today() + datetime.timedelta(days=days_ahead)
    while d.weekday() != weekday:
        d += datetime.timedelta(days=1)
    return d


def make_team(entity=None, tag="team"):
    """Équipe de test complète pour les circuits : un employé, son responsable, et les approbateurs de chaque étape."""
    from apps.accounts.models import UserRole  # noqa: F401

    entity = entity or make_entity("team", "Équipe test")
    mgr_emp = make_employee(entity, "Chef", "Marc", hire_date=datetime.date(2020, 1, 1))
    emp = make_employee(entity, "Agent", "Awa", manager=mgr_emp, hire_date=datetime.date.today() - datetime.timedelta(days=600))
    from types import SimpleNamespace

    return SimpleNamespace(**dict(
        entity=entity, mgr_emp=mgr_emp, emp=emp,
        rrh=make_user(f"rrh@{tag}.test", [("RRH", "global", None)]),
        mgr=make_user(f"mgr@{tag}.test", [("RO", "team", None)], employee=mgr_emp),
        re=make_user(f"re@{tag}.test", [("RE", "entity", entity)]),
        dg=make_user(f"dg@{tag}.test", [("DG", "global", None)]),
        rcf=make_user(f"rcf@{tag}.test", [("RCF", "global", None)]),
        emp_user=make_user(f"emp@{tag}.test", [("EMP", "self", None)], employee=emp),
        grh=make_user(f"grh@{tag}.test", [("GRH", "entity", entity)]),
    ))


def soon_weekday():
    """Prochain jour de semaine (lundi–vendredi) strictement après aujourd'hui : toujours en deçà d'un préavis de 5 jours ouvrés."""
    d = datetime.date.today() + datetime.timedelta(days=1)
    while d.weekday() > 4:
        d += datetime.timedelta(days=1)
    return d


def last_weekday(back=1):
    """``back``-ième jour de semaine (lundi–vendredi) strictement avant aujourd'hui."""
    d, n = datetime.date.today(), 0
    while n < back:
        d -= datetime.timedelta(days=1)
        if d.weekday() <= 4:
            n += 1
    return d
