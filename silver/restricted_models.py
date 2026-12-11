"""Schéma à accès restreint ``silver_restricted`` : pseudonymes des opérateurs et commentaires en attente.

- Aucun identifiant brut (nom, badge, commentaire) n'est stocké : uniquement des
  HMAC-SHA256 calculés avec une clé secrète conservée HORS de Git et hors de la base.
- Nom et badge sont pseudonymisés SÉPARÉMENT : un badge n'est pas supposé identifier
  une personne (badges partagés, D-32).
- Clé primaire = ligne Bronze source (batch_id, source_record_index) : la provenance est
  conservée, y compris pour un incident exclu du Silver analytique (SIL-INC-10).
- Accès : schéma et tables révoqués pour PUBLIC ; lecture via le rôle
  ``silver_restricted_reader`` (migration 0003). Ce sont des données PSEUDONYMISÉES,
  donc toujours personnelles au sens du RGPD.
"""
import datetime as dt
import uuid

from sqlalchemy import CHAR, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Integer, Text
from sqlalchemy.orm import Mapped, mapped_column

from bronze.models import SCHEMA as BRONZE_SCHEMA
from bronze.models import Base
from silver.models import SCHEMA as SILVER_SCHEMA

SCHEMA = "silver_restricted"
READER_ROLE = "silver_restricted_reader"
COMMENT_STATUSES = ("EN_ATTENTE", "QUALIFIE_PUBLIABLE", "REJETE")
HEX64 = "~ '^[0-9a-f]{64}$'"


def _source_fk(table: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["batch_id", "source_record_index"],
        [f"{BRONZE_SCHEMA}.releves_incidents.batch_id", f"{BRONZE_SCHEMA}.releves_incidents.source_record_index"],
        name=f"fk_{table}_bronze_releves_incidents")


class PseudonymKey(Base):
    """Version de clé HMAC utilisée. Seule une empreinte de contrôle est stockée, jamais la clé."""

    __tablename__ = "pseudonym_key"
    __table_args__ = (
        CheckConstraint(f"key_fingerprint {HEX64}", name="key_fingerprint_format"),
        {"schema": SCHEMA, "comment": "Versions de clé HMAC (empreinte seulement, clé hors base et hors Git)"},
    )

    key_version: Mapped[str] = mapped_column(Text, primary_key=True)
    algorithm: Mapped[str] = mapped_column(Text, nullable=False)          # HMAC-SHA256
    key_fingerprint: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class IncidentOperatorPseudonym(Base):
    """Pseudonymes du nom et du badge de l'opérateur d'une ligne d'incident (séparés)."""

    __tablename__ = "incident_operator_pseudonym"
    __table_args__ = (
        _source_fk("incident_operator_pseudonym"),
        CheckConstraint(f"operator_name_pseudonym IS NULL OR operator_name_pseudonym {HEX64}",
                        name="name_pseudonym_format"),
        CheckConstraint(f"operator_badge_pseudonym IS NULL OR operator_badge_pseudonym {HEX64}",
                        name="badge_pseudonym_format"),
        {"schema": SCHEMA, "comment": "Pseudonymes HMAC-SHA256 nom / badge (accès restreint)"},
    )

    batch_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    source_record_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[str] = mapped_column(Text, nullable=False)
    silver_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(f"{SILVER_SCHEMA}.silver_run.silver_run_id", name="fk_incident_operator_pseudonym_silver_run"),
        nullable=False)
    operator_name_pseudonym: Mapped[str | None] = mapped_column(CHAR(64), nullable=True)
    operator_badge_pseudonym: Mapped[str | None] = mapped_column(CHAR(64), nullable=True)
    key_version: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.pseudonym_key.key_version", name="fk_incident_operator_pseudonym_key"),
        nullable=False)


class IncidentCommentPending(Base):
    """Commentaire d'incident NON qualifié : en attente, avec provenance, sans texte brut."""

    __tablename__ = "incident_comment_pending"
    __table_args__ = (
        _source_fk("incident_comment_pending"),
        CheckConstraint("qualification_status IN ('EN_ATTENTE', 'QUALIFIE_PUBLIABLE', 'REJETE')",
                        name="qualification_status_values"),
        CheckConstraint(f"comment_fingerprint IS NULL OR comment_fingerprint {HEX64}",
                        name="comment_fingerprint_format"),
        {"schema": SCHEMA, "comment": "Commentaires en attente de qualification (empreinte HMAC, provenance Bronze)"},
    )

    batch_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    source_record_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[str] = mapped_column(Text, nullable=False)
    silver_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(f"{SILVER_SCHEMA}.silver_run.silver_run_id", name="fk_incident_comment_pending_silver_run"),
        nullable=False)
    comment_fingerprint: Mapped[str | None] = mapped_column(CHAR(64), nullable=True)   # regroupe les doublons
    qualification_status: Mapped[str] = mapped_column(Text, nullable=False)
    key_version: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.pseudonym_key.key_version", name="fk_incident_comment_pending_key"),
        nullable=False)


RESTRICTED_MODELS = (PseudonymKey, IncidentOperatorPseudonym, IncidentCommentPending)
