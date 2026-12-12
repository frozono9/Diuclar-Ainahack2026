"""Shared by the per-candidate synthesis scripts on the Colab VM: inputs, timing, peak VRAM and outputs.

Layout under $TTS_B (default /content/tts): in/frases.jsonl, in/ref/*.wav, out/<candidate>/<item>__<k>.wav plus
out/<candidate>/meta.json. One process per candidate, so the NVML peak is that candidate's alone.
"""
import json
import os
import pathlib
import platform
import sys
import threading
import time

import numpy as np
import soundfile as sf

B = pathlib.Path(os.environ.get("TTS_B", "/content/tts"))
SMOKE = os.environ.get("TTS_SMOKE") == "1"
WARMUP = ["Bon dia, això és una prova.", "Gràcies per trucar."]


def frases():
    items = [json.loads(line) for line in open(B / "in" / "frases.jsonl")]
    return items[:2] if SMOKE else items


class Vram:
    """Peak memory used on GPU 0 (NVML, every 20 ms), CUDA context included."""

    def __init__(self):
        self.peak = self.base = None
        try:
            import pynvml
            pynvml.nvmlInit()
            self.h = pynvml.nvmlDeviceGetHandleByIndex(0)
            self.nv = pynvml
            self.base = float(os.environ["VRAM_BASE_MB"]) if os.environ.get("VRAM_BASE_MB") else self.used()
            self.peak = self.base
            self.name = pynvml.nvmlDeviceGetName(self.h)
            self.name = self.name.decode() if isinstance(self.name, bytes) else self.name
        except Exception as e:  # noqa: BLE001 - a CPU-only run still records timings
            print("nvml:", e, flush=True)
            return
        self.stop = False
        threading.Thread(target=self._loop, daemon=True).start()

    def used(self):
        return self.nv.nvmlDeviceGetMemoryInfo(self.h).used / 2**20

    def _loop(self):
        while not self.stop:
            self.peak = max(self.peak, self.used())
            time.sleep(0.02)


class Run:
    """Times each sentence and writes its wav. `synth(text) -> (float waveform, sr)`; `sync()` waits for the GPU."""

    def __init__(self, name, synth, sync=None, **meta):
        self.name, self.synth, self.sync = name, synth, sync or (lambda: None)
        self.dir = B / "out" / name
        self.dir.mkdir(parents=True, exist_ok=True)
        self.meta = {"candidato": name, "python": sys.version.split()[0], "host": platform.node(), **meta}

    def _timed(self, text):
        self.sync()
        t = time.perf_counter()
        wav, sr, *extra = self.synth(text)  # a streaming synth adds a dict (e.g. time to first chunk)
        self.sync()
        secs = time.perf_counter() - t
        self.extra = extra[0] if extra else {}
        return np.asarray(wav, dtype=np.float32).reshape(-1), int(sr), secs

    def go(self, vram=None, save=True):
        for w in WARMUP:
            self._timed(w)
        rows = []
        for it in frases():
            for k, text in enumerate(it["spoken"]):
                wav, sr, secs = self._timed(text)
                dur = wav.size / sr if sr else 0.0
                name = f"{it['id']}__{k}.wav"
                if save:
                    peak = float(np.max(np.abs(wav))) if wav.size else 0.0
                    sf.write(self.dir / name, wav / peak * 0.95 if peak > 1.0 else wav, sr, subtype="PCM_16")
                rows.append({"id": it["id"], "k": k, "wav": name, "text": text, "sr": sr, "secs": round(secs, 4),
                             "audio_s": round(dur, 3), "rtf": round(secs / dur, 4) if dur else None, **self.extra})
                print(f"{self.name} {it['id']}#{k} {secs*1000:.0f} ms, {dur:.2f} s", flush=True)
        self.meta["frases"] = rows
        if vram is not None and vram.peak is not None:
            self.meta.update(gpu=vram.name, vram_base_mb=round(vram.base), vram_peak_mb=round(vram.peak))
        return self

    def write(self, suffix=""):
        (self.dir / f"meta{suffix}.json").write_text(json.dumps(self.meta, ensure_ascii=False, indent=1))
        print("written", self.dir / f"meta{suffix}.json", flush=True)


def cuda_sync():
    import torch
    return torch.cuda.synchronize
