"""Private 012 voice transport through HTTPS when Safari stalls before /ws."""
import asyncio
import base64
import unittest

import httpx
from fastapi import FastAPI

from gencat.voz import http_line

CALL = "CAprova" + "0" * 25
AUDIO = {"event": "media", "media": {"payload": base64.b64encode(bytes(160)).decode()}}


class PhoneTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.api = FastAPI()
        self.heard = asyncio.Event()
        self.ended = asyncio.Event()
        self.calls = []

        async def handler(ws):
            connected = await ws.receive_json()
            start = await ws.receive_json()
            self.calls.append((connected, start))
            async for frame in ws.iter_json():
                await ws.send_json(frame)
                self.heard.set()
            self.ended.set()

        http_line.mount(self.api, handler)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.api), base_url="http://test")

    async def asyncTearDown(self):
        await self.client.aclose()

    async def send(self, **body):
        return await self.client.post("/telefon/audio", json={"frames": [], **body})

    async def test_preserves_call_audio_and_keypad_without_replaying_frames(self):
        reply = await self.send(callSid=CALL)
        self.assertEqual(reply.headers["cache-control"], "no-store")
        token = reply.json()["token"]
        key = {"event": "dtmf", "dtmf": {"digit": "#", "track": "inbound_track"}}
        await self.send(token=token, frames=[AUDIO, key])
        await asyncio.wait_for(self.heard.wait(), 1)
        connected, start = self.calls[0]
        self.assertEqual(connected["event"], "connected")
        self.assertEqual(start["start"]["callSid"], CALL)
        frames = (await self.send(token=token)).json()["frames"]
        self.assertEqual(frames, [dict(frame, streamSid=start["streamSid"]) for frame in [AUDIO, key]])
        self.assertFalse((await self.send(token=token)).json()["frames"])
        await self.send(token=token, stop=True)
        await asyncio.wait_for(self.ended.wait(), 1)
        self.assertEqual((await self.send(token=token)).status_code, 410)
        self.assertEqual(len(self.calls), 1)

    async def test_only_demo_calls_and_valid_media_or_dtmf(self):
        self.assertEqual((await self.send(callSid="CA" + "1" * 32)).status_code, 400)
        self.assertEqual((await self.send(token="unknown")).status_code, 410)
        token = (await self.send(callSid=CALL)).json()["token"]
        for frame in [{"event": "start"}, {"event": "media", "media": {"payload": "!" * 216}},
                      {"event": "dtmf", "dtmf": {"digit": "123"}}]:
            self.assertEqual((await self.send(token=token, frames=[frame])).status_code, 400)
        self.assertEqual((await self.send(token=token, frames=[AUDIO] * 101)).status_code, 400)
        await self.send(token=token, stop=True)
        await asyncio.wait_for(self.ended.wait(), 1)
