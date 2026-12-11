BEGIN;

-- Running upgrade 0001_bronze_initial -> 0002_silver_initial

CREATE SCHEMA IF NOT EXISTS silver;

CREATE TABLE silver.silver_run (
    silver_run_id UUID NOT NULL, 
    source_batch_id UUID NOT NULL, 
    silver_rules_version TEXT NOT NULL, 
    silver_rules_sha256 CHAR(64) NOT NULL, 
    started_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    ended_at TIMESTAMP WITH TIME ZONE, 
    run_status TEXT NOT NULL, 
    publication_status TEXT NOT NULL, 
    published_at TIMESTAMP WITH TIME ZONE, 
    summary JSONB, 
    CONSTRAINT pk_silver_run PRIMARY KEY (silver_run_id), 
    CONSTRAINT fk_silver_run_source_batch_id_ingestion_batch FOREIGN KEY(source_batch_id) REFERENCES bronze.ingestion_batch (batch_id), 
    CONSTRAINT ck_silver_run_run_status_values CHECK (run_status IN ('RUNNING', 'SUCCEEDED', 'FAILED')), 
    CONSTRAINT ck_silver_run_publication_status_values CHECK (publication_status IN ('DRAFT', 'EN_REVUE', 'PUBLISHED', 'WITHDRAWN')), 
    CONSTRAINT ck_silver_run_published_requires_success CHECK (publication_status <> 'PUBLISHED' OR run_status = 'SUCCEEDED'), 
    CONSTRAINT ck_silver_run_published_requires_date CHECK (publication_status <> 'PUBLISHED' OR published_at IS NOT NULL), 
    CONSTRAINT ck_silver_run_ended_after_started CHECK (ended_at IS NULL OR ended_at >= started_at), 
    CONSTRAINT ck_silver_run_rules_sha256_format CHECK (silver_rules_sha256 ~ '^[0-9a-f]{64}$')
);

COMMENT ON TABLE silver.silver_run IS 'Suivi des constructions Silver (lot source, règles, publication)';

CREATE UNIQUE INDEX uq_silver_run_single_published ON silver.silver_run (publication_status) WHERE publication_status = 'PUBLISHED';

CREATE TABLE silver.machine (
    machine_code TEXT NOT NULL, 
    silver_run_id UUID NOT NULL, 
    commissioning_date DATE, 
    max_daily_capacity INTEGER, 
    max_hourly_capacity_pieces INTEGER, 
    model TEXT, 
    production_line TEXT, 
    location TEXT, 
    criticality TEXT, 
    CONSTRAINT pk_machine PRIMARY KEY (machine_code), 
    CONSTRAINT fk_machine_silver_run_id_silver_run FOREIGN KEY(silver_run_id) REFERENCES silver.silver_run (silver_run_id)
);

COMMENT ON TABLE silver.machine IS 'Référentiel machines (source : INSERT INTO machine)';

CREATE TABLE silver.telemetry (
    telemetry_id BIGINT NOT NULL, 
    silver_run_id UUID NOT NULL, 
    machine_code TEXT NOT NULL, 
    observed_at_utc TIMESTAMP WITH TIME ZONE NOT NULL, 
    temperature_c NUMERIC, 
    pressure_bar NUMERIC, 
    voltage_mean_v NUMERIC, 
    rotation_mean_rpm NUMERIC, 
    pieces_produced INTEGER, 
    CONSTRAINT pk_telemetry PRIMARY KEY (telemetry_id), 
    CONSTRAINT fk_telemetry_silver_run_id_silver_run FOREIGN KEY(silver_run_id) REFERENCES silver.silver_run (silver_run_id), 
    CONSTRAINT fk_telemetry_machine_code_machine FOREIGN KEY(machine_code) REFERENCES silver.machine (machine_code), 
    CONSTRAINT uq_telemetry_machine_code_observed_at_utc UNIQUE (machine_code, observed_at_utc)
);

COMMENT ON TABLE silver.telemetry IS 'Observations horaires de télémétrie (UTC, dernière émission retenue)';

