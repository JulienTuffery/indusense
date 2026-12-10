"""Rapport Markdown d'un lot Bronze, construit à partir des données chargées en PostgreSQL.

Usage :
    uv run --env-file .env python -m bronze.report                 # dernier lot SUCCEEDED
    uv run --env-file .env python -m bronze.report --batch-id <id>

Lecture seule : aucune écriture en base. Les valeurs de operator_name, operator_badge
et comment ne sont jamais écrites dans le rapport (seulement des comptages).
"""
import argparse
import json
import os
import sys
import uuid
from pathlib import Path

import pandas as pd
from sqlalchemy import create_engine, text

from bronze.infer import CHECKSUM_VERSION, RULES_VERSION
from bronze.ingest import SOURCES, source_columns
from bronze.models import SCHEMA
from bronze.sources import MASKED_COLUMNS

REPORTS_DIR = Path("artifacts") / "bronze"


def get_database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL absente : lancer avec uv run --env-file .env ...")
    return url


def latest_succeeded_batch(conn) -> str:
    """batch_id du dernier lot SUCCEEDED, selon sa date d'ingestion."""
    batch_id = conn.execute(text(
        f"SELECT batch_id FROM {SCHEMA}.ingestion_batch WHERE status = 'SUCCEEDED' "
        "ORDER BY datetime DESC LIMIT 1")).scalar()
    if batch_id is None:
        raise RuntimeError("aucun lot SUCCEEDED en base")
    return str(batch_id)


def pg_types(conn, table: str) -> dict[str, str]:
    """Type PostgreSQL réel de chaque colonne (information_schema)."""
    rows = conn.execute(text(
        "SELECT column_name, data_type, character_maximum_length, numeric_precision, numeric_scale "
        "FROM information_schema.columns WHERE table_schema = :s AND table_name = :t"),
        {"s": SCHEMA, "t": table})
    types = {}
    for name, data_type, length, precision, scale in rows:
        if data_type == "character" and length:
            data_type = f"character({length})"
        elif data_type == "numeric" and precision:
            data_type = f"numeric({precision},{scale})"
        types[name] = data_type
    return types


def fmt(value) -> str:
    """Nombre lisible pour le Markdown."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "—"
    if isinstance(value, float):
        return f"{value:,.3f}".replace(",", " ")
    return f"{value:,}".replace(",", " ")


def column_stats(df: pd.DataFrame, column: str) -> dict:
    """Statistiques d'un champ source. Moyenne/médiane uniquement pour le sémantique NUMBER."""
    values = df[column]
    present = values.notna() & (values != "")
    stats = {
        "orthogonal": ", ".join(sorted(df[f"{column}__orthogonal"].unique())),
        "semantic": ", ".join(sorted(df[f"{column}__semantic"].unique())),
        "present": int(present.sum()),
        "null": int(values.isna().sum()),
        "empty": int((values == "").sum()),
        "convertible": None, "not_convertible": None,
        "min": None, "max": None, "mean": None, "median": None,
    }
    if stats["semantic"] == "NUMBER":
        numbers = pd.to_numeric(values[present], errors="coerce")   # conversion pour le calcul seulement
        stats["convertible"] = int(numbers.notna().sum())
        stats["not_convertible"] = int(numbers.isna().sum())
        if stats["convertible"]:
            stats.update(min=float(numbers.min()), max=float(numbers.max()),
                         mean=float(numbers.mean()), median=float(numbers.median()))
    return stats


