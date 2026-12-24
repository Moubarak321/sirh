"""Accès typés aux paramètres globaux, avec valeur par défaut documentée et validation par clé."""
from django.core.exceptions import ValidationError

# clé -> (valeur par défaut, description)
DEFAULTS = {
    "contracts.alert_days": ("60,30,15", "Seuils d'alerte (jours avant échéance) : fin de période d'essai, de contrat, de mission."),
    "contracts.overdue_lookback_days": ("30", "Nombre de jours d'échéances dépassées encore affichées dans les alertes."),
    "leaves.notice_working_days": ("5", "Préavis minimal d'une demande de congé payé, en jours ouvrés (manuel RH §7.3)."),
    "leaves.counting_mode": ("ouvrables", "Décompte des congés : « ouvrables » (lundi–samedi) ou « ouvres » (lundi–vendredi), jours fériés exclus. À valider RH."),
    "leaves.partial_month_mode": ("full_month", "Acquisition d'un mois partiel : « full_month » (mois complet requis) ou « prorata ». À valider RH."),
    "leaves.hours_per_day": ("8", "Heures par jour de travail (permissions de courte durée décomptées en jours, manuel RH §7.1)."),
    "loans.quotite_cessible_pct": ("", "Quotité cessible légale du salaire net (%). VIDE = non renseignée : à vérifier dans la réglementation avant usage."),
    "loans.annual_envelope": ("", "Enveloppe annuelle maximale de prêts au personnel (FCFA), fixée par l'Associé gérant. VIDE = illimitée."),
}


def _is_int_range(value, lo, hi):
    return value.lstrip("-").isdigit() and lo <= int(value) <= hi


def _is_pct(value):
    try:
        return 0 < float(value) <= 100
    except ValueError:
        return False


VALIDATORS = {
    "contracts.alert_days": lambda v: all(x.strip().isdigit() and 0 < int(x) <= 365 for x in v.split(",")) and bool(v.strip()),
    "contracts.overdue_lookback_days": lambda v: _is_int_range(v, 0, 365),
    "leaves.notice_working_days": lambda v: _is_int_range(v, 0, 60),
    "leaves.counting_mode": lambda v: v in ("ouvrables", "ouvres"),
    "leaves.partial_month_mode": lambda v: v in ("full_month", "prorata"),
    "leaves.hours_per_day": lambda v: _is_int_range(v, 1, 24),
    "loans.quotite_cessible_pct": lambda v: v == "" or _is_pct(v),
    "loans.annual_envelope": lambda v: v == "" or (v.isdigit() and int(v) > 0),
}


def get_raw(key):
    from .models import GlobalParameter

    param = GlobalParameter.objects.filter(key=key).first()
    return param.value if param is not None else DEFAULTS[key][0]


def get_int(key):
    return int(get_raw(key))


def get_int_list(key):
    return sorted({int(x) for x in get_raw(key).split(",") if x.strip()}, reverse=True)


def get_optional_decimal(key):
    from decimal import Decimal

    raw = get_raw(key).strip()
    return Decimal(raw) if raw else None


def validate(key, value):
    """Valide une valeur avant enregistrement ; lève ``ValidationError``."""
    if key not in DEFAULTS:
        raise ValidationError("Paramètre inconnu.")
    try:
        ok = VALIDATORS[key](value)
    except (ValueError, TypeError):
        ok = False
    if not ok:
        raise ValidationError(f"Valeur invalide pour « {key} ».")
