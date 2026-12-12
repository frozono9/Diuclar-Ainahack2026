"""The operator console's side of the voice server: what the console sees and hears of individual calls.

- `mask`: DNI/NIE and IBAN never leave the server unmasked (`12345678Z` → `****5678Z`), in values and in free text,
  including the keys typed on the keypad. The call log on disk keeps the raw values; only the console feed is masked.
- `Hub` keeps masked events, requests and audio per call. The dashboard shows their status, while a detail page
  can follow one call by its console ID.
- Audio: `TapWebSocket` copies the citizen and Digui frames to the consoles following that call on `/consola/audio`.
  Each binary message begins with a tag byte followed by μ-law 8 kHz audio.
- Operator mode: the console claims a call by ID and sends a frame to confirm microphone capture. After Digui's
  announcement, the accepting socket sends audio to the citizen and receives the citizen's audio.

No Pipecat import here, so this is tested without audio.
"""
import asyncio
import base64
import json
import re
import time
from dataclasses import dataclass, field

LEG_CLEAR, LEG_CITIZEN, LEG_AGENT, LEG_RESET = 0, 1, 2, 3  # first byte of each /consola/audio message
AUDIO_QUEUE = 250  # 5 s of 20 ms frames per console; a slow console drops audio instead of slowing the call
MIC_FRAME_BYTES = 160  # 20 ms of μ-law at 8 kHz

# a DNI/NIE with its letter, digits possibly grouped ("12 345 678 Z", "12.345.678-Z"); without the letter only the
# 8 digits as one block (keypad, ITN), so dates, amounts and phone numbers are left alone
DNI_LETTER = re.compile(r"(?<![A-Za-z0-9])(?<!\d[ .])([XYZxyz][ .\-]?)?((?:\d[ .]?){6,7}\d)[ .\-]?([A-Za-z])(?![A-Za-z0-9])")
DNI_DIGITS = re.compile(r"(?<![A-Za-z0-9*])(?<!\d[ .])(\*[012]\d{7}|[XYZxyz]\d{7}|\d{8})(?![A-Za-z0-9])(?![ .]\d)")
IBAN = re.compile(r"(?<![A-Za-z0-9])([A-Z]{2}\d{2})((?:[ ]?[A-Z0-9]){11,30})(?![A-Za-z0-9])")
PHONE = re.compile(r"(?<![\w*])(?:\+34[ .-]?)?[6789](?:[ .-]?\d){8}(?![\w.,]\d|\w)")
EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
PHONE_KEYS = {"telefon", "phone", "tel", "mobil"}
EMAIL_KEYS = {"email", "correu", "correu_electronic"}
DNI_KEYS = {"dni", "nie", "dni_nie", "document"}
IBAN_KEYS = {"iban"}
PLAIN_KEYS = {"franja_id", "codi_cita", "numero_registre", "oficina_id", "tramit_id"}  # ids, never personal data:
# a slot «20261215-0930» has eight digits in a row and would read as a DNI
DROP_KEYS = {"tts"}  # the spoken form spells the DNI out in words; the console shows the written one


def _tail(digits, letter=""):
    return "****" + digits[-4:] + letter.upper()


def mask_text(text):
    def letter(m):
        digits = re.sub(r"\D", "", m.group(2))
        if len(digits) + (1 if m.group(1) else 0) not in (8, 9) or (m.group(1) and len(digits) != 7):
            return m.group(0)
        return _tail(digits, m.group(3))

    text = DNI_LETTER.sub(letter, text)
    text = DNI_DIGITS.sub(lambda m: _tail(re.sub(r"\D", "", m.group(1))), text)
    return IBAN.sub(lambda m: m.group(1) + " **** " + re.sub(r"\s", "", m.group(2))[-4:], text)


def mask_contacts(text):
    text = EMAIL.sub("****", text)
    return PHONE.sub(lambda m: _tail(re.sub(r"\D", "", m.group(0))), text)


