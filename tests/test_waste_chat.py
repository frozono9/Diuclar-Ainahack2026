import unittest

from gencat.server import _pick_route
from gencat.waste import chat_args, lookup


class WasteChatTest(unittest.TestCase):
    def test_residential_disposal_and_singular_recycling_centre(self):
        for question in (
            "on tirar metalls i runa a Sant Just Desvern",
            "on esta la deixalleria a Sant Just?",
        ):
            with self.subTest(question=question):
                self.assertEqual(_pick_route(question, "auto"), "mcp")
                self.assertEqual(chat_args(question), {"mode": "deixalleries", "municipi": "Sant Just Desvern"})

    def test_waste_filter_and_permits_keep_their_paths(self):
        self.assertEqual(chat_args("Deixalleries a Barcelona que accepten piles"),
                         {"mode": "deixalleries", "municipi": "Barcelona", "q": "piles"})
        self.assertEqual(_pick_route("Com demano un permís d'obres a Sant Just?", "auto"), "tramits")

    def test_relocated_facility_uses_operator_address(self):
        result = lookup("deixalleries", None, "Sant Just Desvern", None, None, None, None, "ca", 0, 5)
        self.assertEqual(result["total"], 1)
        self.assertIn("Ponce de León, 22", result["resultats"][0]["adreca_font"])
        self.assertTrue(result["font"].startswith("https://www.amb.cat/"))
