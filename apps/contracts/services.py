"""Services métier des contrats : cycle de vie, rémunération, avenants, suspensions, affectations.

Règles de contrôle (séparation des rôles) :
  - création et édition d'un BROUILLON : ``contracts.create`` / ``contracts.update`` (ex. gestionnaire RH) ;
  - validation, fin, renouvellement, avenant, suspension : ``contracts.validate`` (ex. responsable RH, direction) ;
  - toute rémunération : en plus ``employees.view_salary``.
Un contrat validé n'est plus modifiable directement : toute évolution passe par un avenant.
"""
import datetime

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.accounts import rbac

from .models import (
    SALARIED_TYPES, Assignment, AssignmentNature, Contract, ContractAmendment, ContractStatus, ContractSuspension,
    FIXED_TERM_TYPES, ContractType, EMPLOYMENT_TYPES, SalaryTerm,
)

DAY = datetime.timedelta(days=1)
DRAFT_FIELDS = (
    "employee", "contract_type", "legal_employer", "managing_entity", "client", "position", "start_date", "end_date",
    "trial_end_date", "notes",
)
AMENDABLE = ("end_date", "position", "client", "managing_entity", "trial_end_date")


def _today():
    return timezone.localdate()


def _overlaps(a_start, a_end, b_start, b_end):
    """Chevauchement de deux périodes fermées ; une fin ``None`` signifie « sans limite »."""
    return (a_end is None or a_end >= b_start) and (b_end is None or b_end >= a_start)


def _save_clean(instance, **fields):
    for name, value in fields.items():
        setattr(instance, name, value)
    instance.full_clean()
    instance.save()
    return instance


def _require_open(contract):
    if not contract.is_open:
        raise ValidationError("Cette opération exige un contrat en cours ou suspendu.")


# --- Brouillon ---------------------------------------------------------------------------------------------------

@transaction.atomic
def create_contract(actor, **fields):
    data = {k: v for k, v in fields.items() if k in DRAFT_FIELDS}
    rbac.require(actor, "contracts.create", Contract(**data))
    contract = Contract(status=ContractStatus.DRAFT, **data)
    contract.full_clean(exclude=["number"])
    contract.save()
    return contract


@transaction.atomic
def update_contract(actor, contract, **fields):
    rbac.require(actor, "contracts.update", contract)
    if contract.status != ContractStatus.DRAFT:
        raise ValidationError("Un contrat validé ne se modifie pas directement : enregistrez un avenant.")
    _save_clean(contract, **{k: v for k, v in fields.items() if k in DRAFT_FIELDS})
    rbac.require(actor, "contracts.update", contract)  # le nouveau périmètre doit rester autorisé
    return contract


@transaction.atomic
def archive_contract(actor, contract):
    """Archive un BROUILLON (donnée de travail sans effet). Droit requis : modification de contrat."""
    rbac.require(actor, "contracts.update", contract)
    if contract.status != ContractStatus.DRAFT:
        raise ValidationError("Seul un brouillon peut être archivé ; un contrat validé se termine ou se renouvelle.")
    contract.archive()


# --- Rémunération ------------------------------------------------------------------------------------------------

def _close_previous_salary(contract, new_from):
    current = contract.salary_terms.filter(valid_to__isnull=True).first()
    if current is not None:
        if new_from <= current.valid_from:
            raise ValidationError("La date d'effet doit être postérieure au début de la rémunération actuelle.")
        current.valid_to = new_from - DAY
        current.save(update_fields=["valid_to", "updated_at"])


def _new_salary_term(contract, valid_from, mode, base_salary, negotiated_net):
    _close_previous_salary(contract, valid_from)
    term = SalaryTerm(contract=contract, valid_from=valid_from, mode=mode, base_salary=base_salary, negotiated_net=negotiated_net)
    term.full_clean()
    term.save()
    return term


@transaction.atomic
def add_salary_term(actor, contract, *, valid_from, mode, base_salary=None, negotiated_net=None):
    """Saisit la rémunération d'un contrat BROUILLON (après validation : avenant)."""
    rbac.require(actor, "contracts.update", contract)
    rbac.require(actor, "employees.view_salary", contract)
    if contract.status != ContractStatus.DRAFT:
        raise ValidationError("Contrat validé : modifiez la rémunération par un avenant.")
    return _new_salary_term(contract, valid_from, mode, base_salary, negotiated_net)


def salary_terms_for(actor, contract):
    """Rémunérations visibles par l'acteur (vide sans la permission champ)."""
    if not rbac.has_perm(actor, "employees.view_salary", contract):
        return SalaryTerm.objects.none()
    return contract.salary_terms.all()


# --- Cycle de vie ------------------------------------------------------------------------------------------------

