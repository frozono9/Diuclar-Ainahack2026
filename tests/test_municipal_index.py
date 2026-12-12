import unittest

from gencat.municipal_index import search_municipal_index


class MunicipalIndexTest(unittest.TestCase):
    def test_published_procedure_and_service_pages(self):
        cases = [
            ("On puc fer una instància genèrica a Figueres?", "/tramit/12873385"),
            ("Com faig el canvi de titularitat d'activitats a Balaguer?", "/tramit/14751112"),
            ("Com funciona la recollida de mobles a Granollers?", "/servei-recollida-mobles-i-trastos-vells"),
            ("Quins serveis d'emprenedoria tenen a Reus?", "/servei-dassessorament-lempresa-i-lemprenedoria"),
            ("Com demano la recollida de poda a Reus?", "/serveis/recollida-de-poda"),
        ]
        for question, path in cases:
            with self.subTest(question=question):
                result = search_municipal_index(question)
                self.assertTrue(result["url"].endswith(path))

    def test_equally_relevant_pages_are_all_shown(self):
        result = search_municipal_index("On és la deixalleria a Granollers?")
        self.assertIsNone(result["url"])
        self.assertEqual(len(result["alternatives"]), 2)

    def test_ambiguous_and_external_requests_keep_existing_routing(self):
        for question in (
            "On és la deixalleria a Granollers o a Reus?",
            "Vull demanar la renda garantida a Esplugues",
            "Com trec el passaport a Reus?",
        ):
            with self.subTest(question=question):
                self.assertIsNone(search_municipal_index(question))
