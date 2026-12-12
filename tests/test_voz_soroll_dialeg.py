"""The dialogue in a noisy room: stray fragments, doubtful transcripts, no nagging and no poisoned history
(docs/voz.md, «Ruido en el diálogo»). Scripted model and fake MCP, as in test_voz_agent; no audio, no network."""
import asyncio
import unittest
from unittest.mock import patch

from gencat.voz.dialogue import Repairs, misheard, request_like, stray
from gencat.voz.frases import LISTENING, NOISY, NOT_UNDERSTOOD
from tests.test_voz_agent import run, sse
from tests.test_voz_torns import FakeAgent, processor


def search(q):
    return sse(calls=[("buscar_tramit", {"q": q})])


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class RepairTests(unittest.TestCase):
    def test_never_the_same_line_twice_then_silence(self):
        clock = Clock()
        repairs = Repairs(clock)
        said = []
        for _ in range(4):
            clock.now += 5
            said.append(repairs.next("ca"))
        self.assertEqual(said, [NOT_UNDERSTOOD["ca"], NOISY["ca"], None, None])

    def test_lines_closer_than_the_gap_are_dropped(self):
        clock = Clock()
        repairs = Repairs(clock)
        self.assertEqual(repairs.next("es"), NOT_UNDERSTOOD["es"])
        clock.now += 1
        self.assertIsNone(repairs.next("es"))

    def test_understood_turn_or_a_quiet_spell_starts_again(self):
        clock = Clock()
        repairs = Repairs(clock)
        repairs.next("ca"), repairs.next("ca")
        clock.now += 5
        repairs.understood()
        self.assertEqual(repairs.next("ca"), NOT_UNDERSTOOD["ca"])
        clock.now += 5
        repairs.next("ca")
        clock.now += Repairs.QUIET_S
        self.assertEqual(repairs.next("ca"), NOT_UNDERSTOOD["ca"])

    def test_a_first_line_that_was_just_said_becomes_the_hint(self):
        clock = Clock()
        repairs = Repairs(clock)
        self.assertEqual(repairs.next("ca", LISTENING), LISTENING["ca"])
        repairs.count = 0  # e.g. a new streak while the last line is still LISTENING
        clock.now += 5
        self.assertEqual(repairs.next("ca", LISTENING), NOISY["ca"])


class TextTests(unittest.TestCase):
    def test_room_fragments_and_requests(self):
        for text in ("Ah.", "I luego...", "Bueno.", "Mmm, eh...", "Gràcies per veure el vídeo.", ""):
            with self.subTest(text=text):
                self.assertTrue(stray(text))
        for text in ("Sí.", "No.", "La segona.", "Hola.", "Vull una cita.", "I a Badalona?", "2"):
            with self.subTest(text=text):
                self.assertIsNone(stray(text))
        self.assertFalse(request_like("Sí, pues Rubén Solante va a la sotxa."))
        self.assertFalse(request_like("Fut una miriarda, que suposa que tenies que fer per a votar."))
        self.assertTrue(request_like("Vull donar-me l'alta d'autònom."))
        self.assertTrue(request_like("Què he de fer?"))

    def test_known_mishearings(self):
        self.assertEqual(misheard("Bull parlar amb una persona."), "vull parlar amb una persona.")
        self.assertIn("recollida selectiva", misheard("Quin percentatge de recollides electiva va fer Barcelona?"))
        self.assertEqual(misheard("Envia'm els passos per missatges."), "Envia'm els passos per missatge.")
        self.assertEqual(misheard("Envíame los pasos por mensajes."), "Envíame los pasos por mensaje.")
        self.assertEqual(misheard("Sí, sí."), "Sí.")
        self.assertEqual(misheard("Sí, si us plau."), "Sí, si us plau.")


