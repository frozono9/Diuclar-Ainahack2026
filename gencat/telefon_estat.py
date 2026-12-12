"""Per-session state, fixtures, call log and SSE fan-out for the phone MCP.

One `Sessio` per `/mcp/{session}`: its `Estat` (what the benchmark compares), the ordered call log
and the SSE subscribers. Sessions expire after two hours without activity.
"""
import asyncio
import copy
import dataclasses
import datetime as dt
import json
import re
import threading
import time
from dataclasses import dataclass, field

from . import telefon_dades as dades

TTL = 2 * 3600
SESSIO = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
DNI = re.compile(r"(?<![A-Za-z0-9])[XYZxyz]?\d{7,8}[A-Za-z](?![A-Za-z0-9])")
IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]){11,30}(?![A-Za-z0-9])")
DNI_KEYS = {"dni", "nie", "dni_nie"}
IBAN_KEYS = {"iban"}


@dataclass
class Estat:
    seed: int = 1
    fixture: str = "buit"
    avui: str = ""
    sollicituds: list = field(default_factory=list)   # {numero_registre, tramit_id, dades, data}
    cites: list = field(default_factory=list)         # {codi_cita, oficina_id, franja_id, nom, telefon, motiu}
    expedients: list = field(default_factory=list)    # {numero_registre, tramit_id, estat, historial, ...}
    validacions: list = field(default_factory=list)   # última validació per tràmit
    derivacions: list = field(default_factory=list)   # {motiu, resum, ts}
    oficines_plenes: list = field(default_factory=list)
    franges_ocupades: list = field(default_factory=list)  # {oficina_id, franja_id}
    comptadors: dict = field(default_factory=lambda: {"registre": 0, "cita": 0, "derivacio": 0})

    def data_avui(self):
        return dt.date.fromisoformat(self.avui)

    def ocupades(self, oficina_id):
        taken = {f["franja_id"] for f in self.franges_ocupades if f["oficina_id"] == oficina_id}
        return taken | {c["franja_id"] for c in self.cites if c["oficina_id"] == oficina_id}

    def to_json(self):
        return dataclasses.asdict(self)


def load_fixture(name, seed=None, avui=None):
    path = dades.FIXTURES / f"{name}.json"
    if not re.fullmatch(r"[a-z0-9_]+", name or "") or not path.exists():
        raise KeyError(name)
    raw = json.loads(path.read_text())
    estat = Estat(seed=int(seed if seed is not None else raw.get("seed", 1)), fixture=name,
                  avui=avui or raw.get("avui") or dt.date.today().isoformat())
    dt.date.fromisoformat(estat.avui)
    estat.expedients = copy.deepcopy(raw.get("expedients", []))
    for expedient in estat.expedients:
        expedient.setdefault("data_estat", expedient["historial"][-1]["data"])
        expedient["origen"] = "fixture"
    estat.oficines_plenes = list(raw.get("oficines_plenes", []))
    for entry in raw.get("franges_ocupades", []):
        if "franja_id" in entry:
            estat.franges_ocupades.append({"oficina_id": entry["oficina_id"], "franja_id": entry["franja_id"]})
        else:  # "primeres_lliures": n → take the first n slots this seed would offer
            free = dades.franges(estat.seed, entry["oficina_id"], estat.data_avui(), None, set(), False,
                                 n=entry["primeres_lliures"])
            estat.franges_ocupades += [{"oficina_id": entry["oficina_id"], "franja_id": f["franja_id"]} for f in free]
    return estat


def fixtures():
    out = {}
    for path in sorted(dades.FIXTURES.glob("*.json")):
        out[path.stem] = json.loads(path.read_text()).get("descripcio", "")
    return out


def _mask_value(value):
    v = re.sub(r"[\s.\-]", "", str(value))
    return v[0] + "*" * max(len(v) - 4, 1) + v[-3:] if len(v) > 4 else "*" * len(v)


def mask(obj, key=None):
    """DNI/NIE as 4*****21X and IBAN as ES12****1332, both in values and in free text."""
    if isinstance(obj, dict):
        return {k: mask(v, k) for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask(v) for v in obj]
    if isinstance(obj, str):
        if key in DNI_KEYS and obj.strip():
            return _mask_value(obj)
        if key in IBAN_KEYS and obj.strip():
            v = re.sub(r"\s", "", obj)
            return v[:4] + "*" * max(len(v) - 8, 1) + v[-4:]
        obj = DNI.sub(lambda m: _mask_value(m.group(0)), obj)
        return IBAN.sub(lambda m: m.group(0)[:4] + "****" + m.group(0)[-4:], obj)
    return obj


class Sessio:
    def __init__(self, name, estat):
        self.name = name
        self.estat = estat
        self.log = []
        self.lock = threading.RLock()
        self.subscribers = set()
        self.last = time.monotonic()

    def touch(self):
        self.last = time.monotonic()

    def record(self, entry):
        with self.lock:
            entry["n"] = len(self.log) + 1
            self.log.append(entry)
            return entry["n"]

    def publish(self, event, data):
        """Called from the event loop; slow consoles drop events instead of blocking tool calls."""
        message = {"event": event, "data": data}
        for queue in list(self.subscribers):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                pass


class Sessions:
    def __init__(self, ttl=TTL):
        self.ttl = ttl
        self._lock = threading.Lock()
        self._items = {}

    def _purge(self):
        now = time.monotonic()
        for name, sessio in list(self._items.items()):
            if now - sessio.last > self.ttl and not sessio.subscribers:
                del self._items[name]

    def get(self, name):
        if not SESSIO.match(name or ""):
            raise KeyError(name)
        with self._lock:
            self._purge()
            sessio = self._items.get(name)
            if sessio is None:
                sessio = self._items[name] = Sessio(name, load_fixture("buit"))
            sessio.touch()
            return sessio

    def reset(self, name, fixture="buit", seed=None, avui=None):
        estat = load_fixture(fixture, seed, avui)
        sessio = self.get(name)
        with sessio.lock:
            sessio.estat = estat
            sessio.log = []
        return sessio

    def __len__(self):
        with self._lock:
            return len(self._items)
