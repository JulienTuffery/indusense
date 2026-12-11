"""Temps B : éligibilité à l'imputation et simulations FICTIVES (aucune mesure Silver modifiée).

Usage :
    uv run --env-file .env python -m silver.imputation    # analyse d'éligibilité + artefacts temps_b

Politique validée (config/silver/politique_imputation.md, SIL-MISS-11, SIL-ATY-10) :
- LOCF causal sur 2 h maximum, uniquement si le fonctionnement de la machine est confirmé ;
- au-delà de 2 h : exclusion du futur entraînement pour les variables nécessaires ;
- machine à l'arrêt : absence sans objet (aucune imputation) ;
- mesures impossibles : plus proche voisin CAUSAL, à évaluer (non appliqué).

Fonctionnement / arrêt (règles de CLASSEMENT, documentées) :
- arrêt confirmé : l'heure chevauche une intervention de maintenance [maintenance_at,
  maintenance_at + duration_hours[. duration_hours est la durée d'INTERVENTION, pas la durée
  totale d'arrêt : l'arrêt peut être plus long, il n'est jamais extrapolé ;
- fonctionnement confirmé : pieces_produced > 0 sur l'heure, hors intervention ;
- indéterminé : sinon (production nulle ou absente, hors intervention).
Rien n'est imputé dans Silver : ce module ne lit qu'en lecture seule et n'écrit que des artefacts.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import sys
from pathlib import Path

import pandas as pd
from sqlalchemy import text

from silver.rules import load_rules

RUN_DIR = Path("artifacts") / "silver" / "silver_run_dfb6acbe"
OUT_DIR = RUN_DIR / "temps_b"
NEEDED_VARIABLES = ("temperature_c", "pressure_bar", "rotation_mean_rpm", "voltage_mean_v")


# ---------------------------------------------------------------------------
# Lecture (lecture seule)
# ---------------------------------------------------------------------------
def load_context(engine) -> tuple[pd.DataFrame, pd.DataFrame]:
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        tel = pd.DataFrame(conn.execute(text(
            "SELECT machine_code, observed_at_utc, pieces_produced, temperature_c, pressure_bar, "
            "voltage_mean_v, rotation_mean_rpm FROM silver.telemetry")).mappings().all())
        mnt = pd.DataFrame(conn.execute(text(
            "SELECT maintenance_id, machine_code, maintenance_at, duration_hours, maintenance_type "
            "FROM silver.maintenance")).mappings().all())
        conn.rollback()
    tel["observed_at_utc"] = pd.to_datetime(tel["observed_at_utc"], utc=True)
    mnt["debut"] = pd.to_datetime(mnt["maintenance_at"], utc=True)
    mnt["fin"] = mnt["debut"] + pd.to_timedelta(mnt["duration_hours"].astype(float), unit="h")
    return tel, mnt


# ---------------------------------------------------------------------------
# Éligibilité des séquences d'absence
# ---------------------------------------------------------------------------
def classify_cells(sequences: pd.DataFrame, tel: pd.DataFrame, mnt: pd.DataFrame) -> pd.DataFrame:
    """Une ligne par cellule absente (machine, heure, variable), avec l'état de la machine."""
    cells = []
    for s in sequences.itertuples():
        for k, h in enumerate(pd.date_range(s.debut_utc, s.fin_utc, freq="h")):
            cells.append({"sequence_id": s.Index, "machine_code": s.machine_code, "variable": s.variable,
                          "heure_utc": h, "duree_sequence_h": s.duree_heures, "rang_dans_sequence": k + 1})
    c = pd.DataFrame(cells)
    pieces = tel.set_index(["machine_code", "observed_at_utc"])["pieces_produced"]
    c["pieces_produced"] = [pieces.get((m, h)) for m, h in zip(c["machine_code"], c["heure_utc"])]
    # chevauchement de [h, h+1[ avec une intervention [debut, fin[ de la même machine
    c["intervention"] = None
    for m in mnt.itertuples():
        hit = ((c["machine_code"] == m.machine_code) & (c["heure_utc"] < m.fin)
               & (c["heure_utc"] + pd.Timedelta(hours=1) > m.debut))
        c.loc[hit, "intervention"] = m.maintenance_id
    c["etat_machine"] = "indetermine"
    c.loc[c["pieces_produced"].fillna(0) > 0, "etat_machine"] = "fonctionnement_confirme"
    c.loc[c["intervention"].notna(), "etat_machine"] = "arret_confirme_intervention"
    return c