@transaction.atomic
def activate_contract(actor, contract):
    """Valide un brouillon : contrôles de cohérence puis passage « en cours »."""
    rbac.require(actor, "contracts.validate", contract)
    if contract.status != ContractStatus.DRAFT:
        raise ValidationError("Seul un brouillon peut être validé.")
    contract.full_clean()
    emp = contract.employee
    if emp.status == "exited" or emp.is_archived:
        raise ValidationError("L'employé est sorti ou archivé.")
    if contract.contract_type in SALARIED_TYPES:
        if not contract.salary_terms.filter(valid_from__lte=contract.start_date).exists():
            raise ValidationError("Renseignez la rémunération (en vigueur dès le début du contrat) avant la validation.")
        if contract.contract_type in EMPLOYMENT_TYPES:
            for other in emp.contracts.filter(status__in=[ContractStatus.ACTIVE, ContractStatus.SUSPENDED],
                                              contract_type__in=list(EMPLOYMENT_TYPES)).exclude(pk=contract.pk):
                if _overlaps(contract.start_date, contract.end_date, other.start_date, other.end_date):
                    raise ValidationError(f"Ce contrat chevauche le contrat {other.number} encore en vigueur.")
    contract.status = ContractStatus.ACTIVE
    contract.activated_by = actor
    contract.activated_at = timezone.now()
    contract.save()
    return contract


def _close_dependents(contract, ended_on):
    for term in contract.salary_terms.filter(valid_from__lte=ended_on):
        if term.valid_to is None or term.valid_to > ended_on:
            term.valid_to = ended_on
            term.save(update_fields=["valid_to", "updated_at"])
    for susp in contract.suspensions.all():
        if susp.end_date is None or susp.end_date > ended_on:
            susp.end_date = max(ended_on, susp.start_date)
            susp.save(update_fields=["end_date", "updated_at"])
    for a in contract.assignments.filter(start_date__lte=ended_on):
        if a.end_date is None or a.end_date > ended_on:
            a.end_date = ended_on
            a.save(update_fields=["end_date", "updated_at"])


@transaction.atomic
def end_contract(actor, contract, *, ended_on, reason=""):
    """Termine un contrat (échéance ou rupture anticipée). Clôture rémunération, suspensions et affectations liées.

    N'enregistre PAS la sortie de l'employé : c'est une opération distincte (dossier employé).
    """
    rbac.require(actor, "contracts.validate", contract)
    _require_open(contract)
    if ended_on < contract.start_date:
        raise ValidationError("La date de fin effective ne peut pas précéder le début du contrat.")
    if contract.end_date and ended_on > contract.end_date:
        raise ValidationError("La date de fin effective dépasse la date de fin prévue : enregistrez un avenant de prolongation.")
    contract.status = ContractStatus.ENDED
    contract.ended_on = ended_on
    contract.end_reason = reason
    # Un CDI n'a jamais de date de fin prévue : sa rupture n'est portée que par ``ended_on``.
    if contract.contract_type != ContractType.CDI and (contract.end_date is None or contract.end_date > ended_on):
        contract.end_date = ended_on
    contract.full_clean()
    contract.save()
    _close_dependents(contract, ended_on)
    return contract


@transaction.atomic
def renew_contract(actor, contract, *, new_end_date, new_start_date=None, position=None, salary=None):
    """Renouvelle un contrat à durée déterminée : crée le contrat suivant (en cours) et marque l'ancien « renouvelé ».

    ``salary`` (dict mode/base_salary/negotiated_net) : nouvelle rémunération ; sinon la dernière est reconduite.
    Les limites légales de renouvellement des CDD ne sont PAS contrôlées ici (à valider avec la réglementation).
    """
    rbac.require(actor, "contracts.validate", contract)
    rbac.require(actor, "employees.view_salary", contract)
    if contract.status != ContractStatus.ACTIVE:
        raise ValidationError("Seul un contrat en cours peut être renouvelé.")
    if contract.end_date is None:
        raise ValidationError("Ce contrat n'a pas de date de fin : il n'y a rien à renouveler.")
    new_start = new_start_date or (contract.end_date + DAY)
    if new_start <= contract.end_date:
        raise ValidationError("Le contrat renouvelé doit commencer après la fin du contrat actuel.")
    last_term = contract.salary_terms.order_by("-valid_from").first()
    new = Contract(
        employee=contract.employee, contract_type=contract.contract_type, legal_employer=contract.legal_employer,
        managing_entity=contract.managing_entity, client=contract.client, position=position or contract.position,
        start_date=new_start, end_date=new_end_date, status=ContractStatus.ACTIVE, renews=contract,
        activated_by=actor, activated_at=timezone.now(),
    )
    new.full_clean(exclude=["number"])
    new.save()
    ended = contract.end_date
    contract.status = ContractStatus.RENEWED
    contract.ended_on = ended
    contract.end_reason = f"Renouvelé par {new.number}"
    contract.save()
    _close_dependents(contract, ended)
    if salary:
        _new_salary_term_for_new(new, new_start, salary)
    elif last_term is not None:
        _new_salary_term_for_new(new, new_start, {
            "mode": last_term.mode, "base_salary": last_term.base_salary, "negotiated_net": last_term.negotiated_net,
        })
    return new


def _new_salary_term_for_new(contract, valid_from, salary):
    term = SalaryTerm(
        contract=contract, valid_from=valid_from, mode=salary["mode"],
        base_salary=salary.get("base_salary"), negotiated_net=salary.get("negotiated_net"),
    )
    term.full_clean()
    term.save()
    return term


