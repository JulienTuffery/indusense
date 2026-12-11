BEGIN;

-- Running upgrade 0002_silver_initial -> 0003_silver_restricted

CREATE SCHEMA IF NOT EXISTS silver_restricted;

CREATE TABLE silver_restricted.pseudonym_key (
    key_version TEXT NOT NULL, 
    algorithm TEXT NOT NULL, 
    key_fingerprint CHAR(64) NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    CONSTRAINT pk_pseudonym_key PRIMARY KEY (key_version), 
    CONSTRAINT ck_pseudonym_key_key_fingerprint_format CHECK (key_fingerprint ~ '^[0-9a-f]{64}$')
);

COMMENT ON TABLE silver_restricted.pseudonym_key IS 'Versions de clé HMAC (empreinte seulement, clé hors base et hors Git)';

CREATE TABLE silver_restricted.incident_operator_pseudonym (
    batch_id UUID NOT NULL, 
    source_record_index INTEGER NOT NULL, 
    incident_id TEXT NOT NULL, 
    silver_run_id UUID NOT NULL, 
    operator_name_pseudonym CHAR(64), 
    operator_badge_pseudonym CHAR(64), 
    key_version TEXT NOT NULL, 
    CONSTRAINT pk_incident_operator_pseudonym PRIMARY KEY (batch_id, source_record_index), 
    CONSTRAINT fk_incident_operator_pseudonym_bronze_releves_incidents FOREIGN KEY(batch_id, source_record_index) REFERENCES bronze.releves_incidents (batch_id, source_record_index), 
    CONSTRAINT fk_incident_operator_pseudonym_silver_run FOREIGN KEY(silver_run_id) REFERENCES silver.silver_run (silver_run_id), 
    CONSTRAINT fk_incident_operator_pseudonym_key FOREIGN KEY(key_version) REFERENCES silver_restricted.pseudonym_key (key_version), 
    CONSTRAINT ck_incident_operator_pseudonym_name_pseudonym_format CHECK (operator_name_pseudonym IS NULL OR operator_name_pseudonym ~ '^[0-9a-f]{64}$'), 
    CONSTRAINT ck_incident_operator_pseudonym_badge_pseudonym_format CHECK (operator_badge_pseudonym IS NULL OR operator_badge_pseudonym ~ '^[0-9a-f]{64}$')
);

COMMENT ON TABLE silver_restricted.incident_operator_pseudonym IS 'Pseudonymes HMAC-SHA256 nom / badge (accès restreint)';

CREATE TABLE silver_restricted.incident_comment_pending (
    batch_id UUID NOT NULL, 
    source_record_index INTEGER NOT NULL, 
    incident_id TEXT NOT NULL, 
    silver_run_id UUID NOT NULL, 
    comment_fingerprint CHAR(64), 
    qualification_status TEXT NOT NULL, 
    key_version TEXT NOT NULL, 
    CONSTRAINT pk_incident_comment_pending PRIMARY KEY (batch_id, source_record_index), 
    CONSTRAINT fk_incident_comment_pending_bronze_releves_incidents FOREIGN KEY(batch_id, source_record_index) REFERENCES bronze.releves_incidents (batch_id, source_record_index), 
    CONSTRAINT fk_incident_comment_pending_silver_run FOREIGN KEY(silver_run_id) REFERENCES silver.silver_run (silver_run_id), 
    CONSTRAINT fk_incident_comment_pending_key FOREIGN KEY(key_version) REFERENCES silver_restricted.pseudonym_key (key_version), 
    CONSTRAINT ck_incident_comment_pending_qualification_status_values CHECK (qualification_status IN ('EN_ATTENTE', 'QUALIFIE_PUBLIABLE', 'REJETE')), 
    CONSTRAINT ck_incident_comment_pending_comment_fingerprint_format CHECK (comment_fingerprint IS NULL OR comment_fingerprint ~ '^[0-9a-f]{64}$')
);

COMMENT ON TABLE silver_restricted.incident_comment_pending IS 'Commentaires en attente de qualification (empreinte HMAC, provenance Bronze)';

REVOKE ALL ON SCHEMA silver_restricted FROM PUBLIC;

REVOKE ALL ON ALL TABLES IN SCHEMA silver_restricted FROM PUBLIC;

DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'silver_restricted_reader') THEN CREATE ROLE silver_restricted_reader NOLOGIN; END IF; END $$;

GRANT USAGE ON SCHEMA silver_restricted TO silver_restricted_reader;

GRANT SELECT ON ALL TABLES IN SCHEMA silver_restricted TO silver_restricted_reader;

UPDATE alembic_version SET version_num='0003_silver_restricted' WHERE alembic_version.version_num = '0002_silver_initial';

COMMIT;

