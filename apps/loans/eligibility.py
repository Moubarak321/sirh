"""Contrôles d'éligibilité d'un prêt ou d'un acompte (check-list du manuel RH §8.6 et §8.9).

Chaque contrôle renvoie ``ok`` / ``fail`` / ``pending`` (information manquante, ex. salaire net de référence) / ``info``.
Seuls les ``fail`` bloquent. Les informations de salaire net ne sont saisies qu'à l'étape RRH (la paie arrive en 4c).
"""
import datetime
from dataclasses import dataclass
from decimal import Decimal

from django.db.models import Q
from django.utils import timezone

from apps.core import params

from .models import Loan, LoanCategory, LoanStatus, PriorLoanRule
from .schedule import build_schedule

IN_PROGRESS = (LoanStatus.REQUESTED, LoanStatus.APPROVED, LoanStatus.ACTIVE)


@dataclass
class Check:
    code: str
    label: str
    status: str  # ok | fail | pending | info
    detail: str = ""


def _months_between(start, end):
    return (end.year - start.year) * 12 + (end.month - start.month) - (1 if end.day < start.day else 0)


def current_contract(employee, today):
    from apps.contracts.models import EMPLOYMENT_TYPES, Contract, ContractStatus

    return (
        Contract.objects.filter(employee=employee, status__in=[ContractStatus.ACTIVE, ContractStatus.SUSPENDED],
                                contract_type__in=list(EMPLOYMENT_TYPES), start_date__lte=today)
        .order_by("-start_date").first()
    )


def seniority_start(employee):
    from apps.contracts.models import EMPLOYMENT_TYPES, Contract, ContractStatus

    candidates = [employee.hire_date] if employee.hire_date else []
    first = (Contract.objects.filter(employee=employee, contract_type__in=list(EMPLOYMENT_TYPES))
             .exclude(status=ContractStatus.DRAFT).order_by("start_date").first())
    if first is not None:
        candidates.append(first.start_date)
    return min(candidates) if candidates else None


def base_salary_of(contract, on_date):
    """Salaire de base brut contractuel en vigueur (mode brut uniquement ; sinon inconnu)."""
    if contract is None:
        return None
    term = contract.salary_terms.filter(valid_from__lte=on_date).filter(Q(valid_to__isnull=True) | Q(valid_to__gte=on_date)).first()
    return term.base_salary if term is not None and term.mode == "gross" else None