def eligibility(sequences: pd.DataFrame, cells: pd.DataFrame, tel: pd.DataFrame, max_gap: int) -> pd.DataFrame:
    """Décision par séquence (aucune imputation réalisée)."""
    tel_idx = tel.set_index(["machine_code", "observed_at_utc"])
    out = []
    for sid, s in sequences.iterrows():
        cs = cells[cells["sequence_id"] == sid]
        states = set(cs["etat_machine"])
        prev = tel_idx[s["variable"]].get((s["machine_code"], s["debut_utc"] - pd.Timedelta(hours=1)))
        has_prev = prev is not None and not pd.isna(prev)
        if states == {"arret_confirme_intervention"}:
            decision = "sans objet (arrêt confirmé)"
        elif s["duree_heures"] <= max_gap and states == {"fonctionnement_confirme"} and has_prev:
            decision = "éligible LOCF causal"
        elif s["duree_heures"] > max_gap:
            decision = "exclusion du futur entraînement (absence longue)"
        else:
            decision = "non éligible (fonctionnement non confirmé ou pas de valeur antérieure)"
        out.append({"sequence_id": sid, "machine_code": s["machine_code"], "variable": s["variable"],
                    "debut_utc": s["debut_utc"], "duree_heures": s["duree_heures"],
                    "heures_fonctionnement_confirme": int((cs["etat_machine"] == "fonctionnement_confirme").sum()),
                    "heures_indeterminees": int((cs["etat_machine"] == "indetermine").sum()),
                    "heures_arret_intervention": int((cs["etat_machine"] == "arret_confirme_intervention").sum()),
                    "valeur_anterieure_disponible": bool(has_prev), "decision": decision})
    return pd.DataFrame(out)


def exclusion_counts(cells: pd.DataFrame, decisions: pd.DataFrame, n_rows: int) -> dict:
    """Cellules et lignes (machine, heure) potentiellement exclues, SANS double comptage."""
    excl_seq = set(decisions.loc[decisions["decision"].str.startswith("exclusion"), "sequence_id"])
    ex = cells[cells["sequence_id"].isin(excl_seq) & (cells["etat_machine"] != "arret_confirme_intervention")]
    rows = ex[["machine_code", "heure_utc"]].drop_duplicates()
    return {
        "sequences": int(len(decisions)),
        "decisions": decisions["decision"].value_counts().to_dict(),
        "cellules_absentes": int(len(cells)),
        "cellules_par_etat_machine": cells["etat_machine"].value_counts().to_dict(),
        "cellules_potentiellement_exclues": int(len(ex)),
        "lignes_potentiellement_exclues_distinctes": int(len(rows)),
        "lignes_silver": n_rows,
        "part_lignes_exclues_pct": round(100 * len(rows) / n_rows, 3),
        "lignes_avec_plusieurs_variables_absentes": int(
            (ex.groupby(["machine_code", "heure_utc"])["variable"].nunique() > 1).sum()),
    }


# ---------------------------------------------------------------------------
# Simulations FICTIVES (pédagogiques ; jamais appliquées aux données Silver)
# ---------------------------------------------------------------------------
def simulate_locf(values: list[float | None], max_gap: int, running: list[bool]) -> list[dict]:
    """LOCF causal : n'utilise que le passé ; au plus max_gap heures ; fonctionnement requis."""
    out, last, gap = [], None, 0
    for v, run in zip(values, running):
        if v is not None:
            last, gap = v, 0
            out.append((v, v, False, "observée", ""))
            continue
        gap += 1
        if not run:
            out.append((None, None, True, "aucune", "machine à l'arrêt : absence sans objet"))
        elif last is not None and gap <= max_gap:
            out.append((None, last, True, "LOCF causal", f"écart {gap} h ≤ {max_gap} h, fonctionnement confirmé"))
        else:
            out.append((None, None, True, "aucune", f"écart {gap} h > {max_gap} h : exclusion entraînement"))
    return [dict(zip(("valeur_originale", "estimation", "was_missing", "methode", "motif"), o)) for o in out]


def simulate_retrospective_interpolation(values: list[float | None]) -> list[dict]:
    """Interpolation linéaire RÉTROSPECTIVE : utilise la valeur future, donc INTERDITE pour
    l'entraînement et le temps réel (fuite d'information) ; analyse a posteriori seulement."""
    s = pd.Series(values, dtype="float")
    est = s.interpolate(method="linear", limit_area="inside")
    return [{"valeur_originale": None if pd.isna(o) else o, "estimation": None if pd.isna(e) else round(e, 3),
             "was_missing": bool(pd.isna(o)), "methode": "observée" if not pd.isna(o) else "interpolation rétrospective",
             "motif": "" if not pd.isna(o) else "utilise la valeur suivante : analyse a posteriori uniquement"}
            for o, e in zip(s, est)]


