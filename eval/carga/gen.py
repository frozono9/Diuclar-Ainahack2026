"""Load generator: N simultaneous synthetic calls against the real LLM, ASR and TTS servers.

Each call replays a real layer C call (eval/carga/perfil.py) at its real pace:

  greeting → TTS
  per citizen turn:
    wait until Digui's audio has played, then the citizen's speech time (audio_s from the trace)
    end of speech: the turn's audio (8 kHz phone channel, sent at 16 kHz as the pipeline does) → ASR
    the agent's rounds, as VoiceAgent runs them (gencat/voz/agent.py): streamed LLM call with the trace's history
      and the tools of the current phase (Orchestrator), each complete sentence checked by the verificador and sent
      to the TTS; a failing first sentence regenerates once with the same note; before the first tool, the filler.
      What goes into history is the trace's (assistant message and tool results), so the MCP is not needed and every
      call follows its real path. The MCP's own latency (log "ms") is waited for.
    the call's TTS is sequential, like Pipecat's: the first audio is the first byte of the first sentence

Measured per turn: end of speech → first audio (the SLO), → first non-filler audio, ASR latency; per LLM request:
TTFT, first complete sentence, tokens, decode speed; per sentence: TTS time to first audio. Per step: GPU memory and
utilisation (nvidia-smi) and vLLM's own counters (KV cache use, waiting requests, preemptions, speculative tokens).

Not simulated: VAD/turn detection (a fixed wait after the end of speech, the same at any load), the phone network,
barge-in, and the citizen's thinking time (zero: a conservative, denser load).

    python -m eval.carga.gen --label a100-base --ladder 1,2,4,8,16,24,32 --profiles P --clips C \
        --llm-url http://127.0.0.1:8000/v1 --asr-url http://127.0.0.1:8001 --tts-url http://127.0.0.1:8002
    python -m eval.carga.gen --label a100-base-soak --soak 600 --n 16 ...
"""
import argparse
import asyncio
import gzip
import json
import pathlib
import random
import re
import shutil
import time
from types import SimpleNamespace

import httpx
import numpy as np

from eval.bench import prompts
from eval.bench.orchestrator import SAFE, Orchestrator
from eval.carga import perfil, stats
from gencat.voz.agent import FILLER, NOTE, SENTENCE_END
from gencat.voz.normalitzador import dir_en_veu

MAX_MODEL_LEN = 8192
MAX_TOKENS = 512
CHARS_PER_S = 14.0  # Matxa's speaking rate (elia), used only without a TTS server; clips.py measures it
now = time.monotonic


# ------------------------------------------------------------------------------------------------ stage clients

class Clips:
    """Citizen audio for the ASR: phone-channel clips (eval/carga/clips.py), picked by the nearest duration."""

    def __init__(self, path=None, seconds=(2, 5, 10, 20, 30)):
        self.chars_per_s = CHARS_PER_S
        if path:
            z = np.load(path)
            self.audio = [z[f"clip{i}"] for i in range(int(z["n"]))]
            if "meta" in z:  # Matxa's measured speaking rate (clips.py), for the playback time without a TTS
                self.chars_per_s = json.loads(str(z["meta"])).get("agent_chars_per_s") or CHARS_PER_S
        else:  # tests: noise of the right length, no model needed
            rng = np.random.default_rng(0)
            self.audio = [(rng.normal(0, 3000, int(s * 16000))).astype("<i2") for s in seconds]
        self.durs = np.array([len(a) / 16000 for a in self.audio])

    def nearest(self, seconds):
        return self.audio[int(np.argmin(np.abs(self.durs - seconds)))].tobytes()