def evaluate(employee, category, policy, amount, duration, deferral, *, net_reference=None, base_reference=None,
             exclude_loan=None, today=None, first_period=None):
    today = today or timezone.localdate()
    checks = []
    add = lambda *a: checks.append(Check(*a))  # noqa: E731
    is_advance = category == LoanCategory.ADVANCE

    # statut et contrat
    contract = current_contract(employee, today)
    if employee.status != "active":
        add("status", "Employé actif", "fail", "L'employé n'est pas en activité.")
    else:
        add("status", "Employé actif", "ok")
    if contract is None:
        add("contract", "Contrat de travail en cours", "fail", "Aucun contrat de travail en cours.")
    else:
        add("contract", "Contrat de travail en cours", "ok", contract.number)
        if not is_advance:
            if contract.contract_type == "intern":
                add("not_intern", "Hors stage", "fail", "Les stagiaires ne sont pas éligibles.")
            else:
                add("not_intern", "Hors stage", "ok")
            if contract.trial_end_date and contract.trial_end_date >= today:
                add("not_trial", "Hors période d'essai", "fail", f"Période d'essai jusqu'au {contract.trial_end_date:%d/%m/%Y}.")
            else:
                add("not_trial", "Hors période d'essai", "ok")

    if not is_advance:
        start = seniority_start(employee)
        if start is None:
            add("seniority", f"Ancienneté ≥ {policy.min_seniority_months} mois", "fail", "Date d'embauche inconnue.")
        else:
            months = _months_between(start, today)
            add("seniority", f"Ancienneté ≥ {policy.min_seniority_months} mois", "ok" if months >= policy.min_seniority_months else "fail",
                f"{months} mois d'ancienneté.")
        if contract is not None and policy.min_remaining_contract_months:
            if contract.end_date is None:
                add("remaining", f"Durée restante du contrat ≥ {policy.min_remaining_contract_months} mois", "ok", "Contrat à durée indéterminée.")
            else:
                left = _months_between(today, contract.end_date)
                add("remaining", f"Durée restante du contrat ≥ {policy.min_remaining_contract_months} mois",
                    "ok" if left >= policy.min_remaining_contract_months else "fail", f"{max(left, 0)} mois restants.")
        # antériorité
        others = Loan.objects.filter(employee=employee).exclude(category=LoanCategory.ADVANCE)
        if exclude_loan is not None:
            others = others.exclude(pk=exclude_loan.pk)
        if policy.prior_loan_rule != PriorLoanRule.NONE:
            running = others.filter(status__in=IN_PROGRESS).exists()
            add("prior_running", "Aucun prêt en cours", "fail" if running else "ok")
            if policy.prior_loan_rule == PriorLoanRule.IN_PROGRESS_OR_PREVIOUS_YEAR:
                prev = others.filter(status__in=[LoanStatus.ACTIVE, LoanStatus.SETTLED], disbursed_on__year=today.year - 1).exists()
                add("prior_previous_year", "Aucun prêt l'année précédente", "fail" if prev else "ok")

    # durée et différé
    if duration < 1:
        add("duration", "Au moins une échéance", "fail")
    elif is_advance:
        add("duration", "Remboursement sur la paie du mois", "ok" if duration == 1 and deferral == 0 else "fail")
    else:
        bad = deferral > policy.max_deferral_months or duration + deferral > policy.max_duration_months
        add("duration", f"Différé ≤ {policy.max_deferral_months} mois et durée totale ≤ {policy.max_duration_months} mois",
            "fail" if bad else "ok", f"{deferral} mois de différé + {duration} échéance(s).")

    # montants
    if is_advance:
        worked = today.day
        try:
            from apps.leaves.services import unpaid_days

            worked -= int(unpaid_days(employee, today.replace(day=1), today))
        except Exception:  # module congés indisponible : on s'en tient aux jours calendaires
            pass
        need = policy.min_days_worked_in_month or 0
        add("days_worked", f"Au moins {need} jours de travail effectif dans le mois", "ok" if worked >= need else "fail",
            f"{max(worked, 0)} jour(s) à ce jour (jours calendaires, hors absences non rémunérées).")
        base = base_reference or base_salary_of(contract, today)
        if base is None:
            add("max_amount", "Montant ≤ moitié du salaire de base", "pending", "Salaire de base à renseigner par le RRH.")
        else:
            cap = base * (policy.max_base_salary_pct or Decimal("0")) / Decimal("100")
            add("max_amount", f"Montant ≤ {policy.max_base_salary_pct} % du salaire de base", "ok" if amount <= cap else "fail",
                f"Plafond : {cap:,.0f} FCFA.".replace(",", " "))
    else:
        if net_reference is None:
            add("max_amount", f"Montant ≤ {policy.max_net_salary_months} mois de salaire net", "pending", "Salaire net de référence à renseigner par le RRH.")
        else:
            cap = net_reference * (policy.max_net_salary_months or Decimal("0"))
            add("max_amount", f"Montant ≤ {policy.max_net_salary_months} mois de salaire net", "ok" if amount <= cap else "fail",
                f"Plafond : {cap:,.0f} FCFA.".replace(",", " "))
        if policy.max_installment_pct_net:
            if net_reference is None:
                add("installment", f"Échéance ≤ {policy.max_installment_pct_net} % du net", "pending", "Salaire net de référence à renseigner.")
            else:
                first = first_period or today.replace(day=1)
                rows = build_schedule(amount, policy.annual_interest_pct, max(duration, 1), first, policy.interest_method)
                biggest = max(r["amount"] for r in rows)
                cap = net_reference * policy.max_installment_pct_net / Decimal("100")
                cessible = params.get_optional_decimal("loans.quotite_cessible_pct")
                if cessible is not None:
                    cap = min(cap, net_reference * cessible / Decimal("100"))
                add("installment", f"Échéance ≤ {policy.max_installment_pct_net} % du net (dans la limite de la quotité cessible)",
                    "ok" if biggest <= cap else "fail", f"Échéance : {biggest:,.0f} FCFA ; plafond : {cap:,.0f} FCFA.".replace(",", " "))
        if params.get_optional_decimal("loans.quotite_cessible_pct") is None:
            add("cessible", "Quotité cessible légale", "info", "Non paramétrée : à vérifier dans la réglementation avant d'accorder.")

    # enveloppe annuelle
    envelope = params.get_optional_decimal("loans.annual_envelope")
    if envelope is not None and not is_advance:
        qs = Loan.objects.filter(
            status__in=[LoanStatus.APPROVED, LoanStatus.ACTIVE, LoanStatus.SETTLED], requested_on__year=today.year,
        ).exclude(category=LoanCategory.ADVANCE)
        if exclude_loan is not None:
            qs = qs.exclude(pk=exclude_loan.pk)
        used = sum((l.granted_amount or l.requested_amount for l in qs), Decimal("0"))
        add("envelope", "Enveloppe annuelle de prêts", "ok" if used + amount <= envelope else "fail",
            f"Déjà engagé : {used:,.0f} FCFA sur {envelope:,.0f} FCFA.".replace(",", " "))
    if policy.required_proofs:
        add("proofs", "Justificatifs à vérifier par le RRH", "info", policy.required_proofs)
    return checks


def blocking(checks):
    return [c for c in checks if c.status == "fail"]
