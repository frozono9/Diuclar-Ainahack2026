"""HTTP endpoint & unified America.gov-for-Gencat web UI (ft-7b Tràmits Engine + 66-tool Gencat MCP).

  GENCAT_LLM='openai:http://127.0.0.1:8002/v1|ft-7b' \
  GENCAT_MCP_LLM='openai:http://127.0.0.1:8001/v1|base-7b' \
  uv run uvicorn gencat.server:app --port 8080

  GET  /             America.gov-style Catalan front door
  POST /chat         {"session": "abc", "message": "...", "mode": "auto|tramits|mcp"}
  POST /chat/stream  same body → Server-Sent Events: {"type":"text","delta":…} … {"type":"turn",…}
  POST /reset        {"session": "abc"}
"""
import asyncio
from datetime import timedelta
import json
import os
import pathlib
import queue
import re
import sys
import threading
import time

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, StreamingResponse
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import BaseModel

from .engine import Engine, Session, _find_local_authority
from .housing import chat_args as housing_arguments, open_housing_reply
from .journeys import match as journey_match, plan as journey_plan
from .llm import LLM
from .mcp_chat import answer as mcp_answer
from .text import fold
from .waste import chat_args as waste_arguments

WEB_DIR = pathlib.Path(__file__).resolve().parent / "web"

# Queries best answered by the 66-tool live Gencat MCP (real-time data, Optimot, OAC mòbil, etc.)
LIVE_MCP_RE = re.compile(
    r"\b("
    r"optimot|embassament|embassaments|sequera|aigua|pantans?|meteocat|temps fara|previsio del temps|"
    r"oac mobil|oficina mobil|butlleti|butlletins|rodalies|qualitat de l[' ]?aire|contaminacio|"
    r"dogc|diari oficial|biblioteques?|xarxa de biblioteques|moute|caca|pesca|"
    r"tramit \d{4,6}"
    r")\b",
    re.I,
)

app = FastAPI(title="Catalunya.cat · Assistent Gencat (AinaHack 2026)")
engine: Engine | None = None
mcp_llm: LLM | None = None
sessions: dict[str, tuple[Session, list, float]] = {}
lock = threading.Lock()
TTL = 2 * 3600


class Turn(BaseModel):
    session: str
    message: str = ""
    mode: str = "auto"


def get_engine():
    global engine
    if engine is None:
        engine = Engine()
        engine.llm.warm()
    return engine


def get_mcp_llm():
    global mcp_llm
    if mcp_llm is None:
        spec = os.environ.get("GENCAT_MCP_LLM")
        mcp_llm = LLM(spec) if spec else get_engine().llm
    return mcp_llm


def get_session(sid):
    now = time.time()
    with lock:
        for k in [k for k, (_, _, t) in sessions.items() if now - t > TTL]:
            del sessions[k]
        if sid not in sessions:
            sessions[sid] = (Session(), [], now)
        sess, mcp_hist, _ = sessions[sid]
        sessions[sid] = (sess, mcp_hist, now)
    return sess, mcp_hist


def _pick_route(message: str, mode: str) -> str:
    if mode in ("tramits", "mcp"):
        return mode
    housing = housing_arguments(message)
    if housing and housing["mode"] == "adjudicacions":
        return "housing"
    waste = waste_arguments(message)
    if waste and waste["mode"] in {"deixalleries", "on_va"}:
        return "mcp"
    folded = fold(message)
    # Licences and other procedures are better served by the tràmits engine (direct application links);
    # the live MCP is for real-time data (weather, reservoirs, Rodalies, Optimot...).
    if LIVE_MCP_RE.search(folded) and not re.search(r"\b(llicenci|licenci|carnet|permis|sollicit|demanar|renovar|tramit)", folded):
        return "mcp"
    if "fiscal" not in folded and journey_match(message):
        return "journey"
    return "tramits"


def _run_journey_turn(message: str) -> dict:
    t0 = time.time()
    auth = _find_local_authority(message)
    municipi = auth.get("municipi") if auth else None
    p = journey_plan(situation=message, municipi=municipi)
    lines = [p["resum"], ""]
    sources = []
    for step in p["passos"]:
        line = f"{step['ordre']}. {step['administracio']}: {step['accio']}"
        if step.get("com"):
            line += f" {step['com']}"
        contact = step.get("contacte_ajuntament")
        if contact:
            bits = [contact.get("nom_complert"), contact.get("adre_a"), contact.get("telefon"), contact.get("web")]
            line += " (" + " · ".join(b for b in bits if b) + ")"
            if contact.get("web"):
                sources.append(contact["web"])
        lines.append(line)
        if step.get("url") or step.get("font"):
            sources.append(step.get("url") or step.get("font"))
    text = "\n".join(lines)
    total_ms = int((time.time() - t0) * 1000)
    card = {
        "kind": "mcp",
        "titol": p["titol"],
        "url": sources[0] if sources else None,
        "sources": list(dict.fromkeys(sources)),
        "tool": "planificar_fet_vital",
    }
    return {
        "route": "journey",
        "llm": "planificar_fet_vital",
        "accio": "respondre",
        "fitxa": p["id"],
        "modalitat": None,
        "pas": "informacio",
        "text": text,
        "verified": True,
        "card": card,
        "chips": [],
        "timings": {"first_sentence_ms": total_ms, "total_ms": total_ms},
    }