def decisions_table(ruleset) -> pd.DataFrame:
    """Table des décisions d'imputation (variable, usage, groupe, max_gap, méthode, version, validateur, statut)."""
    locf, nn = ruleset.get("SIL-MISS-11"), ruleset.get("SIL-ATY-10")
    gap = locf.parametres["duree_max_heures"]
    rows = []
    for var in NEEDED_VARIABLES:
        rows += [
            {"variable": var, "usage": "futur entraînement", "groupe": "machine_code",
             "max_gap_h": gap, "methode": "LOCF causal si fonctionnement confirmé", "regle": locf.id,
             "version": locf.version, "validateur": locf.validateur, "statut": "VALIDEE - non appliquée (temps B)"},
            {"variable": var, "usage": "futur entraînement", "groupe": "machine_code",
             "max_gap_h": f"> {gap}", "methode": "exclusion de la ligne (absence longue)", "regle": locf.id,
             "version": locf.version, "validateur": locf.validateur, "statut": "VALIDEE - non appliquée (temps B)"},
            {"variable": var, "usage": "tous", "groupe": "machine_code", "max_gap_h": "—",
             "methode": "aucune (arrêt confirmé : absence sans objet)", "regle": locf.id,
             "version": locf.version, "validateur": locf.validateur, "statut": "VALIDEE"},
        ]
    for var in ("temperature_c", *NEEDED_VARIABLES[1:]):
        rows.append({"variable": var, "usage": "futur entraînement", "groupe": "machine_code", "max_gap_h": gap,
                     "methode": "plus proche voisin causal (mesures impossibles : 9999, négatives, température 0)",
                     "regle": nn.id, "version": nn.version, "validateur": nn.validateur,
                     "statut": "À ÉVALUER - non appliquée"})
    rows.append({"variable": "pieces_produced", "usage": "tous", "groupe": "—", "max_gap_h": "—",
                 "methode": "aucune (0 absence ; zéros conservés)", "regle": "SIL-MISS-02",
                 "version": 1, "validateur": ruleset.get("SIL-MISS-02").validateur, "statut": "VALIDEE"})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# Artefacts et manifeste
# ---------------------------------------------------------------------------
def refresh_manifest(run_dir: Path = RUN_DIR) -> Path:
    """Complète le manifeste existant : empreinte SHA-256 de TOUS les artefacts du répertoire."""
    path = run_dir / "manifeste.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    known = {a["fichier"]: a.get("description", "") for a in manifest["artefacts"]}
    descriptions = {
        "temps_b/eligibilite_sequences.csv": "Temps B : décision d'éligibilité par séquence d'absence (aucune imputation)",
        "temps_b/cellules_absentes.csv": "Temps B : état machine de chaque cellule absente",
        "temps_b/synthese_eligibilite.json": "Temps B : comptages sans double comptage",
        "temps_b/decisions_imputation.csv": "Temps B : table des décisions d'imputation",
    }
    files = sorted(p for p in run_dir.rglob("*") if p.is_file() and p.name != "manifeste.json")
    manifest["artefacts"] = [{"fichier": p.relative_to(run_dir).as_posix(), "octets": p.stat().st_size,
                              "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                              "description": descriptions.get(p.relative_to(run_dir).as_posix(),
                                                              known.get(p.relative_to(run_dir).as_posix(), ""))}
                             for p in files]
    manifest["temps_b"] = {"imputation_realisee": False, "mesures_originales_modifiees": False,
                           "politique": "config/silver/politique_imputation.md"}
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def run_analysis(engine) -> dict:
    ruleset = load_rules()
    max_gap = int(ruleset.get("SIL-MISS-11").parametres["duree_max_heures"])
    seq = pd.read_csv(RUN_DIR / "registre_absences.csv", parse_dates=["debut_utc", "fin_utc"])
    tel, mnt = load_context(engine)
    cells = classify_cells(seq, tel, mnt)
    dec = eligibility(seq, cells, tel, max_gap)
    counts = exclusion_counts(cells, dec, len(tel))
    return {"sequences": seq, "cells": cells, "decisions": dec, "counts": counts,
            "table": decisions_table(ruleset), "max_gap": max_gap}


def write_artifacts(res: dict) -> list[Path]:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    paths = [OUT_DIR / "eligibilite_sequences.csv", OUT_DIR / "cellules_absentes.csv",
             OUT_DIR / "decisions_imputation.csv", OUT_DIR / "synthese_eligibilite.json"]
    res["decisions"].to_csv(paths[0], index=False, encoding="utf-8")
    res["cells"].drop(columns=["pieces_produced"]).to_csv(paths[1], index=False, encoding="utf-8")
    res["table"].to_csv(paths[2], index=False, encoding="utf-8")
    paths[3].write_text(json.dumps({"nature": "Temps B - analyse d'éligibilité, AUCUNE imputation",
                                    **res["counts"]}, ensure_ascii=False, indent=2, default=str) + "\n",
                        encoding="utf-8")
    return paths + [refresh_manifest()]


def main(argv: list[str] | None = None) -> int:
    from silver.source import make_engine
    res = run_analysis(make_engine())
    print(json.dumps(res["counts"], ensure_ascii=False, indent=1, default=str))
    for p in write_artifacts(res):
        print("Artefact :", p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
