"""Catégories documentaires de départ (cahier des charges §4.4). Idempotent : ne modifie jamais une catégorie existante."""
from django.db import migrations

CATEGORIES = [
    ("cv", "CV", False),
    ("identity", "Pièce d'identité", False),
    ("diplomas", "Diplômes", False),
    ("attestations", "Attestations", False),
    ("contracts", "Contrats", False),
    ("amendments", "Avenants", False),
    ("cnss", "Documents CNSS", False),
    ("rib", "RIB", True),
    ("certificates", "Certificats", False),
    ("admin", "Documents administratifs", False),
    ("other", "Autres justificatifs", False),
]


def forwards(apps, schema_editor):
    Category = apps.get_model("employees", "DocumentCategory")
    for code, label, sensitive in CATEGORIES:
        Category.objects.get_or_create(code=code, defaults={"label": label, "is_sensitive": sensitive})


class Migration(migrations.Migration):
    dependencies = [("employees", "0001_initial")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
