"""Ingestion Bronze des quatre structures InduSense dans PostgreSQL.

Usage :
    uv run --env-file .env python -m bronze.ingest           # ingestion
    uv run --env-file .env python -m bronze.ingest --check   # vérification, aucune écriture en base

Principes :
- un seul batch_id (uuid4) par exécution, enregistré RUNNING puis finalisé ;
- valeurs source conservées telles quelles (ni nettoyage, ni conversion, ni déduplication) ;
- une paire de types par colonne (bronze.infer), checksum et complétude par ligne ;
- insertion par paquets de 1000 objets ; en cas d'échec, rejeu ligne à ligne
  dans des SAVEPOINT pour isoler les erreurs, journalisées sans aucune valeur source ;
- statut final calculé à partir des comptages réels en base (lues = insérées + erreurs).
"""
import argparse
import json
import os
import sys
import uuid
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy import create_engine, func, inspect, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from bronze.infer import CHECKSUM_VERSION, RULES_VERSION, checksum_row, completeness, infer_column
from bronze.models import SCHEMA, Base, IngestionBatch, Machine, Maintenance, RelevesIncidents, Telemetry
from bronze.sources import (
    CSV_FILES, MASKED_COLUMNS, SQL_FILE, Unsupported, detect_delimiter, detect_encoding,
    file_sha256, has_wrong_width, header_problems, iter_csv_rows, read_csv_header, read_sql_inserts,
)

CHUNK_SIZE = 1000
ERRORS_DIR = Path("artifacts") / "bronze"
TECHNICAL_COLUMNS = {"batch_id", "source_record_index", "row_checksum", "completeness_ratio"}

# Structure -> (modèle ORM, fichier source), dans l'ordre de l'inventaire
SOURCES = {
    "telemetry": (Telemetry, CSV_FILES["telemetry"]),
    "releves_incidents": (RelevesIncidents, CSV_FILES["releves_incidents"]),
    "machine": (Machine, SQL_FILE),
    "maintenance": (Maintenance, SQL_FILE),
}

# Codes SQLSTATE PostgreSQL -> catégorie d'erreur lisible
SQLSTATE_CATEGORIES = {
    "23505": "duplicate_key",
    "23503": "foreign_key_violation",
    "23514": "check_violation",
    "23502": "not_null_violation",
    "22001": "value_too_long",
}


def source_columns(model) -> list[str]:
    """Champs source attendus, dans l'ordre d'origine (déduits du modèle ORM)."""
    return [c.name for c in model.__table__.columns
            if c.name not in TECHNICAL_COLUMNS and "__" not in c.name]


def utc_now() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------------------
# Journal d'erreurs (aucune valeur source, aucune information de connexion)
# ---------------------------------------------------------------------------
class ErrorLog:
    """Écrit les erreurs en JSON Lines ; en mode --check, les garde en mémoire seulement."""

    def __init__(self, batch_id: uuid.UUID, write: bool):
        self.batch_id = str(batch_id)
        self.path = ERRORS_DIR / f"errors_{batch_id}.jsonl"
        self.write = write
        self.count = 0

    def log(self, source: str, table: str, rank: int | None, category: str, **safe_details):
        """safe_details : uniquement des métadonnées (noms de colonnes, SQLSTATE, comptes)."""
        entry = {"batch_id": self.batch_id, "source": source, "table": f"{SCHEMA}.{table}",
                 "rank": rank, "category": category, **safe_details}
        self.count += 1
        if self.write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def db_error_category(error: SQLAlchemyError) -> tuple[str, str | None]:
    """Catégorie et SQLSTATE d'une erreur base. Le message (qui peut contenir des valeurs) n'est pas gardé."""
    sqlstate = getattr(getattr(error, "orig", None), "sqlstate", None)
    return SQLSTATE_CATEGORIES.get(sqlstate, type(error).__name__), sqlstate


