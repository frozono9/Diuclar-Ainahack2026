"""Catalogue search and procedure lookup shared by `mcp_server` and `telefon_mcp`.

Moved verbatim from `mcp_server` so the phone MCP can reuse it without importing the 68-tool
server and its native dependencies. Imports stay light: numpy, pydantic and mcp's ToolError,
plus `discovery` for `keywords` and `route`.
"""
import json
import logging
import os
import re
from difflib import get_close_matches
from functools import lru_cache
from threading import Lock
from typing import Annotated, TypedDict

from mcp.server.fastmcp.exceptions import ToolError
from pydantic import Field, StringConstraints

from .discovery import keywords, route
from .retrieve import BM25, Retriever, load_catalog
from .snapshot import BASE, DATASETS, ROOT as DATA_ROOT
from .text import clip, fold, terms, words

DATASET = "mpt8-vn6c"
Query = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
ProcedureId = Annotated[str, Field(pattern=r"^[0-9]{1,16}$")]

FOLLOWUP_TERMS = set(terms(
    "falta falten algun alguns alguna alguna document documents paper papers aportar enviar pujar "
    "afegeixo adjunto ens contestaran contestaran respondran resposta resoldran procediment tramit "
    "estat status passos segueixo segueix següent termini terminis pagar costa val taxa preu "
    "is cost fee docs documents required upload missing next step"
))
QUERY_CONCEPTS = (
    (r"\bno\b.{0,28}\b(?:val(?:er)? (?:per )?(?:(?:si|ella|ell) )?(?:sol[as]?|mateix[ao]?)|"
     r"(?:cuidar|valerse) por si mism[ao])\b", "reconeixement dependència"),
    (r"\bdemandant de (?:feina|treball)\b|\bdemandante de (?:empleo|trabajo)\b", "demanda ocupació"),
    (r"\b(apunt\w*|inscri\w*|registr\w*)\b.*\b(proteccio oficial|proteccion oficial)\b"
     r"|\b(proteccio oficial|proteccion oficial)\b.*\b(apunt\w*|inscri\w*|registr\w*)\b",
     "registre sol·licitants habitatges protecció oficial"),
)



class Source(TypedDict):
    dataset: str
    url: str
    data_snapshot: str
    llicencia: str


class SearchResult(TypedDict):
    id: str
    titol: str
    que_es: str
    organisme: str | None
    per_internet: bool
    url_fitxa: str | None
    puntuacio_relativa: float


class SearchResponse(TypedDict):
    resultats: list[SearchResult]
    font: Source


class ProcedureResponse(TypedDict):
    id: str
    titol: str
    que_es: str
    a_qui_va_dirigit: str
    organisme: str | None
    per_internet: bool
    url_fitxa: str | None
    modalitats: list[dict]
    canals_revisats: list[dict]
    data_revisio_canals: str | None
    font: Source



_search_lock = Lock()
_catalogue_lock = Lock()


@lru_cache(maxsize=1)
def _load_catalogue():
    try:
        return load_catalog()
    except SystemExit as exc:
        raise ToolError("CATÀLEG_NO_DISPONIBLE: executa python -m gencat.snapshot.") from exc


def _catalogue():
    with _catalogue_lock:
        return _load_catalogue()


@lru_cache(maxsize=1)
def _retriever():
    """`MCP_RETRIEVER=bm25` skips the embedder; `hybrid` (default) falls back to BM25 if it cannot load."""
    catalogue = _catalogue()
    mode = retriever_mode()
    if mode == "bm25":
        return Retriever(embedder=None, catalogue=catalogue)
    try:
        return Retriever(catalogue=catalogue)
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        logging.getLogger(__name__).warning(
            "Embedding search unavailable (%s: %s). Using the catalogue's keyword index (BM25).",
            type(exc).__name__, exc)
        return Retriever(embedder=None, catalogue=catalogue)


def retriever_mode():
    mode = os.environ.get("MCP_RETRIEVER", "hybrid").strip().lower() or "hybrid"
    if mode not in {"bm25", "hybrid"}:
        raise SystemExit(f"MCP_RETRIEVER={mode!r}: use bm25 or hybrid.")
    return mode


def _source(snapshot) -> Source:
    return {
        "dataset": DATASETS[DATASET],
        "url": BASE.format(DATASET),
        "data_snapshot": snapshot,
        "llicencia": "Llicència oberta d'ús d'informació - Catalunya",
    }


def _search_result(record, score) -> SearchResult:
    return {
        "id": record["id"],
        "titol": record["titol"],
        "que_es": clip(record["que_es"], 199),
        "organisme": record["organisme"],
        "per_internet": record["per_internet"],
        "url_fitxa": record["url"],
        "puntuacio_relativa": round(float(score), 6),
    }


def _title_terms(text):
    out = set()
    for term in keywords(text):
        if term == "univers" or term.startswith("universit"):
            term = "universit"
        elif term in {"pescar", "pesca"}:
            term = "pesca"
        elif term == "bequ":
            term = "beca"
        out.add(term)
    return out


def _title_key(text):
    return " ".join(words(text))


def _query_terms(q):
    tokens = _title_terms(q)
    text = fold(q)
    for pattern, canonical_terms in QUERY_CONCEPTS:
        if re.search(pattern, text):
            tokens.update(_title_terms(canonical_terms))
    return tokens


@lru_cache(maxsize=1)
def _exact_titles():
    titles = {}
    for record in _procedures().values():
        for title in {record["titol"], *record["altres_idiomes"].values()}:
            titles.setdefault(_title_key(title), {})[record["id"]] = record
    return titles


