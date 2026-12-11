"""Construction de la couche Silver à partir d'UN lot Bronze explicite.

Usage :
    uv run --env-file .env python -m silver.build --check   # dry-run (défaut) : AUCUNE écriture en base
    uv run --env-file .env python -m silver.build --apply   # construction réelle (étape 3-B)

Mode --check (dry-run) :
- lit le lot Bronze en lecture seule, applique les règles validées EN MÉMOIRE,
  contrôle les invariants et les volumes attendus, recalcule les checksums Bronze ;
- écrit uniquement des artefacts PROVISOIRES dans artifacts/silver/provisoire/,
  clairement identifiés comme tels (ce ne sont pas les artefacts d'une construction).

Mode --apply : refusé tant que la migration 0002_silver_initial n'est pas appliquée et que
la construction en mémoire n'est pas valide. Remplace le contenu Silver dans UNE transaction
(P-10), trace l'exécution dans silver.silver_run, puis publie.
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
import uuid
from dataclasses import dataclass

from sqlalchemy import Engine, delete, func, select, text, update

from silver.models import (
    Incident, IncidentProvenance, Machine, MachineProvenance, Maintenance, MaintenanceMachineCorrection,
    MaintenanceProvenance, SilverRun, Telemetry, TelemetryProvenance,
)
from silver.rules import RuleSet, load_rules
from silver.source import BronzeBatch, description_confidentiality, make_engine, read_bronze_batch, verify_checksums
from silver.transform import SilverBuild, _inv, build_summary, transform, volumes

EXPECTED_REVISION = "0002_silver_initial"
CHUNK_SIZE = 5000

# Ordre d'insertion (parents d'abord) ; la suppression se fait dans l'ordre inverse
TABLE_ORDER = (
    ("machine", Machine), ("machine_provenance", MachineProvenance),
    ("incident", Incident), ("incident_provenance", IncidentProvenance),
    ("telemetry", Telemetry), ("telemetry_provenance", TelemetryProvenance),
    ("maintenance", Maintenance), ("maintenance_provenance", MaintenanceProvenance),
    ("maintenance_machine_correction", MaintenanceMachineCorrection),
)
RUN_SCOPED = {name for name, model in TABLE_ORDER if "silver_run_id" in model.__table__.c}


class BuildRefused(RuntimeError):
    """Construction refusée (préconditions non remplies)."""


@dataclass
class DryRun:
    """Résultat d'une construction en mémoire, sans écriture en base."""
    build: SilverBuild
    bronze: BronzeBatch
    ruleset: RuleSet

    @property
    def summary(self) -> dict:
        return {"nature": "PROVISOIRE - dry-run en mémoire, aucune construction Silver en base",
                **build_summary(self.build)}


def run_dry_run(engine: Engine | None = None, ruleset: RuleSet | None = None,
                batch_id: str | None = None, check_bronze_checksums: bool = True) -> DryRun:
    """Lit le lot Bronze (lecture seule) et construit Silver en mémoire. Aucune écriture."""
    ruleset = ruleset or load_rules()
    batch_id = batch_id or ruleset.reference_batch_id
    engine = engine or make_engine()
    bronze = read_bronze_batch(engine, batch_id, ruleset.allowed_batch_ids)
    expected = ruleset.expected_volumes if batch_id == ruleset.reference_batch_id else None
    build = transform(bronze.rows, batch_id, ruleset, expected)
    for table, version in bronze.rules_versions.items():
        _inv(build, f"{table} : version des règles de typage Bronze",
             ruleset.expected_bronze_rules_version, version)
    ruleset.require("SIL-RGPD-13")
    _inv(build, "maintenance.description : aucun nom ni badge d'opérateur (SIL-RGPD-13)", 0,
         description_confidentiality(engine, batch_id))
    if check_bronze_checksums:
        for table, mismatches in verify_checksums(engine, batch_id).items():
            _inv(build, f"{table} : row_checksum Bronze recalculé identique (écarts)", 0, mismatches)
    return DryRun(build=build, bronze=bronze, ruleset=ruleset)


# ---------------------------------------------------------------------------
# Persistance (étape 3-B uniquement)
# ---------------------------------------------------------------------------
def database_state(engine: Engine) -> dict:
    """Révision Alembic et présence du schéma silver (lecture seule)."""
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        revision = conn.execute(text(
            "SELECT version_num FROM public.alembic_version")).scalar_one_or_none()
        schema = conn.execute(text(
            "SELECT count(*) FROM information_schema.schemata WHERE schema_name = :s"),
            {"s": "silver"}).scalar_one()
        conn.rollback()
    return {"revision": revision, "silver_schema": bool(schema)}


