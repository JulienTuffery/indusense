"""Diagnostics Silver (temps A) : absences, réémissions, atypies, capacités.

Ces fonctions DÉCRIVENT les données ; elles ne modifient, ne suppriment et n'imputent
rien. Elles prennent en entrée des DataFrames, quelle que soit leur origine :
- étape 3-A : construction EN MÉMOIRE (dry-run), résultats PROVISOIRES ;
- étape 3-B : tables Silver publiées.

Les seuils viennent de config/silver/rules.yml. Les bornes IQR sont descriptives
(SIL-ATY-05) et ne sont pas des bornes métier.

Usage :
    uv run --env-file .env python -m silver.profile     # diagnostics JSON provisoires
"""
from __future__ import annotations

import sys
from collections import Counter, defaultdict
from dataclasses import dataclass

import numpy as np
import pandas as pd

from silver.rules import RuleSet
from silver.transform import MEASURES, SilverBuild

VARIABLES = (*MEASURES, "pieces_produced")


# ---------------------------------------------------------------------------
# Mise en forme
# ---------------------------------------------------------------------------
def telemetry_frame(build: SilverBuild) -> pd.DataFrame:
    """Observations Silver + attributs machine utiles au diagnostic (mesures en float)."""
    df = pd.DataFrame(build.rows("telemetry"))
    for col in VARIABLES:
        df[col] = pd.to_numeric(df[col].astype(object), errors="raise").astype("Float64")
    df["observed_at_utc"] = pd.to_datetime(df["observed_at_utc"], utc=True)
    machines = pd.DataFrame(build.rows("machine"))[["machine_code", "model", "max_hourly_capacity_pieces"]]
    return (df.merge(machines, on="machine_code", how="left", validate="many_to_one")
              .sort_values(["machine_code", "observed_at_utc"], kind="stable").reset_index(drop=True))


def hourly_grid(df: pd.DataFrame) -> pd.DatetimeIndex:
    """SIL-MISS-03 : grille horaire de la première à la dernière heure du lot."""
    return pd.date_range(df["observed_at_utc"].min(), df["observed_at_utc"].max(), freq="h")


# ---------------------------------------------------------------------------
# Valeurs manquantes
# ---------------------------------------------------------------------------
def missing_values(df: pd.DataFrame) -> pd.DataFrame:
    """Cellules vides (relevé reçu, mesure absente) et zéros, par variable."""
    n = len(df)
    rows = []
    for col in VARIABLES:
        empty = int(df[col].isna().sum())
        rows.append({"variable": col, "observations": n, "cellules_vides": empty,
                     "part_vide_pct": round(100 * empty / n, 3) if n else 0.0,
                     "zeros_conserves": int((df[col] == 0).sum())})
    return pd.DataFrame(rows)


def missing_by_machine(df: pd.DataFrame) -> pd.DataFrame:
    """Cellules vides par machine et par variable."""
    return (df.groupby("machine_code")[list(VARIABLES)].agg(lambda s: int(s.isna().sum()))
              .reset_index())


def hours_without_reading(df: pd.DataFrame) -> pd.DataFrame:
    """SIL-MISS-03 : heures de la grille sans AUCUN relevé, par machine."""
    grid = hourly_grid(df)
    rows = []
    for machine, g in df.groupby("machine_code", sort=True):
        missing = grid.difference(pd.DatetimeIndex(g["observed_at_utc"]))
        rows.append({"machine_code": machine, "heures_attendues": len(grid),
                     "heures_observees": g["observed_at_utc"].nunique(),
                     "heures_sans_releve": len(missing),
                     "premiere_heure_manquante": missing.min() if len(missing) else pd.NaT})
    return pd.DataFrame(rows)


