# Diagnostic Silver PROVISOIRE — lot `63a50c64-43ae-4ced-9022-091a0ad81119`
> **DÉFINITIF - construction Silver en base, silver_run dfb6acbe, statut EN_REVUE.** Ce rapport décrit une construction réalisée en mémoire à partir du lot Bronze lu en lecture seule. Ce n'est **pas** l'artefact définitif d'une construction Silver (étape 3-B). Aucune imputation, aucune suppression, aucun label de panne.
- Règles : `silver-rules-v2` (SHA-256 `0bbf35a36d466fa894b583f52ce7302bf223dd47a7ec7d30b2d4ce4d728b5724`)
- Construction en mémoire : **valide** — 56/56 invariants conformes, 0 anomalie(s) bloquante(s)
## 1. Volumes Silver prévisionnels
| indicateur | valeur | attendu (rules.yml) |
|---|---|---|
| telemetry_lignes_bronze | 135626 | 135626 |
| telemetry_observations_silver | 134280 | 134280 |
| telemetry_groupes_multiples | 1340 | 1340 |
| telemetry_groupes_doubles | 1334 | 1334 |
| telemetry_groupes_triples | 6 | 6 |
| telemetry_reemissions_ecartees | 1346 | 1346 |
| telemetry_provenances | 135626 | 135626 |
| machines | 15 | 15 |
| incidents | 1245 | 1245 |
| maintenances | 115 | 115 |
| maintenances_corrigees | 24 | 24 |

## 2. Rapprochement Bronze ↔ Silver
| table_silver | table_bronze | lignes_bronze | entites_silver | provenances | reemissions_ecartees | exclusions_tracees | rejets |
|---|---|---|---|---|---|---|---|
| machine | machine | 15 | 15 | 15 | 0 | 0 | 0 |
| telemetry | telemetry | 135626 | 134280 | 135626 | 1346 | 0 | 0 |
| incident | releves_incidents | 1245 | 1245 | 1245 | 0 | 0 | 0 |
| maintenance | maintenance | 115 | 115 | 115 | 0 | 0 | 0 |

## 3. Règles appliquées
| id | version | type | titre | validateur |
|---|---|---|---|---|
| SIL-TYP-01 | 1 | transformation | Conversion des types sans perte de précision | Porteur du projet (TP2) |
| SIL-TYP-02 | 1 | controle | Conservation des identifiants à l'identique | Porteur du projet (TP2) |
| SIL-MISS-01 | 1 | transformation | NULL, N/A et chaîne vide représentent une valeur manquante | Jean-Luc (référent métier) |
| SIL-MISS-02 | 1 | transformation | Les zéros sont conservés | Jean-Luc (référent métier) |
| SIL-MISS-03 | 1 | detection | Distinguer cellule vide et heure sans relevé | Jean-Luc (référent métier) |
| SIL-MISS-04 | 1 | detection | Repérage des séquences d'absence au-delà de deux heures | Jean-Luc (référent métier) |
| SIL-DEDUP-01 | 1 | transformation | Réémissions IoT - la dernière émission reçue fait foi | Jean-Luc (référent métier) |
| SIL-TIME-01 | 1 | transformation | Télémétrie et incidents en UTC+0, sans changement d'heure | Jean-Luc (référent métier) |
| SIL-TIME-02 | 1 | transformation | Décalage explicite des maintenances conservé | Porteur du projet (TP2) |
| SIL-REF-01 | 1 | transformation | machine_id et machine_code désignent la même machine | Jean-Luc (référent métier) |
| SIL-REF-02 | 1 | controle | Aucune ligne orpheline supprimée silencieusement | Jean-Luc (référent métier) |
| SIL-INC-01 | 1 | controle | Échelle ordinale de gravité 1 à 5 | Jean-Luc (référent métier) |
| SIL-INC-02 | 1 | controle | Plusieurs indicateurs type_* peuvent être actifs simultanément | Jean-Luc (référent métier) |
| SIL-INC-03 | 1 | controle | Un incident n'est pas un label de panne | Porteur du projet (TP2) |
| SIL-MNT-01 | 1 | transformation | La machine de l'incident associé fait foi pour la maintenance | Jean-Luc (référent métier) |
| SIL-MNT-02 | 1 | controle | Une maintenance réactive peut exister sans incident déclaré | Jean-Luc (référent métier) |
| SIL-ATY-01 | 1 | detection | Détection de la valeur sentinelle de température 9999 | Jean-Luc (référent métier) |
| SIL-ATY-02 | 1 | detection | Détection des mesures négatives | Jean-Luc (référent métier) |
| SIL-ATY-03 | 1 | detection | Plage de référence de température 32 à 80 °C (signalement) | Jean-Luc (référent métier) |
| SIL-ATY-04 | 1 | detection | Conserver les pics plausibles et les dépassements de capacité | Jean-Luc (référent métier) |
| SIL-ATY-05 | 1 | diagnostic | Bornes IQR par modèle (diagnostic descriptif) | Porteur du projet (TP2) |
| SIL-RGPD-01 | 1 | controle | Aucune donnée opérateur brute dans Silver | Jean-Luc (référent métier) |
| SIL-MISS-10 | 1 | detection | Température nulle invalide, autres zéros conservés | Jean-Luc (référent métier) |
| SIL-ATY-11 | 1 | detection | Capteurs bornés - valeurs aux extrêmes préservées | Jean-Luc (référent métier) |
| SIL-INC-10 | 1 | transformation | Incident sans type actif exclu du Silver analytique s'il n'a aucune maintenance | Jean-Luc (référent métier) |
| SIL-INC-11 | 1 | transformation | Shift calculé depuis l'heure UTC, codes source contrôlés | Jean-Luc (référent métier) |
| SIL-MNT-10 | 1 | controle | action_type et maintenance_type conservés tous les deux | Jean-Luc (référent métier) |
| SIL-MNT-11 | 1 | controle | maintenance_at = début d'intervention ; duration_hours = durée d'intervention | Jean-Luc (référent métier) |
| SIL-MNT-12 | 1 | controle | proactive = arrêt planifié ; reactive = arrêt non planifié | Jean-Luc (référent métier) |
| SIL-RGPD-13 | 1 | controle | maintenance.description conservée après contrôle de confidentialité | Jean-Luc (référent métier) |

