"""Services métier des congés : décompte des jours, demandes, circuit de validation, journal des soldes, acquisition, absences.

Règles : manuel RH ESA-MRH-01 v10.4 §7 (acquisition 2 jours par mois — confirmée ; préavis 5 jours ouvrés ; permissions
exceptionnelles avec justificatif sous 8 jours ; permissions de courte durée > 2 h ; absences justifiées ou non).
"""
import calendar
import datetime
from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from apps.accounts import rbac
from apps.core import approvals, params
from apps.core.files import validate_upload

from .models import (
    Absence, AbsenceKind, Holiday, LeaveAttachment, LeaveKind, LeaveLedgerEntry, LeavePolicy, LeaveRequest, LeaveType,
    LedgerKind, RequestStatus, Settlement,
)

ONE = Decimal("1")
HALF = Decimal("0.5")
Q2 = Decimal("0.01")


def _today():
    return timezone.localdate()


# --- Décompte des jours -------------------------------------------------------------------------------------------

def holiday_dates(start, end, entity_id=None):
    qs = Holiday.objects.filter(date__range=(start, end)).filter(Q(entity__isnull=True) | Q(entity_id=entity_id))
    return set(qs.values_list("date", flat=True))


def is_counted_day(day, holidays, mode):
    limit = 6 if mode == "ouvrables" else 5  # lundi=0 … samedi=5
    return day.weekday() < limit and day not in holidays


def count_days(start, end, *, start_half=False, end_half=False, entity_id=None, mode=None):
    """Jours décomptés entre deux dates incluses (week-ends et jours fériés exclus selon le mode ; demi-journées admises)."""
    mode = mode or params.get_raw("leaves.counting_mode")
    holidays = holiday_dates(start, end, entity_id)
    total, day = Decimal("0"), start
    while day <= end:
        if is_counted_day(day, holidays, mode):
            total += ONE
        day += datetime.timedelta(days=1)
    if start == end:
        if (start_half or end_half) and total:
            total = HALF
    else:
        if start_half and is_counted_day(start, holidays, mode):
            total -= HALF
        if end_half and is_counted_day(end, holidays, mode):
            total -= HALF
    return total


def working_days_between(start, end, entity_id=None):
    """Jours ouvrés (lundi–vendredi, hors fériés) entre ``start`` (inclus) et ``end`` (exclu), pour le préavis."""
    holidays = holiday_dates(start, end, entity_id)
    n, day = 0, start
    while day < end:
        if is_counted_day(day, holidays, "ouvres"):
            n += 1
        day += datetime.timedelta(days=1)
    return n


# --- Soldes ---------------------------------------------------------------------------------------------------------

def balance_by_year(employee):
    rows = LeaveLedgerEntry.objects.filter(employee=employee).values("year").annotate(total=Sum("delta")).order_by("year")
    return {r["year"]: r["total"] for r in rows}


def balance(employee):
    return sum(balance_by_year(employee).values(), Decimal("0"))


def reserved(employee):
    """Jours en cours de validation (réservés) sur des types décomptés du solde."""
    total = Decimal("0")
    for r in LeaveRequest.objects.filter(employee=employee, status=RequestStatus.SUBMITTED).select_related("leave_type"):
        if _deducts(r.leave_type, r.settlement):
            total += r.days
    return total


def available(employee):
    return balance(employee) - reserved(employee)


def _deducts(leave_type, settlement):
    if leave_type.kind == LeaveKind.SHORT:
        return settlement == Settlement.DEDUCT
    return leave_type.deducts_balance


def _consume(employee, days, *, kind, effective_date, request=None, absence=None, reason=""):
    """Débite ``days`` en priorité sur les années d'acquisition les plus anciennes ; le reste (solde négatif admis) sur l'année en cours."""
    remaining = days
    for year, total in balance_by_year(employee).items():
        if remaining <= 0:
            break
        if total > 0:
            take = min(total, remaining)
            LeaveLedgerEntry.objects.create(
                employee=employee, kind=kind, year=year, delta=-take, effective_date=effective_date, request=request,
                absence=absence, reason=reason,
            )
            remaining -= take
    if remaining > 0:
        LeaveLedgerEntry.objects.create(
            employee=employee, kind=kind, year=effective_date.year, delta=-remaining, effective_date=effective_date,
            request=request, absence=absence, reason=reason,
        )


