"""Call-level noise benchmark: does background noise open false citizen turns, cut Digui off, or lose real turns?

  scripted caller + noise bed (+ speakerphone echo) ──ws, μ-law 8 kHz, 20 ms frames, real time──▶ gencat.voz.pipeline
                                                                                       │      (VAD, turns, Whisper,
                         call log (CALL_LOG_DIR) + downlink audio ◀────────────────────┘       barge-in, TTS)

The noise bed runs under the whole call: during silences, under Digui's speech and under the caller's. The LLM is
scripted (every turn gets the same three-sentence answer, so there is always something long to interrupt); Whisper
and the TTS are the real ones (ASR_URL, TTS_URL). Each config gets its own pipeline server, started from `src` (a
code tree: the repo, or a pristine `git archive` export for the baseline) with its env overrides.

Scenarios (caller lines from eval.soroll.trucada_veus; noise from ~/.cache/ainahack26/soroll/soroll/<kind>, else
the stopgap's babble/talker):
  silenci    nobody talks to Digui for 50 s (noise only): every citizen turn is false
  torns      three requests, each after Digui's previous answer: caught / missed / merged / split, latencies
  interromp  one request, then 3+ words over Digui's answer: the cut and its delay

Metrics (all times on the shared monotonic clock; the server and this client run on the same machine):
  false turns/min    citizen turns (a transcript, or an empty turn answered «no t'he sentit») outside any caller
                     utterance window [start, end + 8 s], per minute of caller silence
  false cuts         interruptions (log event `interrupcio` with Digui speaking) outside [start, end + 3 s]
  turn end           end of caller speech → `ciutada` event; response: end of speech → first agent audio heard
  WER                of the turn's transcript against what was said (caught turns only)

    uv run --extra voz python -m eval.soroll.trucada --config base --config final --jobs 4
    uv run python -m eval.soroll.trucada --report out/soroll-trucada/run/*.json
"""
import argparse
import asyncio
import audioop  # noqa: deprecated in 3.13; enough for a test client on 3.12
import base64
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import unicodedata
import uuid

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[2]
SHARED = pathlib.Path.home() / ".cache/ainahack26/soroll"
STOPGAP = ROOT / "out/soroll-trucada/assets"
SR = 8000
FRAME = 160  # 20 ms at 8 kHz
SPEECH_RMS = 0.05  # caller speech level (≈ −26 dBFS active), the reference for SNR
NOT_UNDERSTOOD = ("Perdona, no t'he sentit bé", "Perdona, no te he oído bien")
ANSWER = ("D'acord, t'explico com funciona aquest tràmit. Primer has de presentar la sol·licitud a la seu "
          "electrònica de la Generalitat. Després rebràs una notificació amb la resolució al teu correu.")

# config name -> env overrides for the pipeline server (on top of BASE_ENV); `src` set per run (--base-src)
CONFIGS = {
    "base": {},
}


def base_env(llm_port, mcp_port, log_dir, local_asr=None):
    """The MN5 models through the tunnel (ASR_URL, TTS_URL); with `local_asr`, Whisper on this machine's CPU and
    Matxa as the voice (the tunnel is down, or to keep the shared GPUs free)."""
    env = {"DIGUI_REPTE": "012", "LLM_URL": f"http://127.0.0.1:{llm_port}/v1", "MCP_URL": f"http://127.0.0.1:{mcp_port}",
           "CALL_LOG_DIR": str(log_dir)}
    if local_asr:
        return {**env, "ASR_URL": local_asr, "TTS_ENGINE": "matxa", "TTS_URL": "", "TTS_FALLBACK": "0"}
    return {**env, "TTS_ENGINE": "vermut", "TTS_FALLBACK": "0",
            "ASR_URL": os.environ.get("ASR_URL", "http://127.0.0.1:18002"),
            "TTS_URL": os.environ.get("TTS_URL", "http://127.0.0.1:18003")}


# ---------------------------------------------------------------------------------------------- scripted LLM

