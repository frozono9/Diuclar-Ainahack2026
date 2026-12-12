"""Regression cases from the 012 mobile calls. No private audio or external services."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from gencat.voz.agent import FILLER, VoiceAgent
from tests.test_voz_agent import FakeLLM, FakeSession, TOOLS, run, sse


def search(q):
    return sse(calls=[("buscar_tramit", {"q": q})])


class DialogueTests(unittest.TestCase):
    def test_change_of_topic_after_failed_search(self):
        agent, said, _, session = run(
            [search("renovar permís blau"), sse("Potser és un tràmit de l'Estat?")] * 3,
            ["Vull renovar el permís blau.", "No és un tràmit de l'Estat.", "En quin tràmit em pots ajudar?"],
            results={"buscar_tramit": {"resultats": []}})
        self.assertEqual(len(session.calls), 1)
        self.assertFalse(any("Estat" in text for text in said))
        self.assertIn("cita", agent.log[-1]["text"])
        self.assertEqual(said.count(FILLER["ca"]), 1)  # once, before «no el trobo» (agent._lead_in)

    def test_stale_query_never_reaches_mcp_twice(self):
        agent, _, _, session = run([search("permís blau"), search("Permís blau.")],
                                   ["Busco el permís blau.", "Segur que ho has entès?"],
                                   results={"buscar_tramit": {"resultats": []}})
        self.assertEqual(len(session.calls), 1)
        self.assertNotEqual(agent.log[0]["text"], agent.log[1]["text"])
        self.assertTrue(agent.log[-1]["recovery"])

    def test_uncertain_transit_pass_is_confirmed_before_routing(self):
        agent, said, _, session = run([sse("No ho sé.")] * 4,
                                      ["Vinc a renovar la meva tejoba.", "Que la tinc caducada.", "Sí.",
                                       "En quin tràmit em pots ajudar?"])
        self.assertIn("T-jove", said[0])
        self.assertIn("?", said[0])
        self.assertIn("T-mobilitat", agent.log[2]["text"])
        self.assertIn("cita", agent.log[-1]["text"])
        self.assertEqual(session.calls, [])

    def test_reduced_vowels_in_phone_audio_still_require_confirmation(self):
        agent, said, _, _ = run([sse("No ho sé.")], "Vull renovar la meva tajova, que la tinc caducada.")
        self.assertIn("T-jove", said[0])
        self.assertNotIn("transport", agent.log[0])

    def test_audio_check_and_asr_loop_never_call_the_model(self):
        agent, _, llm, _ = run([sse("No ho sé.")] * 2, ["M'escoltes bé o no?", "De felicitat, " * 5])
        self.assertIn("sento", agent.log[0]["text"])
        self.assertTrue(agent.log[1]["recovery"])
        self.assertFalse(llm.bodies)

    def test_fast_tools_do_not_fill_the_silence(self):
        _, said, _, _ = run([search("ajut"), sse("Quin ajut?")], "Busco un ajut.")
        self.assertEqual(said, ["Quin ajut?"])

    def test_slow_filler_once_across_turns(self):
        class Slow(FakeSession):
            async def call_tool(self, name, args):
                await asyncio.sleep(.035)
                return await super().call_tool(name, args)

        async def go():
            llm = FakeLLM([search("beca"), sse("És una beca."), search("carnet"), sse("És un carnet.")])
            async with httpx.AsyncClient(transport=httpx.MockTransport(llm)) as client:
                agent = VoiceAgent(client, "http://llm", "m", Slow({}), SimpleNamespace(tools=TOOLS))
                said = []

                async def say(line):
                    said.append(line)
                for text in ("Vull una beca.", "I un carnet?"):
                    await agent.turn(text, say)
                return said
        with patch("gencat.voz.agent.FILLER_DELAY", .01, create=True):
            self.assertEqual(asyncio.run(go()), [FILLER["ca"], "És una beca.", "És un carnet."])

    def test_return_to_help_drops_stale_queries_but_keeps_trace(self):
        agent, _, llm, session = run([search("permís blau"), search("targeta sanitària")],
                                    ["Busco el permís blau.", "En què em pots ajudar?", "Vull la targeta sanitària."],
                                    results={"buscar_tramit": {"resultats": []}})
        self.assertEqual(len(session.calls), 2)
        self.assertNotIn("permís blau", str(llm.bodies[-1]["messages"]))
        self.assertIn("permís blau", str(agent.messages))

    def test_repeated_reply_is_dropped_unless_asked_for(self):
        answer = "Pots anar al CAP."
        for question, repeat in [("Pots repetir-ho?", True), ("M'has sentit?", False)]:
            _, said, _, _ = run([sse(answer), sse(answer)], ["On puc anar?", question])
            self.assertEqual(said.count(answer), 2 if repeat else 1)

    def test_transport_link_has_separate_consent_and_no_model_url(self):
        from unittest.mock import AsyncMock
        from gencat.voz.missatges import CallMessages

        async def go():
            bridge = AsyncMock()
            bridge.send.return_value = "sent"
            async with httpx.AsyncClient(transport=httpx.MockTransport(FakeLLM([]))) as client:
                messages = CallMessages(bridge, client, "test", "fixture", demo=True)
                agent = VoiceAgent(client, "http://llm", "m", FakeSession({}), SimpleNamespace(tools=TOOLS),
                                   messages=messages)
                say = AsyncMock()
                for text in ("Vull renovar la meva tejoba.", "Sí.", "Com la renovo?", "Envia'm l'enllaç."):
                    await agent.turn(text, say)
                    bridge.send.assert_not_awaited()
                await agent.turn("Sí.", say)
                bridge.send.assert_awaited_once()
                self.assertIn("https://www.atm.cat/", bridge.send.await_args.args[3])
        asyncio.run(go())


class MobileCallTests(unittest.TestCase):
    options = [
        {"n": 1, "titol": "Demanar el títol per primera vegada"},
        {"n": 2, "titol": "Renovar el títol (per caducitat o per canvis en la unitat familiar)"},
        {"n": 3, "titol": "Demanar un certificat del títol (de vigència, històric o transitori)"},
    ]
    title = "Títol de família nombrosa"
    record = {"id": "8624", "titol": title, "modalitats": options}

    def test_select_by_meaning_or_repeated_number(self):
        from gencat.voz.modalitats import ProcedureChoice
        choice = ProcedureChoice(self.record, None)
        for text, expected in [
            ("Necessito demanar-lo per primera vegada.", 1), ("Opció u, opció u, opció u, opció u.", 1),
            ("La primera opció, si us plau", 1), ("La segona, renovar el títol", 2),
            ("El vull renovar", 2), ("La u.", 1), ("Un certificat", 3),
            ("Opció u, opció dos", None), ("La primera, renovar el títol", None),
            ("No és per primera vegada", None), ("Sí", None), ("Clar.", None),
            ("La segona o la tercera?", None), ("Renovar o demanar un certificat", None),
            ("La quarta, renovar-lo", None), ("La u, renovar-lo", None), ("Dos, primera vegada", None),
            ("Vull renovar el carnet de conduir", None), ("Un certificat de defunció", None),
            ("La primera vegada", 1), ("Por primera vez", 1),
        ]:
            with self.subTest(text=text):
                self.assertEqual(choice.select(text), expected)
        self.assertNotIn("caducitat", choice.question("ca"))

    def test_exact_application_title_avoids_search_distractor(self):
        results = {"buscar_tramit": {"resultats": [{"id": "8624", "titol": self.title},
                   {"id": "8627", "titol": "Títol de família monoparental"}]}, "ver_tramit": self.record}
        agent, said, _, _ = run([search(self.title), *[sse("Nombrosa o monoparental?")] * 3],
                                ["Necessito demanar el títol de família nombrosa.", "Aquest aquest aquest.", "Clar."],
                                results=results)
        self.assertIn("Opció 1", said[0])
        self.assertNotIn("monoparental", " ".join(said))
        self.assertEqual(len(set(said)), 3)
        self.assertEqual([t.get("recovery") for t in agent.log[1:]], ["errors_reconeixement"] * 2)

    def test_stream_loop_does_not_reach_audio_or_history(self):
        answer = "Pots fer-ho en qualsevol moment. Aquest tràmit és gratuït."
        agent, said, _, _ = run([sse(calls=[("ver_tramit", {"id": "8624"})]),
                                 sse((answer + " ") * 20)], "Quin termini té?")
        self.assertEqual(" ".join(said), answer)
        self.assertEqual(agent.messages[-1]["content"], answer)
        self.assertEqual(agent.log[0]["text"], answer)
        self.assertTrue(agent.log[0]["repeated"])

    def test_bound_long_lists(self):
        _, said, _, _ = run([sse("Necessito aquestes dades:\n" + "\n".join(
            f"- {field}" for field in ("Nom", "Cognoms", "Domicili", "Municipi", "Comarca", "Telèfon", "Correu")))],
            "Com ho demano?")
        self.assertLessEqual(len(said), 4)

    def test_channels_come_from_the_selected_procedure(self):
        agent, said, _, _ = run([sse(calls=[("ver_tramit", {"id": "8624", "modalitat": 1, "camps": ["canals"]})]),
                                 sse("Aquest tràmit és gratuït.")], "De on es gestiona tot això?",
                                results={"ver_tramit": {"canals": [{"canal": "internet"}, {"canal": "presencial"}]}})
        self.assertIn("internet", said[0])
        self.assertIn("presencial", said[0])
        self.assertEqual(agent.log[0]["rounds"], 1)

    def test_noise_is_only_a_suggestion_in_transport_context(self):
        for text in ["Necessito renovar la teixuga.", "No, vull renovar la t-xova."]:
            agent, said, _, _ = run([sse("No ho sé.")], text)
            self.assertIn("T-jove", said[0])
            self.assertNotIn("transport", agent.log[0])
        _, said, _, _ = run([sse("On l'has vista?")], "He vist una teixuga.")
        self.assertNotIn("T-jove", said[0])

    def test_followups_keep_the_choice_without_collecting_personal_details(self):
        from unittest.mock import AsyncMock
        from gencat.voz.missatges import CallMessages

        class Catalogue(FakeSession):
            async def call_tool(session, name, args):
                if args.get("modalitat") == 1:
                    session.results[name] = {"id": "8624", "titol": self.title, "modalitat": self.options[0],
                                             "url_fitxa": "https://web.gencat.cat/titol",
                                             "canals": [{"canal": "internet"}, {"canal": "presencial"}]}
                return await super().call_tool(name, args)

        async def go():
            llm = FakeLLM([sse(calls=[("ver_tramit", {"id": "8624", "camps": ["formulari", "passos"]})])]
                          + [sse("Necessito el DNI.")] * 8)
            bridge, say = AsyncMock(), AsyncMock()
            bridge.send.return_value = "sent"
            async with httpx.AsyncClient(transport=httpx.MockTransport(llm)) as client:
                agent = VoiceAgent(client, "http://llm", "m", Catalogue({"ver_tramit": self.record}),
                                   SimpleNamespace(tools=TOOLS), messages=CallMessages(bridge, client, "t", "fixture"))
                for text in ("Vull demanar el títol de família nombrosa.", "Necessito demanar-lo per primera vegada.",
                             "Clar.", "Opció u, opció u.", "La u.", "Tampoc sí. Em pots enviar el link?",
                             "De on es gestiona tot això?", "Em pots enviar el link?", "Ara vull una altra cosa.",
                             "Em pots enviar el link?"):
                    await agent.turn(text, say)
                replies = [turn["text"] for turn in agent.log]
                self.assertNotIn("DNI", " ".join(replies[:8]))
                self.assertIn("internet", replies[1])
                for i in (5, 7):
                    self.assertIn("Vols que", replies[i])
                self.assertIn("presencial", replies[6])
                self.assertIn("no tinc", replies[9])
                bridge.send.assert_awaited_once()  # «Clar.» to the consent question asked with the channels

        asyncio.run(go())
