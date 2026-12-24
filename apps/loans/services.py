"""Services métier des prêts et acomptes : demande, instruction (circuit), décaissement, échéancier, remboursements."""
import datetime
from decimal import Decimal, InvalidOperation

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.accounts import rbac
from apps.core import approvals

from . import eligibility
from .models import (
    InstallmentStatus, Loan, LoanCategory, LoanInstallment, LoanPolicy, LoanRepayment, LoanStatus, RepaymentMode, next_loan_number,
)
from .schedule import add_months, build_schedule


def _today():
    return timezone.localdate()


def policy_for(category, on_date=None):
    on_date = on_date or _today()
    from django.db.models import Q

    return (LoanPolicy.objects.filter(category=category, valid_from__lte=on_date).filter(Q(valid_to__isnull=True) | Q(valid_to__gte=on_date)).first())


def _decimal(value, name):
    try:
        return Decimal(str(value).replace(" ", "").replace(",", "."))
    except (InvalidOperation, ValueError):
        raise ValidationError(f"{name} : nombre invalide.")


def check_messages(checks):
    return " ".join(f"{c.label} : {c.detail or 'non satisfait'}" for c in eligibility.blocking(checks))


@transaction.atomic
def request_loan(actor, employee, category, amount, *, duration_months=1, deferral_months=0, purpose=""):
    """Dépose une demande de prêt ou d'acompte. Les contrôles objectifs bloquants sont appliqués dès le dépôt."""
    rbac.require(actor, "loans.create", Loan(employee=employee))
    today = _today()
    policy = policy_for(category, today)
    if policy is None:
        raise ValidationError("Aucune politique en vigueur pour cette catégorie : contactez les RH.")
    amount = Decimal(amount)
    if amount <= 0:
        raise ValidationError("Le montant doit être positif.")
    if category == LoanCategory.ADVANCE:
        duration_months, deferral_months = 1, 0
    contract = eligibility.current_contract(employee, today)
    checks = eligibility.evaluate(employee, category, policy, amount, duration_months, deferral_months, today=today)
    if eligibility.blocking(checks):
        raise ValidationError(f"Demande non recevable. {check_messages(checks)}")
    loan = Loan(
        employee=employee, category=category, policy=policy, contract=contract, requested_amount=amount,
        duration_months=duration_months, deferral_months=deferral_months, purpose=purpose,
        annual_rate_pct=policy.annual_interest_pct, setup_fee=policy.setup_fee, interest_method=policy.interest_method,
        requested_on=today, number=next_loan_number(category, today.year),
    )
    loan.full_clean(exclude=["number"])
    loan.save()
    flow = "loans.advance" if category == LoanCategory.ADVANCE else "loans.loan"
    loan.approval = approvals.submit(loan, flow, requester=actor, entity_id=employee.home_entity_id)
    loan.save(update_fields=["approval", "updated_at"])
    return loan


def before_decision(loan, request, decision, data):
    """Contrôles préalables à une approbation : le RRH renseigne les références de salaire, puis l'éligibilité complète est exigée."""
    if decision != "approved":
        return
    if request.current_position == 1:
        net = data.get("net_salary_reference")
        base = data.get("base_salary_reference")
        if net not in (None, ""):
            loan.net_salary_reference = _decimal(net, "Salaire net de référence")
        if base not in (None, ""):
            loan.base_salary_reference = _decimal(base, "Salaire de base de référence")
        loan.save(update_fields=["net_salary_reference", "base_salary_reference", "updated_at"])
    first = add_months(_today().replace(day=1), 1 + loan.deferral_months) if loan.category != LoanCategory.ADVANCE else _today().replace(day=1)
    checks = eligibility.evaluate(
        loan.employee, loan.category, loan.policy, loan.requested_amount, loan.duration_months, loan.deferral_months,
        net_reference=loan.net_salary_reference, base_reference=loan.base_salary_reference, exclude_loan=loan, first_period=first,
        today=_today(),
    )
    problems = eligibility.blocking(checks)
    pending = [c for c in checks if c.status == "pending"]
    if problems:
        raise ValidationError(f"Approbation impossible : {check_messages(checks)} Refusez la demande en la motivant, ou corrigez-la.")
    if pending:
        raise ValidationError("Renseignez d'abord le salaire de référence (net, ou de base pour un acompte) pour terminer les contrôles.")


def finalize_approved(loan):
    loan.status, loan.approved_at, loan.granted_amount = LoanStatus.APPROVED, timezone.now(), loan.requested_amount
    loan.save(update_fields=["status", "approved_at", "granted_amount", "updated_at"])


