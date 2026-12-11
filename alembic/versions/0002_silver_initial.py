"""Création initiale du schéma silver en 3FN (migration manuelle).

⚠️ PROPOSITION À RELIRE AVANT APPLICATION — ne pas lancer `make migrate` sans validation.
Aperçu SQL (sans connexion à la base) :
    uv run --env-file .env alembic upgrade 0001_bronze_initial:0002_silver_initial --sql

Contenu : schéma silver, table de suivi silver_run, quatre entités (machine, telemetry,
incident, maintenance), leurs quatre tables de provenance vers Bronze et le journal
maintenance_machine_correction.
Révision de l'étape 3-A (réponses métier du 2026-12-11, migration encore jamais appliquée) :
horodatages UTC en timestamptz, unicité horaire de la télémétrie, rang d'émission et
émission retenue dans telemetry_provenance, échelle de gravité 1..5, journal des
corrections de machine, empreinte des règles dans silver_run.
Aucune donnée n'est chargée par cette migration. Aucune table Bronze n'est modifiée :
seules des clés étrangères Silver -> Bronze sont créées.
Miroir exact de silver/models.py (vérifié par tests/test_silver_models.py).

Revision ID: 0002_silver_initial
Revises: 0001_bronze_initial
Create Date: 2026-12-11
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_silver_initial"
down_revision: str | None = "0001_bronze_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "silver"
BRONZE = "bronze"
CHECKSUM_FORMAT = "row_checksum ~ '^[0-9a-f]{64}$'"
RULES_SHA256_FORMAT = "silver_rules_sha256 ~ '^[0-9a-f]{64}$'"
MMC = "maintenance_machine_correction"

# Provenance : (table Silver, colonne de l'entité, type, table Silver référencée, table Bronze source)
PROVENANCE = (
    ("machine_provenance", "machine_code", sa.Text, "machine", "machine"),
    ("telemetry_provenance", "telemetry_id", sa.BigInteger, "telemetry", "telemetry"),
    ("incident_provenance", "incident_id", sa.Text, "incident", "releves_incidents"),
    ("maintenance_provenance", "maintenance_id", sa.Text, "maintenance", "maintenance"),
)
# telemetry_provenance : colonnes et index propres aux réémissions (SIL-DEDUP-01)
TELEMETRY_PROVENANCE_INDEXES = (
    ("uq_telemetry_provenance_telemetry_id_emission_rank", ["telemetry_id", "emission_rank"], {}),
    ("uq_telemetry_provenance_retained", ["telemetry_id"], {"postgresql_where": sa.text("is_retained")}),
)


def _run_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(["silver_run_id"], [f"{SCHEMA}.silver_run.silver_run_id"],
                                   name=op.f(f"fk_{table}_silver_run_id_silver_run"))


def _machine_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(["machine_code"], [f"{SCHEMA}.machine.machine_code"],
                                   name=op.f(f"fk_{table}_machine_code_machine"))


def upgrade() -> None:
    # 1. Schéma avant les tables
    op.execute(sa.schema.CreateSchema(SCHEMA, if_not_exists=True))

    # 2. Suivi des constructions Silver (référence le lot Bronze source)
    op.create_table(
        "silver_run",
        sa.Column("silver_run_id", sa.Uuid(), nullable=False),
        sa.Column("source_batch_id", sa.Uuid(), nullable=False),
        sa.Column("silver_rules_version", sa.Text(), nullable=False),
        sa.Column("silver_rules_sha256", sa.CHAR(64), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("run_status", sa.Text(), nullable=False),
        sa.Column("publication_status", sa.Text(), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("summary", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.PrimaryKeyConstraint("silver_run_id", name=op.f("pk_silver_run")),
        sa.ForeignKeyConstraint(["source_batch_id"], [f"{BRONZE}.ingestion_batch.batch_id"],
                                name=op.f("fk_silver_run_source_batch_id_ingestion_batch")),
        sa.CheckConstraint("run_status IN ('RUNNING', 'SUCCEEDED', 'FAILED')",
                           name=op.f("ck_silver_run_run_status_values")),
        sa.CheckConstraint("publication_status IN ('DRAFT', 'EN_REVUE', 'PUBLISHED', 'WITHDRAWN')",
                           name=op.f("ck_silver_run_publication_status_values")),
        sa.CheckConstraint("publication_status <> 'PUBLISHED' OR run_status = 'SUCCEEDED'",
                           name=op.f("ck_silver_run_published_requires_success")),
        sa.CheckConstraint("publication_status <> 'PUBLISHED' OR published_at IS NOT NULL",
                           name=op.f("ck_silver_run_published_requires_date")),
        sa.CheckConstraint("ended_at IS NULL OR ended_at >= started_at",
                           name=op.f("ck_silver_run_ended_after_started")),
        sa.CheckConstraint(RULES_SHA256_FORMAT, name=op.f("ck_silver_run_rules_sha256_format")),
        schema=SCHEMA,
        comment="Suivi des constructions Silver (lot source, règles, publication)",
    )
    # Au plus une construction publiée à la fois
    op.create_index("uq_silver_run_single_published", "silver_run", ["publication_status"],
                    unique=True, schema=SCHEMA,
                    postgresql_where=sa.text("publication_status = 'PUBLISHED'"))

    # 3. machine (référentiel, référencé par les trois autres entités)
    op.create_table(
        "machine",
        sa.Column("machine_code", sa.Text(), nullable=False),
        sa.Column("silver_run_id", sa.Uuid(), nullable=False),
        sa.Column("commissioning_date", sa.Date(), nullable=True),
        sa.Column("max_daily_capacity", sa.Integer(), nullable=True),
        sa.Column("max_hourly_capacity_pieces", sa.Integer(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("production_line", sa.Text(), nullable=True),
        sa.Column("location", sa.Text(), nullable=True),
        sa.Column("criticality", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("machine_code", name=op.f("pk_machine")),
        _run_fk("machine"),
        schema=SCHEMA,
        comment="Référentiel machines (source : INSERT INTO machine)",
    )

    # 4. telemetry : une observation par machine et par heure UTC (SIL-DEDUP-01) ;
    #    clé technique attribuée par le pipeline (pas de séquence)
    op.create_table(
        "telemetry",
        sa.Column("telemetry_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("silver_run_id", sa.Uuid(), nullable=False),
        sa.Column("machine_code", sa.Text(), nullable=False),
        sa.Column("observed_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("temperature_c", sa.Numeric(), nullable=True),
        sa.Column("pressure_bar", sa.Numeric(), nullable=True),
        sa.Column("voltage_mean_v", sa.Numeric(), nullable=True),
        sa.Column("rotation_mean_rpm", sa.Numeric(), nullable=True),
        sa.Column("pieces_produced", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("telemetry_id", name=op.f("pk_telemetry")),
        _run_fk("telemetry"),
        _machine_fk("telemetry"),
        sa.UniqueConstraint("machine_code", "observed_at_utc",
                            name=op.f("uq_telemetry_machine_code_observed_at_utc")),
        schema=SCHEMA,
        comment="Observations horaires de télémétrie (UTC, dernière émission retenue)",
    )

    # 5. incident : date + time fusionnés en instant UTC ; aucune donnée opérateur
    op.create_table(
        "incident",
        sa.Column("incident_id", sa.Text(), nullable=False),
        sa.Column("silver_run_id", sa.Uuid(), nullable=False),
        sa.Column("machine_code", sa.Text(), nullable=False),
        sa.Column("occurred_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("severity", sa.SmallInteger(), nullable=True),
        sa.Column("shift", sa.Text(), nullable=True),
        sa.Column("type_surchauffe", sa.Boolean(), nullable=True),
        sa.Column("type_baisse_pression", sa.Boolean(), nullable=True),
        sa.Column("type_vibration", sa.Boolean(), nullable=True),
        sa.Column("type_bruit_mecanique", sa.Boolean(), nullable=True),
        sa.Column("type_surconsommation", sa.Boolean(), nullable=True),
        sa.Column("type_blocage_mecanique", sa.Boolean(), nullable=True),
        sa.Column("type_alarme_capteur", sa.Boolean(), nullable=True),
        sa.Column("type_arret_urgence", sa.Boolean(), nullable=True),
        sa.Column("type_defaut_qualite", sa.Boolean(), nullable=True),
        sa.PrimaryKeyConstraint("incident_id", name=op.f("pk_incident")),
        _run_fk("incident"),
        _machine_fk("incident"),
        sa.CheckConstraint("severity BETWEEN 1 AND 5", name=op.f("ck_incident_severity_scale")),
        schema=SCHEMA,
        comment="Incidents déclarés (UTC, sans données opérateur ; pas des labels de panne)",
    )
    op.create_index("ix_incident_machine_code", "incident", ["machine_code"], unique=False, schema=SCHEMA)

    # 6. maintenance : instant + décalage source conservé ; lien facultatif vers incident ;
    #    machine_code corrigé par la machine de l'incident associé (SIL-MNT-01)
    op.create_table(
        "maintenance",
        sa.Column("maintenance_id", sa.Text(), nullable=False),
        sa.Column("silver_run_id", sa.Uuid(), nullable=False),
        sa.Column("machine_code", sa.Text(), nullable=False),
        sa.Column("maintenance_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("maintenance_at_utc_offset_minutes", sa.SmallInteger(), nullable=False),
        sa.Column("maintenance_type", sa.Text(), nullable=True),
        sa.Column("action_type", sa.Text(), nullable=True),
        sa.Column("component", sa.Text(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("related_incident_id", sa.Text(), nullable=True),
        sa.Column("duration_hours", sa.Numeric(), nullable=True),
        sa.PrimaryKeyConstraint("maintenance_id", name=op.f("pk_maintenance")),
        _run_fk("maintenance"),
        _machine_fk("maintenance"),
        sa.ForeignKeyConstraint(["related_incident_id"], [f"{SCHEMA}.incident.incident_id"],
                                name=op.f("fk_maintenance_related_incident_id_incident")),
        schema=SCHEMA,
        comment="Interventions de maintenance (machine de l'incident associé faisant foi)",
    )
    op.create_index("ix_maintenance_machine_code", "maintenance", ["machine_code"],
                    unique=False, schema=SCHEMA)
    op.create_index("ix_maintenance_related_incident_id", "maintenance", ["related_incident_id"],
                    unique=False, schema=SCHEMA)

    # 7. Provenance : N lignes Bronze -> 1 entité Silver ; FK composite vers la ligne Bronze
    for table, entity_col, entity_type, entity_table, bronze_table in PROVENANCE:
        telemetry = table == "telemetry_provenance"
        extra = (
            sa.Column("emission_rank", sa.SmallInteger(), nullable=False),
            sa.Column("is_retained", sa.Boolean(), nullable=False),
            sa.CheckConstraint("emission_rank >= 1", name=op.f(f"ck_{table}_emission_rank_positive")),
        ) if telemetry else ()
        op.create_table(
            table,
            sa.Column("batch_id", sa.Uuid(), nullable=False),
            sa.Column("source_record_index", sa.Integer(), nullable=False),
            sa.Column("row_checksum", sa.CHAR(64), nullable=False),
            sa.Column(entity_col, entity_type(), nullable=False),
            *extra,
            sa.PrimaryKeyConstraint("batch_id", "source_record_index", name=op.f(f"pk_{table}")),
            sa.ForeignKeyConstraint(
                ["batch_id", "source_record_index"],
                [f"{BRONZE}.{bronze_table}.batch_id", f"{BRONZE}.{bronze_table}.source_record_index"],
                name=op.f(f"fk_{table}_batch_id_{bronze_table}"),
            ),
            sa.ForeignKeyConstraint(
                [entity_col], [f"{SCHEMA}.{entity_table}.{entity_col}"], ondelete="CASCADE",
                name=op.f(f"fk_{table}_{entity_col}_{entity_table}"),
            ),
            sa.CheckConstraint(CHECKSUM_FORMAT, name=op.f(f"ck_{table}_row_checksum_format")),
            schema=SCHEMA,
        )
        if telemetry:
            for name, columns, kw in TELEMETRY_PROVENANCE_INDEXES:
                op.create_index(name, table, columns, unique=True, schema=SCHEMA, **kw)
        else:
            op.create_index(f"ix_{table}_{entity_col}", table, [entity_col], unique=False, schema=SCHEMA)

    # 8. Journal des corrections de machine des maintenances (SIL-MNT-01)
    op.create_table(
        MMC,
        sa.Column("maintenance_id", sa.Text(), nullable=False),
        sa.Column("silver_run_id", sa.Uuid(), nullable=False),
        sa.Column("related_incident_id", sa.Text(), nullable=False),
        sa.Column("original_machine_code", sa.Text(), nullable=False),
        sa.Column("corrected_machine_code", sa.Text(), nullable=False),
        sa.Column("maintenance_batch_id", sa.Uuid(), nullable=False),
        sa.Column("maintenance_source_record_index", sa.Integer(), nullable=False),
        sa.Column("incident_batch_id", sa.Uuid(), nullable=False),
        sa.Column("incident_source_record_index", sa.Integer(), nullable=False),
        sa.Column("rule_ref", sa.Text(), nullable=False),
        sa.Column("justification", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("maintenance_id", name=op.f(f"pk_{MMC}")),
        sa.ForeignKeyConstraint(["maintenance_id"], [f"{SCHEMA}.maintenance.maintenance_id"],
                                ondelete="CASCADE", name=op.f(f"fk_{MMC}_maintenance")),
        sa.ForeignKeyConstraint(["silver_run_id"], [f"{SCHEMA}.silver_run.silver_run_id"],
                                name=op.f(f"fk_{MMC}_silver_run")),
        sa.ForeignKeyConstraint(["related_incident_id"], [f"{SCHEMA}.incident.incident_id"],
                                name=op.f(f"fk_{MMC}_incident")),
        sa.ForeignKeyConstraint(["corrected_machine_code"], [f"{SCHEMA}.machine.machine_code"],
                                name=op.f(f"fk_{MMC}_machine")),
        sa.ForeignKeyConstraint(
            ["maintenance_batch_id", "maintenance_source_record_index"],
            [f"{BRONZE}.maintenance.batch_id", f"{BRONZE}.maintenance.source_record_index"],
            name=op.f(f"fk_{MMC}_bronze_maintenance")),
        sa.ForeignKeyConstraint(
            ["incident_batch_id", "incident_source_record_index"],
            [f"{BRONZE}.releves_incidents.batch_id", f"{BRONZE}.releves_incidents.source_record_index"],
            name=op.f(f"fk_{MMC}_bronze_incident")),
        sa.CheckConstraint("original_machine_code <> corrected_machine_code",
                           name=op.f(f"ck_{MMC}_machine_changed")),
        schema=SCHEMA,
        comment="Journal des corrections de machine des maintenances (SIL-MNT-01)",
    )


def downgrade() -> None:
    # Ordre inverse : journal, provenance, entités dépendantes, machine, suivi, puis schéma.
    # DropSchema sans CASCADE : échoue si un objet imprévu existe dans silver (sécurité).
    op.drop_table(MMC, schema=SCHEMA)
    for table, entity_col, _, _, _ in reversed(PROVENANCE):
        if table == "telemetry_provenance":
            for name, _, _ in reversed(TELEMETRY_PROVENANCE_INDEXES):
                op.drop_index(name, table_name=table, schema=SCHEMA)
        else:
            op.drop_index(f"ix_{table}_{entity_col}", table_name=table, schema=SCHEMA)
        op.drop_table(table, schema=SCHEMA)
    op.drop_index("ix_maintenance_related_incident_id", table_name="maintenance", schema=SCHEMA)
    op.drop_index("ix_maintenance_machine_code", table_name="maintenance", schema=SCHEMA)
    op.drop_table("maintenance", schema=SCHEMA)
    op.drop_index("ix_incident_machine_code", table_name="incident", schema=SCHEMA)
    op.drop_table("incident", schema=SCHEMA)
    op.drop_table("telemetry", schema=SCHEMA)
    op.drop_table("machine", schema=SCHEMA)
    op.drop_index("uq_silver_run_single_published", table_name="silver_run", schema=SCHEMA)
    op.drop_table("silver_run", schema=SCHEMA)
    op.execute(sa.schema.DropSchema(SCHEMA))
