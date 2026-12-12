"""Baseline: the teammate's retrieval + one-call engine (gencat.engine) on the reading tasks.

It is not a tool-calling agent: it gets the retrieved candidates, answers in one constrained-JSON call and
cannot write. So it only runs the `lectura` tasks and its results go in a separate table. The record has the
same shape as eval/bench/runner.py's, with a synthetic log: the ficha and modalitat the engine chose stand
in for a `ver_tramit` call, and its result is the whole ficha (so numbers it quotes count as supported).

  GENCAT_LLM='openai:http://localhost:8001/v1|ft-7b' python -m eval.bench.engine_driver --set dev \
      --model ft-7b --sim-url http://localhost:8000/v1 --out results/engine-ft-7b.jsonl
"""
import argparse
import asyncio
import json
import os
import sys
import time

import httpx

from eval.bench import prompts, tasks as T
from eval.bench.runner import FI, citizen_says


async def run_one(client, args, engine, task, run_idx):
    from gencat.engine import Session
    record = {"task_id": task["id"], "model": args.model, "run": run_idx, "mode": "engine", "system_prompt": "",
              "turns": [{"role": "agent", "text": prompts.GREETING, "greeting": True}], "error": None,
              "end_reason": None, "state": {"sollicituds": [], "cites": [], "derivacions": []}, "log": []}
    t_start, session = time.time(), Session()
    sim = prompts.sim_start(task)
    try:
        for n in range(task.get("max_torns", 10)):
            said, ms = await citizen_says(client, args, task, sim, seed=1000 * run_idx + n)
            done = FI in said
            said = said.replace(FI, "").strip()
            record["turns"].append({"role": "ciutada", "text": said, "ms": ms})
            sim.append({"role": "assistant", "content": said or "..."})
            if done:
                record["end_reason"] = "fi_trucada"
                break
            async with args.engine_lock:  # the engine and its retriever are not thread-safe
                r = await asyncio.to_thread(engine.turn, session, said or "...")
            tm = r.get("timings", {})
            turn = {"role": "agent", "text": r.get("text", ""), "tool_calls": [], "accio": r.get("accio"),
                    "ttft_ms": tm.get("first_token_ms"), "first_sentence_ms": tm.get("first_sentence_ms"),
                    "total_ms": tm.get("total_ms")}
            if r.get("fitxa"):
                mod = r.get("modalitat")
                args_ = {"id": str(r["fitxa"]), **({"modalitat": int(mod)} if str(mod or "").isdigit() else {})}
                fitxa = engine.by_id.get(str(r["fitxa"])) or {}
                record["log"].append({"tool": "ver_tramit", "args": args_, "ok": True, "result": fitxa, "ms": 0})
                turn["tool_calls"].append({"name": "ver_tramit", "args": args_, "ok": True, "error_code": None})
            if r.get("accio") == "derivar" and r.get("motiu"):
                record["state"]["derivacions"].append({"motiu": r["motiu"]})
            record["turns"].append(turn)
            sim.append({"role": "user", "content": prompts.spoken(turn["text"]) or "..."})
        else:
            record["end_reason"] = "max_torns"
    except Exception as e:
        record["error"] = f"{type(e).__name__}: {e}"[:1000]
    record["secs"] = round(time.time() - t_start, 1)
    return record


async def main_async(args):
    from gencat.engine import Engine
    engine = Engine()
    todo = [(t, k) for t in T.load(args.set) if t["tipus"] == "lectura" for k in range(args.runs)
            if not args.only or t["id"] in args.only]
    done = set()
    if os.path.exists(args.out):
        done = {(json.loads(l)["task_id"], json.loads(l)["run"]) for l in open(args.out)}
    todo = [(t, k) for t, k in todo if (t["id"], k) not in done]
    print(f"engine {args.model}: {len(todo)} conversations", flush=True)
    args.engine_lock = asyncio.Lock()
    sem = asyncio.Semaphore(args.concurrency)
    async with httpx.AsyncClient(timeout=300) as client:
        async def one(t, k):
            async with sem:
                rec = await run_one(client, args, engine, t, k)
            with open(args.out, "a") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            print(f"{t['id']} r{k}: {rec['end_reason'] or rec['error']}", flush=True)
        await asyncio.gather(*(one(t, k) for t, k in todo))


def parse(argv=None):
    env = os.environ.get
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="dev")
    ap.add_argument("--model", default=env("CANDIDATE_MODEL"), required=env("CANDIDATE_MODEL") is None)
    ap.add_argument("--sim-model", default=env("SIM_MODEL", "sim"))
    ap.add_argument("--sim-url", default=env("SIM_URL"), required=env("SIM_URL") is None)
    ap.add_argument("--out", default=env("OUT"), required=env("OUT") is None)
    ap.add_argument("--runs", type=int, default=int(env("RUNS", "1")))
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--only", nargs="*")
    args, _ = ap.parse_known_args(argv)  # tolerate runner-only flags such as --mode in a shared BENCH_ARGS
    return args


if __name__ == "__main__":
    args = parse()
    if not os.environ.get("GENCAT_LLM") and os.environ.get("CANDIDATE_URL"):
        os.environ["GENCAT_LLM"] = f"openai:{os.environ['CANDIDATE_URL']}|{args.model}"
    sys.exit(asyncio.run(main_async(args)))