# ---------------------------------------------------------------------------
# Lecture des enregistrements : (rang, valeurs | None, catégorie d'erreur | None)
# ---------------------------------------------------------------------------
@dataclass
class SourceResult:
    """Résumé d'une structure, sérialisé dans ingestion_batch.sources_summary."""

    table: str
    file: str
    size_bytes: int
    encoding: str
    sha256: str
    started_at: str = ""
    ended_at: str = ""
    duration_s: float = 0.0
    rows_read: int = 0
    rows_inserted: int = 0
    rows_error: int = 0
    status: str = "PENDING"               # OK, ERRORS, ABORTED (ou CHECKED en mode --check)
    consistent: bool = False              # lues == insérées + erreurs
    header_problems: list[str] = field(default_factory=list)
    types_to_review: list[str] = field(default_factory=list)
    rules_version: str = RULES_VERSION
    checksum_version: str = CHECKSUM_VERSION


def iter_records(table: str, path: Path, encoding: str, columns: list[str],
                 sql_data: dict) -> Iterator[tuple[int, list | None, str | None]]:
    """Itère les enregistrements d'une structure, valeurs source dans l'ordre des colonnes."""
    if path.suffix == ".csv":
        delimiter = detect_delimiter(path, encoding)
        for rank, row in iter_csv_rows(path, encoding, delimiter):   # lecture en flux
            if has_wrong_width(row):
                yield rank, None, "row_width"
            else:
                yield rank, [row[c] for c in columns], None
    else:
        for rank, row in enumerate(sql_data[table]["rows"], start=1):
            if "__extra__" in row or "__missing__" in row:
                yield rank, None, "row_width"
            elif any(isinstance(v, Unsupported) for v in row.values()):
                yield rank, None, "unsupported_sql_expression"
            else:
                yield rank, [row[c] for c in columns], None


def read_header(table: str, path: Path, encoding: str, sql_data: dict) -> list[str]:
    if path.suffix == ".csv":
        return read_csv_header(path, encoding, detect_delimiter(path, encoding))
    return sql_data[table]["columns"]


def infer_types(table: str, path: Path, encoding: str, columns: list[str],
                sql_data: dict) -> tuple[dict, list[str]]:
    """Premier passage : une paire de types par colonne, sur les lignes bien formées."""
    values = {c: [] for c in columns}
    for _, row_values, error in iter_records(table, path, encoding, columns, sql_data):
        if error is None:
            for c, v in zip(columns, row_values):
                values[c].append(v)
    types, to_review = {}, []
    for c in columns:
        t = infer_column(table, c, values[c], masked=c in MASKED_COLUMNS)
        types[c] = (t.orthogonal, t.semantic)
        if t.needs_review:
            to_review.append(c)
    return types, to_review


def build_row(model, batch_id: uuid.UUID, rank: int, columns: list[str],
              values: list[str | None], types: dict):
    """Objet ORM : valeurs source inchangées + types + rang + checksum + complétude."""
    data = {
        "batch_id": batch_id,
        "source_record_index": rank,
        "row_checksum": checksum_row(values),
        "completeness_ratio": completeness(values),
    }
    for column, value in zip(columns, values):
        orthogonal, semantic = types[column]
        data[column] = value
        data[f"{column}__orthogonal"] = orthogonal
        data[f"{column}__semantic"] = semantic
    return model(**data)


# ---------------------------------------------------------------------------
# Insertion par paquets
# ---------------------------------------------------------------------------
def insert_chunk(session: Session, chunk: list[tuple[int, list]], make_row, log_error) -> int:
    """Insère un paquet ; en cas d'échec, rejoue chaque ligne dans un SAVEPOINT.

    Retourne le nombre de lignes insérées (validées par commit).
    """
    try:
        session.add_all([make_row(rank, values) for rank, values in chunk])
        session.flush()
        session.commit()
        return len(chunk)
    except SQLAlchemyError:
        session.rollback()

    inserted = 0
    for rank, values in chunk:
        try:
            with session.begin_nested():            # SAVEPOINT : isole la ligne fautive
                session.add(make_row(rank, values))
            inserted += 1
        except SQLAlchemyError as error:
            category, sqlstate = db_error_category(error)
            log_error(rank, category, sqlstate=sqlstate)
    session.commit()
    return inserted


def count_in_db(session: Session, model, batch_id: uuid.UUID) -> int:
    return session.scalar(select(func.count()).select_from(model).where(model.batch_id == batch_id))


