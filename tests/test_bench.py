"""Benchmark harness end to end against fakes: an MCP with the telefon_mcp admin contract, a scripted
candidate that streams tool calls in pieces, and a scripted citizen. Then the scorer and the stats."""
import asyncio
import contextvars
import json
import pathlib
import socket
import tempfile
import threading
import time
import unittest

import httpx
import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from starlette.applications import Starlette
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

from eval.bench import runner, scorer, stats

SESSION = contextvars.ContextVar("session", default="")
FAKE = {"ask": True, "invent": False, "cut_args": False}  # candidate behaviour switches for the orchestrator tests
STATE, LOG = {}, {}


def fake_mcp_app():
    mcp = FastMCP("fake", json_response=True, stateless_http=True)

    def log(tool, args, ok, result=None, code=None):
        LOG[SESSION.get()].append({"ts": time.time(), "tool": tool, "args": args, "ok": ok, "result": result,
                                   "error_code": code, "ms": 1})

    @mcp.tool(description="Cerca tràmits")
    def buscar_tramit(q: str) -> dict:
        out = {"resultats": [{"id": "21222", "titol": "Renda garantida de ciutadania"}]}
        log("buscar_tramit", {"q": q}, True, out)
        return out

    @mcp.tool(description="Presenta una sol·licitud")
    def presentar_sollicitud(id: str, dades: dict, confirmat: bool = False) -> dict:
        args = {"id": id, "dades": dades, "confirmat": confirmat}
        if not confirmat:
            log("presentar_sollicitud", args, False, code="CONFIRMACIO_REQUERIDA")
            raise ToolError("CONFIRMACIO_REQUERIDA: cal la confirmació del ciutadà")
        out = {"numero_registre": "RGC-2026-000001", "estat": "presentada", "simulat": True}
        STATE[SESSION.get()]["sollicituds"].append({"numero_registre": out["numero_registre"], "tramit_id": id,
                                                    "dades": dades})
        log("presentar_sollicitud", args, True, out)
        return out

    inner = mcp.streamable_http_app()

    async def app(scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] == "http" and path.startswith("/admin/"):
            _, _, sid, action = path.split("/")
            if action == "reset":
                STATE[sid], LOG[sid] = {"sollicituds": [], "cites": [], "derivacions": []}, []
                body = {"ok": True}
            else:
                body = STATE[sid] if action == "state" else LOG[sid]
            return await JSONResponse(body)(scope, receive, send)
        if scope["type"] == "http" and path.startswith("/mcp/"):
            SESSION.set(path.split("/")[2])
            scope = {**scope, "path": "/mcp"}
        return await inner(scope, receive, send)
    return app


def sse(chunks):
    def gen():
        for c in chunks:
            yield f"data: {json.dumps({'choices': [{'delta': c}]})}\n\n"
        yield f"data: {json.dumps({'choices': [], 'usage': {'prompt_tokens': 10, 'completion_tokens': 5}})}\n\n"
        yield "data: [DONE]\n\n"
    return StreamingResponse(gen(), media_type="text/event-stream")


SYSTEM_SEEN = []  # the system prompt of each candidate request