@lru_cache(maxsize=1)
def _titles():
    records = list(_procedures().values())
    primary = [_title_terms(" ".join([f["titol"], *f["altres_idiomes"].values()])) for f in records]
    docs = [title | _title_terms(" ".join(m["titol"] for m in f["modalitats"]))
            for title, f in zip(primary, records)]
    index = BM25(docs)
    vocab = {}
    for term in sorted(index.idf):
        vocab.setdefault(term[0], []).append(term)
    return records, primary, docs, index, vocab


def _search(q) -> SearchResponse:
    source = _source(_catalogue()["snapshot"])
    if q.isdecimal() and q in _procedures():
        return {"resultats": [_search_result(_procedures()[q], 1)], "font": source}
    exact_titles = _exact_titles().get(_title_key(q))
    if exact_titles:
        return {"resultats": [_search_result(f, 1) for f in list(exact_titles.values())[:5]],
                "font": source}
    query = keywords(q)
    if not query or query <= FOLLOWUP_TERMS or (
        route(q, municipalities=False) or {}
    ).get("tipus") == "altra_administracio":
        return {"resultats": [], "font": source}

    with _search_lock:  # only the first call builds them; searching itself is thread-safe
        retriever = _retriever()
        records, primary, docs, index, vocab = _titles()
    hits = {h["id"]: h for h in retriever.search(q, k=40)}

    tokens = _query_terms(q)
    expanded = set(tokens)
    for term in sorted(tokens):
        if len(term) >= 6 and term not in index.idf:
            candidate = get_close_matches(term, vocab.get(term[0], ()), n=1, cutoff=0.75)
            expanded.update(candidate)
    if {"pesca", "riu"} <= tokens:
        expanded.add("superficie")
    scores = index.scores(expanded)
    explicit_assisted_dying = re.search(
        r"\b(eutanasia|euthanasia|morir|moris|assist(?:ed|ida) (?:dying|death|mort))\b", fold(q)
    )
    candidates = []
    for record, main_title, title_terms, title_score in zip(records, primary, docs, scores):
        # A generic request for care must never be interpreted as a request for assisted dying.
        if {"ajuda", "morir"} <= main_title and not explicit_assisted_dying:
            continue
        hit = hits.get(record["id"], {})
        overlap = title_terms & expanded
        exact = title_terms & tokens
        substantial_title = len(overlap) >= 2 and bool(main_title & tokens)
        semantic = hit.get("dense")
        # bge-m3 similarities are only a secondary way to retain colloquial matches.
        # Other encoders have different score scales and require lexical evidence.
        semantic_match = retriever.embedder == "bge-m3" and semantic is not None and semantic >= 0.57
        if not (substantial_title or semantic_match or tokens == exact):
            continue
        score = 1.5 * hit.get("score", 0) + min(float(title_score), 24) / 20
        score += 0.45 * min(len(main_title & expanded), 3)
        if substantial_title:
            score += 0.45
        if semantic_match:
            score += (semantic - 0.57) * 3
        candidates.append((score, record, semantic if semantic_match else 0))
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    selected = candidates[:4]
    if len(candidates) > 4:
        # Keep one place for the strongest semantic match when title keywords dominate the shortlist.
        strongest_semantic = max(candidates, key=lambda pair: pair[2])
        selected.append(strongest_semantic if strongest_semantic not in selected else candidates[4])
    result = [_search_result(record, score / candidates[0][0]) for score, record, _ in selected]
    return {"resultats": result, "font": source}



@lru_cache(maxsize=1)
def _procedures():
    return {f["id"]: f for f in _catalogue()["fitxes"] if f["kind"] == "tramit"}



@lru_cache(maxsize=1)
def _channel_evidence():
    try:
        return json.loads((DATA_ROOT / "procedure-channel-links.json").read_text())
    except FileNotFoundError:
        return {}


def _lookup(procedure_id, variant) -> ProcedureResponse:
    record = _procedures().get(procedure_id)
    if record is None:
        raise ToolError("NO_TROBAT: No s'ha trobat cap tràmit amb aquest identificador.")

    variants = record["modalitats"]
    if variant is not None:
        variants = [m for m in variants if m["n"] == variant]
        if not variants:
            raise ToolError("NO_TROBAT: El tràmit no té aquesta modalitat.")
    elif len(variants) > 1:
        variants = [{
            "n": m["n"], "titol": m["titol"], "terminis": m["terminis"], "taxes": m["taxes"],
            "passos": [{
                "n": p["n"], "titol": p["titol"], "tipus": p["tipus"],
                "url_internet": p["canals"].get("internet", {}).get("url"),
            } for p in m["passos"]],
        } for m in variants]

    response = {
        "id": record["id"],
        "titol": record["titol"],
        "que_es": record["que_es"],
        "a_qui_va_dirigit": record["a_qui"],
        "organisme": record["organisme"],
        "per_internet": record["per_internet"],
        "url_fitxa": record["url"],
        "modalitats": variants,
        "canals_revisats": [],
        "data_revisio_canals": None,
        "font": _source(_catalogue()["snapshot"]),
    }
    audit = _channel_evidence()
    if audit.get("catalogue") == _catalogue()["snapshot"]:
        entries = [entry for entry in audit["procedures"].get(procedure_id, ())
                   if variant is None or entry["modalitat"] == variant]
        if entries:
            response["canals_revisats"] = entries
            response["data_revisio_canals"] = audit["checked"]
    return response