def mask(obj, key=None):
    """Copy an event with identifiers and contact details masked."""
    if isinstance(obj, dict):
        return {k: mask(v, k) for k, v in obj.items() if k not in DROP_KEYS}
    if isinstance(obj, (list, tuple)):
        return [mask(v) for v in obj]
    if isinstance(obj, str):
        if key in PLAIN_KEYS:
            return obj
        if re.fullmatch(r"\*{4}\d{0,4}[A-Za-z]?|[A-Z]{2}\d{2} \*{4} [A-Z0-9]{4}", obj):
            return obj  # the file summary is masked again when the hub publishes it
        if key in PHONE_KEYS and obj.strip():
            return _tail(re.sub(r"\D", "", obj))
        if key in EMAIL_KEYS and obj.strip():
            return "****"
        if key in DNI_KEYS and obj.strip():
            v = re.sub(r"[\s.\-]", "", obj)
            m = re.fullmatch(r"\*?[XYZxyz0-2]?(\d*?)(\d{1,4})([A-Za-z]?)", v)
            return _tail(m.group(1) + m.group(2), m.group(3)) if m else "****"
        if key == "teclat" and len(re.sub(r"\D", "", obj)) >= 7:  # whatever was typed, even a malformed DNI
            return "****" + re.sub(r"\D", "", obj)[-4:]
        if key in IBAN_KEYS and obj.strip():
            v = re.sub(r"\s", "", obj)
            return v[:4] + " **** " + v[-4:]
        if key in {"ciutada", "resum", "result_excerpt", "text"}:
            obj = mask_contacts(obj)
        return mask_text(obj)
    return obj


# ---------------------------------------------------------------------------------------------- alerts

FIELD_NAMES = {"dni": "DNI/NIE", "cp": "codi postal", "iban": "IBAN", "tel": "telèfon"}
DERIVE_REASONS = {"font_no_disponible": "la font de dades no està disponible", "peticio_usuari": "ho demana el ciutadà", "fora_abast": "fora de l'àmbit", "crisi": "crisi",
                  "errors_reconeixement": "no s'entén la veu", "dades_invalides": "dades no vàlides",
                  "verificador": "el verificador no deixa respondre", "altre": "altre motiu"}
CRISIS = {"suicidi": "risc de suïcidi", "violencia": "violència", "emergencia": "emergència"}
DNI_ERROR = re.compile(r'"camp":\s*"(dni|nie|dni_nie)[^"]*"')


def alerts(ev):
    """The console alerts an event raises: [{"tipus", "titol", "detall"}] (event already masked)."""
    out = []
    if "teclat" in ev:
        field, keys = ev.get("camp"), ev.get("teclat") or ""
        name = FIELD_NAMES.get(field, "dades")
        out.append({"tipus": "teclat", "titol": "Entrada per teclat",
                    "detall": f"{name}: {keys}" + ("" if ev.get("ok") else " · no s'ha pogut llegir")})
        if field == "dni" and not ev.get("ok"):
            out.append({"tipus": "dni", "titol": "DNI no vàlid", "detall": f"Teclejat: {keys}"})
    if "fusio" in ev:
        out.append({"tipus": "fusio", "titol": "Torns fusionats",
                    "detall": "El ciutadà només feia una pausa: s'ha respost tot junt."})
    if "interrupcio" in ev:
        lost = len((ev["interrupcio"] or {}).get("no_dites") or [])
        out.append({"tipus": "interrupcio", "titol": "El ciutadà interromp",
                    "detall": "Diuclar calla" + (f"; no diu {lost} frase{'s' if lost != 1 else ''} de la resposta"
                                               if lost else "")})
    if "crisi" in ev:
        out.append({"tipus": "crisi", "titol": "Crisi detectada",
                    "detall": f"{CRISIS.get(ev['crisi'], ev['crisi'])}: resposta fixa amb el 112 i el 024"})
    if ev.get("operador") == "demanat":
        who = "L'operador ha agafat la trucada" if ev.get("origen") == "boto" else "L'agent passa la trucada"
        out.append({"tipus": "derivacio", "titol": "Passa a una persona", "detall": who})
    torn = ev.get("torn") or {}
    ver = torn.get("verificador") or {}
    if ver.get("motius"):
        out.append({"tipus": "verificador", "titol": "Verificador: frase regenerada",
                    "detall": "; ".join(ver["motius"])[:200]})
    for cut in ver.get("retallat") or []:
        out.append({"tipus": "verificador", "titol": "Verificador: frase retallada",
                    "detall": f"«{cut.get('frase', '')[:120]}» · {'; '.join(cut.get('motius') or [])[:120]}"})
    tool = ev.get("eina") or {}
    if tool.get("fase") == "fi":
        name, code, excerpt = tool.get("name"), tool.get("error_code"), tool.get("result_excerpt") or ""
        if name in ("validar_formulari", "presentar_sollicitud") and DNI_ERROR.search(excerpt) and (
                not tool.get("ok") or re.search(r'"errors":\s*\[\s*\{', excerpt)):
            out.append({"tipus": "dni", "titol": "DNI no vàlid", "detall": "La lletra o el número no quadren"})
        if code == "FORA_ABAST":
            out.append({"tipus": "fora_abast", "titol": "Fora d'àmbit", "detall": "Tràmit no curat per l'agent"})
        if name == "buscar_tramit" and '"altra_administracio"' in excerpt:
            m = re.search(r'"altra_administracio":\s*\{\s*"titol":\s*"([^"]*)', excerpt)
            out.append({"tipus": "fora_abast", "titol": "Fora d'àmbit",
                        "detall": f"És d'una altra administració{': ' + m.group(1) if m else ''}"})
        if name == "derivar_a_huma" and tool.get("ok"):
            motiu = (tool.get("args") or {}).get("motiu", "")
            out.append({"tipus": "derivacio", "titol": "Derivació a una persona",
                        "detall": DERIVE_REASONS.get(motiu, motiu or "sense motiu")})
            if motiu == "fora_abast":
                out.append({"tipus": "fora_abast", "titol": "Fora d'àmbit", "detall": "L'agent ho deriva"})
    return out


