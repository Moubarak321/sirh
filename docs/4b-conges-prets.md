# Étape 4b — Congés, absences, prêts et acomptes

Règles reprises du manuel RH **ESA-MRH-01 v10.4** (§7, §8.6, §8.9) ; taux d'acquisition de 2 jours par mois confirmé par le client le 18/12/2026. Toutes les conditions sont des **données paramétrables**, créées « à valider RH ».

## Circuits de validation (core)
Moteur générique `core/approvals.py` : une demande suit les étapes d'un `ApprovalFlow` (rôles habilités dans leur périmètre, ou supérieur direct). Circuits par défaut, modifiables dans « Circuits de validation » :

| Circuit | Étapes (manuel RH) |
|---|---|
| `leaves.standard` | RH (solde) → responsable (avis) → Associé responsable (RE, DG) |
| `leaves.unpaid` | RH → responsable → Associé gérant |
| `leaves.permission` | supérieur (visa) → RRH (enregistrement) |
| `loans.loan` | RRH (éligibilité) → Responsable comptable (capacité) → Associé gérant |
| `loans.advance` | RRH → Associé gérant |

Garde-fous : on ne valide jamais sa propre demande ni deux fois la même étape ; une étape sans approbateur disponible est ignorée et tracée ; l'**approbateur final doit exister dès le dépôt** (sinon la demande est refusée au dépôt) ; tout refus est motivé ; tout est audité.

## Congés et absences
- **Solde = somme d'un journal** (`LeaveLedgerEntry`) : acquisitions, utilisations (débit FIFO par année d'acquisition), restitutions à l'annulation, ajustements motivés. Jamais saisi directement.
- **Acquisition** : 2 jours/mois (politique par entité, datée, à valider). Commande `accrue_leave` (mensuelle, idempotente, rattrapage `--from-month`). Mois complet de service requis (`full_month`) ou prorata (`prorata`) ; contrats de prestation exclus ; suspensions non rémunérées et congés sans solde suspendent l'acquisition.
- **Demande** : préavis 5 jours ouvrés (sauf profil RH et permissions exceptionnelles), solde suffisant, plafonds par type, chevauchement interdit (contrainte PostgreSQL), justificatif sous 8 jours pour les permissions exceptionnelles, permission de courte durée > 2 h avec imputation (décomptée / récupérée / non rémunérée).
- **Types** : congé payé, congé sans solde, maternité, permissions exceptionnelles (mariage 3 j, naissance 3 j, mariage d'un proche 1 j, décès collatéral 2 j, décès proche 3 j), permission de courte durée.
- **Absences** (saisie RH) : maladie (repos sanitaire 4 j renouvelable une fois, arrêt de travail), imprévue justifiée, non justifiée ; traitement rémunéré / non rémunéré / imputé sur congés.
- `leaves.services.unpaid_days(employee, début, fin)` : point d'entrée de la paie (4c).

## Prêts et acomptes
- **Conditions** (`LoanPolicy`, datées, par catégorie) : ancienneté, durée restante du contrat, antériorité, plafond en mois de net ou % du salaire de base, taux, frais, différé, durée, quote-part de l'échéance, méthode d'intérêt. Valeurs du manuel : 2 %/an, frais 10 000 FCFA, différé ≤ 3 mois, durée ≤ 12 mois, échéance ≤ 25 % du net, acompte ≤ 50 % du salaire de base après 15 jours de travail.
- **Éligibilité** : check-list évaluée au dépôt (blocage des non-conformités objectives) puis par le RRH avec le **salaire net de référence** (non disponible avant la paie) ; approbation impossible tant qu'un contrôle échoue ou qu'une référence manque.
- **Décaissement** : contrat et autorisation de retenue signés (F-RH-16), preuve de virement, échéancier généré (mensualités constantes ou intérêts simples).
- **Remboursements** : répartis sur les échéances de la plus ancienne à la plus récente ; solde automatique ; reste dû et capital restant dû.
- Interfaces paie (4c) : `loans.services.installments_due(période)`, `record_repayment(..., mode="payroll")`. Rupture de contrat : avertissement des prêts exigibles.

## Sécurité
- Un employé crée ses demandes mais **ne saisit ni absences, ni ajustements**, et ne valide jamais.
- Réglages communs (politique de congés, jours fériés, acquisition, conditions des prêts) : périmètre **global** requis (RRH, et DG/RCF pour les prêts) — ni un responsable d'entité ni un gestionnaire d'entité.
- Justificatifs de congés : stockage privé, contrôle de signature, accès tracé.

## Points à valider (RH / comptabilité)
1. Décompte des congés en jours **ouvrables** (lundi–samedi, défaut) ou **ouvrés** — `leaves.counting_mode`.
2. Mois partiel d'acquisition : mois complet (défaut) ou prorata — `leaves.partial_month_mode`.
3. Intérêts du prêt : mensualités constantes (défaut) ou intérêts simples ; aucun intérêt pendant le différé ; durée maximale lue « différé inclus ».
4. Frais de mise en place : déduits du montant versé (défaut).
5. **Quotité cessible légale** (`loans.quotite_cessible_pct`) et enveloppe annuelle (`loans.annual_envelope`) : vides tant que non fournies — **à vérifier dans la réglementation**.
6. **Jours fériés** : non pré-remplis (dates mobiles) — à saisir chaque année.

## Limites connues
- Non traités : congés collectifs de fin d'année, report/expiration des congés (proposition du manuel : solder avant le 30/06), planning visuel d'équipe, acomptes de mission (F-RH-27, module frais), relances automatiques de justificatifs (notifications : phase 5).
- Maintien de salaire en maladie (barème d'ancienneté) et indemnisation de maternité : moteur de paie (4c).
