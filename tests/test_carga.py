"""Load study (eval/carga): profiles from traces, percentiles, SLO, capacity, cost, and the generator against fake
servers on 127.0.0.1. No GPU, no models; about 10 s."""
import asyncio
import gzip
import json
import tempfile
import time
import unittest

from eval.carga import gen, perfil, stats
from eval.carga.falsos import Fake, Served
from gencat.voz.agent import FILLER
from gencat.voz.normalitzador import dir_en_veu


def tool(name):
    return {"type": "function", "function": {"name": name, "description": name,
                                             "parameters": {"type": "object", "properties": {}}}}


def call_msg(cid, name, args="{}"):
    return {"role": "assistant", "content": None,
            "tool_calls": [{"id": cid, "type": "function", "function": {"name": name, "arguments": args}}]}


def trace_row():
    """A two-turn call: a search whose result was later elided, then a blocked write and a read."""
    return {
        "task_id": "t1", "canal": "voz-ca-teclat", "run": 1, "error": None,
        "tools": [tool("buscar_tramit"), tool("ver_tramit"), tool("presentar_sollicitud"), tool("derivar_a_huma")],
        "messages": [
            {"role": "system", "content": "Ets l'assistent."},
            {"role": "assistant", "content": "Bon dia."},
            {"role": "user", "content": "Vull renovar el carnet."},
            call_msg("c1", "buscar_tramit", '{"q": "carnet"}'),
            {"role": "tool", "tool_call_id": "c1", "content": perfil.ELIDED},
            {"role": "assistant", "content": "És el tràmit del carnet."},
            {"role": "user", "content": "Vull presentar la sol·licitud."},
            call_msg("c2", "presentar_sollicitud"),
            {"role": "tool", "tool_call_id": "c2", "content": "BLOCAT_ORQUESTRADOR: confirma abans."},
            call_msg("c3", "ver_tramit", '{"id": "1"}'),
            {"role": "tool", "tool_call_id": "c3", "content": '{"id":"1"}'},
            {"role": "assistant", "content": "Ho confirma?"},
        ],
        "turns": [
            {"role": "agent", "text": "Bon dia.", "greeting": True},
            {"role": "ciutada", "text": "Vull renovar el carnet.", "audio_s": 3.0},
            {"role": "agent", "text": "És el tràmit del carnet.", "tool_calls": [{"name": "buscar_tramit", "ok": True}],
             "rounds": 2, "tokens_in": 900, "tokens_out": 30},
            {"role": "ciutada", "text": "Vull presentar la sol·licitud.", "teclat": ["dni"]},
            {"role": "agent", "text": "Ho confirma?", "tool_calls": [{"name": "presentar_sollicitud", "ok": False},
                                                                     {"name": "ver_tramit", "ok": True}],
             "rounds": 4, "tokens_in": 2000, "tokens_out": 40, "verificador": {"rebutjat": "x", "motius": ["y"]}},
        ],
        "log": [{"tool": "buscar_tramit", "result": {"resultats": [1]}, "ms": 10.0},
                {"tool": "ver_tramit", "result": {"id": "1"}, "ms": 5.0}],
    }


class Percentiles(unittest.TestCase):
    def test_linear_interpolation_like_numpy(self):
        xs = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
        self.assertAlmostEqual(stats.percentile(xs, 50), 5.5)
        self.assertAlmostEqual(stats.percentile(xs, 95), 9.55)
        self.assertEqual(stats.percentile([7], 95), 7.0)
        self.assertIsNone(stats.percentile([], 50))
        self.assertAlmostEqual(stats.percentile([10, None, 0], 50), 5.0)

    def test_describe(self):
        d = stats.describe([3, 1, 2])
        self.assertEqual((d["n"], d["mean"], d["p50"], d["max"]), (3, 2.0, 2.0, 3.0))
        self.assertEqual(stats.describe([None])["n"], 0)


def step(n, p95, errors=0, turns=100, mx=None):
    return {"n": n, "errors": errors, "e2e_ms": {"n": turns, "p95": p95, "max": mx if mx is not None else p95 + 200}}