### Journal des transformations
| règle | table | action | nombre |
|---|---|---|---|
| SIL-REF-01@v1 | telemetry | renommage machine_id -> machine_code | 135626 |
| SIL-TIME-01@v1 | telemetry | horodatage UTC+0 -> observed_at_utc | 135626 |
| SIL-DEDUP-01@v1 | telemetry | dernière émission retenue | 134280 |
| SIL-DEDUP-01@v1 | telemetry | réémission écartée (provenance conservée) | 1346 |
| SIL-TIME-01@v1 | incident | date + heure UTC+0 -> occurred_at_utc | 1245 |
| SIL-INC-11@v1 | incident | shift calculé depuis l'heure UTC | 1245 |
| SIL-INC-11@v1 | incident | code shift source discordant (remplacé, provenance conservée) | 150 |
| SIL-TIME-02@v1 | maintenance | instant + décalage explicite conservé | 115 |
| SIL-MNT-01@v1 | maintenance | machine corrigée par l'incident associé | 24 |
| SIL-INC-10@v1 | incident | exclu du Silver analytique (tracé) | 0 |
| SIL-MISS-01@v1 | maintenance | absence reconnue -> NULL (related_incident_id, jeton NULL SQL) | 90 |
| SIL-MISS-01@v1 | telemetry | absence reconnue -> NULL (pressure_bar, jeton '') | 982 |
| SIL-MISS-01@v1 | telemetry | absence reconnue -> NULL (rotation_mean_rpm, jeton '') | 949 |
| SIL-MISS-01@v1 | telemetry | absence reconnue -> NULL (temperature_c, jeton '') | 883 |

## 4. Corrections de machine des maintenances (SIL-MNT-01)
24 maintenance(s) corrigée(s) : la machine de l'incident associé fait foi. Bronze est inchangé ; les références Bronze des deux sources sont conservées.

