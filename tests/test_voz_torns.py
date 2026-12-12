"""CallProcessor turn merging: "Bon dia." + pause + the request become one turn (prova, 27/11)."""
import asyncio
import unittest

from gencat.voz.agent import FILLER


class FakeAgent:
    def __init__(self):
        self.messages, self.citizen_texts, self.log, self.calls = [{"role": "system"}], [], [], []
        self.derivat = False
        self.release = asyncio.Event()

    async def turn(self, text, say, idioma="ca"):
        self.calls.append(text)
        self.messages.append({"role": "user", "content": text})
        self.citizen_texts.append(text)
        await say(FILLER["ca"])
        await self.release.wait()  # the model is still thinking
        await say(f"Resposta a: {text}")
        self.messages.append({"role": "assistant", "content": f"Resposta a: {text}"})
        self.log.append({"text": text})
        return {"text": f"Resposta a: {text}", "tool_calls": []}


def processor(cfg=None):
    import gencat.voz.pipeline as p
    proc = p.make_call_processor(cfg or p.Config(), "test")
    proc.agent = FakeAgent()
    said = []

    async def push_frame(frame, direction=None):
        said.append(getattr(frame, "text", None))

    async def cancel_task(task, timeout=1.0):
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    proc.push_frame = push_frame
    proc.create_task = lambda coro, name=None: asyncio.ensure_future(coro)
    proc.cancel_task = cancel_task
    return proc, said


class TurnMergeTests(unittest.TestCase):
    def test_interrupted_menu_accepts_a_paraphrase_but_drops_playback(self):
        from gencat.voz.modalitats import ProcedureChoice

        async def go():
            proc, _ = processor()
            proc.agent.release.set()
            choice = ProcedureChoice({"modalitats": [{"n": 1, "titol": "Demanar el títol per primera vegada"},
                                                      {"n": 2, "titol": "Renovar el títol"}]}, None)
            proc.agent.procedure_choice = choice
            proc.bot_speaking = True
            proc.heard.queued(choice.question("ca"), True, 1)
            proc.heard.started()
            await proc.start_turn("Opció 1, Demanar el títol per primera vegada.")
            self.assertIsNone(proc.current)
            text = "Necessito demanar-lo per primera vegada."
            await proc.start_turn(text)
            self.assertIsNotNone(proc.current)
            await proc.current
            self.assertEqual(proc.agent.calls, [text])
            await proc.http.aclose()
        asyncio.run(go())

    def test_opening_greeting_then_municipal_question_keeps_the_year_context(self):
        from gencat.voz.pipeline import Config

        async def go():
            proc, said = processor(Config(repte="012", municipal_queries=True))
            procedures = proc.agent
            municipal = FakeAgent()
            municipal.release.set()
            procedures.release.set()

            async def select(connection):
                self.assertIsNone(connection)
                return municipal

            proc.open_agent = select
            for line in ("Hola, bon dia. Em sents?", "Quina recollida selectiva va fer Barcelona el 2024?",
                         "I a Badalona?"):
                await proc.start_turn(line)
                await proc.current
            self.assertFalse(procedures.calls)
            self.assertEqual(len(municipal.calls), 2)
            self.assertEqual(municipal.calls[-1], "I a Badalona?")
            await proc.http.aclose()
        asyncio.run(go())

    def test_pause_after_greeting_is_merged(self):
        async def go():
            proc, said = processor()
            await proc.start_turn("Bon dia.")
            await asyncio.sleep(0.05)  # the filler is out, the answer is not
            await proc.start_turn("Vull demanar el títol de família nombrosa.")
            await asyncio.sleep(0.05)
            proc.agent.release.set()
            await proc.current
            return proc
        proc = asyncio.run(go())
        self.assertEqual(proc.agent.calls[-1], "Bon dia. Vull demanar el títol de família nombrosa.")
        self.assertEqual([m["content"] for m in proc.agent.messages if m["role"] == "user"],
                         ["Bon dia. Vull demanar el títol de família nombrosa."])  # the first attempt left no trace
        self.assertTrue(any("fusio" in e for e in proc.events))

    def test_after_a_real_answer_turns_stay_separate(self):
        async def go():
            proc, said = processor()
            proc.agent.release.set()
            await proc.start_turn("Vull el títol.")
            await proc.current
            await proc.start_turn("La primera opció.")
            await proc.current
            return proc
        proc = asyncio.run(go())
        self.assertEqual(proc.agent.calls, ["Vull el títol.", "La primera opció."])
        self.assertFalse(any("fusio" in e for e in proc.events))


if __name__ == "__main__":
    unittest.main()
