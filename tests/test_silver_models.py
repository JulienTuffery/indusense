"""Contrôles techniques du modèle Silver, SANS connexion à la base (bibliothèque standard unittest).

Lancement : uv run python -m unittest discover -s tests -v

Vérifie (révision 3-A) : imports et configuration des mappers (Bronze + Silver dans le même Base),
schémas, clés, relations, contraintes de modélisation du TP2, absence des données
personnelles, compilation du DDL PostgreSQL, cohérence migration 0002 <-> modèles,
et couverture du dictionnaire de données.
"""
import importlib.util
import re
import unittest
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateIndex, CreateTable

import bronze.models as bronze
import silver.models as silver

ROOT = Path(__file__).resolve().parent.parent
MIGRATION = ROOT / "alembic" / "versions" / "0002_silver_initial.py"
DICTIONARY = ROOT / "config" / "silver" / "dictionnaire_donnees_silver.md"
PG = postgresql.dialect()

EXPECTED_SILVER_TABLES = {
    "silver_run", "machine", "telemetry", "incident", "maintenance",
    "machine_provenance", "telemetry_provenance", "incident_provenance", "maintenance_provenance",
    "maintenance_machine_correction",
}
EXPECTED_PK = {
    "silver_run": ["silver_run_id"],
    "machine": ["machine_code"],
    "telemetry": ["telemetry_id"],
    "incident": ["incident_id"],
    "maintenance": ["maintenance_id"],
    **{f"{t}_provenance": ["batch_id", "source_record_index"]
       for t in ("machine", "telemetry", "incident", "maintenance")},
    "maintenance_machine_correction": ["maintenance_id"],
}
# (table, colonnes locales) -> (table référencée qualifiée, colonnes référencées)
EXPECTED_FK = {
    ("silver_run", ("source_batch_id",)): ("bronze.ingestion_batch", ("batch_id",)),
    ("machine", ("silver_run_id",)): ("silver.silver_run", ("silver_run_id",)),
    ("telemetry", ("silver_run_id",)): ("silver.silver_run", ("silver_run_id",)),
    ("telemetry", ("machine_code",)): ("silver.machine", ("machine_code",)),
    ("incident", ("silver_run_id",)): ("silver.silver_run", ("silver_run_id",)),
    ("incident", ("machine_code",)): ("silver.machine", ("machine_code",)),
    ("maintenance", ("silver_run_id",)): ("silver.silver_run", ("silver_run_id",)),
    ("maintenance", ("machine_code",)): ("silver.machine", ("machine_code",)),
    ("maintenance", ("related_incident_id",)): ("silver.incident", ("incident_id",)),
    ("machine_provenance", ("machine_code",)): ("silver.machine", ("machine_code",)),
    ("machine_provenance", ("batch_id", "source_record_index")): ("bronze.machine", ("batch_id", "source_record_index")),
    ("telemetry_provenance", ("telemetry_id",)): ("silver.telemetry", ("telemetry_id",)),
    ("telemetry_provenance", ("batch_id", "source_record_index")): ("bronze.telemetry", ("batch_id", "source_record_index")),
    ("incident_provenance", ("incident_id",)): ("silver.incident", ("incident_id",)),
    ("incident_provenance", ("batch_id", "source_record_index")): ("bronze.releves_incidents", ("batch_id", "source_record_index")),
    ("maintenance_provenance", ("maintenance_id",)): ("silver.maintenance", ("maintenance_id",)),
    ("maintenance_provenance", ("batch_id", "source_record_index")): ("bronze.maintenance", ("batch_id", "source_record_index")),
    ("maintenance_machine_correction", ("maintenance_id",)): ("silver.maintenance", ("maintenance_id",)),
    ("maintenance_machine_correction", ("silver_run_id",)): ("silver.silver_run", ("silver_run_id",)),
    ("maintenance_machine_correction", ("related_incident_id",)): ("silver.incident", ("incident_id",)),
    ("maintenance_machine_correction", ("corrected_machine_code",)): ("silver.machine", ("machine_code",)),
    ("maintenance_machine_correction", ("maintenance_batch_id", "maintenance_source_record_index")):
        ("bronze.maintenance", ("batch_id", "source_record_index")),
    ("maintenance_machine_correction", ("incident_batch_id", "incident_source_record_index")):
        ("bronze.releves_incidents", ("batch_id", "source_record_index")),
}


