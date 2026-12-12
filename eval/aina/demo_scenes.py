"""Rehearse the two stage scripts over the normal voice and operator interfaces."""
import argparse
import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from contextlib import AsyncExitStack, asynccontextmanager

import httpx

from eval.aina.demo_smoke import SOURCE, caller_audio, capture
from eval.voz.e2e_local import free_port
from gencat.text import fold

FIXTURES = Path(__file__).resolve().parents[1] / "reference/aina-repte-4/veu"


def recording_bridge():
    """Only receives requests from the isolated rehearsal server. Never forwards them."""
    posts = []

    class Record(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path.split("?")[0] != "/api/v1/message/text":
                self.send_error(404)
                return
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            posts.append(data)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"data":{"guid":"rehearsal-receipt"}}')

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Record)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, posts


async def operator_click(port, out, ready, call_ended, procedure=False):
    from playwright.async_api import async_playwright

    clip = FIXTURES / ("caller-operator-tsi.wav" if procedure else "caller-operator.wav")
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(args=[
            "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
            f"--use-file-for-fake-audio-capture={clip}",
            "--autoplay-policy=no-user-gesture-required",
        ])
        try:
            page = await browser.new_page(permissions=["microphone"], viewport={"width": 1440, "height": 900})
            await page.goto(f"http://127.0.0.1:{port}/trucades?nom=Marta")
            ready.set()
            link = page.locator("#queue .row.atencio:not(.penjada)")
            await link.wait_for(timeout=150000)
            await page.screenshot(path=str(out / "llista.png"))
            await link.click()
            detail = page.frame_locator("#frame")
            button = detail.locator("#accept-request")
            await button.wait_for(timeout=5000)
            if procedure:
                await detail.get_by_text("targeta sanitària", exact=False).first.wait_for(timeout=5000)
            else:
                if await detail.locator("#file").is_visible():
                    raise AssertionError("The 012 procedure panel leaked into the municipal console")
                if "badalona" not in fold(await detail.locator("#dades").inner_text()):
                    raise AssertionError("The operator cannot see the earlier Badalona lookup")
            if await detail.locator("#state-text").inner_text() != "Cal atenció":
                raise AssertionError("The line was transferred before the operator clicked")
            await page.screenshot(path=str(out / "avis.png"))
            await button.click(timeout=5000)
            await detail.get_by_text("En línia amb l'operador", exact=True).first.wait_for(timeout=25000)
            await asyncio.wait_for(call_ended.wait(), timeout=45)
        finally:
            await browser.close()


@asynccontextmanager
async def operator_console(port, out, procedure=False):
    ready, call_ended = asyncio.Event(), asyncio.Event()
    operator = asyncio.create_task(operator_click(port, out, ready, call_ended, procedure))
    waiter = asyncio.create_task(ready.wait())
    try:
        done, _ = await asyncio.wait([operator, waiter], return_when=asyncio.FIRST_COMPLETED, timeout=30)
        if operator in done:
            await operator
        if not ready.is_set():
            raise TimeoutError("The operator browser did not open")
        yield
        call_ended.set()
        await operator
    finally:
        waiter.cancel()
        operator.cancel()
        await asyncio.gather(waiter, operator, return_exceptions=True)


def operator_match(out, timeline, fixture):
    """Match the actual browser microphone to the bytes the phone received after handoff."""
    import numpy as np
    import soundfile as sf
    from scipy.signal import correlate, fftconvolve

    audio, rate = sf.read(out / "call.wav")
    reference, reference_rate = sf.read(fixture)
    if rate != reference_rate:
        raise ValueError("Both phone legs must be sampled at 8 kHz")
    last_input = [entry[2] for entry in timeline if entry[0] == "utterance_end"][-1]
    audio = audio[last_input:]
    if len(audio) < len(reference):
        return 0.0
    energy = fftconvolve(audio ** 2, np.ones(len(reference)), mode="valid")
    scale = np.sqrt(np.maximum(energy, 1e-8) * (reference @ reference))
    return round(float(np.max(correlate(audio, reference, mode="valid", method="fft") / scale)), 4)


