"""The TTS behind HTTP, on the GPU next to the LLM and Whisper (mn5/prova.sbatch and the load study), as
eval/voz/asr_server.py is for the ASR. The pipeline on the box reaches it with TTS_URL, through the tunnel.

    POST /synthesize  {"text": "...", "language": "ca"|"es"}  →  16-bit mono PCM, little endian, sent in 200 ms
                      chunks. Headers: X-Sample-Rate, X-Synth-Ms (server time through synthesis, including queue),
                      X-Cache (hit|miss), X-TTS-Backend
    POST /tts         the same: the load study's contract (eval/carga/tts_server.py), so gen.py measures it as is
    GET  /health      {"ok": true, "backend", "sample_rate", "steps", "voice", "cache": {...}, "batches": ...}

One synthesis at a time on the GPU. OmniVoice can take several queued sentences in one generate() call.
Vermut uses one sentence per call. The fixed lines of gencat.voz.frases are synthesised at start and
answered from memory.

    python -m eval.voz.tts_server --port <port> [--backend omnivoice|matxa|vermut] [--steps 32] [--voice M] \
        [--model <dir>] [--batch 8] [--no-warm] [--vermut-cache <manifest.json>] [--host 0.0.0.0]
"""
import argparse
import asyncio
import time

CHUNK_S = 0.2


class Batcher:
    """One worker that owns the voice. Each request waits for its turn; the worker takes every request queued so
    far (up to `size`) into one call to the voice."""

    def __init__(self, voice, size=8):
        self.voice, self.size = voice, max(1, size)
        self.queue = asyncio.Queue()
        self.batches = self.items = 0
        self.max_batch = 0
        self.task = None

    def start(self):
        if self.task is None or self.task.done():  # never leave /synthesize waiting on a dead worker
            self.task = asyncio.get_running_loop().create_task(self._work())

    async def say(self, text, language):
        self.start()
        fut = asyncio.get_running_loop().create_future()
        await self.queue.put((text, language, fut, time.monotonic()))
        return await fut

    def _run(self, texts, langs):
        """PCM or the exception, per text. A batch that fails is retried one by one, so one bad sentence (a CUDA
        out-of-memory on a long one, say) does not fail the calls batched with it."""
        batch = getattr(self.voice, "say_pcm16_batch", None)
        if batch and len(texts) > 1:
            try:
                return batch(texts, langs)
            except Exception:  # noqa: BLE001
                pass
        out = []
        for t, lang in zip(texts, langs):
            try:
                out.append(self.voice.say_pcm16(t, lang))
            except Exception as e:  # noqa: BLE001
                out.append(e)
        return out

    async def _work(self):
        while True:
            items = [await self.queue.get()]
            while len(items) < self.size and not self.queue.empty():
                items.append(self.queue.get_nowait())
            t0 = time.monotonic()
            try:
                out = await asyncio.to_thread(self._run, [i[0] for i in items], [i[1] for i in items])
                ms = int(1000 * (time.monotonic() - t0))
                for (_, _, fut, _), pcm in zip(items, out):
                    if fut.done():
                        continue
                    if isinstance(pcm, Exception):
                        fut.set_exception(pcm)
                    else:
                        fut.set_result((pcm, ms, len(items)))
            except Exception as e:  # noqa: BLE001 - every waiting request gets the error, the worker goes on
                for _, _, fut, _ in items:
                    if not fut.done():
                        fut.set_exception(e)
            self.batches += 1
            self.items += len(items)
            self.max_batch = max(self.max_batch, len(items))


def make_voice(backend, steps=32, voice="M", model=None, device="cuda:0", matxa_cuda=False):
    if backend == "omnivoice":
        from gencat.voz.omnivoice import OmniVoiceVoice
        return OmniVoiceVoice(voice=voice, steps=steps, device=device, model_path=model)
    if backend == "matxa":
        from gencat.voz.matxa import MatxaVoice
        return MatxaVoice(model, use_cuda=matxa_cuda)
    if backend == "vermut":
        from gencat.voz.vermut import VermutVoice
        return VermutVoice(model)
    raise ValueError(f"unknown backend {backend}")


def gpu_memory():
    try:
        import torch
        if torch.cuda.is_available():
            return {"max_allocated_mb": round(torch.cuda.max_memory_allocated() / 2**20)}
    except ImportError:
        pass
    return {}


