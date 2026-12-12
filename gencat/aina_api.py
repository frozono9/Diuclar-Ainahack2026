"""Optional access to the Aina Hack API using a key provided by the caller."""
import json
import os
import urllib.request

BASE_URL = os.environ.get("AINA_API_BASE", "https://hackathon-api.applied-intelligence.bsc.es/v1")
API_KEY = os.environ.get("AINA_API_KEY")
CHAT_URL = "https://hackathon.applied-intelligence.bsc.es/"
CHAT_USER = os.environ.get("AINA_CHAT_USER")
CHAT_PASSWORD = os.environ.get("AINA_CHAT_PASSWORD")


def _api_key():
    if not API_KEY:
        raise RuntimeError("Set AINA_API_KEY to use the optional Aina Hack API.")
    return API_KEY


def client(timeout=180, max_retries=3):
    from openai import OpenAI

    return OpenAI(base_url=BASE_URL, api_key=_api_key(), timeout=timeout, max_retries=max_retries)


def models():
    request = urllib.request.Request(f"{BASE_URL}/models", headers={"Authorization": f"Bearer {_api_key()}"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return sorted(model["id"] for model in json.load(response)["data"])


if __name__ == "__main__":
    for model in models():
        print(model)
