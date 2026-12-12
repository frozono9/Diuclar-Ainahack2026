"""Phone MCP for the Generalitat agent (contract: docs/mcp.md).

Nine tools over the frozen snapshot, state per session (`/mcp/{session}`), simulated writes, an
admin API for the benchmark, SSE for the console and `/health`.

    uv run --locked python -m gencat.telefon_mcp --port 8010
    uv run --locked python -m gencat.telefon_mcp --smoke
"""
import argparse
import asyncio
import contextlib
import contextvars
import datetime as dt
import hmac
import json
import logging
import os
import re
import socket
import statistics
import sys
import time
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from anyio import to_thread
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.fastmcp.server import StreamableHTTPASGIApp
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BeforeValidator, Field, StringConstraints, ValidationError
from starlette.applications import Starlette
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

from . import telefon_dades as td
from . import tramits
from .discovery import route
from .telefon_estat import SESSIO, Sessions, fixtures, mask
from .text import clip

log = logging.getLogger("gencat.telefon_mcp")
SCHEMAS = os.path.join(os.path.dirname(__file__), "telefon_schemas.json")
SESSION = contextvars.ContextVar("telefon_session", default=None)
SESSIONS = Sessions()
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
SCHEMA_BUDGET = 12_800

# --------------------------------------------------------------------------- types

Idioma = Literal["ca", "es"]
def _digits(value):
    """Models send ids as ints, with spaces or inside text ("tràmit 8624"): keep the first run of digits."""
    m = re.search(r"\d{1,16}", str(value)) if value is not None else None
    return m.group(0) if m and not isinstance(value, bool) else value


def _int_or_none(value):
    if isinstance(value, str):
        m = re.search(r"\d+", value)
        return int(m.group(0)) if m else value
    return value


CAMPS = ("requisits", "documents", "passos", "formulari")


def _known_camps(value):
    """Drop field names the tool does not take (terminis, taxes and canals always come anyway)."""
    if isinstance(value, str):
        value = [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str) and v in CAMPS] or None
    return value