def silver_tables() -> dict[str, sa.Table]:
    return {t.name: t for t in bronze.Base.metadata.sorted_tables if t.schema == silver.SCHEMA}


def fk_map(table: sa.Table) -> dict:
    out = {}
    for fk in table.foreign_key_constraints:
        target = fk.elements[0].column.table
        out[(table.name, tuple(fk.column_keys))] = (
            f"{target.schema}.{target.name}", tuple(e.column.name for e in fk.elements))
    return out


def describe(table: sa.Table) -> dict:
    """Signature comparable d'une table : colonnes, clés, contraintes et index nommés."""
    return {
        "columns": [(c.name, str(c.type.compile(dialect=PG)), c.nullable, c.identity is not None)
                    for c in table.columns],
        "pk": [c.name for c in table.primary_key.columns],
        "fk": {(tuple(fk.column_keys), fk.elements[0].target_fullname.rsplit(".", 1)[0],
                fk.name, fk.ondelete) for fk in table.foreign_key_constraints},
        "ck": {(c.name, str(c.sqltext)) for c in table.constraints if isinstance(c, sa.CheckConstraint)},
        "uq": {(c.name, tuple(col.name for col in c.columns))
               for c in table.constraints if isinstance(c, sa.UniqueConstraint)},
        "ix": {(i.name, tuple(c.name for c in i.columns), bool(i.unique),
                str(i.dialect_options["postgresql"]["where"])) for i in table.indexes},
        "comment": table.comment,
    }


class FakeOp:
    """Remplace alembic.op : reconstruit les tables de la migration dans une MetaData en mémoire."""

    def __init__(self):
        self.metadata = sa.MetaData()
        # Tables Bronze référencées par les FK (copie depuis les modèles, sans base)
        for t in bronze.Base.metadata.sorted_tables:
            if t.schema == bronze.SCHEMA:
                t.to_metadata(self.metadata)
        self.executed = []

    def f(self, name):
        return name

    def execute(self, statement):
        self.executed.append(statement)

    def create_table(self, name, *items, schema=None, comment=None):
        return sa.Table(name, self.metadata, *items, schema=schema, comment=comment)

    def create_index(self, name, table_name, columns, unique=False, schema=None, **kw):
        table = self.metadata.tables[f"{schema}.{table_name}"]
        return sa.Index(name, *(table.c[c] for c in columns), unique=unique, **kw)


