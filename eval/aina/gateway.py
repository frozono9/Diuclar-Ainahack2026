"""Authenticated OpenAI-compatible transport for the closed-model comparison."""
import hashlib
import json
import os
from pathlib import Path

import httpx

EFFORT = {
    "claude-fable-5-2": "high",
    "gpt-6.2-astra": "medium",
    "gpt-6.2-sol": "medium",
    "claude-haiku-5-5": None,
}


class GatewayTransport(httpx.AsyncHTTPTransport):
    async def handle_async_request(self, request):
        if request.method == "POST":
            body = json.loads(await request.aread())
            body.pop("chat_template_kwargs", None)
            effort = EFFORT[body["model"]]
            if effort:
                body["reasoning_effort"] = effort
            headers = dict(request.headers)
            del headers["content-length"]
            request = httpx.Request("POST", request.url, json=body, headers=headers,
                                    extensions=request.extensions)
        return await super().handle_async_request(request)


def connection(url):
    key = os.environ["DIGUI_GATEWAY_KEY"]

    def authorize(request):
        request.headers["Authorization"] = f"Bearer {key}"
        return request

    return httpx.AsyncClient(base_url=url, transport=GatewayTransport(),
                             auth=authorize,
                             timeout=httpx.Timeout(120, connect=10))


def profiles(catalog):
    missing = set(EFFORT) - set(catalog)
    if missing:
        raise ValueError(f"Missing gateway models: {sorted(missing)}")
    return [{"id": name, "model": name, "thinking": bool(effort), "reasoning_effort": effort,
             "max_tokens": 4096 if effort else 512} for name, effort in EFFORT.items()]


def fingerprint():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
