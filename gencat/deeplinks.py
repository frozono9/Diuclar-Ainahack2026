"""Replace generic landing pages from the open-data catalogue with the direct action link.

data/deeplinks.json maps a normalised landing URL (host + path) to the page where the citizen can
actually do the procedure. Every entry is checked by eval/destinations.py.
"""
import json
import pathlib
from functools import lru_cache
from urllib.parse import urlparse

PATH = pathlib.Path(__file__).resolve().parent.parent / "data" / "deeplinks.json"


def key(url):
    p = urlparse(url if "://" in url else f"https://{url}")
    host = p.netloc.lower().removeprefix("www.")
    return f"{host}{p.path.rstrip('/')}"


@lru_cache(maxsize=1)
def _links():
    try:
        return json.loads(PATH.read_text())["links"]
    except (OSError, ValueError, KeyError):
        return {}


def direct(url):
    """The direct action URL for `url`, or `url` itself when no better link is known."""
    if not url:
        return url
    hit = _links().get(key(url))
    return hit["url"] if hit else url


def entry(url):
    """The full deep-link entry (url, titol, alternatives) for `url`, or None."""
    return _links().get(key(url)) if url else None