# --- Demandes ---------------------------------------------------------------------------------------------------------

@transaction.atomic
def request_leave(actor, employee, leave_type, start_date, end_date, *, start_half=False, end_half=False, hours=None,
                  settlement="", reason=""):
    """Dépose une demande et l'engage dans son circuit de validation.

    Les profils RH (``leaves.validate``) peuvent saisir pour un collaborateur sans préavis ni contrainte de rétroactivité.
    """
    candidate = LeaveRequest(employee=employee)
    rbac.require(actor, "leaves.create", candidate)
    if employee.status == "exited" or employee.is_archived:
        raise ValidationError("L'employé est sorti ou archivé.")
    if end_date < start_date:
        raise ValidationError("La date de fin ne peut pas précéder la date de début.")
    hr = rbac.has_perm(actor, "leaves.update", candidate)  # profil RH : saisie pour un tiers, sans préavis
    entity_id = employee.home_entity_id
    per_day_hours = Decimal(params.get_int("leaves.hours_per_day"))

    if leave_type.kind == LeaveKind.SHORT:
        if start_date != end_date:
            raise ValidationError("Une permission de courte durée porte sur une seule journée.")
        if hours is None or hours <= 0 or hours > per_day_hours:
            raise ValidationError(f"Indiquez une durée en heures (maximum {per_day_hours} h).")
        if hours <= 2:
            raise ValidationError("Jusqu'à 2 heures, l'accord du supérieur par courriel suffit : aucune demande n'est requise (manuel RH §7.6).")
        if settlement not in dict(Settlement.choices):
            raise ValidationError("Précisez l'imputation : décomptée des congés, récupérée ou non rémunérée.")
        days = (hours / per_day_hours).quantize(Q2, ROUND_HALF_UP)
    else:
        hours, settlement = None, ""
        days = count_days(start_date, end_date, start_half=start_half, end_half=end_half, entity_id=entity_id)
    if days <= 0:
        raise ValidationError("Aucun jour décompté sur cette période (week-end ou jours fériés).")
    if leave_type.max_days is not None and days > leave_type.max_days:
        raise ValidationError(f"« {leave_type.label} » est limité à {leave_type.max_days} jour(s).")

    today = _today()
    if not hr:
        if start_date < today and not leave_type.allow_retroactive:
            raise ValidationError("Cette demande ne peut pas être rétroactive : adressez-vous aux RH.")
        required = leave_type.min_notice_days
        if required is None:
            required = params.get_int("leaves.notice_working_days") if leave_type.kind in (LeaveKind.ANNUAL, LeaveKind.UNPAID) else 0
        if required and working_days_between(today, start_date, entity_id) < required:
            raise ValidationError(f"Préavis insuffisant : {required} jours ouvrés minimum avant le départ.")

    if _deducts(leave_type, settlement) and not leave_type.allow_negative:
        if available(employee) < days:
            raise ValidationError(f"Solde insuffisant : {available(employee)} jour(s) disponible(s), {days} demandé(s).")

    request = LeaveRequest(
        employee=employee, leave_type=leave_type, start_date=start_date, end_date=end_date, start_half=start_half,
        end_half=end_half, hours=hours, days=days, settlement=settlement, reason=reason,
        proof_due_on=(end_date + datetime.timedelta(days=leave_type.proof_deadline_days)) if leave_type.requires_proof and leave_type.proof_deadline_days else None,
    )
    request.full_clean()
    request.save()
    flow_key = leave_type.flow_key
    request.approval = approvals.submit(request, flow_key, requester=actor, entity_id=entity_id)
    request.save(update_fields=["approval", "updated_at"])
    return request


def finalize_approved(request):
    """Appelé à l'approbation finale : statut, puis écritures de consommation du solde."""
    request.status, request.decided_at = RequestStatus.APPROVED, timezone.now()
    request.save(update_fields=["status", "decided_at", "updated_at"])
    if _deducts(request.leave_type, request.settlement):
        _consume(request.employee, request.days, kind=LedgerKind.USE, effective_date=request.start_date, request=request,
                 reason=f"{request.leave_type.label} {request.start_date:%d/%m/%Y}")


