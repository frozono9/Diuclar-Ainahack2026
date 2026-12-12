"""Send public query results to the phone associated with a consented voice call."""
import argparse
import asyncio
import base64
import hmac
import json
import logging
import os
import re
import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from eval.bench.scorer import norm
from gencat.voz.frases import MISSATGES


_PHONE = re.compile(r"\+[1-9][0-9]{6,14}")
_TWILIO_CALL = re.compile(r"CA[0-9a-fA-F]{32}")
_TWILIO_ACCOUNT = re.compile(r"AC[0-9a-fA-F]{32}")
_DEMO_CALL = re.compile(r"CAprova[0-9a-f]{25}")
_MUNICIPAL_TOOL = "consultar_recollida_selectiva"
_012_TOOL = "ver_tramit"
_ITEM = (r"(?:el resultat|els resultats|les dades|(?:l'enllac|el link)(?: oficial)?|els passos|el resultado|los resultados|"
         r"los datos|el enlace(?: oficial)?|los pasos|aixo|esto)")
_POLITE = r"(?:[.,!?]? (?:si us plau|sisplau|por favor))?"
_SEND_REQUEST = re.compile(
    r"(?:(?:(?:em|m'ho|me lo) )?pots enviar(?:-me|-m'ho)?|(?:me )?puedes enviar(?:me|melo)?|"
    r"envia(?:'m|-me|-m'ho|melo|me)?|enviem|manda(?:me|melo)?)"
    rf"(?: (?P<item>{_ITEM})(?: (?:i|y) {_ITEM})?)?(?: (?:per missatge|por mensaje))?" + _POLITE
)
_YES = re.compile(r"(?:si|clar|claro|d'acord|vale|val|ok|perfecte|perfecto)(?:[, ]+si)?(?:[, ]+envia(?:-m'ho|'m|melo|me))?"
                  + _POLITE)
# At telephone bandwidth Whisper can lose the nasal in «envia'm» and the end
# of «missatge». Require both an explicit object and a channel for this variant.
_NOISY_REQUEST = re.compile(
    rf"en?vi(?:a'?|e)m {_ITEM}(?: i {_ITEM})? per (?:mitja|missatger|missatge)" + _POLITE
)


# «Me'l pots enviar per missatge?», «I l'enllaç me'l pots enviar?»: a send verb and what or how, in any order.
_CHANNEL = r"(?:missatge|missatges|sms|mensaje|mensajes|enllac|link|enlace|mobil|movil|whatsapp)"
_LOOSE_REQUEST = re.compile(rf".*\b(?:envi\w*|mand\w*)\b.*\b{_CHANNEL}\b.*|.*\b{_CHANNEL}\b.*\b(?:envi\w*|mand\w*)\b.*")


_NEW_REQUEST = re.compile(r"(?:(?:ara|hola|bon dia|doncs|pues|ahora) )*(?:vull|voldria|necessito|busco|quiero|quisiera|"
                          r"necesito)\b")


def _loose_request(said):
    # Short and on its own: after a DNI or other data the turn is still the citizen's (interrupcions).
    return (bool(_LOOSE_REQUEST.fullmatch(said)) and len(said.split()) <= 9
            and not re.search(r"\b(?:no|tampoc|tampoco|dni|nie|nif)\b|\d", said))


def _normalize_transcript(text):
    return norm(text.replace("’", "'")).strip(" .?!¿¡")


def _request_clause(said):
    # Whisper can attach a false start. Do not fast-close a dictation or discard a new subject.
    # Consent is always matched against the complete transcript.
    return re.sub(r"^(?:(?:tampoc|tampoco|doncs|pues|clar|claro|vale|eh|si|d'acord)[, ]*){1,3}[.?!…]+\s+[¿¡]?",
                  "", said)


def complete_message_request(text):
    """A whole send request with an explicit item. A bare verb may still lead into another phrase."""
    said = _request_clause(_normalize_transcript(text))
    match = _SEND_REQUEST.fullmatch(said)
    return bool((match and match["item"]) or _NOISY_REQUEST.fullmatch(said) or _loose_request(said))


class _PrivateRequestLog(logging.Filter):
    def filter(self, record):
        # HTTPX otherwise logs the whole URL at INFO, including BlueBubbles' query authentication.
        if isinstance(record.args, tuple):
            return not any(isinstance(arg, httpx.URL) and "password" in arg.params for arg in record.args)
        return True


