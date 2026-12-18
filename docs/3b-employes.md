# Étape 3b — Clients, dossiers employés, documents, import Excel

## Nouveaux modèles
| Modèle | App | Points clés |
|---|---|---|
| `Client`, `ClientContact` | core | Donnée de référence commune (`unscoped` : la permission `clients.*` suffit, sans restriction d'entité). Un seul contact principal. Code unique archivés inclus. |
| `Sequence` | core | Compteur atomique (`select_for_update`) pour les matricules. |
| `Employee` | employees | Matricule unique (auto `ESA-00001` ou fourni), identité, rattachement (entité, département, responsable), type de collaborateur (8 catégories), statut, CNSS unique parmi les actifs. Pas de salaire : il est porté par le contrat (4a). |
| `EmployeeBankAccount` | employees | Daté, un seul compte en cours (contrainte en base), historique conservé ; numéro masqué dans l'audit. |
| `EmergencyContact` | employees | Personnes à contacter en cas d'urgence. |
| `DocumentCategory`, `EmployeeDocument` | employees | 11 catégories de départ (RIB marqué sensible). Versions successives, stockage privé, nom aléatoire, empreinte SHA-256. |
| `ImportBatch`, `ImportRow` | employees | Lot d'import et lignes validées (brut, normalisé, statut, doublon, décision, résultat). |

`Department.manager` (FK `Employee`) et `User.employee` (OneToOne) sont désormais en place : ils activent les périmètres **équipe** (subordonnés directs et indirects via `Employee.manager`) et **soi-même**.

## Règles de sécurité
- **Champs sensibles** : `employees.view_bank` est distinct de `employees.view`. Sans lui, l'onglet Banque, les comptes et les documents des catégories sensibles sont invisibles et inaccessibles côté serveur. La consultation des coordonnées bancaires et chaque téléchargement de document sont inscrits au journal d'audit.
- **Documents** : stockés hors de `MEDIA_ROOT` (`PRIVATE_MEDIA_ROOT`), aucune URL publique ; téléchargement par une vue qui contrôle les droits, force `attachment` et `nosniff`. Formats acceptés : PDF, JPG, PNG, DOCX, XLSX (10 Mo). La signature réelle du contenu est vérifiée (un exécutable renommé en .pdf est refusé) ; `.doc`, `.xls` et tout classeur contenant des macros sont refusés.
- **Import** : visible de son seul auteur ; fichier source supprimé après import ou abandon ; export CSV protégé contre l'injection de formules.

## Import Excel : règle « jamais d'écrasement »
Fichier → correspondance des colonnes (auto-détection, modifiable) → prévisualisation (valides, avertissements, doublons, erreurs ; rien n'est écrit) → décision ligne par ligne → confirmation explicite → import → rapport (écran et CSV).
- Doublons détectés sur clés fortes (matricule, CNSS, email, nom + prénoms + date de naissance), **archivés inclus**, et à l'intérieur du fichier. Un homonyme simple n'est qu'un avertissement.
- Un doublon est **ignoré par défaut**. Option explicite « compléter les champs vides » : seuls les champs vides du dossier sont remplis (re-vérifiés au moment de l'import) ; les valeurs différentes sont affichées comme conflits et **jamais modifiées**.
- Les doublons apparus depuis la prévisualisation sont re-détectés à l'import. Chaque ligne est isolée : une ligne refusée n'empêche pas les autres et est reportée.
- Colonnes bancaires non importées (données sensibles, saisie dédiée).

## Limites connues
- Catégories documentaires : pas encore d'écran de gestion (11 catégories créées par migration).
- Contrats, période d'essai, salaire, affectations : étape 4a.
- Alertes d'expiration de documents : prévues avec les notifications (phase 5).
- `.xls` (ancien format Excel) non accepté : enregistrer en .xlsx ou CSV.
- Le Super administrateur n'a que la consultation sur les employés et les clients (conception D5) : créer au moins un compte RRH pour la saisie.
