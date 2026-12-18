"""Catalogue des modules, actions et permissions du SIRH.

Une permission = ``<module>.<action>`` (ex. ``payroll.validate``). Le catalogue est la source de vérité :
``seed_rbac`` le synchronise avec la table ``PermissionDef``. Les permissions « champ » (salaire, RIB)
sont distinctes du droit de consulter le dossier.
"""
ACTIONS = {
    "view": "Consultation",
    "create": "Création",
    "update": "Modification",
    "archive": "Archivage",
    "validate": "Validation",
    "export": "Exportation",
}
LETTER_TO_ACTION = {"L": "view", "C": "create", "M": "update", "S": "archive", "V": "validate", "E": "export"}

# module -> (libellé, actions applicables)
MODULES = {
    "entities": ("Entités et départements", ("view", "create", "update", "archive")),
    "clients": ("Clients", ("view", "create", "update", "archive")),
    "employees": ("Dossiers employés", ("view", "create", "update", "archive", "export")),
    "contracts": ("Contrats et affectations", ("view", "create", "update", "archive", "validate", "export")),
    "leaves": ("Congés et absences", ("view", "create", "update", "validate", "export")),
    "loans": ("Prêts et avances", ("view", "create", "update", "validate")),
    "payroll": ("Paie", ("view", "create", "update", "validate", "export")),
    "payroll_params": ("Paramètres de paie", ("view", "create", "update", "validate")),
    "portage": ("Portage, intérim, facturation", ("view", "create", "update", "validate", "export")),
    "documents": ("Documents RH", ("view", "create", "update", "validate", "export")),
    "recruitment": ("Recrutement", ("view", "create", "update", "validate", "export")),
    "training": ("Formation", ("view", "create", "update", "validate", "export")),
    "performance": ("Évaluation", ("view", "create", "update", "validate", "export")),
    "disciplinary": ("Gestion disciplinaire", ("view", "create", "update", "validate", "export")),
    "reporting": ("Tableaux de bord et reporting", ("view", "export")),
    "audit": ("Journal d'audit", ("view",)),
    "access": ("Utilisateurs et rôles", ("view", "create", "update", "archive")),
}

# Permissions au niveau champ : (code complet, libellé)
FIELD_PERMISSIONS = {
    "employees.view_salary": "Consulter le salaire",
    "employees.view_bank": "Consulter les informations bancaires",
}

# Permissions dont l'attribution mérite une attention particulière
SENSITIVE = {
    "employees.view_salary", "employees.view_bank", "payroll.view", "payroll.validate",
    "payroll_params.validate", "disciplinary.view", "access.update", "audit.view",
}


def all_permissions():
    """Liste de (code, module, action, libellé, sensible)."""
    out = []
    for module, (label, actions) in MODULES.items():
        for action in actions:
            code = f"{module}.{action}"
            out.append((code, module, action, f"{label} — {ACTIONS[action]}", code in SENSITIVE))
    for code, label in FIELD_PERMISSIONS.items():
        module, action = code.split(".")
        out.append((code, module, action, label, code in SENSITIVE))
    return out