def table_rows(build: SilverBuild, name: str, silver_run_id: uuid.UUID) -> list[dict]:
    """Lignes prêtes à insérer (silver_run_id ajouté aux tables qui le portent)."""
    rows = build.rows(name)
    if name in RUN_SCOPED:
        return [{**r, "silver_run_id": silver_run_id} for r in rows]
    return rows


def persist(engine: Engine, dry: DryRun) -> uuid.UUID:
    """Écrit la construction en base (étape 3-B). Refuse si une précondition manque."""
    build = dry.build
    if not build.ok:
        raise BuildRefused("construction en mémoire invalide : anomalies ou invariants en échec")
    state = database_state(engine)
    if state["revision"] != EXPECTED_REVISION or not state["silver_schema"]:
        raise BuildRefused(f"migration {EXPECTED_REVISION} non appliquée "
                           f"(révision en base : {state['revision']})")

    run_id = uuid.uuid4()
    run = SilverRun.__table__
    started = dt.datetime.now(dt.UTC)
    with engine.begin() as conn:
        conn.execute(run.insert().values(
            silver_run_id=run_id, source_batch_id=uuid.UUID(build.batch_id),
            silver_rules_version=build.rules_version, silver_rules_sha256=build.rules_sha256,
            started_at=started, run_status="RUNNING", publication_status="DRAFT"))
    try:
        with engine.begin() as conn:      # une seule transaction : tout ou rien
            for name, model in reversed(TABLE_ORDER):
                conn.execute(delete(model.__table__))
            for name, model in TABLE_ORDER:
                rows = table_rows(build, name, run_id)
                for i in range(0, len(rows), CHUNK_SIZE):
                    conn.execute(model.__table__.insert(), rows[i:i + CHUNK_SIZE])
                count = conn.execute(select(func.count()).select_from(model.__table__)).scalar_one()
                if count != len(rows):
                    raise RuntimeError(f"{name} : {count} lignes en base, {len(rows)} attendues")
            ended = dt.datetime.now(dt.UTC)
            conn.execute(update(run).where(run.c.publication_status.in_(("PUBLISHED", "EN_REVUE")))
                         .values(publication_status="WITHDRAWN"))
            # Construction réelle soumise à revue : EN_REVUE (pas encore PUBLISHED)
            conn.execute(update(run).where(run.c.silver_run_id == run_id).values(
                run_status="SUCCEEDED", publication_status="EN_REVUE", ended_at=ended,
                summary={k: v for k, v in dry.summary.items() if k != "journal"}))
    except Exception:
        with engine.begin() as conn:
            conn.execute(update(run).where(run.c.silver_run_id == run_id).values(
                run_status="FAILED", ended_at=dt.datetime.now(dt.UTC)))
        raise
    return run_id