def procedure(tool, current):
    """The procedure in progress after a finished tool call: {"id", "titol"} or the current one."""
    if tool.get("fase") != "fi" or not tool.get("ok"):
        return current
    args, excerpt = tool.get("args") or {}, tool.get("result_excerpt") or ""
    title = re.search(r'"titol":\s*"([^"]+)"', excerpt)
    if tool.get("name") == "ver_tramit" or (args.get("id") and tool.get("name") in (
            "validar_formulari", "presentar_sollicitud")):
        tid = str(args.get("id") or "")
        same = current and current.get("id") == tid
        return {"id": tid, "titol": title.group(1) if title else (current or {}).get("titol", "") if same else ""}
    if tool.get("name") == "buscar_tramit" and not current and title:
        tid = re.search(r'"id":\s*"([^"]+)"', excerpt)
        return {"id": tid.group(1) if tid else "", "titol": title.group(1), "candidat": True}
    return current


def file_summary(state):
    """What the console shows of the MCP session state (GET /admin/{session}/state), masked."""
    state = state or {}
    val = (state.get("validacions") or [None])[-1]
    out = {"validacio": None, "sollicituds": [], "cites": [], "derivacions": [], "expedients": []}
    if val:
        res = val.get("resultat") or val
        out["validacio"] = {"tramit_id": val.get("tramit_id") or val.get("id"), "ok": res.get("ok"),
                            "falten": res.get("falten") or [], "errors": res.get("errors") or [],
                            "dades": val.get("dades") or {}}
    for s in state.get("sollicituds") or []:
        out["sollicituds"].append({"numero_registre": s.get("numero_registre"), "tramit_id": s.get("tramit_id"),
                                   "data": s.get("data")})
    for c in state.get("cites") or []:
        out["cites"].append({"codi_cita": c.get("codi_cita"), "oficina_id": c.get("oficina_id"),
                             "franja_id": c.get("franja_id"), "motiu": c.get("motiu")})
    for d in state.get("derivacions") or []:
        out["derivacions"].append({"motiu": d.get("motiu"), "resum": d.get("resum")})
    for e in state.get("expedients") or []:
        if e.get("origen") != "fixture":
            out["expedients"].append({"numero_registre": e.get("numero_registre"), "estat": e.get("estat")})
    return mask(out)


# ---------------------------------------------------------------------------------------------- the hub


TOPICS = {"oficines_properes": "Cita prèvia", "disponibilitat_cita": "Cita prèvia", "reservar_cita": "Cita prèvia",
          "estat_expedient": "Estat d'un expedient", "consultar_recollida_selectiva": "Recollida selectiva"}  # what a call is about when it is not a procedure
KEEP_ENDED = 40  # ended calls kept for a detail page opened late
DONE_ON_BOARD = 6  # the last calls that ended (resolved or reviewed) stay at the bottom of the dashboard