async def exercise(args, port, posts):
    procedure = args.scene == "tsi"
    operator = args.scene != "missatge"
    cases = {
        "tsi": ("tsi", "segona", "passos", "confirm", "handoff-direct"),
        "municipal": ("lookup", "long-followup", "send", "confirm", "handoff-direct"),
        "operadora": ("lookup", "long-followup", "handoff-direct"),
        "missatge": ("lookup", "send", "confirm"),
    }[args.scene]
    inputs = [caller_audio(args.clips if case in {"lookup", "long-followup"} else FIXTURES, case, snr_db=args.snr_db)
              for case in cases]
    async with AsyncExitStack() as stack:
        if operator:
            await stack.enter_async_context(operator_console(port, args.out, procedure))
        record = await capture(port, inputs, args.asr_url, args.out, interrupt=True, demo_phone=True,
                               interrupt_on_source=not operator, record_line=True, operator=operator,
                               interrupt_after=2 if procedure else 1, interrupt_delay=6 if procedure else 0,
                               interrupt_text="centre d'atencio primaria" if procedure else None)

    answers = [fold(s) for s in record["heard"]]
    if procedure:
        sent = [post["message"] for post in posts]
        cuts = [e["interrupcio"] for e in record["events"] if "interrupcio" in e]
        checks = {
            "selected_reissue": len(sent) == 1 and "1. Sol·licitar una reedició" in sent[0],
            "official_channel": len(sent) == 1 and "(CAP)" in sent[0] and "https://web.gencat.cat/" in sent[0],
            "interrupted_steps": any(cut.get("parlava") and "centre d'atencio primaria" in
                                     fold(cut.get("tallada") or "").replace("’", "'") for cut in cuts),
            "confirmation_heard": "vols que" in answers[2],
            "receipt_heard": "enviat" in answers[3],
        }
    else:
        checks = municipal_checks(record, answers, posts, args.scene)

    if operator:
        clip = FIXTURES / ("caller-operator-tsi.wav" if procedure else "caller-operator.wav")
        similarity = operator_match(args.out, record["timeline"], clip)
        record["operator_pcm_correlation"] = similarity
        checks["operator_audio"] = similarity >= 0.8
    turns = record["audio_latency_s"]
    answer_turns = turns[:-1] if operator else turns
    checks["first_audio_within_1_5s"] = len(turns) == len(inputs) and all(
        t["first"] is not None and 0 <= t["first"] <= 1.5 for t in turns)
    checks["answer_within_3s"] = all(
        t["answer"] is not None and 0 <= t["answer"] <= 3 for t in answer_turns)
    evidence = {"scene": args.scene, "caller_snr_db": args.snr_db, "passed": checks, "transport": "loopback BlueBubbles fixture",
                "posted_messages": [p["message"] for p in posts], **record}
    (args.out / "scene.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"scene": args.scene, "passed": checks, "heard": record["heard"]}, ensure_ascii=False))
    return all(checks.values())


def municipal_checks(record, answers, posts, scene):
    data = [e["dades_municipals"] for e in record["events"] if "dades_municipals" in e]
    rows = [r for result in data for r in result["resultats"]]
    checks = {"official_source": bool(data) and all(item.get("font") == SOURCE for item in data),
              "barcelona": {"municipi": "Barcelona", "any": 2024, "percentatge": "42.14"} in rows}
    if scene in {"operadora", "municipal"}:
        checks.update(
            interrupted=any(e.get("interrupcio", {}).get("parlava") for e in record["events"]),
            resumed_year={"municipi": "Badalona", "any": 2024, "percentatge": "33.2"} in rows)
        if scene == "operadora":
            checks["no_message"] = not posts
        else:
            message = posts[0]["message"] if len(posts) == 1 else ""
            checks["one_message"] = "Badalona (2024): 33,2 %" in message and SOURCE in message
            checks["receipt_heard"] = "enviat" in answers[3]
    else:
        text = posts[0]["message"] if posts else ""
        checks.update(interrupted_source=any("font" in fold(e.get("interrupcio", {}).get("tallada") or "")
                                                 for e in record["events"]),
                      confirmed_in_audio="enviat" in answers[-1],
                      one_message=len(posts) == 1 and posts[0].get("chatGuid") == "any;-;+12025550123",
                      content="Barcelona (2024): 42,14 %" in text and SOURCE in text)
    return checks


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scene", choices=["missatge", "operadora", "municipal", "tsi"])
    parser.add_argument("--clips", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--asr-url", required=True)
    parser.add_argument("--snr-db", type=int, choices=range(-10, 41), metavar="DB",
                        help="Add deterministic speech-shaped noise to each caller clip (-10 to 40 dB SNR)")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    port = free_port()
    fixture, posts = recording_bridge()
    env = {**os.environ, "DIGUI_REPTE": "4", "ASR_URL": args.asr_url, "CALL_LOG_DIR": str(args.out / "calls"),
           "BLUEBUBBLES_BASE_URL": f"http://127.0.0.1:{fixture.server_port}", "BLUEBUBBLES_DEMO_PHONE": "+12025550123",
           "BLUEBUBBLES_PASSWORD": "loopback-test"}
    resources = AsyncExitStack()
    try:
        if args.scene == "tsi":
            from gencat import telefon_mcp
            env.update(DIGUI_REPTE="012", MCP_URL=await resources.enter_async_context(telefon_mcp.running_server()))
        with (args.out / "server.log").open("w") as log:
            proc = subprocess.Popen([sys.executable, "-m", "gencat.voz.pipeline", "--port", str(port)],
                                    stdout=log, stderr=subprocess.STDOUT, env=env)
            try:
                async with httpx.AsyncClient(timeout=2) as client:
                    deadline = time.monotonic() + 180
                    while proc.poll() is None and time.monotonic() < deadline:
                        try:
                            r = await client.get(f"http://127.0.0.1:{port}/health/tts")
                            if r.is_success:
                                health = r.json()
                                if health["fixed_ready"] and not health["errors"]:
                                    (args.out / "tts-health.json").write_text(json.dumps(health, indent=2) + "\n")
                                    break
                        except httpx.TransportError:
                            pass
                        await asyncio.sleep(0.25)
                    else:
                        raise RuntimeError("Voice server or TTS did not start")
                return await exercise(args, port, posts)
            finally:
                proc.terminate()
                try:
                    proc.wait(10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
    finally:
        await resources.aclose()
        fixture.shutdown()
        fixture.server_close()


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