def app(voice, backend="omnivoice", batch=8, warm=True, cache=None):
    """The FastAPI app around a voice (any gencat.voz.tts voice). `warm` synthesises the fixed lines first
    (blocking): /health answers once they are cached."""
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse, StreamingResponse

    from gencat.voz.tts import PhraseCache, guess_language, sentences
    cache = cache if cache is not None else PhraseCache()
    if warm:
        from gencat.voz.frases import spoken
        cache.warm(voice, spoken())
    batcher = Batcher(voice, 1 if backend == "vermut" else batch)
    api = FastAPI()

    @api.get("/health")
    def health():
        return {"ok": True, "backend": backend, "sample_rate": voice.sample_rate,
                "steps": getattr(voice, "steps", None), "voice": getattr(voice, "voice", None),
                "cache": {"sentences": len(cache), "hits": cache.hits, "misses": cache.misses, "warm_s": cache.warm_s,
                          "errors": cache.errors[:5]},
                "batches": batcher.batches, "items": batcher.items, "max_batch": batcher.max_batch, **gpu_memory()}

    async def synthesize(request: Request):
        body = await request.json()
        text = str(body.get("text", ""))[:2000].strip()
        language = body.get("language") or None
        if language not in (None, "ca", "es"):
            return JSONResponse({"error": "language must be ca or es"}, status_code=400)
        t0 = time.monotonic()
        # sentence by sentence, as the cache was filled: a greeting sent whole is still a hit
        parts = [cache.get(s) for s in sentences(text)]
        hit = all(p is not None for p in parts)
        missing = [s for s, p in zip(sentences(text), parts) if p is None]
        n = 0
        if missing:  # all at once, so they share one generate() call
            out = await asyncio.gather(*[batcher.say(s, language or guess_language(s)) for s in missing])
            new = iter(o[0] for o in out)
            n = max(o[2] for o in out)
            parts = [p if p is not None else next(new) for p in parts]
        pcm = b"".join(parts)
        ms = int(1000 * (time.monotonic() - t0))
        step = int(voice.sample_rate * CHUNK_S) * 2

        async def chunks():
            for i in range(0, len(pcm), step):
                yield pcm[i:i + step]

        return StreamingResponse(chunks(), media_type="application/octet-stream", headers={
            "X-Sample-Rate": str(voice.sample_rate), "X-Synth-Ms": str(ms), "X-Cache": "hit" if hit else "miss",
            "X-Batch": str(n), "X-TTS-Backend": backend})

    api.post("/synthesize")(synthesize)
    api.post("/tts")(synthesize)
    return api


def main(argv=None):
    import uvicorn
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--backend", default="omnivoice", choices=("omnivoice", "matxa", "vermut"))
    ap.add_argument("--steps", type=int, default=32, help="OmniVoice decoding steps (16 is faster, docs/tts.md)")
    ap.add_argument("--voice", default="M", help="OmniVoice voice: M or F (gencat/voz/veus)")
    ap.add_argument("--model", default=None, help="local model directory (required for Vermut)")
    ap.add_argument("--device", default="cuda:0", help="OmniVoice device. For Vermut set CUDA_VISIBLE_DEVICES")
    ap.add_argument("--matxa-cuda", action="store_true")
    ap.add_argument("--batch", type=int, default=8, help="most sentences per generate() call")
    ap.add_argument("--no-warm", action="store_true", help="do not synthesise the fixed lines at start")
    ap.add_argument("--vermut-cache", help="manifest of fixed PCM generated by this Vermut model")
    # default: bound on the node so the login node can forward it (as asr_server.py); MN5's internal network only.
    # The load study and any test on the box pass 127.0.0.1.
    ap.add_argument("--host", default="0.0.0.0")
    args = ap.parse_args(argv)
    if args.vermut_cache and args.backend != "vermut":
        ap.error("--vermut-cache requires --backend vermut")
    t0 = time.monotonic()
    voice = make_voice(args.backend, args.steps, args.voice, args.model, args.device, args.matxa_cuda)
    print(f"loaded {args.backend} in {time.monotonic() - t0:.1f} s", flush=True)
    cache = None
    if args.vermut_cache:
        from gencat.voz.vermut import load_phrase_cache
        cache = load_phrase_cache(args.vermut_cache, args.model, voice.sample_rate)
        print(f"loaded {len(cache)} fixed Vermut phrases", flush=True)
    api = app(voice, args.backend, args.batch, warm=not args.no_warm, cache=cache)
    print(f"ready in {time.monotonic() - t0:.1f} s", flush=True)
    uvicorn.run(api, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
