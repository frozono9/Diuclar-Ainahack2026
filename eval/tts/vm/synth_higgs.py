"""Higgs TTS 3 4B (Boson AI, research/NC licence) behind SGLang-Omni on 127.0.0.1:18000, streaming (SSE).

Clones the same OpenSLR 69 female voice as OmniVoice. Per sentence: time to the first audio chunk and to the end.
VRAM is the whole GPU (the server is another process), from VRAM_BASE_MB measured before the server started.
"""
import base64
import io
import json
import os
import time

import numpy as np
import requests
import soundfile as sf

from comun import B, Run, Vram

URL = "http://127.0.0.1:18000/v1/audio/speech"
REF = str(B / "in" / "ref" / "caf_09901_02143620428.wav")
REF_TEXT = "Al mar Mort resulta molt fàcil fer-hi el mort"


def say(text):
    t0 = time.perf_counter()
    first, parts, sr = None, [], 24000
    body = {"input": text, "references": [{"audio_path": REF, "text": REF_TEXT}], "stream": True}
    with requests.post(URL, json=body, stream=True, timeout=120) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line or not line.startswith(b"data: ") or line == b"data: [DONE]":
                continue
            ev = json.loads(line[6:])
            if ev.get("finish_reason") == "stop":
                break
            data = (ev.get("audio") or {}).get("data")
            if not data:
                continue
            if first is None:
                first = time.perf_counter() - t0
            raw = base64.b64decode(data)
            try:
                w, sr = sf.read(io.BytesIO(raw), dtype="float32")
            except Exception:  # noqa: BLE001 - headerless PCM16
                w = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768
            parts.append(w.reshape(-1) if w.ndim == 1 else w.mean(axis=1))
    wav = np.concatenate(parts) if parts else np.zeros(0, np.float32)
    return wav, sr, {"primer_fragment_s": round(first, 4) if first is not None else None, "fragments": len(parts)}


vram = Vram()
Run("higgs", say, repo="bosonai/higgs-tts-3-4b", revision="239f63fb7b02b1aa085f98d9efae5e35cc5523e8",
    servidor="sglang-omni " + os.environ.get("SGLO_COMMIT", "?"), ref=REF, ref_text=REF_TEXT, streaming=True,
    licencia="Boson Higgs TTS 3 Research and Non-Commercial").go(vram).write()
