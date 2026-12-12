"""Private PWA transport when the phone can do HTTPS but cannot upgrade to WebSocket."""
import asyncio
import base64
import json
import re
import secrets

from fastapi import HTTPException, WebSocket
from fastapi.responses import JSONResponse
from loguru import logger

from gencat.voz.missatges import is_demo_call


WIDE_UPLINK = "l16-16000"  # the browser line sends 16 kHz PCM16 (gencat/voz/web/linia.js)


class Phone:
    """Adapt ordered batches to the same ASGI messages Pipecat and the operator use."""

    def __init__(self, call_id, uplink=None):
        self.token = secrets.token_urlsafe(32)
        self.stream = "MZ" + secrets.token_hex(16)
        self.incoming = asyncio.Queue(maxsize=150)
        self.outgoing = []
        self.closed = False
        self.incoming.put_nowait({"type": "websocket.connect"})
        self.enqueue({"event": "connected", "protocol": "Call", "version": "1.0.0"})
        self.enqueue({"event": "start", "streamSid": self.stream,
                      "start": {"callSid": call_id, "streamSid": self.stream, "accountSid": "ACprova",
                                "customParameters": {"uplink": uplink} if uplink == WIDE_UPLINK else {}}})

    def enqueue(self, frame):
        if self.incoming.full():
            raise HTTPException(429)
        self.incoming.put_nowait({"type": "websocket.receive", "text": json.dumps(frame)})

    async def send(self, message):
        if message["type"] == "websocket.send":
            if len(self.outgoing) >= 150:
                raise OSError("Phone stopped reading")
            self.outgoing.append(json.loads(message["text"]))
        elif message["type"] == "websocket.close":
            self.closed = True

    async def serve(self, handle):
        socket = WebSocket({"type": "websocket", "headers": [], "path": "/ws"}, self.incoming.get, self.send)
        try:
            await socket.accept()
            await handle(socket)
        except Exception:
            logger.exception("HTTPS phone call failed")
        finally:
            self.closed = True

    def disconnect(self):
        self.closed = True
        if not self.incoming.full():
            self.incoming.put_nowait({"type": "websocket.disconnect", "code": 1000})


def valid_frame(frame):
    if not isinstance(frame, dict):
        return False
    if frame.get("event") == "dtmf":
        dtmf = frame.get("dtmf")
        return (isinstance(dtmf, dict) and isinstance(dtmf.get("digit"), str)
                and re.fullmatch(r"[0-9*#]", dtmf["digit"]))
    if frame.get("event") == "media" and isinstance(frame.get("media"), dict):
        payload = frame["media"].get("payload")
        # 20 ms: 160 bytes of 8 kHz μ-law, or 640 of the browser's 16 kHz PCM16 (marked "rate": 16000)
        size = 640 if frame["media"].get("rate") == 16000 else 160
        if isinstance(payload, str) and len(payload) == 4 * ((size + 2) // 3):
            try:
                return len(base64.b64decode(payload, validate=True)) == size
            except ValueError:
                return False
    return False


def mount(api, handle):
    phones = {}

    def expire(phone):
        if phones.pop(phone.token, None) is not None:
            phone.disconnect()
            # Allow the pipeline to finalise recordings and release its operator.
            if not phone.task.done():
                asyncio.get_running_loop().call_later(5, phone.task.cancel)

    @api.post("/telefon/audio")
    async def exchange(body: dict):
        frames = body.get("frames")
        if not isinstance(frames, list) or len(frames) > 100 or not all(map(valid_frame, frames)):
            raise HTTPException(400)
        if "token" not in body:
            if not is_demo_call(body.get("callSid")) or frames or body.get("stop"):
                raise HTTPException(400)
            if len(phones) >= 16:
                raise HTTPException(503)
            phone = Phone(body["callSid"], body.get("uplink"))
            phones[phone.token] = phone
            phone.task = asyncio.create_task(phone.serve(handle))
        else:
            phone = phones.get(str(body["token"]))
            if phone is None:
                raise HTTPException(410)
            phone.timeout.cancel()
        phone.timeout = asyncio.get_running_loop().call_later(8, expire, phone)
        if body.get("stop") or phone.closed:
            phone.timeout.cancel()
            expire(phone)
        else:
            for frame in frames:
                phone.enqueue({**frame, "streamSid": phone.stream})
        outgoing, phone.outgoing = phone.outgoing, []
        return JSONResponse({"token": phone.token, "frames": outgoing, "closed": phone.closed},
                            headers={"Cache-Control": "no-store"})

    @api.on_event("shutdown")
    async def shutdown():
        for phone in list(phones.values()):
            phone.timeout.cancel()
            expire(phone)