# --- Suspensions -------------------------------------------------------------------------------------------------

def refresh_status(contract):
    """Aligne « en cours » / « suspendu » sur les suspensions couvrant la date du jour."""
    if contract.status not in (ContractStatus.ACTIVE, ContractStatus.SUSPENDED):
        return contract
    today = _today()
    on = any(s.start_date <= today and (s.end_date is None or s.end_date >= today) for s in contract.suspensions.all())
    wanted = ContractStatus.SUSPENDED if on else ContractStatus.ACTIVE
    if contract.status != wanted:
        contract.status = wanted
        contract.save(update_fields=["status", "updated_at"])
    return contract


@transaction.atomic
def suspend_contract(actor, contract, *, start_date, reason, is_paid=False, end_date=None):
    rbac.require(actor, "contracts.validate", contract)
    _require_open(contract)
    if start_date < contract.start_date or (contract.end_date and start_date > contract.end_date):
        raise ValidationError("La suspension doit commencer pendant la durée du contrat.")
    for s in contract.suspensions.all():
        if _overlaps(start_date, end_date, s.start_date, s.end_date):
            raise ValidationError("Cette suspension chevauche une suspension existante.")
    susp = ContractSuspension(contract=contract, start_date=start_date, end_date=end_date, reason=reason, is_paid=is_paid)
    susp.full_clean()
    susp.save()
    refresh_status(contract)
    return susp


@transaction.atomic
def end_suspension(actor, suspension, end_date):
    rbac.require(actor, "contracts.validate", suspension.contract)
    _save_clean(suspension, end_date=end_date)
    refresh_status(suspension.contract)
    return suspension


# --- Avenants ----------------------------------------------------------------------------------------------------

@transaction.atomic
def apply_amendment(actor, contract, *, effective_date, subject, changes=None, salary=None, document=None):
    """Enregistre un avenant et applique ses modifications au contrat.

    - ``changes`` : champs parmi ``AMENDABLE`` ; effet immédiat, la date d'effet ne peut donc pas être future.
    - ``salary``  : dict(mode, base_salary, negotiated_net[, valid_from]) ; les changements de rémunération peuvent
      être datés dans le futur. Les montants ne sont JAMAIS recopiés dans l'avenant (donnée sensible).
    """
    rbac.require(actor, "contracts.validate", contract)
    if salary:
        rbac.require(actor, "employees.view_salary", contract)
    _require_open(contract)
    changes = {k: v for k, v in (changes or {}).items() if k in AMENDABLE and v not in (None, "")}
    if not changes and not salary:
        raise ValidationError("L'avenant ne modifie rien.")
    if changes and effective_date > _today():
        raise ValidationError("Les modifications du contrat prennent effet immédiatement : la date d'effet ne peut pas être future.")
    recorded = {}
    if changes:
        before = {f: getattr(contract, f) for f in changes}
        for f, v in changes.items():
            setattr(contract, f, v)
        contract.full_clean()
        contract.save()
        for f, v in changes.items():
            recorded[f] = {"from": str(before[f]) if before[f] is not None else "", "to": str(v)}
    if salary:
        valid_from = salary.get("valid_from") or effective_date
        _new_salary_term(contract, valid_from, salary["mode"], salary.get("base_salary"), salary.get("negotiated_net"))
        recorded["salary"] = {"mode": salary["mode"], "valid_from": str(valid_from)}
    amendment = ContractAmendment(contract=contract, effective_date=effective_date, subject=subject, changes=recorded, document=document)
    amendment.full_clean()
    amendment.save()
    return amendment


# --- Affectations ------------------------------------------------------------------------------------------------

@transaction.atomic
def assign(actor, employee, *, nature, start_date, entity=None, client=None, department=None, contract=None,
           title="", description="", end_date=None):
    """Affecte un employé ; l'affectation en cours est clôturée la veille de la nouvelle (historique conservé)."""
    candidate = Assignment(employee=employee, nature=nature, entity=entity)
    rbac.require(actor, "contracts.update", candidate)
    if employee.status == "exited" or employee.is_archived:
        raise ValidationError("L'employé est sorti ou archivé.")
    if contract is not None and client is not None and contract.client_id and contract.client_id != client.pk:
        raise ValidationError("Le contrat sélectionné est lié à un autre client.")
    current = employee.assignments.filter(end_date__isnull=True).first()
    if current is not None:
        if start_date <= current.start_date:
            raise ValidationError("La nouvelle affectation doit commencer après le début de l'affectation actuelle.")
        current.end_date = start_date - DAY
        current.save(update_fields=["end_date", "updated_at"])
    assignment = Assignment(
        employee=employee, nature=nature, entity=entity, client=client, department=department, contract=contract,
        title=title, description=description, start_date=start_date, end_date=end_date,
    )
    assignment.full_clean()
    assignment.save()
    return assignment


@transaction.atomic
def end_assignment(actor, assignment, end_date):
    rbac.require(actor, "contracts.update", assignment)
    _save_clean(assignment, end_date=end_date)
    return assignment
