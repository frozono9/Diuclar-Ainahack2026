"""TTS behind HTTP, the pluggable stage of the load test.

Contract (any other TTS can take Matxa's place by serving it):

    POST /tts   {"text": "...", "speaker": optional}   →   streamed PCM16 mono, little endian; header X-Sample-Rate
    GET  /health                                        →   {"ok": true, "backend": ..., "providers": [...]}

The load generator measures the time to the first byte as "first audio", so a streaming TTS is credited for
streaming. Matxa is not streaming: it synthesises the whole sentence, then sends it in 200 ms chunks.

    python -m eval.carga.tts_server --port 8002 [--cuda] [--sessions 4] [--threads 0]
"""
import argparse
import asyncio


def app(sessions=4, cuda=False, threads=0, model_path=None, cuda_mem_gib=1.5):
    from fastapi import FastAPI, Request
    from fastapi.responses import StreamingResponse

    from gencat.voz.matxa import SAMPLE_RATE, MatxaVoice

    pool = asyncio.Queue()
    voices = [MatxaVoice(model_path, use_cuda=cuda, threads=threads, cuda_mem_limit=cuda_mem_gib * 2**30 / sessions)
              for _ in range(sessions)]
    for v in voices:
        pool.put_nowait(v)
    api = FastAPI()

    @api.get("/health")
    def health():
        return {"ok": True, "backend": "matxa", "sessions": sessions, "providers": voices[0].sess.get_providers()}

    @api.post("/tts")
    async def tts(request: Request):
        text = (await request.json()).get("text", "")
        voice = await pool.get()
        try:
            pcm = await asyncio.to_thread(voice.say_pcm16, text)
        finally:
            pool.put_nowait(voice)
        step = SAMPLE_RATE // 5 * 2  # 200 ms, as MatxaTTSService sends it to Pipecat

        async def chunks():
            for i in range(0, len(pcm), step):
                yield pcm[i:i + step]

        return StreamingResponse(chunks(), media_type="application/octet-stream",
                                 headers={"X-Sample-Rate": str(SAMPLE_RATE)})

    return api


def main(argv=None):
    import uvicorn
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--sessions", type=int, default=4, help="ONNX sessions: sentences synthesised at the same time")
    ap.add_argument("--threads", type=int, default=0, help="intra-op threads per session (0: all cores)")
    ap.add_argument("--cuda", action="store_true", help="CUDAExecutionProvider (onnxruntime-gpu)")
    ap.add_argument("--model", default=None, help="the ONNX file (default: download from Hugging Face)")
    ap.add_argument("--cuda-mem-gib", type=float, default=1.5, help="GPU memory for all sessions together")
    args = ap.parse_args(argv)
    uvicorn.run(app(args.sessions, args.cuda, args.threads, args.model, args.cuda_mem_gib), host=args.host,
                port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