def ingest_source(table: str, model, path: Path, batch_id: uuid.UUID, session: Session | None,
                  errors: ErrorLog, sql_data: dict, chunk_size: int = CHUNK_SIZE) -> SourceResult:
    """Ingère une structure. session=None : mode vérification (aucune écriture)."""
    encoding = detect_encoding(path)
    result = SourceResult(table, path.as_posix(), path.stat().st_size, encoding, file_sha256(path))
    started = utc_now()
    result.started_at = started.isoformat()
    columns = source_columns(model)

    def log_error(rank, category, **details):
        result.rows_error += 1
        errors.log(path.name, table, rank, category, **details)

    try:
        # 1. En-tête : doublons, colonnes manquantes ou inattendues -> structure rejetée
        result.header_problems = header_problems(read_header(table, path, encoding, sql_data), columns)
        if result.header_problems:
            result.rows_read = result.rows_error = count_records(table, path, encoding, sql_data)
            errors.log(path.name, table, None, "invalid_header",
                       problems=result.header_problems, rows=result.rows_read)
        else:
            # 2. Types : une paire par colonne
            types, result.types_to_review = infer_types(table, path, encoding, columns, sql_data)

            def make_row(rank, values):
                return build_row(model, batch_id, rank, columns, values, types)

            # 3. Second passage en flux, insertion par paquets de chunk_size
            chunk: list[tuple[int, list]] = []
            for rank, values, error in iter_records(table, path, encoding, columns, sql_data):
                result.rows_read += 1
                if error:
                    log_error(rank, error)
                    continue
                chunk.append((rank, values))
                if len(chunk) >= chunk_size:
                    result.rows_inserted += _flush(session, chunk, make_row, log_error)
                    chunk = []                       # libère le paquet
            if chunk:
                result.rows_inserted += _flush(session, chunk, make_row, log_error)
                chunk = []
        result.status = ("CHECKED" if session is None
                         else "OK" if result.rows_error == 0 else "ERRORS")
    except (OSError, SQLAlchemyError, ValueError) as error:
        # Erreur imprévue (fichier illisible, base indisponible...) : structure interrompue
        if session is not None:
            session.rollback()
        result.status = "ABORTED"
        errors.log(path.name, table, None, "source_aborted", error_type=type(error).__name__)

    # 4. Comptage réel en base et contrôle de cohérence
    if session is not None:
        try:
            result.rows_inserted = count_in_db(session, model, batch_id)
            session.commit()
        except SQLAlchemyError:
            session.rollback()
            result.status = "ABORTED"
    result.consistent = (result.status != "ABORTED"
                         and result.rows_read == result.rows_inserted + result.rows_error)
    ended = utc_now()
    result.ended_at = ended.isoformat()
    result.duration_s = round((ended - started).total_seconds(), 3)
    return result


def _flush(session, chunk, make_row, log_error) -> int:
    """Insère le paquet, ou se contente de construire les objets en mode vérification."""
    if session is None:
        for rank, values in chunk:
            make_row(rank, values)                   # valide la construction, sans écrire
        return len(chunk)
    count = insert_chunk(session, chunk, make_row, log_error)
    session.expunge_all()                            # libère les objets du paquet
    return count


def count_records(table: str, path: Path, encoding: str, sql_data: dict) -> int:
    """Nombre d'enregistrements d'une structure dont l'en-tête est invalide (toutes en erreur)."""
    if path.suffix == ".csv":
        return sum(1 for _ in iter_csv_rows(path, encoding, detect_delimiter(path, encoding)))
    return len(sql_data[table]["rows"])


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------
def batch_status(results: list[SourceResult]) -> str:
    """SUCCEEDED uniquement si tout est lu, inséré et cohérent ; jamais si des lignes sont perdues."""
    read = sum(r.rows_read for r in results)
    inserted = sum(r.rows_inserted for r in results)
    all_clean = all(r.consistent and r.rows_error == 0 for r in results)
    if read > 0 and all_clean and inserted == read:
        return "SUCCEEDED"
    return "PARTIAL" if inserted > 0 else "FAILED"


def get_database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL absente : lancer avec uv run --env-file .env ...")
    return url


def check_database(engine) -> list[str]:
    """Mode --check : vérifie en lecture seule que les tables bronze existent."""
    existing = set(inspect(engine).get_table_names(schema=SCHEMA))
    return [t.name for t in Base.metadata.sorted_tables if t.name not in existing]


