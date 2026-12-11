"""Schéma silver_restricted : pseudonymes HMAC-SHA256 des opérateurs et commentaires en attente.

Aucune donnée n'est chargée par cette migration (voir silver/pseudonymize.py).
Accès restreint : USAGE et privilèges révoqués pour PUBLIC ; lecture accordée au rôle
NOLOGIN silver_restricted_reader. Limite : un superutilisateur ou le propriétaire du schéma
conserve l'accès (documenté dans config/silver/options_rgpd_operateurs.md).
Miroir de silver/restricted_models.py (vérifié par tests/test_silver_restricted.py).

Revision ID: 0003_silver_restricted
Revises: 0002_silver_initial
Create Date: 2026-12-11
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_silver_restricted"
down_revision: str | None = "0002_silver_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "silver_restricted"
ROLE = "silver_restricted_reader"
HEX64 = "~ '^[0-9a-f]{64}$'"


def _source_columns():
    return (
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("source_record_index", sa.Integer(), nullable=False),
        sa.Column("incident_id", sa.Text(), nullable=False),
        sa.Column("silver_run_id", sa.Uuid(), nullable=False),
    )


def _source(table: str):
    return (
        sa.PrimaryKeyConstraint("batch_id", "source_record_index", name=op.f(f"pk_{table}")),
        sa.ForeignKeyConstraint(["batch_id", "source_record_index"],
                                ["bronze.releves_incidents.batch_id", "bronze.releves_incidents.source_record_index"],
                                name=op.f(f"fk_{table}_bronze_releves_incidents")),
        sa.ForeignKeyConstraint(["silver_run_id"], ["silver.silver_run.silver_run_id"],
                                name=op.f(f"fk_{table}_silver_run")),
        sa.ForeignKeyConstraint(["key_version"], [f"{SCHEMA}.pseudonym_key.key_version"],
                                name=op.f(f"fk_{table}_key")),
    )


def upgrade() -> None:
    op.execute(sa.schema.CreateSchema(SCHEMA, if_not_exists=True))
    op.create_table(
        "pseudonym_key",
        sa.Column("key_version", sa.Text(), nullable=False),
        sa.Column("algorithm", sa.Text(), nullable=False),
        sa.Column("key_fingerprint", sa.CHAR(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("key_version", name=op.f("pk_pseudonym_key")),
        sa.CheckConstraint(f"key_fingerprint {HEX64}", name=op.f("ck_pseudonym_key_key_fingerprint_format")),
        schema=SCHEMA,
        comment="Versions de clé HMAC (empreinte seulement, clé hors base et hors Git)",
    )
    op.create_table(
        "incident_operator_pseudonym",
        *_source_columns(),
        sa.Column("operator_name_pseudonym", sa.CHAR(64), nullable=True),
        sa.Column("operator_badge_pseudonym", sa.CHAR(64), nullable=True),
        sa.Column("key_version", sa.Text(), nullable=False),
        *_source("incident_operator_pseudonym"),
        sa.CheckConstraint(f"operator_name_pseudonym IS NULL OR operator_name_pseudonym {HEX64}",
                           name=op.f("ck_incident_operator_pseudonym_name_pseudonym_format")),
        sa.CheckConstraint(f"operator_badge_pseudonym IS NULL OR operator_badge_pseudonym {HEX64}",
                           name=op.f("ck_incident_operator_pseudonym_badge_pseudonym_format")),
        schema=SCHEMA,
        comment="Pseudonymes HMAC-SHA256 nom / badge (accès restreint)",
    )
    op.create_table(
        "incident_comment_pending",
        *_source_columns(),
        sa.Column("comment_fingerprint", sa.CHAR(64), nullable=True),
        sa.Column("qualification_status", sa.Text(), nullable=False),
        sa.Column("key_version", sa.Text(), nullable=False),
        *_source("incident_comment_pending"),
        sa.CheckConstraint("qualification_status IN ('EN_ATTENTE', 'QUALIFIE_PUBLIABLE', 'REJETE')",
                           name=op.f("ck_incident_comment_pending_qualification_status_values")),
        sa.CheckConstraint(f"comment_fingerprint IS NULL OR comment_fingerprint {HEX64}",
                           name=op.f("ck_incident_comment_pending_comment_fingerprint_format")),
        schema=SCHEMA,
        comment="Commentaires en attente de qualification (empreinte HMAC, provenance Bronze)",
    )
    # Restrictions d'accès réellement appliquées
    op.execute(f"REVOKE ALL ON SCHEMA {SCHEMA} FROM PUBLIC")
    op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {SCHEMA} FROM PUBLIC")
    op.execute(f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLE}') "
               f"THEN CREATE ROLE {ROLE} NOLOGIN; END IF; END $$")
    op.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO {ROLE}")
    op.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA {SCHEMA} TO {ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {SCHEMA} FROM {ROLE}")
    op.execute(f"REVOKE ALL ON SCHEMA {SCHEMA} FROM {ROLE}")
    op.drop_table("incident_comment_pending", schema=SCHEMA)
    op.drop_table("incident_operator_pseudonym", schema=SCHEMA)
    op.drop_table("pseudonym_key", schema=SCHEMA)
    op.execute(sa.schema.DropSchema(SCHEMA))
    op.execute(f"DROP ROLE IF EXISTS {ROLE}")
