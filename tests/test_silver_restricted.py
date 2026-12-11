"""Tests ciblés : migration 0003 (silver_restricted) et pseudonymisation HMAC-SHA256 (sans base)."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

import sqlalchemy as sa

import bronze.models as bronze
import silver.restricted_models as rm
from silver import pseudonymize as ps
from tests.test_silver_models import FakeOp, describe

ROOT = Path(__file__).resolve().parent.parent
MIGRATION = ROOT / "alembic" / "versions" / "0003_silver_restricted_pseudonyms.py"
KEY = bytes(range(32))


class FakeOpWithSilver(FakeOp):
    def __init__(self):
        super().__init__()
        for t in bronze.Base.metadata.sorted_tables:       # tables silver référencées (silver_run)
            if t.schema == "silver":
                t.to_metadata(self.metadata)


class TestMigration0003(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("migration_0003", MIGRATION)
        cls.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.module)
        cls.fake = FakeOpWithSilver()
        cls.module.op = cls.fake
        cls.module.upgrade()

    def test_revision_chain(self):
        self.assertEqual((self.module.revision, self.module.down_revision),
                         ("0003_silver_restricted", "0002_silver_initial"))

    def test_matches_models(self):
        for model in rm.RESTRICTED_MODELS:
            with self.subTest(table=model.__tablename__):
                migrated = self.fake.metadata.tables[f"{rm.SCHEMA}.{model.__tablename__}"]
                self.assertEqual(describe(migrated), describe(model.__table__))

    def test_access_restrictions_and_no_raw_columns(self):
        sql = " ".join(str(s) for s in self.fake.executed)
        self.assertIn(f"REVOKE ALL ON SCHEMA {rm.SCHEMA} FROM PUBLIC", sql)
        self.assertIn(f"GRANT SELECT ON ALL TABLES IN SCHEMA {rm.SCHEMA} TO {rm.READER_ROLE}", sql)
        for model in rm.RESTRICTED_MODELS:
            self.assertFalse({"operator_name", "operator_badge", "comment"} & set(model.__table__.c.keys()))

    def test_migration_0002_untouched_by_0003(self):
        self.assertNotIn("silver_restricted", (ROOT / "alembic/versions/0002_silver_initial.py").read_text("utf-8"))


class TestPseudonymize(unittest.TestCase):
    def test_hmac_is_deterministic_keyed_and_domain_separated(self):
        a = ps.pseudonym(KEY, "operator_badge", "B-001")
        self.assertEqual(a, ps.pseudonym(KEY, "operator_badge", " B-001 "))
        self.assertRegex(a, r"^[0-9a-f]{64}$")
        self.assertNotEqual(a, ps.pseudonym(bytes(32), "operator_badge", "B-001"))      # dépend de la clé
        self.assertNotEqual(a, ps.pseudonym(KEY, "operator_name", "B-001"))             # nom ≠ badge
        self.assertNotIn("B-001", a)

    def test_names_ignore_case_badges_do_not(self):
        self.assertEqual(ps.pseudonym(KEY, "operator_name", "Jean  Dupont"),
                         ps.pseudonym(KEY, "operator_name", "jean dupont"))
        self.assertNotEqual(ps.pseudonym(KEY, "operator_badge", "b-1"), ps.pseudonym(KEY, "operator_badge", "B-1"))

    def test_missing_values_stay_null(self):
        for v in (None, "", "   "):
            self.assertIsNone(ps.pseudonym(KEY, "comment", v))

    def test_key_must_exist_be_long_and_outside_repo(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "k"
            with self.assertRaises(ps.PseudonymKeyError):
                ps.load_key(path)
            ps.init_key(path)
            self.assertEqual(len(ps.load_key(path)), 32)
            with self.assertRaises(ps.PseudonymKeyError):
                ps.init_key(path)                      # jamais d'écrasement
            path.write_text("00" * 8, encoding="ascii")
            with self.assertRaises(ps.PseudonymKeyError):
                ps.load_key(path)
        with self.assertRaises(ps.PseudonymKeyError):
            ps.init_key(ROOT / "artifacts" / "cle_interdite")

    def test_badge_not_assumed_to_identify_a_person(self):
        ops = [{"operator_name_pseudonym": n, "operator_badge_pseudonym": "b1"} for n in ("n1", "n2")]
        s = ps.summary(ops, [])
        self.assertEqual(s["badges_associes_a_plusieurs_noms"], 1)
        cols = rm.IncidentOperatorPseudonym.__table__.c
        self.assertTrue(cols.operator_badge_pseudonym.nullable and cols.operator_name_pseudonym.nullable)
        self.assertFalse(cols.operator_badge_pseudonym.unique)


if __name__ == "__main__":
    unittest.main()