@dataclass(eq=False)
class Claim:
    owner: asyncio.Queue
    request: dict | None


@dataclass
class Call:
    id: str
    line: object
    started: float = field(default_factory=time.monotonic)
    backlog: list = field(default_factory=list)
    tramit: dict | None = None
    request: dict | None = None
    claim: Claim | None = None
    live: bool = False
    ended: float | None = None
    reviewed: bool = False
    handled: bool = False
    attention: str | None = None
    flagged: float | None = None
    reason: str = ""
    result: str = ""
    latest: dict | None = None
    topic: str = ""
    alerts: int = 0

    @property
    def state(self):
        if self.claim and self.ended is None:
            return "operador"
        if not (self.reviewed or self.handled) and (self.attention or self.request):
            return "atencio"
        return "resolta" if self.ended is not None else "en_curs"

    def summary(self):
        now = self.ended if self.ended is not None else time.monotonic()
        waiting = round(now - self.flagged, 1) if self.flagged is not None and self.state == "atencio" else None
        reason = self.reason
        if self.request and self.attention != "crisi":
            reason = f"Derivada: {DERIVE_REASONS.get(self.request['motiu'], DERIVE_REASONS['altre'])}"
        return {"id": self.id, "estat": self.state, "en_curs": self.ended is None,
                "s": round(now - self.started, 1), "espera": waiting, "motiu": reason,
                "tramit": (self.tramit or {}).get("titol") or self.topic, "ultima": self.latest,
                "avisos": self.alerts, "resultat": self.result, "revisada": self.reviewed}