class SloAndCapacity(unittest.TestCase):
    def test_slo(self):
        self.assertTrue(stats.meets_slo(step(4, 1500))[0])
        self.assertFalse(stats.meets_slo(step(4, 1501))[0])
        self.assertFalse(stats.meets_slo(step(4, 900, errors=1))[0])
        self.assertTrue(stats.meets_slo(step(1, 900, turns=5, mx=1400))[0])  # few turns: all must be within
        self.assertFalse(stats.meets_slo(step(1, 900, turns=5, mx=1600))[0])
        self.assertFalse(stats.meets_slo(step(1, 900, turns=0))[0])

    def test_capacity_is_the_last_pass_before_the_first_failure(self):
        ladder = [step(1, 700), step(2, 800), step(4, 1100), step(8, 1700), step(16, 1400)]
        self.assertEqual(stats.capacity(ladder), (4, 8))
        self.assertEqual(stats.capacity([step(1, 2000)]), (0, 1))
        self.assertEqual(stats.capacity([step(2, 900), step(1, 800)]), (2, None))

    def test_report_uses_the_bound_of_each_ladder(self):
        from eval.carga import informe
        ladder = [dict(step(2, 700), slo_p95_ms=1200), dict(step(4, 1250), slo_p95_ms=1200)]
        self.assertEqual(informe.ladder_capacity(ladder), (2, 4))  # 1250 ms passes 1.5 s, not 1.2 s

    def test_cost(self):
        # 16 calls at once, 120 s per call: 480 calls an hour; 2.40 €/h → 0.005 € per call, 0.0025 € per minute
        c = stats.cost(2.40, 16, 120)
        self.assertAlmostEqual(c["calls_per_h"], 480)
        self.assertAlmostEqual(c["eur_per_call"], 0.005)
        self.assertAlmostEqual(c["eur_per_min"], 2.40 / (16 * 60))
        half = stats.cost(2.40, 16, 120, utilisation=0.5)
        self.assertAlmostEqual(half["eur_per_call"], 0.01)
        self.assertIsNone(stats.cost(2.40, 0, 120)["eur_per_call"])
        with self.assertRaises(ValueError):
            stats.calls_per_hour(4, 0)


class Profiles(unittest.TestCase):
    def test_turns_rounds_and_restored_tool_results(self):
        p = perfil.profile(trace_row())
        self.assertEqual(len(p["turns"]), 2)
        t0, t1 = p["turns"]
        self.assertEqual([bool(r["assistant"].get("tool_calls")) for r in t0["rounds"]], [True, False])
        self.assertEqual(t0["rounds"][0]["tools"][0]["content"], '{"resultats":[1]}')  # elided, restored from log
        self.assertEqual(t0["rounds"][0]["tools"][0]["ms"], 10.0)
        blocked, read = t1["rounds"][0]["tools"][0], t1["rounds"][1]["tools"][0]
        self.assertTrue(blocked["content"].startswith("BLOCAT"))  # a blocked write never reached the MCP log
        self.assertEqual((blocked["ok"], blocked["ms"]), (False, 0.0))
        self.assertEqual((read["ok"], read["ms"]), (True, 5.0))
        self.assertTrue(t1["trace"]["regenerated"])
        self.assertIsNone(t1["audio_s"])
        self.assertEqual(perfil.speech_s(t1), perfil.TYPED_S)

    def test_history_that_lost_turns_is_skipped(self):
        row = trace_row()
        del row["messages"][6:]
        self.assertIsNone(perfil.profile(row))

    def test_summary(self):
        s = perfil.summary([perfil.profile(trace_row())], agent_chars_per_s=10)
        self.assertEqual((s["calls"], s["turns"], s["typed_only_turns"]), (1, 2, 1))
        self.assertAlmostEqual(s["citizen_speech_per_call_s"]["mean"], 3.0 + perfil.TYPED_S)
        self.assertAlmostEqual(s["agent_speech_per_call_s"]["mean"], (8 + 24 + 12) / 10)


def run(coro):
    return asyncio.run(coro)


def tools_first(body):
    """A model that calls a tool right after the citizen speaks, and answers after a tool result."""
    if body["messages"][-1]["role"] == "user" and not body["messages"][-1]["content"].startswith("[Nota"):
        return {"tool_calls": [("buscar_tramit", {"q": "x"})]}
    return {"content": "És el tràmit que busca. Vol res més?"}


