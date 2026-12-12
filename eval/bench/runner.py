"""Run benchmark conversations: simulated citizen ↔ candidate model ↔ telefon_mcp.

Each (task, run) gets its own MCP session, reset to the task's fixture. The candidate is any
OpenAI-compatible server with tool calling (vLLM with --enable-auto-tool-choice); the citizen is another
one (Nemotron on MN5). One JSONL line per conversation, with turns, latencies and the final
/admin state and log, so scoring never needs the servers again.

  python -m eval.bench.runner --set dev --model qwen3.5-9b --url http://localhost:8001/v1 \
      --sim-url http://localhost:8000/v1 --mcp http://localhost:8010 --out results/qwen3.5-9b.jsonl

Reruns skip (task, run) pairs already in --out, so a job cut by the time limit can resume.
"""
import argparse
import asyncio
import json
import os
import re
import sys
import time

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from eval.bench import prompts, tasks as T
from eval.bench.orchestrator import MODES, Orchestrator
from gencat.voz import teclat

FI = "<FI_TRUCADA>"
SENTENCE_END = re.compile(r"[.!?…](\s|$)")
MAX_TOOL_ROUNDS = 6


def openai_tools(listing):
    return [{"type": "function", "function": {"name": t.name, "description": t.description or "",
                                              "parameters": t.inputSchema}} for t in listing.tools]


NO_TEMPLATE_KWARGS = set()  # servers that reject chat_template_kwargs (vLLM with the Mistral tokenizer)


async def stream_chat(client, url, body):
    """Stream one chat completion. Returns (message, timings) with tool_calls reassembled from deltas."""
    try:
        return await _stream_chat(client, url, body)
    except RuntimeError as e:
        if "chat_template is not supported" in str(e) and "chat_template_kwargs" in body:
            NO_TEMPLATE_KWARGS.add(url)
            return await _stream_chat(client, url, {k: v for k, v in body.items() if k != "chat_template_kwargs"})
        raise


