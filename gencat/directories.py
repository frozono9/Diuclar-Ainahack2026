"""Search the dated snapshot of links published by Generalitat directories."""
import json
from collections import Counter
from functools import lru_cache
from math import log
from pathlib import Path

from .text import terms, words


@lru_cache(maxsize=1)
def snapshot():
    path = Path(__file__).resolve().parents[1] / "data" / "service-directories.json"
    return json.loads(path.read_text())


@lru_cache(maxsize=1)
def reader_audit():
    path = Path(__file__).resolve().parents[1] / "data" / "directory-reader-status.json"
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {"checked": None, "destinations": {}}


@lru_cache(maxsize=1)
def directory_alternatives():
    path = Path(__file__).resolve().parents[1] / "data" / "directory-alternatives.json"
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def alternative_fields(url):
    links = directory_alternatives().get(url, [])
    return {"alternatives": links} if links else {}


def reader_status(url):
    audit = reader_audit()
    return {"resultat": audit["destinations"].get(url, "no_verificat"),
            "data": audit["checked"] if url in audit["destinations"] else None}


@lru_cache(maxsize=1)
def _index():
    try:
        inventory = snapshot()
    except FileNotFoundError:
        return [], {}
    entries = []
    counts = Counter()
    seen = set()
    for page in inventory["directories"]:
        for url, title in page["links"].items():
            phrase = " ".join(words(title))
            if (url, phrase) in seen or not phrase:
                continue
            seen.add((url, phrase))
            tokens = set(terms(title))
            description = page.get("descriptions", {}).get(url, "")
            body = set(terms(description))
            entries.append((phrase, tokens, body, title, url, page))
            counts.update(tokens | body)
    weights = {token: log(1 + len(entries) / count) for token, count in counts.items()}
    return entries, weights


def search_directories(q, limit=5):
    entries, weights = _index()
    phrase = " ".join(words(q))
    tokens = set(terms(q))
    matches = []
    for label, title_terms, body, title, url, page in entries:
        overlap = title_terms & tokens
        exact = phrase == label
        named = len(label) >= 5 and f" {label} " in f" {phrase} "
        supporting = body & tokens
        body_match = len(supporting) >= 2 and len(supporting) >= len(tokens) * 0.45
        if not (exact or named or len(overlap) >= 2 or body_match):
            continue
        score = sum(weights[t] for t in overlap) / max(1, sum(weights[t] for t in title_terms))
        if body_match:
            score += 0.65 * sum(weights[t] for t in supporting) / max(1, sum(weights.get(t, 6) for t in tokens))
        if exact or named or score >= 0.45:
            context = len((tokens - title_terms) & set(terms(page["title"])))
            available = reader_status(url)["resultat"] != "reader_unavailable"
            matches.append(((exact, named, context, score, len(overlap), available), title, url, page))
    results = {}
    for _, title, url, page in sorted(matches, key=lambda m: m[0], reverse=True):
        results.setdefault(url, {"tipus": "directori", "titol": title, "url": url,
                                 "extracte": page.get("descriptions", {}).get(url) or page["title"], "font": page["source"],
                                 "lectura_publica": reader_status(url), **alternative_fields(url),
                                 "acces_servei": ("identificacio_digital"
                                                  if url in page.get("authenticated_services", [])
                                                  else "no_verificat")})
        if len(results) == limit:
            break
    return list(results.values())