# ---------------------------------------------------------------------------
# Ligne de commande
# ---------------------------------------------------------------------------
def print_dry_run(dry: DryRun) -> None:
    build = dry.build
    print("DRY-RUN PROVISOIRE : aucune écriture en base.")
    print(f"Lot Bronze : {build.batch_id} | règles {build.rules_version} (sha256 {build.rules_sha256[:12]}…)")
    for name, value in volumes(build).items():
        print(f"  {name:<36} {value:>8}")
    failed = [i for i in build.invariants if not i["ok"]]
    print(f"Invariants : {len(build.invariants) - len(failed)}/{len(build.invariants)} conformes")
    for i in failed:
        print(f"  ÉCHEC {i['controle']} : attendu {i['attendu']!r:.80}, obtenu {i['obtenu']!r:.80}")
    print(f"Anomalies bloquantes : {len(build.issues)}")
    for issue in build.issues:
        print(f"  {issue.code} [{issue.rule_ref}] {issue.table} : {issue.message} ({issue.count})")
    print("Construction en mémoire VALIDE" if build.ok else "Construction en mémoire INVALIDE")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Construction Silver InduSense")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="dry-run sans écriture en base (défaut)")
    mode.add_argument("--apply", action="store_true", help="construction réelle (étape 3-B)")
    parser.add_argument("--batch-id", help="lot Bronze (défaut : lot de référence de rules.yml)")
    parser.add_argument("--no-artifacts", action="store_true", help="n'écrit aucun artefact provisoire")
    args = parser.parse_args(argv)

    engine = make_engine()
    dry = run_dry_run(engine, batch_id=args.batch_id)
    print_dry_run(dry)
    if not args.apply:
        if not args.no_artifacts:
            from silver.report import write_dry_run_artifacts
            for path in write_dry_run_artifacts(dry):
                print(f"Artefact provisoire : {path}")
        return 0 if dry.build.ok else 1
    run_id = persist(engine, dry)
    print(f"Construction Silver réelle EN_REVUE : silver_run_id={run_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())


# ---------------------------------------------------------------------------
# Relecture de la construction en base (artefacts définitifs, étape 3-B)
# ---------------------------------------------------------------------------
def load_database_build(engine: Engine, ruleset: RuleSet | None = None) -> tuple[DryRun, dict]:
    """Recharge la construction EN_REVUE depuis les tables Silver et contrôle son intégrité en SQL.

    Renvoie un DryRun dont les tables proviennent de la BASE (profile.py et report.py
    s'appliquent tels quels) et le résultat des contrôles SQL. Lecture seule."""
    ruleset = ruleset or load_rules()
    run = SilverRun.__table__
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        r = conn.execute(select(run).where(run.c.publication_status == "EN_REVUE")).one()
        build = SilverBuild(batch_id=str(r.source_batch_id), rules_version=r.silver_rules_version,
                            rules_sha256=r.silver_rules_sha256)
        for name, model in TABLE_ORDER:
            cols = [c for c in model.__table__.c if c.name != "silver_run_id"]
            build.tables[name] = [dict(x._mapping) for x in conn.execute(select(*cols))]
        checks = {}
        for name, bronze_table in (("machine_provenance", "machine"), ("telemetry_provenance", "telemetry"),
                                   ("incident_provenance", "releves_incidents"),
                                   ("maintenance_provenance", "maintenance")):
            checks[f"{name} : row_checksum différent de Bronze"] = conn.execute(text(
                f"SELECT count(*) FROM silver.{name} p JOIN bronze.{bronze_table} b "
                "USING (batch_id, source_record_index) WHERE p.row_checksum <> b.row_checksum")).scalar_one()
            checks[f"{name} : provenance hors lot source"] = conn.execute(text(
                f"SELECT count(*) FROM silver.{name} WHERE batch_id <> :b"), {"b": r.source_batch_id}).scalar_one()
        checks["telemetry : observations sans exactement une émission retenue"] = conn.execute(text(
            "SELECT count(*) FROM silver.telemetry t WHERE (SELECT count(*) FROM silver.telemetry_provenance p "
            "WHERE p.telemetry_id = t.telemetry_id AND p.is_retained) <> 1")).scalar_one()
        checks["maintenance : liée à un incident d'une autre machine"] = conn.execute(text(
            "SELECT count(*) FROM silver.maintenance m JOIN silver.incident i ON i.incident_id = m.related_incident_id "
            "WHERE m.machine_code <> i.machine_code")).scalar_one()
        checks["entités d'une autre construction"] = sum(conn.execute(text(
            f"SELECT count(*) FROM silver.{t} WHERE silver_run_id <> :r"), {"r": r.silver_run_id}).scalar_one()
            for t in ("machine", "telemetry", "incident", "maintenance", "maintenance_machine_correction"))
        conn.rollback()
    # Journal et exclusions : exécution déterministe du même pipeline, mêmes règles (empreinte contrôlée)
    dry = run_dry_run(engine, ruleset, build.batch_id)
    if dry.build.rules_sha256 != build.rules_sha256:
        raise BuildRefused("rules.yml a changé depuis la construction : artefacts définitifs refusés")
    build.journal, build.dedup, build.exclusions = dry.build.journal, dry.build.dedup, dry.build.exclusions
    from silver.transform import reconcile
    reconcile(build, {t: len(v) for t, v in dry.bronze.rows.items()}, ruleset, ruleset.expected_volumes)
    for name, value in checks.items():
        _inv(build, f"base : {name}", 0, value)
    for i in dry.build.invariants:
        if i["controle"].startswith(("telemetry :", "releves_incidents :", "machine :", "maintenance :")) and (
                "Bronze recalculé" in i["controle"] or "typage Bronze" in i["controle"]) or "SIL-RGPD-13" in i["controle"]:
            build.invariants.append(i)
    def same(name: str, model) -> bool:       # égalité des valeurs, lignes triées par clé primaire
        pk = [c.name for c in model.__table__.primary_key.columns]
        key = lambda row: tuple(row[c] for c in pk)  # noqa: E731
        return sorted(build.rows(name), key=key) == sorted(dry.build.rows(name), key=key)
    _inv(build, "base : tables identiques au dry-run (valeurs)", True,
         all(same(n, m) for n, m in TABLE_ORDER))
    return DryRun(build=build, bronze=dry.bronze, ruleset=ruleset), {"silver_run_id": str(r.silver_run_id),
                                                                     "publication_status": r.publication_status,
                                                                     "run_status": r.run_status}
