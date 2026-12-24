"""Conditions de départ des prêts et acomptes (manuel RH ESA-MRH-01 v10.4 §8.6 et §8.9). Idempotent, non destructif.

Politiques créées « non validées » : à valider par les RH et la comptabilité (méthode de calcul des intérêts, traitement des frais,
quotité cessible légale et enveloppe annuelle restent à confirmer).
"""
import datetime
from decimal import Decimal

from django.db import migrations

SRC = "Manuel RH ESA-MRH-01 v10.4 §8.9 (projet) — à valider RH/comptabilité"
D = Decimal


def forwards(apps, schema_editor):
    Policy = apps.get_model("loans", "LoanPolicy")
    common = dict(valid_from=datetime.date(2026, 1, 1), annual_interest_pct=D("2.00"), setup_fee=D("10000"), max_deferral_months=3,
                  max_duration_months=12, max_installment_pct_net=D("25.00"), interest_method="annuity", min_remaining_contract_months=6, source=SRC)
    rows = [
        dict(category="student", min_seniority_months=6, prior_loan_rule="none_in_progress", max_net_salary_months=D("3"),
             required_proofs="Certificat d'inscription ou de scolarité ; frais de scolarité plafonnés à 3 mois de salaire net.", **common),
        dict(category="school", min_seniority_months=12, prior_loan_rule="none_in_progress_or_previous_year", max_net_salary_months=D("3"),
             required_proofs="Actes de naissance et certificats d'inscription des enfants ; frais de scolarité plafonnés à 3 mois de salaire net.", **common),
        dict(category="other", min_seniority_months=6, prior_loan_rule="none_in_progress_or_previous_year", max_net_salary_months=D("1"),
             required_proofs="Motif écrit.", **common),
        dict(category="advance", valid_from=datetime.date(2026, 1, 1), min_days_worked_in_month=15, max_base_salary_pct=D("50.00"),
             annual_interest_pct=D("0"), setup_fee=D("0"), max_deferral_months=0, max_duration_months=1, prior_loan_rule="none",
             required_proofs="Demande écrite F-RH-14 ; régularisation sur la paie du mois.",
             source="Manuel RH ESA-MRH-01 v10.4 §8.6 (projet) — à valider RH ; référence légale à vérifier"),
    ]
    for row in rows:
        if not Policy.objects.filter(category=row["category"]).exists():
            Policy.objects.create(**row)


class Migration(migrations.Migration):
    dependencies = [("loans", "0001_initial")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