def absence_sequences(df: pd.DataFrame, ruleset: RuleSet) -> pd.DataFrame:
    """SIL-MISS-04 : séquences d'heures consécutives sans valeur, par machine et variable.

    Une heure est « sans valeur » si la cellule est vide OU si l'heure n'a aucun relevé ;
    les deux causes sont comptées séparément. Les séquences de plus de N heures
    (rules.yml) sont signalées ; leur signification reste en attente (SIL-MISS-11).
    """
    threshold = int(ruleset.params("SIL-MISS-04")["duree_max_absence_heures"])
    ruleset.require("SIL-MISS-03")
    grid = hourly_grid(df)
    out = []
    for machine, g in df.groupby("machine_code", sort=True):
        full = g.set_index("observed_at_utc").reindex(grid)
        no_reading = full["machine_code"].isna().to_numpy()
        for col in MEASURES:
            absent = full[col].isna().to_numpy()
            if not absent.any():
                continue
            # bornes des segments consécutifs d'absence
            padded = np.concatenate(([False], absent, [False]))
            starts = np.flatnonzero(~padded[:-1] & padded[1:])
            ends = np.flatnonzero(padded[:-1] & ~padded[1:])        # exclusif
            for s, e in zip(starts, ends):
                length = int(e - s)
                n_hours = int(no_reading[s:e].sum())
                out.append({"machine_code": machine, "variable": col,
                            "debut_utc": grid[s], "fin_utc": grid[e - 1], "duree_heures": length,
                            "cellules_vides": length - n_hours, "heures_sans_releve": n_hours,
                            "depasse_seuil": length > threshold})
    cols = ["machine_code", "variable", "debut_utc", "fin_utc", "duree_heures",
            "cellules_vides", "heures_sans_releve", "depasse_seuil"]
    return pd.DataFrame(out, columns=cols)


def absence_summary(sequences: pd.DataFrame, ruleset: RuleSet) -> pd.DataFrame:
    threshold = int(ruleset.params("SIL-MISS-04")["duree_max_absence_heures"])
    if sequences.empty:
        return pd.DataFrame(columns=["variable", "sequences", "duree_max_heures",
                                     f"sequences_plus_de_{threshold}h"])
    return (sequences.groupby("variable", sort=True)
            .agg(sequences=("duree_heures", "size"), duree_max_heures=("duree_heures", "max"),
                 **{f"sequences_plus_de_{threshold}h": ("depasse_seuil", "sum")})
            .reset_index())


def sequence_length_distribution(sequences: pd.DataFrame) -> pd.DataFrame:
    if sequences.empty:
        return pd.DataFrame(columns=["variable", "duree_heures", "sequences"])
    return (sequences.groupby(["variable", "duree_heures"]).size()
            .rename("sequences").reset_index())


# ---------------------------------------------------------------------------
# Réémissions et copies exactes
# ---------------------------------------------------------------------------
def emission_analysis(bronze_telemetry: list[dict], build: SilverBuild) -> dict:
    """Analyse des groupes à émissions multiples (aucune valeur source restituée).

    copie exacte : toutes les émissions du groupe ont le même row_checksum, donc les
    mêmes valeurs source (machine, horodatage et mesures). réémission différente :
    au moins une mesure diffère. « dernière moins complète » : l'émission retenue a
    plus de mesures vides qu'une émission antérieure (elle est retenue quand même).
    """
    by_index = {r["source_record_index"]: r for r in bronze_telemetry}
    groups: dict[int, list[dict]] = defaultdict(list)
    for p in build.rows("telemetry_provenance"):
        groups[p["telemetry_id"]].append(p)
    multiple = {k: sorted(v, key=lambda p: p["source_record_index"]) for k, v in groups.items() if len(v) > 1}

    def filled(row: dict) -> int:
        return sum(row[c] not in (None, "") for c in VARIABLES)

    exact = differing = last_less_complete = 0
    measure_differs: Counter = Counter()
    gaps = Counter()
    for provs in multiple.values():
        rows = [by_index[p["source_record_index"]] for p in provs]
        if len({p["row_checksum"] for p in provs}) == 1:
            exact += 1
        else:
            differing += 1
        for col in VARIABLES:
            if len({r[col] for r in rows}) > 1:
                measure_differs[col] += 1
        if filled(rows[-1]) < max(filled(r) for r in rows[:-1]):
            last_less_complete += 1
        gaps[provs[-1]["source_record_index"] - provs[0]["source_record_index"]] += 1
    sizes = Counter(len(v) for v in multiple.values())
    return {
        "groupes_multiples": len(multiple),
        "groupes_par_taille": {str(k): v for k, v in sorted(sizes.items())},
        "reemissions_ecartees": sum(len(v) - 1 for v in multiple.values()),
        "copies_exactes": exact,
        "reemissions_valeurs_differentes": differing,
        "groupes_ou_la_mesure_differe": {c: measure_differs.get(c, 0) for c in VARIABLES},
        "derniere_emission_moins_complete": last_less_complete,
        "ecart_positions_premiere_derniere": {str(k): v for k, v in sorted(gaps.items())},
    }


