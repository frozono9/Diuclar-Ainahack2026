"""The demo's screens end to end, without a GPU: the iPhone PWA (/telefon) and the operator console (/consola).

  Chromium as an iPhone 16e (390×844, ×3) ──/ws──▶ gencat.voz.pipeline (VAD, Whisper on CPU, VoiceAgent, Matxa)
     fake microphone = a Catalan wav (Matxa «pere»)          │            ├──▶ telefon_mcp (real)
  Chromium at 1920×1080 ◀── /consola/events, /consola/audio ─┘            └──▶ scripted LLM (eval.voz.e2e_local)

A full call: dial 012, the greeting, the citizen's request, the keypad (an impossible NIE, then a DNI), the operator
takes the call from the console, hang up; then a dropped line. Every screen is saved, and each phone screen is put
next to the iOS reference images (/tmp/ios-llamada-ref) in <out>/comparacio.

    uv run --extra voz python -m eval.voz.e2e_pantalles --out out/pantalles

Needs Node with Playwright: set PLAYWRIGHT_NODE_PATH to the node_modules that holds `playwright` (default: the
global npm root of @playwright/mcp).
"""
import argparse
import json
import os
import pathlib
import subprocess
import sys
import time

import numpy as np

from eval.voz.e2e_local import call, free_port

ROOT = pathlib.Path(__file__).resolve().parents[2]
CITIZEN = "Bon dia, vull demanar l'ajut per als llibres de text del meu fill."
LEAD_S = 15  # ring + greeting before the citizen speaks (Matxa on CPU)
REFS = {  # phone screen → iOS reference image
    "telefon-02-teclat-012": "06-macrumors-ios26-1-teclat.jpg",
    "telefon-04-en-trucada": "07-apple-newsroom-ios26-hold-assist.jpg",
    "telefon-05-silencia": "08-apple-newsroom-ios26-traduccio-trucada.jpg",
    "telefon-03-trucant": "05-apple-ca-en-trucada-espera.png",
    "telefon-09-finalitzada": "05-apple-ca-en-trucada-espera.png",
}


def citizen_wav(path):
    """The citizen as a 16-bit wav for Chrome's fake microphone: silence while it rings and greets, then the request."""
    import soundfile as sf
    from gencat.voz.matxa import MatxaVoice
    voice = MatxaVoice(speaker="pere")
    speech = np.asarray(voice.say(CITIZEN), dtype=np.float32)
    rate = 22050
    audio = np.concatenate([np.zeros(LEAD_S * rate, np.float32), speech, np.zeros(2 * rate, np.float32)])
    sf.write(path, audio, rate, subtype="PCM_16")
    return path


def side_by_side(shots, refs_dir, out):
    """Each phone screenshot next to its iOS reference, at the same height."""
    from PIL import Image
    out.mkdir(parents=True, exist_ok=True)
    made = []
    for shot, ref in REFS.items():
        a, b = shots / f"{shot}.png", refs_dir / ref
        if not a.exists() or not b.exists():
            continue
        ia, ib = Image.open(a).convert("RGB"), Image.open(b).convert("RGB")
        h = 1400
        ia = ia.resize((round(ia.width * h / ia.height), h))
        ib = ib.resize((round(ib.width * h / ib.height), h))
        canvas = Image.new("RGB", (ia.width + ib.width + 60, h + 40), "white")
        canvas.paste(ia, (20, 20))
        canvas.paste(ib, (ia.width + 40, 20))
        target = out / f"{shot}.png"
        canvas.save(target)
        made.append(target)
    return made


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="out/pantalles")
    ap.add_argument("--stt", default="Systran/faster-whisper-medium")
    ap.add_argument("--refs", default="/tmp/ios-llamada-ref")
    args = ap.parse_args(argv)
    out = pathlib.Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    node_path = os.environ.get("PLAYWRIGHT_NODE_PATH") or str(pathlib.Path(subprocess.run(
        ["npm", "root", "-g"], capture_output=True, text=True).stdout.strip()) / "@playwright" / "mcp" / "node_modules")
    mcp_port, llm_port, voice_port = free_port(), free_port(), free_port()
    print("ports: mcp", mcp_port, "llm", llm_port, "voice", voice_port, flush=True)
    wav = citizen_wav(out / "ciutada.wav")
    procs = []
    try:
        procs.append(subprocess.Popen([sys.executable, "-m", "gencat.telefon_mcp", "--port", str(mcp_port)], cwd=ROOT,
                                      stdout=open(out / "mcp.log", "w"), stderr=subprocess.STDOUT))
        procs.append(subprocess.Popen([sys.executable, "-m", "eval.voz.e2e_local", "--serve-fake-llm", str(llm_port)],
                                      cwd=ROOT, stdout=open(out / "llm.log", "w"), stderr=subprocess.STDOUT))
        env = {**os.environ, "LLM_URL": f"http://127.0.0.1:{llm_port}/v1", "MCP_URL": f"http://127.0.0.1:{mcp_port}",
               "STT_MODEL": args.stt, "STT_DEVICE": "cpu", "STT_COMPUTE": "int8", "STT_TTFS": "25", "TTS_TIMEOUT": "20",
               "USER_TURN_STOP_TIMEOUT": "30", "CALL_LOG_DIR": str(out / "calls")}
        procs.append(subprocess.Popen([sys.executable, "-m", "gencat.voz.pipeline", "--port", str(voice_port)],
                                      cwd=ROOT, env=env, stdout=open(out / "voice.log", "w"), stderr=subprocess.STDOUT))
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
        # the warm-up call of the demo: the first call loads Whisper, the VAD and Matxa (~25 s on CPU) while the
        # browser keeps streaming, and the citizen's words would reach a pipeline that is not listening yet
        import asyncio
        asyncio.run(call(voice_port, []))
        print("warm-up call done", flush=True)
        headers = httpx.get(f"http://127.0.0.1:{voice_port}/consola").headers
        print("frame headers on /consola:", {k: v for k, v in headers.items()
                                             if k.lower() in ("x-frame-options", "content-security-policy")} or "none")
        run = subprocess.run(["node", str(ROOT / "eval" / "voz" / "pantalles.cjs"), f"http://127.0.0.1:{voice_port}",
                              str(wav), str(out / "captures")], env={**os.environ, "NODE_PATH": node_path}, timeout=900)
        made = side_by_side(out / "captures", pathlib.Path(args.refs), out / "comparacio")
        print("comparisons:", *map(str, made), sep="\n  ")
        time.sleep(2)  # the server writes the call log when the pipeline ends
        for f in sorted((out / "calls").glob("*.json")):
            rec = json.loads(f.read_text())
            print(f.name)
            for e in rec["events"]:
                print("  ", json.dumps({k: v for k, v in e.items() if k not in ("t", "tts")}, ensure_ascii=False)[:220])
        return run.returncode
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    sys.exit(main())