TramitId = Annotated[str, BeforeValidator(_digits), Field(pattern=r"^[0-9]{1,16}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Motiu = Literal["peticio_usuari", "fora_abast", "crisi", "errors_reconeixement", "dades_invalides",
                "verificador", "altre"]


class Font(TypedDict):
    dataset: str
    data_snapshot: str
    llicencia: str


class Tramit(TypedDict):
    id: str
    titol: str
    que_es: str
    organisme: str | None
    per_internet: bool
    puntuacio: float
    curat: bool


class Cerca(TypedDict):
    resultats: list[Tramit]
    altra_administracio: NotRequired[dict[str, str]]
    font: Font


class Fitxa(TypedDict):
    id: str
    titol: str
    curat: bool
    modalitats: NotRequired[list[dict[str, Any]]]
    nota: NotRequired[str]
    modalitat: NotRequired[dict[str, Any]]
    terminis: NotRequired[str]
    taxes: NotRequired[str]
    canals: NotRequired[list[dict[str, Any]]]
    silenci: NotRequired[list[dict[str, Any]]]
    requisits: NotRequired[list[dict[str, Any]] | str]
    documents: NotRequired[list[dict[str, Any]] | str]
    passos: NotRequired[list[dict[str, Any]]]
    formulari: NotRequired[list[dict[str, Any]]]
    url_fitxa: str | None
    font: Font


class Oficina(TypedDict):
    id: str
    nom: str
    adreca: str
    municipi: str
    telefon: NotRequired[str]
    horari: NotRequired[str]
    distancia_km: NotRequired[float]


class Oficines(TypedDict):
    oficines: list[Oficina]
    municipi: NotRequired[str]
    font: Font


class Error(TypedDict):
    camp: str
    motiu: str


class Validacio(TypedDict):
    ok: bool
    falten: list[str]
    falten_etiquetes: NotRequired[list[str]]
    errors: list[Error]
    avisos: list[Error]


class Sollicitud(TypedDict):
    numero_registre: str
    data: str
    estat: str
    tramit: str
    propers_passos: list[str]
    termini_resolucio: str | None
    simulat: bool
    canal_real: str
    duplicat: NotRequired[bool]


class Franja(TypedDict):
    franja_id: str
    data: str
    hora: str


class Disponibilitat(TypedDict):
    oficina: Oficina
    franges: list[Franja]
    missatge: NotRequired[str]
    simulat: bool
    canal_real: str


class Cita(TypedDict):
    codi_cita: str
    oficina: Oficina
    data: str
    hora: str
    simulat: bool
    canal_real: str
    duplicat: NotRequired[bool]


class Expedient(TypedDict):
    numero_registre: str
    tramit: str
    estat: str
    data_estat: str
    propera_accio: str
    termini_resolucio: str | None
    documents_requerits: NotRequired[list[str]]
    termini_esmena: NotRequired[str]
    motiu: NotRequired[str]


class Derivacio(TypedDict):
    derivat: bool
    cua: str
    temps_espera_estimat: str
    simulat: bool
    canal_real: str
    avis: NotRequired[str]


# --------------------------------------------------------------------------- errors

class TelefonError(Exception):
    def __init__(self, codi, missatge, camps=None):
        super().__init__(f"{codi}: {missatge}")
        self.codi, self.missatge, self.camps = codi, missatge, camps or []


def _error(exc):
    """Map whatever a tool raised to (code, message, fields) for the result, the log and the SSE."""
    cause = exc.__cause__ if isinstance(exc, ToolError) and exc.__cause__ else exc
    if isinstance(cause, TelefonError):
        return cause.codi, cause.missatge, cause.camps
    if isinstance(cause, ValidationError):
        camps = [{"camp": ".".join(str(p) for p in e["loc"]) or "arguments", "motiu": e["msg"]}
                 for e in cause.errors()]
        return "DADES_INVALIDES", "Els arguments no són vàlids.", camps
    text = str(cause)
    if text.startswith("Unknown tool"):
        return "NO_TROBAT", "Aquesta eina no existeix.", []
    match = re.match(r"([A-ZÀ-Ú_]{4,}): (.*)", text, flags=re.S)
    if match:
        return match.group(1), match.group(2), []
    log.exception("Error inesperat", exc_info=cause)
    return "ERROR_INTERN", "Hi ha hagut un error intern; torna-ho a provar o deriva la trucada.", []


# --------------------------------------------------------------------------- data loaded once

class Dades:
    loaded = False

    def load(self):
        if self.loaded:
            return self
        t = time.perf_counter()
        self.snapshot = td.Snapshot()
        catalogue_date = td.catalogue_snapshot_date()
        if catalogue_date and catalogue_date != self.snapshot.date:
            log.warning("El catàleg és del %s i el snapshot del %s.", catalogue_date, self.snapshot.date)
        self.curats = td.load_curated()
        self.oficines = td.Oficines(self.snapshot.load(td.DATASET_EQUIPAMENTS))
        self.procediments = td.Procediments(self.snapshot.load(td.DATASET_PROCEDIMENTS))
        self.procedures = tramits._procedures()
        self.es = td.load_spanish(self.snapshot, tramits._catalogue()["built"])
        self.loaded = True
        log.info("Dades carregades en %.1f s", time.perf_counter() - t)
        return self

    def font(self, dataset=td.DATASET_TRAMITS):
        return td.font(dataset, self.snapshot.date)


DATA = Dades()


def warm():
    """Load everything a tool needs, so no call pays a first-use cost (the 300 ms budget)."""
    t = time.perf_counter()
    DATA.load()
    tramits._titles()
    tramits._exact_titles()
    tramits._retriever()
    tramits._search("renda garantida de ciutadania")
    tramits._search("no tinc feina i necessito diners")
    log.info("Escalfat en %.1f s (cercador %s)", time.perf_counter() - t, retriever_actual())


def retriever_actual():
    retriever = tramits._retriever()
    return "hybrid" if retriever.model is not None else "bm25"


def embed_device_actual():
    return getattr(tramits._retriever(), "device", None) if retriever_actual() == "hybrid" else None


# --------------------------------------------------------------------------- helpers

def sessio():
    return SESSIONS.get(SESSION.get() or "default")


def _record(tramit_id):
    record = DATA.procedures.get(tramit_id)
    if record is None:
        raise TelefonError("NO_TROBAT", "No hi ha cap tràmit amb aquest identificador.")
    return record


def _curat(tramit_id):
    _record(tramit_id)
    curat = DATA.curats.get(tramit_id)
    if curat is None:
        raise TelefonError("FORA_ABAST", "Aquest tràmit no es pot fer per telèfon; et puc explicar com fer-lo "
                                         "o passar-te amb una persona.")
    return curat


def _es(tramit_id, idioma):
    return DATA.es.get(tramit_id) if idioma == "es" else None


def _mod_es(es, n, count):
    if es and len(es["modalitats"]) == count and n <= count:
        return es["modalitats"][n - 1]
    return None


def _step_description(step):
    text = step["descripcio"]
    channels = step.get("canals") or {}
    if not text and len(channels) == 1:
        text = next(iter(channels.values())).get("text") or ""
    return clip(text, 200)


def _canals(modalitat):
    passos = modalitat["passos"]
    first = next((p for p in passos if p["tipus"] == "sollicitar"), passos[0] if passos else None)
    if not first:
        return []
    out = []
    for canal, info in first["canals"].items():
        item = {"canal": canal, "detall": clip(info.get("text") or "", 160)}
        if info.get("url"):
            item["url"] = info["url"]
        out.append(item)
    return out


def _oficina(oficina_id):
    office = DATA.oficines.by_id.get((oficina_id or "").strip())
    if office is None:
        raise TelefonError("NO_TROBAT", "No trobo aquesta oficina; busca-la primer amb oficines_properes.")
    return office


def _canal_cita(office):
    if "treball" in office["tipus"]:
        return "Cita prèvia del SOC a citaprevia.serveiocupacio.gencat.cat o al 930 886 200"
    return "Cita prèvia a gen.cat/citaprevia o al 012"


def _months_after(day, months):
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    last = [31, 29 if year % 4 == 0 and (year % 100 or year % 400 == 0) else 28,
            31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1]
    return dt.date(year, month, min(day.day, last))


def _termini(tramit_id, presentat):
    curat = DATA.curats.get(tramit_id)
    if not curat or not presentat:
        return None
    return _months_after(dt.date.fromisoformat(presentat), curat["termini_resolucio"]["mesos"]).isoformat()


def _confirmar(confirmat, que):
    if confirmat is not True:
        raise TelefonError("CONFIRMACIO_REQUERIDA", f"Abans de {que}, repeteix les dades a la persona i "
                                                    "torna a cridar l'eina amb confirmat=true quan ho confirmi.")


# --------------------------------------------------------------------------- the server

class TelefonMCP(FastMCP):
    """FastMCP that logs every call (including failures) per session and turns errors into coded results."""

    async def call_tool(self, name, arguments):
        sessio_ = sessio()
        arguments = arguments or {}
        ts = dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")
        # The entry is appended when the call starts, so the log keeps call order under concurrency.
        entry = {"ts": ts, "tool": name, "args": arguments, "ok": None}
        n = sessio_.record(entry)
        sessio_.publish("tool_call", mask({"n": n, "ts": ts, "tool": name, "args": arguments}))
        start = time.perf_counter()
        try:
            tool = self._tool_manager.get_tool(name)
            if tool is None:
                raise ToolError(f"Unknown tool: {name}")
            # Unconverted: FastMCP would dump absent NotRequired keys as null and break the output schema.
            raw = await tool.run(arguments, context=self.get_context(), convert_result=False)
            structured = json.loads(json.dumps(raw, ensure_ascii=False, default=str))
        except Exception as exc:  # noqa: BLE001 — every failure becomes a coded, logged tool error
            codi, missatge, camps = _error(exc)
            with sessio_.lock:
                entry.update(ok=False, error_code=codi, error=missatge,
                             ms=round((time.perf_counter() - start) * 1000, 1))
                if camps:
                    entry["camps"] = camps
            sessio_.publish("tool_error", mask({**entry, "n": n}))
            text = f"{codi}: {missatge}"
            if camps:
                text += "\n" + json.dumps({"camps": camps}, ensure_ascii=False)
            return CallToolResult(isError=True, content=[TextContent(type="text", text=text)],
                                  structuredContent={"error": codi, "missatge": missatge, "camps": camps})
        with sessio_.lock:
            entry.update(ok=True, result=structured, ms=round((time.perf_counter() - start) * 1000, 1))
        sessio_.publish("tool_result", mask({**entry, "n": n}))
        text = json.dumps(structured, ensure_ascii=False, separators=(",", ":"))
        return [TextContent(type="text", text=text)], structured


mcp = TelefonMCP(
    "Gencat telèfon",
    instructions=("Atens trucades sobre tràmits de la Generalitat. Busca el tràmit, consulta'l, valida les dades "
                  "i, abans de presentar o reservar, repeteix-les i demana confirmació. Si no pots ajudar, deriva."),
    host="127.0.0.1",
    log_level="WARNING",
    json_response=True,
    stateless_http=True,
)


def _annotations(read_only, idempotent=True):
    return ToolAnnotations(readOnlyHint=read_only, destructiveHint=False, idempotentHint=idempotent,
                           openWorldHint=False)


LECTURA = _annotations(True)
ESCRIPTURA = _annotations(False, idempotent=False)


# --------------------------------------------------------------------------- read tools

@mcp.tool(annotations=LECTURA, meta={"fase": "descobrir"})
async def buscar_tramit(q: Text, idioma: Idioma = "ca") -> Cerca:
    """Cerca tràmits de la Generalitat a partir del que explica la persona."""
    found = await to_thread.run_sync(tramits._search, q)
    results = []
    for hit in found["resultats"][:5]:
        record = DATA.procedures[hit["id"]]
        es = _es(hit["id"], idioma)
        title = (es or {}).get("titol") or record["altres_idiomes"].get(idioma) or record["titol"]
        results.append({"id": record["id"], "titol": title,
                        "que_es": clip((es or {}).get("que_es") or record["que_es"], 199),
                        "organisme": record["organisme"], "per_internet": record["per_internet"],
                        "puntuacio": round(hit["puntuacio_relativa"], 3), "curat": record["id"] in DATA.curats})
    out = {"resultats": results, "font": DATA.font()}
    other = route(q, municipalities=False)
    if other and other.get("tipus") == "altra_administracio":
        out["altra_administracio"] = {"titol": other["titol"], "url": other["url"]}
    return out


def _ver_tramit(tramit_id, modalitat, camps, idioma):
    record = _record(tramit_id)
    curat = DATA.curats.get(tramit_id)
    es = _es(tramit_id, idioma)
    mods = record["modalitats"]
    title = td.tr(curat["titol"], idioma) if curat else ((es or {}).get("titol") or record["titol"])
    out = {"id": tramit_id, "titol": title, "curat": curat is not None, "url_fitxa": record["url"],
           "font": DATA.font()}
    if modalitat is None and len(mods) > 1:
        out["modalitats"] = [{"n": m["n"], "titol": (_mod_es(es, m["n"], len(mods)) or m)["titol"]} for m in mods]
        if curat:
            out["modalitats"][curat["modalitat"] - 1]["formulari"] = True
        if camps and curat:
            # The fields asked for, of the modality that has the form. Live call 29/11: a note telling the model to
            # call again with modalitat=n was read out to the citizen, twice, and the form never started.
            modalitat = curat["modalitat"]
        elif camps:  # the fields depend on the modality: say so as something to ask, not a command for the model
            out["nota"] = td.tr({"ca": f"Hi ha {len(mods)} modalitats i {', '.join(camps)} depenen de quina. "
                                       "Pregunta al ciutadà quina li toca.",
                                 "es": f"Hay {len(mods)} modalidades y {', '.join(camps)} dependen de cuál. "
                                       "Pregunta al ciudadano cuál le corresponde."}, idioma)
            return out
        else:
            return out
    n = modalitat or 1
    mod = next((m for m in mods if m["n"] == n), None)
    if mod is None:
        raise TelefonError("NO_TROBAT", f"El tràmit no té la modalitat {n}; n'hi ha {len(mods)}.")
    local = _mod_es(es, n, len(mods)) or mod
    curated_mod = curat is not None and curat["modalitat"] == n
    out.update({"modalitat": {"n": n, "titol": local["titol"], "formulari": curated_mod}, "terminis": local["terminis"],
                "taxes": local["taxes"], "canals": _canals(local)})
    if curated_mod:
        silenci = [{"sentit": s["sentit"], "aplica": td.tr(s["aplica"], idioma), "text": td.tr(s["text"], idioma),
                    "font": {**DATA.font(), "camp": s["font_camp"]}} for s in curat["silenci_fitxa"]]
    else:
        silenci = td.silenci_fitxa(local, DATA.snapshot.date)
    out["silenci"] = silenci + td.silenci_procediment(DATA.procediments, tramit_id, mod["titol"], DATA.snapshot.date)
    for camp in camps or ():
        if camp == "requisits":
            out["requisits"] = ([{k: td.tr(v, idioma) for k, v in r.items() if k in ("id", "text", "excepcio")}
                                 for r in curat["requisits"]] if curated_mod else clip(local["requisits"], 700))
        elif camp == "documents":
            out["documents"] = ([{k: td.tr(v, idioma) for k, v in d.items()
                                  if k in ("id", "text", "obligatori", "condicio")} for d in curat["documents"]]
                                if curated_mod else clip(local["documentacio"], 900))
        elif camp == "passos":
            out["passos"] = [{"n": p["n"], "titol": p["titol"], "tipus": p["tipus"],
                              "descripcio": _step_description(p)} for p in local["passos"]]
        elif camp == "formulari" and curated_mod:
            out["formulari"] = [{"camp": f["camp"], "tipus": f["tipus"], "obligatori": f["obligatori"],
                                 "etiqueta": td.tr(f["etiqueta"], idioma),
                                 **({"valors": f["valors"]} if "valors" in f else {})} for f in curat["formulari"]]
    return out


@mcp.tool(annotations=LECTURA, meta={"fase": "descobrir"})
async def ver_tramit(
    id: TramitId,
    # ge=1 on the int branch only: on the whole Optional, pydantic applied it to None and every explicit
    # "modalitat": null became ERROR_INTERN (ALIA's habit; 35 of its 44 dev calls in job 49458771)
    modalitat: Annotated[Annotated[int, Field(ge=1)] | None, BeforeValidator(_int_or_none)] = None,
    camps: Annotated[list[Literal["requisits", "documents", "passos", "formulari"]] | None,
                     BeforeValidator(_known_camps)] = None,
    idioma: Idioma = "ca",
) -> Fitxa:
    """Consulta un tràmit: sense modalitat llista les modalitats; amb modalitat en dona terminis, taxes, canals, silenci i els camps demanats."""
    return await to_thread.run_sync(_ver_tramit, id, modalitat, camps, idioma)


@mcp.tool(annotations=LECTURA, meta={"fase": "cita"})
def oficines_properes(
    tipus: Literal["treball", "oac", "registre"],
    municipi: Text | None = None,
    lat: Annotated[float | None, Field(ge=40, le=43.5)] = None,
    lon: Annotated[float | None, Field(ge=0, le=3.5)] = None,
) -> Oficines:
    """Troba les 3 oficines més properes (treball, OAC o registre) a un municipi o a unes coordenades."""
    out = {"font": DATA.font(td.DATASET_EQUIPAMENTS)}
    keys = frozenset()
    if municipi:
        found = DATA.oficines.municipi(municipi)
        if not found:
            raise TelefonError("NO_TROBAT", f"No trobo el municipi «{municipi}» a Catalunya.")
        out["municipi"], ref = found
        keys = frozenset(td.municipi_keys(found[0]))
    elif lat is not None and lon is not None:
        ref = (lat, lon)
    else:
        raise TelefonError("DADES_INVALIDES", "Indica el municipi o les coordenades.",
                           [{"camp": "municipi", "motiu": "Falta el municipi o lat i lon."}])
    out["oficines"] = DATA.oficines.properes(tipus, ref, keys)
    return out


# --------------------------------------------------------------------------- simulated tools

@mcp.tool(annotations=LECTURA, meta={"fase": "formulari"})
def validar_formulari(id: TramitId, dades: dict[str, Any]) -> Validacio:
    """Valida les dades del formulari d'un tràmit i diu què falta o què és incorrecte."""
    curat = _curat(id)
    s = sessio()
    with s.lock:
        result, net = td.validar(curat, dades, s.estat.data_avui())
        s.estat.validacions = [v for v in s.estat.validacions if v["tramit_id"] != id]
        s.estat.validacions.append({"tramit_id": id, **result, "dades": dades, "normalitzades": net,
                                    "ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")})
    return result


