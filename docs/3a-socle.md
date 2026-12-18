# Étape 3a — Socle : modèles, règles et décisions

## Principes appliqués
- **Suppression logique** : tous les modèles métier héritent de `core.BaseModel`. `delete()` et `QuerySet.delete()` lèvent `ProtectedDeletionError`. `objects` = actifs, `all_objects` = tous.
- **Couches** : `views` (HTTP) → `services` (droits + règles métier) → `models`. Les permissions sont vérifiées dans les services ET dans les vues (`RbacRequiredMixin`), jamais par simple masquage de bouton.
- **Refus par défaut** : sans attribution de rôle couvrant la permission et le périmètre, l'accès est refusé.
- **Aucun passe-droit pour le SA** : seules ses permissions comptent. Par défaut il n'a ni paie, ni prêts, ni discipline, ni salaires.

## Modèles
| Modèle | Rôle | Points clés |
|---|---|---|
| `Entity` | Entité de gestion | `code` unique (archivées incluses), IFU/RCCM/CNSS employeur, logo, `is_active` + archivage, historique (simple-history) |
| `Department` | Département/service | Parent dans la même entité, anti-cycle, nom unique par entité parmi les actifs, `parent != self` en base |
| `User` | Compte | Email = identifiant (normalisé en minuscules, unique), aucun droit porté directement, `must_change_password` |
| `PermissionDef` | Catalogue | `module.action` ; synchronisé depuis `catalogue.py` |
| `Role` / `RolePermission` | Rôles | Retirer une permission l'archive (historique conservé) |
| `UserRole` | Attribution | Périmètre `global / entity / department / team / self`, période de validité, contraintes de cohérence en base |
| `AuditLog` | Journal | Ajout seul : ORM + trigger PostgreSQL (UPDATE, DELETE, TRUNCATE refusés) |

## Règles de gestion des accès
- Pas d'auto-attribution de rôle (même pour le SA) ; pas d'auto-désactivation.
- Le dernier SA actif ne peut être ni retiré ni désactivé ; le rôle SA conserve `access.update`.
- `seed_rbac` ne modifie jamais un rôle existant ; `--reset-role CODE` réinitialise explicitement.
- Mot de passe : 12 caractères minimum, validateurs Django ; verrouillage après 5 échecs / 15 min (django-axes, sur email + IP) ; changement imposé au premier accès.

## Audit
Capture automatique (signaux) de create / update / archive / restore avec **uniquement les champs modifiés** (avant/après), utilisateur, IP, identifiant de requête. Les champs masqués (`password`) sont détectés comme modifiés mais jamais stockés en clair. Connexions, déconnexions et échecs sont journalisés. `audit.services.log_event()` permet d'ajouter des événements explicites (ex. lecture d'un dossier sensible, prévu dès 3b/4).

## Limites connues, prévues aux étapes suivantes
- Périmètre `team` et `self` sur les objets employés : `subordinate_employee_ids()` renvoie un ensemble vide et `User.employee` n'existe pas encore (3b).
- `Department.manager` (FK vers `Employee`) ajouté en 3b.
- Archivage d'entité : contrôle des employés/contrats rattachés ajouté avec 3b/4a.
- Polices Fraunces/Inter/IBM Plex Mono non embarquées : repli sur polices système (à auto-héberger si souhaité).
- Production : Nginx + Gunicorn, `DJANGO_SECRET_KEY`, `DJANGO_SECURE_COOKIES=1`, proxy fixant `X-Forwarded-For`, `REVOKE UPDATE, DELETE` sur `audit_auditlog` pour le rôle applicatif (en complément du trigger).
