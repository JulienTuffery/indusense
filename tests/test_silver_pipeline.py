"""Tests du pipeline Silver (règles, conversions, déduplication, corrections, garde-fous).

Lancement : uv run python -m unittest discover -s tests -v
Les tests unitaires utilisent des lignes Bronze SYNTHÉTIQUES (aucune connexion).
La classe TestReferenceBatchDryRun exécute le dry-run en lecture seule sur le lot de
référence ; elle est ignorée si DATABASE_URL est absente (uv run --env-file .env ...).
"""
import datetime as dt
import hashlib
import os
import re
import unittest
import uuid
from decimal import Decimal
from pathlib import Path

import silver.models as sm
from silver.rules import RULES_PATH, RuleNotActive, RulesError, load_rules, parse_rules
from silver.source import selected_columns
from silver.transform import (
    Converter, ConversionError, deduplicate_emissions, replace_invalid_measures_with_null, transform,
)

ROOT = Path(__file__).resolve().parent.parent
UTC = dt.timezone.utc
BATCH = "63a50c64-43ae-4ced-9022-091a0ad81119"


def checksum(*parts) -> str:
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def bronze_row(table: str, index: int, **values) -> dict:
    """Ligne Bronze synthétique : colonnes lues par le pipeline, vides par défaut."""
    row = {"batch_id": uuid.UUID(BATCH), "source_record_index": index,
           "row_checksum": checksum(table, index, sorted(values.items()))}
    row.update({c: "" for c in selected_columns(table)})
    row.update(values)
    return row


def telemetry(index, machine, ts, temp="50.0", pressure="200.0", voltage="230.0", rot="1600.0", pieces="10"):
    return bronze_row("telemetry", index, machine_id=machine, timestamp=ts, temperature_c=temp,
                      pressure_bar=pressure, voltage_mean_v=voltage, rotation_mean_rpm=rot, pieces_produced=pieces)


def incident(index, incident_id, machine, severity="3", **types):
    base = {c: "0" for c in sm.INCIDENT_TYPE_COLUMNS}
    base.update(types)
    return bronze_row("releves_incidents", index, incident_id=incident_id, date="2026-01-10", time="08:15",
                      machine_id=machine, severity=severity, shift="matin", **base)


def maintenance(index, maintenance_id, machine, related=None, at="2026-01-11 09:00:00+00"):
    return bronze_row("maintenance", index, maintenance_id=maintenance_id, machine_code=machine,
                      maintenance_at=at, maintenance_type="reactive" if related else "proactive",
                      action_type="x", component="y", description="z", related_incident_id=related,
                      duration_hours="1.50")


def machine(index, code, hourly="20"):
    return bronze_row("machine", index, machine_code=code, commissioning_date="2020-01-01",
                      max_daily_capacity="320", max_hourly_capacity_pieces=hourly, model="M1",
                      production_line="L1", location="A1", criticality="HIGH")


def sample_bronze() -> dict:
    return {
        "machine": [machine(1, "MACH-01"), machine(2, "MACH-02")],
        "telemetry": [
            telemetry(1, "MACH-01", "2026-03-29 01:00:00", temp="0", pieces="0"),
            # Réémissions de MACH-01 à 02:00 (heure inexistante en heure de Paris : pas de DST)
            telemetry(2, "MACH-01", "2026-03-29 02:00:00", temp="51.123", pressure="201.5"),
            telemetry(3, "MACH-01", "2026-03-29 02:00:00", temp="52.0", pressure="N/A"),
            telemetry(4, "MACH-01", "2026-03-29 02:00:00", temp="", pressure="NULL"),
            telemetry(5, "MACH-02", "2026-03-29 01:00:00", temp="79.9", pieces="45"),    # pic et dépassement
            telemetry(6, "MACH-02", "2026-03-29 02:00:00", temp="9999", rot=" n/a "),   # sentinelle conservée
        ],
        "releves_incidents": [incident(1, "INC-000001", "MACH-02", type_vibration="1", type_surchauffe="1"),
                              incident(2, "INC-000002", "MACH-01")],
        "maintenance": [maintenance(1, "1", "MACH-01", related="INC-000001"),   # saisie erronée -> MACH-02
                        maintenance(2, "2", "MACH-01", related="INC-000002"),   # concordante
                        maintenance(3, "3", "MACH-02")],                        # sans incident
    }


class TestRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = load_rules()
        cls.raw = RULES_PATH.read_bytes().replace(b"\r\n", b"\n")

    def test_every_rule_is_documented(self):
        for r in self.rules.rules.values():
            self.assertTrue(r.justification and r.date and r.source and r.titre, r.id)
            if r.statut == "VALIDEE":
                self.assertTrue(r.validateur, r.id)
                self.assertGreaterEqual(r.version, 1, r.id)

    def test_pending_rules_are_inactive(self):
        pending = self.rules.by_status("EN_ATTENTE")
        self.assertGreater(len(pending), 0)
        for r in pending:
            self.assertFalse(r.active, r.id)
            with self.assertRaises(RuleNotActive):
                self.rules.require(r.id)

    def test_pending_rule_cannot_be_activated(self):
        patched = re.sub(rb"(id: SIL-IMP-01\n(?:.*\n)*?    active: )false", rb"\1true", self.raw, count=1)
        self.assertNotEqual(patched, self.raw)
        with self.assertRaises(RulesError):
            parse_rules(patched)

    def test_rules_used_by_engine_exist(self):
        used = set()
        for path in (ROOT / "silver").glob("*.py"):
            used |= set(re.findall(r"""(?:require|params|get|is_active)\(["'](SIL-[A-Z]+-\d+)["']\)""",
                                   path.read_text(encoding="utf-8")))
        self.assertTrue(used)
        self.assertEqual(used - set(self.rules.rules), set())

    def test_reference_batch(self):
        self.assertEqual(self.rules.reference_batch_id, BATCH)
        self.assertEqual(self.rules.allowed_batch_ids, (BATCH,))
        self.assertEqual(len(self.rules.sha256), 64)


class TestConverter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conv = Converter(load_rules())

    def test_decimal_without_precision_loss(self):
        for text in ("51.123", "80.0", "0.001", "215.814", "1900", "199.99999999999999999"):
            value = self.conv.decimal(text, "t.c")
            self.assertIsInstance(value, Decimal)
            self.assertEqual(str(value), text)
        for bad in ("1e3", "12,5", "abc", "--1"):
            with self.assertRaises(ConversionError):
                self.conv.decimal(bad, "t.c")

    def test_missing_tokens_become_null(self):
        for token in (None, "", "   ", "NULL", "null", "N/A", " n/a "):
            self.assertIsNone(self.conv.decimal(token, "t.c"), repr(token))
            self.assertIsNone(self.conv.text(token, "t.c"), repr(token))

    def test_zeros_are_kept(self):
        self.assertEqual(self.conv.decimal("0", "t.c"), Decimal(0))
        self.assertEqual(self.conv.decimal("0.0", "t.c"), Decimal("0.0"))
        self.assertEqual(self.conv.integer("0", "t.c"), 0)
        self.assertIs(self.conv.boolean("0", "t.c"), False)

    def test_identifiers_are_kept_verbatim(self):
        for ident in ("MACH-01", "INC-000001", "007", "115"):
            self.assertEqual(self.conv.identifier(ident), ident)
        with self.assertRaises(ConversionError):
            self.conv.identifier("")

    def test_utc_timestamps(self):
        ts = self.conv.telemetry_ts("2026-03-29 02:00:00")          # pas de changement d'heure
        self.assertEqual(ts, dt.datetime(2026, 3, 29, 2, tzinfo=UTC))
        self.assertEqual(ts.utcoffset(), dt.timedelta(0))
        self.assertEqual(self.conv.incident_ts("2026-01-10", "08:15"), dt.datetime(2026, 1, 10, 8, 15, tzinfo=UTC))
        at, offset = self.conv.maintenance_ts("2025-06-15 06:00:00+00")
        self.assertEqual((at, offset), (dt.datetime(2025, 6, 15, 6, tzinfo=UTC), 0))
        at, offset = self.conv.maintenance_ts("2025-06-15 08:00:00+02")
        self.assertEqual((at, offset), (dt.datetime(2025, 6, 15, 6, tzinfo=UTC), 120))
        for bad in ("2026-03-29T02:00", "29/03/2026 02:00:00"):
            with self.assertRaises(ConversionError):
                self.conv.telemetry_ts(bad)


