"""Rapports et figures de diagnostic Silver.

À l'étape 3-A, tous les artefacts sont PROVISOIRES : ils décrivent une construction
EN MÉMOIRE (dry-run) et sont écrits dans artifacts/silver/provisoire/. Ils ne sont pas
les artefacts définitifs d'une construction Silver en base (étape 3-B).

Usage :
    uv run --env-file .env python -m silver.report    # rapport Markdown + figures provisoires
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import matplotlib

if "ipykernel" not in sys.modules:
    matplotlib.use("Agg")   # ligne de commande : rendu sans affichage ; le Notebook garde son backend
import matplotlib.pyplot as plt
import pandas as pd

from silver.profile import Profile
from silver.rules import rules_table
from silver.transform import volumes

PROVISIONAL_DIR = Path("artifacts") / "silver" / "provisoire"
BANNER = "PROVISOIRE - dry-run en mémoire, aucune construction Silver en base"

# Palette (référence dataviz) : une seule série par graphique -> une seule teinte
SERIES = "#257de0"
TEXT = "#191919"
TEXT_2 = "#666666"
GRID = "#e6e6e6"
LABELS = {"temperature_c": "Température (°C)", "pressure_bar": "Pression (bar)",
          "rotation_mean_rpm": "Rotation moyenne (tr/min)", "voltage_mean_v": "Tension moyenne (V)"}


def _fr(x: float, digits: int = 1) -> str:
    return f"{x:,.{digits}f}".replace(",", " ").replace(".", ",")


def _style(ax) -> None:
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(TEXT_2)
    ax.tick_params(colors=TEXT_2, labelcolor=TEXT)


# ---------------------------------------------------------------------------
# Figures
# ---------------------------------------------------------------------------
def plot_boxplot_by_model(profile: Profile, variable: str, batch_id: str):
    """Boxplot par modèle : effectif sous chaque boîte, bornes IQR en tirets."""
    df, stats = profile.telemetry, profile.iqr[variable]
    models = list(stats["model"])
    data = [df.loc[df["model"] == m, variable].dropna().astype(float).to_numpy() for m in models]
    fig, ax = plt.subplots(figsize=(8, 4.8), dpi=110)
    ax.boxplot(data, whis=1.5, widths=0.5, patch_artist=True,
               boxprops={"facecolor": "#d3e5f9", "edgecolor": SERIES, "linewidth": 1.5},
               medianprops={"color": SERIES, "linewidth": 2},
               whiskerprops={"color": SERIES, "linewidth": 1.2}, capprops={"color": SERIES, "linewidth": 1.2},
               flierprops={"marker": "o", "markersize": 2.5, "markerfacecolor": TEXT_2,
                           "markeredgewidth": 0, "alpha": 0.5})
    for i, row in enumerate(stats.itertuples(), start=1):
        for bound in (row.borne_basse, row.borne_haute):
            ax.hlines(bound, i - 0.32, i + 0.32, colors=TEXT_2, linestyles=(0, (3, 2)), linewidth=1)
        ax.annotate(f"{_fr(row.borne_haute)}", (i + 0.34, row.borne_haute), fontsize=7.5,
                    color=TEXT_2, va="center")
        ax.annotate(f"{_fr(row.borne_basse)}", (i + 0.34, row.borne_basse), fontsize=7.5,
                    color=TEXT_2, va="center")
    ax.set_xticks(range(1, len(models) + 1),
                  [f"{m}\nn = {_fr(n, 0)}\n({row.machines} machines)"
                   for m, n, row in zip(models, stats["n"], stats.itertuples())], fontsize=8.5)
    ax.set_ylabel(LABELS.get(variable, variable), color=TEXT)
    _style(ax)
    fig.suptitle(f"{LABELS.get(variable, variable)} par modèle de machine", x=0.01, ha="left",
                 fontsize=12, color=TEXT)
    ax.set_title("Tirets : bornes IQR (Q1 − 1,5 IQR ; Q3 + 1,5 IQR), descriptives, pas des bornes métier.\n"
                 f"{BANNER} — lot {batch_id[:8]}", loc="left", fontsize=8, color=TEXT_2)
    fig.tight_layout()
    return fig


def plot_context_48h(profile: Profile, batch_id: str, hours: int = 48):
    """Les heures précédant le cas atypique : une petite figure par variable (pas de double axe)."""
    case, w = profile.case, profile.case_window
    variables = ("temperature_c", "pressure_bar", "rotation_mean_rpm")
    fig, axes = plt.subplots(len(variables), 1, figsize=(8, 6.4), dpi=110, sharex=True)
    for ax, var in zip(axes, variables):
        s = w[var].astype(float)
        ax.plot(w["observed_at_utc"], s, color=SERIES, linewidth=2, marker="o", markersize=3)
        missing = w.loc[s.isna(), "observed_at_utc"]
        for t in missing:
            ax.axvspan(t - pd.Timedelta(minutes=30), t + pd.Timedelta(minutes=30), color=GRID, zorder=0)
        ax.axvline(case.observed_at_utc, color=TEXT_2, linestyle=(0, (3, 2)), linewidth=1)
        ax.set_ylabel(LABELS[var], fontsize=8.5, color=TEXT)
        _style(ax)
        if var == case.variable:
            ax.annotate(f"cas : {case.valeur:g}".replace(".", ","), (case.observed_at_utc, case.valeur),
                        xytext=(-8, 0), textcoords="offset points", ha="right", va="center",
                        fontsize=8.5, color=TEXT)
    axes[-1].set_xlabel("Heure (UTC)", color=TEXT)
    fig.autofmt_xdate()
    fig.suptitle(f"{case.machine_code} : les {hours} h précédant le cas du "
                 f"{case.observed_at_utc:%Y-%m-%d %H:%M} UTC", x=0.01, ha="left", fontsize=12, color=TEXT)
    axes[0].set_title(f"Motif : {case.motif}.\nBandes grises : heure sans valeur. Valeurs conservées, non corrigées.\n"
                      f"{BANNER} — lot {batch_id[:8]}", loc="left", fontsize=8, color=TEXT_2)
    fig.tight_layout()
    return fig


# ---------------------------------------------------------------------------
# Rapport Markdown
# ---------------------------------------------------------------------------
def md_table(df: pd.DataFrame | list[dict]) -> str:
    df = pd.DataFrame(df)
    if df.empty:
        return "_Aucune ligne._\n"

    def cell(v) -> str:
        if isinstance(v, float):
            return _fr(v, 3) if v != int(v) else _fr(v, 0)
        if isinstance(v, pd.Timestamp):
            return f"{v:%Y-%m-%d %H:%M} UTC"
        return str(v).replace("|", "\\|")
    head = "| " + " | ".join(map(str, df.columns)) + " |\n|" + "---|" * len(df.columns) + "\n"
    return head + "".join("| " + " | ".join(cell(v) for v in row) + " |\n" for row in df.itertuples(index=False))


def render_markdown(dry, profile: Profile, figures: dict[str, str]) -> str:
    b, rs = dry.build, dry.ruleset
    failed = [i for i in b.invariants if not i["ok"]]
    pending = [r for r in rules_table(rs) if r["statut"] == "EN_ATTENTE"]
    active = [r for r in rules_table(rs) if r["statut"] == "VALIDEE" and r["active"]]
    corr = pd.DataFrame(b.rows("maintenance_machine_correction"))
    threshold = rs.params("SIL-MISS-04")["duree_max_absence_heures"]
    parts = [
        f"# Diagnostic Silver PROVISOIRE — lot `{b.batch_id}`\n",
        f"> **{BANNER}.** Ce rapport décrit une construction réalisée en mémoire à partir du lot "
        "Bronze lu en lecture seule. Ce n'est **pas** l'artefact définitif d'une construction Silver "
        "(étape 3-B). Aucune imputation, aucune suppression, aucun label de panne.\n",
        f"- Règles : `{b.rules_version}` (SHA-256 `{b.rules_sha256}`)\n"
        f"- Construction en mémoire : **{'valide' if b.ok else 'INVALIDE'}** — "
        f"{len(b.invariants) - len(failed)}/{len(b.invariants)} invariants conformes, "
        f"{len(b.issues)} anomalie(s) bloquante(s)\n",
        "## 1. Volumes Silver prévisionnels\n",
        md_table([{"indicateur": k, "valeur": v, "attendu (rules.yml)": rs.expected_volumes.get(k, "—")}
                  for k, v in volumes(b).items()]),
        "\n## 2. Rapprochement Bronze ↔ Silver\n", md_table(b.reconciliation),
        "\n## 3. Règles appliquées\n",
        md_table([{k: r[k] for k in ("id", "version", "type", "titre", "validateur")} for r in active]),
        "\n### Journal des transformations\n",
        md_table([{"règle": e.rule_ref, "table": e.table, "action": e.action, "nombre": e.count}
                  for e in b.journal.entries]),
        "\n## 4. Corrections de machine des maintenances (SIL-MNT-01)\n",
        f"{len(corr)} maintenance(s) corrigée(s) : la machine de l'incident associé fait foi. "
        "Bronze est inchangé ; les références Bronze des deux sources sont conservées.\n\n",
        md_table(corr[["maintenance_id", "related_incident_id", "original_machine_code", "corrected_machine_code",
                       "maintenance_source_record_index", "incident_source_record_index"]]
                 .rename(columns={"maintenance_source_record_index": "position Bronze maintenance",
                                  "incident_source_record_index": "position Bronze incident"})
                 if len(corr) else corr),
        "\n## 5. Réémissions IoT (SIL-DEDUP-01)\n",
        md_table([{"indicateur": k, "valeur": json.dumps(v, ensure_ascii=False) if isinstance(v, dict) else v}
                  for k, v in profile.emissions.items()]),
        "\nLa dernière émission reçue est retenue **même lorsqu'elle est moins complète** qu'une émission "
        "antérieure (aucun mélange de lignes).\n",
        "\n## 6. Valeurs manquantes\n",
        "### Cellules vides (relevé reçu, mesure absente) et zéros conservés\n", md_table(profile.missing),
        "\n### Heures sans aucun relevé (grille horaire du lot)\n", md_table(profile.hours_without_reading),
        f"\n### Séquences d'absence (seuil de {threshold} h, signification en attente : SIL-MISS-11)\n",
        md_table(profile.sequences_summary),
        "\n## 7. Valeurs invalides et atypiques (détection seulement)\n", md_table(profile.invalid),
        "\nLe remplacement des valeurs invalides par NULL est **en attente** (SIL-ATY-10) : aucune valeur "
        "n'est modifiée.\n",
        "\n### Accumulations aux extrêmes observés (constat, sans conclusion)\n", md_table(profile.extremes),
        "\nPlusieurs extrêmes sont des valeurs rondes atteintes de nombreuses fois : une saturation de la "
        "plage des capteurs est possible, **à confirmer par le métier**.\n",
    ]
    for var, stats in profile.iqr.items():
        parts += [f"\n### {LABELS[var]} par modèle — bornes IQR descriptives\n",
                  md_table(stats.drop(columns=["variable"])),
                  f"\n![{var}]({figures.get(var, '')})\n" if var in figures else ""]
    parts += [
        "\n## 8. Dépassements de la capacité horaire déclarée (conservés, SIL-ATY-04)\n",
        md_table(profile.capacity),
        "\n## 9. Cas atypique et contexte de 48 h\n",
        (f"Cas retenu (choix déterministe) : `{profile.case.machine_code}`, "
         f"{profile.case.observed_at_utc:%Y-%m-%d %H:%M} UTC, `{profile.case.variable}` = "
         f"{_fr(profile.case.valeur, 3)} — {profile.case.motif}. Un pic peut être un précurseur de panne : "
         "il est conservé.\n" if profile.case else "Aucun cas atypique détecté.\n"),
        f"\n![contexte 48 h]({figures['contexte_48h']})\n" if "contexte_48h" in figures else "",
        "\n## 10. Incidents : nombre d'indicateurs type_* actifs\n",
        md_table([{"indicateurs actifs": k, "incidents": v} for k, v in profile.incidents_types.items()]),
        "\nPlusieurs indicateurs peuvent être actifs (SIL-INC-02). Le cas « aucun indicateur » est en "
        "attente (SIL-INC-10).\n",
        "\n## 11. Règles en attente (jamais exécutées)\n",
        md_table([{k: r[k] for k in ("id", "titre", "source")} for r in pending]),
    ]
    return "".join(parts)


# ---------------------------------------------------------------------------
# Écriture des artefacts provisoires
# ---------------------------------------------------------------------------
def _json_default(v):
    if isinstance(v, (pd.Timestamp,)):
        return v.isoformat()
    return str(v)


def _write_json(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default) + "\n",
                    encoding="utf-8")
    return path


def write_dry_run_artifacts(dry, out_dir: Path = PROVISIONAL_DIR) -> list[Path]:
    """Résumé du dry-run (volumes, invariants, journal) et journal des corrections."""
    b = dry.build
    paths = [_write_json(out_dir / f"dry_run_{b.batch_id}.json", dry.summary)]
    corr_path = out_dir / f"corrections_maintenance_{b.batch_id}.csv"
    rows = b.rows("maintenance_machine_correction")
    with corr_path.open("w", encoding="utf-8", newline="") as f:
        f.write(f"# {BANNER}\n")
        writer = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ["maintenance_id"])
        writer.writeheader()
        writer.writerows(rows)
    paths.append(corr_path)
    return paths


def profile_payload(dry, profile: Profile) -> dict:
    return {
        "nature": BANNER, "lot_bronze": dry.build.batch_id,
        "regles": {"version": dry.build.rules_version, "sha256": dry.build.rules_sha256},
        "valeurs_manquantes": profile.missing.to_dict("records"),
        "heures_sans_releve": profile.hours_without_reading.to_dict("records"),
        "sequences_absence": profile.sequences_summary.to_dict("records"),
        "reemissions": profile.emissions,
        "valeurs_invalides": profile.invalid.to_dict("records"),
        "accumulations_extremes": profile.extremes.to_dict("records"),
        "distribution_durees_absence": profile.sequences.groupby("duree_heures").size().to_dict()
        if not profile.sequences.empty else {},
        "iqr_par_modele": {v: s.to_dict("records") for v, s in profile.iqr.items()},
        "depassements_capacite": profile.capacity.to_dict("records"),
        "incidents_indicateurs_actifs": profile.incidents_types,
        "cas_atypique": profile.case.__dict__ if profile.case else None,
    }


def write_profile_artifacts(dry, profile: Profile, out_dir: Path = PROVISIONAL_DIR) -> list[Path]:
    b = dry.build
    paths = [_write_json(out_dir / f"diagnostic_{b.batch_id}.json", profile_payload(dry, profile))]
    seq_path = out_dir / f"sequences_absence_{b.batch_id}.csv"
    profile.sequences.to_csv(seq_path, index=False, encoding="utf-8")
    paths.append(seq_path)
    return paths


def write_report(dry, profile: Profile, out_dir: Path = PROVISIONAL_DIR) -> list[Path]:
    b = dry.build
    fig_dir = out_dir / "figures"
    fig_dir.mkdir(parents=True, exist_ok=True)
    figures, paths = {}, []
    for var in profile.iqr:
        fig = plot_boxplot_by_model(profile, var, b.batch_id)
        path = fig_dir / f"boxplot_{var}_{b.batch_id[:8]}.png"
        fig.savefig(path)
        plt.close(fig)
        figures[var] = f"figures/{path.name}"
        paths.append(path)
    if profile.case is not None:
        fig = plot_context_48h(profile, b.batch_id)
        path = fig_dir / f"contexte_48h_{b.batch_id[:8]}.png"
        fig.savefig(path)
        plt.close(fig)
        figures["contexte_48h"] = f"figures/{path.name}"
        paths.append(path)
    report = out_dir / f"rapport_diagnostic_{b.batch_id}.md"
    report.write_text(render_markdown(dry, profile, figures), encoding="utf-8")
    return [report, *paths]


def main(argv: list[str] | None = None) -> int:
    import argparse
    from silver.build import run_dry_run
    from silver.profile import profile_build
    parser = argparse.ArgumentParser(description="Rapport Silver")
    parser.add_argument("--source", choices=("memoire", "base"), default="memoire",
                        help="memoire : dry-run provisoire ; base : construction EN_REVUE en base (définitif)")
    args = parser.parse_args(argv)
    if args.source == "base":
        return main_database()
    dry = run_dry_run()
    if not dry.build.ok:
        print("Construction en mémoire invalide : rapport interrompu (voir make silver-check).")
        return 1
    profile = profile_build(dry.build, dry.bronze.rows["telemetry"], dry.ruleset)
    paths = write_dry_run_artifacts(dry) + write_profile_artifacts(dry, profile) + write_report(dry, profile)
    for path in paths:
        print(f"Artefact provisoire : {path}")
    return 0



def main_database() -> int:
    """Artefacts DÉFINITIFS du temps A, calculés depuis les tables Silver en base."""
    global BANNER
    from silver.build import load_database_build
    from silver.profile import profile_build
    from silver.source import make_engine
    dry, run = load_database_build(make_engine())
    BANNER = (f"DÉFINITIF - construction Silver en base, silver_run {run['silver_run_id'][:8]}, "
              f"statut {run['publication_status']}")
    out = Path("artifacts") / "silver" / f"silver_run_{run['silver_run_id'][:8]}"
    profile = profile_build(dry.build, dry.bronze.rows["telemetry"], dry.ruleset)
    paths = (write_profile_artifacts(dry, profile, out) + write_report(dry, profile, out)
             + [_write_json(out / "controles_construction.json",
                            {"nature": BANNER, **run, "construction_valide": dry.build.ok,
                             "volumes": volumes(dry.build), "rapprochement": dry.build.reconciliation,
                             "invariants": [{k: (len(v) if isinstance(v, set) else v) for k, v in i.items()}
                                            for i in dry.build.invariants],
                             "exclusions": dry.build.exclusions, "journal": dry.build.journal.to_list()})])
    corr = out / "corrections_maintenance.csv"
    pd.DataFrame(dry.build.rows("maintenance_machine_correction")).to_csv(corr, index=False, encoding="utf-8")
    paths.append(corr)
    paths += write_registers(dry, profile, out)
    paths.append(write_manifest(out, run, dry))
    failed = [i for i in dry.build.invariants if not i["ok"]]
    print(f"Contrôles : {len(dry.build.invariants) - len(failed)}/{len(dry.build.invariants)} conformes")
    for i in failed:
        print("  ÉCHEC", i["controle"], i["attendu"], i["obtenu"])
    for path in paths:
        print(f"Artefact définitif : {path}")
    return 0 if not failed else 1



# ---------------------------------------------------------------------------
# Registres détaillés et manifeste (livrables du temps A)
# ---------------------------------------------------------------------------
def _csv(df: pd.DataFrame, path: Path) -> Path:
    df.to_csv(path, index=False, encoding="utf-8")
    return path


def reemission_register(dry) -> pd.DataFrame:
    """Une ligne par émission des observations à émissions multiples (aucune valeur source)."""
    from silver.transform import MEASURES
    b = dry.build
    tel = {t["telemetry_id"]: t for t in b.rows("telemetry")}
    raw = {r["source_record_index"]: r for r in dry.bronze.rows["telemetry"]}
    groups: dict[int, list[dict]] = {}
    for p in b.rows("telemetry_provenance"):
        groups.setdefault(p["telemetry_id"], []).append(p)
    rows = []
    for tid, provs in sorted(groups.items()):
        if len(provs) < 2:
            continue
        provs.sort(key=lambda p: p["source_record_index"])
        differ = [c for c in (*MEASURES, "pieces_produced")
                  if len({raw[p["source_record_index"]][c] for p in provs}) > 1]
        exact = len({p["row_checksum"] for p in provs}) == 1
        for p in provs:
            rows.append({"telemetry_id": tid, "machine_code": tel[tid]["machine_code"],
                         "observed_at_utc": tel[tid]["observed_at_utc"].isoformat(),
                         "source_record_index": p["source_record_index"], "emission_rank": p["emission_rank"],
                         "emissions_du_groupe": len(provs), "is_retained": p["is_retained"],
                         "decision": "retenue (dernière reçue)" if p["is_retained"] else "réémission écartée",
                         "copie_exacte": exact, "mesures_differentes": ";".join(differ),
                         "row_checksum": p["row_checksum"], "regle": "SIL-DEDUP-01@v1"})
    return pd.DataFrame(rows)


def atypia_register(profile: Profile, ruleset) -> pd.DataFrame:
    """Une ligne par observation détectée ; action toujours « conservée » (aucune correction)."""
    df = profile.telemetry
    out = []

    def add(mask, regle, nature, variable, reference):
        d = df.loc[mask.fillna(False), ["machine_code", "model", "observed_at_utc", variable]]
        out.append(d.rename(columns={variable: "valeur"}).assign(
            regle=regle, nature=nature, variable=variable, reference=reference, action="conservée"))
    sentinel = ruleset.params("SIL-ATY-01")
    add(df[sentinel["variable"]].isin([float(v) for v in sentinel["valeurs_sentinelles"]]),
        "SIL-ATY-01", "invalide (sentinelle)", sentinel["variable"], "9999")
    for col in ruleset.params("SIL-ATY-02")["variables"]:
        add(df[col] < 0, "SIL-ATY-02", "invalide (négative)", col, "< 0")
    for col in ruleset.params("SIL-MISS-10")["variables_zero_invalide"]:
        add(df[col] == 0, "SIL-MISS-10", "invalide (zéro)", col, "= 0")
    for _, row in profile.extremes.iterrows():
        col = row["variable"]
        if col == "pieces_produced":
            continue
        add((df[col] == row["minimum"]) | (df[col] == row["maximum"]), "SIL-ATY-11",
            "valeur à la borne du capteur (légitime)", col, f"{row['minimum']:g} / {row['maximum']:g}")
    for col, o in profile.outliers.items():
        out.append(o[["machine_code", "model", "observed_at_utc", "valeur"]].assign(
            regle="SIL-ATY-05", nature="hors bornes IQR du modèle (descriptif)", variable=col,
            reference=o["borne_basse"].round(3).astype(str) + " / " + o["borne_haute"].round(3).astype(str),
            action="conservée"))
    cap = df[df["pieces_produced"] > df["max_hourly_capacity_pieces"]]
    out.append(cap[["machine_code", "model", "observed_at_utc", "pieces_produced"]]
               .rename(columns={"pieces_produced": "valeur"})
               .assign(regle="SIL-ATY-04", nature="dépassement de capacité horaire (légitime)",
                       variable="pieces_produced", reference=cap["max_hourly_capacity_pieces"].astype(str),
                       action="conservée"))
    reg = pd.concat(out, ignore_index=True)
    return reg[["regle", "nature", "machine_code", "model", "observed_at_utc", "variable", "valeur",
                "reference", "action"]].sort_values(["regle", "variable", "machine_code", "observed_at_utc"],
                                                     kind="stable")


def transformation_register(dry) -> pd.DataFrame:
    """Une ligne par valeur modifiée ou ligne écartée/exclue, avec la position Bronze source."""
    from silver.transform import MEASURES, Converter
    b, rs = dry.build, dry.ruleset
    conv = Converter(rs)
    rows = []
    raw_tel = {r["source_record_index"]: r for r in dry.bronze.rows["telemetry"]}
    for p in b.rows("telemetry_provenance"):
        r = raw_tel[p["source_record_index"]]
        if not p["is_retained"]:
            rows.append({"regle": "SIL-DEDUP-01@v1", "table": "telemetry", "cle": p["telemetry_id"], "colonne": "*",
                         "source_record_index": p["source_record_index"], "action": "réémission écartée"})
            continue
        for col in (*MEASURES, "pieces_produced"):
            if conv.is_missing(r[col]):
                rows.append({"regle": "SIL-MISS-01@v1", "table": "telemetry", "cle": p["telemetry_id"], "colonne": col,
                             "source_record_index": p["source_record_index"], "action": "absence reconnue -> NULL"})
    raw_inc = {r["source_record_index"]: r for r in dry.bronze.rows["releves_incidents"]}
    shift = {i["incident_id"]: i["shift"] for i in b.rows("incident")}
    for p in b.rows("incident_provenance"):
        if raw_inc[p["source_record_index"]]["shift"] != shift[p["incident_id"]]:
            rows.append({"regle": "SIL-INC-11@v1", "table": "incident", "cle": p["incident_id"], "colonne": "shift",
                         "source_record_index": p["source_record_index"],
                         "action": f"code source {raw_inc[p['source_record_index']]['shift']} -> "
                                   f"{shift[p['incident_id']]} (créneau UTC)"})
    for e in b.exclusions.get("incident", []):
        rows.append({"regle": e["rule_ref"], "table": "incident", "cle": e["incident_id"], "colonne": "*",
                     "source_record_index": e["source_record_index"], "action": "exclu du Silver analytique"})
    for c in b.rows("maintenance_machine_correction"):
        rows.append({"regle": c["rule_ref"], "table": "maintenance", "cle": c["maintenance_id"],
                     "colonne": "machine_code", "source_record_index": c["maintenance_source_record_index"],
                     "action": f"{c['original_machine_code']} -> {c['corrected_machine_code']} "
                               f"(incident {c['related_incident_id']})"})
    raw_mnt = {r["source_record_index"]: r for r in dry.bronze.rows["maintenance"]}
    for p in b.rows("maintenance_provenance"):
        if conv.is_missing(raw_mnt[p["source_record_index"]]["related_incident_id"]):
            rows.append({"regle": "SIL-MISS-01@v1", "table": "maintenance", "cle": p["maintenance_id"],
                         "colonne": "related_incident_id", "source_record_index": p["source_record_index"],
                         "action": "absence reconnue -> NULL"})
    return pd.DataFrame(rows)


def write_registers(dry, profile: Profile, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    seq = profile.sequences.assign(
        regle="SIL-MISS-04@v1",
        traitement_temps_b=lambda d: d["depasse_seuil"].map(
            {True: "au-delà de 2 h : exclusion du futur entraînement si machine en fonctionnement (SIL-MISS-11)",
             False: "LOCF causal <= 2 h si machine en fonctionnement (SIL-MISS-11, temps B)"}),
        imputation_realisee=False)
    return [_csv(reemission_register(dry), out_dir / "registre_reemissions.csv"),
            _csv(atypia_register(profile, dry.ruleset), out_dir / "registre_atypies.csv"),
            _csv(seq, out_dir / "registre_absences.csv"),
            _csv(transformation_register(dry), out_dir / "registre_transformations.csv")]


DESCRIPTIONS = {
    "registre_reemissions.csv": "Registre des réémissions IoT (une ligne par émission des groupes multiples)",
    "registre_atypies.csv": "Registre des atypies (une ligne par observation détectée, toutes conservées)",
    "registre_absences.csv": "Registre des absences (séquences consécutives, aucune imputation)",
    "registre_transformations.csv": "Registre des transformations (valeur modifiée / ligne écartée, position Bronze)",
    "corrections_maintenance.csv": "Journal des 24 corrections de machine (SIL-MNT-01)",
    "controles_construction.json": "Volumes, rapprochement, contrôles, exclusions, journal agrégé",
}


def write_manifest(out_dir: Path, run: dict, dry) -> Path:
    """Manifeste : empreinte SHA-256 de chaque artefact + contexte de construction."""
    import hashlib
    import subprocess
    files = sorted(p for p in out_dir.rglob("*") if p.is_file() and p.name != "manifeste.json")
    try:
        commit = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        commit = None
    manifest = {
        "nature": BANNER, **run, "lot_bronze": dry.build.batch_id,
        "regles": {"version": dry.build.rules_version, "sha256": dry.build.rules_sha256},
        "migrations": ["0001_bronze_initial", "0002_silver_initial", "0003_silver_restricted"],
        "code": {"commit_git": commit, "remarque": "modifications non commitées (aucun commit automatique)"},
        "imputation_realisee": False, "label_panne_produit": False, "donnees_personnelles_brutes": False,
        "artefacts": [{"fichier": p.relative_to(out_dir).as_posix(), "octets": p.stat().st_size,
                       "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                       "description": DESCRIPTIONS.get(p.name, "")} for p in files],
    }
    return _write_json(out_dir / "manifeste.json", manifest)


if __name__ == "__main__":
    sys.exit(main())
