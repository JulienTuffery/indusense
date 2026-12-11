"""Modèles SQLAlchemy 2.x de la couche Silver (schéma PostgreSQL ``silver``), en 3FN.

Étape 2 du TP2, révisée à l'étape 3-A après les réponses métier du 2026-12-11.
Migration correspondante NON appliquée : ``alembic/versions/0002_silver_initial.py``.
Dictionnaire de données détaillé : ``config/silver/dictionnaire_donnees_silver.md``.
Registre des décisions et questions : ``config/silver/registre_decisions_silver.md``.
Règles exécutées par le pipeline : ``config/silver/rules.yml``.

Principes appliqués
-------------------
- Base commune : le ``Base`` de ``bronze.models`` (même ``MetaData``, même convention de
  nommage). Son schéma par défaut est ``bronze`` : chaque modèle Silver déclare donc
  EXPLICITEMENT ``schema="silver"`` dans ``__table_args__``.
- Trois familles de tables :
    1. ``silver_run`` : suivi des constructions Silver (lot source, version et empreinte
       des règles, état d'exécution et de publication) ;
    2. entités métier en 3FN : ``machine``, ``telemetry``, ``incident``, ``maintenance`` ;
    3. provenance : une table par entité, une ligne par ligne Bronze utilisée
       (``batch_id``, ``source_record_index``, ``row_checksum``). Une entité Silver peut
       provenir de PLUSIEURS lignes Bronze (relation N:1) : c'est le cas des relevés de
       télémétrie réémis (SIL-DEDUP-01), dont toutes les émissions sont conservées ;
    4. journal : ``maintenance_machine_correction`` (corrections SIL-MNT-01).
- Contraintes en base : structurelles (identité, rattachement, temps de l'observation),
  techniques (suivi, format de checksum) et règles métier VALIDÉES (unicité horaire de la
  télémétrie, échelle de gravité 1..5). Aucune borne physique n'est imposée : les règles
  d'atypie sont des détections (config/silver/rules.yml), pas des contraintes.
- RGPD : ``operator_name``, ``operator_badge`` et ``comment`` ne sont PAS repris dans
  Silver (SIL-RGPD-01). Le métier souhaite les conserver sous forme anonymisée ; la
  méthode est en attente (SIL-RGPD-10) : aucune table opérateur n'est créée.
- Les noms de classes Machine, Telemetry et Maintenance existent aussi dans
  ``bronze.models`` (même registre) : les relations utilisent donc des chemins
  des références différées (``relationship(lambda: Machine)``) : un chemin textuel
  ``"silver.models.Machine"`` serait confondu avec le schéma ``silver``.
"""
import datetime as dt
import uuid
from decimal import Decimal

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, WriteOnlyMapped, mapped_column, relationship

from bronze.models import SCHEMA as BRONZE_SCHEMA
from bronze.models import Base

SCHEMA = "silver"

RUN_STATUSES = ("RUNNING", "SUCCEEDED", "FAILED")
PUBLICATION_STATUSES = ("DRAFT", "EN_REVUE", "PUBLISHED", "WITHDRAWN")

# Colonnes Bronze volontairement NON reprises dans Silver (minimisation RGPD proposée)
EXCLUDED_PERSONAL_COLUMNS = frozenset({"operator_name", "operator_badge", "comment"})

# Contrôle technique du format d'un SHA-256 hexadécimal (version json-values-v1)
CHECKSUM_FORMAT = "row_checksum ~ '^[0-9a-f]{64}$'"
RULES_SHA256_FORMAT = "silver_rules_sha256 ~ '^[0-9a-f]{64}$'"


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