def llm_app():
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse, StreamingResponse
    api = FastAPI()

    @api.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        if not body.get("stream"):
            return JSONResponse({"choices": [{"message": {"role": "assistant", "content": ANSWER}}],
                                 "usage": {"prompt_tokens": 1, "completion_tokens": 1}})
        chunks = [{"choices": [{"delta": {"content": ANSWER[i:i + 8]}}]} for i in range(0, len(ANSWER), 8)]
        chunks.append({"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 1}})
        text = "".join(f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        return StreamingResponse(iter([text]), media_type="text/event-stream")

    @api.get("/v1/models")
    async def models():
        return {"data": [{"id": "salamandra-7b-fc-lora2"}]}

    return api


# ---------------------------------------------------------------------------------------------- audio

def assets_dir():
    return SHARED if (SHARED / "READY").exists() else STOPGAP


def load16(path):
    import soundfile as sf
    w, sr = sf.read(path, dtype="float32", always_2d=False)
    if w.ndim > 1:
        w = w.mean(axis=1)
    if sr != 16000:
        from math import gcd

        from scipy.signal import resample_poly
        g = gcd(sr, 16000)
        w = resample_poly(w, 16000 // g, sr // g).astype(np.float32)
    return w


def to8k(w16):
    from scipy.signal import resample_poly
    return resample_poly(w16, 1, 2).astype(np.float32)


def active_rms(w, frame=160):
    """RMS over the frames within 30 dB of the loudest: the speech, not its pauses."""
    n = len(w) // frame
    if n == 0:
        return float(np.sqrt(np.mean(w ** 2) + 1e-12))
    e = np.mean(w[:n * frame].reshape(n, frame) ** 2, axis=1)
    keep = e > e.max() * 1e-3
    return float(np.sqrt(np.mean(e[keep]) + 1e-12))


def voiced_span(w, frame=160):
    """(first, last) sample of speech: frames within 35 dB of the loudest."""
    n = len(w) // frame
    e = np.mean(w[:n * frame].reshape(n, frame) ** 2, axis=1)
    idx = np.nonzero(e > e.max() * 10 ** -3.5)[0]
    return (int(idx[0]) * frame, int(idx[-1] + 1) * frame) if len(idx) else (0, len(w))


class Utterances:
    def __init__(self, folder):
        self.rows = {}
        for line in (folder / "manifest.jsonl").read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                self.rows[r["id"]] = r
        self.folder = folder

    def pick(self, key, n=0):
        """The n-th utterance whose id starts with `key` (stopgap ids) or, in the shared set, any n-th."""
        ids = sorted(i for i in self.rows if i.startswith(key))
        return ids[n % len(ids)] if ids else None

    def audio(self, uid):
        w = to8k(load16(self.folder / f"{uid}.wav"))
        return w * (SPEECH_RMS / active_rms(w))


def noise_bed(kind, take, seconds, snr_db, seed):
    if snr_db is None:
        return np.zeros(int(seconds * SR), np.float32)
    files = sorted((SHARED / "soroll" / kind).glob("*.wav")) or sorted((STOPGAP / "soroll" / kind).glob("*.wav"))
    w = to8k(load16(files[take % len(files)]))
    rng = np.random.default_rng(seed)
    w = np.roll(w, int(rng.integers(len(w))))
    reps = int(np.ceil(seconds * SR / len(w)))
    w = np.tile(w, reps)[:int(seconds * SR)]
    return (w * (SPEECH_RMS * 10 ** (-snr_db / 20) / (np.sqrt(np.mean(w ** 2)) + 1e-12))).astype(np.float32)


def ulaw(x):
    return audioop.lin2ulaw((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes(), 2)


def unulaw(b):
    return np.frombuffer(audioop.ulaw2lin(b, 2), dtype="<i2").astype(np.float32) / 32768


# ---------------------------------------------------------------------------------------------- one call

class Call:
    """A Twilio Media Streams client that plays the caller's script over a noise bed at real-time pace. Digui's
    audio is played into a local 'speaker' (a FIFO cleared by Twilio's "clear"), and with `echo` an attenuated,
    delayed copy of what the speaker plays goes back into the microphone."""

    def __init__(self, port, call_id, noise, echo=None, agc=False):
        self.port, self.call_id, self.noise, self.echo = port, call_id, noise, echo
        self.agc = Agc() if agc else None
        self.pos = 0  # samples of uplink sent
        self.speaker = bytearray()  # μ-law queued for playback
        self.played = []  # (t, rms) of each 20 ms the speaker played
        self.echo_line = []  # float chunks played, for the echo path
        self.uplink, self.downlink = [], []
        self.clears, self.utts = [], []
        self.closed = asyncio.Event()

    async def run(self, script):
        from websockets.asyncio.client import connect
        sid = "MZ" + uuid.uuid4().hex[:32]
        async with connect(f"ws://127.0.0.1:{self.port}/ws", max_size=None) as ws:
            self.ws = ws
            await ws.send(json.dumps({"event": "connected", "protocol": "Call", "version": "1.0.0"}))
            await ws.send(json.dumps({"event": "start", "sequenceNumber": "1", "streamSid": sid, "start": {
                "streamSid": sid, "callSid": self.call_id, "accountSid": "ACtest", "tracks": ["inbound"],
                "customParameters": {}, "mediaFormat": {"encoding": "audio/x-mulaw", "sampleRate": 8000, "channels": 1}}}))
            self.sid, self.t0 = sid, time.monotonic()
            reader = asyncio.create_task(self._read())
            try:
                await script(self)
            finally:
                if not self.closed.is_set():
                    try:
                        await ws.send(json.dumps({"event": "stop", "streamSid": sid, "stop": {"callSid": self.call_id}}))
                    except Exception:  # noqa: BLE001
                        pass
                await asyncio.sleep(0.5)
                reader.cancel()

    async def _read(self):
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                if msg.get("event") == "media":
                    self.speaker.extend(base64.b64decode(msg["media"]["payload"]))
                elif msg.get("event") == "clear":
                    self.speaker.clear()
                    self.clears.append(time.monotonic())
        except Exception:  # noqa: BLE001 - the server closed the call
            pass
        self.closed.set()

    def agent_audible(self, within=0.3):
        """Digui's voice came out of the speaker in the last `within` s."""
        now = time.monotonic()
        return any(r > 0.005 for t, r in self.played[-int(within / 0.02) - 1:] if now - t <= within)

    async def send(self, speech=None, seconds=None):
        """Send `speech` (8 kHz float) mixed with the bed, or `seconds` of bed alone, 20 ms at a time."""
        n = len(speech) if speech is not None else int(seconds * SR)
        start = time.monotonic()
        for i in range(0, n, FRAME):
            if self.closed.is_set():
                return
            chunk = np.zeros(FRAME, np.float32)
            if speech is not None:
                part = speech[i:i + FRAME]
                chunk[:len(part)] += part
            a, b = self.pos % len(self.noise), self.pos % len(self.noise) + FRAME
            chunk += self.noise[a:b] if b <= len(self.noise) else np.zeros(FRAME, np.float32)
            # the speaker plays the next 20 ms of Digui
            out = bytes(self.speaker[:FRAME])
            del self.speaker[:FRAME]
            played = unulaw(out.ljust(FRAME, b"\xff")) if out else np.zeros(FRAME, np.float32)
            self.played.append((time.monotonic(), float(np.sqrt(np.mean(played ** 2)))))
            self.downlink.append(played)
            if self.echo:
                gain_db, delay_ms = self.echo
                self.echo_line.append(played)
                k = len(self.echo_line) - 1 - int(delay_ms / 20)
                if k >= 0:
                    chunk += self.echo_line[k] * 10 ** (gain_db / 20)
            if self.agc:
                chunk = self.agc(chunk)
            self.uplink.append(chunk)
            self.pos += FRAME
            try:
                await self.ws.send(json.dumps({"event": "media", "streamSid": self.sid,
                                               "media": {"payload": base64.b64encode(ulaw(chunk)).decode()}}))
            except Exception:  # noqa: BLE001
                self.closed.set()
                return
            # real time: frame k leaves at start + k·20 ms
            delay = start + (i // FRAME + 1) * 0.02 - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)

    async def say(self, uid, audio, text, kind="request"):
        a, b = voiced_span(audio)
        t = time.monotonic()
        self.utts.append({"id": uid, "text": text, "kind": kind, "start": t + a / SR, "end": t + b / SR})
        await self.send(audio)

    async def wait_answer(self, quiet_s=2.0, max_s=30.0, min_s=1.0):
        """Bed only until Digui has spoken and then been quiet for `quiet_s` (or `max_s`)."""
        t0, spoke = time.monotonic(), False
        while time.monotonic() - t0 < max_s and not self.closed.is_set():
            await self.send(seconds=0.2)
            if self.agent_audible(0.2):
                spoke = True
            elif spoke and time.monotonic() - t0 > min_s and not self.agent_audible(quiet_s):
                return True
        return spoke

    async def wait_speaking(self, max_s=30.0):
        t0 = time.monotonic()
        while time.monotonic() - t0 < max_s and not self.closed.is_set():
            await self.send(seconds=0.1)
            if self.agent_audible(0.1):
                return True
        return False


class Agc:
    """A browser-like automatic gain control on the microphone (an approximation of WebRTC's AGC2, not its code):
    it estimates the level of everything above -50 dBFS (speech or chatter alike) over ~2 s and brings it towards
    -20 dBFS, rising at most 6 dB/s, between -10 and +25 dB, with a limiter at -1 dBFS."""

    def __init__(self, target_db=-20.0, tau_s=2.0, rise_db_s=6.0):
        self.target, self.alpha, self.rise = target_db, 0.02 / tau_s, rise_db_s * 0.02
        self.level, self.gain = target_db, 0.0

    def __call__(self, x):
        db = 10 * np.log10(np.mean(x ** 2) + 1e-12)
        if db > -50:
            self.level += self.alpha * (db - self.level)
        want = float(np.clip(self.target - self.level, -10, 25))
        self.gain = min(want, self.gain + self.rise) if want > self.gain else want
        y = x * 10 ** (self.gain / 20)
        peak = float(np.max(np.abs(y)))
        return y * (0.89 / peak) if peak > 0.89 else y


def scenario(name, utts, variant):
    first = utts.pick
    if name == "silenci":
        async def script(c):
            await c.send(seconds=50)
        return script, 50
    if name == "torns":
        keys = ["familia", "carnet", "padro"]

        async def script(c):
            await c.wait_answer(quiet_s=1.2, max_s=40)  # the greeting, under the noise
            await c.send(seconds=0.8)
            for k in keys:
                uid = first(k, variant)
                await c.say(uid, utts.audio(uid), utts.rows[uid]["text"])
                await c.wait_answer(quiet_s=2.0, max_s=30)
                await c.send(seconds=1.0)
            await c.send(seconds=4)
        return script, 120
    if name == "interromp":
        async def script(c):
            await c.wait_answer(quiet_s=1.2, max_s=40)
            await c.send(seconds=0.8)
            uid = first("cita", variant)
            await c.say(uid, utts.audio(uid), utts.rows[uid]["text"])
            if await c.wait_speaking(max_s=30):
                await c.send(seconds=1.5)  # well into the answer
                uid = first("talla", variant)
                await c.say(uid, utts.audio(uid), utts.rows[uid]["text"], kind="talla")
            await c.wait_answer(quiet_s=2.0, max_s=30)
            await c.send(seconds=4)
        return script, 90
    raise ValueError(name)


# ---------------------------------------------------------------------------------------------- scoring

def words(text):
    t = unicodedata.normalize("NFKD", (text or "").lower()).encode("ascii", "ignore").decode()
    return re.findall(r"[a-z0-9]+", t)


def wer(ref, hyp):
    r, h = words(ref), words(hyp)
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(h)] / max(1, len(r))


def score(call, log):
    """One call's metrics from what the client did (utterances, speaker, clears) and the server's event log."""
    ev = log.get("events", []) if log else []
    utts, t0 = call["utts"], call["t0"]
    turns = []  # (t, text) of every citizen turn the call answered
    for e in ev:
        if "ciutada" in e and not e.get("operador"):
            turns.append((e["t"], e["ciutada"], "text"))
        elif "agent" in e and str(e["agent"]).startswith(NOT_UNDERSTOOD):
            turns.append((e["t"], "", "buit"))
        elif e.get("sollicitud_operador", {}).get("motiu") == "errors_reconeixement":
            turns.append((e["t"], "", "buit"))  # the second turn not understood asks for an operator instead
    cuts = [e for e in ev if "interrupcio" in e and e["interrupcio"].get("parlava")]

    def owner(t, slack):
        own = [i for i, u in enumerate(utts) if u["start"] <= t <= u["end"] + slack]
        return own[-1] if own else None

    by_utt = {i: [] for i in range(len(utts))}
    false_turns = []
    for t, text, kind in turns:
        i = owner(t, 8.0)
        (by_utt[i].append((t, text, kind)) if i is not None else false_turns.append({"t": round(t - t0, 1),
                                                                                    "text": text, "kind": kind}))
    false_cuts = [{"t": round(e["t"] - t0, 1), **e["interrupcio"]} for e in cuts if owner(e["t"], 3.0) is None]
    # caller-silent time: the call minus the utterance windows
    end = call["t_end"]
    busy = sum(min(u["end"] + 8.0, end) - u["start"] for u in utts)
    silent_min = max(0.0, (end - t0 - busy)) / 60
    per_utt = []
    for i, u in enumerate(utts):
        got = [x for x in by_utt[i] if x[2] == "text"]
        out = {"id": u["id"], "kind": u["kind"], "said": u["text"], "turns": len(got),
               "empty": sum(1 for x in by_utt[i] if x[2] == "buit")}
        if u["kind"] == "talla":
            cut = [e for e in cuts if u["start"] <= e["t"] <= u["end"] + 3.0]
            clears = [t for t in call["clears"] if u["start"] <= t <= u["end"] + 3.0]
            out["cut"] = bool(cut or clears)
            first_cut = min([e["t"] for e in cut] + clears) if (cut or clears) else None
            out["cut_delay"] = round(first_cut - u["start"], 2) if first_cut else None
        if got:
            out["heard"] = " ".join(x[1] for x in got)
            out["wer"] = round(wer(u["text"], out["heard"]), 3)
            out["turn_end"] = round(got[0][0] - u["end"], 2)
        heard_after = [t for t, r in call["played"] if t > u["end"] and r > 0.005]
        nxt = utts[i + 1]["start"] if i + 1 < len(utts) else end
        if heard_after and heard_after[0] < nxt:
            out["response"] = round(heard_after[0] - u["end"], 2)
        per_utt.append(out)
    for i, o in enumerate(per_utt):  # merged: no turn of its own, but its words open the next one's
        if o["turns"] == 0 and i + 1 < len(per_utt) and per_utt[i + 1].get("heard"):
            mine = set(words(o["said"]))
            if mine and len(mine & set(words(per_utt[i + 1]["heard"]))) >= 0.5 * len(mine):
                o["merged"] = True
    return {"false_turns": false_turns, "false_cuts": false_cuts, "silent_min": round(silent_min, 3),
            "operator": sum(1 for e in ev if "sollicitud_operador" in e),
            "utts": per_utt, "echo_events": sum(1 for e in ev if "eco" in e),
            "short": [e["curta"] for e in ev if "curta" in e]}


def summarize(rows):
    """Aggregate scored calls into one row per (config, scenario-group, kind, snr)."""
    def agg(rs):
        silent = sum(r["score"]["silent_min"] for r in rs)
        ft = sum(len(r["score"]["false_turns"]) for r in rs)
        fc = sum(len(r["score"]["false_cuts"]) for r in rs)
        req = [u for r in rs for u in r["score"]["utts"] if u["kind"] == "request"]
        tal = [u for r in rs for u in r["score"]["utts"] if u["kind"] == "talla"]
        caught = [u for u in req if u["turns"] == 1]
        med = lambda xs: round(float(np.median(xs)), 2) if xs else None  # noqa: E731
        return {"calls": len(rs), "silent_min": round(silent, 2), "false_turns": ft,
                "false_turns_min": round(ft / silent, 2) if silent else None, "false_cuts": fc,
                "operator": sum(r["score"].get("operator", 0) for r in rs),
                "requests": len(req), "caught": len(caught), "missed": sum(1 for u in req if u["turns"] == 0
                                                                          and not u.get("merged")),
                "merged": sum(1 for u in req if u.get("merged")), "split": sum(1 for u in req if u["turns"] > 1),
                "empty": sum(u["empty"] for u in req),
                "wer": med([u["wer"] for u in caught]), "turn_end": med([u["turn_end"] for u in caught]),
                "response": med([u["response"] for u in req if "response" in u]),
                "cuts": f"{sum(1 for u in tal if u.get('cut'))}/{len(tal)}" if tal else "",
                "cut_delay": med([u["cut_delay"] for u in tal if u.get("cut_delay")])}
    groups = {}
    for r in rows:
        groups.setdefault((r["config"], r["kind"], r["snr"], r["echo"]), []).append(r)
    return [{"config": k[0], "kind": k[1], "snr": k[2], "echo": k[3], **agg(v)} for k, v in sorted(
        groups.items(), key=lambda kv: (kv[0][0], kv[0][1], -(kv[0][2] if kv[0][2] is not None else 99), kv[0][3]))]


def markdown(summary):
    cols = ["config", "kind", "snr", "echo", "calls", "false_turns_min", "false_turns", "false_cuts", "operator", "caught",
            "requests", "missed", "merged", "split", "wer", "turn_end", "response", "cuts", "cut_delay"]
    head = ["config", "ruido", "SNR", "eco", "llamadas", "falsos/min", "falsos", "cortes falsos", "operador", "captados",
            "peticiones", "perdidos", "fusionados", "partidos", "WER", "fin turno (s)", "respuesta (s)",
            "barge-in", "retraso corte (s)"]
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for s in summary:
        s = {**s, "snr": "limpio" if s["snr"] is None else s["snr"], "echo": "sí" if s["echo"] else ""}
        out.append("| " + " | ".join("" if s.get(c) is None else str(s.get(c)) for c in cols) + " |")
    return "\n".join(out)


# ---------------------------------------------------------------------------------------------- servers

def wait_http(url, seconds=180):
    import httpx
    for _ in range(int(seconds * 2)):
        try:
            if httpx.get(url, timeout=1).status_code < 500:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    return False


def start(cmd, cwd, env, log):
    return subprocess.Popen(cmd, cwd=cwd, env=env, stdout=open(log, "w"), stderr=subprocess.STDOUT)


def stop(p):
    p.terminate()
    try:
        p.wait(timeout=15)
    except subprocess.TimeoutExpired:
        p.kill()


def code_id(src):
    try:
        head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=src, capture_output=True, text=True).stdout
        dirty = subprocess.run(["git", "diff", "--stat", "--", "gencat/voz"], cwd=src, capture_output=True,
                               text=True).stdout
        return head.strip() + ("+dirty" if dirty.strip() else "")
    except Exception:  # noqa: BLE001
        return "?"


async def run_config(name, env_over, src, args, out):
    log_dir = out / name / "calls"
    log_dir.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, **base_env(args.llm_port, args.mcp_port, log_dir.resolve(), args.local_asr), **env_over,
           "PYTHONPATH": str(src)}
    port = args.voice_port
    server = start([sys.executable, "-m", "gencat.voz.pipeline", "--port", str(port)], src, env,
                   out / name / "voice.log")
    try:
        if not wait_http(f"http://127.0.0.1:{port}/health", 300):
            raise SystemExit(f"voice server for {name} did not start; see {out / name / 'voice.log'}")
        import httpx
        for _ in range(600):  # the fixed lines (greeting...) synthesised: calls must not race the warm-up
            try:
                if httpx.get(f"http://127.0.0.1:{port}/health/tts", timeout=2).json().get("fixed_ready"):
                    break
            except (httpx.HTTPError, ValueError):
                pass
            time.sleep(0.5)
        utts = Utterances(STOPGAP / "veu")  # the scripted call's own lines (trucada_veus), barge-in lines included
        plan = []
        for scen in args.scenarios:
            for kind in args.kinds:
                for snr in args.snrs:
                    if snr is None and kind != args.kinds[0]:
                        continue  # clean is the same whatever the noise kind
                    for echo in args.echoes:
                        for rep in range(args.reps):
                            plan.append((scen, kind if snr is not None else "-", snr, echo, rep))
        sem = asyncio.Semaphore(args.jobs)

        async def one(n, item):
            scen, kind, snr, echo, rep = item
            async with sem:
                await asyncio.sleep(3.0 * (n % args.jobs))  # staggered: the calls do not all start at once
                script, seconds = scenario(scen, utts, rep)
                noise = noise_bed(kind if kind != "-" else args.kinds[0], n, seconds + 60, snr, seed=n)
                cid = f"CAsoroll{name[:8]}{n:03d}{uuid.uuid4().hex[:8]}"
                call = Call(port, cid, noise, echo=(args.echo_db, args.echo_ms) if echo else None, agc=args.agc)
                try:
                    await call.run(script)
                except Exception as e:  # noqa: BLE001
                    print(f"[{name}] call {n} failed: {e!r}", flush=True)
                t_end = time.monotonic()
                f = log_dir / f"{cid}.json"
                for _ in range(40):
                    if f.exists():
                        break
                    await asyncio.sleep(0.5)
                log = json.loads(f.read_text()) if f.exists() else None
                if args.save_audio:
                    import soundfile as sf
                    sf.write(out / name / f"{cid}-up.wav", np.concatenate(call.uplink or [np.zeros(1)]), SR)
                    sf.write(out / name / f"{cid}-down.wav", np.concatenate(call.downlink or [np.zeros(1)]), SR)
                c = {"utts": call.utts, "t0": call.t0, "t_end": t_end, "clears": call.clears, "played": call.played}
                row = {"config": name, "scenario": scen, "kind": kind, "snr": snr, "echo": echo, "rep": rep,
                       "call_id": cid, "log": bool(log), "score": score(c, log),
                       "raw": {**c, "played": [(round(t, 3), round(r, 4)) for t, r in c["played"] if r > 0.005]}}
                s = row["score"]
                print(f"[{name}] {scen:9s} {kind:7s} snr={snr} echo={echo} false={len(s['false_turns'])} "
                      f"cuts={len(s['false_cuts'])} utts={[(u['turns'], u.get('cut')) for u in s['utts']]}", flush=True)
                return row

        rows = await asyncio.gather(*(one(n, it) for n, it in enumerate(plan)))
        return list(rows)
    finally:
        stop(server)


def parse_snr(s):
    return None if s in ("clean", "net", "-") else float(s)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", action="append", help="a preset in CONFIGS, or name:K=V,K=V (repeatable)")
    ap.add_argument("--base-src", help="code tree for configs named base* (a pristine export)")
    ap.add_argument("--src", default=str(ROOT), help="code tree for the other configs")
    ap.add_argument("--scenarios", default="silenci,torns,interromp")
    ap.add_argument("--kinds", default="cafeteria,babble,talker")
    ap.add_argument("--snr", default="clean,20,10,5,0")
    ap.add_argument("--echo", default="off", help="off, on or off,on")
    ap.add_argument("--echo-db", type=float, default=-15.0)
    ap.add_argument("--echo-ms", type=float, default=160.0)
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--agc", action="store_true", help="a browser-like AGC on the caller's microphone")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--out", default="out/soroll-trucada/run")
    ap.add_argument("--save-audio", action="store_true")
    ap.add_argument("--report", nargs="*", help="only re-aggregate these results JSON files")
    ap.add_argument("--serve-llm", type=int, help=argparse.SUPPRESS)
    ap.add_argument("--llm-port", type=int, default=19210)
    ap.add_argument("--mcp-port", type=int, default=19201)
    ap.add_argument("--voice-port", type=int, default=19220)
    ap.add_argument("--local", action="store_true", help="Whisper on this CPU (from --asr-src) and Matxa, not MN5")
    ap.add_argument("--asr-src", help="code tree for the local ASR server (default: --base-src or the repo)")
    ap.add_argument("--asr-port", type=int, default=19205)
    ap.add_argument("--asr-model", default="BSC-LT/faster-whisper-large-v3-ca-punctuated-3370h")
    ap.add_argument("--asr-workers", type=int, default=4)
    args = ap.parse_args(argv)
    if args.serve_llm:
        import uvicorn
        return uvicorn.run(llm_app(), host="127.0.0.1", port=args.serve_llm, log_level="warning")
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    if args.report is not None:
        rows = [r for f in args.report for r in json.loads(pathlib.Path(f).read_text())["rows"]]
        summary = summarize(rows)
        print(markdown(summary))
        return
    args.scenarios = args.scenarios.split(",")
    args.kinds = args.kinds.split(",")
    args.snrs = [parse_snr(s) for s in args.snr.split(",")]
    args.echoes = [e == "on" for e in args.echo.split(",")]
    procs = [start([sys.executable, "-m", "eval.soroll.trucada", "--serve-llm", str(args.llm_port)], ROOT,
                   dict(os.environ), out / "llm.log")]
    import httpx
    try:
        mcp_up = httpx.get(f"http://127.0.0.1:{args.mcp_port}/health", timeout=2).status_code == 200
    except httpx.HTTPError:
        mcp_up = False
    args.local_asr = None
    if args.local:
        args.local_asr = f"http://127.0.0.1:{args.asr_port}"
        asr_src = pathlib.Path(args.asr_src or args.base_src or ROOT).resolve()
        try:
            asr_up = httpx.get(f"{args.local_asr}/health", timeout=2).status_code == 200
        except httpx.HTTPError:
            asr_up = False
        if not asr_up:
            procs.append(start([sys.executable, "-m", "eval.voz.asr_server", "--model", args.asr_model, "--port",
                                str(args.asr_port), "--host", "127.0.0.1", "--device", "cpu", "--backend",
                                "faster-whisper", "--beam", "1", "--workers", str(args.asr_workers)], asr_src,
                               {**os.environ, "PYTHONPATH": str(asr_src)}, out / "asr.log"))
        wait_http(f"{args.local_asr}/health", 300)
    if not mcp_up:
        procs.append(start([sys.executable, "-m", "gencat.telefon_mcp", "--port", str(args.mcp_port)], ROOT,
                           dict(os.environ), out / "mcp.log"))
    try:
        wait_http(f"http://127.0.0.1:{args.llm_port}/v1/models", 60)
        wait_http(f"http://127.0.0.1:{args.mcp_port}/health", 120)
        for spec in args.config or ["base"]:
            name, _, kv = spec.partition(":")
            env = dict(CONFIGS.get(name, {}))
            env.update(dict(p.split("=", 1) for p in kv.split(",") if p))
            src = pathlib.Path(args.base_src if (name.startswith("base") and args.base_src) else args.src).resolve()
            t = time.monotonic()
            rows = asyncio.run(run_config(name, env, src, args, out))
            meta = {"config": name, "env": env, "src": str(src), "code": code_id(src), "assets": {"noise": str(SHARED if (SHARED / "READY").exists() else STOPGAP), "voices": str(STOPGAP)},
                    "minutes": round((time.monotonic() - t) / 60, 1), "args": {k: v for k, v in vars(args).items()
                                                                               if k not in ("report",)}}
            summary = summarize(rows)
            (out / f"{name}.json").write_text(json.dumps({"meta": meta, "rows": rows, "summary": summary},
                                                         ensure_ascii=False, indent=1, default=str))
            (out / f"{name}.md").write_text(markdown(summary) + "\n")
            print(markdown(summary), flush=True)
    finally:
        for p in procs:
            stop(p)


if __name__ == "__main__":
    main()
