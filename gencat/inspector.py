"""Technical pipeline inspector server for AinaHack 2026 (STS / 012 under-the-hood view).

Runs independently from the citizen-facing Hola Catalunya app (gencat.server):

  GENCAT_LLM='openai:http://127.0.0.1:8002/v1|ft-7b' \
  GENCAT_MCP_LLM='openai:http://127.0.0.1:8001/v1|base-7b' \
  uv run uvicorn gencat.inspector:app --port 8081

  GET  /               Interactive architecture graph & live trace inspector
  GET  /health         Model & snapshot metadata
  POST /inspect/stream SSE stream of live pipeline stage events + streamed text + full trace
  POST /reset          Reset a session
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

from .engine import ACTIONS, CRISIS, Engine, STEPS, Session, _find_local_authority
from .journeys import plan as journey_plan
from .llm import LLM
from .mcp_chat import answer as mcp_answer
from .server import _pick_route, _run_housing_turn
from .text import fold

WEB_DIR = pathlib.Path(__file__).resolve().parent / "web"

app = FastAPI(title="Gencat 012 / STS · Technical Pipeline Inspector")
engine: Engine | None = None
mcp_llm: LLM | None = None
sessions: dict[str, tuple[Session, list, float]] = {}
lock = threading.Lock()
TTL = 2 * 3600


class InspectRequest(BaseModel):
    session: str
    message: str = ""
    mode: str = "auto"


def get_engine() -> Engine:
    global engine
    if engine is None:
        engine = Engine()
        engine.llm.warm()
    return engine


def get_mcp_llm() -> LLM:
    global mcp_llm
    if mcp_llm is None:
        spec = os.environ.get("GENCAT_MCP_LLM")
        mcp_llm = LLM(spec) if spec else get_engine().llm
    return mcp_llm


def get_session(sid: str):
    now = time.time()
    with lock:
        for k in [k for k, (_, _, t) in sessions.items() if now - t > TTL]:
            del sessions[k]
        if sid not in sessions:
            sessions[sid] = (Session(), [], now)
        sess, mcp_hist, _ = sessions[sid]
        sessions[sid] = (sess, mcp_hist, now)
    return sess, mcp_hist


def _pick_route_explained(message: str, mode: str) -> tuple[str, str]:
    route = _pick_route(message, mode)
    if mode in ("tramits", "mcp"):
        return route, f"Mode manual: {mode}"
    return route, {
        "housing": "Convocatòries d’habitatge protegit a les fonts oficials",
        "mcp": "Consulta a eines públiques del MCP",
        "journey": "Pla de fet vital amb diverses administracions",
        "tramits": "Motor de conversa amb catàleg i fonts oficials",
    }[route]


def _run_journey_traced(message: str, emit) -> dict:
    t0 = time.perf_counter()
    emit({"type": "stage", "node": "journey", "status": "active", "detail": "Cercant pla de fet vital i municipi..."})
    auth = _find_local_authority(message)
    municipi = auth.get("municipi") if auth else None
    p = journey_plan(situation=message, municipi=municipi)
    lines = [p["resum"], ""]
    sources = []
    steps_trace = []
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
        url = step.get("url") or step.get("font")
        if url:
            sources.append(url)
        steps_trace.append({
            "ordre": step["ordre"],
            "administracio": step["administracio"],
            "accio": step["accio"],
            "url": url,
            "contacte_ajuntament": contact,
        })
    text = "\n".join(lines)
    total_ms = round((time.perf_counter() - t0) * 1000)
    emit({"type": "text", "delta": text})
    emit({"type": "stage", "node": "journey", "status": "done", "ms": total_ms,
          "detail": f"{p['titol']} ({len(steps_trace)} passos)"})
    emit({"type": "stage", "node": "output", "status": "done", "ms": total_ms, "detail": "Pla determinista verificat"})
    card = {
        "kind": "journey",
        "titol": p["titol"],
        "url": sources[0] if sources else None,
        "sources": list(dict.fromkeys(sources)),
        "tool": "planificar_fet_vital",
    }
    return {
        "route": "journey",
        "llm": "deterministic (planificar_fet_vital)",
        "accio": "respondre",
        "fitxa": p["id"],
        "modalitat": None,
        "pas": "informacio",
        "text": text,
        "verified": True,
        "card": card,
        "chips": [],
        "timings": {"first_sentence_ms": total_ms, "total_ms": total_ms},
        "trace": {
            "route": "journey",
            "municipi": municipi,
            "authority": auth,
            "journey_id": p["id"],
            "journey_title": p["titol"],
            "steps": steps_trace,
        },
    }


async def _run_mcp_traced(message: str, mcp_hist: list, emit) -> dict:
    t0 = time.perf_counter()
    llm = get_mcp_llm()
    emit({"type": "stage", "node": "mcp", "status": "active",
          "detail": f"Iniciant servidor MCP stdio + {llm.name}..."})
    params = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"], env=dict(os.environ))
    async with stdio_client(params) as (read, write), ClientSession(
        read, write, read_timeout_seconds=timedelta(seconds=90)
    ) as client:
        await client.initialize()
        tools = {t.name: t for t in (await client.list_tools()).tools if t.annotations and t.annotations.readOnlyHint}
        emit({"type": "stage", "node": "mcp", "status": "active",
              "detail": f"{len(tools)} eines MCP read-only carregades · raonant amb {llm.name}..."})
        text, sources, last_tool = await mcp_answer(client, llm, tools, message, mcp_hist, debug=False)
    total_ms = round((time.perf_counter() - t0) * 1000)
    mcp_hist.append({"pregunta": message, "resposta": text, "fonts": sources, "ultima_eina": last_tool})
    if len(mcp_hist) > 6:
        del mcp_hist[:-6]
    tool_name = (last_tool or {}).get("eina") or "cercar_gencat"
    emit({"type": "text", "delta": text})
    emit({"type": "stage", "node": "mcp", "status": "done", "ms": total_ms,
          "detail": f"Eina: {tool_name} ({len(sources)} fonts)"})
    emit({"type": "stage", "node": "output", "status": "done", "ms": total_ms, "detail": "Resposta fonamentada en MCP"})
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
        "llm": llm.name,
        "accio": "respondre",
        "fitxa": tool_name,
        "modalitat": None,
        "pas": "informacio",
        "text": text,
        "verified": True,
        "card": card,
        "chips": [],
        "timings": {"first_sentence_ms": total_ms, "total_ms": total_ms},
        "trace": {
            "route": "mcp",
            "tools_available": len(tools),
            "last_tool": last_tool,
            "sources": sources,
            "llm": llm.name,
        },
    }


def _run_tramits_traced(sess: Session, message: str, emit) -> dict:
    eng = get_engine()
    prev_active = sess.active
    prev_modalitat = sess.modalitat
    auth = _find_local_authority(message)

    # Preview crisis check for live stage visualization
    emit({"type": "stage", "node": "crisis", "status": "active", "detail": "Comprovant guardrails de crisi (0 ms)..."})
    folded = fold(message)
    crisis_hit = next(((code, pat) for pat, code, _ in CRISIS if re.search(pat, folded)), None)

    if crisis_hit:
        result = eng.turn(sess, message, on_text=lambda d: emit({"type": "text", "delta": d}))
        emit({"type": "stage", "node": "crisis", "status": "done", "ms": 0,
              "detail": f"CRISI DETECTADA → telèfon {crisis_hit[0]}"})
        emit({"type": "stage", "node": "output", "status": "done", "ms": 0, "detail": "Derivació immediata sense LLM"})
        result["route"] = "crisis"
        result["llm"] = "guardrail (0 ms, sense LLM)"
        result["trace"] = {
            "route": "crisis",
            "crisis_phone": crisis_hit[0],
            "session_before": {"active": prev_active, "modalitat": prev_modalitat},
            "session_after": {"active": sess.active, "modalitat": sess.modalitat},
        }
        return result

    emit({"type": "stage", "node": "crisis", "status": "done", "ms": 0, "detail": "OK · cap alerta de crisi"})
    result = eng.turn(sess, message, on_text=lambda delta: emit({"type": "text", "delta": delta}))
    timings = result.get("timings") or {}

    # Check if Engine took the municipal fast-path
    if result.get("route") == "municipal":
        ms = timings.get("total_ms", 0)
        emit({"type": "stage", "node": "municipal", "status": "done", "ms": ms,
              "detail": f"{(result.get('card') or {}).get('titol', 'Servei municipal')}"})
        emit({"type": "stage", "node": "output", "status": "done", "ms": ms, "detail": "Enllaç municipal directe"})
        result["llm"] = "direct (Municat / seu-e)"
        result["trace"] = {
            "route": "municipal",
            "municipi": auth.get("municipi") if auth else None,
            "authority": auth,
            "card": result.get("card"),
            "session_before": {"active": prev_active, "modalitat": prev_modalitat},
            "session_after": {"active": sess.active, "modalitat": sess.modalitat},
        }
        return result

    # Standard tramits pipeline
    cand_ids = result.get("candidates") or []
    ret_ids = result.get("retrieval") or []
    candidates_detail = []
    for idx, fid in enumerate(cand_ids):
        f = eng.by_id.get(fid) or (result.get("candidate_pages") or {}).get(fid, {})
        candidates_detail.append({
            "label": f"T{idx + 1}",
            "id": fid,
            "titol": f.get("titol", ""),
            "kind": f.get("kind", "tramit"),
            "administracio": f.get("administracio") or ("Web oficial" if f.get("kind") == "pagina" else "Generalitat de Catalunya"),
            "url": f.get("url"),
            "selected": fid == result.get("fitxa"),
            "from_active": fid == prev_active,
            "in_raw_hits": fid in ret_ids,
            "modalitats_count": len(f.get("modalitats") or []),
        })

    ret_ms = timings.get("retrieval_ms", 0)
    total_ms = timings.get("total_ms", 0)
    ttfs_ms = timings.get("first_sentence_ms", total_ms)
    ttft_ms = timings.get("first_token_ms", ttfs_ms)
    planning_ms = timings.get("planning_ms", 0)
    llm_ms = timings.get("answer_ms", 0)
    validation_ms = timings.get("validation_ms", 0)
    catalogue = f"BM25 + {eng.retriever.embedder}" if eng.retriever.embedder else "BM25"

    emit({"type": "stage", "node": "planner", "status": "done", "ms": planning_ms,
          "detail": f"{eng.planner.name} · {result.get('relacio')} · {result.get('search_query')}"})
    emit({"type": "stage", "node": "retriever", "status": "done", "ms": ret_ms,
          "detail": f"{len(candidates_detail)} fonts · catàleg {catalogue} · web oficial si escau"})
    emit({"type": "stage", "node": "llm", "status": "done", "ms": llm_ms,
          "detail": f"{eng.llm.name} · accio={result.get('accio')} · pas={result.get('pas')}"})
    emit({"type": "stage", "node": "verify", "status": "done", "ms": validation_ms,
          "detail": "Comprovació de l’encaix i de les xifres; resposta o font d’orientació"
                    if result.get("verified") else "Resposta substituïda per una comprovació de xifres"})
    emit({"type": "stage", "node": "output", "status": "done", "ms": total_ms,
          "detail": f"TTFS {ttfs_ms} ms · Total {total_ms} ms"})

    labels = [c["label"] for c in candidates_detail]
    result["route"] = "tramits"
    result["llm"] = eng.llm.name
    result["trace"] = {
        "route": "tramits",
        "embedder": eng.retriever.embedder,
        "catalog_size": len(eng.by_id),
        "candidates": candidates_detail,
        "prompt_chars": result.get("prompt_chars"),
        "search_query": result.get("search_query"),
        "continuity": result.get("relacio"),
        "planner": eng.planner.name,
        "schema_enums": {
            "accio": ACTIONS,
            "fitxa": labels + ["cap"],
            "pas": STEPS,
        },
        "raw_decision": result.get("raw"),
        "verified": result.get("verified"),
        "municipi_detected": auth.get("municipi") if auth else None,
        "authority": auth,
        "timings": {
            "planning_ms": planning_ms,
            "retrieval_ms": ret_ms,
            "validation_ms": validation_ms,
            "first_token_ms": ttft_ms,
            "first_sentence_ms": ttfs_ms,
            "llm_ms": llm_ms,
            "total_ms": total_ms,
        },
        "session_before": {"active": prev_active, "modalitat": prev_modalitat},
        "session_after": {"active": sess.active, "modalitat": sess.modalitat},
    }
    return result


@app.on_event("startup")
def startup():
    get_engine()


@app.get("/", response_class=HTMLResponse)
def index():
    return (WEB_DIR / "inspector.html").read_text(encoding="utf-8")


@app.get("/health")
def health():
    eng = get_engine()
    return {
        "ok": True,
        "llm": eng.llm.name,
        "planner": eng.planner.name,
        "mcp_llm": os.environ.get("GENCAT_MCP_LLM") or eng.llm.name,
        "embedder": eng.retriever.embedder,
        "catalog_size": len(eng.by_id),
        "snapshot": eng.retriever.snapshot,
    }


@app.post("/reset")
def reset(req: InspectRequest):
    with lock:
        sessions.pop(req.session, None)
    return {"ok": True}


@app.post("/inspect/stream")
def inspect_stream(req: InspectRequest):
    q: queue.Queue = queue.Queue()

    def emit(ev: dict):
        q.put(ev)

    def work():
        try:
            sess, mcp_hist = get_session(req.session)
            emit({"type": "stage", "node": "input", "status": "done", "ms": 0, "detail": req.message[:70]})
            route, reason = _pick_route_explained(req.message, req.mode)
            emit({"type": "stage", "node": "router", "status": "done", "ms": 0,
                  "route": route, "detail": reason})
            if route == "journey":
                result = _run_journey_traced(req.message, emit)
            elif route == "mcp":
                result = asyncio.run(_run_mcp_traced(req.message, mcp_hist, emit))
            elif route == "housing":
                result = _run_housing_turn(req.message)
                ms = result["timings"]["total_ms"]
                result["trace"] = {"route": "housing", "card": result.get("card")}
                emit({"type": "text", "delta": result["text"]})
                emit({"type": "stage", "node": "housing", "status": "done", "ms": ms,
                      "detail": "Registre HPO i fonts locals disponibles"})
                emit({"type": "stage", "node": "output", "status": "done", "ms": ms})
            else:
                result = _run_tramits_traced(sess, req.message, emit)
            result.setdefault("trace", {})["route_reason"] = reason
            emit({"type": "turn", **result})
        except Exception as e:  # noqa: BLE001
            emit({"type": "error", "message": str(e)})
        q.put(None)

    threading.Thread(target=work, daemon=True).start()

    def events():
        while (item := q.get()) is not None:
            yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
