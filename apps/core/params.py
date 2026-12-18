"""Accès typés aux paramètres globaux, avec valeur par défaut documentée."""
from django.core.exceptions import ValidationError

# clé -> (valeur par défaut, description)
DEFAULTS = {
    "contracts.alert_days": ("60,30,15", "Seuils d'alerte (jours avant échéance) : fin de période d'essai, de contrat, de mission."),
    "contracts.overdue_lookback_days": ("30", "Nombre de jours d'échéances dépassées encore affichées dans les alertes."),
}


def get_raw(key):
    from .models import GlobalParameter

    param = GlobalParameter.objects.filter(key=key).first()
    return param.value if param is not None else DEFAULTS[key][0]


def get_int(key):
    return int(get_raw(key))


def get_int_list(key):
    return sorted({int(x) for x in get_raw(key).split(",") if x.strip()}, reverse=True)


def validate(key, value):
    """Valide une valeur avant enregistrement ; lève ``ValidationError``."""
    if key not in DEFAULTS:
        raise ValidationError("Paramètre inconnu.")
    try:
        if key == "contracts.alert_days":
            nums = [int(x) for x in value.split(",") if x.strip()]
            if not nums or any(n <= 0 or n > 365 for n in nums):
                raise ValueError
        else:
            if not (0 <= int(value) <= 365):
                raise ValueError
    except ValueError:
        raise ValidationError("Valeur invalide (entiers positifs ≤ 365 ; plusieurs valeurs séparées par des virgules pour les seuils).")
