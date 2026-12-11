# Dictionnaire de données Silver — InduSense

| Élément | Valeur |
|---|---|
| Statut | **Étape 3-A — révisé après les réponses métier du 2026-12-11 ; migration non appliquée** |
| Date | 2026-12-11 (étape 2), révisé le 2026-12-11 (étape 3-A) |
| Modèles | `silver/models.py` |
| Migration proposée | `alembic/versions/0002_silver_initial.py` (non appliquée) |
| Lot Bronze de référence | `63a50c64-43ae-4ced-9022-091a0ad81119` (règles `infer-rules-v2`, checksum `json-values-v1`) |
| Règles Silver | `config/silver/rules.yml`, version `silver-rules-v1` (règles validées et règles en attente) |
| Registre des décisions | `config/silver/registre_decisions_silver.md` |

## Conventions

- **Schéma** : toutes les tables sont dans `silver` (déclaré explicitement sur chaque modèle ; le `Base` commun a `bronze` pour schéma par défaut).
- **Statut des contraintes** :
  - ✅ **confirmée** : structurelle (identité, rattachement, temps de l'observation) **et** vérifiée sur le lot de référence, technique (suivi, format de checksum), ou règle métier **validée** (référence `SIL-…` de `rules.yml`) ;
  - ⏳ **à valider** : observée dans les données mais **non imposée** en base tant qu'elle n'est pas validée par le métier (référence `Q-xx` du registre).
- **Nullabilité** : `NOT NULL` uniquement pour l'identité, le rattachement à la machine, le temps de l'observation et le suivi. Les attributs descriptifs restent nullables même s'ils sont complets dans le lot de référence (un `NOT NULL` serait une règle métier non validée). Les absences reconnues (`NULL` SQL, `''`, `NULL`, `N/A`, sans tenir compte de la casse ni des espaces : SIL-MISS-01) deviennent `NULL` en Silver : **ce n'est pas une imputation**. Les zéros sont conservés (SIL-MISS-02). Tout autre texte non convertible **bloque** la construction (SIL-TYP-01).
- **Nombres** : `NUMERIC` **sans précision ni échelle** pour les mesures, afin qu'aucune valeur source ne soit arrondie (au plus 3 décimales observées).
- **Unités** : déduites du suffixe des noms de colonnes source (`_c`, `_bar`, `_v`, `_rpm`, `_hours`, `_pieces`) ; `pieces_produced` est une **production horaire** (confirmé). Les autres unités restent **à confirmer** (Q-14). Aucune borne physique n'est imposée en base : les atypies sont **détectées** (SIL-ATY-01 à 05), jamais corrigées.
- **Temps** (SIL-TIME-01, validée) : la télémétrie et les incidents sont en **UTC+0, sans changement d'heure** ; `observed_at_utc` et `occurred_at_utc` sont des `timestamptz`. L'horodatage est l'**heure de départ** de la donnée. Le texte source reste accessible via la provenance. `maintenance_at` est un instant dont le décalage d'origine est conservé à part (SIL-TIME-02).
- **Données personnelles** : `operator_name`, `operator_badge` et `comment` **ne sont ni lus par le pipeline ni repris** (SIL-RGPD-01). Le métier souhaite les conserver sous forme anonymisée ; la méthode est en attente (SIL-RGPD-10, voir `options_rgpd_operateurs.md`).
- **Dépendances fonctionnelles (DF)** : on distingue les DF **retenues** (règles de structure) des DF **observées** sur le lot de référence (candidates, non validées).

---

## silver.silver_run

**Rôle** : suivi des constructions Silver.
**Granularité** : une ligne = une exécution de la transformation Bronze → Silver, à partir d'un lot Bronze explicite.
**Clé primaire** : `silver_run_id`.
**Clés étrangères** : `source_batch_id` → `bronze.ingestion_batch.batch_id`.
**DF retenues** : `silver_run_id` → tous les attributs. Les versions de typage/checksum Bronze ne sont **pas** recopiées : elles dépendent du lot (`source_batch_id` → `sources_summary`), les recopier créerait une dépendance transitive.

| Colonne | Type PostgreSQL | Unité | Null | Description | Contrainte |
|---|---|---|---|---|---|
| `silver_run_id` | `uuid` | — | non | Identifiant de la construction | ✅ PK |
| `source_batch_id` | `uuid` | — | non | Lot Bronze source (unique par construction) | ✅ FK `bronze.ingestion_batch` |
| `silver_rules_version` | `text` | — | non | Version de `rules.yml` appliquée (ex. `silver-rules-v1`) | ✅ |
| `silver_rules_sha256` | `char(64)` | — | non | Empreinte SHA-256 du fichier `rules.yml` utilisé | ✅ format `^[0-9a-f]{64}$` |
| `started_at` | `timestamptz` | instant | non | Début de la construction | ✅ |
| `ended_at` | `timestamptz` | instant | oui | Fin (NULL tant qu'en cours) | ✅ `ended_at >= started_at` (technique) |
| `run_status` | `text` | — | non | `RUNNING`, `SUCCEEDED`, `FAILED` | ✅ CHECK (technique) |
| `publication_status` | `text` | — | non | `DRAFT`, `PUBLISHED`, `WITHDRAWN` | ✅ CHECK (technique) ; ⏳ cycle de publication P-09 |
| `published_at` | `timestamptz` | instant | oui | Date de publication | ✅ obligatoire si `PUBLISHED` ; publié ⇒ `SUCCEEDED` ; au plus une construction publiée (index unique partiel) |
| `summary` | `jsonb` | — | oui | Volumes, rapprochement Bronze ↔ Silver, invariants, anomalies | — |

**Constructions successives (P-10, confirmée à l'étape 3-A)** : les tables d'entités ne contiennent qu'**une** construction, la publiée. `silver.build --apply` crée la ligne `silver_run` (`RUNNING`/`DRAFT`), puis, **dans une seule transaction**, vide les tables Silver, insère la nouvelle construction, vérifie les comptages, retire la publication précédente (`WITHDRAWN`) et publie la nouvelle (`SUCCEEDED`/`PUBLISHED`). En cas d'échec, la transaction est annulée (l'ancienne construction reste en place) et l'exécution est marquée `FAILED`. Chaque ligne d'entité porte le `silver_run_id` de la construction publiée.

---

## silver.machine

**Granularité** : une ligne = une machine.
**Clé primaire** : `machine_code` — unicité **vérifiée** (15 valeurs distinctes / 15 lignes, format `MACH-NN`).
**Clés étrangères** : `silver_run_id` → `silver.silver_run`.
**Référencée par** : `telemetry`, `incident`, `maintenance` (`machine_code`).
**DF retenues** : `machine_code` → tous les attributs.
**DF observées** : aucune entre attributs non clés (vérifié : `production_line` ↛ `location`, `location` ↛ `production_line`, `model` ↛ capacités, `model` ↛ `criticality`, `production_line` ↛ `criticality`). La table est en 3FN sans décomposition. `max_daily_capacity` ≈ 16 × `max_hourly_capacity_pieces` (rapport de 15,87 à 16,12, exact pour 2 machines) : **pas une règle de calcul**, ne pas dériver (Q-15). La DF `max_hourly_capacity_pieces → max_daily_capacity` est observée mais **triviale** (15 valeurs distinctes pour 15 lignes).

| Colonne | Type PostgreSQL | Unité | Null | Source Bronze | Transformation | Contrainte |
|---|---|---|---|---|---|---|
| `machine_code` | `text` | — | non | `machine.machine_code` | aucune | ✅ PK |
| `silver_run_id` | `uuid` | — | non | — | construction courante | ✅ FK |
| `commissioning_date` | `date` | jour | oui | `machine.commissioning_date` | `AAAA-MM-JJ` → `date` (15/15 conformes) | — |
| `max_daily_capacity` | `integer` | pièces/jour (à confirmer) | oui | `machine.max_daily_capacity` | texte → entier | ⏳ > 0 non imposé (Q-13) |
| `max_hourly_capacity_pieces` | `integer` | pièces/heure | oui | `machine.max_hourly_capacity_pieces` | texte → entier | ⏳ > 0 non imposé (Q-13) |
| `model` | `text` | — | oui | `machine.model` | aucune | ⏳ référentiel modèles (Q-16) |
| `production_line` | `text` | — | oui | `machine.production_line` | aucune | ⏳ référentiel lignes (Q-16) |
| `location` | `text` | — | oui | `machine.location` | aucune | ⏳ référentiel ateliers (Q-16) |
| `criticality` | `text` | — | oui | `machine.criticality` | aucune | ⏳ liste `LOW/MEDIUM/HIGH` observée, non imposée (Q-16) |

---

## silver.telemetry

**Granularité (confirmée)** : une ligne = **une machine à une heure UTC**. Un relevé est attendu par machine et par heure, avec un capteur par variable.
**Réémissions (SIL-DEDUP-01, validée)** : les relevés multiples sont des réémissions IoT jusqu'à acquittement. L'ordre des lignes du CSV est l'ordre de réception : pour chaque couple (`machine_code`, `observed_at_utc`), la ligne de `source_record_index` **maximal** est retenue **intégralement** (ni moyenne, ni mélange de lignes, ni préférence pour une ligne plus complète). Lot de référence : 135 626 lignes Bronze → **134 280 observations** ; 1 340 groupes multiples (1 334 doubles, 6 triples) ; 1 346 réémissions écartées, **toutes tracées** dans `telemetry_provenance`.
**Clé primaire** : `telemetry_id` (clé technique, D-07), attribuée **de façon déterministe** par le pipeline (rang dans l'ordre `machine_code`, `observed_at_utc`) ; pas de séquence en base. Elle est donc stable d'une construction à l'autre tant que les observations ne changent pas.
**Clé naturelle** : (`machine_code`, `observed_at_utc`), **UNIQUE** (contrainte `uq_telemetry_machine_code_observed_at_utc`).
**Clés étrangères** : `machine_code` → `silver.machine` (15 `machine_id` distincts, 0 orphelin ; SIL-REF-01, SIL-REF-02) ; `silver_run_id` → `silver.silver_run`.
**DF retenues** : `telemetry_id` → tous les attributs ; (`machine_code`, `observed_at_utc`) → tous les attributs (clé candidate) : 3FN.

| Colonne | Type PostgreSQL | Unité | Null | Source Bronze | Transformation | Contrainte |
|---|---|---|---|---|---|---|
| `telemetry_id` | `bigint` | — | non | — | rang déterministe | ✅ PK |
| `silver_run_id` | `uuid` | — | non | — | construction publiée | ✅ FK |
| `machine_code` | `text` | — | non | `telemetry.machine_id` | renommage (même domaine, SIL-REF-01) | ✅ FK `silver.machine` ; ✅ UNIQUE avec `observed_at_utc` |
| `observed_at_utc` | `timestamptz` | instant UTC | non | `telemetry.timestamp` | `AAAA-MM-JJ HH:MM:SS` lu en UTC+0 (SIL-TIME-01) | ✅ |
| `temperature_c` | `numeric` | °C | oui | `telemetry.temperature_c` | texte → `Decimal` ; absence → `NULL` (883 après déduplication) | ⏳ plage 32–80 °C détectée, non stricte (SIL-ATY-03, SIL-ATY-11) ; 9999 détecté (SIL-ATY-01), remplacement en attente (SIL-ATY-10) |
| `pressure_bar` | `numeric` | bar | oui | `telemetry.pressure_bar` | idem ; `NULL` : 982 | ⏳ bornes inconnues (SIL-ATY-12) |
| `voltage_mean_v` | `numeric` | V (moyenne) | oui | `telemetry.voltage_mean_v` | idem ; `NULL` : 0 | ⏳ bornes inconnues (SIL-ATY-12) |
| `rotation_mean_rpm` | `numeric` | tr/min (moyenne) | oui | `telemetry.rotation_mean_rpm` | idem ; `NULL` : 949 | ⏳ bornes inconnues (SIL-ATY-12) |
| `pieces_produced` | `integer` | pièces/heure (confirmé) | oui | `telemetry.pieces_produced` | texte → entier ; zéros conservés (270) | ✅ dépassements de capacité conservés (SIL-ATY-04) ; ⏳ validité du zéro (SIL-MISS-10) |

Mesures négatives : **impossibles** selon le métier ; elles sont détectées (SIL-ATY-02) mais pas corrigées (SIL-ATY-10 en attente). Aucune n'existe dans le lot de référence.

---

## silver.incident

**Granularité** : une ligne = un incident déclaré. Un incident **n'est pas un label de panne** (SIL-INC-03) : c'est un signalement typé par des indicateurs **non exclusifs** (SIL-INC-02, validée ; 1 230 incidents à 1 type, 15 à 2 types, 0 sans type).
**Clé primaire** : `incident_id` — unicité **vérifiée** (1 245 / 1 245, format `INC-NNNNNN`).
**Clés étrangères** : `machine_code` → `silver.machine` (vérifié : 0 `machine_id` hors référentiel) ; `silver_run_id` → `silver.silver_run`.
**Référencée par** : `maintenance.related_incident_id`.
**DF retenues** : `incident_id` → tous les attributs.
**DF observées (non retenues)** : heure de `occurred_at_utc` → `shift` (aucune heure n'a deux équipes ; `matin` 06–13 h, `apres-midi` 14–21 h, `nuit` sinon). Si elle était validée comme règle, `shift` serait dérivable et devrait sortir de la table pour respecter la 3FN (Q-07, SIL-INC-11 en attente). Dans les colonnes exclues : `operator_name` → `operator_badge` est vérifiée, mais pas la réciproque (5 badges associés à plusieurs noms) (Q-11).
**Colonnes Bronze exclues** : `operator_name`, `operator_badge`, `comment` (SIL-RGPD-01 ; traitement anonymisé en attente, SIL-RGPD-10).

| Colonne | Type PostgreSQL | Unité | Null | Source Bronze | Transformation | Contrainte |
|---|---|---|---|---|---|---|
| `incident_id` | `text` | — | non | `releves_incidents.incident_id` | aucune | ✅ PK |
| `silver_run_id` | `uuid` | — | non | — | construction courante | ✅ FK |
| `machine_code` | `text` | — | non | `releves_incidents.machine_id` | renommage (même domaine) | ✅ FK `silver.machine` |
| `occurred_at_utc` | `timestamptz` | instant UTC | non | `date` + `time` | `AAAA-MM-JJ` + `HH:MM` lus en UTC+0 (SIL-TIME-01), secondes à 0 | ✅ |
| `severity` | `smallint` | échelle ordinale | oui | `releves_incidents.severity` | texte → entier | ✅ `CHECK severity BETWEEN 1 AND 5` (SIL-INC-01) : 1 constat unique, 2 constat récurrent sans gravité sur la production, 3 impact faible, 4 impact sérieux, 5 impact grave (2 à 5 observés) |
| `shift` | `text` | — | oui | `releves_incidents.shift` | aucune | ⏳ liste `matin/apres-midi/nuit` ; DF heure → shift (SIL-INC-11) |
| `type_surchauffe` | `boolean` | — | oui | idem | `'0'/'1'` → `false/true` | ✅ non exclusifs (SIL-INC-02) ; ⏳ NOT NULL candidat ; incident sans type (SIL-INC-10) |
| `type_baisse_pression` | `boolean` | — | oui | idem | idem | idem |
| `type_vibration` | `boolean` | — | oui | idem | idem | idem |
| `type_bruit_mecanique` | `boolean` | — | oui | idem | idem | idem |
| `type_surconsommation` | `boolean` | — | oui | idem | idem | idem |
| `type_blocage_mecanique` | `boolean` | — | oui | idem | idem | idem |
| `type_alarme_capteur` | `boolean` | — | oui | idem | idem | idem |
| `type_arret_urgence` | `boolean` | — | oui | idem | idem | idem |
| `type_defaut_qualite` | `boolean` | — | oui | idem | idem | idem |

Note 3FN : les neuf indicateurs dépendent tous de `incident_id` seul, la table est donc en 3FN. Une table d'association `incident_type` serait une alternative plus souple (ajout d'un type sans migration), à étudier (P-11).

---

## silver.maintenance

**Granularité** : une ligne = une intervention de maintenance.
**Clé primaire** : `maintenance_id` — unicité **vérifiée** (115 / 115). Valeurs numériques (`1` à `115`) **conservées en texte**, comme en Bronze (identifiant).
**Clés étrangères** : `machine_code` → `silver.machine` (vérifié : 0 hors référentiel) ; `related_incident_id` → `silver.incident` (**facultative**, confirmée : une maintenance réactive peut exister sans incident, SIL-MNT-02 ; 25 références renseignées, 25 trouvées, toutes distinctes) ; `silver_run_id` → `silver.silver_run`.
**Rôle métier** : la table maintenance **fait foi** pour l'origine de la panne et l'identification des arrêts planifiés / non planifiés.
**DF retenues** : `maintenance_id` → tous les attributs.
**DF observées (non retenues)** : `action_type` → `maintenance_type` (`changement_suite_panne` ↔ `reactive`, `changement_programme` ↔ `proactive`) ; `maintenance_type = 'reactive'` ⇔ `related_incident_id` renseigné (25/25 et 90/90) ; `description` → (`action_type`, `component`). Si elles étaient validées, `maintenance_type` serait dérivable (dépendance transitive) et sortirait de la table (Q-10, SIL-MNT-10 en attente).
**Correction de machine (SIL-MNT-01, validée)** : lorsqu'un incident est associé, l'identifiant machine de `releves_incidents` **fait foi**. Les 24 maintenances liées dont `machine_code` diffère de la machine de l'incident sont **corrigées dans Silver** (Bronze inchangé) et journalisées dans `silver.maintenance_machine_correction`. Après correction, les 25 maintenances liées portent la machine de leur incident.

| Colonne | Type PostgreSQL | Unité | Null | Source Bronze | Transformation | Contrainte |
|---|---|---|---|---|---|---|
| `maintenance_id` | `text` | — | non | `maintenance.maintenance_id` | aucune | ✅ PK |
| `silver_run_id` | `uuid` | — | non | — | construction courante | ✅ FK |
| `machine_code` | `text` | — | non | `maintenance.machine_code` | machine de l'incident associé si différente (SIL-MNT-01, 24 cas) ; sinon inchangée | ✅ FK `silver.machine` |
| `maintenance_at` | `timestamptz` | instant | non | `maintenance.maintenance_at` | `AAAA-MM-JJ HH:MM:SS+00` (115/115) → instant | ✅ ; ⏳ début, fin ou saisie ? (SIL-MNT-11) |
| `maintenance_at_utc_offset_minutes` | `smallint` | minutes | non | `maintenance.maintenance_at` | décalage explicite de la source (`+00` → `0`), conservé car `timestamptz` le normalise | ✅ (SIL-TIME-02) |
| `maintenance_type` | `text` | — | oui | `maintenance.maintenance_type` | aucune | ⏳ liste `proactive/reactive` ; DF (Q-10) |
| `action_type` | `text` | — | oui | `maintenance.action_type` | aucune | ⏳ liste ; « suite panne » ≠ incident (Q-09, Q-10) |
| `component` | `text` | — | oui | `maintenance.component` | aucune | ⏳ nomenclature (Q-16) |
| `description` | `text` | — | oui | `maintenance.description` | absence → `NULL` | ⏳ revue RGPD du texte libre (Q-12, SIL-RGPD-13) |
| `related_incident_id` | `text` | — | oui | `maintenance.related_incident_id` | `NULL` SQL conservé (90) | ✅ FK `silver.incident`, facultative (SIL-MNT-02) ; unicité 1 maintenance/incident non imposée |
| `duration_hours` | `numeric` | heures (à confirmer) | oui | `maintenance.duration_hours` | texte → `Decimal` (2 décimales max) | ⏳ durée d'arrêt ou d'intervention ? (SIL-MNT-11) ; > 0 non imposé |

---

## Tables de provenance

`silver.machine_provenance`, `silver.telemetry_provenance`, `silver.incident_provenance`, `silver.maintenance_provenance`.

**Granularité** : une ligne = **une ligne Bronze** utilisée pour construire une entité Silver.
**Clé primaire** : (`batch_id`, `source_record_index`) : une ligne Bronze alimente **au plus une** entité Silver.
**Cardinalité** : la colonne de l'entité n'est **pas unique**, donc **N lignes Bronze → 1 entité Silver** est possible. C'est le cas de la télémétrie : 135 626 provenances pour 134 280 observations (réémissions, SIL-DEDUP-01).
**Clés étrangères** :
- (`batch_id`, `source_record_index`) → clé primaire de la table Bronze d'origine (`bronze.machine`, `bronze.telemetry`, `bronze.releves_incidents`, `bronze.maintenance`). Une ligne Bronze référencée ne peut donc pas être supprimée par une purge ; c'est voulu (P-08).
- colonne de l'entité → entité Silver, `ON DELETE CASCADE` (une reconstruction efface entités et provenance ensemble).

**Redondance contrôlée** : `row_checksum` dépend de (`batch_id`, `source_record_index`), qui est déjà dans la clé. C'est une **copie volontaire**, figée au moment de la construction, qui permet de vérifier que la ligne Bronze n'a pas changé depuis (comparaison avec `bronze.<table>.row_checksum`). Cet écart à la normalisation est assumé et documenté (P-07).

| Colonne | Type PostgreSQL | Null | Description | Contrainte |
|---|---|---|---|---|
| `batch_id` | `uuid` | non | Lot Bronze de la ligne source | ✅ PK, FK composite Bronze |
| `source_record_index` | `integer` | non | Position de la ligne dans la source | ✅ PK, FK composite Bronze |
| `row_checksum` | `char(64)` | non | SHA-256 `json-values-v1` de la ligne Bronze | ✅ format `^[0-9a-f]{64}$` |
| `machine_code` / `telemetry_id` / `incident_id` / `maintenance_id` | type de la PK de l'entité | non | Entité Silver alimentée | ✅ FK `ON DELETE CASCADE`, index |
| `emission_rank` (télémétrie seulement) | `smallint` | non | Rang de réception de l'émission pour son observation (1 = première), selon `source_record_index` | ✅ `>= 1` ; unique avec `telemetry_id` |
| `is_retained` (télémétrie seulement) | `boolean` | non | Vrai pour l'émission retenue (la dernière), faux pour une réémission écartée | ✅ une seule émission retenue par observation (index unique partiel `uq_telemetry_provenance_retained`) |

## silver.maintenance_machine_correction

**Rôle** : journal des corrections de machine des maintenances (SIL-MNT-01).
**Granularité** : une ligne = une maintenance dont `machine_code` a été corrigé dans Silver (24 dans le lot de référence).
**Clé primaire** : `maintenance_id` (au plus une correction par maintenance pour la construction publiée).
**Clés étrangères** : `maintenance_id` → `silver.maintenance` (`ON DELETE CASCADE`) ; `related_incident_id` → `silver.incident` ; `corrected_machine_code` → `silver.machine` ; `silver_run_id` → `silver.silver_run` ; (`maintenance_batch_id`, `maintenance_source_record_index`) → `bronze.maintenance` ; (`incident_batch_id`, `incident_source_record_index`) → `bronze.releves_incidents`.
**DF retenues** : `maintenance_id` → tous les attributs. `corrected_machine_code` dépend aussi de `related_incident_id` (machine de l'incident) : c'est une **copie volontaire**, figée au moment de la correction, pour que le journal reste lisible et vérifiable sans jointure (même logique que `row_checksum`).

| Colonne | Type PostgreSQL | Null | Description | Contrainte |
|---|---|---|---|---|
| `maintenance_id` | `text` | non | Maintenance corrigée | ✅ PK, FK |
| `silver_run_id` | `uuid` | non | Construction ayant appliqué la correction | ✅ FK |
| `related_incident_id` | `text` | non | Incident associé qui fait foi | ✅ FK `silver.incident` |
| `original_machine_code` | `text` | non | Machine saisie dans la source maintenance | — (pas de FK : une erreur de saisie peut désigner un code inconnu) |
| `corrected_machine_code` | `text` | non | Machine de l'incident, retenue dans Silver | ✅ FK `silver.machine` ; ✅ différente de l'originale |
| `maintenance_batch_id` | `uuid` | non | Lot Bronze de la ligne maintenance | ✅ FK composite `bronze.maintenance` |
| `maintenance_source_record_index` | `integer` | non | Position Bronze de la ligne maintenance | ✅ idem |
| `incident_batch_id` | `uuid` | non | Lot Bronze de la ligne incident | ✅ FK composite `bronze.releves_incidents` |
| `incident_source_record_index` | `integer` | non | Position Bronze de la ligne incident | ✅ idem |
| `rule_ref` | `text` | non | Règle et version appliquées (`SIL-MNT-01@v1`) | ✅ |
| `justification` | `text` | non | Justification métier (texte de `rules.yml`) | ✅ |

## Contrôles de construction (implémentés à l'étape 3-A, `silver/transform.py` et `silver/build.py`)

- Provenances = lignes Bronze, et entités + réémissions écartées = lignes Bronze, pour chaque table.
- Chaque entité Silver a au moins une provenance ; toutes les provenances proviennent du lot source.
- Clés primaires uniques ; unicité (`machine_code`, `observed_at_utc`) ; une émission retenue par observation, qui est bien celle de `source_record_index` maximal.
- `row_checksum` Bronze recalculé (`json-values-v1`) et identique ; version des règles de typage Bronze = `infer-rules-v2`.
- Volumes attendus du lot de référence (`rules.yml`, `controles_lot_reference`).
- Aucune colonne personnelle lue ni écrite.
- Anomalies **bloquantes** : valeur non convertible, identifiant absent ou en double, gravité hors échelle, incident associé introuvable, référence machine orpheline (aucune suppression silencieuse).

## Schéma silver_restricted (accès restreint, migration 0003)

Données **pseudonymisées** (toujours personnelles). Aucune valeur brute. Détails, accès et limites : `options_rgpd_operateurs.md` § 6.

| Table | Granularité | Clé primaire | Colonnes |
|---|---|---|---|
| `silver_restricted.pseudonym_key` | une version de clé HMAC | `key_version` | `algorithm` (`HMAC-SHA256`), `key_fingerprint` (`char(64)`, empreinte de contrôle, jamais la clé), `created_at` |
| `silver_restricted.incident_operator_pseudonym` | une ligne Bronze d'incident | (`batch_id`, `source_record_index`) → `bronze.releves_incidents` | `incident_id`, `silver_run_id`, `operator_name_pseudonym`, `operator_badge_pseudonym` (indépendants, nullables, sans unicité : un badge n'identifie pas une personne), `key_version` |
| `silver_restricted.incident_comment_pending` | une ligne Bronze d'incident | (`batch_id`, `source_record_index`) → `bronze.releves_incidents` | `incident_id`, `silver_run_id`, `comment_fingerprint` (HMAC, sans texte), `qualification_status` (`EN_ATTENTE` / `QUALIFIE_PUBLIABLE` / `REJETE`), `key_version` |