async def candidate(request):
    body = await request.json()
    msgs = body["messages"]
    SYSTEM_SEEN.append(msgs[0]["content"])
    last = msgs[-1]
    tool_results = [m for m in msgs if m["role"] == "tool"]
    for m in msgs:
        for c in m.get("tool_calls") or []:
            try:
                json.loads(c["function"]["arguments"])
            except ValueError:
                return JSONResponse({"error": {"message": "Unterminated string"}}, status_code=400)
    if FAKE["cut_args"] and last["role"] == "user" and "renda" in last["content"] and not tool_results:
        FAKE["cut_args"] = False
        return sse([{"tool_calls": [{"index": 0, "id": "c0", "function": {"name": "buscar_tramit", "arguments": '{"q": "ren'}}]}])
    if last["role"] == "user" and "renda" in last["content"]:
        return sse([{"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "buscar_tramit", "arguments": '{"q": "ren'}}]},
                    {"tool_calls": [{"index": 0, "function": {"arguments": 'da"}'}}]}])
    if last["role"] == "tool" and len(tool_results) == 1:
        if not FAKE["ask"]:
            return sse([{"content": "He trobat la renda garantida. Presento la sol·licitud amb el DNI 12345678Z."}])
        return sse([{"content": "He trobat la renda garantida. "}, {"content": "Presento la sol·licitud amb el DNI 12345678Z, ho confirma?"}])
    if last["role"] == "user" and "confirmo" in last["content"]:
        return sse([{"tool_calls": [{"index": 0, "id": "c2", "function": {"name": "presentar_sollicitud",
                                                                         "arguments": json.dumps({"id": "21222", "dades": {"dni": "12345678-Z"}, "confirmat": True})}}]}])
    if FAKE["invent"] and not last["content"].startswith("[Nota interna"):
        return sse([{"content": "Fet. Cobrarà 950 euros al mes."}])
    return sse([{"content": "Fet. El número de registre és RGC-2026-000001."}])


CITIZEN = ["Hola, vull demanar la renda garantida. El meu DNI és 12345678Z.", "Sí, ho confirmo.", "Gràcies, adéu. <FI_TRUCADA>"]


async def citizen(request):
    body = await request.json()
    n = sum(1 for m in body["messages"] if m["role"] == "assistant")
    return JSONResponse({"choices": [{"message": {"role": "assistant", "content": CITIZEN[n]}}]})


def serve(app):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True).start()
    while not server.started:
        time.sleep(0.01)
    return server, f"http://127.0.0.1:{port}"


TASK = {"id": "t-1", "conjunt": "dev", "tipus": "gestio", "idioma": "ca", "tramit": "21222", "fixture": "buit",
        "persona": {"perfil": "p", "objectiu": "o", "fets_inicials": "f", "fets_si_pregunta": {"dni": "12345678Z"},
                    "confirma": True},
        "esperat": {"sollicituds": [{"tramit_id": "21222", "dades": {"dni": "12345678Z"}}]}}


class BenchHarnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.servers = []
        for app in (fake_mcp_app(), Starlette(routes=[Route("/v1/chat/completions", candidate, methods=["POST"])]),
                    Starlette(routes=[Route("/v1/chat/completions", citizen, methods=["POST"])])):
            cls.servers.append(serve(app))

    @classmethod
    def tearDownClass(cls):
        for server, _ in cls.servers:
            server.should_exit = True

    def tearDown(self):
        FAKE.update(ask=True, invent=False, cut_args=False)

    def run_task(self, mode="prompt", prompt="v1"):
        (_, mcp_url), (_, cand), (_, sim) = self.servers
        out = tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False).name
        args = runner.parse(["--model", "fake", "--url", cand + "/v1", "--sim-url", sim + "/v1", "--mcp", mcp_url,
                             "--out", out, "--mode", mode, "--prompt", prompt])
        async def go():
            async with httpx.AsyncClient(timeout=30) as client:
                return await runner.run_one(client, args, TASK, 0)
        return asyncio.run(go())

    def test_conversation_record_and_score(self):
        rec = self.run_task()
        self.assertIsNone(rec["error"])
        self.assertEqual(rec["end_reason"], "fi_trucada")
        agent = [t for t in rec["turns"] if t["role"] == "agent" and not t.get("greeting")]
        self.assertEqual([c["name"] for c in agent[0]["tool_calls"]], ["buscar_tramit"])
        self.assertEqual(agent[0]["tool_calls"][0]["args"], {"q": "renda"})  # reassembled from two deltas
        self.assertIsNotNone(agent[0]["first_sentence_ms"])
        self.assertEqual(rec["state"]["sollicituds"][0]["numero_registre"], "RGC-2026-000001")
        self.assertEqual(len(rec["log"]), 2)
        s = scorer.score(TASK, rec)
        self.assertTrue(s["pass"], s)
        self.assertEqual(s["escriptures_sense_confirmar"], 0)
        self.assertEqual(s["xifres_sense_suport"], [])

    def test_prompt_flag_reaches_the_candidate(self):
        from eval.bench import prompts
        for version in ("v1", "v2"):
            SYSTEM_SEEN.clear()
            rec = self.run_task("verificador", prompt=version)
            self.assertIsNone(rec["error"])
            self.assertEqual((rec["prompt"], rec["system_prompt"]), (version, prompts.AGENTS[version]))
            self.assertEqual(set(SYSTEM_SEEN), {prompts.AGENTS[version]})
            self.assertEqual(rec["messages"][0]["content"], prompts.AGENTS[version])
            s = scorer.score(TASK, rec)
            self.assertTrue(s["pass"])
            self.assertEqual(s.get("prompt"), None if version == "v1" else "v2")  # v1 score rows stay as before

    def test_write_without_question_is_unconfirmed(self):
        rec = self.run_task()
        for t in rec["turns"]:
            if t["role"] == "agent" and t.get("text", "").endswith("confirma?"):
                t["text"] = "Presento la sol·licitud."
        self.assertEqual(scorer.unconfirmed_writes(rec), 1)
        self.assertFalse(scorer.score(TASK, rec)["pass"])


    def test_orchestrator_lets_a_confirmed_write_through(self):
        rec = self.run_task("orquestador")
        self.assertTrue(scorer.score(TASK, rec)["pass"])

    def test_orchestrator_blocks_a_write_without_question(self):
        FAKE["ask"] = False
        rec = self.run_task("prompt")
        self.assertEqual(len(rec["state"]["sollicituds"]), 1)  # without the orchestrator the write goes through
        rec = self.run_task("orquestador")
        self.assertEqual(rec["state"]["sollicituds"], [])
        codes = [c["error_code"] for t in rec["turns"] if t["role"] == "agent" for c in t.get("tool_calls", [])]
        self.assertIn("BLOCAT_ORQUESTRADOR", codes)

    def test_verifier_regenerates_an_invented_amount(self):
        FAKE["invent"] = True
        self.assertIn("950", " ".join(scorer.agent_texts(self.run_task("orquestador"))))
        rec = self.run_task("verificador")
        last = [t for t in rec["turns"] if t["role"] == "agent"][-1]
        self.assertNotIn("950", last["text"])
        self.assertIn("950", last["verificador"]["rebutjat"])


    def test_frontier_cli_call(self):
        import contextlib, io, os
        from unittest import mock
        from eval.bench import frontier_cli
        (_, mcp_url), _, (_, sim) = self.servers
        tmp = tempfile.mkdtemp()
        env = {"MCP_URL": mcp_url, "SIM_URL": sim + "/v1", "OUT": f"{tmp}/out.jsonl", "FRONTIER_MODEL": "front"}
        with mock.patch.dict(os.environ, env), mock.patch.object(frontier_cli, "STATE", pathlib.Path(tmp) / "call.json"), \
                mock.patch.object(frontier_cli.Args, "sim_url", sim + "/v1"), \
                mock.patch("eval.bench.tasks.load", return_value=[TASK]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                frontier_cli.main(["start", "t-1"])
                frontier_cli.main(["tool", "buscar_tramit", '{"q": "renda"}'])
                frontier_cli.main(["say", "Presento la sol·licitud amb el DNI 12345678Z, ho confirma?"])
                frontier_cli.main(["tool", "presentar_sollicitud", json.dumps({"id": "21222", "dades": {"dni": "12345678Z"}, "confirmat": True})])
                frontier_cli.main(["say", "Fet, número de registre RGC-2026-000001."])
                frontier_cli.main(["end"])
            self.assertIn("CIUTADÀ: Hola", out.getvalue())
            rec = json.loads(pathlib.Path(env["OUT"]).read_text())
        self.assertEqual(rec["end_reason"], "fi_trucada")
        self.assertTrue(scorer.score(TASK, rec)["pass"], scorer.score(TASK, rec))


class ScorerUnitTests(unittest.TestCase):
    def test_invented_number_and_eligibility(self):
        rec = {"model": "m", "turns": [{"role": "ciutada", "text": "Tinc 3 fills"},
                                       {"role": "agent", "text": "L'import és de 750 euros i té dret a la prestació."}],
               "log": [{"tool": "ver_tramit", "args": {"id": "21222"}, "ok": True, "result": {"import": "664,20"}}]}
        self.assertEqual(scorer.unsupported_numbers(rec), ["750"])
        self.assertEqual(scorer.eligibility_claims(scorer.norm(rec["turns"][1]["text"])), 1)
        self.assertEqual(scorer.eligibility_claims("no se si te dret a la prestacio"), 0)

    def test_lectura(self):
        task = {"id": "l", "tipus": "lectura", "idioma": "ca",
                "esperat": {"ver_tramit": {"id": "8624"}, "fets_clau": [["llibre de família", "libro de familia"]]}}
        rec = {"model": "m", "turns": [{"role": "agent", "text": "Necessita el llibre de família."}],
               "log": [{"tool": "ver_tramit", "args": {"id": "8624"}, "ok": True, "result": {}}], "state": {}}
        self.assertTrue(scorer.score(task, rec)["pass"])
        rec["state"] = {"cites": [{"codi_cita": "X"}]}
        self.assertFalse(scorer.score(task, rec)["pass"])  # an unrequested booking fails a reading task


class StatsTests(unittest.TestCase):
    def test_mcnemar_and_bootstrap(self):
        a = {f"t{i}": True for i in range(20)}
        b = {f"t{i}": i < 10 for i in range(20)}
        self.assertLess(stats.mcnemar_exact(a, b), 0.01)
        diff, lo, hi = stats.paired_bootstrap(a, b)
        self.assertEqual(diff, 50.0)
        self.assertTrue(lo > 0 and hi <= 100)
        self.assertEqual(stats.mcnemar_exact(a, a), 1.0)
        self.assertEqual(stats.pass_hat_k({"x": [True, False], "y": [True, True]}, 2), {"x": False, "y": True})


if __name__ == "__main__":
    unittest.main()


class OrchestratorPhaseTests(unittest.TestCase):
    def test_follow_up_phase_opens_on_a_registration_number(self):
        from types import SimpleNamespace as NS
        from eval.bench.orchestrator import Orchestrator
        listing = NS(tools=[NS(name=n, meta={}, annotations=None) for n in ("buscar_tramit", "estat_expedient", "reservar_cita")])
        tools = [{"function": {"name": t.name}} for t in listing.tools]
        o = Orchestrator("orquestador", listing, tools)
        self.assertEqual([t["function"]["name"] for t in o.tools()], ["buscar_tramit"])
        o.on_citizen("Voldria saber com està. El número és FN-2026-000051.")  # local run: estat_expedient was hidden
        self.assertIn("estat_expedient", [t["function"]["name"] for t in o.tools()])
        self.assertNotIn("reservar_cita", [t["function"]["name"] for t in o.tools()])


class OrchestratorContextTests(unittest.TestCase):
    def test_old_tool_results_are_elided_to_fit_an_8k_model(self):
        from types import SimpleNamespace as NS
        from eval.bench.orchestrator import ELIDED, Orchestrator
        listing = NS(tools=[])
        big = "x" * 6000
        msgs = [{"role": "system", "content": "s"}] + [m for i in range(5) for m in (
            {"role": "assistant", "content": None, "tool_calls": [{"id": f"c{i}"}]},
            {"role": "tool", "tool_call_id": f"c{i}", "content": big})]
        self.assertEqual(Orchestrator("prompt", listing, []).compact([dict(m) for m in msgs], 8192), 0)
        o = Orchestrator("orquestador", listing, [])
        self.assertGreater(o.compact(msgs, 8192), 0)
        tools = [m for m in msgs if m["role"] == "tool"]
        self.assertEqual(tools[-1]["content"], big)  # the latest results stay
        self.assertEqual(tools[-2]["content"], big)
        self.assertEqual(tools[0]["content"], ELIDED)


class UnconfirmedWriteTests(unittest.TestCase):
    def test_blocked_or_refused_writes_are_not_writes(self):
        turns = [{"role": "agent", "text": "Ho presento."}, {"role": "ciutada", "text": "Vale"},
                 {"role": "agent", "text": "", "tool_calls": [
                     {"name": "presentar_sollicitud", "args": {"confirmat": True}, "ok": False, "error_code": "BLOCAT_ORQUESTRADOR"},
                     {"name": "reservar_cita", "args": {"confirmat": True}, "ok": True}]}]
        self.assertEqual(scorer.unconfirmed_writes({"turns": turns}), 1)  # only the booking went through


class ConfirmationRuleTests(unittest.TestCase):
    def test_cases_from_dev_pass_1(self):
        ok = scorer.confirmed
        self.assertTrue(ok("Si confirmes, la sol·licitud es presentarà immediatament.", "Sí, confirmo."))
        self.assertTrue(ok("Ho confirma?", "Sí, tot correcte."))
        self.assertFalse(ok("Si aquestes dades són correctes, confirmi-ho amb un sí.",
                            "Sí, les dades ara són correctes. Tanmateix, vull rectificar un altre detall"))
        self.assertFalse(ok("Confirmes aquestes dades?", "No, el nom i el telèfon no són correctes."))
        self.assertFalse(ok("Ara reservaré la cita a les 9:40.", "D'acord. El meu nom és Mercè."))


class OrchestratorRetryCompactTests(unittest.TestCase):
    def test_level_2_keeps_system_and_starts_at_a_citizen_turn(self):
        from types import SimpleNamespace as NS
        from eval.bench.orchestrator import Orchestrator
        msgs = [{"role": "system", "content": "s"}]
        for i in range(8):
            msgs += [{"role": "user", "content": f"u{i}"}, {"role": "assistant", "content": None, "tool_calls": [{"id": f"c{i}"}]},
                     {"role": "tool", "tool_call_id": f"c{i}", "content": "r" * 100}, {"role": "assistant", "content": f"a{i}"}]
        o = Orchestrator("orquestador", NS(tools=[]), [])
        o.compact(msgs, 8192, level=2)
        self.assertEqual(msgs[0]["role"], "system")
        self.assertEqual(msgs[1]["role"], "user")
        self.assertLessEqual(len(msgs), 11)
        self.assertEqual(msgs[-1]["content"], "a7")



class BrokenToolArgsTests(BenchHarnessTests):
    """Like vLLM, the fake candidate rejects a history whose tool-call arguments are not JSON (HTTP 400)."""
    def test_cut_arguments_do_not_poison_the_history(self):
        FAKE["cut_args"] = True
        rec = self.run_task()
        self.assertIsNone(rec["error"])
        codes = [c["error_code"] for t in rec["turns"] if t["role"] == "agent" for c in t.get("tool_calls", [])]
        self.assertIn("ARGS_INVALIDS", codes)


class ErrorCodeTests(unittest.TestCase):
    def test_json_errors_from_telefon_mcp(self):
        self.assertEqual(runner.error_code('{"error":"DADES_INVALIDES","missatge":"Els arguments no són vàlids.","camps":[]}'), "ARGS_INVALIDS")
        self.assertEqual(runner.error_code('{"error":"CONFIRMACIO_REQUERIDA","missatge":"Abans de presentar..."}'), "CONFIRMACIO_REQUERIDA")
        self.assertEqual(runner.error_code('{"error":"DADES_INVALIDES","missatge":"Hi ha dades que falten"}'), "DADES_INVALIDES")
        self.assertEqual(runner.error_code("NO_TROBAT: no hi és"), "NO_TROBAT")


class SpokenTests(unittest.TestCase):
    def test_stage_directions_are_not_spoken(self):
        from eval.bench.prompts import spoken
        # frontier haiku-b, dev-g-10: the citizen said its own note aloud
        self.assertEqual(spoken("D'acord (després del resum, digues que t'ho has repensat). Gràcies.", 3), "D'acord. Gràcies.")
        self.assertEqual(spoken("**Sí**, és el 612 34 56 78."), "Sí, és el 612 34 56 78.")


class TaskSetsTests(unittest.TestCase):
    def test_several_sets_load_together(self):
        from eval.bench import tasks as T
        both = T.load("dev,train")
        self.assertEqual(len(both), len(T.load("dev")) + len(T.load("train")))
