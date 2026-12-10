"""Tests unitaires simples de bronze.infer (bibliothèque standard unittest).

Lancement : uv run python -m unittest discover -s tests -v
"""
import unittest
from decimal import Decimal

from bronze.infer import checksum_row, completeness, infer_column


class TestInference(unittest.TestCase):
    def check(self, column, values, expected):
        r = infer_column("test", column, values)
        self.assertEqual((r.orthogonal, r.semantic), expected, r)
        return r

    def test_identifiers_stay_text(self):
        self.check("machine_id", ["MACH-01", "MACH-02"], ("text", "IDENTIFIER"))
        r = self.check("maintenance_id", ["1", "2", "3"], ("text", "IDENTIFIER"))
        self.assertTrue(any("conservées en text" in n for n in r.notes))

    def test_operator_name_is_identifier(self):
        self.check("operator_name", ["Prénom Nom", "Autre Nom"], ("text", "IDENTIFIER"))
        self.check("operator_name", [" Nom"], ("text", "UNKNOWN"))   # espace parasite

    def test_identifier_ignores_null(self):
        r = self.check("related_incident_id", [None, "INC-000037", None], ("text", "IDENTIFIER"))
        self.assertEqual((r.non_empty, r.ratio), (1, 1.0))

    def test_datetime(self):
        self.check("timestamp", ["2025-06-01 00:00:00"], ("text", "DATETIME"))
        self.check("date", ["2025-06-01"], ("text", "DATETIME"))
        self.check("time", ["05:42"], ("text", "DATETIME"))
        self.check("maintenance_at", ["2025-06-15 10:00:00+00"], ("text", "DATETIME"))

    def test_invalid_date_is_unknown(self):
        r = self.check("date", ["2025-06-01", "2025-02-30"], ("text", "UNKNOWN"))
        self.assertTrue(r.needs_review)
        self.assertEqual(r.compatible, 1)

    def test_numbers(self):
        self.check("temperature_c", ["46.348", "", "45"], ("float", "NUMBER"))
        self.check("pieces_produced", ["4", "13"], ("int", "NUMBER"))

    def test_measure_with_text_is_unknown(self):
        r = self.check("temperature_c", ["46.3", "N/A"], ("text", "UNKNOWN"))
        self.assertTrue(r.needs_review and r.contradictions)

    def test_indicators(self):
        self.check("type_vibration", ["0", "1", "0"], ("bool", "CATEGORIAL"))
        r = self.check("type_vibration", ["0", "1", "2"], ("text", "UNKNOWN"))
        self.assertTrue(r.needs_review)

    def test_categories_and_free_text(self):
        self.check("severity", ["2", "3", "5"], ("int", "CATEGORIAL"))
        self.check("shift", ["nuit", "matin"], ("text", "CATEGORIAL"))
        self.check("comment", ["chauffe anormale"], ("text", "FREE_TEXT"))

    def test_value_only_rule_is_flagged(self):
        r = self.check("libelle_inconnu", ["A", "B", "A", "B"], ("text", "CATEGORIAL"))
        self.assertTrue(any("ambiguïté" in n for n in r.notes))

    def test_masked_examples(self):
        r = infer_column("t", "date", ["secret"], masked=True)
        self.assertNotIn("secret", " ".join(r.contradictions + r.notes))

    def test_source_values_unchanged(self):
        values = ["001", "", None, "NULL"]
        copy = list(values)
        infer_column("t", "x", values)
        checksum_row(values)
        completeness(values)
        self.assertEqual(values, copy)


class TestChecksumCompleteness(unittest.TestCase):
    def test_checksum_format_and_determinism(self):
        c = checksum_row(["MACH-01", "1", None])
        self.assertEqual(len(c), 64)
        self.assertEqual(c, checksum_row(["MACH-01", "1", None]))

    def test_checksum_distinctions(self):
        variants = [None, "", "0", "001", "1", "NULL"]
        sums = {checksum_row([v]) for v in variants}
        self.assertEqual(len(sums), len(variants))

    def test_checksum_order_matters(self):
        self.assertNotEqual(checksum_row(["a", "b"]), checksum_row(["b", "a"]))

    def test_checksum_reference(self):
        # sha256('["a",null,""]') calculé indépendamment
        import hashlib
        self.assertEqual(checksum_row(["a", None, ""]),
                         hashlib.sha256('["a",null,""]'.encode()).hexdigest())

    def test_completeness(self):
        self.assertEqual(completeness(["a"] * 6 + [""]), Decimal("0.85714"))
        self.assertEqual(completeness(["a", None]), Decimal("0.50000"))
        self.assertEqual(completeness(["0", "NULL"]), Decimal("1.00000"))
        self.assertEqual(completeness([None, ""]), Decimal("0.00000"))
        with self.assertRaises(ValueError):
            completeness([])


if __name__ == "__main__":
    unittest.main()
