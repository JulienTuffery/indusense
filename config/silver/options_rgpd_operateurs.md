# Options techniques RGPD : identités opérateur et commentaires

| Élément | Valeur |
|---|---|
| Statut | **Option B mise en œuvre** (pseudonymisation HMAC-SHA256, schéma `silver_restricted`, migration 0003) — voir § 6 |
| Date | 2026-12-11 (TP2, étape 3-A) |
| Décision métier | D-20 : conserver les informations des opérateurs et les commentaires **sous une forme anonymisée lorsqu'ils désignent une personne** ; méthode à confirmer |
| Colonnes concernées | `releves_incidents.operator_name`, `operator_badge`, `comment` (Bronze) ; `maintenance.description` à examiner (Q-12) |
| État actuel | Aucune de ces colonnes n'est lue par le pipeline Silver ni publiée (`SIL-RGPD-01`). Elles restent en Bronze. |

Ce document décrit des options ; il ne décide rien. Les chiffres sont des comptages : aucune valeur n'est reproduite.

## 1. Anonymisation ou pseudonymisation : la distinction

| | Pseudonymisation | Anonymisation |
|---|---|---|
| Définition | Les données ne peuvent plus être attribuées à une personne **sans information supplémentaire** conservée séparément (RGPD, art. 4.5). | Il n'est plus possible d'identifier la personne, **par aucun moyen raisonnablement utilisable**, y compris par recoupement (considérant 26). |
| Statut juridique | Données **toujours personnelles** : RGPD applicable (base légale, durée de conservation, droits des personnes, sécurité). | Données **hors du champ** du RGPD, si l'anonymisation résiste aux trois critères : individualisation, corrélation, inférence (avis 05/2014 du G29). |
| Réversibilité | Réversible par le détenteur de la clé ou de la table de correspondance. | Irréversible. |
| Utilité analytique | Suivi d'un même opérateur dans le temps (par exemple, incidents par opérateur). | Plus de suivi individuel ; agrégats seulement. |

**Un hachage simple n'est pas une anonymisation.** `sha256(nom)` ou `sha256(badge)` est déterministe et sans secret. Avec quelques dizaines d'opérateurs, ou des badges à format court, il suffit de hacher la liste des noms ou des badges possibles pour retrouver chaque personne (attaque par dictionnaire). Le résultat est au mieux une pseudonymisation faible. De plus, le même pseudonyme dans toutes les lignes permet de relier les événements d'une personne et de la réidentifier par recoupement (horaires, équipe, machine).

## 2. Options techniques

| Option | Principe | Nature | Avantages | Limites et prérequis |
|---|---|---|---|---|
| **A. Exclusion** (état actuel) | Les colonnes ne sont pas reprises dans Silver ; Bronze reste la seule copie, en accès restreint. | Minimisation | Aucun risque dans Silver ; rien à gérer. | Ne répond pas à la demande métier de conserver l'information. |
| **B. Pseudonyme à clé secrète** | `HMAC-SHA-256(clé, badge)` ; la clé est stockée **hors de la base** (coffre-fort de secrets) et n'est connue que d'un rôle habilité. | Pseudonymisation | Suivi par opérateur possible ; non réversible sans la clé ; déterministe (reconstructions stables). | RGPD toujours applicable ; gestion, rotation et révocation de la clé ; badges partagés ou réattribués à traiter d'abord (Q-11 : 15 noms pour 10 badges). |
| **C. Table de correspondance** | Identifiant aléatoire (UUID) par personne ; la table personne ↔ identifiant est dans un schéma séparé, à accès restreint. | Pseudonymisation | Pseudonymes sans lien mathématique avec l'identité ; réidentification contrôlée (exercice des droits). | Table sensible à protéger ; dépend de la qualité de l'identification (nom ou badge ?). |
| **D. Généralisation** | Remplacer l'opérateur par une catégorie non identifiante (équipe, `shift`, rôle) ; seuil de k-anonymat sur les combinaisons publiées. | Vers l'anonymisation | Peut sortir du champ du RGPD si le test de réidentification est concluant. | Perte du suivi individuel ; vérifier que `shift` + machine + date ne réidentifie pas une personne seule de son équipe. |
| **E. Agrégation** | Ne publier que des comptages par équipe ou période, avec un effectif minimal (par exemple ≥ 5). | Anonymisation (si les seuils sont respectés) | Risque minimal. | Pas de données au niveau de l'incident. |

## 3. Commentaires (`comment`)

- La saisie libre a été **supprimée**, mais des commentaires libres **historiques** existent. Lot de référence : 46 valeurs distinctes sur 1 245 incidents (valeurs non affichées).
- Option recommandée à étudier : **liste blanche** des commentaires prédéfinis (référentiel fourni par le métier). Un commentaire de la liste est conservé tel quel. Un commentaire hors liste (ancien texte libre) est remplacé par une catégorie (`commentaire_libre_historique`), ou exclu.
- **À éviter** : détecter automatiquement des noms dans le texte libre, puis les masquer. Le résultat n'est pas garanti, et une erreur expose la personne.
- Prérequis : la liste des commentaires prédéfinis (`SIL-RGPD-12`).

