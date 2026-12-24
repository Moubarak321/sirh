"""Moteur de circuits d'approbation, indépendant des objets validés (congés, prêts, …).

Un objet « validable » (la cible) fournit :
  - ``employee``                 : l'employé concerné (jamais approbateur de sa propre demande) ;
  - ``get_rbac_context()``       : pour vérifier les périmètres des approbateurs ;
  - ``approval_approved(actor)`` : appelé quand la dernière étape est approuvée ;
  - ``approval_refused(actor, comment)`` / ``approval_cancelled(actor)`` : idem (facultatifs) ;
  - ``before_decision(actor, request, decision, data)`` : contrôle facultatif préalable à une décision.

Règles : les étapes sans approbateur disponible sont ignorées et tracées (sauf la dernière : erreur de configuration) ;
un utilisateur ne décide jamais sa propre demande ni deux fois la même étape.
"""
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from apps.accounts import rbac

from .models import ApprovalDecision, ApprovalFlow, ApprovalRequest


def get_flow(key, entity_id=None):
    qs = ApprovalFlow.objects.filter(key=key, is_active=True)
    flow = qs.filter(entity_id=entity_id).first() if entity_id else None
    flow = flow or qs.filter(entity__isnull=True).first()
    if flow is None:
        raise ValidationError(f"Circuit d'approbation « {key} » introuvable ou inactif.")
    return flow


def _excluded_user_ids(request_or_none, target, requester=None):
    from apps.accounts.models import User

    ids = set()
    emp_id = getattr(target, "employee_id", None)
    if emp_id:
        ids |= set(User.objects.filter(employee_id=emp_id).values_list("pk", flat=True))
    requester = requester or getattr(request_or_none, "requester", None)
    if requester is not None:
        ids.add(requester.pk)
    return ids


def _candidates(step, target, excluded_ids):
    """Utilisateurs pouvant décider ``step`` pour ``target``."""
    from apps.accounts.models import User, UserRole

    users = {}
    codes = list(step.role_codes or [])
    if codes:
        for ur in UserRole.objects.filter(role__code__in=codes, role__archived_at__isnull=True).select_related("user", "role"):
            if ur.user_id in excluded_ids or not ur.user.is_active or not ur.is_current():
                continue
            grant = rbac.Grant(ur.scope_type, ur.entity_id, ur.department_id)
            if rbac.matches_scope(ur.user, grant, target):
                users[ur.user_id] = ur.user
    if step.include_direct_manager:
        manager_id = getattr(getattr(target, "employee", None), "manager_id", None)
        if manager_id:
            for u in User.objects.filter(employee_id=manager_id, is_active=True):
                if u.pk not in excluded_ids:
                    users[u.pk] = u
    return users


def _first_workable_step(flow, target, excluded_ids, after_position=0, request=None, actor=None):
    """Première étape (après ``after_position``) disposant d'un approbateur ; les étapes sans approbateur sont tracées comme ignorées."""
    steps = [s for s in flow.active_steps() if s.position > after_position]
    for i, step in enumerate(steps):
        if _candidates(step, target, excluded_ids):
            return step
        if i == len(steps) - 1:
            raise ValidationError(
                f"Aucun approbateur disponible pour l'étape « {step.label} » : le circuit « {flow.label} » doit être complété "
                "(rôles et périmètres) avant de pouvoir soumettre cette demande."
            )
        if request is not None:
            ApprovalDecision.objects.create(
                request=request, step_position=step.position, step_label=step.label, decision=ApprovalDecision.Decision.SKIPPED,
                comment="Aucun approbateur disponible : étape ignorée.",
            )
    return None


@transaction.atomic
def submit(target, flow_key, *, requester=None, entity_id=None):
    """Ouvre une demande de validation pour ``target`` et retourne l'``ApprovalRequest``."""
    flow = get_flow(flow_key, entity_id)
    steps = list(flow.active_steps())
    if not steps:
        raise ValidationError("Le circuit d'approbation n'a aucune étape active.")
    # La décision finale doit pouvoir être prise : sinon la demande resterait bloquée.
    last = steps[-1]
    if not _candidates(last, target, _excluded_user_ids(None, target, requester)):
        raise ValidationError(
            f"Aucun approbateur disponible pour l'étape « {last.label} » : le circuit « {flow.label} » doit être complété "
            "(rôles et périmètres) avant de pouvoir soumettre cette demande."
        )
    request = ApprovalRequest(
        flow=flow, content_type=ContentType.objects.get_for_model(target), object_id=target.pk, requester=requester,
    )
    request.save()
    excluded = _excluded_user_ids(request, target, requester)
    step = _first_workable_step(flow, target, excluded, 0, request)
    if step is None:
        raise ValidationError("Le circuit d'approbation n'a aucune étape active.")
    request.current_position = step.position
    request.save(update_fields=["current_position", "updated_at"])
    return request


