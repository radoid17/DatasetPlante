import unittest
from pathlib import Path

from import_grassbase import explicit_values
from import_regional_traits import species, toxicity_claims
from process_member2 import NONCOMMERCIAL, source_paths


class RegionalTraitsTests(unittest.TestCase):
    def test_scientific_name_rejects_broader_and_infraspecific_records(self):
        self.assertEqual(species("Acer negundo L."), "Acer negundo")
        for name in ("Lilium bulbiferum L. s.l.", "Acer negundo var. californicum", "Acer negundo 'Flamingo'"):
            self.assertIsNone(species(name))

    def test_toxicity_audiences_come_from_explicit_columns(self):
        self.assertEqual(list(toxicity_claims("unknown", "very strong toxic (cat)")),
                         [("cats", "very strong toxic", "Animal_toxicity")])
        self.assertEqual(list(toxicity_claims("toxic", "strong toxic")),
                         [("human", "toxic", "Human_toxicity"),
                          ("unspecified", "animal toxicity: strong toxic", "Animal_toxicity")])
        self.assertEqual(list(toxicity_claims("unknown", "")), [])

    def test_grassbase_discards_implicit_and_missing_states(self):
        key = "leafBlades_outline"
        states = {(key, "3"): "linear <<implicit>>"}
        self.assertEqual(list(explicit_values(key, "3<i>", states)), [])
        self.assertEqual(list(explicit_values(key, "NA", states)), [])
        self.assertEqual(list(explicit_values(key, "3", states)), ["linear"])
        self.assertEqual(list(explicit_values("leafBlades_width", "(1-) 3-8 (-10)", {})), ["3-8 mm wide"])

    def test_restricted_exports_require_explicit_opt_in(self):
        paths = (Path("data"), Path("data/bulk"))
        self.assertTrue(set(NONCOMMERCIAL).isdisjoint(dict(source_paths(*paths))))
        self.assertTrue(set(NONCOMMERCIAL) <= dict(source_paths(*paths, include_noncommercial=True)).keys())


if __name__ == "__main__":
    unittest.main()
