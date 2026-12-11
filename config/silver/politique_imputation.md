# Politique d'imputation Silver — temps B

| Élément | Valeur |
|---|---|
| Statut | **VALIDÉE (Jean-Luc, référent métier, 2026-12-11) — NON APPLIQUÉE** : aucune mesure Silver modifiée, aucun Gold, aucun label |
| Règles | `SIL-MISS-11` v1 (LOCF / exclusion / arrêt), `SIL-ATY-10` v1 (plus proche voisin, à évaluer) — `active: false` |
| Construction de référence | `silver_run` `dfb6acbe`, statut `EN_REVUE` |
| Code | `silver/imputation.py` (analyse d'éligibilité en lecture seule, simulations fictives) |

## 1. Règles validées

1. **LOCF causal, 2 h maximum, fonctionnement confirmé** : seule la dernière valeur *passée* de la même machine est reportée, sur au plus 2 heures consécutives, et uniquement si la machine fonctionne sur chaque heure concernée.
2. **Absence longue (> 2 h)** sur une variable nécessaire au futur modèle (`temperature_c`, `pressure_bar`, `rotation_mean_rpm`, `voltage_mean_v`) : la ligne (machine, heure) est **exclue du futur entraînement** ; la valeur reste `NULL` dans Silver.
3. **Machine à l'arrêt** : l'absence est **sans objet**, rien n'est imputé ni exclu à ce titre.
4. **Mesures impossibles** (sentinelle 9999, valeurs négatives, température 0) : le plus proche voisin **causal** est **à évaluer** ; rien n'est appliqué.
5. Toute estimation future portera `was_missing`, la méthode, le motif, la version de règle et la provenance ; la valeur originale n'est jamais écrasée.
6. Interdits : interpolation utilisant le futur pour l'entraînement ou le temps réel, médiane globale toutes machines, imputation d'un label.

## 2. Classement fonctionnement / arrêt (règle de travail)

- **Arrêt confirmé** : l'heure chevauche une intervention `[maintenance_at, maintenance_at + duration_hours[`. `duration_hours` est la **durée d'intervention**, pas la durée totale d'arrêt : l'arrêt peut avoir commencé avant ou fini après ; il n'est **jamais extrapolé**.
- **Fonctionnement confirmé** : `pieces_produced > 0` sur l'heure, hors intervention.
- **Indéterminé** : sinon. Non éligible au LOCF.

## 3. Résultat sur les 364 séquences d'absence Silver

| Indicateur | Valeur |
|---|---|
| Séquences (durée 4 à 15 h, médiane 8 h) | 364 (température 115, pression 126, rotation 123) |
| Séquences éligibles au LOCF (≤ 2 h) | **0** |
| Cellules absentes | 2 814 : 2 806 en fonctionnement confirmé, 6 pendant une intervention, 2 indéterminées |
| Cellules potentiellement exclues du futur entraînement | **2 808** (les 6 cellules d'intervention sont sans objet) |
| Lignes (machine, heure) distinctes potentiellement exclues | **2 789 / 134 280 (2,08 %)** — 19 lignes cumulent plusieurs variables absentes, comptées une fois |
| Séquences touchant une intervention | 2 (4 h sur 12 h, 2 h sur 7 h) : seules les heures d'intervention sont sans objet |

Artefacts : `artifacts/silver/silver_run_dfb6acbe/temps_b/`.

## 4. Limites

- Le fonctionnement est déduit de la production horaire : une machine en marche sans production serait classée « indéterminée ».
- Les arrêts hors maintenance enregistrée ne sont pas connus.
- `SIL-ATY-10` reste à évaluer (sur données d'entraînement uniquement, sans fuite temporelle).
