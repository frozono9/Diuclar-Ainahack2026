import asyncio
import json
import unittest
from unittest.mock import patch

import httpx

from gencat.voz import pipeline
from tests.test_voz_agent import FakeLLM, sse


class MunicipalVoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_arc_recovers_after_startup_timeout_and_reports_fresh_years(self):
        cfg = pipeline.Config(repte="4")
        api = pipeline.app(cfg)
        batch = [{"municipi": "Girona", "any": "2023", "r_s_r_m_total": "12.5"}]
        downloads = [httpx.ReadTimeout("cold index"), ("url", "application/json", json.dumps(batch).encode())]
        waits = []
        retry = asyncio.Event()
        refreshed = asyncio.Event()

        async def wait(seconds):
            waits.append(seconds)
            if len(waits) == 1:
                await retry.wait()
            else:
                refreshed.set()
                await asyncio.Event().wait()

        with patch.object(pipeline, 'tts_voice'), patch('gencat.voz.dades._download', side_effect=downloads), \
                patch('gencat.voz.pipeline.asyncio.sleep', wait):
            async with api.router.lifespan_context(api), httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=api), base_url="http://test") as client:
                self.assertEqual((await client.get('/health/arc')).status_code, 503)
                retry.set()
                await asyncio.wait_for(refreshed.wait(), 2)
                self.assertLessEqual(waits[0], 10)
                self.assertEqual(waits[1], 600)
                self.assertEqual((await client.get('/health/arc')).json(), {"years": [2023]})
                with patch.object(cfg.published, 'updated', cfg.published.updated - 1800):
                    self.assertEqual((await client.get('/health/arc')).status_code, 503)

    async def heard_after_amposta(self, question, args, preamble=None):
        tool = "consultar_recollida_selectiva"
        llm = FakeLLM([
            sse(calls=[(tool, {"municipis": ["Amposta"], "any": 2024})]),
            sse(preamble, calls=[(tool, args)]),
            sse("A Amposta, el 2024, un 30,5 %."),  # stale answer if the model gets another round
        ])
        rates = {("Amposta", 2024): "30.5", ("Amposta", 2023): "29.5",
                 ("Berga", 2024): "42.14", ("Reus", 2024): "33.2", ("Badalona", 2024): "36.1"}
        lookups, said, published = [], [], []

        def publisher(mode, query, city, county, postcode, code, year, *args):
            lookups.append((city, year))
            return {"resultats": [{"municipi": city, "any": year, "r_s_r_m_total": rates[city, year]}]}

        async def say(sentence):
            said.append(sentence)

        async with httpx.AsyncClient(transport=httpx.MockTransport(llm)) as client:
            agent = await pipeline.open_voice_agent(pipeline.Config(repte="4"), client, None, published.append)
            with patch("gencat.waste.lookup", side_effect=publisher):
                await agent.turn("Quin percentatge de recollida selectiva va fer Amposta el 2024?", say)
                self.assertIn("A Amposta, el 2024, un 30,5 %.", said)
                said.clear()
                await agent.turn(question, say)
        return said, lookups[1:], published[1:]

    async def test_recovers_omitted_municipality_from_the_current_transcript(self):
        said, lookups, _ = await self.heard_after_amposta(
            "Quin percentatge de recollida selectiva va fer Berga el 2024?", {"any": 2024})
        self.assertIn("A Berga, el 2024, un 42,14 %.", said)
        self.assertEqual(lookups, [("Berga", 2024)])
        self.assertNotIn("Amposta", " ".join(said))

    async def test_year_only_follow_up_keeps_the_municipality(self):
        said, lookups, _ = await self.heard_after_amposta("I el 2023?", {"any": 2023})
        self.assertIn("A Amposta, el 2023, un 29,5 %.", said)
        self.assertEqual(lookups, [("Amposta", 2023)])

    async def test_recovers_two_municipalities_from_the_same_question(self):
        said, lookups, _ = await self.heard_after_amposta(
            "Quants punts percentuals de diferència hi ha entre Berga i Reus el 2024?", {"any": 2024})
        self.assertIn("El 2024, la diferència entre Berga i Reus és de 8,94 punts percentuals.", said)
        self.assertCountEqual(lookups, [("Berga", 2024), ("Reus", 2024)])

    async def test_omitted_municipality_in_short_follow_up_keeps_the_year(self):
        said, lookups, _ = await self.heard_after_amposta("I a Badalona?", {})
        self.assertIn("A Badalona, el 2024, un 36,1 %.", said)
        self.assertEqual(lookups, [("Badalona", 2024)])

    async def test_unknown_municipality_asks_before_any_stale_data(self):
        for question in ("Quin percentatge de recollida selectiva va fer baix el 2024?",
                         "Quin percentatge de recollida selectiva va fer Berga Alta el 2024?",
                         "Quina diferència hi ha entre Berga i baix el 2024?"):
            with self.subTest(question=question):
                said, lookups, published = await self.heard_after_amposta(
                    question, {"any": 2024}, preamble="A Amposta, el 2024, un 30,5 %.")
                self.assertRegex(" ".join(said), r"[Qq]uin[s]? municipi[s]?.*\?")
                self.assertNotIn("30,5", " ".join(said))
                self.assertEqual(lookups, [])
                self.assertEqual(published, [])

    async def test_fresh_rates_are_shared_but_missing_or_stale_data_goes_to_the_source(self):
        from gencat.voz import dades

        rates = dades.PublishedRates()
        batch = [{"municipi": "Girona", "any": "2023", "r_s_r_m_total": "12.5"}]
        with patch("gencat.voz.dades._download", return_value=("url", "application/json", json.dumps(batch).encode())):
            rates.refresh()
        with patch("gencat.waste.lookup", return_value={"resultats": [], "estat": "sense_registres_publicats"}) as live:
            session = dades.MunicipalDataSession(published=rates)
            result = await session.call_tool(dades.TOOL_NAME, {"municipis": ["Girona", "Reus"], "any": 2023})
            rows = result.structuredContent["resultats"]
            self.assertEqual(rows[0]["percentatge"], "12.5")
            self.assertEqual(rows[1]["estat"], "sense_registres_publicats")
            self.assertEqual(live.call_count, 1)
            with patch.object(rates, "updated", rates.updated - 1800):
                result = await dades.MunicipalDataSession(published=rates).call_tool(
                    dades.TOOL_NAME, {"municipis": ["Girona"], "any": 2023})
            self.assertEqual(result.structuredContent["resultats"][0]["estat"], "sense_registres_publicats")

    async def test_published_rates_fold_accents_but_leave_homonyms_to_the_source(self):
        from gencat.voz import dades

        rates = dades.PublishedRates()
        batch = [{"municipi": city, "any": str(year), "r_s_r_m_total": rate}
                 for city, year, rate in [("Manresa", 2024, "40.2"), ("Homònim", 2024, "10"),
                                           ("Homonim", 2024, "20"), ("Homonim", 2023, "30"),
                                           ("Coincident", 2024, "15"), ("Coincident", 2024, "25")]]
        with patch("gencat.voz.dades._download", return_value=("url", "application/json", json.dumps(batch).encode())):
            rates.refresh()
        with patch("gencat.waste.lookup", return_value={"resultats": [], "estat": "cal_municipi"}) as live:
            session = dades.MunicipalDataSession(published=rates)
            result = await session.call_tool(dades.TOOL_NAME, {"municipis": ["Manresà"], "any": 2024})
            self.assertEqual(result.structuredContent["resultats"],
                             [{"municipi": "Manresa", "any": 2024, "percentatge": "40.2"}])
            live.assert_not_called()
            await session.call_tool(dades.TOOL_NAME, {"municipis": ["Homonim", "Coincident"], "any": 2024})
            self.assertCountEqual([call.args[2] for call in live.call_args_list], ["Homonim", "Coincident"])
            self.assertEqual(rates.get("Homònim", 2023)["percentatge"], "30")
            self.assertIsNone(rates.get("Manresa", 2023))

    async def test_comparison_reuses_recent_official_rows_in_the_same_call(self):
        from gencat.voz.dades import MunicipalDataSession, TOOL_NAME

        def publish(mode, query, city, county, postcode, code, year, *args):
            return {"resultats": [{"municipi": city, "any": year, "r_s_r_m_total": "12.5"}]}

        session = MunicipalDataSession()
        with patch("gencat.waste.lookup", side_effect=publish) as source:
            await session.call_tool(TOOL_NAME, {"municipis": ["Reus"], "any": 2023})
            compared = await session.call_tool(TOOL_NAME, {"municipis": ["Reus", "Girona"]})
            self.assertEqual(compared.structuredContent["diferencia_punts_percentuals"], "0.0")
            self.assertEqual(source.call_count, 2)
            await MunicipalDataSession().call_tool(TOOL_NAME, {"municipis": ["Reus"], "any": 2023})
            self.assertEqual(source.call_count, 3)

    async def test_follow_up_reuses_the_year_and_speaks_published_values(self):
        tool = "consultar_recollida_selectiva"
        llm = FakeLLM([
            sse(calls=[(tool, {"municipis": ["Barcelona"], "any": 2024})]),
            sse(calls=[(tool, {"municipis": ["Badalona"]})]),
            sse(calls=[(tool, {"municipis": ["Barcelona", "Badalona"]})]),
        ])
        records = {
            "Barcelona": {"municipi": "Barcelona", "any": "2024", "r_s_r_m_total": "42.14"},
            "Badalona": {"municipi": "Badalona", "any": "2024", "r_s_r_m_total": "33.2"},
        }

        def publisher(mode, query, municipality, county, postcode, code, year, language, offset, limit):
            self.assertEqual((mode, year), ("estadistiques", 2024))
            return {"estat": "resultats_publicats", "resultats": [records[municipality]]}

        cfg = pipeline.Config(repte="4")
        said, data = [], []

        async def say(sentence):
            said.append(sentence)

        async with httpx.AsyncClient(transport=httpx.MockTransport(llm)) as client:
            agent = await pipeline.open_voice_agent(cfg, client, pipeline.procedure_connection(cfg, "test"), data.append)
            with patch("gencat.waste.lookup", side_effect=publisher):
                await agent.turn("Quin percentatge de recollida selectiva va fer Barcelona el 2024?", say)
                await agent.turn("I a Badalona?", say)
                await agent.turn("Quants punts percentuals de diferència hi ha entre Barcelona i Badalona?", say)

        self.assertIn("A Barcelona, el 2024, un 42,14 %.", said)
        self.assertIn("A Badalona, el 2024, un 33,2 %.", said)
        self.assertIn("El 2024, la diferència entre Barcelona i Badalona és de 8,94 punts percentuals.", said)
        self.assertEqual(len(llm.bodies), 3)
        self.assertEqual(data[-1]["diferencia_punts_percentuals"], "8.94")
        self.assertEqual(data[-1]["font"], "https://analisi.transparenciacatalunya.cat/d/69zu-w48s")
        self.assertEqual([t["function"]["name"] for t in llm.bodies[0]["tools"]], [tool])