# ---------------------------------------------------------------------------
# Suivi des constructions Silver
# ---------------------------------------------------------------------------
class SilverRun(Base):
    """Une construction de la couche Silver à partir d'UN lot Bronze explicite.

    Granularité : une ligne = une exécution de la transformation Bronze -> Silver.
    Clé primaire : silver_run_id. Clé étrangère : source_batch_id -> bronze.ingestion_batch.
    DF : silver_run_id -> tous les autres attributs.
    Les versions de typage et de checksum Bronze ne sont pas recopiées : elles dépendent
    du lot source (bronze.ingestion_batch.sources_summary) et non de l'exécution.
    Constructions successives : les tables d'entités ne contiennent qu'UNE construction
    (la publiée) ; une reconstruction remplace leur contenu dans une seule transaction.
    L'historique des exécutions reste dans silver_run (P-10).
    """

    __tablename__ = "silver_run"
    __table_args__ = (
        CheckConstraint(_in("run_status", RUN_STATUSES), name="run_status_values"),
        CheckConstraint(_in("publication_status", PUBLICATION_STATUSES), name="publication_status_values"),
        # Contraintes techniques proposées : on ne publie qu'une exécution réussie, datée
        CheckConstraint("publication_status <> 'PUBLISHED' OR run_status = 'SUCCEEDED'",
                        name="published_requires_success"),
        CheckConstraint("publication_status <> 'PUBLISHED' OR published_at IS NOT NULL",
                        name="published_requires_date"),
        CheckConstraint("ended_at IS NULL OR ended_at >= started_at", name="ended_after_started"),
        CheckConstraint(RULES_SHA256_FORMAT, name="rules_sha256_format"),
        # Au plus une construction publiée à la fois
        Index("uq_silver_run_single_published", "publication_status", unique=True,
              postgresql_where=text("publication_status = 'PUBLISHED'")),
        {"schema": SCHEMA, "comment": "Suivi des constructions Silver (lot source, règles, publication)"},
    )

    silver_run_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    source_batch_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(f"{BRONZE_SCHEMA}.ingestion_batch.batch_id"), nullable=False, index=False)
    silver_rules_version: Mapped[str] = mapped_column(Text, nullable=False)        # rules.yml : version
    silver_rules_sha256: Mapped[str] = mapped_column(CHAR(64), nullable=False)     # empreinte du fichier
    started_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    run_status: Mapped[str] = mapped_column(Text, nullable=False)
    publication_status: Mapped[str] = mapped_column(Text, nullable=False)
    published_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    summary: Mapped[dict | None] = mapped_column(JSONB, nullable=True)   # comptages, rejets


# ---------------------------------------------------------------------------
# Entités métier (3FN)
# ---------------------------------------------------------------------------
class Machine(Base):
    """Référentiel des machines.

    Granularité : une ligne = une machine. PK : machine_code (unicité vérifiée : 15/15).
    DF : machine_code -> tous les attributs. Aucune DF entre attributs non clés observée
    (ligne, atelier, modèle, criticité et capacités varient indépendamment) : 3FN.
    """

    __tablename__ = "machine"
    __table_args__ = {"schema": SCHEMA, "comment": "Référentiel machines (source : INSERT INTO machine)"}

    machine_code: Mapped[str] = mapped_column(Text, primary_key=True)
    silver_run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey(f"{SCHEMA}.silver_run.silver_run_id"),
                                                     nullable=False)
    commissioning_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    max_daily_capacity: Mapped[int | None] = mapped_column(Integer, nullable=True)            # pièces/jour (à confirmer)
    max_hourly_capacity_pieces: Mapped[int | None] = mapped_column(Integer, nullable=True)    # pièces/heure
    model: Mapped[str | None] = mapped_column(Text, nullable=True)
    production_line: Mapped[str | None] = mapped_column(Text, nullable=True)
    location: Mapped[str | None] = mapped_column(Text, nullable=True)
    criticality: Mapped[str | None] = mapped_column(Text, nullable=True)

    telemetry: WriteOnlyMapped["Telemetry"] = relationship(
        lambda: Telemetry, back_populates="machine")
    incidents: Mapped[list["Incident"]] = relationship(
        lambda: Incident, back_populates="machine")
    maintenances: Mapped[list["Maintenance"]] = relationship(
        lambda: Maintenance, back_populates="machine")
    provenance: Mapped[list["MachineProvenance"]] = relationship(
        lambda: MachineProvenance, back_populates="machine", cascade="all, delete-orphan")