@dataclass(frozen=True)
class BlueBubbles:
    base_url: str = field(repr=False)
    password: str = field(repr=False)
    ledger: Path
    demo_phone: str = field(default="", repr=False)

    def __post_init__(self):
        try:
            url = httpx.URL(self.base_url)
        except httpx.InvalidURL:
            raise ValueError("Invalid BlueBubbles URL") from None
        if (url.scheme not in {"http", "https"} or not url.host or url.userinfo or url.query or url.fragment
                or not self.password or self.demo_phone and not _PHONE.fullmatch(self.demo_phone)):
            raise ValueError("Invalid BlueBubbles configuration")
        logger = logging.getLogger("httpx")
        if not any(isinstance(f, _PrivateRequestLog) for f in logger.filters):
            logger.addFilter(_PrivateRequestLog())

    @classmethod
    def from_env(cls, ledger):
        url = os.environ.get("BLUEBUBBLES_BASE_URL", "").strip()
        password = os.environ.get("BLUEBUBBLES_PASSWORD", "")
        if not url and not password:
            return None
        return cls(url.rstrip("/"), password, ledger, os.environ.get("BLUEBUBBLES_DEMO_PHONE", "").strip())

    async def probe(self, client):
        try:
            response = await client.get(f"{self.base_url}/api/v1/ping", params={"password": self.password},
                                        timeout=5, follow_redirects=False)
            payload = response.json() if response.is_success else None
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            return False
        return isinstance(payload, dict) and payload.get("status") == 200 and payload.get("data") == "pong"

    def _record_attempt(self, key):
        self.ledger.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.ledger)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS attempts (id TEXT PRIMARY KEY)")
            return db.execute("INSERT OR IGNORE INTO attempts VALUES (?)", (key,)).rowcount == 1

    async def send(self, client, call_id, phone, message, *, content_key=None):
        attempt = str(uuid.uuid5(uuid.NAMESPACE_URL, f"digui:{call_id}\n{content_key or message}"))
        try:
            if not await asyncio.to_thread(self._record_attempt, attempt):
                return "duplicate"
        except (OSError, sqlite3.Error):
            return "unavailable"
        try:
            response = await client.post(f"{self.base_url}/api/v1/message/text", params={"password": self.password},
                                         json={"chatGuid": f"any;-;{phone}", "tempGuid": attempt, "message": message},
                                         timeout=httpx.Timeout(30, connect=5), follow_redirects=False)
            if not response.is_success:
                return "unconfirmed"
            payload = response.json()
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            return "unconfirmed"
        if isinstance(payload, dict) and (status := payload.get("status", 200)) in range(200, 300):
            for record in (payload, payload.get("data")):
                if isinstance(record, dict) and any(isinstance(record.get(k), str) and record[k].strip()
                                                    for k in ("guid", "id")):
                    return "sent"
        return "unconfirmed"


def _signed_twilio_socket(signature, host, token):
    # The proxy may terminate TLS, so verify the public URL instead of trusting the request's Host header.
    candidates = (f"{scheme}://{host}/ws{suffix}" for scheme in ("wss", "https") for suffix in ("", "/"))
    return any(hmac.compare_digest(base64.b64encode(hmac.digest(token.encode(), url.encode(), "sha1")),
                                  signature.encode()) for url in candidates)


def is_demo_call(call_id):
    return isinstance(call_id, str) and bool(_DEMO_CALL.fullmatch(call_id))


class PhoneInbox:
    """No SMS gateway: the browser phone (web/telefon.html) gets the message on the call's own socket and shows it
    as an incoming SMS. Only for test calls from the browser, which have no real number."""
    phone = "telefon"

    def __init__(self, websocket, stream_sid, sender="012"):
        self.websocket, self.stream_sid, self.sender, self.sent = websocket, stream_sid, sender, set()

    async def send(self, client, call_id, phone, message, *, content_key=None):
        key = content_key or message
        if key in self.sent:
            return "duplicate"
        try:
            await self.websocket.send_text(json.dumps({"event": "sms", "streamSid": self.stream_sid,
                                                       "sms": {"from": self.sender, "text": message}}))
        except Exception:  # noqa: BLE001 - the call is ending
            return "unavailable"
        self.sent.add(key)
        return "sent"