CREATE TABLE silver.incident (
    incident_id TEXT NOT NULL, 
    silver_run_id UUID NOT NULL, 
    machine_code TEXT NOT NULL, 
    occurred_at_utc TIMESTAMP WITH TIME ZONE NOT NULL, 
    severity SMALLINT, 
    shift TEXT, 
    type_surchauffe BOOLEAN, 
    type_baisse_pression BOOLEAN, 
    type_vibration BOOLEAN, 
    type_bruit_mecanique BOOLEAN, 
    type_surconsommation BOOLEAN, 
    type_blocage_mecanique BOOLEAN, 
    type_alarme_capteur BOOLEAN, 
    type_arret_urgence BOOLEAN, 
    type_defaut_qualite BOOLEAN, 
    CONSTRAINT pk_incident PRIMARY KEY (incident_id), 
    CONSTRAINT fk_incident_silver_run_id_silver_run FOREIGN KEY(silver_run_id) REFERENCES silver.silver_run (silver_run_id), 
    CONSTRAINT fk_incident_machine_code_machine FOREIGN KEY(machine_code) REFERENCES silver.machine (machine_code), 
    CONSTRAINT ck_incident_severity_scale CHECK (severity BETWEEN 1 AND 5)
);

COMMENT ON TABLE silver.incident IS 'Incidents déclarés (UTC, sans données opérateur ; pas des labels de panne)';

CREATE INDEX ix_incident_machine_code ON silver.incident (machine_code);

CREATE TABLE silver.maintenance (
    maintenance_id TEXT NOT NULL, 
    silver_run_id UUID NOT NULL, 
    machine_code TEXT NOT NULL, 
    maintenance_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    maintenance_at_utc_offset_minutes SMALLINT NOT NULL, 
    maintenance_type TEXT, 
    action_type TEXT, 
    component TEXT, 
    description TEXT, 
    related_incident_id TEXT, 
    duration_hours NUMERIC, 
    CONSTRAINT pk_maintenance PRIMARY KEY (maintenance_id), 
    CONSTRAINT fk_maintenance_silver_run_id_silver_run FOREIGN KEY(silver_run_id) REFERENCES silver.silver_run (silver_run_id), 
    CONSTRAINT fk_maintenance_machine_code_machine FOREIGN KEY(machine_code) REFERENCES silver.machine (machine_code), 
    CONSTRAINT fk_maintenance_related_incident_id_incident FOREIGN KEY(related_incident_id) REFERENCES silver.incident (incident_id)
);

COMMENT ON TABLE silver.maintenance IS 'Interventions de maintenance (machine de l''incident associé faisant foi)';

CREATE INDEX ix_maintenance_machine_code ON silver.maintenance (machine_code);

CREATE INDEX ix_maintenance_related_incident_id ON silver.maintenance (related_incident_id);

CREATE TABLE silver.machine_provenance (
    batch_id UUID NOT NULL, 
    source_record_index INTEGER NOT NULL, 
    row_checksum CHAR(64) NOT NULL, 
    machine_code TEXT NOT NULL, 
    CONSTRAINT pk_machine_provenance PRIMARY KEY (batch_id, source_record_index), 
    CONSTRAINT fk_machine_provenance_batch_id_machine FOREIGN KEY(batch_id, source_record_index) REFERENCES bronze.machine (batch_id, source_record_index), 
    CONSTRAINT fk_machine_provenance_machine_code_machine FOREIGN KEY(machine_code) REFERENCES silver.machine (machine_code) ON DELETE CASCADE, 
    CONSTRAINT ck_machine_provenance_row_checksum_format CHECK (row_checksum ~ '^[0-9a-f]{64}$')
);

CREATE INDEX ix_machine_provenance_machine_code ON silver.machine_provenance (machine_code);

CREATE TABLE silver.telemetry_provenance (
    batch_id UUID NOT NULL, 
    source_record_index INTEGER NOT NULL, 
    row_checksum CHAR(64) NOT NULL, 
    telemetry_id BIGINT NOT NULL, 
    emission_rank SMALLINT NOT NULL, 
    is_retained BOOLEAN NOT NULL, 
    CONSTRAINT pk_telemetry_provenance PRIMARY KEY (batch_id, source_record_index), 
    CONSTRAINT ck_telemetry_provenance_emission_rank_positive CHECK (emission_rank >= 1), 
    CONSTRAINT fk_telemetry_provenance_batch_id_telemetry FOREIGN KEY(batch_id, source_record_index) REFERENCES bronze.telemetry (batch_id, source_record_index), 
    CONSTRAINT fk_telemetry_provenance_telemetry_id_telemetry FOREIGN KEY(telemetry_id) REFERENCES silver.telemetry (telemetry_id) ON DELETE CASCADE, 
    CONSTRAINT ck_telemetry_provenance_row_checksum_format CHECK (row_checksum ~ '^[0-9a-f]{64}$')
);

CREATE UNIQUE INDEX uq_telemetry_provenance_telemetry_id_emission_rank ON silver.telemetry_provenance (telemetry_id, emission_rank);