@transaction.atomic
def cancel_leave(actor, request, reason=""):
    """Annule une demande. Le demandeur peut annuler avant le début ; les RH (``leaves.validate``) à tout moment. Rend les jours consommés."""
    own = getattr(actor, "employee_id", None) == request.employee_id
    hr = rbac.has_perm(actor, "leaves.update", request)
    if not (hr or (own and request.start_date > _today() and rbac.has_perm(actor, "leaves.create", request))):
        raise PermissionDenied("Annulation non autorisée.")
    if request.status not in (RequestStatus.SUBMITTED, RequestStatus.APPROVED):
        raise ValidationError("Cette demande ne peut plus être annulée.")
    was_approved = request.status == RequestStatus.APPROVED
    if request.status == RequestStatus.SUBMITTED and request.approval_id:
        approvals.cancel(actor, request.approval, reason)  # rappel approval_cancelled → statut annulé
    else:
        request.status = RequestStatus.CANCELLED
        request.save(update_fields=["status", "updated_at"])
    if was_approved:
        for entry in request.ledger_entries.filter(kind=LedgerKind.USE):
            LeaveLedgerEntry.objects.create(
                employee=request.employee, kind=LedgerKind.REFUND, year=entry.year, delta=-entry.delta,
                effective_date=_today(), request=request, reason=f"Annulation : {reason}"[:300],
            )
    return request


@transaction.atomic
def add_attachment(actor, request, uploaded_file):
    own = getattr(actor, "employee_id", None) == request.employee_id
    if not (own or rbac.has_perm(actor, "leaves.update", request)):
        raise PermissionDenied("Ajout de justificatif non autorisé.")
    rbac.require(actor, "leaves.view", request)
    meta = validate_upload(uploaded_file)
    att = LeaveAttachment(request=request, original_name=uploaded_file.name[:255], checksum=meta["checksum"])
    att.file = uploaded_file
    att.save()
    return att


def open_attachment(actor, attachment):
    from apps.audit import services as audit

    rbac.require(actor, "leaves.view", attachment.request)
    audit.log_event("leaves", f"Téléchargement du justificatif « {attachment.original_name} »", instance=attachment)
    return attachment.file.open("rb")


# --- Acquisition ------------------------------------------------------------------------------------------------------

def policy_for(entity_id, on_date):
    qs = LeavePolicy.objects.filter(valid_from__lte=on_date).filter(Q(valid_to__isnull=True) | Q(valid_to__gte=on_date))
    return qs.filter(entity_id=entity_id).first() or qs.filter(entity__isnull=True).first()


def _covered_days(employee, month_start, month_end):
    """Jours du mois couverts par un contrat de travail, hors suspensions non rémunérées et congés suspendant l'acquisition."""
    from apps.contracts.models import EMPLOYMENT_TYPES, Contract, ContractStatus

    covered = set()
    contracts = Contract.objects.filter(employee=employee, contract_type__in=list(EMPLOYMENT_TYPES)).exclude(status=ContractStatus.DRAFT)
    for c in contracts.filter(start_date__lte=month_end).filter(Q(end_date__isnull=True) | Q(end_date__gte=month_start)):
        last = c.ended_on if (c.ended_on and (c.end_date is None or c.ended_on < c.end_date)) else c.end_date
        lo, hi = max(c.start_date, month_start), min(last or month_end, month_end)
        d = lo
        while d <= hi:
            covered.add(d)
            d += datetime.timedelta(days=1)
        for s in c.suspensions.filter(is_paid=False):
            d = max(s.start_date, month_start)
            stop = min(s.end_date or month_end, month_end)
            while d <= stop:
                covered.discard(d)
                d += datetime.timedelta(days=1)
    for r in LeaveRequest.objects.filter(employee=employee, status=RequestStatus.APPROVED, leave_type__suspends_accrual=True,
                                         start_date__lte=month_end, end_date__gte=month_start):
        d = max(r.start_date, month_start)
        while d <= min(r.end_date, month_end):
            covered.discard(d)
            d += datetime.timedelta(days=1)
    return covered