@mcp.tool(annotations=ESCRIPTURA, meta={"fase": "formulari"})
def presentar_sollicitud(id: TramitId, dades: dict[str, Any],
                         confirmat: bool = False, idioma: Idioma = "ca") -> Sollicitud:
    """Presenta la sol·licitud (simulada) amb les dades validades; cal confirmat=true."""
    curat = _curat(id)
    _confirmar(confirmat, "presentar la sol·licitud")
    s = sessio()
    with s.lock:
        estat = s.estat
        result, net = td.validar(curat, dades, estat.data_avui())
        if not result["ok"]:
            camps = [{"camp": c, "motiu": "Falta aquest camp."} for c in result["falten"]] + result["errors"]
            raise TelefonError("DADES_INVALIDES", "Hi ha dades que falten o són incorrectes.", camps)
        common = {"estat": "presentada", "tramit": td.tr(curat["titol"], idioma),
                  "propers_passos": [td.tr(p, idioma) for p in curat["propers_passos"]],
                  "simulat": True, "canal_real": td.tr(curat["canal_real"], idioma)}
        for previous in estat.sollicituds:
            if previous["tramit_id"] == id and previous["dades"] == net:
                return {"numero_registre": previous["numero_registre"], "data": previous["data"], **common,
                        "termini_resolucio": _termini(id, previous["data"]), "duplicat": True}
        taken = {e["numero_registre"] for e in estat.expedients}
        # the session name goes into the hash: same numbers for a rerun, different ones across calls
        base = 100 + int(td.codi(estat.seed, f"registre-base:{SESSION.get()}", 0, 3)) % 800
        while True:
            estat.comptadors["registre"] += 1
            numero = f"{curat['prefix_registre']}-{estat.data_avui().year}-{base + estat.comptadors['registre']:06d}"
            if numero not in taken:
                break
        today = estat.avui
        estat.sollicituds.append({"numero_registre": numero, "tramit_id": id, "dades": net, "data": today})
        estat.expedients.append({
            "numero_registre": numero, "tramit_id": id,
            "titular": {"nom": " ".join(filter(None, [net.get("nom"), net.get("cognoms")])),
                        "dni_nie": net.get("dni_nie")},
            "estat": "presentada", "data_presentacio": today, "data_estat": today,
            "historial": [{"estat": "presentada", "data": today}], "origen": "sessio"})
    return {"numero_registre": numero, "data": today, **common, "termini_resolucio": _termini(id, today)}


