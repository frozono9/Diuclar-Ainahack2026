"""The call's TTS: any sentence-at-a-time voice behind one Pipecat service, with the fixed lines synthesised once.

A voice is any object with `sample_rate` and `say_pcm16(text, language=None) -> bytes` (16-bit mono PCM at that
rate, blocking): Matxa (gencat.voz.matxa), OmniVoice (gencat.voz.omnivoice) or the TTS server on MN5
(`RemoteVoice`, eval/voz/tts_server.py). The service:

- splits what it is given into sentences, so the first one plays while the next is synthesised;
- takes each sentence from the `PhraseCache` when its normalised text is there (the fixed lines of
  gencat.voz.frases, synthesised at start: 0 ms of TTS), else asks the voice;
- reuses Vermut PCM on demand for sentences marked by the verified municipal renderer;
- sends the audio in 200 ms chunks, so an interruption can cut in early.

Text must already be speakable (gencat.voz.normalitzador.dir_en_veu).
"""
import asyncio
import re
import threading
import time
import unicodedata
from collections import OrderedDict
from collections.abc import AsyncGenerator
from concurrent.futures import Future
from contextvars import ContextVar

import numpy as np

SENTENCES = re.compile(r"(?<=[.!?…])\s+")
CHUNK_S = 0.2
VERIFIED_MUNICIPAL_SPEECH = "verified_municipal_speech"


def sentences(text):
    return [p.strip() for p in SENTENCES.split(text or "") if p.strip()]


def key(text):
    """The cache key: the same sentence however it is spaced, capitalised or apostrophised."""
    t = unicodedata.normalize("NFC", text or "").replace("’", "'")
    return re.sub(r"\s+", " ", t).strip().casefold()


def guess_language(text, default="ca"):
    """ca or es for one sentence the agent says, by function words (gencat.voz.politica): a voice that takes a
    language id (OmniVoice) reads Spanish answers as Spanish."""
    from gencat.voz.politica import detect_lang
    return detect_lang(text) or default


def to_pcm16(wav):
    """float waveform → 16-bit PCM bytes; a peak above 1 is normalised instead of clipped."""
    wav = np.asarray(wav, dtype=np.float32).reshape(-1)
    peak = float(np.max(np.abs(wav))) if wav.size else 0.0
    if peak > 1.0:
        wav = wav / peak
    return (np.clip(wav, -1.0, 1.0) * 32767).astype("<i2").tobytes()