## 4. `maintenance.description`

Les 33 libellés distincts sont d'apparence technique, mais aucune revue RGPD n'a été faite (`SIL-RGPD-13`). Si la revue y trouve des données personnelles, appliquer la même approche que pour `comment`.

## 5. Décisions nécessaires avant d'implémenter

1. Finalité du traitement : le suivi par opérateur est-il nécessaire (pseudonymisation, B ou C), ou suffit-il de suivre par équipe (anonymisation, D ou E) ?
2. Identifiant de la personne : nom ou badge ? Comment traiter les badges partagés ou réattribués (`SIL-RGPD-11`) ?
3. Référentiel des commentaires prédéfinis (`SIL-RGPD-12`).
4. Avis du DPO, durée de conservation, gestion de la clé (option B) ou de la table de correspondance (option C).

Une fois l'option validée : nouvelle règle `SIL-RGPD-1x` dans `rules.yml`, nouvelle table Silver (par exemple `operator_pseudonym`) dans une **nouvelle** migration, et tests de non-réidentification.

## 6. Mise en œuvre réelle (finalisation du temps A, 2026-12-11)

Décision métier (D-32) : pseudonymisation acceptée, badges partagés, aucun besoin de suivi individuel.

| Élément | Ce qui est réellement appliqué |
|---|---|
| Structure | Schéma séparé `silver_restricted` (migration `0003_silver_restricted`, 0002 inchangée) : `pseudonym_key`, `incident_operator_pseudonym`, `incident_comment_pending`. |
| Méthode | `HMAC-SHA256(clé, "indusense/<domaine>/v1" ␟ valeur normalisée)`. Domaines séparés (`operator_name`, `operator_badge`, `comment`) : un même texte donne des pseudonymes différents selon le domaine. Noms : espaces réduits, casse ignorée ; badges : espaces réduits, casse conservée. |
| Badge ≠ personne | Nom et badge sont deux pseudonymes **indépendants**, nullables, sans unicité ni lien supposé (5 badges associés à plusieurs noms dans le lot). Aucun « identifiant opérateur » n'est fabriqué. |
| Secret | Clé aléatoire de 32 octets dans `%USERPROFILE%\.indusense\silver_pseudo_key` (variable `SILVER_PSEUDO_KEY_FILE` pour un autre emplacement) : **hors du dépôt Git** (refus si le chemin est dans le dépôt), ACL Windows limitée à l'utilisateur courant, jamais affichée ni stockée en base. La base ne contient qu'une **empreinte** HMAC de contrôle (`pseudonym_key.key_fingerprint`), qui permet de refuser une clé différente. |
| Données brutes | Aucun nom, badge ni commentaire brut dans `silver` ou `silver_restricted`. Les valeurs sont lues en mémoire (transaction READ ONLY), jamais journalisées. |
| Commentaires | 1 245 commentaires (46 textes distincts) au statut **`EN_ATTENTE`**, avec provenance Bronze (`batch_id`, `source_record_index`) et empreinte HMAC (regroupement sans texte). Aucun n'est `QUALIFIE_PUBLIABLE` : aucune liste de contenus contrôlés n'a été reçue. |
| Accès | `REVOKE ALL` sur le schéma et ses tables pour `PUBLIC` ; rôle `silver_restricted_reader` (NOLOGIN, `USAGE` + `SELECT` seulement), à attribuer nominativement par `GRANT silver_restricted_reader TO <rôle>`. |
| Commandes | `python -m silver.pseudonymize --init-key` (une fois), `--check` (comptages), `--apply` (idempotent ; ne reconstruit pas Silver). |

**Limites (à connaître avant tout usage)** :
1. Ce sont des données **pseudonymisées**, donc **toujours personnelles** : RGPD applicable (finalité, durée de conservation, droits des personnes).
2. Le compte applicatif de connexion est **superutilisateur et propriétaire** des schémas : la restriction ne s'applique pas à lui. Elle s'applique aux autres rôles. Il faut un compte applicatif non superutilisateur pour une restriction effective (environnement de formation).
3. Les données brutes restent dans **Bronze** (3 lots), dont l'accès n'est pas restreint par cette migration (Q-17 : conservation et purge).
4. **Perte de la clé** : les pseudonymes ne peuvent plus être recalculés de façon cohérente (pas de sauvegarde de clé organisée). **Fuite de la clé** : les 15 noms et 10 badges sont retrouvables par dictionnaire ; il faudrait alors une nouvelle clé (`k2`) et recalculer.
5. Avec 15 noms, un pseudonyme recoupé avec `shift`, machine et date peut permettre une réidentification par un utilisateur habilité : c'est pourquoi les pseudonymes ne sont pas dans le schéma `silver` analytique.
6. Normalisation simple : deux graphies d'un même nom (accent, faute) donnent deux pseudonymes.
