# SIRH ESA — socle et dossiers employés (étapes 3a–3b)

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

Sans `DB_NAME`, SQLite est utilisé (essai rapide uniquement : le verrou d'immutabilité de l'audit est PostgreSQL).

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
| `audit` | `AuditLog` en ajout seul (ORM + trigger PostgreSQL), capture automatique, consultation filtrable |

Voir `docs/3a-socle.md` et `docs/3b-employes.md` pour les modèles, règles et décisions. Modèle de fichier d'import : `docs/modele_import_employes.xlsx`.