# ---------------------------------------------------------------------------
# Atypies et capacités
# ---------------------------------------------------------------------------
def invalid_values(df: pd.DataFrame, ruleset: RuleSet) -> pd.DataFrame:
    """SIL-ATY-01 / 02 / 03 : détections (aucune valeur n'est modifiée)."""
    sentinel = ruleset.params("SIL-ATY-01")
    negative = ruleset.params("SIL-ATY-02")
    ref = ruleset.params("SIL-ATY-03")
    var = sentinel["variable"]
    sentinels = [float(v) for v in sentinel["valeurs_sentinelles"]]
    rows = [{"regle": "SIL-ATY-01", "detection": f"{var} sentinelle {sentinel['valeurs_sentinelles']}",
             "observations": int(df[var].isin(sentinels).sum())}]
    for col in negative["variables"]:
        rows.append({"regle": "SIL-ATY-02", "detection": f"{col} < 0", "observations": int((df[col] < 0).sum())})
    for col in ruleset.params("SIL-MISS-10")["variables_zero_invalide"]:
        rows.append({"regle": "SIL-MISS-10", "detection": f"{col} = 0 (invalide, conservé)",
                     "observations": int((df[col] == 0).sum())})
    col = ref["variable"]
    valid = df[col].notna() & ~df[col].isin(sentinels)
    rows.append({"regle": "SIL-ATY-03", "detection": f"{col} < {ref['minimum']} (référence non stricte)",
                 "observations": int((valid & (df[col] < ref["minimum"])).sum())})
    rows.append({"regle": "SIL-ATY-03", "detection": f"{col} > {ref['maximum']} (référence non stricte)",
                 "observations": int((valid & (df[col] > ref["maximum"])).sum())})
    return pd.DataFrame(rows)


def extreme_value_counts(df: pd.DataFrame) -> pd.DataFrame:
    """Nombre d'observations égales au minimum / maximum observé de chaque variable.

    Une accumulation sur une valeur ronde peut signaler une saturation de la plage du
    capteur : c'est un CONSTAT, sans conclusion ni modification (question métier).
    """
    rows = []
    for col in VARIABLES:
        s = df[col].dropna().astype(float)
        rows.append({"variable": col, "minimum": float(s.min()), "obs_au_minimum": int((s == s.min()).sum()),
                     "maximum": float(s.max()), "obs_au_maximum": int((s == s.max()).sum())})
    return pd.DataFrame(rows)


