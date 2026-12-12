"""VoiceAgent against a scripted OpenAI-style stream and a fake MCP session: no GPU, no network."""
import asyncio
import json
import unittest
from types import SimpleNamespace

import httpx
from mcp.types import CallToolResult, TextContent, Tool

from gencat.voz.agent import VoiceAgent

TOOLS = [Tool(name=n, description=n, inputSchema={"type": "object", "properties": {}})
         for n in ("buscar_tramit", "ver_tramit", "presentar_sollicitud", "derivar_a_huma")]


def sse(content=None, calls=None):
    """One streamed completion: content in small pieces (as vLLM sends it), then tool calls."""
    lines = []
    for i in range(0, len(content or ""), 7):
        lines.append({"choices": [{"delta": {"content": content[i:i + 7]}}]})
    for i, (name, args) in enumerate(calls or []):
        lines.append({"choices": [{"delta": {"tool_calls": [{"index": i, "id": f"c{i}", "function": {
            "name": name, "arguments": json.dumps(args)}}]}}]})
    lines.append({"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5}})
    return "".join(f"data: {json.dumps(x)}\n\n" for x in lines) + "data: [DONE]\n\n"


class FakeLLM:
    def __init__(self, replies):
        self.replies, self.bodies = list(replies), []

    def __call__(self, request):
        self.bodies.append(json.loads(request.content))
        return httpx.Response(200, text=self.replies.pop(0), headers={"content-type": "text/event-stream"})


class FakeSession:
    def __init__(self, results):
        self.results, self.calls = results, []

    async def call_tool(self, name, args):
        self.calls.append((name, args))
        return CallToolResult(content=[TextContent(type="text", text="ok")], structuredContent=self.results.get(name, {}))


def run(replies, citizen, results=None, mode="verificador", turns=1, defer_handoff=False):
    llm, session = FakeLLM(replies), FakeSession(results or {})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(llm)) as client:
            agent = VoiceAgent(client, "http://llm/v1", "m", session, SimpleNamespace(tools=TOOLS), mode=mode)
            agent.defer_handoff = defer_handoff
            said = []

            async def say(s):
                said.append(s)
            for c in (citizen if isinstance(citizen, list) else [citizen]):
                await agent.turn(c, say)
            return agent, said
    agent, said = asyncio.run(go())
    return agent, said, llm, session


class VoiceAgentTest(unittest.TestCase):
    def test_tool_result_does_not_restart_the_greeting(self):
        replies = [sse(calls=[("buscar_tramit", {"q": "targeta"})]),
                   sse("Hola, Altres. Com et puc ajudar?"), sse("Quina targeta et falta?")]
        agent, said, llm, session = run(replies, "Vull fer una targeta.")
        self.assertEqual(said, ["Quina targeta et falta?"])
        self.assertEqual(len(session.calls), 1)
        self.assertNotIn("Altres", str(agent.messages))

    def test_missing_bridge_reports_unavailable_without_asking_the_model(self):
        from gencat.voz.frases import MISSATGES

        _, said, llm, _ = run([], "Envia'm el resultat per missatge.")
        self.assertEqual(said, [MISSATGES["ca"]["unavailable"]])
        self.assertFalse(llm.bodies)

    def test_hosted_llm_credentials_only_apply_to_completion_request(self):
        from gencat.voz.agent import stream_sentences

        seen = []
        def handler(request):
            seen.append(request.headers.get("Authorization"))
            return httpx.Response(200, text=sse("Hola."))

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                async for _ in stream_sentences(client, "https://llm.test/v1", {}, api_key="unit-test"):
                    pass
                await client.get("https://source.test/rows")
        asyncio.run(go())
        self.assertEqual(seen, ["Bearer unit-test", None])

    def test_operator_disconnect_can_resume_after_an_interrupted_tool_call(self):
        async def go():
            querying = asyncio.Event()

            class InterruptedSession:
                async def call_tool(self, name, args):
                    querying.set()
                    await asyncio.Future()

            llm = FakeLLM([sse(calls=[("buscar_tramit", {"consulta": "beca"})]), sse("Tornem-ho a provar.")])
            async with httpx.AsyncClient(transport=httpx.MockTransport(llm)) as client:
                agent = VoiceAgent(client, "http://llm/v1", "m", InterruptedSession(), SimpleNamespace(tools=TOOLS))

                async def say(_):
                    pass

                task = asyncio.create_task(agent.turn("Vull una beca", say))
                await querying.wait()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                agent.finish_interrupted_tools()
                await agent.turn("Segueixes aquí?", say)
                self.assertEqual(llm.bodies[-1]["messages"][-2]["tool_call_id"], "c0")
                self.assertIn("Resultat no confirmat", llm.bodies[-1]["messages"][-2]["content"])
        asyncio.run(go())

    def test_phone_defers_the_derivation_until_a_person_accepts(self):
        args = {"motiu": "fora_abast", "resum": "Consulta sobre una beca comarcal."}
        agent, said, llm, session = run([sse(calls=[("derivar_a_huma", args)])], "I la beca de menjador?",
                                       defer_handoff=True)
        self.assertEqual(agent.log[0]["traspas"], args)
        self.assertEqual(session.calls, [])
        self.assertEqual(len(llm.bodies), 1)
        self.assertEqual(said, [])

    def test_streams_sentences_in_order(self):
        _, said, _, _ = run([sse("Hola. Et puc ajudar amb això? Digues.")], "bon dia")
        self.assertEqual(said, ["Hola.", "Et puc ajudar amb això?", "Digues."])

    def test_decimal_is_not_a_sentence_end(self):
        _, said, _, _ = run([sse("L'import és de 664,20 euros. El termini és el 3.5 de cada any. Res més.")],
                            "quin import", mode="orquestador")  # no verifier: only the split is under test
        self.assertEqual(said, ["L'import és de 664,20 euros.", "El termini és el 3.5 de cada any.", "Res més."])

    def test_numbered_list_items_are_sentences(self):  # the real model lists modalities (prova, 27/11)
        _, said, _, _ = run([sse("Hi ha tres modalitats. Quina necessites?\n\n1. Demanar el títol per primera vegada\n"
                                 "2. Renovar el títol\n3. Demanar un certificat")], "vull el títol", mode="orquestador")
        self.assertEqual(said, ["Hi ha tres modalitats.", "Quina necessites?", "1. Demanar el títol per primera vegada",
                                "2. Renovar el títol", "3. Demanar un certificat"])

    def test_fast_tool_round_says_only_the_answer(self):
        agent, said, llm, session = run(
            [sse(calls=[("buscar_tramit", {"consulta": "beca"})]), sse("He trobat la beca. Vols saber els requisits?")],
            "vull una beca", results={"buscar_tramit": {"resultats": [{"titol": "Beca"}]}})
        self.assertEqual(said, ["He trobat la beca.", "Vols saber els requisits?"])
        self.assertEqual(session.calls, [("buscar_tramit", {"consulta": "beca"})])
        self.assertEqual([m["role"] for m in agent.messages][-3:], ["assistant", "tool", "assistant"])

    def test_stream_announces_a_tool_call_at_its_first_token(self):
        # A slow tool can be acknowledged before all its arguments arrive.
        from gencat.voz.agent import stream_sentences

        async def go():
            body = sse(calls=[("buscar_tramit", {"consulta": "beca"})])
            async with httpx.AsyncClient(transport=httpx.MockTransport(
                    lambda r: httpx.Response(200, text=body, headers={"content-type": "text/event-stream"}))) as c:
                return [ev[0] async for ev in stream_sentences(c, "http://llm/v1", {"model": "m", "messages": []})]
        self.assertEqual(asyncio.run(go()), ["tool_start", "done"])

    def test_no_filler_when_two_tool_rounds_are_fast(self):
        _, said, _, _ = run(
            [sse(calls=[("buscar_tramit", {"consulta": "beca"})]), sse(calls=[("ver_tramit", {"id": "1"})]),
             sse("He trobat la beca.")], "vull una beca", results={"buscar_tramit": {"resultats": [{"titol": "Beca"}]}})
        self.assertEqual(said, ["He trobat la beca."])

    def test_no_filler_when_the_model_speaks_before_the_tool(self):
        _, said, _, _ = run([sse("Ho miro ara.", calls=[("buscar_tramit", {"consulta": "beca"})]),
                             sse("He trobat la beca.")], "vull una beca",
                            results={"buscar_tramit": {"resultats": [{"titol": "Beca"}]}})
        self.assertEqual(said, ["Ho miro ara.", "He trobat la beca."])

    def test_verifier_regenerates_an_unsupported_first_sentence(self):
        agent, said, llm, _ = run([sse("Cobraràs 950 euros al mes."), sse("Això ho decideix l'administració.")],
                                  "quant cobraré")
        self.assertEqual(said, ["Això ho decideix l'administració."])
        self.assertIn("Nota interna", llm.bodies[1]["messages"][-1]["content"])
        self.assertEqual(agent.messages[-1]["content"], "Això ho decideix l'administració.")
        self.assertNotIn("Nota interna", json.dumps(agent.messages))

    def test_verifier_does_not_accept_a_prefix_of_a_tool_value(self):
        _, said, _, _ = run(
            [sse(calls=[("ver_tramit", {})]), sse("És del 42,1 %."),
             sse("És del 42,14 %.")],
            "Quin percentatge és?", results={"ver_tramit": {"percentatge": "42.14"}})
        self.assertEqual(said, ["És del 42,14 %."])

    def test_after_speaking_a_failing_sentence_is_only_dropped(self):
        agent, said, llm, _ = run([sse("D'acord. Tens dret a la prestació. Et passo els passos.")], "tinc dret?")
        self.assertEqual(said, ["D'acord.", "Et passo els passos."])
        self.assertEqual(len(llm.bodies), 1)
        self.assertEqual(agent.messages[-1]["content"], "D'acord. Et passo els passos.")

    def test_nothing_left_says_the_safe_line(self):
        _, said, _, _ = run([sse("Cobraràs 950 euros."), sse("Seran 950 euros.")], "quant cobraré")
        self.assertEqual(len(said), 1)
        self.assertIn("comprovar", said[0])

    def test_write_without_confirmation_is_blocked(self):
        agent, _, _, session = run([sse(calls=[("presentar_sollicitud", {"confirmat": True})]), sse("Vols que la presenti?")],
                                   "presenta-la")
        self.assertEqual(session.calls, [])
        self.assertEqual(agent.log[0]["tool_calls"][0]["error_code"], "BLOCAT_ORQUESTRADOR")

    def test_tools_offered_by_phase(self):
        _, _, llm, _ = run([sse("Hola.")], "bon dia")
        offered = {t["function"]["name"] for t in llm.bodies[0]["tools"]}
        self.assertNotIn("presentar_sollicitud", offered)
        self.assertIn("buscar_tramit", offered)


if __name__ == "__main__":
    unittest.main()
