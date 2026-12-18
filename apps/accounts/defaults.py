"""Rôles et matrice de permissions par défaut (document de conception, §5).

Appliqués par ``seed_rbac`` uniquement à la CRÉATION d'un rôle : les modifications faites ensuite
dans l'interface ne sont jamais écrasées. Lettres : L consultation, C création, M modification,
S archivage, V validation, E export.
"""
from .catalogue import LETTER_TO_ACTION

# code -> (libellé, périmètre par défaut à l'attribution)
ROLES = {
    "SA": ("Super administrateur", "global"),
    "DG": ("Direction générale", "global"),
    "RRH": ("Responsable RH", "global"),
    "GRH": ("Gestionnaire RH", "entity"),
    "GP": ("Gestionnaire de paie", "entity"),
    "RCF": ("Responsable comptable et financier", "global"),
    "RE": ("Responsable d'entité", "entity"),
    "RO": ("Responsable opérationnel", "team"),
    "EMP": ("Employé", "self"),
    "AUD": ("Auditeur en lecture seule", "global"),
}
_ORDER = list(ROLES)

# module -> lettres pour SA, DG, RRH, GRH, GP, RCF, RE, RO, EMP, AUD
_ROWS = {
    "entities":       ["LCMS", "L", "LCM", "L", "L", "L", "L", "", "", "L"],
    "clients":        ["L", "L", "LCM", "L", "L", "LCMS", "L", "L", "", "L"],
    "employees":      ["L", "LE", "LCMSE", "LCME", "L", "L", "LE", "L", "L", "L"],
    "contracts":      ["L", "LV", "LCMVE", "LCM", "L", "L", "L", "L", "L", "L"],
    "leaves":         ["L", "L", "LCMVE", "LCMV", "L", "", "LV", "LV", "LC", "L"],
    "loans":          ["", "LV", "LV", "L", "LCM", "LV", "", "", "LC", "L"],
    "payroll":        ["", "LV", "L", "", "LCMVE", "LVE", "", "", "L", "L"],
    "payroll_params": ["L", "L", "LV", "", "LCM", "LV", "", "", "", "L"],
    "portage":        ["", "LV", "L", "L", "L", "LCMVE", "L", "L", "", "L"],
    "documents":      ["", "LV", "LCMVE", "LCME", "LC", "L", "L", "", "L", "L"],
    "recruitment":    ["", "LV", "LCMVE", "LCM", "", "", "L", "LC", "", "L"],
    "training":       ["", "L", "LCMVE", "LCM", "", "", "L", "LCM", "L", "L"],
    "performance":    ["", "L", "LCMVE", "LCM", "", "", "L", "LCM", "L", "L"],
    "disciplinary":   ["", "LV", "LCMVE", "", "", "", "", "", "", ""],
    "reporting":      ["L", "LE", "LE", "L", "LE", "LE", "LE", "L", "", "LE"],
    "audit":          ["L", "L", "", "", "", "", "", "", "", "L"],
    "access":         ["LCMS", "", "", "", "", "", "", "", "", "L"],
}
# Permissions champ : rôles autorisés
_FIELD_ROLES = {
    "employees.view_salary": {"DG", "RRH", "GP", "RCF", "EMP", "AUD"},
    "employees.view_bank": {"DG", "RRH", "GP", "RCF", "EMP", "AUD"},
}


def default_permissions(role_code):
    """Ensemble des codes de permission par défaut d'un rôle."""
    idx = _ORDER.index(role_code)
    codes = set()
    for module, letters in _ROWS.items():
        for letter in letters[idx]:
            codes.add(f"{module}.{LETTER_TO_ACTION[letter]}")
    for code, roles in _FIELD_ROLES.items():
        if role_code in roles:
            codes.add(code)
    return codes