| maintenance_id | related_incident_id | original_machine_code | corrected_machine_code | position Bronze maintenance | position Bronze incident |
|---|---|---|---|---|---|
| 91 | INC-000037 | MACH-05 | MACH-01 | 91 | 37 |
| 92 | INC-000042 | MACH-01 | MACH-04 | 92 | 42 |
| 93 | INC-000068 | MACH-15 | MACH-06 | 93 | 68 |
| 94 | INC-000099 | MACH-10 | MACH-08 | 94 | 99 |
| 95 | INC-000136 | MACH-15 | MACH-10 | 95 | 136 |
| 96 | INC-000138 | MACH-09 | MACH-05 | 96 | 138 |
| 97 | INC-000200 | MACH-09 | MACH-15 | 97 | 200 |
| 98 | INC-000225 | MACH-08 | MACH-09 | 98 | 225 |
| 99 | INC-000239 | MACH-06 | MACH-15 | 99 | 239 |
| 100 | INC-000268 | MACH-15 | MACH-05 | 100 | 268 |
| 101 | INC-000305 | MACH-11 | MACH-08 | 101 | 305 |
| 102 | INC-000306 | MACH-01 | MACH-08 | 102 | 306 |
| 103 | INC-000317 | MACH-12 | MACH-13 | 103 | 317 |
| 104 | INC-000400 | MACH-04 | MACH-03 | 104 | 400 |
| 105 | INC-000412 | MACH-08 | MACH-11 | 105 | 412 |
| 107 | INC-000478 | MACH-02 | MACH-01 | 107 | 478 |
| 108 | INC-000495 | MACH-03 | MACH-05 | 108 | 495 |
| 109 | INC-000537 | MACH-11 | MACH-15 | 109 | 537 |
| 110 | INC-000747 | MACH-04 | MACH-11 | 110 | 747 |
| 111 | INC-000749 | MACH-05 | MACH-09 | 111 | 749 |
| 112 | INC-000779 | MACH-09 | MACH-03 | 112 | 779 |
| 113 | INC-000865 | MACH-07 | MACH-13 | 113 | 865 |
| 114 | INC-000868 | MACH-12 | MACH-09 | 114 | 868 |
| 115 | INC-000875 | MACH-05 | MACH-11 | 115 | 875 |

## 5. Réémissions IoT (SIL-DEDUP-01)
| indicateur | valeur |
|---|---|
| groupes_multiples | 1340 |
| groupes_par_taille | {"2": 1334, "3": 6} |
| reemissions_ecartees | 1346 |
| copies_exactes | 0 |
| reemissions_valeurs_differentes | 1340 |
| groupes_ou_la_mesure_differe | {"temperature_c": 1304, "pressure_bar": 1303, "voltage_mean_v": 1312, "rotation_mean_rpm": 1300, "pieces_produced": 0} |
| derniere_emission_moins_complete | 3 |
| ecart_positions_premiere_derniere | {"1": 1334, "2": 6} |

La dernière émission reçue est retenue **même lorsqu'elle est moins complète** qu'une émission antérieure (aucun mélange de lignes).

## 6. Valeurs manquantes
### Cellules vides (relevé reçu, mesure absente) et zéros conservés
| variable | observations | cellules_vides | part_vide_pct | zeros_conserves |
|---|---|---|---|---|
| temperature_c | 134280 | 883 | 0,658 | 0 |
| pressure_bar | 134280 | 982 | 0,731 | 0 |
| voltage_mean_v | 134280 | 0 | 0 | 0 |
| rotation_mean_rpm | 134280 | 949 | 0,707 | 0 |
| pieces_produced | 134280 | 0 | 0 | 270 |

### Heures sans aucun relevé (grille horaire du lot)
| machine_code | heures_attendues | heures_observees | heures_sans_releve | premiere_heure_manquante |
|---|---|---|---|---|
| MACH-01 | 8952 | 8952 | 0 | NaT |
| MACH-02 | 8952 | 8952 | 0 | NaT |
| MACH-03 | 8952 | 8952 | 0 | NaT |
| MACH-04 | 8952 | 8952 | 0 | NaT |
| MACH-05 | 8952 | 8952 | 0 | NaT |
| MACH-06 | 8952 | 8952 | 0 | NaT |
| MACH-07 | 8952 | 8952 | 0 | NaT |
| MACH-08 | 8952 | 8952 | 0 | NaT |
| MACH-09 | 8952 | 8952 | 0 | NaT |
| MACH-10 | 8952 | 8952 | 0 | NaT |
| MACH-11 | 8952 | 8952 | 0 | NaT |
| MACH-12 | 8952 | 8952 | 0 | NaT |
| MACH-13 | 8952 | 8952 | 0 | NaT |
| MACH-14 | 8952 | 8952 | 0 | NaT |
| MACH-15 | 8952 | 8952 | 0 | NaT |