def load_migration_metadata() -> tuple[sa.MetaData, list]:
    spec = importlib.util.spec_from_file_location("migration_0002", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    fake = FakeOp()
    module.op = fake
    module.upgrade()
    return fake.metadata, fake.executed, module


class TestSilverModels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        configure_mappers()   # échoue si une relation est incohérente ou ambiguë
        cls.tables = silver_tables()

    def test_tables_in_silver_schema(self):
        self.assertEqual(set(self.tables), EXPECTED_SILVER_TABLES)
        for model in silver.SILVER_MODELS:
            self.assertEqual(model.__table__.schema, "silver", model)

    def test_bronze_metadata_untouched(self):
        bronze_tables = {t.name for t in bronze.Base.metadata.sorted_tables if t.schema == "bronze"}
        self.assertEqual(bronze_tables, {"ingestion_batch", "telemetry", "releves_incidents", "machine", "maintenance"})
        # Même Base partagé, schéma par défaut inchangé
        self.assertIs(silver.Base, bronze.Base)
        self.assertEqual(bronze.Base.metadata.schema, "bronze")

    def test_primary_keys(self):
        for name, pk in EXPECTED_PK.items():
            self.assertEqual([c.name for c in self.tables[name].primary_key.columns], pk, name)

    def test_foreign_keys(self):
        found = {}
        for table in self.tables.values():
            found.update(fk_map(table))
        self.assertEqual(found, EXPECTED_FK)

    def test_relationships_resolve_to_silver_classes(self):
        for model in silver.SILVER_MODELS:
            for rel in sa.inspect(model).relationships:
                self.assertEqual(rel.mapper.class_.__module__, "silver.models", f"{model.__name__}.{rel.key}")

    def test_telemetry_hourly_granularity(self):
        # Granularité confirmée (SIL-DEDUP-01) : une observation par machine et par heure UTC
        t = self.tables["telemetry"]
        self.assertTrue(t.c.telemetry_id.primary_key)
        self.assertIsNone(t.c.telemetry_id.identity)          # clé attribuée par le pipeline
        self.assertFalse(t.c.telemetry_id.autoincrement)
        uniques = [tuple(c.name for c in u.columns) for u in t.constraints if isinstance(u, sa.UniqueConstraint)]
        self.assertEqual(uniques, [("machine_code", "observed_at_utc")])

    def test_telemetry_provenance_tracks_emissions(self):
        t = self.tables["telemetry_provenance"]
        self.assertFalse(t.c.emission_rank.nullable)
        self.assertFalse(t.c.is_retained.nullable)
        retained = [i for i in t.indexes if i.name == "uq_telemetry_provenance_retained"]
        self.assertEqual(len(retained), 1)
        self.assertTrue(retained[0].unique)
        self.assertEqual(str(retained[0].dialect_options["postgresql"]["where"]), "is_retained")

    def test_maintenance_correction_journal(self):
        t = self.tables["maintenance_machine_correction"]
        for col in ("related_incident_id", "original_machine_code", "corrected_machine_code",
                    "maintenance_batch_id", "maintenance_source_record_index", "incident_batch_id",
                    "incident_source_record_index", "rule_ref", "justification"):
            self.assertFalse(t.c[col].nullable, col)
        # la machine originale peut être une erreur de saisie : pas de FK
        self.assertFalse(t.c.original_machine_code.foreign_keys)

    def test_incident_severity_scale(self):
        checks = {c.name: str(c.sqltext) for c in self.tables["incident"].constraints
                  if isinstance(c, sa.CheckConstraint)}
        self.assertEqual(checks, {"ck_incident_severity_scale": "severity BETWEEN 1 AND 5"})

    def test_time_columns(self):
        self.assertTrue(self.tables["telemetry"].c.observed_at_utc.type.timezone)
        self.assertTrue(self.tables["incident"].c.occurred_at_utc.type.timezone)
        self.assertNotIn("observed_at_local", self.tables["telemetry"].c)
        self.assertNotIn("occurred_at_local", self.tables["incident"].c)
        m = self.tables["maintenance"]
        self.assertTrue(m.c.maintenance_at.type.timezone)
        self.assertFalse(m.c.maintenance_at_utc_offset_minutes.nullable)
        self.assertNotIn("date", self.tables["incident"].c)
        self.assertNotIn("time", self.tables["incident"].c)

    def test_no_personal_data_columns(self):
        for table in self.tables.values():
            self.assertFalse(silver.EXCLUDED_PERSONAL_COLUMNS & set(table.c.keys()), table.name)

    def test_no_physical_bounds(self):
        # Contraintes techniques et règles validées uniquement ; aucune borne physique
        allowed = re.compile(r"^ck_(silver_run_.+|\w+_provenance_row_checksum_format|incident_severity_scale"
                             r"|telemetry_provenance_emission_rank_positive|maintenance_machine_correction_machine_changed)$")
        for table in self.tables.values():
            for c in table.constraints:
                if isinstance(c, sa.CheckConstraint):
                    self.assertRegex(c.name, allowed)

    def test_measures_are_unconstrained_numeric(self):
        t = self.tables["telemetry"]
        for col in ("temperature_c", "pressure_bar", "voltage_mean_v", "rotation_mean_rpm"):
            typ = t.c[col].type
            self.assertIsInstance(typ, sa.Numeric)
            self.assertIsNone(typ.precision, col)
            self.assertTrue(t.c[col].nullable, col)

    def test_provenance_allows_many_bronze_rows_per_entity(self):
        for entity, (prov, bronze_table) in silver.PROVENANCE_MODELS.items():
            t = prov.__table__
            for col in ("batch_id", "source_record_index", "row_checksum"):
                self.assertIn(col, t.c)
                self.assertFalse(t.c[col].nullable)
            entity_col = [c for c in t.c if c.name not in
                          ("batch_id", "source_record_index", "row_checksum", "emission_rank", "is_retained")]
            self.assertEqual(len(entity_col), 1)
            # La colonne de l'entité n'est ni clé primaire ni unique seule -> N:1 possible
            self.assertFalse(entity_col[0].primary_key)
            for ix in t.indexes:
                if [c.name for c in ix.columns] == [entity_col[0].name] and ix.unique:
                    # seul cas admis : unicité PARTIELLE de l'émission retenue
                    self.assertIsNotNone(ix.dialect_options["postgresql"]["where"])
            self.assertEqual(t.c.row_checksum.type.length, 64)

    def test_silver_run_tracking(self):
        t = self.tables["silver_run"]
        for col in ("silver_run_id", "source_batch_id", "silver_rules_version", "silver_rules_sha256",
                    "run_status", "publication_status"):
            self.assertFalse(t.c[col].nullable, col)

    def test_identifier_lengths(self):
        names = [c.name for t in self.tables.values() for c in t.constraints if c.name]
        names += [i.name for t in self.tables.values() for i in t.indexes]
        self.assertEqual(len(names), len(set(names)), "noms de contraintes/index en double")
        self.assertTrue(all(len(n) <= 63 for n in names), [n for n in names if len(n) > 63])

    def test_ddl_compiles_for_postgresql(self):
        for table in self.tables.values():
            ddl = str(CreateTable(table).compile(dialect=PG))
            self.assertIn(f"CREATE TABLE silver.{table.name}", ddl)
            for ix in table.indexes:
                CreateIndex(ix).compile(dialect=PG)


class TestMigration0002(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.metadata, cls.executed, cls.module = load_migration_metadata()

    def test_revision_chain(self):
        self.assertEqual(self.module.revision, "0002_silver_initial")
        self.assertEqual(self.module.down_revision, "0001_bronze_initial")

    def test_creates_schema_first(self):
        self.assertIsInstance(self.executed[0], sa.schema.CreateSchema)

    def test_migration_matches_models(self):
        migrated = {t.name: t for t in self.metadata.sorted_tables if t.schema == "silver"}
        self.assertEqual(set(migrated), EXPECTED_SILVER_TABLES)
        models = silver_tables()
        for name in EXPECTED_SILVER_TABLES:
            with self.subTest(table=name):
                self.assertEqual(describe(migrated[name]), describe(models[name]))

    def test_migration_touches_no_bronze_table(self):
        source = MIGRATION.read_text(encoding="utf-8")
        self.assertNotRegex(source, r"(alter_column|drop_table|add_column|create_table)\([^)]*schema=BRONZE")
        self.assertNotIn("op.bulk_insert", source)


class TestDictionary(unittest.TestCase):
    def test_every_column_is_documented(self):
        content = DICTIONARY.read_text(encoding="utf-8")
        sections = re.split(r"^## ", content, flags=re.MULTILINE)
        by_title = {s.splitlines()[0].strip(): s for s in sections if s.strip()}
        for name, table in silver_tables().items():
            if name.endswith("_provenance") or name == "maintenance_machine_correction":
                section = by_title["Tables de provenance" if name.endswith("_provenance")
                                   else "silver.maintenance_machine_correction"]
                self.assertIn(f"silver.{name}", section)
            else:
                section = by_title[f"silver.{name}"]
            for col in table.c.keys():
                self.assertIn(f"`{col}`", section, f"{name}.{col} absent du dictionnaire")


if __name__ == "__main__":
    unittest.main()
