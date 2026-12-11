"""Lecture du lot Bronze source, en LECTURE SEULE.

- Chaque lecture s'exécute dans une transaction ``READ ONLY`` qui n'est jamais validée.
- Requêtes paramétrées ; les noms de tables et de colonnes viennent d'une liste blanche
  (modèles ORM Bronze), jamais d'une saisie.
- Minimisation : les colonnes personnelles (``operator_name``, ``operator_badge``,
  ``comment``) ne sont JAMAIS lues (SIL-RGPD-01).
- Les lignes sont lues dans l'ordre de ``source_record_index`` (ordre de réception,
  utilisé par SIL-DEDUP-01) : le résultat est déterministe.
"""
from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine, create_engine, select, text

from bronze.infer import checksum_row
from bronze.ingest import source_columns
from bronze.models import IngestionBatch, Machine, Maintenance, RelevesIncidents, Telemetry
from silver.models import EXCLUDED_PERSONAL_COLUMNS

BRONZE_MODELS = {
    "machine": Machine,
    "telemetry": Telemetry,
    "releves_incidents": RelevesIncidents,
    "maintenance": Maintenance,
}
TECHNICAL = ("batch_id", "source_record_index", "row_checksum")


class SourceError(RuntimeError):
    """Lot Bronze absent, non autorisé ou incohérent."""


@dataclass(frozen=True)
class BronzeBatch:
    batch_id: str
    status: str
    rules_versions: dict[str, str | None]        # table -> version de typage Bronze
    rows: dict[str, list[dict]]                  # table -> lignes (colonnes non personnelles)

    def count(self, table: str) -> int:
        return len(self.rows[table])


def get_database_url() -> str:
    """DATABASE_URL depuis l'environnement, sinon depuis .env (valeur jamais affichée)."""
    url = os.environ.get("DATABASE_URL")
    if not url and Path(".env").exists():
        for line in Path(".env").read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == "DATABASE_URL":
                url = value.strip().strip('"').strip("'")
    if not url:
        raise RuntimeError("DATABASE_URL absente : lancer avec uv run --env-file .env ...")
    return url


def make_engine(database_url: str | None = None) -> Engine:
    # hide_parameters : aucune valeur liée n'apparaît dans les messages d'erreur
    return create_engine(database_url or get_database_url(), hide_parameters=True)


def selected_columns(table: str) -> list[str]:
    """Colonnes source lues pour une table : toutes sauf les colonnes personnelles."""
    return [c for c in source_columns(BRONZE_MODELS[table]) if c not in EXCLUDED_PERSONAL_COLUMNS]


def read_bronze_batch(engine: Engine, batch_id: str, allowed_batch_ids: tuple[str, ...]) -> BronzeBatch:
    """Lit les quatre tables d'un lot Bronze autorisé, en lecture seule."""
    if batch_id not in allowed_batch_ids:
        raise SourceError(f"lot {batch_id} non autorisé par rules.yml (lots_bronze_autorises)")
    batch_uuid = uuid.UUID(batch_id)
    rows: dict[str, list[dict]] = {}
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        batch = conn.execute(
            select(IngestionBatch.status, IngestionBatch.sources_summary)
            .where(IngestionBatch.batch_id == batch_uuid)).one_or_none()
        if batch is None:
            raise SourceError(f"lot {batch_id} absent de bronze.ingestion_batch")
        if batch.status != "SUCCEEDED":
            raise SourceError(f"lot {batch_id} au statut {batch.status} (SUCCEEDED attendu)")
        summary = json.loads(batch.sources_summary or "{}")
        for table, model in BRONZE_MODELS.items():
            cols = [*TECHNICAL, *selected_columns(table)]
            stmt = (select(*(model.__table__.c[c] for c in cols))
                    .where(model.__table__.c.batch_id == batch_uuid)
                    .order_by(model.__table__.c.source_record_index))
            rows[table] = [dict(r._mapping) for r in conn.execute(stmt)]
        conn.rollback()   # rien à valider : transaction en lecture seule
    versions = {t: (summary.get(t) or {}).get("rules_version") for t in BRONZE_MODELS}
    return BronzeBatch(batch_id=batch_id, status=batch.status, rules_versions=versions, rows=rows)


def verify_checksums(engine: Engine, batch_id: str) -> dict[str, int]:
    """Recalcule row_checksum (json-values-v1) depuis TOUTES les valeurs source stockées.

    Les colonnes personnelles sont lues ici uniquement pour recalculer l'empreinte, en
    mémoire, sans jamais être conservées, affichées ni renvoyées : seul le nombre
    d'écarts par table est retourné.
    """
    batch_uuid = uuid.UUID(batch_id)
    mismatches: dict[str, int] = {}
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        for table, model in BRONZE_MODELS.items():
            cols = source_columns(model)
            stmt = (select(model.__table__.c.row_checksum, *(model.__table__.c[c] for c in cols))
                    .where(model.__table__.c.batch_id == batch_uuid))
            mismatches[table] = sum(
                checksum_row(list(r[1:])) != r[0] for r in conn.execute(stmt))
        conn.rollback()
    return mismatches


def description_confidentiality(engine: Engine, batch_id: str) -> int:
    """SIL-RGPD-13 : nombre de descriptions de maintenance contenant un nom ou un badge
    d'opérateur du lot. Comparaison EN MÉMOIRE ; seul le comptage est renvoyé."""
    batch_uuid = uuid.UUID(batch_id)
    inc, mnt = RelevesIncidents.__table__, Maintenance.__table__
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        idents = {v for row in conn.execute(select(inc.c.operator_name, inc.c.operator_badge)
                                            .where(inc.c.batch_id == batch_uuid))
                  for v in row if v and len(v.strip()) >= 3}
        descriptions = [d for (d,) in conn.execute(select(mnt.c.description).where(mnt.c.batch_id == batch_uuid)) if d]
        conn.rollback()
    low = {i.casefold() for i in idents}
    return sum(any(i in d.casefold() for i in low) for d in descriptions)
