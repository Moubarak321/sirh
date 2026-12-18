"""Alertes d'échéance : fins de période d'essai, de contrat et de mission, contrats échus non clôturés.

Les seuils (jours avant l'échéance) viennent du paramètre ``contracts.alert_days`` (60,30,15 par défaut).
Niveaux : ``overdue`` (dépassé), ``critical`` (≤ plus petit seuil), ``warning`` (≤ seuil intermédiaire), ``info``.
Les alertes respectent le périmètre de l'utilisateur.
"""
import datetime
from dataclasses import dataclass

from django.utils import timezone

from apps.accounts import rbac
from apps.core import params

from .models import Assignment, AssignmentNature, Contract, ContractStatus

CONTRACT_SCOPE = {"entity": ("managing_entity", "legal_employer", "employee__home_entity"), "department": "employee__department", "employee": "employee"}
ASSIGNMENT_SCOPE = {"entity": ("employee__home_entity", "entity"), "department": "employee__department", "employee": "employee"}

LEVEL_ORDER = {"overdue": 0, "critical": 1, "warning": 2, "info": 3}
KIND_LABELS = {
    "trial_end": "Fin de période d'essai", "contract_end": "Fin de contrat", "to_renew": "CDD / contrat à renouveler",
    "mission_end": "Fin de mission", "overdue_contract": "Contrat échu non clôturé",
}


@dataclass
class Alert:
    kind: str
    level: str
    date: datetime.date
    days_left: int
    contract: Contract | None = None
    assignment: Assignment | None = None

    @property
    def label(self):
        return KIND_LABELS[self.kind]

    @property
    def employee(self):
        return (self.contract or self.assignment).employee


def _level(days_left, thresholds):
    if days_left < 0:
        return "overdue"
    critical, *rest = sorted(thresholds)
    if days_left <= critical:
        return "critical"
    if rest and days_left <= rest[0]:
        return "warning"
    return "info"


def upcoming_alerts(user, today=None):
    """Liste triée (échus d'abord, puis par date) des alertes visibles par ``user``."""
    today = today or timezone.localdate()
    thresholds = params.get_int_list("contracts.alert_days")
    horizon = today + datetime.timedelta(days=max(thresholds))
    lookback = today - datetime.timedelta(days=params.get_int("contracts.overdue_lookback_days"))
    alerts = []

    contracts = rbac.scope_queryset(
        user, "contracts.view",
        Contract.objects.filter(status__in=[ContractStatus.ACTIVE, ContractStatus.SUSPENDED]).select_related("employee", "client"),
        **CONTRACT_SCOPE,
    )
    for c in contracts:
        if c.trial_end_date and lookback <= c.trial_end_date <= horizon:
            d = (c.trial_end_date - today).days
            alerts.append(Alert("trial_end", _level(d, thresholds), c.trial_end_date, d, contract=c))
        if c.end_date:
            d = (c.end_date - today).days
            if d < 0:
                alerts.append(Alert("overdue_contract", "overdue", c.end_date, d, contract=c))  # toujours signalé jusqu'à clôture
            elif d <= max(thresholds):
                kind = "to_renew" if c.contract_type in ("cdd", "temp", "intern") else "contract_end"
                alerts.append(Alert(kind, _level(d, thresholds), c.end_date, d, contract=c))

    assignments = rbac.scope_queryset(
        user, "contracts.view",
        Assignment.objects.filter(nature=AssignmentNature.CLIENT, end_date__isnull=False, end_date__lte=horizon,
                                  end_date__gte=lookback).select_related("employee", "client"),
        **ASSIGNMENT_SCOPE,
    )
    for a in assignments:
        d = (a.end_date - today).days
        alerts.append(Alert("mission_end", _level(d, thresholds), a.end_date, d, assignment=a))

    alerts.sort(key=lambda a: (LEVEL_ORDER[a.level], a.date))
    return alerts


def alert_counts(user, today=None):
    counts = {"overdue": 0, "critical": 0, "warning": 0, "info": 0}
    for a in upcoming_alerts(user, today):
        counts[a.level] += 1
    counts["total"] = sum(counts.values())
    return counts
