# SIRH ESA — socle, employés, contrats, congés et prêts (étapes 3a–4b)

Django 5.2 · PostgreSQL · Bootstrap 5 + HTMX (embarqués localement, aucune dépendance CDN).

## Installation (poste de développement)

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # puis adapter ; exporter les variables (ou utiliser un gestionnaire d'environnement)
python manage.py migrate
python manage.py seed_rbac      # permissions + 10 rôles par défaut (idempotent, n'écrase rien)
python manage.py createsuperuser  # crée un compte avec le rôle SA (global)
python manage.py runserver
```

PostgreSQL est obligatoire (extension `btree_gist`, contraintes d'exclusion, trigger d'audit). Planifier chaque jour `python manage.py refresh_contract_statuses` et, le 1er de chaque mois, `python manage.py accrue_leave`.

## Tests

```bash
python manage.py test apps       # nécessite le droit CREATEDB sur le rôle PostgreSQL
```

## Structure

| App | Contenu |
|---|---|
| `core` | `BaseModel` (archivage logique, suppression physique interdite), `Entity`, `Department`, services, vues, contexte de requête |
| `accounts` | `User` (email), `Role`, `PermissionDef`, `RolePermission`, `UserRole` (périmètre), moteur `rbac`, services, administration des accès |
| `employees` | `Employee`, coordonnées bancaires datées, urgence, documents versionnés (stockage privé), import Excel/CSV |
| `contracts` | Contrats, rémunération datée, avenants, suspensions, affectations, alertes d'échéance |
| `leaves` | Congés, permissions, absences, journal des soldes, acquisition mensuelle, jours fériés |
| `loans` | Prêts et acomptes : conditions datées, éligibilité, circuit, échéancier, remboursements |
| `audit` | `AuditLog` en ajout seul (ORM + trigger PostgreSQL), capture automatique, consultation filtrable |

Voir `docs/3a-socle.md`, `docs/3b-employes.md` et `docs/4a-contrats.md` et `docs/4b-conges-prets.md` pour les modèles, règles et décisions. Modèle de fichier d'import : `docs/modele_import_employes.xlsx`.