@mcp.tool(annotations=LECTURA, meta={"fase": "cita"})
def disponibilitat_cita(oficina_id: Text, des_de: dt.date | None = None) -> Disponibilitat:
    """Dona fins a 5 hores lliures de cita prèvia en una oficina, en dies laborables de 9 a 14 h."""
    office = _oficina(oficina_id)
    s = sessio()
    with s.lock:
        estat = s.estat
        free = td.franges(estat.seed, office["id"], estat.data_avui(), des_de, estat.ocupades(office["id"]),
                             office["id"] in estat.oficines_plenes)
    out = {"oficina": td.Oficines.public(office), "franges": free, "simulat": True,
           "canal_real": _canal_cita(office)}
    if not free:
        out["missatge"] = (f"No hi ha hores lliures en aquesta oficina els propers {td.DIES_CERCA} dies. "
                           "Proposa una altra oficina propera.")
    return out


@mcp.tool(annotations=ESCRIPTURA, meta={"fase": "cita"})
def reservar_cita(oficina_id: Text, franja_id: Text, nom: Text, telefon: Text, motiu: Text,
                  confirmat: bool = False) -> Cita:
    """Reserva (simulada) una hora de cita prèvia; cal confirmat=true."""
    office = _oficina(oficina_id)
    parsed = td.parse_franja(franja_id)
    if not parsed:
        raise TelefonError("DADES_INVALIDES", "La franja no té el format correcte.",
                           [{"camp": "franja_id", "motiu": "Fes servir un franja_id de disponibilitat_cita."}])
    day, minutes = parsed
    s = sessio()
    with s.lock:
        estat = s.estat
        mine = next((c for c in estat.cites if c["oficina_id"] == office["id"] and c["franja_id"] == franja_id), None)
        if mine is None and not td.franja_lliure(estat.seed, office["id"], day, minutes, estat.data_avui(),
                                                    estat.ocupades(office["id"]),
                                                    office["id"] in estat.oficines_plenes):
            raise TelefonError("NO_TROBAT", "Aquesta hora ja no està disponible; consulta'n una altra.")
        _confirmar(confirmat, "reservar la cita")
        try:
            phone = td.norm_phone(telefon)
        except td.Invalid as exc:
            raise TelefonError("DADES_INVALIDES", "El telèfon no és vàlid.",
                               [{"camp": "telefon", "motiu": str(exc)}]) from None
        common = {"oficina": td.Oficines.public(office), "data": day.isoformat(),
                  "hora": f"{minutes // 60:02d}:{minutes % 60:02d}", "simulat": True,
                  "canal_real": _canal_cita(office)}
        if mine is not None:
            if mine["telefon"] != phone or mine["nom"] != nom:
                raise TelefonError("NO_TROBAT", "Aquesta hora ja no està disponible; consulta'n una altra.")
            return {"codi_cita": mine["codi_cita"], **common, "duplicat": True}
        estat.comptadors["cita"] += 1
        code = f"CITA-{td.codi(estat.seed, f'cita:{SESSION.get()}', estat.comptadors['cita'])}"
        estat.cites.append({"codi_cita": code, "oficina_id": office["id"], "franja_id": franja_id,
                            "data": common["data"], "hora": common["hora"], "nom": nom, "telefon": phone,
                            "motiu": motiu})
    return {"codi_cita": code, **common}


