"""Layer C, text against voice: the citizen's words reach the agent through a phone line.

    simulator text → spoken form (normalitzador) → Matxa (one voice per task) → phone channel (8 kHz, 300–3400 Hz,
    15 dB SNR, μ-law; eval/asr/capa_b.py) → Whisper 3370h → ITN (numbers back to digits) → what the agent hears

Everything else is the text benchmark: same simulator, tools, scorer. The scorer judges the citizen's real words
(a write confirmed by a misheard "sí" is unconfirmed); the agent and its verifier only see what was heard. The agent's
own words reach the citizen as text: a person on the phone hears far better than the ASR does.
"""
import asyncio
import hashlib
import re
import time

import numpy as np

from eval.asr.capa_b import phone_channel
from gencat.voz import teclat
from gencat.voz.itn import to_digits
from gencat.voz.matxa import SAMPLE_RATE, SPEAKERS, MatxaVoice
from gencat.voz.normalitzador import dir_en_veu

CITIZEN_VOICES = [s for s in SPEAKERS if s != "elia"]  # elia is the agent's voice in the pipeline


def voice_for(task_id):
    return CITIZEN_VOICES[int(hashlib.sha256(task_id.encode()).hexdigest(), 16) % len(CITIZEN_VOICES)]


class PhoneLine:
    def __init__(self, asr_path, matxa_path=None, language="ca", device="cuda:0", itn=True, tts_sessions=4,
                 tts_threads=8):
        import torch
        from transformers import pipeline
        self.language = None if language in (None, "", "auto") else language
        self.itn = itn
        dtype = torch.float16 if str(device).startswith("cuda") else torch.float32  # fp16 is for the GPU only
        self.asr = pipeline("automatic-speech-recognition", model=asr_path, dtype=dtype, device=device)
        # Matxa on CPU is the slow step (0.5–4 s per turn): a pool of sessions, one conversation per session at a time
        self.pool = asyncio.Queue()
        for _ in range(tts_sessions):
            self.pool.put_nowait(MatxaVoice(matxa_path, threads=tts_threads))
        self.asr_lock = asyncio.Lock()

    def _transcribe(self, audio16):
        kw = {"task": "transcribe", **({"language": self.language} if self.language else {})}
        # over 30 s, Whisper needs the audio in chunks (job 49474034: long-form mode raised, and dropped text locally)
        extra = {"chunk_length_s": 30, "stride_length_s": 5} if len(audio16) > 30 * 16000 else {}
        out = self.asr({"raw": audio16, "sampling_rate": 16000}, generate_kwargs=kw, **extra)
        return (out.get("text") or "").strip()

    async def hear(self, text, task, turn, keypad=None):
        """(heard text, info) for one citizen turn.

        keypad: whether the call has offered the keypad (gencat.voz.teclat). From then on a citizen who follows the
        instruction types the DNI/NIE, postal code and IBAN, which reach the agent intact; the rest is spoken.
        """
        if keypad:
            got, rest = teclat.typed_in(text)
            typed = [t for t in (teclat.compose(f, k) for f, k in got) if t]
            if typed:
                heard, info = await self.hear(rest, task, turn) if re.search(r"\w{3}", rest) else ("", {})
                return (heard + " " + " ".join(typed)).strip(), {**info, "teclat": [k for _, k in got]}
        if not text.strip():
            return text, {}
        spoken = dir_en_veu(text, task.get("idioma", "ca"))
        t0 = time.monotonic()
        voice = await self.pool.get()
        try:
            wav = await asyncio.to_thread(voice.say, spoken, voice_for(task["id"]))
        finally:
            self.pool.put_nowait(voice)
        t1 = time.monotonic()
        if wav.size == 0:
            return "", {"tts_ms": int(1000 * (t1 - t0)), "veu": voice_for(task["id"])}
        line = phone_channel(wav, SAMPLE_RATE, seed=turn)
        async with self.asr_lock:
            raw = await asyncio.to_thread(self._transcribe, line.astype(np.float32))
        heard = to_digits(raw) if self.itn else raw  # the pipeline does the same between Whisper and the agent
        return heard, {"tts_ms": int(1000 * (t1 - t0)), "asr_ms": int(1000 * (time.monotonic() - t1)),
                       "veu": voice_for(task["id"]), "audio_s": round(wav.size / SAMPLE_RATE, 2), "asr_raw": raw}