def accrue_month(period):
    """Crédite les jours acquis du mois ``period`` (1er du mois) à tous les employés concernés. Idempotent.

    Un mois n'est crédité qu'une fois par employé (contrainte en base). Mode « full_month » : mois complet de service
    requis ; mode « prorata » : proportion des jours couverts. Les contrats de prestation sont exclus.
    """
    from apps.employees.models import Employee

    period = period.replace(day=1)
    last_day = calendar.monthrange(period.year, period.month)[1]
    month_end = period.replace(day=last_day)
    mode = params.get_raw("leaves.partial_month_mode")
    created = 0
    for employee in Employee.all_objects.all().iterator():
        if LeaveLedgerEntry.all_objects.filter(employee=employee, kind=LedgerKind.ACCRUAL, period=period, archived_at__isnull=True).exists():
            continue
        policy = policy_for(employee.home_entity_id, month_end)
        if policy is None:
            continue
        covered = len(_covered_days(employee, period, month_end))
        if covered == 0 or (mode == "full_month" and covered < last_day):
            continue
        amount = policy.accrual_days_per_month if mode == "full_month" else (
            policy.accrual_days_per_month * covered / last_day).quantize(Q2, ROUND_HALF_UP)
        LeaveLedgerEntry.objects.create(
            employee=employee, kind=LedgerKind.ACCRUAL, year=period.year, delta=amount, period=period, effective_date=month_end,
            reason=f"Acquisition {period:%m/%Y} ({policy.accrual_days_per_month} j/mois)",
        )
        created += 1
    return created


def can_configure(actor):
    """Réglages communs (politique, jours fériés, acquisition) : profil RH détenant les droits en périmètre GLOBAL."""
    return rbac.has_perm(actor, "leaves.update") and rbac.has_global_perm(actor, "leaves.validate")


def _require_config(actor):
    if not can_configure(actor):
        raise PermissionDenied("Réglage réservé aux ressources humaines (périmètre global).")


def run_accrual(actor, period):
    _require_config(actor)
    return accrue_month(period)


@transaction.atomic
def adjust_balance(actor, employee, days, reason, year=None):
    """Ajustement manuel (soldes d'ouverture, régularisation). Motif obligatoire ; tracé au journal d'audit."""
    rbac.require(actor, "leaves.update", employee)
    rbac.require(actor, "leaves.validate", employee)
    if not reason or not reason.strip():
        raise ValidationError("Un motif est obligatoire.")
    if days == 0:
        raise ValidationError("L'ajustement ne peut pas être nul.")
    return LeaveLedgerEntry.objects.create(
        employee=employee, kind=LedgerKind.ADJUSTMENT, year=year or _today().year, delta=days, effective_date=_today(), reason=reason.strip(),
    )


# --- Politique, jours fériés ------------------------------------------------------------------------------------------

@transaction.atomic
def save_policy(actor, *, entity, accrual_days_per_month, valid_from, valid_to=None, source=""):
    _require_config(actor)
    policy = LeavePolicy(entity=entity, accrual_days_per_month=accrual_days_per_month, valid_from=valid_from, valid_to=valid_to, source=source)
    policy.full_clean()
    policy.save()
    return policy


@transaction.atomic
def validate_policy(actor, policy):
    _require_config(actor)
    if policy.validated_at:
        raise ValidationError("Cette politique est déjà validée.")
    policy.validated_by, policy.validated_at = actor, timezone.now()
    policy.save()
    return policy


@transaction.atomic
def add_holiday(actor, date, label, entity=None):
    _require_config(actor)
    h = Holiday(date=date, label=label, entity=entity)
    h.full_clean()
    h.save()
    return h


@transaction.atomic
def remove_holiday(actor, holiday):
    _require_config(actor)
    holiday.archive()


# --- Absences ---------------------------------------------------------------------------------------------------------