def simulate(loan, first_period=None):
    first = first_period or (_today().replace(day=1) if loan.category == LoanCategory.ADVANCE
                             else add_months(_today().replace(day=1), 1 + loan.deferral_months))
    return build_schedule(loan.granted_amount or loan.requested_amount, loan.annual_rate_pct, loan.duration_months, first, loan.interest_method)


@transaction.atomic
def grant_loan(actor, loan, *, signed_on, disbursed_on, disbursement_reference, first_due_period=None):
    """Décaisse un prêt approuvé : contrat et autorisation de retenue signés (F-RH-16), preuve de virement, échéancier généré."""
    rbac.require(actor, "loans.validate", loan)
    loan = Loan.objects.select_for_update().get(pk=loan.pk)
    if loan.status != LoanStatus.APPROVED:
        raise ValidationError("Seul un prêt approuvé peut être décaissé.")
    if not disbursement_reference or not disbursement_reference.strip():
        raise ValidationError("La preuve de virement (référence) est obligatoire.")
    if signed_on is None or disbursed_on is None:
        raise ValidationError("Les dates de signature et de versement sont obligatoires.")
    if loan.category == LoanCategory.ADVANCE:
        first = disbursed_on.replace(day=1)  # régularisation sur la paie du mois concerné
    else:
        first = (first_due_period or add_months(disbursed_on.replace(day=1), 1 + loan.deferral_months)).replace(day=1)
        if first < add_months(disbursed_on.replace(day=1), 1 + loan.deferral_months):
            raise ValidationError("La première retenue ne peut pas précéder la fin du différé.")
        envelope_checks = [c for c in eligibility.evaluate(
            loan.employee, loan.category, loan.policy, loan.granted_amount, loan.duration_months, loan.deferral_months,
            net_reference=loan.net_salary_reference, exclude_loan=loan, first_period=first, today=disbursed_on,
        ) if c.code == "envelope" and c.status == "fail"]
        if envelope_checks:
            raise ValidationError(envelope_checks[0].detail)
    for row in build_schedule(loan.granted_amount, loan.annual_rate_pct, loan.duration_months, first, loan.interest_method):
        LoanInstallment.objects.create(
            loan=loan, number=row["number"], due_period=row["period"], principal=row["principal"], interest=row["interest"], amount=row["amount"],
        )
    loan.signed_on, loan.disbursed_on, loan.disbursement_reference = signed_on, disbursed_on, disbursement_reference.strip()
    loan.first_due_period, loan.status = first, LoanStatus.ACTIVE
    loan.save()
    return loan


# --- Soldes et remboursements ---------------------------------------------------------------------------------------

def total_due(loan):
    return loan.installments.aggregate(t=Sum("amount"))["t"] or Decimal("0")


def total_repaid(loan):
    return loan.repayments.aggregate(t=Sum("amount"))["t"] or Decimal("0")


def remaining_due(loan):
    """Reste à rembourser (capital + intérêts restant à courir selon l'échéancier)."""
    return total_due(loan) - total_repaid(loan)


def outstanding_principal(loan):
    """Capital restant dû (capital des échéances non intégralement payées)."""
    return sum((i.principal for i in loan.installments.exclude(status=InstallmentStatus.PAID)), Decimal("0"))


def _reallocate(loan):
    """Répartit les remboursements cumulés sur les échéances, de la plus ancienne à la plus récente."""
    pool = total_repaid(loan)
    for inst in loan.installments.order_by("number"):
        paid = min(pool, inst.amount)
        pool -= paid
        status = InstallmentStatus.PAID if paid >= inst.amount else InstallmentStatus.PLANNED
        if inst.paid_amount != paid or inst.status != status:
            inst.paid_amount, inst.status = paid, status
            inst.save(update_fields=["paid_amount", "status", "updated_at"])


@transaction.atomic
def record_repayment(actor, loan, amount, date, *, mode=RepaymentMode.DIRECT, period=None, note=""):
    """Enregistre un remboursement (retenue sur paie, versement direct, solde de tout compte)."""
    if not (rbac.has_perm(actor, "loans.update", loan) or rbac.has_perm(actor, "loans.validate", loan)):
        raise PermissionDenied("Droit insuffisant pour enregistrer un remboursement.")
    loan = Loan.objects.select_for_update().get(pk=loan.pk)
    if loan.status != LoanStatus.ACTIVE:
        raise ValidationError("Seul un prêt en remboursement accepte des remboursements.")
    amount = Decimal(amount)
    if amount <= 0:
        raise ValidationError("Le montant doit être positif.")
    if amount > remaining_due(loan):
        raise ValidationError(f"Le montant dépasse le reste dû ({remaining_due(loan):,.0f} FCFA).".replace(",", " "))
    LoanRepayment.objects.create(loan=loan, date=date, amount=amount, mode=mode, period=period, note=note)
    _reallocate(loan)
    if remaining_due(loan) == 0:
        loan.status = LoanStatus.SETTLED
        loan.save(update_fields=["status", "updated_at"])
    return loan