def iqr_by_model(df: pd.DataFrame, variable: str, ruleset: RuleSet) -> pd.DataFrame:
    """SIL-ATY-05 : quartiles et bornes de Tukey par modèle (descriptif)."""
    k = float(ruleset.params("SIL-ATY-05")["coefficient_iqr"])
    rows = []
    for model, g in df.groupby("model", sort=True):
        s = g[variable].dropna().astype(float)
        q1, med, q3 = (float(s.quantile(q)) for q in (0.25, 0.5, 0.75))
        iqr = q3 - q1
        low, high = q1 - k * iqr, q3 + k * iqr
        rows.append({"model": model, "variable": variable, "n": int(s.size),
                     "valeurs_vides": int(g[variable].isna().sum()), "machines": g["machine_code"].nunique(),
                     "min": float(s.min()), "q1": q1, "mediane": med, "q3": q3, "max": float(s.max()),
                     "iqr": iqr, "borne_basse": low, "borne_haute": high,
                     "sous_borne": int((s < low).sum()), "sur_borne": int((s > high).sum())})
    return pd.DataFrame(rows)


def iqr_outliers(df: pd.DataFrame, stats: pd.DataFrame, variable: str) -> pd.DataFrame:
    """Observations hors bornes IQR de leur modèle, avec un score d'écart (en IQR)."""
    b = stats.set_index("model")
    d = df[["machine_code", "model", "observed_at_utc", variable]].dropna(subset=[variable]).copy()
    d["borne_basse"] = d["model"].map(b["borne_basse"])
    d["borne_haute"] = d["model"].map(b["borne_haute"])
    iqr = d["model"].map(b["iqr"]).replace(0, np.nan)
    v = d[variable].astype(float)
    d["ecart_iqr"] = np.maximum(d["borne_basse"] - v, v - d["borne_haute"]) / iqr
    out = d[(v < d["borne_basse"]) | (v > d["borne_haute"])].copy()
    out["variable"] = variable
    return out.rename(columns={variable: "valeur"})


def capacity_overruns(df: pd.DataFrame, ruleset: RuleSet) -> pd.DataFrame:
    """SIL-ATY-04 : production horaire au-delà de la capacité déclarée (conservée, légitime)."""
    p = ruleset.params("SIL-ATY-04")
    prod, cap = p["variable_production"], p["capacite_reference"]
    d = df[df[prod].notna() & df[cap].notna()]
    over = d[prod] > d[cap]
    return (d.assign(depassement=over, excedent=(d[prod] - d[cap]).where(over))
              .groupby(["machine_code", "model"], sort=True)
              .agg(capacite_horaire=(cap, "first"), observations=(prod, "size"),
                   depassements=("depassement", "sum"), excedent_max=("excedent", "max"))
              .assign(part_pct=lambda t: (100 * t["depassements"] / t["observations"]).round(2))
              .reset_index())


@dataclass(frozen=True)
class AtypicalCase:
    machine_code: str
    observed_at_utc: pd.Timestamp
    variable: str
    valeur: float
    motif: str


def select_atypical_case(df: pd.DataFrame, ruleset: RuleSet,
                         outliers: dict[str, pd.DataFrame]) -> AtypicalCase | None:
    """Choix DÉTERMINISTE du cas illustré par la courbe des 48 h.

    Priorité : valeur sentinelle, puis mesure négative, puis température hors plage de
    référence, puis plus grand écart IQR (température, pression, rotation). Égalités :
    horodatage le plus ancien, puis code machine.
    """
    sentinel = ruleset.params("SIL-ATY-01")
    var = sentinel["variable"]
    candidates = [
        ("valeur sentinelle (SIL-ATY-01)", var, df[var].isin([float(v) for v in sentinel["valeurs_sentinelles"]])),
        *((f"mesure négative (SIL-ATY-02)", c, df[c] < 0) for c in MEASURES),
    ]
    ref = ruleset.params("SIL-ATY-03")
    candidates.append(("hors plage de référence (SIL-ATY-03)", ref["variable"],
                       (df[ref["variable"]] < ref["minimum"]) | (df[ref["variable"]] > ref["maximum"])))
    for motif, col, mask in candidates:
        hit = df[mask.fillna(False)].sort_values(["observed_at_utc", "machine_code"])
        if len(hit):
            r = hit.iloc[0]
            return AtypicalCase(r["machine_code"], r["observed_at_utc"], col, float(r[col]), motif)
    for col in ruleset.params("SIL-ATY-05")["variables"]:
        o = outliers.get(col)
        if o is not None and len(o):
            r = o.sort_values(["ecart_iqr", "observed_at_utc", "machine_code"],
                              ascending=[False, True, True]).iloc[0]
            return AtypicalCase(r["machine_code"], r["observed_at_utc"], col, float(r["valeur"]),
                                f"plus grand écart IQR par modèle ({r['ecart_iqr']:.2f} IQR, SIL-ATY-05)")
    return None


