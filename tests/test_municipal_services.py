import unittest

from gencat.local_gov import find_municipal_service


class MunicipalServiceTest(unittest.TestCase):
    def test_verified_destinations(self):
        cases = [
            ("Vull veure quines opcions d'empreneduria tenen a Esplugues", "esplugues-emprenedoria"),
            ("Com m’empadrono a Esplugues?", "esplugues-padro"),
            ("On puc apuntar el meu fill a natació a Vic?", "vic-natacio"),
            ("On tenen cursos d’emprenedoria a Barcelona?", "barcelona-cursos-emprenedoria"),
        ]
        for question, service_id in cases:
            with self.subTest(question=question):
                self.assertEqual(find_municipal_service(question)["id"], service_id)

    def test_unrelated_queries_keep_general_route(self):
        for question in (
            "Vull demanar la renda garantida a Esplugues",
            "Opcions d’emprenedoria a l'Hospitalet",
            "Quins cursos d’emprenedoria hi ha?",
        ):
            with self.subTest(question=question):
                self.assertIsNone(find_municipal_service(question))
