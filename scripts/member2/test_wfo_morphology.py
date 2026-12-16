import unittest

from import_wfo_morphology import brazilian_morphology, morphology


class MorphologyTests(unittest.TestCase):
    def extract(self, description, language="en"):
        return list(morphology(description, "Testus example", language))

    def test_scoped_leaf_blade_and_paired_measurements(self):
        values = self.extract("Basal leaves opposite; petioles 4–5 mm long; blade ovate, "
                              "5–11 × 3–8 cm, margins serrate. Petals 8 mm long.")
        self.assertIn(("leaf_arrangement", "opposite"), values)
        self.assertIn(("leaf_shape", "ovate"), values)
        self.assertIn(("leaf_margin", "serrate"), values)
        self.assertIn(("leaf_length", "5–11 cm long"), values)
        self.assertIn(("leaf_width", "3–8 cm wide"), values)
        self.assertEqual(sum(f == "leaf_length" for f, _ in values), 1)

    def test_leaflet_measurement_is_not_leaf_measurement(self):
        values = self.extract("Leaves compound; leaflets elliptic, 2 × 4 cm.")
        self.assertEqual(values, [("leaf_type", "compound")])

    def test_excludes_different_organ_measurements_and_pigment(self):
        values = self.extract("Flowers cup-shaped, white, perianth ± 1 mm long. "
                              "Stems erect, sparsely brown scaly. Leaf blade yellowish white spotted.")
        self.assertIn(("flower_shape", "cup-shaped"), values)
        self.assertIn(("flower_color", "white"), values)
        self.assertIn(("stem_type", "erect"), values)
        self.assertFalse({"flower_size", "stem_color", "leaf_color"} & {f for f, _ in values})

    def test_scoped_corolla_pigment(self):
        self.assertIn(("flower_color", {"part": "corolla", "color": "white"}),
                      self.extract("Corolla white; stamens purple."))

    def test_spanish_explicit_character_states(self):
        values = self.extract("Hojas opuestas; pecíolo 3 mm; lámina 6–18 X 3–8 cm. "
                              "Fls. amarillas; sépalos verdes. Frs. negros.", "es")
        for expected in [("leaf_arrangement", "opposite"), ("leaf_length", "6–18 cm long"),
                         ("flower_color", "yellow"), ("fruit_color", "black")]:
            self.assertIn(expected, values)
        self.assertNotIn(("flower_color", "green"), values)

    def test_brazilian_character_labels(self):
        values = list(brazilian_morphology("Stem: shoot twining; colour green. Leaf: phylotaxy opposite; "
                                          "blade ovate; petiole colour brown; margin entire. "
                                          "Flower: number 6; colour white. Fruit: cypsela compressed."))
        for expected in [("stem_type", "twining"), ("stem_color", "green"), ("leaf_arrangement", "opposite"),
                         ("leaf_shape", "ovate"), ("leaf_margin", "entire"), ("flower_color", "white"),
                         ("fruit_type", "cypsela")]:
            self.assertIn(expected, values)
        self.assertNotIn(("leaf_color", "brown"), values)

    def test_french_decimal_measurements_and_organ_scope(self):
        values = self.extract("Liane' de 2 m de haut.' Feuilles' opposées, de 1,5–3 cm de long; "
                              "pétiole de 30 mm de long; limbe elliptique. Fleurs jaunes.", "fr")
        for expected in [("biological_form", "liana"), ("leaf_arrangement", "opposite"),
                         ("leaf_length", "1.5–3 cm long"), ("leaf_shape", "elliptic"), ("flower_color", "yellow")]:
            self.assertIn(expected, values)
        self.assertNotIn(("leaf_length", "30 mm long"), values)

    def test_turkish_bark_color_is_not_stem_color(self):
        values = self.extract("Gövde kabuğu gri. Yapraklar tüysüz, 2–5 cm uzunluğunda. Çiçekler beyaz.", "tr")
        self.assertIn(("leaf_hairs", "glabrous"), values)
        self.assertIn(("flower_color", "white"), values)
        self.assertNotIn(("stem_color", "grey"), values)


if __name__ == "__main__":
    unittest.main()