def can_decide(user, request):
    """``user`` peut-il décider l'étape courante de ``request`` ?"""
    if request.status != ApprovalRequest.Status.PENDING or user is None or not user.is_authenticated or not user.is_active:
        return False
    step = request.current_step()
    target = request.target
    if step is None or target is None:
        return False
    if user.pk in _excluded_user_ids(request, target):
        return False
    if request.decisions.filter(step_position=step.position, decided_by=user).exists():
        return False
    for code, grant in rbac.get_user_roles(user):
        if code in (step.role_codes or []) and rbac.matches_scope(user, grant, target):
            return True
    if step.include_direct_manager:
        manager_id = getattr(getattr(target, "employee", None), "manager_id", None)
        if manager_id and getattr(user, "employee_id", None) == manager_id:
            return True
    return False


@transaction.atomic
def decide(actor, request, decision, comment="", data=None):
    """Enregistre la décision de ``actor`` sur l'étape courante et fait avancer le circuit."""
    request = ApprovalRequest.objects.select_for_update().get(pk=request.pk)
    if not can_decide(actor, request):
        raise PermissionDenied("Vous n'êtes pas habilité à décider cette étape.")
    if decision not in (ApprovalDecision.Decision.APPROVED, ApprovalDecision.Decision.REFUSED):
        raise ValidationError("Décision invalide.")
    comment = (comment or "").strip()
    if decision == ApprovalDecision.Decision.REFUSED and not comment:
        raise ValidationError("Un refus doit être motivé.")
    target = request.target
    hook = getattr(target, "before_decision", None)
    if hook is not None:
        hook(actor, request, decision, data or {})
    step = request.current_step()
    ApprovalDecision.objects.create(
        request=request, step_position=step.position, step_label=step.label, decided_by=actor, decision=decision, comment=comment,
    )
    if decision == ApprovalDecision.Decision.REFUSED:
        request.status, request.closed_at = ApprovalRequest.Status.REFUSED, timezone.now()
        request.save(update_fields=["status", "closed_at", "updated_at"])
        if hasattr(target, "approval_refused"):
            target.approval_refused(actor, comment)
        return request
    excluded = _excluded_user_ids(request, target)
    next_step = _first_workable_step(request.flow, target, excluded, step.position, request) if any(
        s.position > step.position for s in request.flow.active_steps()
    ) else None
    if next_step is None:
        request.status, request.closed_at, request.current_position = ApprovalRequest.Status.APPROVED, timezone.now(), None
        request.save(update_fields=["status", "closed_at", "current_position", "updated_at"])
        if hasattr(target, "approval_approved"):
            target.approval_approved(actor)
    else:
        request.current_position = next_step.position
        request.save(update_fields=["current_position", "updated_at"])
    return request


@transaction.atomic
def cancel(actor, request, reason=""):
    """Annule une demande en attente (le contrôle des droits d'annulation relève du service appelant)."""
    request = ApprovalRequest.objects.select_for_update().get(pk=request.pk)
    if request.status != ApprovalRequest.Status.PENDING:
        raise ValidationError("Cette demande n'est plus en attente.")
    step = request.current_step()
    ApprovalDecision.objects.create(
        request=request, step_position=step.position if step else 0, step_label=step.label if step else "—", decided_by=actor,
        decision=ApprovalDecision.Decision.CANCELLED, comment=reason,
    )
    request.status, request.closed_at, request.current_position = ApprovalRequest.Status.CANCELLED, timezone.now(), None
    request.save(update_fields=["status", "closed_at", "current_position", "updated_at"])
    target = request.target
    if hasattr(target, "approval_cancelled"):
        target.approval_cancelled(actor)
    return request


def pending_for(user, limit=300):
    """Demandes en attente que ``user`` peut décider (parcours borné : volumes de décisions faibles)."""
    out = []
    qs = ApprovalRequest.objects.filter(status=ApprovalRequest.Status.PENDING).select_related("flow", "requester").order_by("submitted_at")
    for request in qs[:limit]:
        if can_decide(user, request):
            out.append(request)
    return out