### Séquences d'absence (seuil de 2 h, signification en attente : SIL-MISS-11)
| variable | sequences | duree_max_heures | sequences_plus_de_2h |
|---|---|---|---|
| pressure_bar | 126 | 12 | 126 |
| rotation_mean_rpm | 123 | 12 | 123 |
| temperature_c | 115 | 15 | 115 |

## 7. Valeurs invalides et atypiques (détection seulement)
| regle | detection | observations |
|---|---|---|
| SIL-ATY-01 | temperature_c sentinelle ['9999'] | 0 |
| SIL-ATY-02 | temperature_c < 0 | 0 |
| SIL-ATY-02 | pressure_bar < 0 | 0 |
| SIL-ATY-02 | voltage_mean_v < 0 | 0 |
| SIL-ATY-02 | rotation_mean_rpm < 0 | 0 |
| SIL-ATY-02 | pieces_produced < 0 | 0 |
| SIL-MISS-10 | temperature_c = 0 (invalide, conservé) | 0 |
| SIL-ATY-03 | temperature_c < 32 (référence non stricte) | 0 |
| SIL-ATY-03 | temperature_c > 80 (référence non stricte) | 0 |

Le remplacement des valeurs invalides par NULL est **en attente** (SIL-ATY-10) : aucune valeur n'est modifiée.

### Accumulations aux extrêmes observés (constat, sans conclusion)
| variable | minimum | obs_au_minimum | maximum | obs_au_maximum |
|---|---|---|---|---|
| temperature_c | 32 | 2 | 80 | 24 |
| pressure_bar | 160 | 32 | 215,814 | 1 |
| voltage_mean_v | 220,900 | 1 | 242 | 12 |
| rotation_mean_rpm | 1 100 | 27 | 1 900 | 92 |
| pieces_produced | 0 | 270 | 114 | 2 |

Plusieurs extrêmes sont des valeurs rondes atteintes de nombreuses fois : une saturation de la plage des capteurs est possible, **à confirmer par le métier**.

### Température (°C) par modèle — bornes IQR descriptives
| model | n | valeurs_vides | machines | min | q1 | mediane | q3 | max | iqr | borne_basse | borne_haute | sous_borne | sur_borne |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| InduPress-X1 | 17775 | 129 | 2 | 36,068 | 48,049 | 52,218 | 55,600 | 79,822 | 7,551 | 36,722 | 66,927 | 2 | 36 |
| InduPress-X2 | 62194 | 470 | 7 | 32 | 44,350 | 47,830 | 51,634 | 80 | 7,284 | 33,424 | 62,560 | 13 | 168 |
| InduPress-X3 | 26729 | 127 | 3 | 33,575 | 44,225 | 48,212 | 52,205 | 80 | 7,980 | 32,255 | 64,175 | 0 | 39 |
| InduPress-Z1 | 26699 | 157 | 3 | 33,105 | 42,545 | 45,975 | 49,831 | 80 | 7,286 | 31,616 | 60,760 | 0 | 50 |

![temperature_c](figures/boxplot_temperature_c_63a50c64.png)

### Pression (bar) par modèle — bornes IQR descriptives
| model | n | valeurs_vides | machines | min | q1 | mediane | q3 | max | iqr | borne_basse | borne_haute | sous_borne | sur_borne |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| InduPress-X1 | 17823 | 81 | 2 | 160 | 198,394 | 199,626 | 200,881 | 213,200 | 2,487 | 194,665 | 204,611 | 317 | 41 |
| InduPress-X2 | 62228 | 436 | 7 | 160 | 198,661 | 199,912 | 201,185 | 212,984 | 2,524 | 194,875 | 204,971 | 496 | 111 |
| InduPress-X3 | 26593 | 263 | 3 | 160 | 198,141 | 199,599 | 201,096 | 211,799 | 2,955 | 193,708 | 205,529 | 285 | 63 |
| InduPress-Z1 | 26654 | 202 | 3 | 160 | 198,920 | 200,142 | 201,478 | 215,814 | 2,558 | 195,084 | 205,315 | 172 | 32 |

