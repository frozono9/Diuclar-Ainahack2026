"""Operation-level evidence for the Generalitat's electronic headquarters."""
import json
from collections import Counter
from functools import lru_cache
from pathlib import Path

from .directories import reader_status
from .text import words

HEADQUARTERS = "https://web.gencat.cat/ca/seu-electronica"


@lru_cache(maxsize=1)
def operations():
    path = Path(__file__).resolve().parents[1] / "data/digital-operations.json"
    return json.loads(path.read_text())


@lru_cache(maxsize=1)
def operation_audit():
    path = Path(__file__).resolve().parents[1] / "data/digital-operation-audit.json"
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {"comprovada": None, "operacions": {}}


def matches(query):
    text = " " + " ".join(words(query)) + " "
    ranked = [(len(words(alias)), entry) for entry in operations() for alias in entry["termes"]
              if f" {' '.join(words(alias))} " in text]
    best = max((length for length, _ in ranked), default=0)
    return list({entry["id"]: entry for length, entry in ranked if length == best}.values())


def inventory(query, operation_id, access, offset, limit):
    all_entries = operations()
    if operation_id:
        entries = [r for r in all_entries if r["id"] == operation_id]
    elif query:
        entries = matches(query)
    else:
        entries = all_entries
    if access:
        entries = [r for r in entries if r["acces"] == access]
    end = offset + limit
    visible = []
    audit = operation_audit()
    for entry in entries[offset:end]:
        row = {k: v for k, v in entry.items() if k != "termes"}
        row["lectura_publica"] = reader_status(entry["url"])
        outcome = audit["operacions"].get(entry["id"])
        valid = outcome and (outcome.get("font"), outcome.get("url")) == (entry["font"], entry["url"])
        row["auditoria"] = ({"comprovada": audit["comprovada"], **outcome} if valid
                             else {"guia": "no_verificada", "destinacio": "no_verificada"})
        visible.append(row)
    return {"font": HEADQUARTERS, "total": len(entries), "operacions": visible,
            "seguent": end if end < len(entries) else None,
            "resum_acces": dict(Counter(entry["acces"] for entry in all_entries))}