class Hub:
    """Track every call by console ID. Views without an ID follow the foreground call."""

    def __init__(self):
        self.calls, self.active = {}, None
        self.subscribers, self.listeners = {}, {}
        self.watchers, self.resolved = set(), 0

    @property
    def call_id(self):
        return self.active.id if self.active else None

    @property
    def live(self):
        return bool(self.active and self.active.live)

    def is_live(self, call_id):
        call = self.calls.get(call_id)
        return bool(call and call.live)

    def has_viewers(self, call_id):
        return bool(self.watchers or any(self._follows(follows, call_id) for follows in self.subscribers.values()))

    def _follows(self, follows, call_id):
        return (self.call_id if follows is None else follows) == call_id

    def open_call(self, console_id, line=None, *, call_id=None):
        call = self.calls[console_id] = Call(console_id, line)
        self._send(call, {"tipus": "trucada", "call_id": call_id or console_id})
        self._select()
        self._dash(call)

    def close_call(self, call_id):
        call = self.calls.get(call_id)
        if call is None or call.ended is not None:
            return
        call.ended = time.monotonic()
        call.handled = call.live
        if claim := call.claim:
            call.line.release(claim)
        call.claim, call.live, call.line = None, False, None
        if call.state == "resolta":
            self.resolved += 1
        self._send(call, {"tipus": "penjada"})
        self._state_changed(call)
        self._select()
        self._prune_ended()

    def _prune_ended(self):
        ended = [c for c in self.calls.values() if c.ended is not None and c.state == "resolta"]
        for old in ended[:-KEEP_ENDED]:
            if old is not self.active:
                del self.calls[old.id]

    def _select(self):
        if self.active and self.active.ended is None and (self.active.claim or self.active.request):
            return
        active_calls = [c for c in self.calls.values() if c.ended is None]
        call = next((c for c in active_calls if c.request), None)
        if call is None:
            call = active_calls[-1] if active_calls else self.active
        if call is self.active:
            return
        self.active = call
        for q, follows in self.subscribers.items():
            if follows is None:
                self._put(q, self._snapshot(call))
                for ev in self._history(call):
                    self._put(q, ev)
        for q, follows in self.listeners.items():
            if follows is None:
                self._put(q, bytes([LEG_RESET]))

    def publish(self, call_id, event):
        call = self.calls.get(call_id)
        if call is None or call.ended is not None:
            return
        ev = mask({k: v for k, v in event.items() if k != "t"})
        if not ev:
            return
        state = self._state(call)
        self._send(call, ev)
        for alert in alerts(ev):
            self._send(call, {"avis": alert})
            self._note_alert(call, alert)
        if "eina" in ev:
            tramit = procedure(ev["eina"], call.tramit)
            if tramit != call.tramit:
                call.tramit = tramit
                self._send(call, {"tramit": tramit})

        self._note(call, ev)
        if state != self._state(call):
            self._state_changed(call)
        else:
            self._dash(call)

    def _note_alert(self, call, alert):
        call.alerts += 1
        if alert["tipus"] == "crisi":
            call.attention, call.reason = "crisi", f"Crisi: {alert['detall'].split(':')[0]}"
        elif alert["tipus"] == "derivacio" and alert["titol"].startswith("Derivació") and call.attention != "crisi":
            call.attention = "derivacio"
            call.reason = f"Derivada: {alert['detall']}"

    def _note(self, call, ev):
        for who, key in (("Ciutadà", "ciutada"), ("Digui", "agent")):
            if ev.get(key):
                call.latest = {"qui": who, "text": mask_contacts(ev[key])}
        tool = ev.get("eina") or {}
        if tool.get("fase") == "fi" and tool.get("ok") and tool.get("name") in TOPICS:
            call.topic = TOPICS[tool["name"]]
        if "dades_municipals" in ev:
            call.topic = TOPICS["consultar_recollida_selectiva"]
        if "expedient" in ev:
            f = ev["expedient"] or {}
            if f.get("sollicituds"):
                call.result = f"Sol·licitud {f['sollicituds'][-1].get('numero_registre') or ''}".strip()
            elif f.get("cites"):
                call.result = f"Cita {f['cites'][-1].get('codi_cita') or ''}".strip()

    @staticmethod
    def _put(queue, ev):
        try:
            queue.put_nowait(ev)
        except asyncio.QueueFull:
            pass

    def _send(self, call, ev, *, history=True):
        ev = {"s": round(time.monotonic() - call.started, 1), **ev}
        if history:
            if len(call.backlog) >= 2000:
                del call.backlog[1:501]
            call.backlog.append(ev)
        for q, follows in self.subscribers.items():
            if self._follows(follows, call.id):
                self._put(q, ev)

    @staticmethod
    def _state(call):
        return {"traspas": call.request, "estat_operador": "en_linia" if call.live else
                "pendent" if call.claim else None,
                "motiu_atencio": call.reason if call.state == "atencio" else "",
                "crisi_activa": call.ended is None and call.attention == "crisi",
                "revisable": call.ended is not None and call.state == "atencio"}

    def _state_changed(self, call):
        self._send(call, self._state(call), history=False)
        self._dash(call)

    @staticmethod
    def _snapshot(call):
        if call is None:
            return {"rellotge": None}
        now = call.ended if call.ended is not None else time.monotonic()
        return {"rellotge": round(now - call.started, 1), "en_curs": call.ended is None, "console_id": call.id,
                **Hub._state(call)}

    @staticmethod
    def _history(call):
        return [call.backlog[0], *call.backlog[1:][-1499:]] if call else []

    def subscribe(self, call_id=None):
        call = self.active if call_id is None else self.calls.get(call_id)
        q = asyncio.Queue(maxsize=2000)
        q.put_nowait(self._snapshot(call))
        for ev in self._history(call):
            q.put_nowait(ev)
        self.subscribers[q] = call_id
        return q

    def unsubscribe(self, q):
        self.subscribers.pop(q, None)

    def _dash(self, call):
        if call.state == "atencio" and call.flagged is None:
            call.flagged = time.monotonic()
        elif call.state != "atencio":
            call.flagged = None
        update = {"trucada": call.summary(), "resoltes": self.resolved}
        for q in self.watchers:
            self._put(q, update)

    def watch(self):
        """The dashboard's queue: every call that is on or needs a person, the last DONE_ON_BOARD that ended (oldest
        first), then each change."""
        q = asyncio.Queue(maxsize=2000)
        done = sorted((c for c in self.calls.values() if c.ended and c.state != "atencio"), key=lambda c: c.ended)
        q.put_nowait({"trucades": [c.summary() for c in self.calls.values() if not c.ended or c.state == "atencio"]
                      + [c.summary() for c in done[-DONE_ON_BOARD:]], "resoltes": self.resolved})
        self.watchers.add(q)
        return q

    def unwatch(self, q):
        self.watchers.discard(q)

    def reset(self):
        """Start the board from zero: forget every call that has ended and the resolved count. Calls still on the line
        stay. The dashboards get the new board at once."""
        self.calls = {k: c for k, c in self.calls.items() if c.ended is None}
        if self.active and self.active.id not in self.calls:
            self.active = None
            self._select()
        self.resolved = 0
        snapshot = {"trucades": [c.summary() for c in self.calls.values()], "resoltes": 0}
        for q in list(self.watchers):
            try:
                q.put_nowait(snapshot)
            except asyncio.QueueFull:
                pass

    def attend(self, call_id):
        """Review a closed call. Live calls require a microphone on an audio socket."""
        call = self.calls.get(call_id)
        if not call or call.ended is None:
            return False
        if call.state == "atencio":
            call.reviewed = True
            self.resolved += 1
            self._state_changed(call)
            self._prune_ended()
        return True

    def request(self, call_id, motiu, resum):
        call = self.calls.get(call_id)
        if call is None or call.ended is not None or call.request or call.claim:
            return False
        call.request = {"motiu": motiu, "resum": mask_text(mask_contacts(resum))[:300]}
        self._select()
        self._state_changed(call)
        return True

    def clear_request(self, call_id):
        call = self.calls.get(call_id)
        if call and call.request:
            call.request = None
            self._state_changed(call)
            self._select()

    def take_over(self, call_id, owner):
        call = self.calls.get(call_id)
        if (owner not in self.listeners or not self._follows(self.listeners[owner], call_id)
                or call is None or call.ended is not None or not call.line or call.claim or call.attention == "crisi"
                or any(c.claim and c.claim.owner is owner for c in self.calls.values())):
            return None
        claim = Claim(owner, call.request)
        if not call.line.take_over(claim):
            return None
        call.claim = claim
        self._state_changed(call)
        return claim

    def set_live(self, call_id, claim):
        call = self.calls.get(call_id)
        if claim is None or call is None or call.claim is not claim or call.live:
            return False
        call.live = True
        for q, follows in self.listeners.items():
            if q is not claim.owner and self._follows(follows, call.id):
                self._put(q, bytes([LEG_RESET]))
        self._state_changed(call)
        return True

    def release(self, call_id, claim):
        call = self.calls.get(call_id)
        if claim is None or call is None or call.claim is not claim:
            return
        call.claim, call.live = None, False
        call.line.release(claim)
        self._state_changed(call)
        self._select()

    async def operator_audio(self, owner, ulaw):
        if owner not in self.listeners or len(ulaw) != MIC_FRAME_BYTES:
            return
        follows = self.listeners[owner]
        call = self.calls.get(self.call_id if follows is None else follows)
        if call and call.live and call.claim.owner is owner:
            await call.line.send_media(ulaw)

    def listen(self, call_id=None):
        q = asyncio.Queue(maxsize=AUDIO_QUEUE)
        self.listeners[q] = call_id
        return q

    def unlisten(self, q):
        self.listeners.pop(q, None)
        for call in self.calls.values():
            if call.claim and call.claim.owner is q:
                self.release(call.id, call.claim)
                break

    def audio(self, call_id, leg, ulaw=b""):
        call = self.calls.get(call_id)
        if not call or call.ended is not None or (call.live and leg in (LEG_AGENT, LEG_CLEAR)):
            return
        message = bytes([leg]) + ulaw
        for q, follows in self.listeners.items():
            if self._follows(follows, call_id) and (not call.live or q is call.claim.owner):
                self._put(q, message)


