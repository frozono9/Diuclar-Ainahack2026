"""Streaming JSON-constrained chat against Ollama (local) or any OpenAI-compatible server (vLLM on MN5/H100).

Backend is chosen with GENCAT_LLM:
  ollama:<model>                 (default: ollama:ainahack-salamandra:2606-q5)
  openai:<base_url>|<model>      e.g. openai:http://localhost:8000/v1|BSC-LT/salamandra-7b-instruct-2606
"""
import json
import os
import urllib.request

DEFAULT = "ollama:ainahack-salamandra:2606-q5"


def _lines(request, timeout=120):
    with urllib.request.urlopen(request, timeout=timeout) as response:
        for raw in response:
            line = raw.decode().strip()
            if line:
                yield line


class LLM:
    def __init__(self, spec=None):
        spec = spec or os.environ.get("GENCAT_LLM", DEFAULT)
        self.kind, _, rest = spec.partition(":")
        if self.kind == "ollama":
            self.model, self.url = rest, os.environ.get("OLLAMA_HOST", "http://localhost:11434")
        elif self.kind == "openai":
            self.url, _, self.model = rest.partition("|")
        else:
            raise ValueError(f"unknown backend {spec}")
        self.name = spec

    def stream(self, messages, schema, max_tokens=220):
        """Yield text chunks of a JSON object constrained to `schema`."""
        if self.kind == "ollama":
            body = {"model": self.model, "messages": messages, "stream": True, "format": schema,
                    "keep_alive": "60m", "options": {"num_predict": max_tokens, "temperature": 0}}
            req = urllib.request.Request(f"{self.url}/api/chat", json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
            for line in _lines(req):
                event = json.loads(line)
                if event.get("error"):
                    raise RuntimeError(event["error"])
                chunk = event.get("message", {}).get("content", "")
                if chunk:
                    yield chunk
                if event.get("done"):
                    return
        else:
            body = {"model": self.model, "messages": messages, "stream": True, "max_tokens": max_tokens,
                    "temperature": 0, "response_format": {"type": "json_schema",
                                                          "json_schema": {"name": "decisio", "schema": schema}}}
            req = urllib.request.Request(f"{self.url}/chat/completions", json.dumps(body).encode(),
                                         {"Content-Type": "application/json",
                                          "Authorization": f"Bearer {os.environ.get('OPENAI_API_KEY', 'x')}"})
            for line in _lines(req):
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    return
                delta = json.loads(data)["choices"][0].get("delta", {}).get("content")
                if delta:
                    yield delta

    def warm(self):
        """Load the model and cache the system prompt prefix."""
        for _ in self.stream([{"role": "user", "content": "hola"}],
                             {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}, 5):
            pass
