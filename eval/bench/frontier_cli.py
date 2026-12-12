"""Let a frontier model, running as a T3 subagent in its own harness, take a benchmark call through its shell.

The subagent gets the system prompt (prompts.AGENT) and these commands, nothing else:
  python -m eval.bench.frontier_cli start <task_id>        → prints the tools and what the citizen says first
  python -m eval.bench.frontier_cli tool <name> '<json>'   → calls one telefon_mcp tool and prints the result
  python -m eval.bench.frontier_cli say '<text>'           → speaks to the citizen; prints the reply or [FI_TRUCADA]
  python -m eval.bench.frontier_cli end                    → closes the call and appends the record to $OUT

State between commands lives in $FRONTIER_STATE (default ./call.json). The record has the runner's shape,
so the same scorer applies; latencies are not comparable (the harness adds its own) and are not recorded.
Environment: MCP_URL, SIM_URL, SIM_MODEL, OUT, FRONTIER_MODEL (name for the record), BENCH_SET (default dev).
"""
import asyncio
import json
import os
import pathlib
import sys

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from eval.bench import prompts, tasks as T
from eval.bench.runner import FI, call_tool, openai_tools

STATE = pathlib.Path(os.environ.get("FRONTIER_STATE", "call.json"))
env = os.environ.get


def load():
    return json.loads(STATE.read_text())


def save(st):
    STATE.write_text(json.dumps(st, ensure_ascii=False))


class Args:
    sim_model = env("SIM_MODEL", "sim")
    sim_url = env("SIM_URL")


async def citizen(client, st):
    from eval.bench.runner import citizen_says
    task = st["task"]
    said, _ = await citizen_says(client, Args, task, st["sim"], seed=1000 * st["run"] + len(st["sim"]))
    done = FI in said
    said = said.replace(FI, "").strip()
    st["record"]["turns"].append({"role": "ciutada", "text": said})
    st["sim"].append({"role": "assistant", "content": said or "..."})
    if done:
        st["record"]["end_reason"] = "fi_trucada"
    return said, done


async def mcp_session(st, fn):
    async with streamable_http_client(f"{env('MCP_URL')}/mcp/{st['sid']}") as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await fn(session)


async def start(task_id, run=0):
    task = next(t for t in T.load(env("BENCH_SET", "dev")) if t["id"] == task_id)
    model = env("FRONTIER_MODEL", "frontier")
    sid = f"{model}-{task_id}-r{run}".replace(".", "_")
    st = {"task": task, "run": run, "sid": sid, "pending": None,
          "record": {"task_id": task_id, "model": model, "run": run, "mode": "frontier", "system_prompt": prompts.AGENT,
                     "turns": [{"role": "agent", "text": prompts.GREETING, "greeting": True}], "error": None,
                     "end_reason": None},
          "sim": prompts.sim_start(task)}
    async with httpx.AsyncClient(timeout=300) as client:
        (await client.post(f"{env('MCP_URL')}/admin/{sid}/reset", json={"fixture": task["fixture"],
                                                                       "seed": task.get("seed", 1)})).raise_for_status()
        listing = await mcp_session(st, lambda s: s.list_tools())
        said, _ = await citizen(client, st)
    save(st)
    tools = [{"name": t["function"]["name"], "description": t["function"]["description"],
              "parameters": t["function"]["parameters"]} for t in openai_tools(listing)]
    print("EINES:", json.dumps(tools, ensure_ascii=False))
    print("CIUTADÀ:", said)


async def tool(name, raw):
    st = load()
    turn = st["pending"] or {"role": "agent", "text": "", "tool_calls": []}
    listing = await mcp_session(st, lambda s: s.list_tools())
    names = {t.name for t in listing.tools}
    entry, text = await mcp_session(st, lambda s: call_tool(s, names, {"function": {"name": name, "arguments": raw}}))
    turn["tool_calls"].append(entry)
    st["pending"] = turn
    save(st)
    print(text)


async def say(text):
    st = load()
    if st["record"]["end_reason"]:
        print("[FI_TRUCADA] La trucada ja ha acabat. Executa `end`.")
        return
    turn = st["pending"] or {"role": "agent", "text": "", "tool_calls": []}
    turn["text"] = text
    st["record"]["turns"].append(turn)
    st["pending"] = None
    st["sim"].append({"role": "user", "content": prompts.spoken(text) or "..."})
    derivat = any(c["name"] == "derivar_a_huma" and c["ok"] for c in turn["tool_calls"])
    citizen_turns = sum(1 for t in st["record"]["turns"] if t["role"] == "ciutada")
    if derivat:
        st["record"]["end_reason"] = "derivat"
        print("[FI_TRUCADA] Trucada transferida.")
    elif citizen_turns >= st["task"].get("max_torns", 10):
        st["record"]["end_reason"] = "max_torns"
        print("[FI_TRUCADA] S'ha acabat el temps de la trucada.")
    else:
        async with httpx.AsyncClient(timeout=300) as client:
            said, done = await citizen(client, st)
        print("CIUTADÀ:", said + ("\n[FI_TRUCADA]" if done else ""))
    save(st)


async def end():
    st = load()
    rec = st["record"]
    if st["pending"]:
        rec["turns"].append(st["pending"])
    rec["end_reason"] = rec["end_reason"] or "abandonada"
    async with httpx.AsyncClient(timeout=60) as client:
        for key in ("state", "log"):
            r = await client.get(f"{env('MCP_URL')}/admin/{st['sid']}/{key}")
            rec[key] = r.json() if r.status_code == 200 else None
    if isinstance(rec.get("log"), dict):
        rec["log"] = rec["log"].get("log") or rec["log"].get("entries") or []
    with open(env("OUT", "frontier.jsonl"), "a") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    STATE.unlink()
    print("OK, trucada desada.")


def main(argv):
    cmd, rest = argv[0], argv[1:]
    if cmd == "start":
        asyncio.run(start(rest[0], int(rest[1]) if len(rest) > 1 else 0))
    elif cmd == "tool":
        asyncio.run(tool(rest[0], rest[1] if len(rest) > 1 else "{}"))
    elif cmd == "say":
        asyncio.run(say(" ".join(rest)))
    elif cmd == "end":
        asyncio.run(end())
    else:
        sys.exit(f"unknown command {cmd}")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Exception as e:  # one readable line for the agent (the wrapper hides stderr); e.g. the simulator is down
        while isinstance(e, BaseExceptionGroup) and e.exceptions:
            e = e.exceptions[0]
        print(f"ERROR: {type(e).__name__}: {e}"[:300])
        sys.exit(1)