class Env:
    """The three servers and the knobs of a run."""

    def __init__(self, llm_url, model, asr_url=None, tts_url=None, clips=None, time_scale=1.0, language="ca",
                 timeout=60.0, early_filler=True):
        self.early_filler = early_filler  # the filler at the first token of a tool call (VoiceAgent since 28/11)
        self.llm_url, self.model, self.asr_url, self.tts_url = llm_url.rstrip("/"), model, asr_url, tts_url
        self.clips = clips or Clips()
        self.time_scale, self.language = time_scale, language
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=5),
                                        limits=httpx.Limits(max_connections=2000, max_keepalive_connections=500))

    async def close(self):
        await self.client.aclose()

    async def asr(self, pcm16):
        t0 = now()
        r = await self.client.post(f"{self.asr_url}/transcribe", params={"language": self.language}, content=pcm16)
        r.raise_for_status()
        return 1000 * (now() - t0)

    async def tts(self, text):
        """(ms to the first audio byte, seconds of audio). Streams, so a TTS that sends audio early is measured early."""
        if not self.tts_url:
            return 0.0, len(text) / self.clips.chars_per_s
        t0, first, n = now(), None, 0
        async with self.client.stream("POST", f"{self.tts_url}/tts", json={"text": text}) as r:
            if r.status_code != 200:
                raise RuntimeError(f"TTS HTTP {r.status_code}")
            rate = int(r.headers.get("x-sample-rate", "22050"))
            async for chunk in r.aiter_bytes():
                if chunk and first is None:
                    first = now()
                n += len(chunk)
        return 1000 * ((first or now()) - t0), n / 2 / rate


async def llm_round(env, body, on_sentence, on_tool_start=None):
    """One streamed chat completion. on_sentence(text) → "stop" aborts the stream (the verificador's regeneration);
    on_tool_start() at the first token of a tool call, after any pending text was given as a sentence.

    Same sentence split as gencat.voz.agent.stream_sentences, with timestamps."""
    body = {**body, "stream": True, "stream_options": {"include_usage": True}}
    t0 = now()
    out = {"ttft_ms": None, "first_sentence_ms": None, "tokens_in": 0, "tokens_out": 0, "tool_call": False,
           "aborted": False, "sentences": 0}
    pending, usage, t_first = "", None, None
    async with env.client.stream("POST", f"{env.llm_url}/chat/completions", json=body) as r:
        if r.status_code != 200:
            text = (await r.aread()).decode()[:300]
            raise RuntimeError(f"HTTP {r.status_code}: {text}")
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
            if (piece or delta.get("tool_calls")) and t_first is None:
                t_first = now()
                out["ttft_ms"] = 1000 * (t_first - t0)
            if delta.get("tool_calls") and not out["tool_call"]:
                out["tool_call"] = True
                out["tool_start_ms"] = 1000 * (now() - t0)
                if pending.strip():
                    out["sentences"] += 1
                    if out["first_sentence_ms"] is None:
                        out["first_sentence_ms"] = out["tool_start_ms"]
                    await on_sentence(pending.strip())
                    pending = ""
                if on_tool_start:
                    await on_tool_start()
            if piece:
                pending += piece
                while m := SENTENCE_END.search(pending):
                    s = pending[:m.start() + 1].strip()
                    pending = pending[m.end():]
                    if s:
                        if out["first_sentence_ms"] is None:
                            out["first_sentence_ms"] = 1000 * (now() - t0)
                        out["sentences"] += 1
                        if await on_sentence(s) == "stop":
                            out["aborted"] = True
                            break
                if out["aborted"]:
                    break
        if pending.strip() and not out["aborted"]:
            if out["first_sentence_ms"] is None:
                out["first_sentence_ms"] = 1000 * (now() - t0)
            out["sentences"] += 1
            await on_sentence(pending.strip())
    out["dur_ms"] = 1000 * (now() - t0)
    if usage:
        out["tokens_in"], out["tokens_out"] = usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)
    if out["ttft_ms"] is not None and out["tokens_out"] > 1:
        decode_s = (out["dur_ms"] - out["ttft_ms"]) / 1000
        out["decode_tok_s"] = (out["tokens_out"] - 1) / decode_s if decode_s > 0 else None
    return out