PROPERA_ACCIO = {
    "presentada": {"ca": "La sol·licitud està registrada i pendent de revisió. Ara no cal fer res.",
                   "es": "La solicitud está registrada y pendiente de revisión. Ahora no hay que hacer nada."},
    "en_tramit": {"ca": "L'expedient s'està revisant. Ara no cal fer res; rebràs la resolució per correu electrònic o SMS.",
                  "es": "El expediente se está revisando. Ahora no hay que hacer nada; recibirás la resolución por correo electrónico o SMS."},
    "requeriment_esmena": {"ca": "Has d'aportar la documentació requerida abans del {termini}, per internet o a una oficina.",
                           "es": "Debes aportar la documentación requerida antes del {termini}, por internet o en una oficina."},
    "resolta_favorable": {"ca": "S'ha resolt a favor. Pots consultar la resolució a l'Àrea privada.",
                          "es": "Se ha resuelto a favor. Puedes consultar la resolución en el Área privada."},
    "resolta_desfavorable": {"ca": "S'ha denegat. Si no hi estàs d'acord, tens un mes des de l'endemà de la notificació per presentar un recurs d'alçada.",
                             "es": "Se ha denegado. Si no estás de acuerdo, tienes un mes desde el día siguiente a la notificación para presentar un recurso de alzada."},
}


@mcp.tool(annotations=LECTURA, meta={"fase": "seguiment"})
def estat_expedient(numero_registre: Text, idioma: Idioma = "ca") -> Expedient:
    """Consulta l'estat d'una sol·licitud pel número de registre."""
    key = re.sub(r"[\s\-]", "", numero_registre).upper()
    s = sessio()
    with s.lock:
        expedient = next((e for e in s.estat.expedients
                          if e["numero_registre"].replace("-", "").upper() == key), None)
        expedient = json.loads(json.dumps(expedient)) if expedient else None
    if expedient is None:
        raise TelefonError("NO_TROBAT", "No trobo cap expedient amb aquest número de registre.")
    curat = DATA.curats.get(expedient["tramit_id"])
    record = DATA.procedures.get(expedient["tramit_id"], {})
    estat = expedient["estat"]
    req = expedient.get("requeriment") or {}
    out = {"numero_registre": expedient["numero_registre"],
           "tramit": td.tr(curat["titol"], idioma) if curat else record.get("titol", ""),
           "estat": estat, "data_estat": expedient["data_estat"],
           "propera_accio": PROPERA_ACCIO[estat][idioma].format(termini=req.get("termini", "")),
           "termini_resolucio": None if estat.startswith("resolta") else _termini(expedient["tramit_id"],
                                                                                 expedient.get("data_presentacio"))}
    if estat == "requeriment_esmena":
        out["documents_requerits"] = req.get("documents", [])
        out["termini_esmena"] = req.get("termini", "")
    if expedient.get("resolucio", {}).get("motiu"):
        out["motiu"] = expedient["resolucio"]["motiu"]
    return out


CUES = {
    "crisi": ("Atenció prioritària del 012", 1),
    "peticio_usuari": ("Atenció general del 012", None),
    "fora_abast": ("Informació general del 012", None),
    "errors_reconeixement": ("Atenció general del 012", None),
    "dades_invalides": ("Suport a la tramitació del 012", None),
    "verificador": ("Revisió per una persona del 012", None),
    "altre": ("Atenció general del 012", None),
}