HUB = Hub()


async def audio_socket(websocket, call_id=None):
    """Room audio and takeover commands share a socket so only the accepting console can speak."""
    await websocket.accept()
    hub = HUB
    q = hub.listen(call_id)

    async def pump():
        while True:
            message = await q.get()
            if isinstance(message, bytes):
                await websocket.send_bytes(message)
            else:
                await websocket.send_json(message)

    async def receive():
        pending = None
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
            if (frame := message.get("bytes")) is not None:
                if pending is None:
                    await hub.operator_audio(q, frame)
                    continue
                # The first captured frame proves the socket is ready. It is never forwarded to the call.
                claim = hub.take_over(pending, q) if len(frame) == MIC_FRAME_BYTES else None
                if q.full():
                    q.get_nowait()  # a control reply takes priority over room audio
                q.put_nowait({"agafa": pending, "ok": claim is not None})
                pending = None
            elif message.get("text"):
                try:
                    command = json.loads(message["text"])
                except ValueError:
                    continue
                call_id = command.get("agafa") if isinstance(command, dict) else None
                if isinstance(call_id, str):
                    pending = call_id

    tasks = [asyncio.create_task(pump()), asyncio.create_task(receive())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        hub.unlisten(q)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class TapWebSocket:
    """The Twilio websocket as Pipecat sees it, copying the audio of both legs to the hub."""

    def __init__(self, websocket, hub=None):
        self._ws, self._hub = websocket, hub if hub is not None else HUB
        self.call_id = None
        self._down = None  # audioop's resampler state for a wideband citizen leg

    def __getattr__(self, name):
        return getattr(self._ws, name)

    def _tap(self, text, leg):
        if self.call_id is None or not self._hub.listeners or '"event"' not in text:
            return
        try:
            msg = json.loads(text)
        except ValueError:
            return
        event = msg.get("event")
        if event == "media":
            audio = base64.b64decode(msg["media"]["payload"])
            if msg["media"].get("rate") == 16000:  # the browser's 16 kHz PCM16: the console listens in 8 kHz μ-law
                import audioop
                audio, self._down = audioop.ratecv(audio, 2, 1, 16000, 8000, self._down)
                audio = audioop.lin2ulaw(audio, 2)
            self._hub.audio(self.call_id, leg, audio)
        elif event == "clear" and leg == LEG_AGENT:
            self._hub.audio(self.call_id, LEG_CLEAR)

    async def receive(self):
        message = await self._ws.receive()
        if message.get("text"):
            self._tap(message["text"], LEG_CITIZEN)
        return message

    async def send_text(self, data):
        if self._hub.is_live(self.call_id):
            if json.loads(data).get("event") in ("media", "clear"):
                return  # queued Digui audio must not play over the operator
        self._tap(data, LEG_AGENT)
        await self._ws.send_text(data)


class Line:
    """What the hub can do to one call: send the operator's audio and hand the call over."""

    def __init__(self, websocket, stream_sid, take_over, release):
        self.websocket, self.stream_sid = websocket, stream_sid
        self._take_over, self._release = take_over, release
        self.lock = asyncio.Lock()

    def take_over(self, claim):
        return self._take_over(claim)

    def release(self, claim):
        self._release(claim)

    async def send_media(self, ulaw):
        message = json.dumps({"event": "media", "streamSid": self.stream_sid,
                              "media": {"payload": base64.b64encode(ulaw).decode()}})
        async with self.lock:
            try:
                await self.websocket.send_text(message)
            except Exception:  # noqa: BLE001 - the call is ending
                pass


# ---------------------------------------------------------------------------------------------- routes


def _sse(q, release):
    from fastapi.responses import StreamingResponse

    async def stream():
        try:
            yield "retry: 1000\n\n"
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"data: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            release(q)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def mount(api, page, *, default_detail=False):
    """The console's routes on `api`; `page(name)` serves an HTML file of gencat/voz/web. No frame headers: the pitch
    deck shows the console in an iframe. The hub is looked up on every request (tests swap `HUB`)."""
    from fastapi import WebSocket
    from fastapi.responses import JSONResponse

    @api.get("/trucades")
    async def trucades_page():
        return page("trucades.html")

    @api.get("/consola")
    async def consola_page(trucada: str | None = None):
        """Open a call by ID. The municipal demo also opens the foreground call at the bare URL."""
        return page("consola.html" if trucada or default_detail else "trucades.html")

    @api.get("/consola/trucades/events")
    async def consola_calls_events():
        return _sse(HUB.watch(), HUB.unwatch)

    @api.get("/consola/events")
    async def consola_events(trucada: str | None = None):
        return _sse(HUB.subscribe(None if trucada in (None, "", "ultima") else trucada), HUB.unsubscribe)

    @api.post("/consola/aten")
    async def consola_aten(trucada: str):
        call = HUB.calls.get(trucada)
        if call is None:
            return JSONResponse({"ok": False}, status_code=404)
        if not HUB.attend(trucada):
            return JSONResponse({"ok": False}, status_code=409)
        return {"ok": True}

    @api.websocket("/consola/audio")
    async def consola_audio(websocket: WebSocket, trucada: str | None = None):
        await audio_socket(websocket, None if trucada in (None, "", "ultima") else trucada)