def messages_for_call(bridge, client, call_id, signature, public_host, account, token):
    """Resolve identity outside the model. A demo stream can only use the configured test phone."""
    messages = CallMessages(bridge, client, call_id, None)
    if bridge is None or not isinstance(call_id, str):
        return messages
    if is_demo_call(call_id):
        messages.phone, messages.demo = bridge.demo_phone, True
        return messages
    if (not _TWILIO_CALL.fullmatch(call_id) or not _TWILIO_ACCOUNT.fullmatch(account or "")
            or not public_host or not token or not _signed_twilio_socket(signature or "", public_host, token)):
        return messages
    messages.resolve_phone = lambda: _twilio_phone(client, call_id, account, token)
    return messages


async def _twilio_phone(client, call_id, account, token):
    try:
        response = await client.get(f"https://api.twilio.com/2010-04-01/Accounts/{account}/Calls/{call_id}.json",
                                    auth=(account, token), timeout=5, follow_redirects=False)
        if not response.is_success:
            return None
        call = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    if (isinstance(call, dict) and call.get("sid") == call_id and call.get("account_sid") == account
            and call.get("direction") == "inbound" and call.get("status") == "in-progress"
            and isinstance(phone := call.get("from"), str) and _PHONE.fullmatch(phone)):
        return phone
    return None


def _official_link(value):
    if not isinstance(value, str) or any(c.isspace() for c in value):
        return None
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL:
        return None
    if url.scheme == "https" and not url.userinfo and (url.host == "gencat.cat" or url.host.endswith(".gencat.cat")):
        return value
    return None


def procedure_steps(data):
    """Read each official step and its application channel for speech or a message."""
    source_steps = data.get("passos") or []
    application = next((step for step in source_steps if step.get("tipus") == "sollicitar"), None)
    for step in source_steps:
        if step.get("titol"):
            description = " ".join(step.get("descripcio", "").split())
            if step is application and not description:
                description = " ".join(c["detall"].strip() for c in data.get("canals", []) if c.get("detall"))
            title = step["titol"].rstrip(". ")
            yield step["n"], title, description


def _procedure_message(data, idioma):
    links = list(dict.fromkeys(filter(None, [_official_link(data.get("url_fitxa"))] +
                                     [_official_link(row.get("url")) for row in data.get("canals", [])])))
    if not links or not data.get("titol"):
        return None
    steps = [f"{number}. {title}" + (f". {description}" if description else "")
             for number, title, description in procedure_steps(data)]
    official = "Ficha oficial" if idioma == "es" else "Fitxa oficial"
    return "\n".join([data["titol"], *steps, f"{official}: {links[0]}", *links[1:]])


def _municipal_message(data, idioma):
    rows = [f"{row['municipi']} ({row['any']}): {row['percentatge'].replace('.', ',')} %"
            for row in data.get("resultats", []) if "percentatge" in row]
    if not rows or not data.get("font"):
        return None
    indicator, difference, source = ("Recogida selectiva de residuos municipales", "Diferencia", "Fuente") if idioma == "es" else (
        "Recollida selectiva de residus municipals", "Diferència", "Font")
    if "diferencia_punts_percentuals" in data:
        value = data["diferencia_punts_percentuals"].replace(".", ",")
        units = "puntos porcentuales" if idioma == "es" else "punts percentuals"
        rows.append(f"{difference}: {value} {units}")
    return "\n".join([indicator, *rows, f"{source}: {data['font']}"])