class Generator(unittest.TestCase):
    def setUp(self):
        self.prof = perfil.profile(trace_row())

    def call(self, fake, **kw):
        async def go():
            with Served(fake.app()) as s:
                env = gen.Env(f"{s.url}/v1", "m", s.url, s.url, time_scale=0.01, **kw)
                c = gen.Call(self.prof, env, 0)
                turns, calls = [], []
                await c.run(time.monotonic() + 60, turns, calls, time.monotonic())
                await env.close()
                return c, turns, calls
        return run(go())

    def test_requests_carry_the_trace_history_not_the_generated_one(self):
        fake = Fake(reply=tools_first)
        c, turns, calls = self.call(fake)
        # turn 0: two rounds; turn 1: three (the blocked write, the read, the answer)
        self.assertEqual(len(fake.bodies), 5)
        second = fake.bodies[1]["messages"]
        self.assertEqual(second[-2]["tool_calls"][0]["id"], "c1")  # the trace's call, not the fake's "c0"
        self.assertEqual(second[-1], {"role": "tool", "tool_call_id": "c1", "content": '{"resultats":[1]}'})
        self.assertTrue(fake.bodies[0]["stream"] and fake.bodies[0]["temperature"] == 0)
        self.assertEqual(fake.asr_calls, 1)  # the second turn was typed only
        self.assertEqual(len(calls), 1)
        self.assertTrue(all(t["done"] and not t["errors"] for t in turns))
        # nothing was said before the tool: the filler, then the answer
        self.assertEqual(fake.tts_texts[1], dir_en_veu(FILLER["ca"], "ca"))
        self.assertTrue(turns[0]["tts"][0]["filler"] and not turns[0]["tts"][1]["filler"])
        self.assertLess(turns[0]["first_audio"], turns[0]["first_answer"])

    def test_entering_mid_call_rebuilds_the_history_and_warms_the_cache(self):
        fake = Fake()

        async def go():
            with Served(fake.app()) as s:
                env = gen.Env(f"{s.url}/v1", "m", s.url, s.url, time_scale=0.01)
                turns, calls = [], []
                await gen.Call(self.prof, env, 0).run(time.monotonic() + 60, turns, calls, time.monotonic(),
                                                      start_turn=1)
                await env.close()
                return turns, calls
        turns, calls = run(go())
        self.assertEqual([t["turn"] for t in turns], [1])
        self.assertEqual(calls[0]["from_turn"], 1)
        warm, first = fake.bodies[0], fake.bodies[1]
        self.assertEqual(warm["max_tokens"], 1)
        self.assertEqual([m["role"] for m in first["messages"]],
                         ["system", "assistant", "user", "assistant", "tool", "assistant", "user"])
        self.assertIn("presentar_sollicitud", {t["function"]["name"] for t in first["tools"]})

    def test_filler_at_the_first_tool_token_or_after_the_call(self):
        slow_call = Fake(reply=tools_first, ttft_s=0.3)  # the tool call arrives 0.3 s after the request
        _, early, _ = self.call(slow_call)
        _, late, _ = self.call(Fake(reply=tools_first, ttft_s=0.3), early_filler=False)
        self.assertTrue(early[0]["tts"][0]["filler"] and late[0]["tts"][0]["filler"])
        self.assertTrue(early[0]["filler_said"])
        self.assertIsNotNone(early[0]["llm"][0]["tool_start_ms"])

    def test_tools_offered_by_phase(self):
        fake = Fake()
        self.call(fake)
        first = {t["function"]["name"] for t in fake.bodies[0]["tools"]}
        self.assertIn("buscar_tramit", first)
        self.assertNotIn("presentar_sollicitud", first)  # the form phase opens with "presentar"/"vull demanar"
        later = {t["function"]["name"] for t in fake.bodies[2]["tools"]}
        self.assertIn("presentar_sollicitud", later)

    def test_unsupported_number_regenerates_once_with_the_note(self):
        fake = Fake(reply=lambda body: {"content": "Ha de pagar 345 euros. Vol res més?"})
        c, turns, _ = self.call(fake)
        notes = [b for b in fake.bodies if b["messages"][-1]["content"] and
                 b["messages"][-1]["content"].startswith("[Nota interna")]
        self.assertEqual(len(notes), 2)  # one per turn, never more
        self.assertTrue(turns[0]["regenerated"])
        self.assertGreater(turns[0]["dropped"], 0)
        self.assertTrue(turns[0]["llm"][0]["aborted"])

    def test_llm_round_timings(self):
        async def go():
            with Served(Fake(ttft_s=0.05).app()) as s:
                env = gen.Env(f"{s.url}/v1", "m")
                said = []

                async def on(x):
                    said.append(x)
                out = await gen.llm_round(env, {"model": "m", "messages": [{"role": "user", "content": "x"}]}, on)
                await env.close()
                return out, said
        out, said = run(go())
        self.assertEqual(said, ["D'acord.", "Li explico el tràmit ara mateix."])
        self.assertGreaterEqual(out["ttft_ms"], 45)
        self.assertGreaterEqual(out["first_sentence_ms"], out["ttft_ms"])
        self.assertGreater(out["tokens_out"], 0)

    def test_step_measures_turns_and_vllm_counters(self):
        async def go():
            with Served(Fake().app()) as s:
                env = gen.Env(f"{s.url}/v1", "m", s.url, s.url, time_scale=0.01)
                out = await gen.run_step(env, [self.prof], n=3, ramp_s=0.2, window_s=1.5, drain_s=5)
                await env.close()
                return out
        summary, turns = run(go())
        self.assertGreater(summary["turns"], 5)
        self.assertEqual(summary["errors"], 0)
        self.assertGreater(summary["e2e_ms"]["p50"], 0)
        self.assertGreater(summary["asr_ms"]["n"], 0)
        self.assertGreater(summary["calls_completed"], 0)
        self.assertEqual(summary["kv_cache_usage_perc_max"], 0.25)
        self.assertGreater(summary["generation_tokens_total"], 0)

    def test_a_step_with_few_turns_is_extended_until_it_has_enough(self):
        async def go():
            with Served(Fake().app()) as s:
                env = gen.Env(f"{s.url}/v1", "m", s.url, s.url, time_scale=0.05)
                out = await gen.run_step(env, [self.prof], n=1, ramp_s=0.1, window_s=0.5, drain_s=5, min_turns=8,
                                         max_window_s=60)
                await env.close()
                return out
        summary, _ = run(go())
        self.assertGreaterEqual(summary["turns"], 8)
        self.assertGreater(summary["window_s"], 0.5)

    def test_failing_llm_counts_errors_and_the_ladder_stops(self):
        with Served(Fake(fail_llm=True).app()) as s, tempfile.TemporaryDirectory() as d:
            profiles = f"{d}/p.jsonl.gz"
            with gzip.open(profiles, "wt") as f:
                f.write(json.dumps(self.prof) + "\n")
            gen.main(["--label", "x", "--llm-url", f"{s.url}/v1", "--asr-url", s.url, "--tts-url", s.url,
                      "--profiles", profiles, "--ladder", "1,2,4", "--ramp", "0.1", "--window", "1",
                      "--time-scale", "0.01", "--out", d])
            with open(f"{d}/x.steps.jsonl") as f:
                steps = [json.loads(x) for x in f]
        self.assertEqual(len(steps), 1)
        self.assertGreater(steps[0]["errors"], 0)
        self.assertFalse(steps[0]["pass"])

    def test_soak_drift(self):
        def t(sec, ms):
            return {"turn": 0, "done": True, "errors": [], "t": sec, "t_end": 0.0, "first_audio": ms / 1000}
        flat = [t(30 + 60 * m + i, 800) for m in range(10) for i in range(30)]
        bins = gen.drift(flat, 30)
        self.assertEqual(len(bins), 10)
        ok_step = {"errors": 0, "e2e_ms": {"n": 300, "p95": 800, "max": 800}}
        self.assertTrue(gen.soak_verdict(ok_step, bins)[0])
        rising = [t(30 + 60 * m + i, 600 + 100 * m) for m in range(10) for i in range(30)]
        self.assertFalse(gen.soak_verdict({"errors": 0, "e2e_ms": {"n": 300, "p95": 1400, "max": 1400}},
                                          gen.drift(rising, 30))[0])


if __name__ == "__main__":
    unittest.main()
