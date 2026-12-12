"""End-to-end smoke of the phone pipeline on this machine, without a GPU or a phone line.

  fake Twilio client ──ws──▶ gencat.voz.pipeline (VAD, Whisper on CPU, VoiceAgent, Matxa) ──▶ telefon_mcp (real)
                                         │
                                         └──▶ scripted LLM (OpenAI-style stream: buscar_tramit, then one answer)

The citizen's voice is Matxa itself, sent as μ-law 8 kHz in 20 ms frames at real-time pace, the way Twilio does.
What comes back is decoded, saved as a wav and transcribed, and the call log is printed. It checks the plumbing
(protocol, turns, tools, speech out), not the model: layer C does that with the real LLM.

    uv run --extra voz python -m eval.voz.e2e_local --out out/e2e
"""
import argparse
import asyncio
import audioop  # noqa: deprecated in 3.13; enough for a test client on 3.12
import base64
import json
import os
import pathlib
import socket
import subprocess
import sys
import time

import numpy as np

CITIZEN = ["Bon dia, vull demanar l'ajut per als llibres de text del meu fill."]


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# ---------------------------------------------------------------------------------------------- scripted LLM

def fake_llm_app():
    from fastapi import FastAPI, Request
    from fastapi.responses import StreamingResponse
    api = FastAPI()

    def sse(content=None, call=None):
        out = [{"choices": [{"delta": {"content": content[i:i + 6]}}]} for i in range(0, len(content or ""), 6)]
        if call:
            out.append({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c0", "function": {
                "name": call[0], "arguments": json.dumps(call[1], ensure_ascii=False)}}]}}]})
        out.append({"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 1}})
        return "".join(f"data: {json.dumps(x, ensure_ascii=False)}\n\n" for x in out) + "data: [DONE]\n\n"

    @api.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        last = body["messages"][-1]
        if last["role"] == "user" and "teclejat" in last["content"]:  # the keypad turn
            dni = next((w.strip(".") for w in last["content"].split() if any(c.isdigit() for c in w)), "?")
            text = sse(f"Gràcies, he apuntat el document {dni}. Ara et demano la resta de dades.")
        elif last["role"] == "user":
            text = sse(call=("buscar_tramit", {"q": last["content"]}))
        else:
            try:
                first = json.loads(last["content"])["resultats"][0]["titol"].split(",")[0]
            except (ValueError, KeyError, IndexError, TypeError):
                first = "cap tràmit"
            text = sse(f"He trobat el tràmit {first}. Per demanar-lo, necessito el teu DNI.")
        return StreamingResponse(iter([text]), media_type="text/event-stream")

    return api


def serve_fake_llm(port):
    import uvicorn
    uvicorn.run(fake_llm_app(), host="127.0.0.1", port=port, log_level="info")


# ---------------------------------------------------------------------------------------------- fake Twilio

def to_ulaw8k(wav22k):
    from scipy.signal import resample_poly
    pcm = (np.clip(resample_poly(wav22k, 160, 441), -1, 1) * 32767).astype("<i2").tobytes()
    return audioop.lin2ulaw(pcm, 2)


async def call(port, utterances, max_wait=120, keys=None, turn_answer_at=None,
               call_id="CAtest0000000000000000000000000000", on_utterance_end=None, interrupt_now=None,
               on_media=None, on_caller_media=None, finish_last=None, interrupt_after=1, on_clear=None,
               on_utterance_start=None):
    from websockets.asyncio.client import connect
    sid, csid = "MZtest0000000000000000000000000000", call_id
    received, marks = bytearray(), []
    silence = b"\xff" * 160  # μ-law silence, 20 ms
    async with connect(f"ws://127.0.0.1:{port}/ws") as ws:
        await ws.send(json.dumps({"event": "connected", "protocol": "Call", "version": "1.0.0"}))
        await ws.send(json.dumps({"event": "start", "sequenceNumber": "1", "streamSid": sid,
                                  "start": {"streamSid": sid, "callSid": csid, "accountSid": "ACtest",
                                            "tracks": ["inbound"], "customParameters": {},
                                            "mediaFormat": {"encoding": "audio/x-mulaw", "sampleRate": 8000,
                                                            "channels": 1}}}))
        last_audio = [time.monotonic()]
        got_any = [False]
        closed = asyncio.Event()

        async def reader():
            try:
                async for raw in ws:
                    msg = json.loads(raw)
                    if msg.get("event") == "media":
                        chunk = base64.b64decode(msg["media"]["payload"])
                        received.extend(chunk)
                        if on_media:
                            on_media(chunk)
                        last_audio[0], got_any[0] = time.monotonic(), True
                    elif msg.get("event") in ("clear", "mark"):
                        marks.append(msg["event"])
                        if msg["event"] == "clear" and on_clear:
                            on_clear(time.monotonic())
            except Exception:  # noqa: BLE001 - server closed the call
                pass
            closed.set()

        async def send_frames(data):
            for i in range(0, len(data), 160):
                chunk = data[i:i + 160].ljust(160, b"\xff")
                if on_caller_media:
                    on_caller_media(chunk)
                await ws.send(json.dumps({"event": "media", "streamSid": sid,
                                          "media": {"payload": base64.b64encode(chunk).decode()}}))
                await asyncio.sleep(0.02)

        async def wait_quiet(quiet_s, deadline, answer_at=None):
            while time.monotonic() < deadline and not closed.is_set():
                since = answer_at() if answer_at else 0
                if since is not None and got_any[0] and last_audio[0] >= since and time.monotonic() - last_audio[0] > quiet_s:
                    return
                await send_frames(silence * 5)

        task = asyncio.create_task(reader())
        t0 = time.monotonic()
        await wait_quiet(1.5, t0 + 60)  # the greeting
        timeline = [("greeting_end", round(time.monotonic() - t0, 2), len(received))]
        for index, u in enumerate(utterances):
            got_any[0] = False
            if on_utterance_start:
                on_utterance_start(time.monotonic())
            await send_frames(u)
            sent = time.monotonic()
            if on_utterance_end:
                on_utterance_end(sent)
                timeline.append(("utterance_end", round(sent - t0, 2), len(received)))
            await send_frames(silence * 10)
            # first audio back after the citizen stopped = what a caller feels as latency (CPU here, not a GPU)
            while not got_any[0] and time.monotonic() - sent < max_wait and not closed.is_set():
                await send_frames(silence * 5)
            timeline.append(("first_audio_after_turn", round(time.monotonic() - sent, 2)))
            if interrupt_now and index + 1 == interrupt_after:
                while not interrupt_now() and time.monotonic() < sent + max_wait and not closed.is_set():
                    await send_frames(silence * 3)
                if not interrupt_now():
                    raise TimeoutError("The answer never reached the line for the interruption")
            elif index == len(utterances) - 1 and finish_last:
                while not finish_last() and time.monotonic() < sent + max_wait and not closed.is_set():
                    await send_frames(silence * 5)
            else:
                await wait_quiet(4.0, sent + max_wait, (lambda: turn_answer_at(index)) if turn_answer_at else None)
            timeline.append(("turn_end", round(time.monotonic() - t0, 2), len(received)))
        if keys and not closed.is_set():  # the keypad, as Twilio sends it: one "dtmf" event per key
            got_any[0] = False
            for k in keys:
                await ws.send(json.dumps({"event": "dtmf", "streamSid": sid, "dtmf": {"track": "inbound_track", "digit": k}}))
                await send_frames(silence * 8)
            sent = time.monotonic()
            while not got_any[0] and time.monotonic() - sent < max_wait and not closed.is_set():
                await send_frames(silence * 5)
            await wait_quiet(4.0, sent + max_wait)
            timeline.append(("keypad_turn_end", round(time.monotonic() - t0, 2), len(received)))
        if not closed.is_set():
            await ws.send(json.dumps({"event": "stop", "streamSid": sid, "stop": {"callSid": csid}}))
        timeline.append(("server_closed_call", closed.is_set()))
        task.cancel()
    return bytes(received), timeline, marks


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="out/e2e")
    ap.add_argument("--stt", default="Systran/faster-whisper-medium")
    ap.add_argument("--frase", action="append", help="what the citizen says, one per turn (repeatable)")
    ap.add_argument("--teclat", help="keys to type after the last turn, e.g. 57370750#")
    ap.add_argument("--serve-fake-llm", type=int, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.serve_fake_llm:
        return serve_fake_llm(args.serve_fake_llm)
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    mcp_port, llm_port, voice_port = free_port(), free_port(), free_port()
    print("ports: mcp", mcp_port, "llm", llm_port, "voice", voice_port, flush=True)
    root = pathlib.Path(__file__).resolve().parents[2]
    procs = []
    try:
        procs.append(subprocess.Popen([sys.executable, "-m", "gencat.telefon_mcp", "--port", str(mcp_port)], cwd=root,
                                      stdout=open(out / "mcp.log", "w"), stderr=subprocess.STDOUT))
        procs.append(subprocess.Popen([sys.executable, "-m", "eval.voz.e2e_local", "--serve-fake-llm", str(llm_port)],
                                      cwd=root, stdout=open(out / "llm.log", "w"), stderr=subprocess.STDOUT))
        env = {**os.environ, "LLM_URL": f"http://127.0.0.1:{llm_port}/v1", "MCP_URL": f"http://127.0.0.1:{mcp_port}",
               "STT_MODEL": args.stt, "STT_DEVICE": "cpu", "STT_COMPUTE": "int8", "STT_TTFS": "25", "TTS_TIMEOUT": "20", "USER_TURN_STOP_TIMEOUT": "30", "CALL_LOG_DIR": str(out / "calls")}
        procs.append(subprocess.Popen([sys.executable, "-m", "gencat.voz.pipeline", "--port", str(voice_port)],
                                      cwd=root, env=env, stdout=open(out / "voice.log", "w"), stderr=subprocess.STDOUT))
        import httpx
        for name, url in (("mcp", f"http://127.0.0.1:{mcp_port}/health"), ("voice", f"http://127.0.0.1:{voice_port}/health"),
                          ("llm", f"http://127.0.0.1:{llm_port}/docs")):
            for _ in range(240):
                try:
                    if httpx.get(url, timeout=1).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.5)
            else:
                raise SystemExit(f"{name} did not start; see {out}")
        from gencat.voz.matxa import MatxaVoice
        voice = MatxaVoice(speaker="pere")  # a different voice from the agent's
        utterances = [to_ulaw8k(voice.say(u)) for u in (args.frase or CITIZEN)]
        audio, timeline, marks = asyncio.run(call(voice_port, utterances, keys=args.teclat))
        pcm = np.frombuffer(audioop.ulaw2lin(audio, 2), dtype="<i2").astype(np.float32) / 32768
        import soundfile as sf
        sf.write(out / "bot.wav", pcm, 8000)
        print("timeline:", timeline, "marks:", marks[:5])
        print(f"bot audio: {len(pcm) / 8000:.1f} s")
        from faster_whisper import WhisperModel
        from scipy.signal import resample_poly
        m = WhisperModel(args.stt, device="cpu", compute_type="int8")
        segs, _ = m.transcribe(resample_poly(pcm, 2, 1).astype(np.float32), language="ca", beam_size=1)
        print("bot said (ASR):", " ".join(s.text.strip() for s in segs))
        time.sleep(2)  # the server writes the call log when the pipeline ends
        for f in sorted((out / "calls").glob("*.json")):
            rec = json.loads(f.read_text())
            for e in rec["events"]:
                print("  ", {k: v for k, v in e.items() if k != "t"})
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    main()