class Telemetry(Base):
    """Observation horaire de télémétrie d'une machine.

    Granularité CONFIRMÉE : une ligne = une machine à une heure UTC (un relevé attendu par
    machine et par heure). Les réémissions IoT sont résolues par SIL-DEDUP-01 : la dernière
    émission reçue (source_record_index maximal) est retenue intégralement ; toutes les
    émissions restent tracées dans telemetry_provenance.
    PK : telemetry_id (clé technique, D-07), attribuée de façon DÉTERMINISTE par le pipeline
    (rang dans l'ordre machine_code, observed_at_utc) : pas de séquence en base.
    Clé naturelle : (machine_code, observed_at_utc), UNIQUE.
    DF : telemetry_id -> tous les attributs ; (machine_code, observed_at_utc) -> tous (3FN).
    observed_at_utc : TIMESTAMPTZ, source en UTC+0 sans changement d'heure (SIL-TIME-01).
    """

    __tablename__ = "telemetry"
    __table_args__ = (
        UniqueConstraint("machine_code", "observed_at_utc", name="uq_telemetry_machine_code_observed_at_utc"),
        {"schema": SCHEMA, "comment": "Observations horaires de télémétrie (UTC, dernière émission retenue)"},
    )

    telemetry_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    silver_run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey(f"{SCHEMA}.silver_run.silver_run_id"),
                                                     nullable=False)
    machine_code: Mapped[str] = mapped_column(ForeignKey(f"{SCHEMA}.machine.machine_code"), nullable=False)
    observed_at_utc: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # NUMERIC sans précision : aucune valeur source n'est arrondie (3 décimales max observées)
    temperature_c: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)       # °C
    pressure_bar: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)        # bar
    voltage_mean_v: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)      # V (moyenne)
    rotation_mean_rpm: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)   # tr/min (moyenne)
    pieces_produced: Mapped[int | None] = mapped_column(Integer, nullable=True)         # pièces/heure

    machine: Mapped["Machine"] = relationship(lambda: Machine, back_populates="telemetry")
    provenance: Mapped[list["TelemetryProvenance"]] = relationship(
        lambda: TelemetryProvenance, back_populates="telemetry", cascade="all, delete-orphan")


INCIDENT_TYPE_COLUMNS = (
    "type_surchauffe", "type_baisse_pression", "type_vibration", "type_bruit_mecanique",
    "type_surconsommation", "type_blocage_mecanique", "type_alarme_capteur",
    "type_arret_urgence", "type_defaut_qualite",
)


