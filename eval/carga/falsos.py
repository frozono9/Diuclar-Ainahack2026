"""Fake LLM, ASR and TTS servers for testing the load generator without a GPU (tests/test_carga.py).

One FastAPI app serves the three contracts:
  POST /v1/chat/completions   OpenAI streaming, as vLLM sends it (content in small pieces, tool calls, usage)
  POST /transcribe            eval/voz/asr_server.py
  POST /tts                   eval/carga/tts_server.py
  GET  /metrics               a few vLLM counters

`slots` emulates a GPU: at most that many LLM requests are served at once, the rest wait, so latency grows with load
and the ladder finds a capacity. Bound to 127.0.0.1 only.
"""
import asyncio
import json
import socket
import threading
import time


class Fake:
    def __init__(self, ttft_s=0.02, tok_s=0.002, asr_s=0.02, tts_s=0.01, slots=None, fail_llm=False, reply=None):
        self.ttft_s, self.tok_s, self.asr_s, self.tts_s = ttft_s, tok_s, asr_s, tts_s
        self.slots, self.fail_llm = slots, fail_llm
        self.reply = reply or (lambda body: {"content": "D'acord. Li explico el tràmit ara mateix."})
        self.bodies, self.asr_calls, self.tts_texts = [], 0, []
        self.generated = 0

    def app(self):
        from fastapi import FastAPI, Request
        from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
        api = FastAPI()
        sem = asyncio.Semaphore(self.slots) if self.slots else None

        @api.post("/v1/chat/completions")
        async def chat(request: Request):
            body = await request.json()
            self.bodies.append(body)
            if self.fail_llm:
                return JSONResponse({"error": "boom"}, status_code=500)
            out = self.reply(body)

            async def stream():
                if sem:
                    await sem.acquire()
                try:
                    yield f"data: {json.dumps({'choices': [{'delta': {'role': 'assistant'}}]})}\n\n"
                    await asyncio.sleep(self.ttft_s)
                    text, n = out.get("content") or "", 0
                    for i in range(0, len(text), 4):
                        yield f"data: {json.dumps({'choices': [{'delta': {'content': text[i:i + 4]}}]})}\n\n"
                        n += 1
                        await asyncio.sleep(self.tok_s)
                    for i, (name, args) in enumerate(out.get("tool_calls") or []):
                        d = {"tool_calls": [{"index": i, "id": f"c{i}", "function": {"name": name,
                                                                                     "arguments": json.dumps(args)}}]}
                        yield f"data: {json.dumps({'choices': [{'delta': d}]})}\n\n"
                        n += 8
                    self.generated += n
                    usage = {"prompt_tokens": len(json.dumps(body["messages"])) // 3, "completion_tokens": n}
                    yield f"data: {json.dumps({'choices': [], 'usage': usage})}\n\n"
                    yield "data: [DONE]\n\n"
                finally:
                    if sem:
                        sem.release()

            return StreamingResponse(stream(), media_type="text/event-stream")

        @api.post("/transcribe")
        async def transcribe(request: Request):
            await request.body()
            self.asr_calls += 1
            await asyncio.sleep(self.asr_s)
            return {"text": "hola", "ms": int(self.asr_s * 1000)}

        @api.post("/tts")
        async def tts(request: Request):
            text = (await request.json())["text"]
            self.tts_texts.append(text)
            await asyncio.sleep(self.tts_s)
            pcm = b"\0\0" * int(22050 * len(text) / 14)  # 14 characters per second of audio

            async def chunks():
                for i in range(0, len(pcm), 8820):
                    yield pcm[i:i + 8820]

            return StreamingResponse(chunks(), headers={"X-Sample-Rate": "22050"})

        @api.get("/metrics")
        async def metrics():
            return PlainTextResponse(f"# HELP x\nvllm:generation_tokens_total{{model=\"m\"}} {self.generated}\n"
                                     f"vllm:kv_cache_usage_perc{{model=\"m\"}} 0.25\n")

        return api


class Served:
    """Run an ASGI app with uvicorn in a thread on 127.0.0.1 and a free port."""

    def __init__(self, app):
        import uvicorn
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error",
                                                    lifespan="off"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self):
        self.thread.start()
        for _ in range(200):
            if self.server.started:
                return self
            time.sleep(0.02)
        raise RuntimeError("fake server did not start")

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(timeout=5)