# ------------------------------------------------------------------------------------------------ one call

def listing_of(tools):
    """What Orchestrator needs from an MCP listing, rebuilt from the trace's OpenAI tool list."""
    return SimpleNamespace(tools=[SimpleNamespace(name=t["function"]["name"], meta=None, annotations=None)
                                  for t in tools])


class Call:
    def __init__(self, prof, env, slot):
        self.prof, self.env, self.slot = prof, env, slot
        self.orch = Orchestrator("verificador", listing_of(prof["tools"]), prof["tools"])
        self.history = [dict(prof["system"]), dict(prof["greeting"])]
        self.citizen_texts = []
        self.queue = asyncio.Queue()
        self.play_end = now()
        self.requests = []  # bodies sent, for tests

    # ---- speech out: one TTS at a time per call, played back to back
    async def _tts_worker(self):
        while True:
            item = await self.queue.get()
            try:
                if item is None:
                    return
                text, rec, filler = item
                t_req = now()
                try:
                    ttfa_ms, audio_s = await self.env.tts(text)
                except Exception as e:  # noqa: BLE001 - counted, the call goes on
                    rec["errors"].append(f"tts: {type(e).__name__}: {str(e)[:120]}")
                    continue
                start = max(t_req + ttfa_ms / 1000, self.play_end)
                self.play_end = start + audio_s * self.env.time_scale
                rec["tts"].append({"ttfa_ms": ttfa_ms, "audio_s": audio_s, "filler": filler})
                if rec.get("first_audio") is None:
                    rec["first_audio"] = start
                if not filler and rec.get("first_answer") is None:
                    rec["first_answer"] = start
            finally:
                self.queue.task_done()

    def say(self, text, rec, filler=False):
        if not filler:
            rec["text"].append(text)
        self.queue.put_nowait((dir_en_veu(text, "ca"), rec, filler))

    # ---- one agent round, as VoiceAgent._round
    async def _round(self, body, rec, regenerate_ok):
        said_before = bool(rec["text"])
        said, result = [], {}
        support = [m["content"] for m in self.history if m["role"] == "tool"]

        async def on_sentence(s):
            issues = self.orch.problems(s, support, self.citizen_texts)
            if issues and regenerate_ok and not said_before and not said:
                result["regenerate"] = issues
                return "stop"
            if issues:
                rec["dropped"] += 1
                return None
            said.append(s)
            self.say(s, rec)
            return None

        async def on_tool_start():
            if self.env.early_filler and not rec["text"] and not rec["filler_said"]:
                rec["filler_said"] = True
                self.say(FILLER["ca"], rec, filler=True)

        self.requests.append(body)
        out = await llm_round(self.env, body, on_sentence, on_tool_start)
        rec["llm"].append(out)
        return result

    def _body(self):
        return {"model": self.env.model, "messages": self.history, "tools": self.orch.tools(), "tool_choice": "auto",
                "temperature": 0, "max_tokens": MAX_TOKENS, "chat_template_kwargs": {"enable_thinking": False}}

    async def _round_with_retries(self, rec, regenerate_ok):
        self.orch.compact(self.history, MAX_MODEL_LEN)
        for level in (1, 2, None):
            try:
                return await self._round(self._body(), rec, regenerate_ok)
            except RuntimeError as e:
                if level is None or "maximum context length" not in str(e):
                    raise
                rec["context_retries"] += 1
                self.orch.compact(self.history, MAX_MODEL_LEN, level=level)

    async def turn(self, k, t, rec):
        """Answer citizen turn k (its speech has just ended)."""
        if t["audio_s"] is not None:
            try:
                rec["asr_ms"] = await self.env.asr(self.env.clips.nearest(t["audio_s"]))
            except Exception as e:  # noqa: BLE001
                rec["errors"].append(f"asr: {type(e).__name__}: {str(e)[:120]}")
        heard = t["heard"]
        self.orch.on_citizen(heard)
        self.citizen_texts.append(heard)
        self.history.append({"role": "user", "content": heard})
        regenerate_ok = True
        try:
            for r in t["rounds"]:
                out = await self._round_with_retries(rec, regenerate_ok)
                if out and "regenerate" in out:
                    regenerate_ok = False
                    rec["regenerated"] = True
                    note = {"role": "user", "content": NOTE.format(issues="; ".join(out["regenerate"]))}
                    body = self._body()
                    await self._round({**body, "messages": self.history + [note]}, rec, regenerate_ok=False)
                msg = {k2: v for k2, v in r["assistant"].items()}
                self.history.append(msg)
                if msg.get("tool_calls"):
                    if not rec["text"] and not rec["filler_said"]:  # the late filler (VoiceAgent before 28/11)
                        rec["filler_said"] = True
                        self.say(FILLER["ca"], rec, filler=True)
                    for tool in r["tools"]:
                        await asyncio.sleep(tool["ms"] / 1000)
                        self.history.append({"role": "tool", "tool_call_id": tool["tool_call_id"],
                                             "content": tool["content"]})
                        self.orch.on_tool({"name": tool["name"], "ok": tool["ok"]})
        except Exception as e:  # noqa: BLE001 - an LLM error: the call says the safe line, as the pipeline does
            rec["errors"].append(f"llm: {type(e).__name__}: {str(e)[:160]}")
        if not rec["text"]:
            self.say(SAFE["ca"], rec)
        self.orch.on_agent_text(" ".join(rec["text"]))
        await self.queue.join()
        rec["done"] = True

    def fast_forward(self, k):
        """Enter the call at turn k, as if turns 0..k-1 had happened: the trace's history and the orchestrator's
        phases up to there. Used for the first call of each slot, so a short step sees every stage of a call and
        not only first turns."""
        for t in self.prof["turns"][:k]:
            self.orch.on_citizen(t["heard"])
            self.citizen_texts.append(t["heard"])
            self.history.append({"role": "user", "content": t["heard"]})
            for r in t["rounds"]:
                self.history.append(dict(r["assistant"]))
                for tool in r["tools"]:
                    self.history.append({"role": "tool", "tool_call_id": tool["tool_call_id"],
                                         "content": tool["content"]})
                    self.orch.on_tool({"name": tool["name"], "ok": tool["ok"]})
            self.orch.on_agent_text(t["rounds"][-1]["assistant"].get("content") or "")
        self.orch.compact(self.history, MAX_MODEL_LEN)

    async def warm(self):
        """One 1-token request with the history so far: in a live call the previous turn left it in the prefix
        cache. Not measured; its errors are ignored."""
        try:
            body = {**self._body(), "max_tokens": 1}
            await self.env.client.post(f"{self.env.llm_url}/chat/completions", json=body)
        except Exception:  # noqa: BLE001
            pass

    async def run(self, deadline, turns_out, calls_out, t_origin, start_turn=0):
        """deadline: an object with .t (when the step stops taking turns) and .final (it will not move again);
        a plain number works too."""
        if not hasattr(deadline, "t"):
            deadline = Deadline(deadline, final=True)
        worker = asyncio.create_task(self._tts_worker())
        t_call = now()
        warm = None
        if start_turn:
            self.fast_forward(start_turn)
            warm = asyncio.create_task(self.warm())
        else:
            greet = new_record(self, -1, t_call, t_origin)
            self.say(prompts.GREETING, greet)
            await self.queue.join()
        complete = True
        try:
            for k, t in enumerate(self.prof["turns"]):
                if k < start_turn:
                    continue
                end_speech = max(now(), self.play_end) + perfil.speech_s(t) * self.env.time_scale
                while end_speech > deadline.t and not deadline.final:  # the step may still be extended
                    await asyncio.sleep(min(1.0, max(0.05, deadline.t - now())))
                if end_speech > deadline.t:
                    complete = False
                    break
                await asyncio.sleep(max(0.0, end_speech - now()))
                rec = new_record(self, k, end_speech, t_origin)
                rec["typed_only"] = t["audio_s"] is None
                turns_out.append(rec)
                await self.turn(k, t, rec)
            if complete:
                await asyncio.sleep(max(0.0, self.play_end - now()))
                calls_out.append({"call": self.prof["id"], "slot": self.slot, "dur_s": self.play_end - t_call,
                                  "turns": len(self.prof["turns"]), "from_turn": start_turn})
        finally:
            if warm is not None:
                warm.cancel()
            self.queue.put_nowait(None)
            await asyncio.wait([worker], timeout=1)
            worker.cancel()