@transaction.atomic
def cancel_loan(actor, loan, reason=""):
    """Annule une demande non décaissée : par le demandeur avant approbation, ou par les profils habilités (``loans.validate``)."""
    own = getattr(actor, "employee_id", None) == loan.employee_id
    hr = rbac.has_perm(actor, "loans.validate", loan)
    if not (hr or (own and loan.status == LoanStatus.REQUESTED and rbac.has_perm(actor, "loans.create", loan))):
        raise PermissionDenied("Annulation non autorisée.")
    if loan.status == LoanStatus.REQUESTED and loan.approval_id:
        approvals.cancel(actor, loan.approval, reason)  # le rappel approval_cancelled passe le statut à « annulé » en base
        loan.refresh_from_db()  # sinon l'enregistrement ci-dessous réécrirait l'ancien statut
    elif loan.status == LoanStatus.APPROVED:
        loan.status = LoanStatus.CANCELLED
    else:
        raise ValidationError("Ce prêt ne peut plus être annulé (décaissé ou clos).")
    loan.cancel_reason = reason[:300]
    loan.save(update_fields=["status", "cancel_reason", "updated_at"])
    return loan


@transaction.atomic
def _require_policy_admin(actor):
    if not (rbac.has_perm(actor, "loans.validate") and rbac.has_global_perm(actor, "loans.validate")):
        raise PermissionDenied("Réglage réservé aux profils habilités (périmètre global).")


def save_policy(actor, **fields):
    _require_policy_admin(actor)
    policy = LoanPolicy(**fields)
    policy.full_clean()
    policy.save()
    return policy


@transaction.atomic
def validate_policy(actor, policy):
    _require_policy_admin(actor)
    if policy.validated_at:
        raise ValidationError("Cette politique est déjà validée.")
    policy.validated_by, policy.validated_at = actor, timezone.now()
    policy.save()
    return policy


# --- Interfaces vers la paie (étape 4c) et les contrats -----------------------------------------------------------

def installments_due(period, entity_id=None):
    """Échéances à retenir sur la paie du mois ``period`` (1er du mois) : prêts en remboursement, non soldées."""
    qs = LoanInstallment.objects.filter(due_period=period, loan__status=LoanStatus.ACTIVE).exclude(status=InstallmentStatus.PAID).select_related("loan__employee")
    if entity_id:
        qs = qs.filter(loan__employee__home_entity_id=entity_id)
    return qs


def outstanding_for_employee(employee):
    """Prêts en remboursement avec leur reste dû (rupture de contrat : exigibles, manuel RH §8.9)."""
    return [(loan, remaining_due(loan)) for loan in Loan.objects.filter(employee=employee, status=LoanStatus.ACTIVE) if remaining_due(loan) > 0]


def loan_checks(loan):
    """Contrôles d'éligibilité à jour pour l'affichage (avec les références de salaire déjà saisies)."""
    first = (add_months(_today().replace(day=1), 1 + loan.deferral_months) if loan.category != LoanCategory.ADVANCE else _today().replace(day=1))
    return eligibility.evaluate(
        loan.employee, loan.category, loan.policy, loan.granted_amount or loan.requested_amount, loan.duration_months, loan.deferral_months,
        net_reference=loan.net_salary_reference, base_reference=loan.base_salary_reference, exclude_loan=loan, first_period=first,
        today=_today(),
    )


@transaction.atomic
def update_policy(actor, policy, **fields):
    """Modifie une politique NON validée. Une politique validée est figée : créer une nouvelle version."""
    _require_policy_admin(actor)
    if policy.validated_at:
        raise ValidationError("Politique validée : créez une nouvelle version plutôt que de la modifier.")
    for k, v in fields.items():
        setattr(policy, k, v)
    policy.full_clean()
    policy.save()
    return policy


@transaction.atomic
def new_policy_version(actor, policy, valid_from=None):
    """Copie une politique avec une nouvelle date d'effet (l'ancienne est close la veille) ; la copie est à valider."""
    _require_policy_admin(actor)
    valid_from = valid_from or _today()
    if valid_from <= policy.valid_from:
        raise ValidationError("La nouvelle version doit commencer après l'actuelle.")
    policy.valid_to = valid_from - datetime.timedelta(days=1)
    policy.save(update_fields=["valid_to", "updated_at"])
    fields = {f.name: getattr(policy, f.name) for f in LoanPolicy._meta.concrete_fields
              if f.name not in ("id", "created_at", "updated_at", "created_by", "archived_at", "validated_by", "validated_at", "valid_from", "valid_to")}
    new = LoanPolicy(valid_from=valid_from, **fields)
    new.full_clean()
    new.save()
    return new