class CallMessages:
    def __init__(self, bridge, client, call_id, phone, *, demo=False):
        self.bridge, self.client, self.call_id, self.phone, self.demo = bridge, client, call_id, phone, demo
        self.latest = None
        self.pending = None
        self.played = lambda _: True
        self.resolve_phone = None
        self.before_send = None  # async, set per turn by the agent: «Molt bé, t'ho envio.» before the bridge

    def remember_transport(self):
        # The ATM catalogue is separate from the Generalitat procedure catalogue.
        self.latest = ("atm", {"url": "https://www.atm.cat/titols-tarifes/titols-i-tarifes/t-jove"})

    def observe(self, tool, ok, text):
        if tool not in {_MUNICIPAL_TOOL, _012_TOOL}:
            return
        self.latest = None
        if ok:
            try:
                data = json.loads(text)
            except ValueError:
                return
            if isinstance(data, dict):
                self.latest = (tool, data)

    def cut_offer(self):
        if self.pending and self.pending[0] and not self.played(self.pending[0]):
            self.pending = (None, *self.pending[1:])

    async def reply(self, text, idioma, fetch_steps=None):
        said = _normalize_transcript(text)
        lines = MISSATGES.get(idioma, MISSATGES["ca"])
        pending, self.pending = self.pending, None
        if pending:
            question, message, content_key = pending
            if said in {"si us plau", "sisplau", "por favor"}:
                # The ASR can split off the polite ending while the offer starts playing.
                # Ask again so the next "yes" follows a complete, audible question.
                question = lines["demo" if self.demo else "offer"]
                self.pending = (question, message, content_key)
                return question
            if _YES.fullmatch(said) and question and self.played(question):
                if self.before_send:
                    await self.before_send()
                outcome = await self.bridge.send(self.client, self.call_id, self.phone, message, content_key=content_key)
                return lines[outcome]
            if re.match(r"(?:si|no|cancela|cancella)\b", said):
                return lines["cancelled"]
        said = _request_clause(said)
        if not (_SEND_REQUEST.fullmatch(said) or _NOISY_REQUEST.fullmatch(said) or _loose_request(said)):
            # The last page consulted stays: «Com ho faig?» and then «me l'envies?» still mean that one.
            # A new request («Ara vull una altra cosa») leaves it.
            if _NEW_REQUEST.match(said):
                self.latest = None
            return None
        return await self.offer(idioma, said, fetch_steps)

    async def offer_text(self, question, message, idioma):
        """Offer a message already written (the town hall's link: voz.ajuntament); a later «sí» sends it."""
        lines = MISSATGES.get(idioma, MISSATGES["ca"])
        self.pending = None
        if not self.phone and self.resolve_phone:
            self.phone = await self.resolve_phone()
        if not self.phone:
            return lines["unavailable"]
        self.pending = (question, message, message)
        return question

    async def offer(self, idioma, said="", fetch_steps=None):
        lines = MISSATGES.get(idioma, MISSATGES["ca"])
        self.pending = None
        if not self.phone and self.resolve_phone:
            self.phone = await self.resolve_phone()
        if not self.phone:
            return lines["unavailable"]
        if not self.latest:
            return lines["empty"]
        tool, data = self.latest
        if tool == _012_TOOL and len(data.get("modalitats") or []) > 1:
            return lines["modality"]
        if tool == _012_TOOL and ("passos" in said or "pasos" in said) and not data.get("passos"):
            if fetch_steps and data.get("id"):
                args = {"id": data["id"], "camps": ["passos"], "idioma": idioma}
                if modality := (data.get("modalitat") or {}).get("n"):
                    args["modalitat"] = modality
                data = await fetch_steps(args) or {}
                if len(data.get("modalitats") or []) > 1:
                    return lines["modality"]
            if not data.get("passos"):
                return lines["no_steps"]
            self.latest = (tool, data)
        render = _procedure_message if tool == _012_TOOL else _municipal_message
        if tool == "atm":
            message = "T-jove · ATM Barcelona\n" + data["url"]
        else:
            message = render(data, idioma)
        if not message:
            return lines["empty"]
        question = lines["demo" if self.demo else "offer"]
        self.pending = (question, message, message if tool == "atm" else render(data, "ca"))
        return question


async def _probe():
    try:
        bridge = BlueBubbles.from_env(Path("out/trucades/bluebubbles.sqlite3"))
    except ValueError:
        print("BlueBubbles: invalid configuration")
        return 2
    if bridge is None:
        print("BlueBubbles: missing configuration")
        return 2
    async with httpx.AsyncClient(trust_env=False) as client:
        ready = await bridge.probe(client)
    print("BlueBubbles: reachable" if ready else "BlueBubbles: probe failed")
    return 0 if ready else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Check BlueBubbles with a read-only request.")
    parser.add_argument("--probe", action="store_true", required=True)
    parser.parse_args()
    raise SystemExit(asyncio.run(_probe()))
