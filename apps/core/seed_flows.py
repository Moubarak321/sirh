"""Circuits d'approbation par défaut, tirés du manuel RH ESA-MRH-01 v10.4 (§7.3, 7.6, 8.6, 8.9). Idempotent, non destructif."""

DEFAULT_FLOWS = {
    # congés payés et permissions exceptionnelles (§7.3) : RRH vérifie le solde, Manager donne son avis, Associé approuve
    "leaves.standard": ("Congés et permissions exceptionnelles", [
        ("Vérification du solde et des droits (RH)", ["RRH", "GRH"], False),
        ("Avis du responsable hiérarchique", ["RO"], True),
        ("Approbation de l'Associé responsable", ["RE", "DG"], False),
    ]),
    # congé sans solde : accordé exceptionnellement par l'Associé gérant (§7.3)
    "leaves.unpaid": ("Congé sans solde", [
        ("Vérification (RH)", ["RRH", "GRH"], False),
        ("Avis du responsable hiérarchique", ["RO"], True),
        ("Décision de l'Associé gérant", ["DG"], False),
    ]),
    # permission de courte durée > 2 h (F-RH-12) : visa du supérieur puis enregistrement RRH (§7.6)
    "leaves.permission": ("Permission de courte durée", [
        ("Visa du supérieur hiérarchique", ["RO"], True),
        ("Enregistrement par le RRH", ["RRH", "GRH"], False),
    ]),
    # prêts (§8.9) : RRH éligibilité, Responsable comptable capacité, Associé gérant décision
    "loans.loan": ("Prêt au personnel", [
        ("Vérification de l'éligibilité (RRH)", ["RRH"], False),
        ("Capacité de remboursement et trésorerie (Responsable comptable)", ["RCF"], False),
        ("Décision de l'Associé gérant", ["DG"], False),
    ]),
    # acomptes sur salaire (§8.6) : RRH vérifie l'éligibilité, l'Associé gérant approuve
    "loans.advance": ("Acompte sur salaire", [
        ("Vérification de l'éligibilité (RRH)", ["RRH"], False),
        ("Approbation de l'Associé gérant", ["DG"], False),
    ]),
}


def seed_flows(flow_model, step_model):
    created = []
    for key, (label, steps) in DEFAULT_FLOWS.items():
        flow = flow_model.objects.filter(key=key, entity__isnull=True).first()
        if flow is not None:
            continue
        flow = flow_model.objects.create(key=key, label=label)
        for position, (step_label, roles, manager) in enumerate(steps, start=1):
            step_model.objects.create(flow=flow, position=position, label=step_label, role_codes=roles, include_direct_manager=manager)
        created.append(key)
    return created
