"""Rate-limited access to the Aina Hack team's shared API."""
import asyncio
from contextvars import ContextVar

import httpx

from gencat.aina_api import API_KEY, BASE_URL

ROLES = {
    "alia-40b": "agent", "prelude-9b": "agent", "deepseek-v4-flash": "agent", "gemma4": "agent",
    "glm5.3": "agent", "glm5.3-flash": "agent", "qwen3.6": "agent", "qwen4-35b-a3b": "agent",
    "whisper": "asr", "whisper-large-v3-ca": "asr", "kokoro": "tts", "matxa-tts-ca": "tts",
    "salamandra-ta-7b": "translation", "catdecide-1": "decision",
    "qwen3-embedding": "embedding", "rerank": "rerank",
}
LOCAL_QUEUE_SECONDS = ContextVar("aina_local_queue_seconds", default=0.0)


def connection(rpm):
    lock, next_request = asyncio.Lock(), 0.0
    gap = 60 / rpm

    async def pace(request):
        nonlocal next_request
        loop = asyncio.get_running_loop()
        start = loop.time()
        async with lock:
            await asyncio.sleep(max(0, next_request - loop.time()))
            next_request = loop.time() + gap
        LOCAL_QUEUE_SECONDS.set(LOCAL_QUEUE_SECONDS.get() + loop.time() - start)

    return httpx.AsyncClient(base_url=BASE_URL, headers={"Authorization": f"Bearer {API_KEY}"},
                             event_hooks={"request": [pace]}, timeout=httpx.Timeout(70, connect=10))


async def catalog(client):
    response = await client.get("models")
    response.raise_for_status()
    return sorted(item["id"] for item in response.json()["data"])


def safe_error(exc):
    return f"{type(exc).__name__}: {exc}".replace(API_KEY, "[redacted]")[:500] if API_KEY else type(exc).__name__
