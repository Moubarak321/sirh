"""Types de congés et politique d'acquisition de départ (manuel RH ESA-MRH-01 v10.4 §7). Idempotent, non destructif.

Taux d'acquisition : 2 jours ouvrables par mois (manuel RH §7.3, confirmé par le client le 18/12/2026).
La politique est créée « non validée » : elle reste à valider par les RH (ainsi que le mode de décompte des jours).
"""
import datetime
from decimal import Decimal

from django.db import migrations

TYPES = [
    # code, libellé, nature, rémunération, décompté, justificatif, délai justif., max jours, préavis, rétroactif, circuit, suspend acquisition, note
    ("annual", "Congé payé annuel", "annual", "employer_full", True, False, None, None, None, False, "leaves.standard", False, "2 jours ouvrables acquis par mois de service ; préavis 5 jours ouvrés."),
    ("unpaid", "Congé sans solde", "unpaid", "none", False, False, None, None, None, False, "leaves.unpaid", True, "Accordé exceptionnellement par l'Associé gérant ; suspend l'acquisition des congés."),
    ("mariage", "Permission — mariage du collaborateur", "exceptional", "employer_full", False, True, 8, Decimal("3"), 0, True, "leaves.standard", False, "3 jours ouvrables, non décomptés des congés payés."),
    ("naissance", "Permission — naissance d'un enfant (père)", "exceptional", "employer_full", False, True, 8, Decimal("3"), 0, True, "leaves.standard", False, "3 jours, à prendre dans le mois suivant la naissance."),
    ("mariage_proche", "Permission — mariage d'un enfant, frère ou sœur", "exceptional", "employer_full", False, True, 8, Decimal("1"), 0, True, "leaves.standard", False, "1 jour."),
    ("deces_collateral", "Permission — décès d'un frère, sœur, beau-père ou belle-mère", "exceptional", "employer_full", False, True, 8, Decimal("2"), 0, True, "leaves.standard", False, "2 jours."),
    ("deces_proche", "Permission — décès du conjoint, père, mère ou enfant", "exceptional", "employer_full", False, True, 8, Decimal("3"), 0, True, "leaves.standard", False, "3 jours."),
    ("maternite", "Congé de maternité", "maternity", "special", False, False, None, None, 0, False, "leaves.standard", False, "Durée et indemnisation : Code du travail et CNSS (calcul en paie, étape 4c)."),
    ("permission", "Permission de courte durée", "short", "employer_full", False, False, None, None, 0, False, "leaves.permission", False, "Convenance personnelle > 2 h : décomptée des congés, récupérée ou non rémunérée."),
]


def forwards(apps, schema_editor):
    LeaveType = apps.get_model("leaves", "LeaveType")
    for (code, label, kind, pay, deducts, proof, deadline, max_days, notice, retro, flow, suspends, note) in TYPES:
        LeaveType.objects.get_or_create(code=code, defaults=dict(
            label=label, kind=kind, pay_rule=pay, deducts_balance=deducts, requires_proof=proof, proof_deadline_days=deadline,
            max_days=max_days, min_notice_days=notice, allow_retroactive=retro, flow_key=flow, suspends_accrual=suspends, notes=note,
        ))
    Policy = apps.get_model("leaves", "LeavePolicy")
    if not Policy.objects.filter(entity__isnull=True).exists():
        Policy.objects.create(
            entity=None, accrual_days_per_month=Decimal("2.00"), valid_from=datetime.date(2026, 1, 1),
            source="Manuel RH ESA-MRH-01 v10.4 §7.3 ; taux confirmé par le client le 18/12/2026 — à valider RH",
        )


class Migration(migrations.Migration):
    dependencies = [("leaves", "0001_initial")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