class Incident(Base):
    """Incident déclaré sur une machine (source : releves_incidents).

    Un incident n'est PAS un label de panne (SIL-INC-03) : c'est un signalement, typé par
    des indicateurs NON exclusifs (SIL-INC-02 ; 15 incidents du lot ont 2 types actifs).
    Granularité : une ligne = un incident. PK : incident_id (unicité vérifiée : 1 245/1 245).
    occurred_at_utc = date + time de la source, en UTC+0 (SIL-TIME-01), TIMESTAMPTZ.
    severity : échelle ordinale validée 1..5 (SIL-INC-01), contrainte CHECK.
    Les données opérateur (nom, badge, commentaire) ne sont pas reprises (SIL-RGPD-01).
    DF : incident_id -> tous les attributs. DF candidate observée heure -> shift NON retenue
    (SIL-INC-11 en attente) : shift est conservé tel quel.
    """

    __tablename__ = "incident"
    __table_args__ = (
        Index("ix_incident_machine_code", "machine_code"),
        CheckConstraint("severity BETWEEN 1 AND 5", name="severity_scale"),
        {"schema": SCHEMA, "comment": "Incidents déclarés (UTC, sans données opérateur ; pas des labels de panne)"},
    )

    incident_id: Mapped[str] = mapped_column(Text, primary_key=True)
    silver_run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey(f"{SCHEMA}.silver_run.silver_run_id"),
                                                     nullable=False)
    machine_code: Mapped[str] = mapped_column(ForeignKey(f"{SCHEMA}.machine.machine_code"), nullable=False)
    occurred_at_utc: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    severity: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)   # échelle ordinale 1..5
    shift: Mapped[str | None] = mapped_column(Text, nullable=True)
    type_surchauffe: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    type_baisse_pression: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    type_vibration: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    type_bruit_mecanique: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    type_surconsommation: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    type_blocage_mecanique: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    type_alarme_capteur: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    type_arret_urgence: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    type_defaut_qualite: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    machine: Mapped["Machine"] = relationship(lambda: Machine, back_populates="incidents")
    maintenances: Mapped[list["Maintenance"]] = relationship(
        lambda: Maintenance, back_populates="related_incident")
    provenance: Mapped[list["IncidentProvenance"]] = relationship(
        lambda: IncidentProvenance, back_populates="incident", cascade="all, delete-orphan")


class Maintenance(Base):
    """Intervention de maintenance sur une machine.

    Granularité : une ligne = une intervention. PK : maintenance_id (unicité vérifiée :
    115/115 ; valeurs numériques conservées en texte, comme en Bronze).
    maintenance_at est un instant (timestamptz) ; le décalage explicite de la source
    (« +00 ») est conservé dans maintenance_at_utc_offset_minutes, car timestamptz
    normalise en UTC et perd le décalage d'origine.
    FK facultative related_incident_id -> incident (25/25 références trouvées). Une
    maintenance réactive peut exister sans incident (SIL-MNT-02).
    machine_code : lorsqu'un incident est associé, la machine de l'incident fait foi
    (SIL-MNT-01) ; la machine saisie est corrigée dans Silver et la correction journalisée
    dans maintenance_machine_correction (24 cas attendus sur le lot de référence).
    DF : maintenance_id -> tous les attributs. DF candidate observée action_type ->
    maintenance_type NON retenue (SIL-MNT-10 en attente) : colonnes conservées.
    """

    __tablename__ = "maintenance"
    __table_args__ = (
        Index("ix_maintenance_machine_code", "machine_code"),
        Index("ix_maintenance_related_incident_id", "related_incident_id"),
        {"schema": SCHEMA, "comment": "Interventions de maintenance (machine de l'incident associé faisant foi)"},
    )

    maintenance_id: Mapped[str] = mapped_column(Text, primary_key=True)
    silver_run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey(f"{SCHEMA}.silver_run.silver_run_id"),
                                                     nullable=False)
    machine_code: Mapped[str] = mapped_column(ForeignKey(f"{SCHEMA}.machine.machine_code"), nullable=False)
    maintenance_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    maintenance_at_utc_offset_minutes: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    maintenance_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    action_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    component: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    related_incident_id: Mapped[str | None] = mapped_column(
        ForeignKey(f"{SCHEMA}.incident.incident_id"), nullable=True)
    duration_hours: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True)   # heures (à confirmer)

    machine: Mapped["Machine"] = relationship(lambda: Machine, back_populates="maintenances")
    related_incident: Mapped["Incident | None"] = relationship(
        lambda: Incident, back_populates="maintenances")
    provenance: Mapped[list["MaintenanceProvenance"]] = relationship(
        lambda: MaintenanceProvenance, back_populates="maintenance", cascade="all, delete-orphan")
    machine_correction: Mapped["MaintenanceMachineCorrection | None"] = relationship(
        lambda: MaintenanceMachineCorrection, back_populates="maintenance", cascade="all, delete-orphan")