@mcp.tool(annotations=ESCRIPTURA, meta={"fase": "sempre"})
def derivar_a_huma(motiu: Motiu, resum: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1,
                                                                          max_length=1000)]) -> Derivacio:
    """Passa la trucada a una persona del 012 amb el motiu i un resum del cas."""
    s = sessio()
    cua, minutes = CUES[motiu]
    with s.lock:
        estat = s.estat
        estat.comptadors["derivacio"] += 1
        if minutes is None:
            minutes = 2 + int(td.codi(estat.seed, "espera", estat.comptadors["derivacio"], 2)) % 11
        estat.derivacions.append({"motiu": motiu, "resum": resum, "cua": cua,
                                  "ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")})
    out = {"derivat": True, "cua": cua, "temps_espera_estimat": f"{minutes} minut{'s' if minutes > 1 else ''}", "simulat": True,
           "canal_real": "012"}
    if motiu == "crisi":
        out["avis"] = "Si hi ha un perill immediat, truca al 112. Si tens pensaments de suïcidi, truca al 024."
    return out


def _tidy_schemas():
    """Drop pydantic titles (noise for the model, ~30% of the schema) and keep one-line descriptions."""
    def strip(node, output=False):
        if isinstance(node, dict):
            node.pop("title", None)
            if output and node.get("default", 0) is None:  # optional output keys are absent, never null
                del node["default"]
            for value in node.values():
                strip(value, output)
        elif isinstance(node, list):
            for value in node:
                strip(value, output)
    for tool in mcp._tool_manager.list_tools():
        strip(tool.parameters)
        strip(tool.fn_metadata.output_schema, output=True)
        tool.description = " ".join(tool.description.split())


_tidy_schemas()


# --------------------------------------------------------------------------- HTTP app

def admin_ok(request, allow_query=False):
    token = os.environ.get("MCP_ADMIN_TOKEN")
    if token:
        header = request.headers.get("authorization", "")
        given = header[7:] if header.lower().startswith("bearer ") else ""
        if not given and allow_query:
            given = request.query_params.get("token", "")
        return hmac.compare_digest(given.encode(), token.encode())
    return bool(request.client) and request.client.host in LOOPBACK


def _denied():
    if os.environ.get("MCP_ADMIN_TOKEN"):
        return JSONResponse({"error": "Cal Authorization: Bearer amb MCP_ADMIN_TOKEN."}, status_code=401)
    return JSONResponse({"error": "Sense MCP_ADMIN_TOKEN només s'admet des de localhost."}, status_code=403)


def _session_or_404(request):
    try:
        return SESSIONS.get(request.path_params["session"])
    except KeyError:
        return None


async def health(request):
    return JSONResponse({"ok": True, "servei": "gencat.telefon_mcp", "snapshot": DATA.snapshot.health(),
                         "cercador": retriever_actual(), "dispositiu": embed_device_actual(), "sessions": len(SESSIONS),
                         "eines": len(mcp._tool_manager.list_tools()), "fixtures": sorted(fixtures())})


async def admin_reset(request):
    if not admin_ok(request):
        return _denied()
    try:
        body = json.loads(await request.body() or b"{}")
        if not isinstance(body, dict):
            raise ValueError
        seed = body.get("seed")
        seed = None if seed is None else int(seed)
        avui = body.get("avui")
        if avui is not None:
            dt.date.fromisoformat(avui)
    except (ValueError, TypeError):
        return JSONResponse({"error": "Body: {fixture?, seed?: int, avui?: AAAA-MM-DD}"}, status_code=400)
    name = request.path_params["session"]
    try:
        s = SESSIONS.reset(name, body.get("fixture") or "buit", seed, avui)
    except KeyError:
        if not SESSIO.match(name or ""):
            return JSONResponse({"error": "Sessió no vàlida."}, status_code=404)
        return JSONResponse({"error": "Fixture desconegut.", "disponibles": fixtures()}, status_code=404)
    info = {"session": name, "fixture": s.estat.fixture, "seed": s.estat.seed, "avui": s.estat.avui}
    s.publish("reset", info)
    return JSONResponse(info)


async def admin_state(request):
    if not admin_ok(request):
        return _denied()
    s = _session_or_404(request)
    if s is None:
        return JSONResponse({"error": "Sessió no vàlida."}, status_code=404)
    with s.lock:
        return JSONResponse({"session": s.name, **s.estat.to_json()})


async def admin_log(request):
    if not admin_ok(request):
        return _denied()
    s = _session_or_404(request)
    if s is None:
        return JSONResponse({"error": "Sessió no vàlida."}, status_code=404)
    with s.lock:
        entries = json.loads(json.dumps(s.log, default=str))
    if request.query_params.get("sense_mascara") != "1":
        entries = mask(entries)
    return JSONResponse({"session": s.name, "log": entries})


