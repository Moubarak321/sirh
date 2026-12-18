# Étape 4a — Contrats, avenants, affectations, alertes

## Modèles
| Modèle | Points clés |
|---|---|
| `Contract` | N° `CT-AAAA-NNNN`. Types : CDI, CDD, stage, prestation, portage, intérim. **Trois champs distincts** : `legal_employer` (employeur juridique), `managing_entity` (entité de gestion), `client` (bénéficiaire). Fin de période d'essai saisie par contrat (aucune durée imposée). Règles en base : CDI sans fin ; CDD, stage, intérim avec fin ; client obligatoire pour portage et intérim ; fin ≥ début ; essai dans la durée. |
| `SalaryTerm` | Rémunération datée (brut ou net négocié), `XOF`. Périodes sans chevauchement (contrainte d'exclusion PostgreSQL). Donnée sensible (`employees.view_salary`). Le net négocié est converti en brut par le moteur de paie (4c), pas ici. |
| `ContractAmendment` | Avenant : date d'effet, objet, anciennes/nouvelles valeurs. Les montants de salaire n'y sont jamais recopiés. |
| `ContractSuspension` | Période, motif, rémunérée ou non (consommée par la paie en 4c). |
| `Assignment` | Affectation interne (entité) ou mission chez un client ; une seule à la fois par employé (contrainte d'exclusion) ; historique conservé. |
| `GlobalParameter` | Paramètres modifiables sans code (délais d'alerte). Page « Paramètres ». |

## Workflow et séparation des rôles
`Brouillon → En cours → (Suspendu) → Terminé | Renouvelé`
- **Brouillon** (création, édition, rémunération, archivage) : `contracts.create/update` (+ `employees.view_salary` pour le salaire). Cas typique : gestionnaire RH.
- **Validation, fin, renouvellement, avenant, suspension** : `contracts.validate`. Cas typique : responsable RH, direction.
- Un contrat validé n'est plus modifiable directement : tout passe par un avenant (modifications effectives immédiatement ; seule la rémunération peut être datée dans le futur).
- Validation : exige une rémunération en vigueur dès le début (contrats de travail), l'absence de chevauchement avec un autre contrat de travail en cours, et un employé non sorti. Une prestation peut coexister avec un contrat de travail.
- Fin : clôture rémunération, suspensions et affectations liées. L'enregistrement de la sortie de l'employé reste une opération distincte.
- Renouvellement : crée le contrat suivant (en cours), marque l'ancien « renouvelé », reconduit ou remplace la rémunération. **Les limites légales de renouvellement des CDD ne sont pas contrôlées** (à valider avec la réglementation béninoise avant d'imposer une règle).

## Alertes
Fin de période d'essai, fin de contrat / CDD à renouveler, fin de mission, contrat échu non clôturé (signalé jusqu'à clôture). Seuils : `contracts.alert_days` (60, 30, 15 par défaut). Niveaux : échu, critique, à surveiller, à anticiper. Respectent le périmètre de l'utilisateur. Affichées sur la page Alertes, le tableau de bord et la liste des contrats. Envoi par email : étape 5 (notifications).

## Sécurité
- Périmètre d'un contrat = entité de gestion, employeur juridique ou entité de rattachement de l'employé.
- **Audit** : les modifications de salaire sont journalisées avec avant/après, mais les montants sont masqués dans l'écran d'audit pour qui n'a pas `employees.view_salary` (ex. Super administrateur).

## Exploitation
- `python manage.py refresh_contract_statuses` : à planifier chaque jour (cron) pour passer en/hors « suspendu » selon les dates.
- PostgreSQL est désormais **obligatoire** (extension `btree_gist`, contraintes d'exclusion, trigger d'audit). Le repli SQLite est supprimé.

## Limites connues
- Pas encore de génération de contrat PDF (phase 5), de notifications email (phase 5) ni de calcul de paie (4c).
- Un avenant n'accepte pas de modification future hors rémunération (pas de planificateur d'avenants).
- La durée légale des périodes d'essai n'est pas contrôlée (saisie libre, à valider par les RH).
