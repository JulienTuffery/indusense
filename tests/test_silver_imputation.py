"""Tests ciblés temps B : simulations fictives et table des décisions (sans base)."""
import unittest

import pandas as pd

from silver import imputation as imp
from silver.rules import load_rules


class TestSimulations(unittest.TestCase):
    def test_locf_is_causal_bounded_and_requires_running(self):
        r = imp.simulate_locf([1.0, None, None, None], 2, [True] * 4)
        self.assertEqual([x["estimation"] for x in r], [1.0, 1.0, 1.0, None])   # 3e heure > 2 h
        self.assertTrue(all(x["was_missing"] for x in r[1:]))
        self.assertTrue(all(x["valeur_originale"] is None for x in r[1:]))      # original jamais écrasé
        stop = imp.simulate_locf([1.0, None], 2, [True, False])
        self.assertIsNone(stop[1]["estimation"])
        self.assertIn("arrêt", stop[1]["motif"])
        self.assertIsNone(imp.simulate_locf([None, 5.0], 2, [True, True])[0]["estimation"])  # pas de passé

    def test_retrospective_interpolation_uses_future_and_is_flagged(self):
        r = imp.simulate_retrospective_interpolation([0.0, None, 2.0])
        self.assertEqual(r[1]["estimation"], 1.0)
        self.assertIn("a posteriori", r[1]["motif"])

    def test_decisions_table_columns_and_status(self):
        t = imp.decisions_table(load_rules())
        self.assertTrue({"variable", "usage", "groupe", "max_gap_h", "methode", "version", "validateur",
                         "statut"} <= set(t.columns))
        self.assertFalse(load_rules().get("SIL-MISS-11").active)
        self.assertFalse(load_rules().get("SIL-ATY-10").active)

    def test_exclusion_counts_without_double_counting(self):
        h = pd.Timestamp("2025-01-01", tz="UTC")
        cells = pd.DataFrame({"sequence_id": [0, 1, 1], "machine_code": ["M"] * 3, "variable": ["a", "b", "b"],
                              "heure_utc": [h, h, h + pd.Timedelta(hours=1)],
                              "etat_machine": ["fonctionnement_confirme"] * 2 + ["arret_confirme_intervention"]})
        dec = pd.DataFrame({"sequence_id": [0, 1], "decision": ["exclusion du futur entraînement"] * 2})
        c = imp.exclusion_counts(cells, dec, 10)
        self.assertEqual((c["cellules_potentiellement_exclues"], c["lignes_potentiellement_exclues_distinctes"]), (2, 1))


if __name__ == "__main__":
    unittest.main()