# ---------------------------------------------------------------------------
# Provenance : une ligne = une ligne Bronze utilisée pour une entité Silver
# ---------------------------------------------------------------------------
# PK (batch_id, source_record_index) : une ligne Bronze alimente AU PLUS une entité Silver ;
# l'entité Silver n'est pas unique dans la table de provenance -> N lignes Bronze pour 1 entité.
# FK composite vers la ligne Bronze d'origine (PK Bronze) : la provenance est vérifiable et
# une ligne Bronze référencée ne peut pas être supprimée par erreur.
# row_checksum est une COPIE volontaire (redondance contrôlée) : empreinte figée au moment
# de la construction, comparable à Bronze pour détecter toute divergence ultérieure.
def _provenance_args(table: str, bronze_table: str, *extra) -> tuple:
    return (
        *extra,
        ForeignKeyConstraint(
            ["batch_id", "source_record_index"],
            [f"{BRONZE_SCHEMA}.{bronze_table}.batch_id", f"{BRONZE_SCHEMA}.{bronze_table}.source_record_index"],
            name=f"fk_{table}_batch_id_{bronze_table}",
        ),
        CheckConstraint(CHECKSUM_FORMAT, name="row_checksum_format"),
        {"schema": SCHEMA},
    )


class MachineProvenance(Base):
    """Provenance Bronze (bronze.machine) des machines Silver."""

    __tablename__ = "machine_provenance"
    __table_args__ = (
        Index("ix_machine_provenance_machine_code", "machine_code"),
        *_provenance_args("machine_provenance", "machine"),
    )

    batch_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    source_record_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    row_checksum: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    machine_code: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.machine.machine_code", ondelete="CASCADE"), nullable=False)

    machine: Mapped["Machine"] = relationship(lambda: Machine, back_populates="provenance")


class TelemetryProvenance(Base):
    """Provenance Bronze (bronze.telemetry) des observations Silver, réémissions comprises.

    Une ligne par émission reçue (135 626 attendues pour 134 280 observations).
    emission_rank : rang de réception de l'émission pour son observation (1 = première),
    dans l'ordre de source_record_index. is_retained : vrai pour l'émission retenue
    (la dernière, SIL-DEDUP-01) ; faux pour une réémission écartée. Exactement une
    émission retenue par observation (index unique partiel + contrôle du pipeline).
    """

    __tablename__ = "telemetry_provenance"
    __table_args__ = _provenance_args(
        "telemetry_provenance", "telemetry",
        Index("uq_telemetry_provenance_telemetry_id_emission_rank", "telemetry_id", "emission_rank",
              unique=True),
        Index("uq_telemetry_provenance_retained", "telemetry_id", unique=True,
              postgresql_where=text("is_retained")),
        CheckConstraint("emission_rank >= 1", name="emission_rank_positive"),
    )

    batch_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    source_record_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    row_checksum: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    telemetry_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.telemetry.telemetry_id", ondelete="CASCADE"), nullable=False)
    emission_rank: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    is_retained: Mapped[bool] = mapped_column(Boolean, nullable=False)

    telemetry: Mapped["Telemetry"] = relationship(
        lambda: Telemetry, back_populates="provenance")


class IncidentProvenance(Base):
    """Provenance Bronze (bronze.releves_incidents) des incidents Silver."""

    __tablename__ = "incident_provenance"
    __table_args__ = (
        Index("ix_incident_provenance_incident_id", "incident_id"),
        *_provenance_args("incident_provenance", "releves_incidents"),
    )

    batch_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    source_record_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    row_checksum: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    incident_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.incident.incident_id", ondelete="CASCADE"), nullable=False)

    incident: Mapped["Incident"] = relationship(lambda: Incident, back_populates="provenance")