class AgentNoiseTests(unittest.TestCase):
    def test_chatter_searched_as_a_name_is_noise_and_leaves_no_history(self):
        with patch.object(Repairs, "GAP_S", 0):
            agent, said, llm, session = run(
                [search("Rubén Solante va a la sotxa"), search("Ideal prems"), sse("Et puc ajudar amb el títol.")],
                ["Sí, pues Rubén Solante va a la sotxa.", "Ideal prems, oi?", "Vull el títol de família nombrosa."],
                results={"buscar_tramit": {"resultats": []}})
        self.assertEqual([t.get("soroll") for t in agent.log[:2]], ["cerca_buida"] * 2)
        self.assertNotIn("recovery", agent.log[0])  # noise is no failure towards the operator
        self.assertEqual(said[:2], [NOT_UNDERSTOOD["ca"], NOISY["ca"]])
        last = llm.bodies[-1]["messages"]  # the clear request's model call
        self.assertEqual([m["content"] for m in last if m["role"] == "user"], ["Vull el títol de família nombrosa."])
        self.assertFalse(any("Solante" in str(m) for m in last))
        self.assertIn("Solante", str(agent.messages))  # still in the call's record

    def test_a_failed_search_for_a_real_request_keeps_the_dead_end_repair_but_not_in_context(self):
        agent, said, llm, _ = run([search("permís blau"), sse("Ho miro de seguida.")],
                                  ["Vull renovar el permís blau.", "Vull renovar el carnet."],
                                  results={"buscar_tramit": {"resultats": []}})
        self.assertIn("Vols que et passi amb una persona", said[1])  # after «Ho miro.»
        self.assertEqual(agent.log[0]["recovery"], "errors_reconeixement")
        self.assertNotIn("permís blau", str(llm.bodies[-1]["messages"]))

    def test_the_models_own_not_understood_is_replaced_and_rate_limited(self):
        line = "Ho sento, no entenc. Si us plau, expliqueu-me què necessita."
        with patch.object(Repairs, "GAP_S", 0):
            agent, said, llm, _ = run([sse(line)] * 3 + [sse("Et puc ajudar amb la targeta.")],
                                      ["Igual si caigui a la Xocho.", "Ideal prems.", "Bueno, si.",
                                       "Vull la targeta sanitària."])
        self.assertNotIn(line, said)
        self.assertEqual(said, [NOT_UNDERSTOOD["ca"], NOISY["ca"], "Et puc ajudar amb la targeta."])
        self.assertEqual([t.get("soroll") for t in agent.log], ["no_entes"] * 3 + [None])
        self.assertEqual([m["content"] for m in llm.bodies[-1]["messages"] if m["role"] == "user"],
                         ["Vull la targeta sanitària."])


    def test_a_copied_answer_is_asked_again_without_the_turn_it_copies(self):
        stuck = "No trobo cap tràmit sobre com anar a classe."
        agent, said, llm, _ = run([sse(stuck), sse(stuck), sse("Et puc explicar el títol de família nombrosa.")],
                                  ["Vaig a ir a classe. Bueno.", "Vull el títol de família nombrosa."])
        self.assertEqual(said, [stuck, "Et puc explicar el títol de família nombrosa."])
        self.assertNotIn("classe", str(llm.bodies[-1]["messages"]))
        self.assertIn("copia", str(agent.log[-1]["verificador"]))

    def test_a_new_request_leaves_a_menu_it_does_not_answer(self):
        from types import SimpleNamespace
        from gencat.voz.modalitats import ProcedureChoice
        menu = ProcedureChoice({"modalitats": [{"n": 1, "titol": "Inscriure's al registre"},
                                               {"n": 2, "titol": "Sol·licitar serveis"}]}, None)
        agent, said, llm, _ = run([sse("Et busco l'alta d'autònom.")], [])
        agent.procedure_choice = menu

        async def go():
            out = []

            async def say(line):
                out.append(line)
            import httpx
            from tests.test_voz_agent import FakeLLM
            fake = FakeLLM([sse("Et busco l'alta d'autònom.")])
            agent.client = httpx.AsyncClient(transport=httpx.MockTransport(fake))
            await agent.turn("Vull donar-me l'alta d'autònom.", say)
            await agent.client.aclose()
            return out
        self.assertEqual(asyncio.run(go()), ["Et busco l'alta d'autònom."])
        self.assertIsNone(agent.procedure_choice)