CREATE UNIQUE INDEX uq_telemetry_provenance_retained ON silver.telemetry_provenance (telemetry_id) WHERE is_retained;

CREATE TABLE silver.incident_provenance (
    batch_id UUID NOT NULL, 
    source_record_index INTEGER NOT NULL, 
    row_checksum CHAR(64) NOT NULL, 
    incident_id TEXT NOT NULL, 
    CONSTRAINT pk_incident_provenance PRIMARY KEY (batch_id, source_record_index), 
    CONSTRAINT fk_incident_provenance_batch_id_releves_incidents FOREIGN KEY(batch_id, source_record_index) REFERENCES bronze.releves_incidents (batch_id, source_record_index), 
    CONSTRAINT fk_incident_provenance_incident_id_incident FOREIGN KEY(incident_id) REFERENCES silver.incident (incident_id) ON DELETE CASCADE, 
    CONSTRAINT ck_incident_provenance_row_checksum_format CHECK (row_checksum ~ '^[0-9a-f]{64}$')
);

CREATE INDEX ix_incident_provenance_incident_id ON silver.incident_provenance (incident_id);

CREATE TABLE silver.maintenance_provenance (
    batch_id UUID NOT NULL, 
    source_record_index INTEGER NOT NULL, 
    row_checksum CHAR(64) NOT NULL, 
    maintenance_id TEXT NOT NULL, 
    CONSTRAINT pk_maintenance_provenance PRIMARY KEY (batch_id, source_record_index), 
    CONSTRAINT fk_maintenance_provenance_batch_id_maintenance FOREIGN KEY(batch_id, source_record_index) REFERENCES bronze.maintenance (batch_id, source_record_index), 
    CONSTRAINT fk_maintenance_provenance_maintenance_id_maintenance FOREIGN KEY(maintenance_id) REFERENCES silver.maintenance (maintenance_id) ON DELETE CASCADE, 
    CONSTRAINT ck_maintenance_provenance_row_checksum_format CHECK (row_checksum ~ '^[0-9a-f]{64}$')
);

CREATE INDEX ix_maintenance_provenance_maintenance_id ON silver.maintenance_provenance (maintenance_id);

CREATE TABLE silver.maintenance_machine_correction (
    maintenance_id TEXT NOT NULL, 
    silver_run_id UUID NOT NULL, 
    related_incident_id TEXT NOT NULL, 
    original_machine_code TEXT NOT NULL, 
    corrected_machine_code TEXT NOT NULL, 
    maintenance_batch_id UUID NOT NULL, 
    maintenance_source_record_index INTEGER NOT NULL, 
    incident_batch_id UUID NOT NULL, 
    incident_source_record_index INTEGER NOT NULL, 
    rule_ref TEXT NOT NULL, 
    justification TEXT NOT NULL, 
    CONSTRAINT pk_maintenance_machine_correction PRIMARY KEY (maintenance_id), 
    CONSTRAINT fk_maintenance_machine_correction_maintenance FOREIGN KEY(maintenance_id) REFERENCES silver.maintenance (maintenance_id) ON DELETE CASCADE, 
    CONSTRAINT fk_maintenance_machine_correction_silver_run FOREIGN KEY(silver_run_id) REFERENCES silver.silver_run (silver_run_id), 
    CONSTRAINT fk_maintenance_machine_correction_incident FOREIGN KEY(related_incident_id) REFERENCES silver.incident (incident_id), 
    CONSTRAINT fk_maintenance_machine_correction_machine FOREIGN KEY(corrected_machine_code) REFERENCES silver.machine (machine_code), 
    CONSTRAINT fk_maintenance_machine_correction_bronze_maintenance FOREIGN KEY(maintenance_batch_id, maintenance_source_record_index) REFERENCES bronze.maintenance (batch_id, source_record_index), 
    CONSTRAINT fk_maintenance_machine_correction_bronze_incident FOREIGN KEY(incident_batch_id, incident_source_record_index) REFERENCES bronze.releves_incidents (batch_id, source_record_index), 
    CONSTRAINT ck_maintenance_machine_correction_machine_changed CHECK (original_machine_code <> corrected_machine_code)
);

COMMENT ON TABLE silver.maintenance_machine_correction IS 'Journal des corrections de machine des maintenances (SIL-MNT-01)';

UPDATE alembic_version SET version_num='0002_silver_initial' WHERE alembic_version.version_num = '0001_bronze_initial';

COMMIT;