def context_window(df: pd.DataFrame, case: AtypicalCase, hours: int) -> pd.DataFrame:
    """Les `hours` heures précédant le cas, et le cas lui-même (grille horaire complète)."""
    start = case.observed_at_utc - pd.Timedelta(hours=hours)
    grid = pd.date_range(start, case.observed_at_utc, freq="h")
    g = df[df["machine_code"] == case.machine_code].set_index("observed_at_utc")
    return g.reindex(grid).rename_axis("observed_at_utc").reset_index()


# ---------------------------------------------------------------------------
# Profil complet
# ---------------------------------------------------------------------------
@dataclass
class Profile:
    telemetry: pd.DataFrame
    missing: pd.DataFrame
    missing_by_machine: pd.DataFrame
    hours_without_reading: pd.DataFrame
    sequences: pd.DataFrame
    sequences_summary: pd.DataFrame
    emissions: dict
    invalid: pd.DataFrame
    extremes: pd.DataFrame
    iqr: dict[str, pd.DataFrame]
    outliers: dict[str, pd.DataFrame]
    capacity: pd.DataFrame
    case: AtypicalCase | None
    case_window: pd.DataFrame | None
    incidents_types: dict


def incident_type_counts(build: SilverBuild) -> dict:
    """Nombre d'indicateurs type_* actifs par incident (SIL-INC-02 ; cas 0 en attente : SIL-INC-10)."""
    from silver.models import INCIDENT_TYPE_COLUMNS
    counts = Counter(sum(bool(i[c]) for c in INCIDENT_TYPE_COLUMNS) for i in build.rows("incident"))
    return {str(k): v for k, v in sorted(counts.items())}


def profile_build(build: SilverBuild, bronze_telemetry: list[dict], ruleset: RuleSet) -> Profile:
    df = telemetry_frame(build)
    seqs = absence_sequences(df, ruleset)
    iqr = {v: iqr_by_model(df, v, ruleset) for v in ruleset.params("SIL-ATY-05")["variables"]}
    outliers = {v: iqr_outliers(df, s, v) for v, s in iqr.items()}
    case = select_atypical_case(df, ruleset, outliers)
    hours = int(ruleset.params("SIL-ATY-05")["fenetre_contexte_heures"])
    return Profile(
        telemetry=df, missing=missing_values(df), missing_by_machine=missing_by_machine(df),
        hours_without_reading=hours_without_reading(df), sequences=seqs,
        sequences_summary=absence_summary(seqs, ruleset),
        emissions=emission_analysis(bronze_telemetry, build), invalid=invalid_values(df, ruleset), extremes=extreme_value_counts(df),
        iqr=iqr, outliers=outliers, capacity=capacity_overruns(df, ruleset), case=case,
        case_window=context_window(df, case, hours) if case else None,
        incidents_types=incident_type_counts(build),
    )


def main(argv: list[str] | None = None) -> int:
    from silver.build import run_dry_run
    from silver.report import write_profile_artifacts
    dry = run_dry_run()
    if not dry.build.ok:
        print("Construction en mémoire invalide : diagnostic interrompu (voir make silver-check).")
        return 1
    profile = profile_build(dry.build, dry.bronze.rows["telemetry"], dry.ruleset)
    for path in write_profile_artifacts(dry, profile):
        print(f"Artefact provisoire : {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
