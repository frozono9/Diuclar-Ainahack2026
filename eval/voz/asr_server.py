"""Whisper behind HTTP, for test calls (mn5/prova.sbatch) and the load study (eval/carga/servir.py).

Two backends of the same model (the 3370h fine-tune):
- transformers (default): BSC-LT/whisper-large-v3-ca-punctuated-3370h in fp16. faster-whisper needs CUDA 12 and the
  MN5 container has CUDA 13, so this is what layer C measured.
- faster-whisper: BSC-LT/faster-whisper-large-v3-ca-punctuated-3370h in fp16, what gencat/voz/pipeline.py runs by
  default, with Pipecat's beam (5). About 4× faster per turn on an A100 (docs/carga.md).

    POST /transcribe?language=ca[&prompt=...][&mode=look]   body: 16 kHz mono PCM16 (little endian)
      →  {"text", "ms", "avg_logprob", "no_speech_prob", "compression_ratio", "temperature", "verdict", "why"}

`verdict` (gencat/voz/asr_qualitat.py): ok, dubtos or soroll; `text` is always the raw transcript, so older
clients keep working. `prompt`: the agent's last sentence as Whisper's initial prompt (when --prompt-context).
`mode=look`: the barge-in looks (gencat/voz/interrupcions.py), every 0.3 s while Digui speaks: greedy, no
temperature fallback, no prompt. The transformers backend returns no confidence (verdict from the text alone).

    python -m eval.voz.asr_server --model <path> --port <port> [--backend faster-whisper] [--beam 5]
"""
import argparse
import asyncio
import threading
import time

import numpy as np


def transformers_backend(model_path, device):
    import torch
    from transformers import pipeline
    dtype = torch.float16 if device.startswith("cuda") else torch.float32
    asr = pipeline("automatic-speech-recognition", model=model_path, dtype=dtype, device=device)

    def run(audio, language, prompt=None, look=False):
        kw = {"task": "transcribe", **({"language": language} if language not in ("", "auto") else {})}
        extra = {"chunk_length_s": 30, "stride_length_s": 5} if len(audio) > 30 * 16000 else {}
        out = asr({"raw": audio, "sampling_rate": 16000}, generate_kwargs=kw, **extra)
        return {"text": (out.get("text") or "").strip()}
    return run


def faster_whisper_backend(model_path, device, beam, workers=1, fallback=True, vad=False, prompt=None,
                           hotwords=None):
    """prompt/hotwords: static, for every final transcript (a per-request prompt replaces the static one)."""
    from faster_whisper import WhisperModel

    from gencat.voz import asr_qualitat
    model = WhisperModel(model_path, device="cuda" if device.startswith("cuda") else "cpu",
                         device_index=int(device.split(":")[1]) if ":" in device else 0,
                         compute_type="float16" if device.startswith("cuda") else "int8", num_workers=workers)

    def run(audio, language, request_prompt=None, look=False):
        kw = {"language": None if language in ("", "auto") else language, "beam_size": 1 if look else beam,
              "vad_filter": vad and not look}
        if look or not fallback:
            kw["temperature"] = 0.0
        if not look:
            kw["initial_prompt"] = request_prompt or prompt
            kw["hotwords"] = hotwords
        segments, _ = model.transcribe(audio, **kw)
        return asr_qualitat.features(list(segments), duration_s=round(len(audio) / 16000, 2))
    return run


def app(model_path, device="cuda:0", backend="transformers", beam=5, workers=1, fallback=True, vad=False,
        prompt=None, hotwords=None, prompt_context=False):
    from fastapi import FastAPI, Request

    from gencat.voz import asr_qualitat
    run = (faster_whisper_backend(model_path, device, beam, workers, fallback, vad, prompt, hotwords)
           if backend == "faster-whisper" else transformers_backend(model_path, device))
    # one transcription before serving: a backend that loads but cannot run (cuDNN missing for CTranslate2's
    # convolutions, say) fails here, before /health answers, not on the first caller's turn
    run(np.zeros(16000, dtype=np.float32), "ca")
    # one transcription at a time per worker (transformers: always one); more wait their turn
    lock = threading.Semaphore(workers if backend == "faster-whisper" else 1)
    api = FastAPI()

    def locked(audio, language, request_prompt, look):
        with lock:
            return run(audio, language, request_prompt, look)

    @api.get("/health")
    def health():
        return {"ok": True, "model": model_path, "backend": backend,
                **({"beam": beam, "workers": workers, "fallback": fallback, "vad": vad, "prompt": bool(prompt),
                    "hotwords": bool(hotwords), "prompt_context": prompt_context}
                   if backend != "transformers" else {})}

    @api.post("/transcribe")
    async def transcribe(request: Request, language: str = "ca", prompt: str = "", mode: str = "final"):
        audio = np.frombuffer(await request.body(), dtype="<i2").astype(np.float32) / 32768
        t0 = time.monotonic()
        request_prompt = prompt.strip()[-400:] if prompt_context and prompt.strip() else None
        # the event loop keeps answering /health
        info = await asyncio.to_thread(locked, audio, language, request_prompt, mode == "look")
        verdict, why = asr_qualitat.reason(info)
        return {**info, "ms": int(1000 * (time.monotonic() - t0)), "verdict": verdict, "why": why}

    return api


def main(argv=None):
    import uvicorn
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--device", default="cuda:0")
    ap.add_argument("--backend", default="transformers", choices=("transformers", "faster-whisper"))
    ap.add_argument("--beam", type=int, default=5, help="faster-whisper beam (Pipecat's WhisperSTTService: 5; "
                                                         "layer B measured 1)")
    ap.add_argument("--workers", type=int, default=1, help="faster-whisper: transcriptions at once on the GPU")
    ap.add_argument("--no-fallback", dest="fallback", action="store_false",
                    help="faster-whisper: temperature 0 only (default: its fallback 0, 0.2 … 1.0)")
    ap.add_argument("--vad-filter", action="store_true", help="faster-whisper: its Silero VAD before decoding")
    ap.add_argument("--prompt", default=None, help="faster-whisper: a static initial prompt for final transcripts")
    ap.add_argument("--hotwords", default=None, help="faster-whisper: static hotwords for final transcripts")
    ap.add_argument("--prompt-context", action="store_true",
                    help="use the request's ?prompt= (the agent's last sentence) as the initial prompt")
    # default: bound on the node so the login node can forward it (as vLLM in the benchmark jobs); MN5's internal
    # network only. The load study (eval/carga/servir.py) passes 127.0.0.1.
    ap.add_argument("--host", default="0.0.0.0")
    args = ap.parse_args(argv)
    uvicorn.run(app(args.model, args.device, args.backend, args.beam, args.workers, args.fallback, args.vad_filter,
                    args.prompt, args.hotwords, args.prompt_context),
                host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