class TestTransform(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = load_rules()
        cls.bronze = sample_bronze()
        cls.build = transform(cls.bronze, BATCH, cls.rules)

    def tel(self, machine_code, hour):
        key = (machine_code, dt.datetime(2026, 3, 29, hour, tzinfo=UTC))
        return next(t for t in self.build.rows("telemetry") if (t["machine_code"], t["observed_at_utc"]) == key)

    def test_build_is_valid(self):
        self.assertEqual(self.build.issues, [])
        self.assertTrue(self.build.ok, [i for i in self.build.invariants if not i["ok"]])

    def test_last_emission_is_retained_entirely(self):
        t = self.tel("MACH-01", 2)
        # dernière émission (index 4) : température vide, pression « NULL » -> NULL, même si
        # les émissions antérieures étaient plus complètes ; aucune moyenne, aucun mélange
        self.assertIsNone(t["temperature_c"])
        self.assertIsNone(t["pressure_bar"])
        self.assertEqual(t["voltage_mean_v"], Decimal("230.0"))
        prov = sorted((p for p in self.build.rows("telemetry_provenance") if p["telemetry_id"] == t["telemetry_id"]),
                      key=lambda p: p["source_record_index"])
        self.assertEqual([(p["source_record_index"], p["emission_rank"], p["is_retained"]) for p in prov],
                         [(2, 1, False), (3, 2, False), (4, 3, True)])

    def test_all_provenances_are_kept(self):
        prov = self.build.rows("telemetry_provenance")
        self.assertEqual(sorted(p["source_record_index"] for p in prov), [1, 2, 3, 4, 5, 6])
        self.assertEqual(len(self.build.rows("telemetry")), 4)
        self.assertEqual(self.build.dedup.superseded, 2)
        self.assertEqual(self.build.dedup.group_sizes, {1: 3, 3: 1})
        for p in prov:
            self.assertEqual(p["row_checksum"],
                             next(r["row_checksum"] for r in self.bronze["telemetry"]
                                  if r["source_record_index"] == p["source_record_index"]))

    def test_dedup_is_order_independent_and_deterministic(self):
        rows = [{"k": "a", "source_record_index": i} for i in (7, 3, 9, 1)]
        groups = deduplicate_emissions(reversed(rows), ("k",))
        self.assertEqual(groups[0].retained["source_record_index"], 9)
        again = transform(sample_bronze(), BATCH, self.rules)
        self.assertEqual(again.tables, self.build.tables)
        self.assertEqual([t["telemetry_id"] for t in self.build.rows("telemetry")], [1, 2, 3, 4])

    def test_zeros_peaks_capacity_and_sentinels_are_kept(self):
        self.assertEqual(self.tel("MACH-01", 1)["temperature_c"], Decimal("0"))
        self.assertEqual(self.tel("MACH-01", 1)["pieces_produced"], 0)
        peak = self.tel("MACH-02", 1)
        self.assertEqual(peak["temperature_c"], Decimal("79.9"))
        self.assertEqual(peak["pieces_produced"], 45)               # > capacité horaire 20, conservé
        sentinel = self.tel("MACH-02", 2)
        self.assertEqual(sentinel["temperature_c"], Decimal("9999"))  # SIL-ATY-10 en attente : non remplacé
        self.assertIsNone(sentinel["rotation_mean_rpm"])            # « n/a » reconnu comme absence

    def test_pending_rule_is_not_executed(self):
        with self.assertRaises(RuleNotActive):
            replace_invalid_measures_with_null(self.build.rows("telemetry"), self.rules)
        # Une fois validée ET activée dans rules.yml, la même fonction s'exécuterait
        raw = RULES_PATH.read_bytes().replace(b"\r\n", b"\n")
        # (validée pour le temps B mais inactive au temps A)
        patched = re.sub(rb"(id: SIL-ATY-10\n(?:.*\n)*?    active: )false", rb"\1true", raw, count=1)
        validated = parse_rules(patched)
        cleaned = replace_invalid_measures_with_null(self.build.rows("telemetry"), validated)
        by_key = {(t["machine_code"], t["observed_at_utc"].hour): t for t in cleaned}
        self.assertIsNone(by_key[("MACH-02", 2)]["temperature_c"])                # sentinelle -> NULL
        self.assertEqual(by_key[("MACH-02", 1)]["temperature_c"], Decimal("79.9"))  # pic conservé
        # l'entrée n'est pas modifiée (fonction pure)
        self.assertEqual(self.tel("MACH-02", 2)["temperature_c"], Decimal("9999"))

    def test_identifiers_and_utc(self):
        self.assertEqual({m["machine_code"] for m in self.build.rows("machine")}, {"MACH-01", "MACH-02"})
        self.assertEqual({m["maintenance_id"] for m in self.build.rows("maintenance")}, {"1", "2", "3"})
        inc = {i["incident_id"]: i for i in self.build.rows("incident")}
        self.assertEqual(inc["INC-000001"]["occurred_at_utc"], dt.datetime(2026, 1, 10, 8, 15, tzinfo=UTC))
        # plusieurs indicateurs actifs simultanément (SIL-INC-02)
        self.assertTrue(inc["INC-000001"]["type_vibration"] and inc["INC-000001"]["type_surchauffe"])

    def test_maintenance_machine_correction(self):
        m = {x["maintenance_id"]: x for x in self.build.rows("maintenance")}
        self.assertEqual(m["1"]["machine_code"], "MACH-02")     # corrigée par l'incident
        self.assertEqual(m["2"]["machine_code"], "MACH-01")     # concordante, inchangée
        self.assertEqual(m["3"]["machine_code"], "MACH-02")     # sans incident, inchangée
        self.assertIsNone(m["3"]["related_incident_id"])
        [c] = self.build.rows("maintenance_machine_correction")
        self.assertEqual((c["maintenance_id"], c["related_incident_id"], c["original_machine_code"],
                          c["corrected_machine_code"], c["maintenance_source_record_index"],
                          c["incident_source_record_index"], c["rule_ref"]),
                         ("1", "INC-000001", "MACH-01", "MACH-02", 1, 1, "SIL-MNT-01@v1"))
        self.assertTrue(c["justification"])
        # Bronze n'est pas modifié
        self.assertEqual(self.bronze["maintenance"][0]["machine_code"], "MACH-01")

    def test_rows_match_table_columns(self):
        for name, rows in self.build.tables.items():
            table = sm.Base.metadata.tables[f"silver.{name}"]
            expected = set(table.c.keys()) - {"silver_run_id"}
            for row in rows[:1]:
                self.assertEqual(set(row), expected, name)

    def test_no_personal_columns_read_or_written(self):
        for table in ("releves_incidents", "telemetry", "machine", "maintenance"):
            self.assertFalse(sm.EXCLUDED_PERSONAL_COLUMNS & set(selected_columns(table)))
        bronze = sample_bronze()
        bronze["releves_incidents"][0]["operator_name"] = "x"
        with self.assertRaises(ValueError):
            transform(bronze, BATCH, self.rules)


class TestStep3BRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = load_rules()

    def test_shift_computed_from_utc_hour(self):
        bronze = sample_bronze()
        for hour, expected in (("04:59", "nuit"), ("05:00", "matin"), ("12:59", "matin"),
                               ("13:00", "apres-midi"), ("21:00", "nuit")):
            bronze["releves_incidents"][1]["time"] = hour
            inc = {i["incident_id"]: i for i in transform(bronze, BATCH, self.rules).rows("incident")}
            self.assertEqual(inc["INC-000002"]["shift"], expected, hour)

    def test_untyped_incident_excluded_only_without_maintenance(self):
        bronze = sample_bronze()
        bronze["releves_incidents"].append(incident(3, "INC-000003", "MACH-01"))   # aucun type, aucune maintenance
        build = transform(bronze, BATCH, self.rules)            # INC-000002 : aucun type MAIS une maintenance
        ids = {i["incident_id"] for i in build.rows("incident")}
        self.assertNotIn("INC-000003", ids)
        self.assertIn("INC-000002", ids)
        self.assertEqual([e["incident_id"] for e in build.exclusions["incident"]], ["INC-000003"])
        self.assertEqual(build.exclusions["incident"][0]["source_record_index"], 3)
        self.assertTrue(build.ok, [i for i in build.invariants if not i["ok"]])

    def test_temps_b_rules_not_executed(self):
        for rule_id in ("SIL-MISS-11", "SIL-ATY-10", "SIL-RGPD-10", "SIL-RGPD-12", "SIL-IMP-01"):
            self.assertFalse(self.rules.get(rule_id).executable, rule_id)


class TestBlockingIssues(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = load_rules()

    def codes(self, bronze):
        return {i.code for i in transform(bronze, BATCH, self.rules).issues}

    def test_orphan_machine_blocks_without_deletion(self):
        bronze = sample_bronze()
        bronze["telemetry"].append(telemetry(7, "MACH-99", "2026-03-29 03:00:00"))
        build = transform(bronze, BATCH, self.rules)
        self.assertIn("reference_orpheline", {i.code for i in build.issues})
        self.assertFalse(build.ok)
        self.assertIn("MACH-99", {t["machine_code"] for t in build.rows("telemetry")})   # rien supprimé

    def test_duplicate_identifier_blocks(self):
        bronze = sample_bronze()
        bronze["releves_incidents"].append(incident(3, "INC-000002", "MACH-01"))
        self.assertIn("identifiant_double", self.codes(bronze))

    def test_severity_out_of_scale_blocks(self):
        bronze = sample_bronze()
        bronze["releves_incidents"][1]["severity"] = "6"
        self.assertIn("gravite_hors_echelle", self.codes(bronze))

    def test_unknown_token_blocks(self):
        bronze = sample_bronze()
        bronze["telemetry"][0]["pressure_bar"] = "ERR"
        self.assertIn("conversion", self.codes(bronze))

    def test_unknown_related_incident_blocks(self):
        bronze = sample_bronze()
        bronze["maintenance"][2]["related_incident_id"] = "INC-999999"
        self.assertIn("incident_introuvable", self.codes(bronze))


@unittest.skipUnless(os.environ.get("DATABASE_URL"), "DATABASE_URL absente : dry-run du lot de référence ignoré")
class TestReferenceBatchDryRun(unittest.TestCase):
    """Dry-run en LECTURE SEULE sur le lot de référence (aucune écriture)."""

    @classmethod
    def setUpClass(cls):
        from silver.build import run_dry_run
        from silver.source import make_engine
        cls.engine = make_engine()
        cls.dry = run_dry_run(cls.engine)
        cls.build = cls.dry.build

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def test_expected_volumes(self):
        from silver.transform import volumes
        self.assertEqual(volumes(self.build), self.dry.ruleset.expected_volumes)
        self.assertTrue(self.build.ok, [i for i in self.build.invariants if not i["ok"]])

    def test_24_maintenance_corrections(self):
        corrections = self.build.rows("maintenance_machine_correction")
        self.assertEqual(len(corrections), 24)
        incidents = {i["incident_id"]: i["machine_code"] for i in self.build.rows("incident")}
        for c in corrections:
            self.assertNotEqual(c["original_machine_code"], c["corrected_machine_code"])
            self.assertEqual(c["corrected_machine_code"], incidents[c["related_incident_id"]])
        linked = [m for m in self.build.rows("maintenance") if m["related_incident_id"]]
        self.assertEqual(len(linked), 25)
        self.assertTrue(all(m["machine_code"] == incidents[m["related_incident_id"]] for m in linked))

    def test_bronze_checksums_and_versions(self):
        names = {i["controle"]: i for i in self.build.invariants}
        for table in ("telemetry", "releves_incidents", "machine", "maintenance"):
            self.assertTrue(names[f"{table} : row_checksum Bronze recalculé identique (écarts)"]["ok"])
            self.assertTrue(names[f"{table} : version des règles de typage Bronze"]["ok"])

    def test_database_untouched(self):
        from silver.build import database_state
        state = database_state(self.engine)
        self.assertIn(state["revision"], {"0001_bronze_initial", "0002_silver_initial", "0003_silver_restricted"})


if __name__ == "__main__":
    unittest.main()
