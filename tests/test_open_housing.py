import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup

from gencat.housing import _read_municipal_call
from gencat.server import _pick_route


class OpenHousingTest(unittest.TestCase):
    def test_question_goes_to_live_housing(self):
        query = "quines promocions de proteccio oficial a Sant Just Desvern hi han disponibles? vull aplicar"
        self.assertEqual(_pick_route(query, "auto"), "housing")
        self.assertEqual(_pick_route(query, "mcp"), "mcp")
        self.assertNotEqual(_pick_route("Com m'inscric al registre HPO a Barcelona?", "auto"), "housing")

    def test_published_deadline_and_application_links(self):
        url = "https://promunsa.cat/convocatoria-exemple/"
        for year in (2000, 2099):
            markup = f"""
                <h1>Convocatòria de lloguer amb protecció oficial</h1>
                <p>Les sol·licituds es poden presentar fins al 9 de desembre de {year}.</p>
                <a href="https://seu-e.cat/ca/web/promunsa/tramits-i-gestions">Registre electrònic</a>
                <a href="/annex.pdf">Annex 2 – Sol·licitud</a>
            """
            with patch("gencat.housing._publisher_page", return_value=(url, BeautifulSoup(markup, "html.parser"))):
                record = _read_municipal_call(url)
            if year == 2000:
                self.assertIsNone(record)
            else:
                self.assertEqual(record["limit_inscripcio"], "2099-12-09")
                self.assertEqual(record["formulari"], "https://promunsa.cat/annex.pdf")
                self.assertIn("seu-e.cat", record["url_tramitar"])