class CallNoiseTests(unittest.TestCase):
    def call(self, lines, *, before=None):
        async def go():
            proc, said = processor()
            proc.agent.release.set()
            requested = []
            with patch("gencat.voz.consola.HUB.request", lambda *a: requested.append(a) or True), \
                 patch("gencat.voz.pipeline.GREETING_WAIT_S", 0):
                if before:
                    before(proc)
                for line in lines:
                    if isinstance(line, dict):
                        proc.on_asr(line)
                        continue
                    proc.repairs.at = None if proc.repairs.at is None else proc.repairs.at - 10  # turns 10 s apart
                    if line is None:
                        await proc.unrecognized_turn()
                        continue
                    await proc.start_turn(line)
                    await proc.current
            await proc.http.aclose()
            return proc, said, requested
        return asyncio.run(go())

    def test_fillers_and_hallucinations_never_reach_the_agent_or_the_operator(self):
        proc, said, requested = self.call(["Ah.", "I luego...", "Gràcies per veure el vídeo.", "Bueno.", None, None,
                                           None, "Vull el títol de família nombrosa."])
        self.assertEqual(proc.agent.calls, ["Vull el títol de família nombrosa."])
        self.assertFalse(requested)
        spoken = [s for s in said if s]
        self.assertEqual(len([s for s in spoken if "Resposta" not in s and s != "Ho miro."]), 2)  # two repairs, no more

    def test_a_bare_greeting_mid_call_is_answered_once(self):
        proc, said, _ = self.call(["Vull el títol.", "Hola.", "Hola.", "Hola."])
        self.assertEqual(proc.agent.calls, ["Vull el títol."])
        spoken = [s for s in said if s and "Resposta" not in s and s != "Ho miro."]
        self.assertEqual(len(spoken), 2)
        self.assertNotEqual(spoken[0], spoken[1])

    def test_a_short_doubtful_transcript_is_not_acted_on(self):
        proc, said, _ = self.call([{"text": "Generador filètric.", "verdict": "dubtos"}, "Generador filètric.",
                                   {"text": "Vull la targeta sanitària", "verdict": "dubtos"},
                                   "Vull la targeta sanitària."])
        self.assertEqual(proc.agent.calls, ["Vull la targeta sanitària."])  # a longer one goes on
        self.assertTrue(any("asr_dubtos" in e for e in proc.events))
        self.assertTrue(any(e.get("ignorat", {}).get("motiu") == "dubtos" for e in proc.events))

    def test_quoted_transcripts_are_doubtful(self):
        proc, _, _ = self.call(["“Generador filètric”."])
        self.assertEqual(proc.agent.calls, [])

    def test_a_doubtful_menu_choice_still_selects(self):
        from gencat.voz.modalitats import ProcedureChoice

        def menu(proc):
            proc.agent.procedure_choice = ProcedureChoice({"modalitats": [{"n": 1, "titol": "Sol·licitar la targeta"},
                                                                          {"n": 2, "titol": "Reedició"}]}, None)
        proc, _, _ = self.call([{"text": "La segona.", "verdict": "dubtos"}, "La segona."], before=menu)
        self.assertEqual(proc.agent.calls, ["La segona."])

    def test_misheard_request_for_a_person(self):
        _, said, requested = self.call(["Bull parlar amb una persona."])
        self.assertEqual(requested[0][1], "peticio_usuari")

    def test_noise_turns_from_the_agent_do_not_count_as_failures(self):
        class Noisy(FakeAgent):
            async def turn(self, text, say, idioma="ca"):
                self.calls.append(text)
                return {"text": "", "tool_calls": [], "soroll": "cerca_buida"}

        def noisy(proc):
            proc.agent = Noisy()
        _, _, requested = self.call(["Igual si caigui a la Xocho.", "Ideal prems, oi?", "Sí, pues Rubén."],
                                    before=noisy)
        self.assertFalse(requested)

    def test_a_spanish_opening_is_answered_in_spanish(self):
        proc, _, _ = self.call(["Hola, buenos días. He perdido la tarjeta sanitaria, ¿qué tengo que hacer?"])
        self.assertEqual(proc.idioma.actual, "es")
        proc, _, _ = self.call(["Hola, buenos días."])  # a greeting alone does not decide
        self.assertEqual(proc.idioma.actual, "ca")


if __name__ == "__main__":
    unittest.main()
