"""Consent and delivery through the voice agent, with HTTP transports replaced."""
import asyncio
from importlib.util import find_spec
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from gencat import telefon_mcp
from gencat.voz import dades, pipeline
from gencat.voz.missatges import BlueBubbles, CallMessages, messages_for_call
from tests.test_voz_agent import FakeLLM, FakeSession, sse


TEST_PHONE = "+12025550123"
PASSWORD = "fixture-password"
BRIDGE = "https://bridge.example.test"


class VoiceMessagesTest(unittest.IsolatedAsyncioTestCase):
    async def test_tsi_says_the_published_channel_before_reading_the_long_step(self):
        from gencat.voz.frases import spoken
        from gencat.voz.modalitats import ProcedureChoice
        from unittest.mock import AsyncMock

        result = {"canals": [{"canal": "presencial"}], "passos": [
            {"n": 1, "tipus": "sollicitar", "titol": "Demanar una reedició", "descripcio": "Ves al teu CAP."},
            {"n": 2, "tipus": "resposta", "titol": "Rebre la targeta", "descripcio": "La rebràs al domicili."}]}
        choice = ProcedureChoice({"id": "8144", "modalitats": [{"n": 2, "titol": "Reedició"}]}, ["passos"])
        async with httpx.AsyncClient() as client:
            agent = await pipeline.open_voice_agent(pipeline.Config(repte="4"), client, None)
            for channels in (result["canals"], [], [{"canal": "desconegut"}]):
                agent.procedure_choice = choice
                agent._consult_procedure = AsyncMock(return_value={**result, "canals": channels})
                say = AsyncMock()
                await agent.turn("La segona", say)
                lines = [call.args[0] for call in say.await_args_list]
                expected = ["Ves al teu CAP.", "La rebràs al domicili."]
                if channels == result["canals"]:
                    expected.insert(0, "Ho pots demanar presencialment.")
                    self.assertIn((expected[0], "ca"), spoken())
                self.assertEqual(lines, ["Un moment.", *expected])  # agent._lead_in
                agent.keep_heard(1)
                self.assertEqual(agent.messages[-1]["content"], expected[0])

    async def test_family_title_steps_wait_for_modality_then_message_consent(self):
        posts, transcript, calls = [], [], []
        llm = FakeLLM([
            sse(calls=[("ver_tramit", {"id": "8624", "camps": ["passos"]})]),
            sse("El primer pas és demanar el títol per primera vegada."),
        ])

        def http(request):
            if request.url.host == "llm":
                return llm(request)
            self.assertEqual((request.method, request.url.path), ("POST", "/api/v1/message/text"))
            posts.append(json.loads(request.content))
            return httpx.Response(200, json={"data": {"guid": "fixture-guid"}})

        async def say(sentence):
            transcript.append(sentence)

        with patch.dict("os.environ", {"MCP_RETRIEVER": "bm25"}), TemporaryDirectory() as directory:
            async with (telefon_mcp.running_server() as base, telefon_mcp.client(base, "veu-renovacio") as session,
                        httpx.AsyncClient(transport=httpx.MockTransport(http)) as client):
                bridge = BlueBubbles(BRIDGE, PASSWORD, Path(directory) / "sends.sqlite3")
                messages = CallMessages(bridge, client, "CAprova-test", TEST_PHONE, demo=True)

                async def open_mcp():
                    return session, await session.list_tools()

                cfg = pipeline.Config(repte="012", llm_url="http://llm/v1")
                agent = await pipeline.open_voice_agent(cfg, client, SimpleNamespace(open=open_mcp), messages=messages)
                for utterance, expected in (
                    ("Vull renovar el títol de família nombrosa. Em pots dir quins passos he de seguir?", "Opció 2"),
                    ("Envia'm els passos", "Opció 2"),
                    ("Sí", "Opció 2"),
                    ("La segona, renovar el títol", "Vols que enviï"),
                    ("Sí", "He enviat el missatge."),
                ):
                    transcript.append(utterance)
                    turn = await agent.turn(utterance, say)
                    calls.extend((entry["name"], entry["args"]) for entry in turn["tool_calls"])
                    self.assertIn(expected, turn["text"])
                    if expected != "He enviat el missatge.":
                        self.assertEqual(posts, [])
        self.assertEqual(calls, [
            ("ver_tramit", {"id": "8624", "camps": ["passos"]}),
            ("ver_tramit", {"id": "8624", "modalitat": 2, "camps": ["passos"], "idioma": "ca"}),
        ])
        self.assertEqual(len(llm.bodies), 1)
        self.assertEqual(len(posts), 1)
        self.assertIn("1. Renova el títol", posts[0]["message"])
        self.assertNotIn("1. Demana el títol", posts[0]["message"])
        self.assertNotIn("El primer pas és demanar el títol per primera vegada.", transcript)

    async def exercise(self, repte, tool, args, result, turns, *, confirmed=True, played=True):
        posts = []
        llm = FakeLLM([sse(calls=[(tool, args)]), sse("Aquí tens el que he trobat.")])

        def http(request):
            if request.url.host == "llm":
                return llm(request)
            self.assertEqual((request.method, request.url.path), ("POST", "/api/v1/message/text"))
            self.assertEqual(request.url.params.get("password"), PASSWORD)
            posts.append(json.loads(request.content))
            if not confirmed:
                raise httpx.ReadTimeout(f"Timed out at {request.url}", request=request)
            return httpx.Response(200, json={"data": {"guid": "fixture-guid"}})

        cfg = pipeline.Config(repte=repte, llm_url="http://llm/v1")
        mcp = None
        if repte == "012":
            session = FakeSession({tool: result})

            async def open_mcp():
                listing = SimpleNamespace(tools=[SimpleNamespace(
                    name=tool, description=tool, inputSchema={"type": "object"}, meta=None, annotations=None)])
                return session, listing

            mcp = SimpleNamespace(open=open_mcp)
        spoken = []

        async def say(sentence):
            spoken.append(sentence)

        async with httpx.AsyncClient(transport=httpx.MockTransport(http)) as client:
            with TemporaryDirectory() as directory:
                bridge = BlueBubbles(BRIDGE, PASSWORD, Path(directory) / "sends.sqlite3")
                messages = CallMessages(bridge, client, "CAprova-test", TEST_PHONE, demo=True)
                messages.played = lambda _: played
                agent = await pipeline.open_voice_agent(cfg, client, mcp, messages=messages)
                with patch("gencat.waste.lookup", return_value=result):
                    for turn in turns:
                        await agent.turn(turn, say)
                artifacts = " ".join((str(spoken), str(llm.bodies), str(agent.messages), str(agent.log)))
                for secret in (TEST_PHONE, PASSWORD, BRIDGE):
                    self.assertNotIn(secret, artifacts)
        return posts, spoken

    async def test_noisy_request_can_only_offer_the_current_result(self):
        from gencat.voz.frases import MISSATGES
        from gencat.voz.missatges import complete_message_request
        for verb, answer in (("Eviam", "No."), ("Evíem", "Sí, justa."), ("Enviem", "Sí, però no me l'enviïs.")):
            request = f"{verb} els resultats i l'enllaç oficial per mitjà."
            self.assertTrue(complete_message_request(request))
            messages = CallMessages(None, None, "demo", TEST_PHONE, demo=True)
            messages.observe(dades.TOOL_NAME, True, json.dumps({
                "resultats": [{"municipi": "Badalona", "any": 2024, "percentatge": "33.2"}], "font": "ARC"}))
            self.assertEqual(await messages.reply(request, "ca"), MISSATGES["ca"]["demo"])
            self.assertEqual(await messages.reply(answer, "ca"), MISSATGES["ca"]["cancelled"])
            self.assertIsNone(await messages.reply("No " + request, "ca"))

    async def test_municipal_result_requires_separate_yes_and_is_sent_once(self):
        posts, spoken = await self.exercise(
            "4", dades.TOOL_NAME, {"municipis": ["Barcelona"], "any": 2024},
            {"resultats": [{"municipi": "Barcelona", "any": "2024", "r_s_r_m_total": "42.14"}]},
            ["Quin percentatge fa Barcelona el 2024?", "Envia'm el resultat per missatge", "No",
             "Envia'm el resultat per missatge", "Sí", "Envia'm el resultat per missatge", "Sí"],
        )
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["chatGuid"], f"any;-;{TEST_PHONE}")
        self.assertEqual(posts[0]["message"], "Recollida selectiva de residus municipals\nBarcelona (2024): 42,14 %\n"
                         "Font: https://analisi.transparenciacatalunya.cat/d/69zu-w48s")
        self.assertEqual(sum("enviat el missatge" in sentence for sentence in spoken), 1)

    def test_steps_include_the_official_channel_when_the_application_step_has_only_a_title(self):
        from gencat.voz.missatges import _procedure_message
        record = {"titol": "TSI", "url_fitxa": "https://web.gencat.cat/tsi",
                  "passos": [{"n": 1, "tipus": "sollicitar", "titol": "Demanar una reedició", "descripcio": ""},
                             {"n": 2, "tipus": "resposta", "titol": "Rebre la targeta"}],
                  "canals": [{"canal": "presencial", "detall": "Ves al teu CAP."}]}
        message = _procedure_message(record, "ca")
        self.assertIn("1. Demanar una reedició. Ves al teu CAP.", message)
        self.assertEqual(message.count("Ves al teu CAP."), 1)

    async def test_012_uses_only_public_step_fields_and_official_link(self):
        posts, _ = await self.exercise(
            "012", "ver_tramit", {"id": "123", "camps": ["passos"]},
            {"titol": "Carnet", "url_fitxa": "https://tramits.gencat.cat/ca/carnet",
             "passos": [{"n": 1, "titol": "Presentar la sol·licitud", "descripcio": "Omple el formulari."}],
             "canals": [{"url": "https://gencat.cat.invalid/carnet"}], "formulari": [{"nom": "Dada privada"}]},
            ["Quins passos he de seguir?", "Envia'm els passos", "Sí"],
        )
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["message"], "Carnet\n1. Presentar la sol·licitud. Omple el formulari.\n"
                         "Fitxa oficial: https://tramits.gencat.cat/ca/carnet")

    async def test_spoken_request_with_two_public_items_and_polite_confirmation(self):
        posts, _ = await self.exercise(
            "012", "ver_tramit", {"id": "123"},
            {"titol": "Carnet", "url_fitxa": "https://tramits.gencat.cat/ca/carnet"},
            ["Quin és el tràmit?", "Enviem els resultats i l’enllaç oficial per missatge. Si us plau.",
             "Sí, si us plau."],
        )
        self.assertEqual(len(posts), 1)

    async def test_steps_request_fetches_all_steps_for_the_selected_modality(self):
        messages = CallMessages(None, None, "test", TEST_PHONE, demo=True)
        messages.observe("ver_tramit", True, json.dumps({"id": "123", "modalitat": {"n": 2},
                         "titol": "Carnet", "url_fitxa": "https://tramits.gencat.cat/ca/carnet"}))
        calls = []
        async def fetch(args):
            calls.append(args)
            return {"titol": "Carnet", "url_fitxa": "https://tramits.gencat.cat/ca/carnet",
                    "passos": [{"n": i, "titol": f"Pas {i}"} for i in range(1, 7)]}
        await messages.reply("Envia'm els passos", "ca", fetch_steps=fetch)
        self.assertEqual(calls, [{"id": "123", "modalitat": 2, "camps": ["passos"], "idioma": "ca"}])
        self.assertIn("6. Pas 6", messages.pending[1])

    async def test_polite_tail_after_interrupted_offer_requires_full_question_again(self):
        messages = CallMessages(None, None, "test", TEST_PHONE, demo=True)
        messages.observe("ver_tramit", True, json.dumps({"titol": "Carnet",
                         "url_fitxa": "https://tramits.gencat.cat/ca/carnet"}))
        question = await messages.reply("Envia'm l'enllaç", "ca")
        messages.played = lambda _: False
        messages.cut_offer()
        self.assertEqual(await messages.reply("Si us plau.", "ca"), question)
        self.assertIsNotNone(messages.pending)
        self.assertNotEqual(await messages.reply("Sí.", "ca"), "He enviat el missatge.")

    async def test_unheard_or_unconfirmed_offer_sends_nothing(self):
        for played, answer in ((False, "Sí"), (True, "Sí, però no me l'enviïs")):
            posts, _ = await self.exercise(
                "012", "ver_tramit", {"id": "123"},
                {"titol": "Carnet", "url_fitxa": "https://tramits.gencat.cat/ca/carnet"},
                ["Quin és el tràmit?", "Envia'm l'enllaç", answer], played=played,
            )
            self.assertEqual(posts, [])

    async def test_timeout_once_and_never_reported_as_sent(self):
        with self.assertLogs("httpx", level="INFO") as logs:
            posts, spoken = await self.exercise(
                "012", "ver_tramit", {"id": "123"},
                {"titol": "Carnet", "url_fitxa": "https://tramits.gencat.cat/ca/carnet"},
                ["Quin és el tràmit?", "Envia'm l'enllaç", "Sí", "Envia'm l'enllaç", "Sí"], confirmed=False,
            )
        self.assertEqual(len(posts), 1)
        self.assertNotIn(PASSWORD, "\n".join(logs.output))
        self.assertTrue(any("confirmar l'enviament" in line for line in spoken))
        self.assertFalse(any("enviat el missatge" in line for line in spoken))


