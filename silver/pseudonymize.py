"""Pseudonymisation HMAC-SHA256 des opérateurs et mise en attente des commentaires (SIL-RGPD-10/12).

Usage :
    uv run --env-file .env python -m silver.pseudonymize --init-key   # crée la clé locale (une fois)
    uv run --env-file .env python -m silver.pseudonymize --check      # comptages, aucune écriture
    uv run --env-file .env python -m silver.pseudonymize --apply      # remplit silver_restricted

Principes :
- clé secrète de 32 octets dans un fichier HORS du dépôt Git (défaut :
  ~/.indusense/silver_pseudo_key, ou variable SILVER_PSEUDO_KEY_FILE) ; jamais affichée,
  jamais stockée en base (seule une empreinte HMAC de contrôle l'est) ;
- nom et badge pseudonymisés séparément, avec séparation de domaine : un badge n'est pas
  supposé identifier une personne ;
- commentaires : aucun n'est qualifié publiable (aucune liste contrôlée reçue) ; tous sont
  EN_ATTENTE avec leur provenance Bronze et une empreinte HMAC (regroupement sans texte) ;
- les valeurs brutes ne sont lues qu'en mémoire, en lecture seule, et ne sont ni affichées,
  ni journalisées, ni écrites ;
- idempotent : --apply remplace le contenu restreint ; le Silver n'est pas reconstruit.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import hmac
import os
import secrets
import sys
import uuid
from pathlib import Path

from sqlalchemy import Engine, delete, func, select, text

from bronze.models import RelevesIncidents
from silver.models import SilverRun
from silver.restricted_models import IncidentCommentPending, IncidentOperatorPseudonym, PseudonymKey
from silver.source import make_engine

KEY_VERSION = "k1"
ALGORITHM = "HMAC-SHA256"
EXPECTED_REVISION = "0003_silver_restricted"
DEFAULT_KEY_FILE = Path.home() / ".indusense" / "silver_pseudo_key"


class PseudonymKeyError(RuntimeError):
    """Clé absente, invalide ou différente de celle déjà utilisée."""


def key_path() -> Path:
    return Path(os.environ.get("SILVER_PSEUDO_KEY_FILE", DEFAULT_KEY_FILE))


def init_key(path: Path | None = None) -> Path:
    """Crée une clé aléatoire de 32 octets (refuse d'écraser une clé existante)."""
    path = path or key_path()
    if path.exists():
        raise PseudonymKeyError("une clé existe déjà : elle n'est pas remplacée")
    repo = Path(__file__).resolve().parent.parent
    if repo in path.resolve().parents:
        raise PseudonymKeyError("la clé doit être stockée hors du dépôt Git")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(secrets.token_hex(32), encoding="ascii")
    return path


def load_key(path: Path | None = None) -> bytes:
    path = path or key_path()
    if not path.exists():
        raise PseudonymKeyError("clé de pseudonymisation absente (lancer --init-key)")
    key = bytes.fromhex(path.read_text(encoding="ascii").strip())
    if len(key) < 32:
        raise PseudonymKeyError("clé trop courte (32 octets minimum)")
    return key


def normalize(kind: str, value: str) -> str:
    """Normalisation documentée : espaces réduits ; casse ignorée pour les noms seulement."""
    v = " ".join(value.split())
    return v.casefold() if kind == "operator_name" else v


def pseudonym(key: bytes, kind: str, value: str | None) -> str | None:
    """HMAC-SHA256(clé, domaine || valeur normalisée). Domaine : operator_name, operator_badge, comment."""
    if value is None or not value.strip():
        return None
    message = f"indusense/{kind}/v1\x1f{normalize(kind, value)}".encode("utf-8")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def key_fingerprint(key: bytes) -> str:
    return hmac.new(key, b"indusense/key-fingerprint/v1", hashlib.sha256).hexdigest()


def build_rows(engine: Engine, key: bytes) -> tuple[dict, list[dict], list[dict]]:
    """Lit (lecture seule, en mémoire) les colonnes opérateur du lot de la construction EN_REVUE."""
    run, ri = SilverRun.__table__, RelevesIncidents.__table__
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        r = conn.execute(select(run.c.silver_run_id, run.c.source_batch_id)
                         .where(run.c.publication_status == "EN_REVUE")).one()
        source = conn.execute(select(ri.c.source_record_index, ri.c.incident_id, ri.c.operator_name,
                                     ri.c.operator_badge, ri.c.comment)
                              .where(ri.c.batch_id == r.source_batch_id)
                              .order_by(ri.c.source_record_index)).all()
        conn.rollback()
    base = lambda row: {"batch_id": r.source_batch_id, "source_record_index": row.source_record_index,  # noqa: E731
                        "incident_id": row.incident_id, "silver_run_id": r.silver_run_id,
                        "key_version": KEY_VERSION}
    operators = [{**base(row), "operator_name_pseudonym": pseudonym(key, "operator_name", row.operator_name),
                  "operator_badge_pseudonym": pseudonym(key, "operator_badge", row.operator_badge)}
                 for row in source]
    comments = [{**base(row), "comment_fingerprint": pseudonym(key, "comment", row.comment),
                 "qualification_status": "EN_ATTENTE"} for row in source]
    key_row = {"key_version": KEY_VERSION, "algorithm": ALGORITHM, "key_fingerprint": key_fingerprint(key),
               "created_at": dt.datetime.now(dt.UTC)}
    return key_row, operators, comments


def summary(operators: list[dict], comments: list[dict]) -> dict:
    """Comptages seulement (aucun pseudonyme, aucune valeur)."""
    return {
        "lignes": len(operators),
        "pseudonymes_nom_distincts": len({o["operator_name_pseudonym"] for o in operators} - {None}),
        "pseudonymes_badge_distincts": len({o["operator_badge_pseudonym"] for o in operators} - {None}),
        "badges_associes_a_plusieurs_noms": sum(
            1 for b in {o["operator_badge_pseudonym"] for o in operators} - {None}
            if len({o["operator_name_pseudonym"] for o in operators if o["operator_badge_pseudonym"] == b}) > 1),
        "commentaires_en_attente": sum(c["qualification_status"] == "EN_ATTENTE" for c in comments),
        "empreintes_commentaire_distinctes": len({c["comment_fingerprint"] for c in comments} - {None}),
    }


def apply(engine: Engine, key: bytes) -> dict:
    with engine.connect() as conn:
        revision = conn.execute(text("SELECT version_num FROM public.alembic_version")).scalar_one()
    if revision != EXPECTED_REVISION:
        raise RuntimeError(f"migration {EXPECTED_REVISION} non appliquée (révision : {revision})")
    key_row, operators, comments = build_rows(engine, key)
    k = PseudonymKey.__table__
    with engine.begin() as conn:
        existing = conn.execute(select(k.c.key_fingerprint).where(k.c.key_version == KEY_VERSION)).scalar_one_or_none()
        if existing is None:
            conn.execute(k.insert(), [key_row])
        elif existing != key_row["key_fingerprint"]:
            raise PseudonymKeyError("la clé locale diffère de la clé k1 déjà utilisée : refus")
        for model, rows in ((IncidentOperatorPseudonym, operators), (IncidentCommentPending, comments)):
            conn.execute(delete(model.__table__))
            conn.execute(model.__table__.insert(), rows)
            n = conn.execute(select(func.count()).select_from(model.__table__)).scalar_one()
            if n != len(rows):
                raise RuntimeError(f"{model.__tablename__} : {n} lignes, {len(rows)} attendues")
    return summary(operators, comments)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pseudonymisation des opérateurs (silver_restricted)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--init-key", action="store_true")
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    if args.init_key:
        init_key()
        print("Clé créée hors du dépôt (valeur non affichée).")
        return 0
    engine, key = make_engine(), load_key()
    if args.check:
        _, operators, comments = build_rows(engine, key)
        print("CHECK (aucune écriture) :", summary(operators, comments))
    else:
        print("APPLIQUÉ :", apply(engine, key))
    return 0


if __name__ == "__main__":
    sys.exit(main())