![pressure_bar](figures/boxplot_pressure_bar_63a50c64.png)

### Rotation moyenne (tr/min) par modèle — bornes IQR descriptives
| model | n | valeurs_vides | machines | min | q1 | mediane | q3 | max | iqr | borne_basse | borne_haute | sous_borne | sur_borne |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| InduPress-X1 | 17757 | 147 | 2 | 1 100 | 1 596,167 | 1 623,348 | 1 647,567 | 1 900 | 51,400 | 1 519,067 | 1 724,667 | 145 | 58 |
| InduPress-X2 | 62269 | 395 | 7 | 1 100 | 1 559,963 | 1 590,560 | 1 619,526 | 1 900 | 59,563 | 1 470,618 | 1 708,871 | 214 | 152 |
| InduPress-X3 | 26651 | 205 | 3 | 1 100 | 1 543,670 | 1 576,281 | 1 605,570 | 1 900 | 61,900 | 1 450,820 | 1 698,420 | 148 | 101 |
| InduPress-Z1 | 26654 | 202 | 3 | 1 133,106 | 1 555,329 | 1 581,794 | 1 613,332 | 1 900 | 58,003 | 1 468,324 | 1 700,337 | 49 | 68 |

![rotation_mean_rpm](figures/boxplot_rotation_mean_rpm_63a50c64.png)

## 8. Dépassements de la capacité horaire déclarée (conservés, SIL-ATY-04)
| machine_code | model | capacite_horaire | observations | depassements | excedent_max | part_pct |
|---|---|---|---|---|---|---|
| MACH-01 | InduPress-X2 | 48 | 8952 | 2415 | 13 | 26,980 |
| MACH-02 | InduPress-X2 | 50 | 8952 | 2455 | 17 | 27,420 |
| MACH-03 | InduPress-X1 | 88 | 8952 | 2469 | 26 | 27,580 |
| MACH-04 | InduPress-Z1 | 47 | 8952 | 2379 | 14 | 26,580 |
| MACH-05 | InduPress-X2 | 86 | 8952 | 2468 | 26 | 27,570 |
| MACH-06 | InduPress-X3 | 84 | 8952 | 2515 | 26 | 28,090 |
| MACH-07 | InduPress-Z1 | 89 | 8952 | 2470 | 25 | 27,590 |
| MACH-08 | InduPress-X1 | 72 | 8952 | 2451 | 21 | 27,380 |
| MACH-09 | InduPress-X2 | 66 | 8952 | 2505 | 21 | 27,980 |
| MACH-10 | InduPress-X3 | 49 | 8952 | 2337 | 15 | 26,110 |
| MACH-11 | InduPress-X2 | 62 | 8952 | 2522 | 17 | 28,170 |
| MACH-12 | InduPress-Z1 | 52 | 8952 | 2412 | 15 | 26,940 |
| MACH-13 | InduPress-X3 | 57 | 8952 | 2400 | 17 | 26,810 |
| MACH-14 | InduPress-X2 | 74 | 8952 | 2517 | 20 | 28,120 |
| MACH-15 | InduPress-X2 | 64 | 8952 | 2469 | 19 | 27,580 |

## 9. Cas atypique et contexte de 48 h
Cas retenu (choix déterministe) : `MACH-12`, 2025-10-09 02:00 UTC, `temperature_c` = 80,000 — plus grand écart IQR par modèle (2.64 IQR, SIL-ATY-05). Un pic peut être un précurseur de panne : il est conservé.

![contexte 48 h](figures/contexte_48h_63a50c64.png)

## 10. Incidents : nombre d'indicateurs type_* actifs
| indicateurs actifs | incidents |
|---|---|
| 1 | 1230 |
| 2 | 15 |

Plusieurs indicateurs peuvent être actifs (SIL-INC-02). Le cas « aucun indicateur » est en attente (SIL-INC-10).

## 11. Règles en attente (jamais exécutées)
| id | titre | source |
|---|---|---|
| SIL-IMP-01 | Méthodes d'imputation (temps B) | Q-02 |
| SIL-ATY-12 | Bornes de pression, tension et rotation | Q-13 |
| SIL-REF-10 | Traitement d'un identifiant machine inconnu (nouvelle machine) | Q-25 |