def build_report(conn, batch_id: str) -> tuple[str, dict]:
    """Construit le Markdown et un résumé des contrôles pour un lot."""
    batch = conn.execute(text(
        f"SELECT batch_id, status, datetime, ended_at, total_duration, sources_summary "
        f"FROM {SCHEMA}.ingestion_batch WHERE batch_id = :b"), {"b": batch_id}).one_or_none()
    if batch is None:
        raise RuntimeError(f"lot introuvable : {batch_id}")
    summary = json.loads(batch.sources_summary or "{}")
    # Versions réellement utilisées pour ce lot (enregistrées à l'ingestion), pas celles du code actuel
    rules_used = sorted({v.get("rules_version", "?") for v in summary.values()}) or ["?"]
    checksum_used = sorted({v.get("checksum_version", "?") for v in summary.values()}) or ["?"]
    operator_name_type = conn.execute(text(
        f"SELECT DISTINCT operator_name__orthogonal || ' / ' || operator_name__semantic "
        f"FROM {SCHEMA}.releves_incidents WHERE batch_id = :b"), {"b": batch_id}).scalars().all()

    md = [f"# Rapport Bronze InduSense — lot `{batch.batch_id}`", ""]
    md += ["## Informations générales", "",
           "| Élément | Valeur |", "|---|---|",
           f"| batch_id | `{batch.batch_id}` |",
           f"| Statut | **{batch.status}** |",
           f"| Début (UTC) | {batch.datetime.isoformat()} |",
           f"| Fin (UTC) | {batch.ended_at.isoformat() if batch.ended_at else '—'} |",
           f"| Durée totale | {batch.total_duration} s |",
           f"| Version de checksum (lot) | `{', '.join(checksum_used)}` |",
           f"| Version des règles de typage (lot) | `{', '.join(rules_used)}` |",
           f"| Version des règles du code actuel | `{RULES_VERSION}` (checksum `{CHECKSUM_VERSION}`) |", ""]
    if rules_used != [RULES_VERSION]:
        md += [f"> ⚠️ **Écart de version** : ce lot a été typé avec `{', '.join(rules_used)}` alors que le code "
               f"actuel applique `{RULES_VERSION}`. Les types stockés dans ce lot restent ceux de "
               f"`{', '.join(rules_used)}` (notamment `operator_name` : `{', '.join(operator_name_type)}`). "
               f"Seule une nouvelle ingestion appliquerait `{RULES_VERSION}`.", ""]
    md += ["### Règles de parsing et de conservation Bronze", "",
           "- CSV lus en flux avec `csv.DictReader` ; délimiteur détecté sur l'en-tête ; encodage détecté par décodage strict.",
           "- `machine.sql` est **analysé** avec SQLGlot (dialecte PostgreSQL) et **jamais exécuté** : seuls les `INSERT INTO machine` et `maintenance` sont extraits.",
           "- Valeurs conservées telles quelles en `TEXT` : ni nettoyage, ni conversion, ni déduplication. Une chaîne vide reste `''`, un `NULL` SQL reste `NULL`, la chaîne `'NULL'` reste `'NULL'`.",
           "- Contrôles d'en-tête (doublons, colonnes manquantes ou inattendues) et de largeur de ligne ; les lignes invalides sont comptées en erreur et journalisées sans valeur source.",
           "- Par champ source : valeur brute, `__orthogonal` et `__semantic` (une seule paire de types par colonne et par lot).",
           f"- `row_checksum` : SHA-256 du JSON ordonné des valeurs source (`{CHECKSUM_VERSION}`) ; `completeness_ratio` : valeurs ni NULL ni vides / nombre de champs source.",
           "- Insertion par paquets de 1000 ; en cas d'échec, rejeu ligne à ligne en SAVEPOINT.", ""]

    checks = {"batch_id": str(batch.batch_id), "status": batch.status, "tables": {},
              "rules_version": rules_used, "operator_name_type": operator_name_type}
    md += ["## Synthèse par table", "",
           "| Table | Fichier | Taille (octets) | Encodage | Champs source | Lues | Insérées | Erreurs | Lignes en base (lot) | Lues = insérées + erreurs | Insérées = en base |",
           "|---|---|---:|---|---:|---:|---:|---:|---:|---|---|"]
    details, dictionaries = [], []
    for table, (model, _path) in SOURCES.items():
        info = summary.get(table, {})
        columns = source_columns(model)
        df = pd.read_sql(text(f"SELECT * FROM {SCHEMA}.{table} WHERE batch_id = :b"),
                         conn, params={"b": batch_id})
        db_rows = len(df)
        read, inserted, errors = (info.get(k, 0) for k in ("rows_read", "rows_inserted", "rows_error"))
        balanced = read == inserted + errors
        matches_db = inserted == db_rows
        checks["tables"][table] = {"read": read, "inserted": inserted, "errors": errors,
                                   "db_rows": db_rows, "balanced": balanced, "matches_db": matches_db}
        md.append(f"| {table} | `{info.get('file', '—')}` | {fmt(info.get('size_bytes'))} | "
                  f"{info.get('encoding', '—')} | {len(columns)} | {fmt(read)} | {fmt(inserted)} | "
                  f"{fmt(errors)} | {fmt(db_rows)} | {'✅' if balanced else '❌'} | {'✅' if matches_db else '❌'} |")

        # Détail : empreinte, horodatages, complétude
        ratio = pd.to_numeric(df["completeness_ratio"]) if db_rows else pd.Series(dtype=float)
        details += [f"### {table}", "",
                    f"- Empreinte SHA-256 du fichier : `{info.get('sha256', '—')}`",
                    f"- Début : {info.get('started_at', '—')} — Fin : {info.get('ended_at', '—')} — "
                    f"Durée : {info.get('duration_s', '—')} s",
                    f"- Complétude (`completeness_ratio`) : min {fmt(ratio.min() if db_rows else None)}, "
                    f"moyenne {fmt(ratio.mean() if db_rows else None)}, "
                    f"médiane {fmt(ratio.median() if db_rows else None)}, "
                    f"max {fmt(ratio.max() if db_rows else None)} ; "
                    f"lignes complètes : {fmt(int((ratio == 1).sum()))} / {fmt(db_rows)}", ""]

        # Dictionnaire des données
        types = pg_types(conn, table)
        dictionaries += [f"### {table}", "",
                         "| Colonne | Type PostgreSQL | Orthogonal | Sémantique | Présentes | NULL | Vides | "
                         "Convertibles | Non convertibles | Min | Max | Moyenne | Médiane |",
                         "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for column in columns:
            s = column_stats(df, column) if db_rows else None
            if s is None:
                dictionaries.append(f"| {column} | {types.get(column, '?')} | — | — |" + " — |" * 9)
                continue
            name = f"{column} 🔒" if column in MASKED_COLUMNS else column
            dictionaries.append(
                f"| {name} | {types.get(column, '?')} | {s['orthogonal']} | {s['semantic']} | "
                f"{fmt(s['present'])} | {fmt(s['null'])} | {fmt(s['empty'])} | {fmt(s['convertible'])} | "
                f"{fmt(s['not_convertible'])} | {fmt(s['min'])} | {fmt(s['max'])} | "
                f"{fmt(s['mean'])} | {fmt(s['median'])} |")
        technical = ", ".join(f"`{c}` ({types.get(c, '?')})" for c in
                              ("batch_id", "source_record_index", "row_checksum", "completeness_ratio"))
        dictionaries += ["", f"Colonnes techniques : {technical}. "
                         "Chaque champ source a aussi `<champ>__orthogonal` et `<champ>__semantic` (text).", ""]

    all_ok = all(t["balanced"] and t["matches_db"] for t in checks["tables"].values())
    checks["all_ok"] = all_ok
    md += ["", f"**Contrôle global : {'✅ cohérent' if all_ok else '❌ incohérence détectée'}** "
           "(lues = insérées + erreurs, et insérées = lignes réellement présentes en base pour ce lot).", ""]
    md += ["## Détail par table et complétude", ""] + details
    md += ["## Dictionnaire des données", "",
           "Min, max, moyenne et médiane sont calculés **uniquement** pour le type sémantique `NUMBER` "
           "(conversion temporaire avec pandas, sans modifier la base). Aucune statistique n'est calculée "
           "sur les identifiants, catégories, dates ou textes libres. 🔒 = donnée personnelle ou sensible : "
           "seuls des comptages sont publiés.", ""] + dictionaries
    md += ["## Hypothèses de typage", "",
           f"- Règles du code actuel `{RULES_VERSION}` (lot typé avec `{', '.join(rules_used)}`) : règle sur le **nom** de colonne d'abord, puis sur les **valeurs** "
           "(échantillon déterministe de 1000 valeurs, graine 42), et vérification sur toutes les valeurs non vides.",
           "- Identifiants (`machine_id`, `machine_code`, `incident_id`, `maintenance_id`, `related_incident_id`, "
           "`operator_badge`, `operator_name`) : toujours `text / IDENTIFIER`, même si les valeurs sont numériques.",
           "- Dates et heures (`timestamp`, `date`, `time`, `commissioning_date`, `maintenance_at`) : `text / DATETIME`, format ISO vérifié.",
           "- Mesures et capacités : `int` ou `float` / `NUMBER` selon les valeurs.",
           "- Indicateurs `type_*` : `bool / CATEGORIAL` après vérification que les seules valeurs sont 0 et 1.",
           "- Catégories métier (`severity`, `shift`, `model`, `production_line`, `location`, `criticality`, "
           "`maintenance_type`, `action_type`, `component`) : `CATEGORIAL`, chaque choix étant justifié dans `bronze/infer.py`.",
           "- `comment`, `description` : `text / FREE_TEXT`.",
           "- Contradiction non résolue : repli en `text / UNKNOWN` avec validation humaine.",
           "- **`operator_name` → `text / IDENTIFIER`** : le nom désigne une personne précise, comme `operator_badge`. "
           "C'est un identifiant direct de personne et non une catégorie métier : il ne se prête ni à l'agrégation "
           "ni à l'analyse statistique, et il reste masqué. Ce choix est introduit par `infer-rules-v2` ; "
           f"type effectivement stocké dans ce lot : `{', '.join(operator_name_type)}`.", ""]
    md += ["## RGPD", "",
           "- Les tables Bronze contiennent des **données personnelles** : `operator_name` (nom et prénom) et "
           "`operator_badge` (identifiant de badge) dans `releves_incidents`, ainsi que `comment`, un texte libre "
           "susceptible d'en contenir.",
           "- Les données **ne sont pas anonymisées** ni pseudonymisées en Bronze : les valeurs brutes sont conservées.",
           "- Les affichages (notebook, rapport, journaux d'erreurs) masquent ces colonnes ; seuls des comptages sont publiés.",
           "- Il reste nécessaire de **contrôler les accès** au schéma `bronze`, de **documenter la finalité** du "
           "traitement et de **fixer une durée de conservation**, avec une purge des lots anciens.", ""]
    return "\n".join(md), checks


def generate_report(batch_id: str | None = None, database_url: str | None = None) -> dict:
    """Génère artifacts/bronze/rapport_<batch_id>.md ; sans batch_id, prend le dernier lot SUCCEEDED."""
    engine = create_engine(database_url or get_database_url())
    try:
        with engine.connect() as conn:
            batch_id = str(uuid.UUID(batch_id)) if batch_id else latest_succeeded_batch(conn)
            markdown, checks = build_report(conn, batch_id)
            conn.rollback()                          # lecture seule
    finally:
        engine.dispose()
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORTS_DIR / f"rapport_{batch_id}.md"
    path.write_text(markdown, encoding="utf-8")
    checks["report_path"] = path.as_posix()
    return checks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m bronze.report", description="Rapport Markdown d'un lot Bronze.")
    parser.add_argument("--batch-id", help="lot à documenter (défaut : dernier lot SUCCEEDED)")
    args = parser.parse_args(argv)
    checks = generate_report(args.batch_id)
    print(f"batch_id : {checks['batch_id']}  statut : {checks['status']}  règles du lot : {checks['rules_version']}")
    if checks["rules_version"] != [RULES_VERSION]:
        print(f"⚠ lot typé avec {checks['rules_version']} (code actuel : {RULES_VERSION}) ; "
              f"operator_name stocké en {checks['operator_name_type']}")
    for table, t in checks["tables"].items():
        print(f"  {table:<18} lues {t['read']:>7}  insérées {t['inserted']:>7}  erreurs {t['errors']:>3}  "
              f"en base {t['db_rows']:>7}  {'OK' if t['balanced'] and t['matches_db'] else 'INCOHÉRENT'}")
    print(f"Rapport : {checks['report_path']}")
    return 0 if checks["all_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