class MaintenanceProvenance(Base):
    """Provenance Bronze (bronze.maintenance) des maintenances Silver."""

    __tablename__ = "maintenance_provenance"
    __table_args__ = (
        Index("ix_maintenance_provenance_maintenance_id", "maintenance_id"),
        *_provenance_args("maintenance_provenance", "maintenance"),
    )

    batch_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    source_record_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    row_checksum: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    maintenance_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.maintenance.maintenance_id", ondelete="CASCADE"), nullable=False)

    maintenance: Mapped["Maintenance"] = relationship(
        lambda: Maintenance, back_populates="provenance")


# ---------------------------------------------------------------------------
# Journal des corrections de machine des maintenances (SIL-MNT-01)
# ---------------------------------------------------------------------------
class MaintenanceMachineCorrection(Base):
    """Correction de machine_code d'une maintenance par la machine de l'incident associé.

    Granularité : une ligne = une maintenance dont la machine a été corrigée dans Silver.
    PK : maintenance_id (au plus une correction par maintenance et par construction).
    Références Bronze des DEUX sources (maintenance et incident) : la correction est
    vérifiable et réversible ; Bronze n'est jamais modifié.
    original_machine_code n'a pas de FK : une erreur de saisie peut désigner un code
    absent du référentiel.
    """

    __tablename__ = "maintenance_machine_correction"
    __table_args__ = (
        ForeignKeyConstraint(
            ["maintenance_batch_id", "maintenance_source_record_index"],
            [f"{BRONZE_SCHEMA}.maintenance.batch_id", f"{BRONZE_SCHEMA}.maintenance.source_record_index"],
            name="fk_maintenance_machine_correction_bronze_maintenance"),
        ForeignKeyConstraint(
            ["incident_batch_id", "incident_source_record_index"],
            [f"{BRONZE_SCHEMA}.releves_incidents.batch_id",
             f"{BRONZE_SCHEMA}.releves_incidents.source_record_index"],
            name="fk_maintenance_machine_correction_bronze_incident"),
        CheckConstraint("original_machine_code <> corrected_machine_code", name="machine_changed"),
        {"schema": SCHEMA, "comment": "Journal des corrections de machine des maintenances (SIL-MNT-01)"},
    )

    maintenance_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.maintenance.maintenance_id", ondelete="CASCADE",
                   name="fk_maintenance_machine_correction_maintenance"), primary_key=True)
    silver_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(f"{SCHEMA}.silver_run.silver_run_id", name="fk_maintenance_machine_correction_silver_run"),
        nullable=False)
    related_incident_id: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.incident.incident_id", name="fk_maintenance_machine_correction_incident"),
        nullable=False)
    original_machine_code: Mapped[str] = mapped_column(Text, nullable=False)
    corrected_machine_code: Mapped[str] = mapped_column(
        ForeignKey(f"{SCHEMA}.machine.machine_code", name="fk_maintenance_machine_correction_machine"),
        nullable=False)
    maintenance_batch_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    maintenance_source_record_index: Mapped[int] = mapped_column(Integer, nullable=False)
    incident_batch_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    incident_source_record_index: Mapped[int] = mapped_column(Integer, nullable=False)
    rule_ref: Mapped[str] = mapped_column(Text, nullable=False)        # ex. SIL-MNT-01@v1
    justification: Mapped[str] = mapped_column(Text, nullable=False)

    maintenance: Mapped["Maintenance"] = relationship(
        lambda: Maintenance, back_populates="machine_correction")


ENTITY_MODELS = (Machine, Telemetry, Incident, Maintenance)
PROVENANCE_MODELS = {
    Machine: (MachineProvenance, "machine"),
    Telemetry: (TelemetryProvenance, "telemetry"),
    Incident: (IncidentProvenance, "releves_incidents"),
    Maintenance: (MaintenanceProvenance, "maintenance"),
}
JOURNAL_MODELS = (MaintenanceMachineCorrection,)
SILVER_MODELS = (SilverRun, *ENTITY_MODELS, *(p for p, _ in PROVENANCE_MODELS.values()), *JOURNAL_MODELS)