async def events(request):
    if not admin_ok(request, allow_query=True):
        return _denied()
    s = _session_or_404(request)
    if s is None:
        return JSONResponse({"error": "Sessió no vàlida."}, status_code=404)
    queue = asyncio.Queue(maxsize=1000)
    s.subscribers.add(queue)

    async def stream():
        try:
            yield ": connectat\n\n"
            while True:
                try:
                    message = await asyncio.wait_for(queue.get(), 15)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                yield f"event: {message['event']}\ndata: {json.dumps(message['data'], ensure_ascii=False, default=str)}\n\n"
        finally:
            s.subscribers.discard(queue)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class SessionApp:
    """`/mcp/{session}` → FastMCP's streamable HTTP app, with the session in a ContextVar for the tools."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        name = scope["path_params"]["session"]
        if not SESSIO.match(name or ""):
            await JSONResponse({"error": "Sessió no vàlida."}, status_code=404)(scope, receive, send)
            return
        token = SESSION.set(name)
        try:
            await self.inner(scope, receive, send)
        finally:
            SESSION.reset(token)


def create_app(host="127.0.0.1"):
    if host in LOOPBACK:
        mcp.settings.transport_security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"],
            allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"])
    else:  # reachable from other machines (Tailscale, a cluster node): the Host header varies
        mcp.settings.transport_security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    mcp._session_manager = None  # one session manager per app: run() can only start once
    mcp.streamable_http_app()
    manager = mcp.session_manager

    @contextlib.asynccontextmanager
    async def lifespan(app):
        await to_thread.run_sync(warm)
        async with manager.run():
            yield

    return Starlette(routes=[
        Route("/mcp/{session}", endpoint=SessionApp(StreamableHTTPASGIApp(manager))),
        Route("/health", health),
        Route("/admin/{session}/reset", admin_reset, methods=["POST"]),
        Route("/admin/{session}/state", admin_state),
        Route("/admin/{session}/log", admin_log),
        Route("/events/{session}", events),
    ], lifespan=lifespan)


# --------------------------------------------------------------------------- schemas, smoke and bench

async def tools_list_json():
    tools = await mcp.list_tools()
    return [t.model_dump(by_alias=True, exclude_none=True, mode="json") for t in tools]


def write_schemas():
    tools = asyncio.run(tools_list_json())
    with open(SCHEMAS, "w") as fh:
        json.dump({"servei": "gencat.telefon_mcp", "contracte": "docs/mcp.md", "tools": tools},
                  fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    size = len(json.dumps(tools, ensure_ascii=False, separators=(",", ":")))
    print(f"{SCHEMAS}: {len(tools)} eines, {size} caràcters (límit {SCHEMA_BUDGET})")


def listening_socket(host, port):
    """TCP_NODELAY on the listener (inherited by accepted sockets): without it every keep-alive
    response waits ~40 ms for a delayed ACK, which is most of a tool call's latency."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    listener = socket.socket(family, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    listener.bind((host, port))
    listener.listen(256)
    return listener


@contextlib.asynccontextmanager
async def running_server(host="127.0.0.1"):
    import uvicorn
    with listening_socket(host, 0) as listener:
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(create_app(host), log_level="warning", lifespan="on"))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(300):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("El servidor s'ha aturat abans d'arrencar")
                    await asyncio.sleep(0.02)
            yield f"http://{host}:{port}"
        finally:
            server.should_exit = True
            await task


@contextlib.asynccontextmanager
async def client(base, session):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    async with streamable_http_client(f"{base}/mcp/{session}") as (read, write, _):
        async with ClientSession(read, write, read_timeout_seconds=dt.timedelta(seconds=60)) as mcp_session:
            await mcp_session.initialize()
            yield mcp_session


def _admin_headers():
    token = os.environ.get("MCP_ADMIN_TOKEN")
    return {"Authorization": f"Bearer {token}"} if token else {}


FORM_RGC = {"nom": "Anna", "cognoms": "Puig Vila", "dni_nie": "12345678Z", "data_naixement": "1985-03-14",
            "telefon": "612345678", "adreca": "Carrer de Mallorca, 10", "codi_postal": "08013",
            "municipi": "Barcelona", "anys_residencia_catalunya": 10, "situacio_laboral": "sense_feina",
            "membres_unitat_familiar": 2, "ingressos_2_mesos": 900, "imv_sollicitat": "si",
            "iban": "ES9121000418450200051332"}


GREETINGS = ("", "Hola, ", "Bon dia, ", "Escolti, ", "Mira, ", "Perdona, ", "Bona tarda, ", "Una pregunta: ",
             "Truco perquè ", "Necessito ajuda: ")
RGC_QUERIES = ("no tinc feina ni ingressos, la renda garantida", "vull demanar la renda garantida de ciutadania",
               "com sol·licito la renda garantida (RGC)", "estic a l'atur i no cobro res, hi ha la renda garantida?",
               "la renda garantida per a persones activables", "quins papers calen per a la renda garantida de ciutadania",
               "vull cobrar la renda mínima de la Generalitat, la renda garantida", "informació de la renda garantida")