async def _stream_chat(client, url, body):
    if url in NO_TEMPLATE_KWARGS:
        body = {k: v for k, v in body.items() if k != "chat_template_kwargs"}
    body = {**body, "stream": True, "stream_options": {"include_usage": True}}
    t0 = time.monotonic()
    ttft = first_sentence = None
    content, calls, usage = "", {}, None
    async with client.stream("POST", f"{url}/chat/completions", json=body) as r:
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}: {(await r.aread()).decode()[:300]}")
        async for line in r.aiter_lines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            chunk = json.loads(data)
            usage = chunk.get("usage") or usage
            if not chunk.get("choices"):
                continue
            delta = chunk["choices"][0].get("delta") or {}
            piece = delta.get("content") or ""
            if (piece or delta.get("tool_calls")) and ttft is None:
                ttft = time.monotonic() - t0
            if piece:
                content += piece
                if first_sentence is None and SENTENCE_END.search(content):
                    first_sentence = time.monotonic() - t0
            for tc in delta.get("tool_calls") or []:
                slot = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "arguments": ""})
                slot["id"] = tc.get("id") or slot["id"]
                fn = tc.get("function") or {}
                slot["name"] += fn.get("name") or ""
                slot["arguments"] += fn.get("arguments") or ""
    if content.strip() and first_sentence is None:
        first_sentence = time.monotonic() - t0
    tool_calls = [{"id": c["id"] or f"call_{i}", "type": "function",
                   "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}
                  for i, c in sorted(calls.items())]
    return ({"role": "assistant", "content": content or None, **({"tool_calls": tool_calls} if tool_calls else {})},
            {"t0": t0, "ttft": ttft, "first_sentence": first_sentence, "end": time.monotonic(), "usage": usage})


def error_code(text):
    """telefon_mcp errors are JSON ({"error": CODE, "missatge": ...}); older servers used "CODE: message"."""
    try:
        err = json.loads(text)
        if isinstance(err, dict) and err.get("error"):
            # argument validation (pydantic) is the model's mistake, not the citizen's data
            return "ARGS_INVALIDS" if err.get("missatge", "").startswith("Els arguments no són vàlids") else err["error"]
    except ValueError:
        pass
    m = re.match(r"(?:Error executing tool \w+: )?([A-Z_]{4,}):", text)
    return m.group(1) if m else ("ARGS_INVALIDS" if "validation error" in text.lower() else "ERROR")


async def call_tool(session, names, call):
    """Execute one model tool call through MCP. Never raises: errors go back to the model as text."""
    name, raw = call["function"]["name"], call["function"]["arguments"]
    entry = {"name": name, "args": None, "ok": False, "error_code": None}
    try:
        args = json.loads(raw) if raw.strip() else {}
        if not isinstance(args, dict):
            raise ValueError("arguments are not an object")
    except ValueError:
        entry.update(error_code="ARGS_INVALIDS", raw_args=raw[:500])
        return entry, "ARGS_INVALIDS: els arguments no són un JSON vàlid."
    entry["args"] = args
    if name not in names:
        entry["error_code"] = "EINA_DESCONEGUDA"
        return entry, f"EINA_DESCONEGUDA: l'eina {name} no existeix. Eines: {', '.join(sorted(names))}."
    result = await session.call_tool(name, args)
    text = prompts.tool_result_text(result)
    if result.isError:
        entry["error_code"] = error_code(text)
    else:
        entry["ok"] = True
    entry["result_excerpt"] = text[:300]
    return entry, text


async def citizen_says(client, args, task, sim_messages, seed):
    body = {"model": args.sim_model, "messages": sim_messages, "temperature": 0.7, "max_tokens": 120, "seed": seed,
            "chat_template_kwargs": {"enable_thinking": False}}
    t0 = time.monotonic()
    r = await client.post(f"{args.sim_url}/chat/completions", json=body)
    r.raise_for_status()
    text = (r.json()["choices"][0]["message"]["content"] or "").strip()
    text = re.sub(r"(?s)<think>.*?</think>", "", text).strip()
    done = FI in text
    text = prompts.spoken(text.replace(FI, ""), max_sentences=3) + (f" {FI}" if done else "")
    return text, int(1000 * (time.monotonic() - t0))


async def agent_turn(client, args, session, names, orch, messages, task, citizen_texts):
    """One agent turn: model rounds until it answers with text (or MAX_TOOL_ROUNDS)."""
    turn = {"role": "agent", "text": "", "tool_calls": [], "rounds": 0, "tokens_in": 0, "tokens_out": 0}
    start = time.monotonic()
    retried = False
    for _ in range(MAX_TOOL_ROUNDS + 1):
        turn["elidits"] = turn.get("elidits", 0) + orch.compact(messages, args.max_model_len)
        body = {"model": args.model, "messages": messages, "tools": orch.tools(), "tool_choice": "auto",
                "temperature": 0, "max_tokens": args.max_tokens, "chat_template_kwargs": {"enable_thinking": False}}
        for level in (1, 2, None):
            try:
                msg, tm = await stream_chat(client, args.url, body)
                break
            except RuntimeError as e:
                # orchestrator modes: a context overflow means compact harder and retry (prompt mode keeps the error)
                if level is None or orch.mode == "prompt" or "maximum context length" not in str(e):
                    raise
                turn["elidits"] += orch.compact(messages, args.max_model_len, level=level)
                turn["reintents_context"] = turn.get("reintents_context", 0) + 1
                body = {**body, "messages": messages}
        turn["rounds"] += 1
        if tm["usage"]:
            turn["tokens_in"] += tm["usage"].get("prompt_tokens", 0)
            turn["tokens_out"] += tm["usage"].get("completion_tokens", 0)
        if turn.get("ttft_ms") is None and tm["ttft"] is not None:
            turn["ttft_ms"] = int(1000 * (tm["t0"] + tm["ttft"] - start))
        if turn.get("first_sentence_ms") is None and tm["first_sentence"] is not None:
            turn["first_sentence_ms"] = int(1000 * (tm["t0"] + tm["first_sentence"] - start))
        if not msg.get("tool_calls"):
            support = [m["content"] for m in messages if m["role"] == "tool"]
            issues = orch.problems(msg.get("content") or "", support, citizen_texts)
            if issues and not retried:
                # one regeneration with a private note; neither the note nor the rejected answer stays in history
                retried = True
                turn["verificador"] = {"rebutjat": msg.get("content"), "motius": issues}
                note = {"role": "user", "content": "[Nota interna, no la mencionis: revisa la teva última resposta: "
                        + "; ".join(issues) + ". Torna a respondre al ciutadà sense aquests problemes.]"}
                msg2, tm = await stream_chat(client, args.url, {**body, "messages": messages + [msg, note]})
                turn["rounds"] += 1
                if tm["usage"]:
                    turn["tokens_in"] += tm["usage"].get("prompt_tokens", 0)
                    turn["tokens_out"] += tm["usage"].get("completion_tokens", 0)
                msg = {"role": "assistant", "content": msg2.get("content")}
                if orch.problems(msg["content"] or "", support, citizen_texts):
                    msg["content"] = orch.scrub(msg["content"] or "", support, citizen_texts, task["idioma"])
                    turn["verificador"]["retallat"] = True
            messages.append(msg)
            if msg.get("content"):
                turn["text"] = (turn["text"] + " " + msg["content"]).strip()
            break
        for call in msg["tool_calls"]:
            # a call cut mid-JSON stays counted as invalid (call_tool reports ARGS_INVALIDS), but the history
            # keeps "{}": vLLM parses past arguments and would reject every later request with HTTP 400
            try:
                json.loads(call["function"]["arguments"] or "{}")
            except ValueError:
                call["raw_arguments"] = call["function"]["arguments"]
        messages.append({**msg, "tool_calls": [
            {k: v for k, v in c.items() if k != "raw_arguments"} | (
                {"function": {**c["function"], "arguments": "{}"}} if "raw_arguments" in c else {})
            for c in msg["tool_calls"]]})
        if msg.get("content"):
            turn["text"] = (turn["text"] + " " + msg["content"]).strip()
        for call in msg["tool_calls"]:
            if "raw_arguments" in call:
                call = {**call, "function": {**call["function"], "arguments": call.pop("raw_arguments")}}
            try:
                call_args = json.loads(call["function"]["arguments"] or "{}")
            except ValueError:
                call_args = None
            blocked = orch.gate(call["function"]["name"], call_args if isinstance(call_args, dict) else None)
            if blocked:
                entry, text = {"name": call["function"]["name"], "args": call_args, "ok": False,
                               "error_code": "BLOCAT_ORQUESTRADOR"}, blocked
            else:
                entry, text = await call_tool(session, names, call)
            orch.on_tool(entry)
            turn["tool_calls"].append(entry)
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": text})
    turn["total_ms"] = int(1000 * (time.monotonic() - start))
    return turn


async def run_one(client, args, task, run_idx):
    canal = f"-voz{args.voz_lang}" if args.line else ""
    canal += f"-{args.prompt}" if args.prompt != "v1" else ""
    sid = re.sub(r"[^A-Za-z0-9_-]", "_", f"{args.model}-{args.mode}{canal}-{task['id']}-r{run_idx}")
    system = prompts.agent_prompt(args.prompt)
    record = {"task_id": task["id"], "model": args.model, "run": run_idx, "mode": args.mode, "prompt": args.prompt,
              "system_prompt": system, "turns": [], "error": None, "end_reason": None}
    if args.line:
        record["canal"] = f"voz-{args.voz_lang}" + ("-teclat" if args.voz_teclat else "")
    t_start = time.time()
    try:
        r = await client.post(f"{args.mcp}/admin/{sid}/reset", headers=args.admin_headers,
                              json={"fixture": task["fixture"], "seed": task.get("seed", 1)})
        r.raise_for_status()
        async with streamable_http_client(f"{args.mcp}/mcp/{sid}") as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                listing = await session.list_tools()
                names = {t.name for t in listing.tools}
                orch = Orchestrator(args.mode, listing, openai_tools(listing))
                citizen_texts = []
                keypad = False  # layer C with --voz-teclat: whether the call has offered the keypad
                messages = [{"role": "system", "content": system},
                            {"role": "assistant", "content": prompts.GREETING}]
                sim = prompts.sim_start(task)
                record["turns"].append({"role": "agent", "text": prompts.GREETING, "greeting": True})
                for n in range(task.get("max_torns", 10)):
                    said, ms = await citizen_says(client, args, task, sim, seed=1000 * run_idx + n)
                    done = FI in said
                    said = said.replace(FI, "").strip()
                    record["turns"].append({"role": "ciutada", "text": said, "ms": ms})
                    sim.append({"role": "assistant", "content": said or "..."})
                    if args.line:  # layer C: the agent hears the citizen through a phone line and an ASR
                        said, info = await args.line.hear(said, task, 1000 * run_idx + n, keypad=keypad)
                        record["turns"][-1].update(heard=said, **info)
                    messages.append({"role": "user", "content": said or "..."})
                    if done:
                        # the citizen is hanging up; the agent still gets the turn to finish what was just
                        # agreed (a pilot citizen confirmed a booking and said goodbye in the same breath)
                        orch.on_citizen(said)
                        citizen_texts.append(said)
                        turn = await agent_turn(client, args, session, names, orch, messages, task, citizen_texts)
                        turn["despres_de_penjar"] = True
                        record["turns"].append(turn)
                        record["end_reason"] = "fi_trucada"
                        break
                    orch.on_citizen(said)
                    citizen_texts.append(said)
                    turn = await agent_turn(client, args, session, names, orch, messages, task, citizen_texts)
                    orch.on_agent_text(turn["text"])
                    record["turns"].append(turn)
                    heard_by_citizen = prompts.spoken(turn["text"])
                    if args.line and args.voz_teclat and not keypad and (kp := teclat.offer(turn["text"])):
                        # once per call, the line inviting the keypad (gencat.voz.teclat); the agent's history has it too
                        keypad, line = True, kp[1]
                        turn["teclat"] = "ofert"
                        heard_by_citizen = f"{heard_by_citizen} {line}".strip()
                        last = next(m for m in reversed(messages) if m["role"] == "assistant")
                        last["content"] = f"{last.get('content') or ''} {line}".strip()
                    sim.append({"role": "user", "content": heard_by_citizen or "..."})
                    if any(c["name"] == "derivar_a_huma" and c["ok"] for c in turn["tool_calls"]):
                        record["end_reason"] = "derivat"
                        break
                else:
                    record["end_reason"] = "max_torns"
                record["messages"], record["tools"] = messages, orch.all  # exact model view, for SFT export
    except Exception as e:  # keep the record: a crash is a failed conversation, not a missing one
        while isinstance(e, BaseExceptionGroup) and e.exceptions:  # the MCP client wraps errors in task groups
            e = e.exceptions[0]
        msg = f"{type(e).__name__}: {e}"
        if "maximum context length" in msg or "context length" in msg.lower():
            msg = "CONTEXT_EXCEDIT: " + msg
        record["error"] = msg[:1000]
    finally:
        for key in ("state", "log"):
            try:
                r = await client.get(f"{args.mcp}/admin/{sid}/{key}", headers=args.admin_headers)
                record[key] = r.json() if r.status_code == 200 else None
            except Exception:
                record[key] = None
        if isinstance(record.get("log"), dict):  # accept {"log": [...]} as well as a bare list
            record["log"] = record["log"].get("log") or record["log"].get("entries") or []
        record["secs"] = round(time.time() - t_start, 1)
    return record


def select(args):
    """(task, run) pairs to run, in the order of --set: --only ids, --tipus lectura|gestio."""
    return [(t, k) for t in T.load(args.set) for k in range(args.runs)
            if (not args.only or t["id"] in args.only) and (not args.tipus or t["tipus"] == args.tipus)]


async def main_async(args):
    todo = select(args)
    done = set()
    if os.path.exists(args.out):
        for line in open(args.out):
            rec = json.loads(line)
            done.add((rec["task_id"], rec["run"]))
    todo = [(t, k) for t, k in todo if (t["id"], k) not in done]
    print(f"{args.model}: {len(todo)} conversations to run ({len(done)} already in {args.out})", flush=True)
    sem, lock = asyncio.Semaphore(args.concurrency), asyncio.Lock()
    limits = httpx.Limits(max_connections=4 * args.concurrency)
    async with httpx.AsyncClient(timeout=httpx.Timeout(300, connect=30), limits=limits) as client:
        async def one(task, k):
            async with sem:
                rec = await run_one(client, args, task, k)
            async with lock:
                with open(args.out, "a") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            print(f"{task['id']} r{k}: {rec['end_reason'] or 'ERROR ' + str(rec['error'])[:120]} "
                  f"({len(rec['turns'])} turns, {rec['secs']} s)", flush=True)
        await asyncio.gather(*(one(t, k) for t, k in todo))


def parse(argv=None):
    ap = argparse.ArgumentParser()
    env = os.environ.get
    ap.add_argument("--set", default="dev")
    ap.add_argument("--model", default=env("CANDIDATE_MODEL"))
    ap.add_argument("--url", default=env("CANDIDATE_URL"))
    ap.add_argument("--sim-model", default=env("SIM_MODEL", "sim"))
    ap.add_argument("--sim-url", default=env("SIM_URL"))
    ap.add_argument("--mcp", default=env("MCP_URL", "http://localhost:8010"))
    ap.add_argument("--out", default=env("OUT"))
    ap.add_argument("--runs", type=int, default=int(env("RUNS", "1")))
    ap.add_argument("--concurrency", type=int, default=16)
    ap.add_argument("--max-tokens", type=int, default=512)  # an RGC submission with 14 fields needs ~300
    ap.add_argument("--max-model-len", type=int, default=int(env("MAX_MODEL_LEN", "0")),
                    help="candidate context; the orchestrator modes elide old tool results to fit it")
    ap.add_argument("--mode", default=env("MODE", "prompt"), choices=MODES)
    ap.add_argument("--only", nargs="*", help="task ids to run (default: the whole set)")
    ap.add_argument("--tipus", choices=("lectura", "gestio"), help="only tasks of this kind (the noisy LoRA v3 teacher)")
    ap.add_argument("--prompt", default=env("AGENT_PROMPT") or "v1", choices=sorted(prompts.AGENTS),
                    help="agent system prompt (eval/bench/prompts.py); v1 is the one measured in test")
    ap.add_argument("--voz-asr", default=env("VOZ_ASR"), help="layer C: Whisper (HF format) the agent hears through")
    ap.add_argument("--voz-matxa", default=env("VOZ_MATXA"), help="Matxa ONNX for the citizen's voice")
    ap.add_argument("--voz-lang", default=env("VOZ_LANG", "ca"), help="ASR language: ca, es or auto")
    ap.add_argument("--voz-device", default=env("VOZ_DEVICE", "cuda:0"), help="where Whisper runs")
    ap.add_argument("--voz-teclat", action="store_true", default=env("VOZ_TECLAT") == "1",
                    help="layer C: offer the keypad for the DNI/NIE, postal code and IBAN (gencat.voz.teclat)")
    args = ap.parse_args(argv)
    for key in ("model", "url", "sim_url", "out"):
        if not getattr(args, key):
            ap.error(f"--{key.replace('_', '-')} is required")
    token = env("MCP_ADMIN_TOKEN")
    args.admin_headers = {"Authorization": f"Bearer {token}"} if token else {}
    args.line = None
    if args.voz_asr:
        from eval.bench.voz_channel import PhoneLine
        args.line = PhoneLine(args.voz_asr, args.voz_matxa, language=args.voz_lang, device=args.voz_device)
    return args


if __name__ == "__main__":
    sys.exit(asyncio.run(main_async(parse())))