@transaction.atomic
def record_absence(actor, employee, kind, start_date, end_date, *, pay_treatment=None, proof_received=False, reason="",
                   explanation_requested=False):
    """Enregistre une absence constatée.

    - Maladie : rémunération gérée par le maintien de salaire selon l'ancienneté (moteur de paie, 4c) ; repos sanitaire :
      4 jours maximum, renouvelable une fois (8), justificatif obligatoire ; au-delà : arrêt de travail ou absence non justifiée.
    - Imprévue justifiée : imputée sur les congés ou non rémunérée, au choix du collaborateur (à préciser).
    - Non justifiée : non rémunérée, ou imputée sur les congés à la demande écrite du collaborateur.
    """
    rbac.require(actor, "leaves.update", Absence(employee=employee))  # constatation RH : un employé ne déclare pas sa propre absence
    if end_date < start_date:
        raise ValidationError("La date de fin ne peut pas précéder la date de début.")
    days = count_days(start_date, end_date, entity_id=employee.home_entity_id)
    if days <= 0:
        raise ValidationError("Aucun jour décompté sur cette période.")
    if kind in (AbsenceKind.SICK_SHORT, AbsenceKind.SICK_CERTIFIED) and not proof_received:
        raise ValidationError("Un justificatif médical est obligatoire ; à défaut, enregistrez l'absence comme non justifiée.")
    if kind == AbsenceKind.SICK_SHORT and days > 8:
        raise ValidationError("Repos sanitaire : 4 jours maximum, renouvelable une fois ; au-delà, un arrêt de travail est requis.")
    if kind in (AbsenceKind.SICK_SHORT, AbsenceKind.SICK_CERTIFIED):
        pay_treatment = "paid"
    elif kind == AbsenceKind.UNJUSTIFIED:
        pay_treatment = pay_treatment or "unpaid"
        if pay_treatment == "paid":
            raise ValidationError("Une absence non justifiée n'est pas rémunérée.")
    else:  # imprévue justifiée
        if pay_treatment not in ("unpaid", "charged_to_leave"):
            raise ValidationError("Précisez : imputée sur les congés ou non rémunérée (choix du collaborateur).")
    overlap = (
        Absence.objects.filter(employee=employee, start_date__lte=end_date, end_date__gte=start_date).exists()
        or LeaveRequest.objects.filter(employee=employee, status__in=[RequestStatus.SUBMITTED, RequestStatus.APPROVED],
                                       start_date__lte=end_date, end_date__gte=start_date).exists()
    )
    if overlap:
        raise ValidationError("Cette période chevauche une absence ou un congé existant.")
    if pay_treatment == "charged_to_leave" and available(employee) < days:
        raise ValidationError(f"Solde insuffisant pour imputer l'absence : {available(employee)} jour(s) disponible(s).")
    absence = Absence(
        employee=employee, kind=kind, start_date=start_date, end_date=end_date, days=days, pay_treatment=pay_treatment,
        proof_received=proof_received, reason=reason, explanation_requested=explanation_requested,
    )
    absence.full_clean()
    absence.save()
    if pay_treatment == "charged_to_leave":
        _consume(employee, days, kind=LedgerKind.USE, effective_date=start_date, absence=absence, reason=f"Absence imputée {start_date:%d/%m/%Y}")
    return absence


def unpaid_days(employee, start, end):
    """Jours non rémunérés de ``employee`` dans [start, end] (absences + congés sans solde approuvés + permissions non rémunérées).

    Point d'entrée du moteur de paie (étape 4c). Les jours sont décomptés selon le mode ``leaves.counting_mode``.
    """
    total = Decimal("0")
    entity_id = employee.home_entity_id
    for a in Absence.objects.filter(employee=employee, pay_treatment="unpaid", start_date__lte=end, end_date__gte=start):
        total += count_days(max(a.start_date, start), min(a.end_date, end), entity_id=entity_id)
    qs = LeaveRequest.objects.filter(employee=employee, status=RequestStatus.APPROVED, start_date__lte=end, end_date__gte=start)
    for r in qs.select_related("leave_type"):
        if r.leave_type.kind == LeaveKind.SHORT:
            if r.settlement == Settlement.UNPAID and start <= r.start_date <= end:
                total += r.days
        elif r.leave_type.pay_rule == "none":
            total += count_days(max(r.start_date, start), min(r.end_date, end), entity_id=entity_id)
    return total
