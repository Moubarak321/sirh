"""Circuits d'approbation par défaut (manuel RH ESA-MRH-01 v10.4). Idempotent : ne modifie jamais un circuit existant."""
from django.db import migrations

from apps.core.seed_flows import seed_flows


def forwards(apps, schema_editor):
    seed_flows(apps.get_model("core", "ApprovalFlow"), apps.get_model("core", "ApprovalStep"))


class Migration(migrations.Migration):
    dependencies = [("core", "0005_approvalflow_approvalrequest_approvaldecision_and_more")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