def run_ingestion(check: bool = False, database_url: str | None = None,
                  chunk_size: int = CHUNK_SIZE) -> dict:
    """Point d'entrée : ingère (ou vérifie) les quatre structures et retourne un résumé."""
    batch_id = uuid.uuid4()
    started = utc_now()
    errors = ErrorLog(batch_id, write=not check)
    engine = create_engine(database_url or get_database_url())
    results: list[SourceResult] = []
    summary = {"batch_id": str(batch_id), "mode": "check" if check else "ingest",
               "started_at": started.isoformat()}

    try:
        if check:
            summary["missing_tables"] = check_database(engine)
        else:
            # Lot RUNNING validé en base avant toute insertion
            with Session(engine) as session:
                session.add(IngestionBatch(batch_id=batch_id, datetime=started, status="RUNNING"))
                session.commit()

        sql_data, _ = read_sql_inserts()             # SQLGlot, jamais exécuté
        with Session(engine) as session:
            for table, (model, path) in SOURCES.items():
                results.append(ingest_source(table, model, path, batch_id,
                                             None if check else session, errors, sql_data, chunk_size))
        status = batch_status(results) if not check else "CHECKED"
    except Exception:
        status = "FAILED"
        raise
    finally:
        ended = utc_now()
        duration = Decimal(str(round((ended - started).total_seconds(), 3)))
        sources_summary = {r.table: asdict(r) for r in results}
        if not check:
            _finalize_batch(engine, batch_id, ended, duration, sources_summary, status)
        engine.dispose()
        summary.update(status=status, ended_at=ended.isoformat(), total_duration_s=float(duration),
                       errors_logged=errors.count,
                       errors_file=errors.path.as_posix() if errors.count and not check else None,
                       sources=sources_summary)
    return summary


def _finalize_batch(engine, batch_id, ended, duration, sources_summary, status) -> None:
    """Finalise ingestion_batch (dans une session neuve, même après une erreur)."""
    try:
        with Session(engine) as session:
            batch = session.get(IngestionBatch, batch_id)
            if batch is None:                         # le lot n'a jamais pu être créé
                return
            batch.ended_at = ended
            batch.total_duration = duration
            batch.sources_summary = json.dumps(sources_summary, ensure_ascii=False)
            batch.status = status
            session.commit()
    except SQLAlchemyError as error:
        print(f"⚠ Finalisation du lot impossible ({type(error).__name__}) : "
              "il reste au statut RUNNING.", file=sys.stderr)


# ---------------------------------------------------------------------------
# Ligne de commande
# ---------------------------------------------------------------------------
def print_summary(summary: dict) -> None:
    print(f"batch_id : {summary['batch_id']}  (mode {summary['mode']})")
    print(f"statut   : {summary['status']}")
    print(f"durée    : {summary['total_duration_s']:.3f} s")
    if summary.get("missing_tables"):
        print(f"⚠ tables absentes : {summary['missing_tables']}")
    inserted_label = "valides" if summary["mode"] == "check" else "insérées"
    print(f"\n{'table':<20}{'lues':>10}{inserted_label:>10}{'erreurs':>10}  cohérent  état")
    for r in summary["sources"].values():
        print(f"{r['table']:<20}{r['rows_read']:>10}{r['rows_inserted']:>10}{r['rows_error']:>10}"
              f"  {'oui' if r['consistent'] else 'NON':<8}  {r['status']}")
        for problem in r["header_problems"]:
            print(f"    ⚠ {problem}")
        if r["types_to_review"]:
            print(f"    ⚠ types à valider : {r['types_to_review']}")
    if summary["errors_file"]:
        print(f"\nErreurs journalisées : {summary['errors_file']}")
    elif summary["errors_logged"]:
        print(f"\n{summary['errors_logged']} erreur(s) détectée(s) (non journalisées en mode --check)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m bronze.ingest",
                                     description="Ingestion Bronze InduSense.")
    parser.add_argument("--check", action="store_true",
                        help="lit et valide les sources sans aucune écriture en base")
    args = parser.parse_args(argv)
    summary = run_ingestion(check=args.check)
    print_summary(summary)
    return 0 if summary["status"] in ("SUCCEEDED", "CHECKED") else 1


if __name__ == "__main__":
    sys.exit(main())