class Deadline:
    def __init__(self, t, final=False):
        self.t, self.final = t, final


def new_record(call, k, t_end, t_origin):
    return {"call": call.prof["id"], "slot": call.slot, "turn": k, "t_end": t_end, "t": t_end - t_origin,
            "asr_ms": None, "llm": [], "tts": [], "text": [], "errors": [], "dropped": 0, "regenerated": False,
            "context_retries": 0, "first_audio": None, "first_answer": None, "done": False, "filler_said": False}


# ------------------------------------------------------------------------------------------------ GPU and vLLM sampling

class Sampler:
    """nvidia-smi every second and vLLM's /metrics every 2 s, while a step runs."""

    COUNTERS = ("vllm:num_preemptions_total", "vllm:spec_decode_num_accepted_tokens_total",
                "vllm:spec_decode_num_draft_tokens_total", "vllm:prompt_tokens_total", "vllm:generation_tokens_total",
                "vllm:prefix_cache_hits_total", "vllm:prefix_cache_queries_total")
    GAUGES = ("vllm:kv_cache_usage_perc", "vllm:gpu_cache_usage_perc", "vllm:num_requests_waiting",
              "vllm:num_requests_running")

    def __init__(self, env):
        self.env = env
        self.gpu, self.metrics, self.tasks = [], [], []

    async def _nvidia(self):
        if not shutil.which("nvidia-smi"):
            return
        proc = await asyncio.create_subprocess_exec(
            "nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits",
            "-lms", "1000", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            while line := await proc.stdout.readline():
                try:
                    used, total, util = (float(x) for x in line.decode().split(",")[:3])
                    self.gpu.append({"mem_used_mib": used, "mem_total_mib": total, "util": util})
                except ValueError:
                    pass
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()

    async def scrape(self):
        base = re.sub(r"/v1/?$", "", self.env.llm_url)
        try:
            r = await self.env.client.get(f"{base}/metrics", timeout=5)
        except Exception:  # noqa: BLE001
            return None
        if r.status_code != 200:
            return None
        vals = {}
        for line in r.text.splitlines():
            if line.startswith("#"):
                continue
            name = line.split("{")[0].split(" ")[0]
            if name in self.COUNTERS or name in self.GAUGES:
                try:
                    vals[name] = vals.get(name, 0.0) + float(line.rsplit(" ", 1)[1])
                except ValueError:
                    pass
        return vals

    async def _vllm(self):
        while True:
            if (v := await self.scrape()) is not None:
                self.metrics.append(v)
            await asyncio.sleep(2)

    def start(self):
        self.tasks = [asyncio.create_task(self._nvidia()), asyncio.create_task(self._vllm())]

    async def stop(self):
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if (v := await self.scrape()) is not None:
            self.metrics.append(v)

    def summary(self):
        out = {}
        if self.gpu:
            out["gpu_mem_max_gib"] = max(g["mem_used_mib"] for g in self.gpu) / 1024
            out["gpu_mem_total_gib"] = self.gpu[0]["mem_total_mib"] / 1024
            out["gpu_util_mean"] = sum(g["util"] for g in self.gpu) / len(self.gpu)
        if self.metrics:
            first, last = self.metrics[0], self.metrics[-1]
            for name in self.COUNTERS:
                if name in last:
                    out[name.split(":")[1]] = last[name] - first.get(name, 0.0)
            for name in self.GAUGES:
                xs = [m[name] for m in self.metrics if name in m]
                if xs:
                    out[name.split(":")[1] + "_max"] = max(xs)
            draft = out.get("spec_decode_num_draft_tokens_total")
            if draft:
                out["spec_acceptance"] = out.get("spec_decode_num_accepted_tokens_total", 0) / draft
            if out.get("prefix_cache_queries_total"):
                out["prefix_cache_hit_rate"] = out.get("prefix_cache_hits_total", 0) / out["prefix_cache_queries_total"]
        return out


# ------------------------------------------------------------------------------------------------ steps and the ladder

def summarise(n, turns, calls, window_s, sampler_summary, in_window):
    measured = [t for t in turns if in_window(t)]
    unfinished = [t for t in measured if not t["done"]]
    ok = [t for t in measured if t["done"] and not t["errors"]]
    errors = sum(len(t["errors"]) for t in measured) + len(unfinished)
    rounds = [r for t in measured for r in t["llm"]]
    first_rounds = [t["llm"][0] for t in measured if t["llm"]]
    tts = [x for t in measured for x in t["tts"]]
    e2e = [1000 * (t["first_audio"] - t["t_end"]) for t in ok if t["first_audio"] is not None]
    answer = [1000 * (t["first_answer"] - t["t_end"]) for t in ok if t["first_answer"] is not None]
    samples = [e for t in measured for e in t["errors"]][:5] + (["unfinished turn at the end of the step"]
                                                                  if unfinished else [])
    return {
        "n": n, "turns": len(measured), "errors": errors, "error_samples": samples,
        "e2e_ms": stats.describe(e2e),
        "e2e_tool_turns_ms": stats.describe([1000 * (t["first_audio"] - t["t_end"]) for t in ok
                                             if t["first_audio"] is not None and any(x["filler"] for x in t["tts"])]),
        "first_answer_ms": stats.describe(answer),
        "asr_ms": stats.describe([t["asr_ms"] for t in measured]),
        "llm_ttft_ms": stats.describe([r["ttft_ms"] for r in rounds]),
        "llm_ttft_first_round_ms": stats.describe([r["ttft_ms"] for r in first_rounds]),
        "llm_first_sentence_ms": stats.describe([r["first_sentence_ms"] for r in rounds]),
        "llm_decode_tok_s": stats.describe([r.get("decode_tok_s") for r in rounds]),
        "llm_tokens_in": stats.describe([r["tokens_in"] for r in rounds]),
        "llm_requests": len(rounds),
        "out_tok_s": sum(r["tokens_out"] for r in rounds) / window_s,
        "tts_ttfa_ms": stats.describe([x["ttfa_ms"] for x in tts]),
        "regenerated_turns": sum(1 for t in measured if t["regenerated"]),
        "context_retries": sum(t["context_retries"] for t in measured),
        "calls_completed": len(calls),
        "call_s": stats.describe([c["dur_s"] for c in calls if not c.get("from_turn")]),
        **sampler_summary,
    }


def profile_cycle(profiles, seed):
    rng = random.Random(seed)
    while True:
        order = list(profiles)
        rng.shuffle(order)
        yield from order


async def run_step(env, profiles, n, ramp_s, window_s, drain_s=60.0, seed=0, raw=None, mid_call=True,
                   min_turns=stats.MIN_TURNS, max_window_s=600.0):
    """N calls in progress for ramp + window seconds. Calls start staggered over the ramp; a call that ends is
    replaced by the next profile. Turns whose speech ends inside the window are measured. mid_call: each slot's
    first call is entered at a random turn, so the window sees every stage of a call.

    The window grows by 30 s at a time until it holds min_turns turns (at most max_window_s): with 1 or 2 calls,
    2 minutes give only a handful of turns, too few for a p95."""
    t0 = now()
    measure_from = t0 + ramp_s
    deadline = Deadline(measure_from + window_s)
    turns, calls = [], []
    sampler = Sampler(env)
    sampler.start()

    step_s = min(30.0, window_s / 4)  # extension step; decided this long before the deadline

    async def extend():
        while True:
            await asyncio.sleep(max(0.0, deadline.t - step_s / 2 - now()))
            measured = sum(1 for t in turns if t["turn"] >= 0 and t["t_end"] >= measure_from)
            if measured < min_turns and deadline.t + step_s <= measure_from + max(window_s, max_window_s):
                deadline.t += step_s
            else:
                deadline.final = True
                return

    async def slot(i):
        await asyncio.sleep(i * ramp_s / n)
        rng = random.Random(seed * 1000 + i)
        profs = profile_cycle(profiles, seed * 1000 + i)
        start_turn = None
        while now() < deadline.t:
            prof = next(profs)
            # the slot's first call is entered at a random turn (fast_forward); the next ones start from the greeting
            start_turn = rng.randrange(len(prof["turns"])) if start_turn is None and mid_call else 0
            calls_before = len(calls)
            await Call(prof, env, i).run(deadline, turns, calls, t0, start_turn=start_turn)
            if len(calls) == calls_before:  # the call did not finish inside the step
                break

    tasks = [asyncio.create_task(slot(i)) for i in range(n)]
    await extend()
    _, pending = await asyncio.wait(tasks, timeout=max(0.0, deadline.t - now()) + drain_s)
    for p in pending:
        p.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await sampler.stop()
    stop_at, window_s = deadline.t, deadline.t - measure_from
    in_window = lambda t: t["turn"] >= 0 and measure_from <= t["t_end"] <= stop_at  # noqa: E731
    if raw is not None:
        for t in turns:
            raw.append({k: v for k, v in t.items() if k not in ("text",)} | {"n": n, "in_window": in_window(t)})
    return {**summarise(n, turns, calls, window_s, sampler.summary(), in_window), "window_s": window_s}, turns


def drift(turns, window_from, bin_s=60.0):
    """p95 of end of speech → first audio per bin of `bin_s` seconds from `window_from` (seconds since the step
    began), for the soak test."""
    bins = {}
    for t in turns:
        if t["turn"] >= 0 and t["done"] and not t["errors"] and t["first_audio"] is not None:
            b = int((t["t"] - window_from) // bin_s)
            if b >= 0:
                bins.setdefault(b, []).append(1000 * (t["first_audio"] - t["t_end"]))
    return [{"bin": b, "turns": len(v), "p95": stats.percentile(v, 95), "p50": stats.percentile(v, 50)}
            for b, v in sorted(bins.items())]


def soak_verdict(step, bins, p95_ms=stats.SLO_P95_MS):
    """Soak passes with no errors, p95 within the SLO, and no drift: the last 3 minutes' p95 at most 25 % above the
    first 3 minutes' (fixed in docs/carga.md before running)."""
    ok, why = stats.meets_slo(step, p95_ms=p95_ms)
    if not ok:
        return False, why
    first = [b["p95"] for b in bins[:3] if b["p95"] is not None]
    last = [b["p95"] for b in bins[-3:] if b["p95"] is not None]
    if first and last and max(last) > 1.25 * max(first):
        return False, f"drift: last-3-min p95 {max(last):.0f} ms > 1.25 × first {max(first):.0f} ms"
    return True, why


def load_profiles(path):
    if path is None:
        return perfil.load()[0]
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt") as f:
        return [json.loads(line) for line in f]


async def main_async(args):
    profiles = load_profiles(args.profiles)
    clips = Clips(args.clips) if args.clips else Clips()
    env = Env(args.llm_url, args.model, args.asr_url, args.tts_url, clips, time_scale=args.time_scale,
              early_filler=not args.late_filler)
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    steps_f = out / f"{args.label}.steps.jsonl"
    raw_f = out / f"{args.label}.turns.jsonl.gz"
    raw = []
    meta = {"label": args.label, "model": args.model, "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "profiles": len(profiles), "ramp_s": args.ramp, "window_s": args.window, "slo_p95_ms": args.slo_ms, "tts": bool(args.tts_url),
            "early_filler": not args.late_filler,
            "note": args.note}
    try:
        if args.soak:
            s, turns = await run_step(env, profiles, args.n, args.ramp, args.soak, seed=args.seed, raw=raw)
            bins = drift(turns, args.ramp)
            ok, why = soak_verdict(s, bins, p95_ms=args.slo_ms)
            rec = {**meta, **s, "soak": True, "bins": bins, "pass": ok, "why": why}
            print(json.dumps({k: rec[k] for k in ("n", "turns", "errors", "pass", "why")}), flush=True)
            with steps_f.open("a") as f:
                f.write(json.dumps(rec) + "\n")
        else:
            for n in [int(x) for x in args.ladder.split(",")]:
                s, _ = await run_step(env, profiles, n, args.ramp, args.window, seed=args.seed, raw=raw)
                ok, why = stats.meets_slo(s, p95_ms=args.slo_ms)
                rec = {**meta, **s, "pass": ok, "why": why}
                print(json.dumps({"n": n, "turns": s["turns"], "errors": s["errors"], "e2e_p95": s["e2e_ms"]["p95"],
                                  "e2e_p50": s["e2e_ms"]["p50"], "gpu_mem": s.get("gpu_mem_max_gib"),
                                  "pass": ok, "why": why}), flush=True)
                with steps_f.open("a") as f:
                    f.write(json.dumps(rec) + "\n")
                if not ok and not args.no_stop:
                    break
    finally:
        with gzip.open(raw_f, "at") as f:
            for t in raw:
                f.write(json.dumps(t) + "\n")
        await env.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--label", required=True)
    ap.add_argument("--llm-url", default="http://127.0.0.1:8000/v1")
    ap.add_argument("--model", default="salamandra-7b-fc-lora2")
    ap.add_argument("--asr-url", default="http://127.0.0.1:8001")
    ap.add_argument("--tts-url", default=None, help="TTS server (eval/carga/tts_server.py contract); none: no TTS")
    ap.add_argument("--profiles", default=None, help="profiles.jsonl[.gz] from perfil --export (default: traces)")
    ap.add_argument("--clips", default=None, help="clips.npz from eval/carga/clips.py (default: noise)")
    ap.add_argument("--ladder", default="1,2,4,8,16,24,32,48,64")
    ap.add_argument("--no-stop", action="store_true", help="keep climbing after a failed step")
    ap.add_argument("--soak", type=float, default=0, help="seconds of a single step at --n (the endurance test)")
    ap.add_argument("--n", type=int, default=1)
    ap.add_argument("--ramp", type=float, default=30)
    ap.add_argument("--window", type=float, default=120)
    ap.add_argument("--time-scale", type=float, default=1.0, help="tests only: shrink speech and playback time")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default="eval/results/carga")
    ap.add_argument("--note", default="")
    ap.add_argument("--late-filler", action="store_true",
                    help="say the filler after the whole tool call, as VoiceAgent did before 28/11 (round 2)")
    ap.add_argument("--slo-ms", type=float, default=stats.SLO_P95_MS,
                    help="p95 bound; without a TTS, 1200 (1.5 s minus the TTS budget, docs/carga.md)")
    asyncio.run(main_async(ap.parse_args(argv)))


if __name__ == "__main__":
    main()