async def _run_mcp_turn(message: str, mcp_hist: list) -> dict:
    t0 = time.time()
    params = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"], env=dict(os.environ))
    async with stdio_client(params) as (read, write), ClientSession(
        read, write, read_timeout_seconds=timedelta(seconds=90)
    ) as client:
        await client.initialize()
        tools = {t.name: t for t in (await client.list_tools()).tools if t.annotations and t.annotations.readOnlyHint}
        text, sources, last_tool = await mcp_answer(client, get_mcp_llm(), tools, message, mcp_hist, debug=False)
    total_ms = int((time.time() - t0) * 1000)
    mcp_hist.append({"pregunta": message, "resposta": text, "fonts": sources, "ultima_eina": last_tool})
    if len(mcp_hist) > 6:
        del mcp_hist[:-6]
    tool_name = (last_tool or {}).get("eina") or "cercar_gencat"
    card = None
    if sources:
        card = {
            "kind": "mcp",
            "titol": f"Font oficial ({tool_name})",
            "url": sources[0],
            "sources": sources,
            "tool": tool_name,
        }
    return {
        "route": "mcp",
        "llm": get_mcp_llm().name,
        "accio": "respondre",
        "fitxa": tool_name,
        "modalitat": None,
        "pas": "informacio",
        "text": text,
        "verified": True,
        "card": card,
        "chips": [],
        "timings": {"first_sentence_ms": total_ms, "total_ms": total_ms},
    }


def _run_housing_turn(message: str) -> dict:
    started = time.perf_counter()
    text, card = open_housing_reply(message)
    elapsed = round((time.perf_counter() - started) * 1000)
    return {
        "route": "housing", "accio": "respondre" if card else "preguntar",
        "text": text, "card": card, "verified": True, "chips": [],
        "timings": {"total_ms": elapsed, "first_sentence_ms": elapsed},
    }


def _execute_turn(t: Turn, on_text=None) -> dict:
    sess, mcp_hist = get_session(t.session)
    route = _pick_route(t.message, t.mode)
    if route == "housing":
        result = _run_housing_turn(t.message)
        if on_text:
            on_text(result["text"])
        return result
    if route == "journey":
        result = _run_journey_turn(t.message)
        if on_text and result.get("text"):
            on_text(result["text"])
        return result
    if route == "mcp":
        result = asyncio.run(_run_mcp_turn(t.message, mcp_hist))
        if on_text and result.get("text"):
            on_text(result["text"])
        return result
    result = get_engine().turn(sess, t.message, on_text=on_text)
    result.setdefault("route", "tramits")
    if result["route"] == "tramits":
        result["llm"] = get_engine().llm.name
    return result


@app.on_event("startup")
def startup():
    get_engine()


@app.get("/", response_class=HTMLResponse)
def index():
    return (WEB_DIR / "index.html").read_text(encoding="utf-8")


@app.get("/health")
def health():
    eng = get_engine()
    return {
        "ok": True,
        "llm": eng.llm.name,
        "planner": eng.planner.name,
        "mcp_llm": os.environ.get("GENCAT_MCP_LLM") or eng.llm.name,
        "snapshot": eng.retriever.snapshot,
    }


@app.post("/reset")
def reset(t: Turn):
    with lock:
        sessions.pop(t.session, None)
    return {"ok": True}


@app.post("/chat")
def chat(t: Turn):
    return _execute_turn(t)


@app.post("/chat/stream")
def chat_stream(t: Turn):
    q: queue.Queue = queue.Queue()

    def work():
        try:
            result = _execute_turn(t, on_text=lambda d: q.put({"type": "text", "delta": d}))
            q.put({"type": "turn", **result})
        except Exception as e:  # noqa: BLE001 - surface the error to the client as an event
            q.put({"type": "error", "message": str(e)})
        q.put(None)

    threading.Thread(target=work, daemon=True).start()

    def events():
        while (item := q.get()) is not None:
            yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")