def resample_pcm16(pcm, rate_in, rate_out):
    if rate_in == rate_out or not pcm:
        return pcm
    from math import gcd

    from scipy.signal import resample_poly
    g = gcd(rate_in, rate_out)
    x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
    return to_pcm16(resample_poly(x, rate_out // g, rate_in // g))


class PhraseCache:
    """PCM of whole sentences by `key`. Filled by `warm` (blocking: run it in a thread), read by the service."""

    def __init__(self):
        self._pcm, self.hits, self.misses = {}, 0, 0
        self.lock = threading.Lock()
        self.ready = threading.Event()
        self.warm_s = None
        self.errors = []

    def __len__(self):
        return len(self._pcm)

    def get(self, sentence):
        pcm = self._pcm.get(key(sentence))
        if pcm is None:
            self.misses += 1
        else:
            self.hits += 1
        return pcm

    def put(self, sentence, pcm):
        with self.lock:
            self._pcm[key(sentence)] = pcm

    def warm(self, voice, texts, final=True):
        """Synthesise every sentence of `texts` ([(text, language)] or [text]) not cached yet. A failure is logged
        and skipped: that line is then synthesised when it is said. Returns the number of sentences added.

        Only the primary voice of a FallbackVoice is used: the backup's audio must never be kept for a fixed line."""
        voice = getattr(voice, "primary", voice)
        t0, added = time.monotonic(), 0
        self.errors = []
        todo, seen = [], set()
        for item in texts:
            text, lang = item if isinstance(item, tuple) else (item, None)
            for s in sentences(text):
                if key(s) not in self._pcm and key(s) not in seen:
                    seen.add(key(s))
                    todo.append((s, lang))
        batch = getattr(voice, "say_pcm16_batch", None)
        try:
            if batch:  # OmniVoice: several sentences per generate() call
                for i in range(0, len(todo), 8):
                    part = todo[i:i + 8]
                    try:
                        for (s, _), pcm in zip(part, batch([s for s, _ in part], [lang for _, lang in part])):
                            self.put(s, pcm)
                            added += 1
                    except Exception as e:  # noqa: BLE001
                        self.errors.append(f"{type(e).__name__}: {e}"[:200])
            else:
                say = getattr(voice, "say_pcm16_for_cache", voice.say_pcm16)  # RemoteVoice: the patient timeout
                for s, lang in todo:
                    try:
                        self.put(s, say(s, lang))
                        added += 1
                    except Exception as e:  # noqa: BLE001
                        self.errors.append(f"{s[:40]}: {type(e).__name__}: {e}"[:200])
        finally:
            self.warm_s = round(time.monotonic() - t0, 2)
            if final or not self.errors:
                self.ready.set()
        return added

    def warm_until_ready(self, voice, texts, retry_s=10.0, give_up_s=1800.0, sleep=time.sleep):
        """warm() again every `retry_s` while sentences fail (the remote TTS is not up yet, or the tunnel is down),
        for at most `give_up_s`."""
        t0 = time.monotonic()
        while True:
            last = time.monotonic() - t0 + retry_s > give_up_s
            self.warm(voice, texts, final=last)
            if self.ready.is_set():
                return len(self)
            sleep(retry_s)

    def warm_in_background(self, voice, texts, **kw):
        thread = threading.Thread(target=self.warm_until_ready, args=(voice, texts), kwargs=kw, name="tts-warm",
                                  daemon=True)
        thread.start()
        return thread


class RemoteVoice:
    """eval/voz/tts_server.py on another machine (the MN5 GPU, through the tunnel): POST /synthesize.

    A sentence said live waits at most `timeout` (TTS_REMOTE_TIMEOUT, 4 s): Pipecat closes a context after
    TTS_TIMEOUT (8 s) without audio and turns the TTS off after three, so a stalled tunnel must fail early enough
    for Matxa to say the sentence. Warming the cache is not in a hurry (`cache_timeout`)."""

    def __init__(self, url, timeout=4.0, cache_timeout=60.0, expected_backend=None):
        import httpx
        self.url = url.rstrip("/")
        self.timeout, self.cache_timeout = timeout, cache_timeout
        self.expected_backend = expected_backend
        self.http = httpx.Client(timeout=httpx.Timeout(timeout, connect=2))
        self._rate, self.info, self._asked = None, {}, 0.0
        self.health()
        if self.expected_backend and self.info and self.info.get("backend") != self.expected_backend:
            self.close()
            raise RuntimeError(f"TTS_URL serves {self.info.get('backend')!r}, expected {self.expected_backend!r}")

    def health(self, timeout=5.0):
        """The server's /health, or {} if it does not answer yet (the tunnel may come up after the pipeline)."""
        self._asked = time.monotonic()
        try:
            response = self.http.get(f"{self.url}/health", timeout=timeout)
            response.raise_for_status()
            info = response.json()
            self._rate = int(info["sample_rate"])
            self.info = info
        except Exception:  # noqa: BLE001
            return {}
        return self.info

    @property
    def sample_rate(self):
        # read on the call's event loop: ask again at most every 30 s, and briefly, while the server is not known
        if self._rate is None and time.monotonic() - self._asked > 30:
            self.health(timeout=1.0)
        return self._rate or 24000  # OmniVoice's rate until the server says otherwise

    def say_pcm16(self, text, language=None, timeout=None):
        r = self.http.post(f"{self.url}/synthesize", json={"text": text, **({"language": language} if language else {})},
                           timeout=timeout or self.timeout)
        r.raise_for_status()
        if self.expected_backend and r.headers.get("x-tts-backend") != self.expected_backend:
            raise RuntimeError(f"TTS_URL response does not come from {self.expected_backend}")
        rate = int(r.headers.get("x-sample-rate", self.sample_rate))
        if self._rate is None:  # /health never answered: the first answer says the rate
            self._rate = rate
        if rate != self.sample_rate:  # never mix rates within a call: convert to the one the service announced
            return resample_pcm16(r.content, rate, self.sample_rate)
        return r.content

    def say_pcm16_for_cache(self, text, language=None):
        return self.say_pcm16(text, language, timeout=self.cache_timeout)

    def close(self):
        self.http.close()


class MunicipalPcmCache:
    """Bounded LRU for verified public speech, owned by a single primary voice instance."""

    def __init__(self, voice, max_entries=128, max_bytes=16 * 1024**2):
        self._voice = voice
        self.max_entries, self.max_bytes = max_entries, max_bytes
        self._pcm = OrderedDict()
        self._pending = {}
        self._lock = threading.Lock()
        self._bytes = self._hits = self._misses = self._coalesced = 0

    def stats(self):
        with self._lock:
            return {"hits": self._hits, "misses": self._misses, "bytes": self._bytes, "entries": len(self._pcm),
                    "coalesced": self._coalesced, "max_entries": self.max_entries, "max_bytes": self.max_bytes}

    def synthesize(self, text, language):
        rate = self._voice.sample_rate
        cache_key = (language, rate, key(text))
        with self._lock:
            if cache_key in self._pcm:
                self._hits += 1
                self._pcm.move_to_end(cache_key)
                return self._pcm[cache_key]
            pending = self._pending.get(cache_key)
            owner = pending is None
            if owner:
                self._misses += 1
                pending = self._pending[cache_key] = Future()
            else:
                self._coalesced += 1
        if not owner:
            return pending.result()

        try:
            pcm = self._voice.say_pcm16(text, language)
            if self.max_entries > 0 and 0 < len(pcm) <= self.max_bytes and self._voice.sample_rate == rate:
                with self._lock:
                    while len(self._pcm) >= self.max_entries or self._bytes + len(pcm) > self.max_bytes:
                        _, evicted = self._pcm.popitem(last=False)
                        self._bytes -= len(evicted)
                    self._pcm[cache_key] = pcm
                    self._bytes += len(pcm)
            pending.set_result(pcm)
            return pcm
        except BaseException as e:
            pending.set_exception(e)
            raise
        finally:
            with self._lock:
                del self._pending[cache_key]


class FallbackVoice:
    """The primary voice, and the backup (Matxa on the CPU) for any sentence the primary fails: a TTS failure must
    not leave the line silent. The backup's audio is resampled to the primary's rate. After a failure the primary
    is skipped for `pause_s`, so a dead server costs one timeout, not one per sentence."""

    def __init__(self, primary, backup, on_fallback=None, pause_s=15.0, clock=time.monotonic, *, municipal_cache=None):
        self.primary, self.backup, self.on_fallback = primary, backup, on_fallback
        self.pause_s, self.clock, self.skip_until = pause_s, clock, 0.0
        self.fallbacks = 0
        self.municipal_cache = municipal_cache

    @property
    def sample_rate(self):
        return self.primary.sample_rate

    def say_pcm16(self, text, language=None, *, verified_municipal=False):
        if self.backup is None or self.clock() >= self.skip_until:
            try:
                if verified_municipal and self.municipal_cache is not None:
                    return self.municipal_cache.synthesize(text, language)
                return self.primary.say_pcm16(text, language)
            except Exception as e:  # noqa: BLE001
                self.skip_until = self.clock() + self.pause_s
                if self.on_fallback:
                    self.on_fallback(e)
                if self.backup is None:
                    raise
        self.fallbacks += 1
        return resample_pcm16(self.backup.say_pcm16(text, language), self.backup.sample_rate, self.sample_rate)


def make_service(voice, cache=None, model="tts", language="ca", **kwargs):
    """The Pipecat TTSService for `voice`, imported lazily so the rest of gencat.voz does not need Pipecat."""
    from loguru import logger
    from pipecat.frames.frames import ErrorFrame, Frame, TTSSpeakFrame
    from pipecat.services.settings import TTSSettings
    from pipecat.services.tts_service import TTSService

    verified_text = ContextVar("verified_municipal_text", default=None)

    class SentenceTTSService(TTSService):
        """One sentence at a time; PCM out, resampled by Pipecat to the transport rate (8 kHz on a phone)."""

        def __init__(self, **kw):
            super().__init__(push_start_frame=True, push_stop_frames=True,
                             settings=TTSSettings(model=model, voice=str(getattr(voice, "name", model)),
                                                  language=language), **kw)
            self._voice, self._cache = voice, cache

        def can_generate_metrics(self) -> bool:
            return True

        async def process_frame(self, frame, direction):
            # Pipecat synthesizes a TTSSpeakFrame within this call and creates a fresh audio context for it.
            if isinstance(frame, TTSSpeakFrame) and frame.metadata.get(VERIFIED_MUNICIPAL_SPEECH) is True:
                token = verified_text.set(frame.text.strip())
                try:
                    return await super().process_frame(frame, direction)
                finally:
                    verified_text.reset(token)
            return await super().process_frame(frame, direction)

        async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame, None]:
            rate = voice.sample_rate
            verified = (verified_text.get() == text.strip() and getattr(voice, "municipal_cache", None) is not None)

            async def chunks():
                for piece in sentences(text):
                    if verified:
                        pcm = await asyncio.to_thread(self._voice.say_pcm16, piece, guess_language(piece, language),
                                                      verified_municipal=True)
                    else:
                        pcm = self._cache.get(piece) if self._cache is not None else None
                        if pcm is None:
                            pcm = await asyncio.to_thread(self._voice.say_pcm16, piece, guess_language(piece, language))
                    step = int(rate * CHUNK_S) * 2  # 200 ms of 16-bit audio
                    for i in range(0, len(pcm), step):
                        yield pcm[i:i + step]
            try:
                await self.start_tts_usage_metrics(text)
                async for frame in self._stream_audio_frames_from_iterator(chunks(), in_sample_rate=rate,
                                                                           context_id=context_id):
                    await self.stop_ttfb_metrics()
                    yield frame
            except Exception as e:  # noqa: BLE001 - a TTS failure must not end the call
                logger.error(f"{self} exception: {e}")
                yield ErrorFrame(error=f"{model} TTS error: {e}")
            finally:
                await self.stop_ttfb_metrics()

    return SentenceTTSService(**kwargs)