class MessageTransportTest(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(find_spec("pipecat"), "voice extra is required")
    async def test_call_processor_requires_audio_to_finish_before_accepting_consent(self):
        posts = []

        def http(request):
            posts.append(request)
            return httpx.Response(200, json={"data": {"guid": "fixture-guid"}})

        with TemporaryDirectory() as directory:
            async with httpx.AsyncClient(transport=httpx.MockTransport(http)) as client:
                bridge = BlueBubbles(BRIDGE, PASSWORD, Path(directory) / "sends.sqlite3")
                messages = CallMessages(bridge, client, "call", TEST_PHONE)
                proc = pipeline.make_call_processor(pipeline.Config(repte="4"), "call", messages)
                messages.observe("ver_tramit", True, json.dumps({
                    "titol": "Carnet", "url_fitxa": "https://tramits.gencat.cat/ca/carnet"}))
                try:
                    for playback in ("interrupted", "silent", "audible"):
                        question = await messages.reply("Envia'm l'enllaç", "ca")
                        proc.answer_no += 1
                        proc.heard.queued(question, True, proc.answer_no)
                        proc.heard.started()
                        if playback == "interrupted":
                            proc.cut_in()
                        else:
                            proc.heard.finished(playback == "audible")
                        await messages.reply("Sí", "ca")
                        self.assertEqual(len(posts), int(playback == "audible"))
                finally:
                    await proc.http.aclose()

    async def test_signed_twilio_stream_uses_the_callers_number_and_demo_has_its_own(self):
        account = "AC" + "a" * 32
        call_id = "CA" + "b" * 32
        caller = "+12025550124"
        host = "voice.example.test"
        signature = "EMgP8cHuqV5fPmPsG1NHuoHnHF4="  # HMAC-SHA1 for wss://voice.example.test/ws
        calls = []

        def http(request):
            calls.append(request)
            if request.method == "GET":
                self.assertEqual(str(request.url), f"https://api.twilio.com/2010-04-01/Accounts/{account}/Calls/{call_id}.json")
                self.assertIn("authorization", request.headers)
                return httpx.Response(200, json={"account_sid": account, "sid": call_id, "direction": "inbound",
                                                 "status": "in-progress", "from": caller, "to": TEST_PHONE})
            return httpx.Response(200, json={"data": {"guid": "fixture-guid"}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(http)) as client:
            with TemporaryDirectory() as directory:
                bridge = BlueBubbles(BRIDGE, PASSWORD, Path(directory) / "sends.sqlite3", TEST_PHONE)
                for sid, auth, target in ((call_id, "", None), (call_id, signature, caller),
                                          ("CAprova" + "1" * 25, "", TEST_PHONE)):
                    calls.clear()
                    messages = messages_for_call(bridge, client, sid, auth, host, account, "fixture-twilio-token")
                    messages.observe("ver_tramit", True, json.dumps({
                        "titol": "Carnet", "url_fitxa": "https://tramits.gencat.cat/ca/carnet"}))
                    self.assertEqual(len(calls), 0)
                    offer = await messages.reply("Envia'm l'enllaç", "ca")
                    self.assertEqual(len(calls), int(target == caller))
                    if target:
                        self.assertIn("número de prova" if target == TEST_PHONE else "número d'aquesta trucada", offer)
                        await messages.reply("Sí", "ca")
                        self.assertEqual(json.loads(calls[-1].content)["chatGuid"], f"any;-;{target}")
                    else:
                        self.assertIn("no puc enviar", offer)

    async def test_probe_is_only_a_get_and_password_is_filtered_from_http_logs(self):
        def http(request):
            self.assertEqual((request.method, request.url.path), ("GET", "/api/v1/ping"))
            self.assertEqual(request.url.params["password"], PASSWORD)
            return httpx.Response(200, json={"status": 200, "data": "pong"})

        with TemporaryDirectory() as directory:
            ledger = Path(directory) / "sends.sqlite3"
            async with httpx.AsyncClient(transport=httpx.MockTransport(http)) as client:
                bridge = BlueBubbles(BRIDGE, PASSWORD, ledger)
                with self.assertNoLogs("httpx", level="INFO"):
                    self.assertTrue(await bridge.probe(client))
                self.assertFalse(ledger.exists())

    async def test_probe_rejects_non_pong_responses(self):
        responses = (
            httpx.Response(401, json={"status": 401, "message": "Unauthorized"}),
            httpx.Response(200, text="<html>Proxy login</html>"),
            httpx.Response(200, json={"status": 401, "data": "pong"}),
            httpx.Response(200, json={"status": 200, "data": {}}),
        )
        with TemporaryDirectory() as directory:
            bridge = BlueBubbles(BRIDGE, PASSWORD, Path(directory) / "sends.sqlite3")
            for response in responses:
                with self.subTest(status=response.status_code, content_type=response.headers["content-type"]):
                    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as client:
                        self.assertFalse(await bridge.probe(client))

    async def test_duplicate_is_suppressed_across_concurrent_bridge_instances(self):
        posts = []

        def http(request):
            posts.append(request)
            return httpx.Response(200, json={"message": "Accepted without confirming a guid"})

        with TemporaryDirectory() as directory:
            ledger = Path(directory) / "sends.sqlite3"
            async with httpx.AsyncClient(transport=httpx.MockTransport(http)) as client:
                first, second = [BlueBubbles(BRIDGE, PASSWORD, ledger) for _ in range(2)]
                outcomes = await asyncio.gather(*(bridge.send(client, "call", TEST_PHONE, "Public result")
                                                  for bridge in (first, second)))
                self.assertCountEqual(outcomes, ["unconfirmed", "duplicate"])
                self.assertEqual(len(posts), 1)

    async def test_link_after_false_start_still_needs_separate_consent(self):
        from unittest.mock import AsyncMock
        from gencat.voz.missatges import complete_message_request
        for request in ["Tampoc sí. Em pots enviar el link?", "Em pots enviar l'enllaç?", "¿Me puedes enviar el link?",
                        "Pots enviar el link?", "Pots enviar-me l'enllaç?"]:
            bridge = AsyncMock()
            bridge.send.return_value = "sent"
            messages = CallMessages(bridge, None, "test", TEST_PHONE, demo=True)
            messages.observe("ver_tramit", True, json.dumps({"titol": "Títol", "url_fitxa": "https://web.gencat.cat/titol"}))
            self.assertTrue(complete_message_request(request))
            self.assertIn("número de prova", await messages.reply(request, "ca"))
            bridge.send.assert_not_awaited()
            await messages.reply("Sí.", "ca")
            bridge.send.assert_awaited_once()
        self.assertFalse(complete_message_request("No em pots enviar el link."))