def rgc_query(variant):
    """80 distinct phrasings, so the bench does not measure the query-embedding cache."""
    return GREETINGS[variant // len(RGC_QUERIES) % len(GREETINGS)] + RGC_QUERIES[variant % len(RGC_QUERIES)]


async def conversation(mcp_session, pause=None, variant=0):
    """One call per tool in a realistic order. Returns [(tool, ms, result)]."""
    out = []

    async def call(name, args, expect_error=None):
        if pause:
            await asyncio.sleep(pause())  # the caller talks between tool calls
        start = time.perf_counter()
        result = await mcp_session.call_tool(name, args)
        ms = (time.perf_counter() - start) * 1000
        if expect_error:
            assert result.isError and result.content[0].text.startswith(expect_error), (name, result.content)
        else:
            assert not result.isError, (name, args, result.content)
        out.append((name, ms, result.structuredContent))
        return result.structuredContent

    found = await call("buscar_tramit", {"q": rgc_query(variant)})
    assert {"21221", "21222"} & {r["id"] for r in found["resultats"]}, found
    await call("ver_tramit", {"id": "21222", "camps": ["requisits", "formulari"]})
    check = await call("validar_formulari", {"id": "21222", "dades": {**FORM_RGC, "dni_nie": "12345678A"}})
    assert not check["ok"] and check["errors"][0]["camp"] == "dni_nie", check
    await call("presentar_sollicitud", {"id": "21222", "dades": FORM_RGC}, expect_error="CONFIRMACIO_REQUERIDA")
    sent = await call("presentar_sollicitud", {"id": "21222", "dades": FORM_RGC, "confirmat": True})
    status = await call("estat_expedient", {"numero_registre": sent["numero_registre"]})
    assert status["estat"] == "presentada", status
    offices = await call("oficines_properes", {"tipus": "treball", "municipi": "Badalona"})
    office = offices["oficines"][0]["id"]
    slots = await call("disponibilitat_cita", {"oficina_id": office})
    await call("reservar_cita", {"oficina_id": office, "franja_id": slots["franges"][0]["franja_id"],
                                 "nom": "Anna Puig", "telefon": "612 345 678", "motiu": "Renda garantida",
                                 "confirmat": True})
    await call("derivar_a_huma", {"motiu": "peticio_usuari", "resum": "Vol parlar amb una persona."})
    return out


async def smoke():
    import httpx
    failures = []
    async with running_server() as base:
        async with httpx.AsyncClient(base_url=base, headers=_admin_headers(), timeout=30) as http:
            health_ = (await http.get("/health")).json()
            print(f"health: snapshot {health_['snapshot']['data']} sha256 {health_['snapshot']['sha256'][:12]}, "
                  f"cercador {health_['cercador']} ({health_['dispositiu'] or '-'})")
            reset = await http.post("/admin/smoke/reset", json={"fixture": "expedients"})
            assert reset.status_code == 200, reset.text
            async with client(base, "smoke") as session:
                listing = await session.list_tools()
                names = sorted(t.name for t in listing.tools)
                size = len(json.dumps([t.model_dump(by_alias=True, exclude_none=True, mode="json")
                                       for t in listing.tools], ensure_ascii=False, separators=(",", ":")))
                print(f"tools/list: {len(names)} eines, {size} caràcters (límit {SCHEMA_BUDGET})")
                if len(names) != 9 or size >= SCHEMA_BUDGET:
                    failures.append("tools/list")
                calls = await conversation(session)
                fixture = await session.call_tool("estat_expedient", {"numero_registre": "RGC-2026-000031"})
                assert fixture.structuredContent["estat"] == "requeriment_esmena", fixture.content
            state = (await http.get("/admin/smoke/state")).json()
            entries = (await http.get("/admin/smoke/log")).json()["log"]
        for name, ms, _ in calls:
            print(f"  {name:22s} {ms:7.1f} ms")
        if len(state["sollicituds"]) != 1 or len(state["cites"]) != 1 or len(state["derivacions"]) != 1:
            failures.append("state")
        if len(entries) != len(calls) + 1 or entries[3]["error_code"] != "CONFIRMACIO_REQUERIDA":
            failures.append("log")
        slow = [(n, ms) for n, ms, _ in calls if ms > 300]
        if slow:
            failures.append(f"lent: {slow}")
    print("SMOKE OK" if not failures else f"SMOKE FALLA: {failures}")
    return 0 if not failures else 1


def _percentile(values, p):
    values = sorted(values)
    return values[min(len(values) - 1, max(0, round(p / 100 * (len(values) - 1))))]


@contextlib.asynccontextmanager
async def server_process():
    """The server in its own process, as in production: bench clients must not share its GIL."""
    import httpx
    with listening_socket("127.0.0.1", 0) as probe:
        port = probe.getsockname()[1]
    proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "gencat.telefon_mcp", "--port", str(port),
                                                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        async with httpx.AsyncClient(base_url=base) as http:
            for _ in range(600):
                if proc.returncode is not None:
                    raise RuntimeError("El servidor s'ha aturat abans d'arrencar")
                try:
                    if (await http.get("/health")).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.5)
        yield base
    finally:
        proc.terminate()
        await proc.wait()


async def bench(parallel, rounds, pause, url=None):
    """N conversations at once, each on its own session; client wall time and server time per tool."""
    import random
    import httpx
    per_tool, server_ms = {}, {}
    context = contextlib.nullcontext(url) if url else server_process()
    async with context as base:
        async with httpx.AsyncClient(base_url=base, headers=_admin_headers(), timeout=60) as http:
            health_ = (await http.get("/health")).json()

            async def one(i):
                name = f"bench-{i}"
                rng = random.Random(i)
                async with client(base, name) as session:
                    for r in range(rounds):
                        await http.post(f"/admin/{name}/reset", json={"fixture": "buit", "seed": i + 1})
                        for tool, ms, _ in await conversation(session, pause=lambda: pause * rng.uniform(0.5, 1.5),
                                                              variant=i * rounds + r):
                            per_tool.setdefault(tool, []).append(ms)
                        for entry in (await http.get(f"/admin/{name}/log")).json()["log"]:
                            server_ms.setdefault(entry["tool"], []).append(entry["ms"])

            start = time.perf_counter()
            await asyncio.gather(*(one(i) for i in range(parallel)))
            wall = time.perf_counter() - start
    total = sum(len(v) for v in per_tool.values())
    print(f"{parallel} sessions en paral·lel × {rounds} converses, pausa {pause} s: {total} crides en {wall:.1f} s "
          f"(cercador {health_['cercador']})")
    print(f"{'eina':22s} {'n':>5s} {'p50 ms':>8s} {'p95 ms':>8s} {'max ms':>8s} {'servidor p50/p95':>18s}")
    for tool, values in per_tool.items():
        inner = server_ms.get(tool, [0])
        print(f"{tool:22s} {len(values):5d} {statistics.median(values):8.1f} {_percentile(values, 95):8.1f} "
              f"{max(values):8.1f} {statistics.median(inner):8.1f}/{_percentile(inner, 95):.1f}")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8010)))
    parser.add_argument("--smoke", action="store_true", help="Arrenca, fa tools/list i una crida per eina")
    parser.add_argument("--schemas", action="store_true", help=f"Escriu {os.path.basename(SCHEMAS)}")
    parser.add_argument("--bench", type=int, metavar="N", help="N sessions en paral·lel; mesura p50/p95")
    parser.add_argument("--rounds", type=int, default=5, help="Converses per sessió a --bench")
    parser.add_argument("--pausa", type=float, default=0.0, help="Segons mitjans entre crides a --bench")
    parser.add_argument("--url", help="Servidor ja engegat per a --bench (si no, n'engega un)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    tramits.retriever_mode()  # fail fast on a bad MCP_RETRIEVER
    if args.schemas:
        write_schemas()
        return 0
    if args.smoke:
        return asyncio.run(smoke())
    if args.bench:
        return asyncio.run(bench(args.bench, args.rounds, args.pausa, args.url))
    import uvicorn
    log.info("MCP a http://%s:%d/mcp/<session>", args.host, args.port)
    listener = listening_socket(args.host, args.port)
    server = uvicorn.Server(uvicorn.Config(create_app(args.host), log_level="warning", lifespan="on"))
    asyncio.run(server.serve(sockets=[listener]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
