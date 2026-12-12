"""The phone call as a Pipecat pipeline, served on a Twilio Media Streams websocket.

  phone (μ-law 8 kHz) → Silero VAD + turn detection → Whisper (3370h) → crisis rules → VoiceAgent
  (salamandra-7b-fc + LoRA v2, verificador, telefon_mcp tools) → normaliser → TTS → phone

Pipecat does the audio, VAD, turns and interruptions; the agent loop is the benchmarked one (gencat.voz.agent), not
Pipecat's LLM service, so the phone runs what was measured.

    uv run --extra voz python -m gencat.voz.pipeline --port 8765     # binds 127.0.0.1 only

TTS_ENGINE chooses Vermut or OmniVoice through TTS_URL, local OmniVoice, or Matxa. Matxa can also back up a remote
voice. The fixed lines (gencat.voz.frases) are synthesised once when the server starts and said from memory.

Configuration is by environment (see Config). Twilio needs a public wss:// URL for /ws; this server never binds
outside localhost, so exposing it (a tunnel, a proxy) is a separate, explicit decision.
"""
import argparse
import asyncio
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

import httpx
from loguru import logger

from gencat.voz import consola, crisi, dades, interrupcions, soroll, teclat, traspas
from gencat.voz.agent import FILLER, VoiceAgent
from gencat.voz.frases import (GREETING_DADES, HANDOVER, HANDOVER_DADES,
                             HANDOVER_LOST, HANDOVER_REQUEST, KEYS_AGAIN, LISTENING, NOT_UNDERSTOOD, RETRY_FAILURE, SAFE)
from gencat.voz.itn import to_digits
from gencat.voz.missatges import (BlueBubbles, CallMessages, PhoneInbox, complete_message_request, is_demo_call,
                                  messages_for_call)
from gencat.voz.normalitzador import dir_en_veu
from gencat.voz.dialogue import Repairs, misheard, normalized, stray, YES_NO
from gencat.voz.politica import Idioma, Silences, detect_lang, opening_greeting, strong_lang
from eval.bench import prompts


@dataclass
class Config:
    llm_url: str = field(default_factory=lambda: os.environ.get("LLM_URL", "http://127.0.0.1:8000/v1"))
    published: dades.PublishedRates | None = field(default=None, init=False, repr=False)
    llm_api_key: str | None = field(default_factory=lambda: os.environ.get("LLM_API_KEY"), repr=False)
    llm_model: str = field(default_factory=lambda: os.environ.get("LLM_MODEL", "salamandra-7b-fc-lora2"))
    agent_mode: str = field(default_factory=lambda: os.environ.get("AGENT_MODE", "verificador"))
    # the agent's system prompt (eval/bench/prompts.py): v1 is the one measured in test; v2 is the out-of-scope
    # candidate and becomes the default only if it passes its rule (docs/benchmark.md)
    agent_prompt: str = field(default_factory=lambda: os.environ.get("AGENT_PROMPT") or "v1")
    max_model_len: int = field(default_factory=lambda: int(os.environ.get("MAX_MODEL_LEN", "8192")))
    agent_max_tokens: int = field(default_factory=lambda: int(os.environ.get("AGENT_MAX_TOKENS", "512")))
    agent_thinking: bool = field(default_factory=lambda: os.environ.get("AGENT_THINKING", "0") == "1")
    mcp_url: str = field(default_factory=lambda: os.environ.get("MCP_URL", "http://127.0.0.1:8010"))
    mcp_fixture: str = field(default_factory=lambda: os.environ.get("MCP_FIXTURE", "buit"))
    repte: str = field(default_factory=lambda: os.environ.get("DIGUI_REPTE", "012"))
    municipal_queries: bool = field(default_factory=lambda: os.environ.get("DIGUI_012_DADES") == "1")
    stt_model: str = field(default_factory=lambda: os.environ.get(
        "STT_MODEL", "BSC-LT/faster-whisper-large-v3-ca-punctuated-3370h"))  # capa B: best WER at 8 kHz
    stt_device: str = field(default_factory=lambda: os.environ.get("STT_DEVICE", "auto"))
    stt_compute: str = field(default_factory=lambda: os.environ.get("STT_COMPUTE", "default"))
    stt_language: str = field(default_factory=lambda: os.environ.get("STT_LANGUAGE", "ca"))
    asr_url: str = field(default_factory=lambda: os.environ.get("ASR_URL", ""))  # remote Whisper (mn5/prova.sbatch)
    # end of speech to final transcript, p99: how long a turn waits for Whisper (GPU ~0.5 s; CPU tests need more)
    # Pipecat drops Whisper segments at or above this no-speech probability; its 0.4 lost whole turns of 8 kHz
    # speech in the local test. VAD already gates silence, so be permissive.
    stt_no_speech: float = field(default_factory=lambda: float(os.environ.get("STT_NO_SPEECH", "0.8")))
    stt_ttfs: float = field(default_factory=lambda: float(os.environ.get("STT_TTFS", "1.0")))
    turn_stop_timeout: float = field(default_factory=lambda: float(os.environ.get("USER_TURN_STOP_TIMEOUT", "5.0")))
    # faster-whisper's beam: 1, what layer B and the load study measured (Pipecat's default, 5, is slower:
    # docs/carga.md); transcriptions at once from the calls sharing the model
    stt_beam: int = field(default_factory=lambda: int(os.environ.get("STT_BEAM", "1")))
    stt_workers: int = field(default_factory=lambda: int(os.environ.get("STT_WORKERS", "4")))
    # noise and Whisper (docs/voz.md, «Ruido y ASR»): drop the transcripts gencat.voz.asr_qualitat calls noise (no
    # turn at all); the local Whisper's temperature fallback (the remote one takes mn5/prova.sbatch's flags); the
    # agent's last sentence as Whisper's prompt (the server needs --prompt-context)
    stt_reject: bool = field(default_factory=lambda: os.environ.get("STT_REJECT", "1") == "1")
    stt_fallback: bool = field(default_factory=lambda: os.environ.get("STT_FALLBACK", "1") == "1")
    stt_prompt_context: bool = field(default_factory=lambda: os.environ.get("STT_PROMPT_CONTEXT", "0") == "1")
    # Remote demos use Vermut. A CPU-only installation can run Matxa without a remote endpoint.
    tts_url: str = field(default_factory=lambda: os.environ.get("TTS_URL", ""))  # remote TTS (mn5/prova.sbatch)
    tts_engine: str = field(default_factory=lambda: os.environ.get(
        "TTS_ENGINE", "vermut" if os.environ.get("TTS_URL") else "matxa"))
    tts_fallback: bool | None = None
    tts_speaker: str = field(default_factory=lambda: os.environ.get("TTS_SPEAKER", "elia"))  # Matxa's voice
    tts_cuda: bool = field(default_factory=lambda: os.environ.get("TTS_CUDA", "0") == "1")
    # Pipecat's wait for a sentence's first audio; Matxa on CPU takes over 3 s for a long sentence, and three silent
    # contexts in a row mark the TTS unusable (prova on the box, 27/11)
    tts_timeout: float | None = None
    log_dir: str = field(default_factory=lambda: os.environ.get("CALL_LOG_DIR", "out/trucades"))
    bluebubbles: BlueBubbles | None = field(init=False, repr=False)
    # barge-in (gencat.voz.interrupcions): words the citizen must say over Digui to cut it (VAD alone never does;
    # 1 or less: any speech cuts, Pipecat's default), and how often their speech so far is transcribed meanwhile
    interrupt_min_words: int = field(default_factory=lambda: int(os.environ.get("INTERRUPT_MIN_WORDS", "2")))
    interrupt_every: float = field(default_factory=lambda: float(os.environ.get("INTERRUPT_PARTIAL_S", "0.3")))
    # the VAD in background noise (gencat.voz.soroll): Silero's params, and the near-field gate (dB the caller must
    # stand out above the room; 0: off) with the seconds of ambient it remembers
    vad_confidence: float = field(default_factory=lambda: float(os.environ.get("VAD_CONFIDENCE", "0.7")))
    vad_start_s: float = field(default_factory=lambda: float(os.environ.get("VAD_START_S", "0.2")))
    vad_stop_s: float = field(default_factory=lambda: float(os.environ.get("VAD_STOP_S", "0.2")))
    vad_min_volume: float = field(default_factory=lambda: float(os.environ.get("VAD_MIN_VOLUME", "0.6")))
    vad_gate_db: float = field(default_factory=lambda: float(os.environ.get("VAD_GATE_DB", "0")))
    vad_gate_window_s: float = field(default_factory=lambda: float(os.environ.get("VAD_GATE_WINDOW_S", "8")))
    # the longest stretch of speech before the VAD is made to stop, so noise cannot hold a turn open (0: no cap)
    vad_max_speech_s: float = field(default_factory=lambda: float(os.environ.get("VAD_MAX_SPEECH_S", "0")))

    def __post_init__(self):
        if self.repte not in ("012", "4"):
            raise ValueError(f"DIGUI_REPTE must be 012 or 4, not {self.repte!r}")
        if self.tts_fallback is None:
            self.tts_fallback = os.environ.get("TTS_FALLBACK", "0" if self.tts_engine == "vermut" else "1") == "1"
        if self.tts_timeout is None:
            default_timeout = "20" if self.tts_engine == "vermut" else "8"
            self.tts_timeout = float(os.environ.get("TTS_TIMEOUT", default_timeout))
        try:
            self.bluebubbles = BlueBubbles.from_env(Path(self.log_dir) / "bluebubbles.sqlite3")
        except ValueError:
            logger.warning("BlueBubbles configuration is invalid")
            self.bluebubbles = None


class McpConnection:
    """One telefon_mcp session for the whole call, owned by its own task (anyio scopes must exit where they began)."""

    def __init__(self, url, sid, fixture):
        self.url, self.sid, self.fixture = url, sid, fixture
        self.ready, self.stop = asyncio.Event(), asyncio.Event()
        self.session = self.listing = self.error = None
        self.task = None

    async def _own(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                (await c.post(f"{self.url}/admin/{self.sid}/reset", json={"fixture": self.fixture})).raise_for_status()
            async with streamable_http_client(f"{self.url}/mcp/{self.sid}") as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    self.listing, self.session = await session.list_tools(), session
                    self.ready.set()
                    await self.stop.wait()
        except Exception as e:  # noqa: BLE001 - reported to the call, which then hands over to the 012
            self.error = e
            self.ready.set()

    async def open(self):
        self.task = asyncio.create_task(self._own())
        await self.ready.wait()
        if self.error:
            raise RuntimeError(f"telefon_mcp: {self.error}")
        return self.session, self.listing

    async def close(self):
        self.stop.set()
        if self.task:
            await asyncio.wait([self.task], timeout=5)


def procedure_connection(cfg, sid):
    if cfg.repte == "012":
        return McpConnection(cfg.mcp_url, sid, cfg.mcp_fixture)
    return None


async def open_voice_agent(cfg, client, mcp, on_data=None, messages=None, *, say_public=None):
    options = {"mode": cfg.agent_mode, "max_model_len": cfg.max_model_len, "max_tokens": cfg.agent_max_tokens,
               "thinking": cfg.agent_thinking, "api_key": cfg.llm_api_key, "messages": messages}
    if mcp is None:
        session = dades.MunicipalDataSession(on_data, cfg.published)

        def say_rendered(result_text, say):
            return say_public if session.is_verified_result(result_text) else say

        return VoiceAgent(client, cfg.llm_url, cfg.llm_model, session, dades.LISTING,
                          system_prompt=dades.PROMPT, greeting=GREETING_DADES, render_result=dades.spoken_rows,
                          say_rendered=say_rendered if say_public is not None else None, **options)
    session, listing = await mcp.open()
    return VoiceAgent(client, cfg.llm_url, cfg.llm_model, session, listing, prompt=cfg.agent_prompt, **options)


def make_call_processor(cfg: Config, call_id: str, call_messages=None, *, console_id: str | None = None):
    """The FrameProcessor that runs one call. Built lazily so tests of the pure modules do not import Pipecat."""
    from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, CancelFrame, DataFrame, EndFrame,
                                       EndWorkerFrame, InputDTMFFrame, InterruptionFrame, LLMContextFrame, StartFrame,
                                       TTSSpeakFrame, UserStartedSpeakingFrame, UserStoppedSpeakingFrame)
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
    from gencat.voz.tts import VERIFIED_MUNICIPAL_SPEECH
    console_id = console_id or call_id
    handover = HANDOVER_DADES if cfg.repte == "4" else HANDOVER

    @dataclass
    class HandoverFinished(DataFrame):
        claim: consola.Claim

    class CallProcessor(FrameProcessor):
        def __init__(self):
            super().__init__(name="call")
            self.http = httpx.AsyncClient(timeout=httpx.Timeout(60, connect=5))
            self.mcp = procedure_connection(cfg, f"call-{call_id}"[:64])
            self.agent = None
            self.idioma, self.silences = Idioma(), Silences()
            self.lock = asyncio.Lock()
            self.busy = self.user_speaking = self.bot_speaking = self.ending = False
            self.bot_stopped_at = 0.0  # an echo transcript lands while Digui speaks or just after (interrupcions)
            self.interrupted = False
            self.last_activity = time.monotonic()
            self.ticker = None
            self.seen_user = 0
            self.keypad_offered, self.keys, self.keys_timer = False, "", None  # gencat.voz.teclat
            self.keypad_said = None  # (history message, invite line) of the last keypad invite
            self.events = EventLog(call_id, console_id)
            # the turn in progress, to merge it with the next one if the citizen was only pausing ("Bon dia." ...)
            self.current, self.current_text, self.current_spoke, self.current_mark = None, "", False, None
            self.answer_task = None
            self.operator, self.handover_task = None, None
            self.ready = self.handoff_logged = False
            self.failures, self.data_failed, self.last_text = 0, False, ""
            # noise in the room (docs/voz.md, «Ruido en el diálogo»): one rate-limited "not understood" for the
            # whole call, shared with the agent, and the transcripts the ASR marked doubtful since the last turn
            self.repairs = Repairs(clock=lambda: time.monotonic())
            self.asr_doubts = []
            # what the line has played (interrupcions.Heard), the answer in progress, and how many of its sentences
            # the citizen heard when they cut in (None: no cut)
            self.heard = interrupcions.Heard(lambda line: self.events.append(
                {"t": round(time.monotonic(), 3), "audio_start": line}))
            self.answer_no, self.heard_n = 0, None
            if call_messages is not None:
                call_messages.played = self.message_offer_played

        def message_offer_played(self, text):
            line = next((e for e in reversed(self.heard.line) if e["text"] == text), None)
            return bool(not self.operator and not self.ending and line and line.get("audible"))

        # ---------------------------------------------------------------- speech out
        async def say(self, text, force=False, agent=False, teclat=False, claim=None, *, verified_municipal=False):
            """Queue a line for the TTS. False if it was not said: the citizen cut in, so the rest of this answer
            is not said (`force`: a fixed line that is said anyway)."""
            if self.operator is not claim or (self.interrupted and not force):
                return False
            spoken = dir_en_veu(text, self.idioma.actual)
            if text not in FILLER.values():
                self.current_spoke = True
            self.heard.queued(text, agent and text not in FILLER.values(), self.answer_no, teclat)
            self.events.append({"t": round(time.monotonic(), 3), "agent": text, "tts": spoken})
            frame = TTSSpeakFrame(spoken)
            if verified_municipal:
                frame.metadata[VERIFIED_MUNICIPAL_SPEECH] = True
            await self.push_frame(frame)
            return True

        async def say_answer(self, text):
            """What the agent says: its sentences are the ones a cut can take out of its history."""
            return await self.say(text, agent=True)

        async def say_public_answer(self, text):
            return await self.say(text, agent=True, verified_municipal=True)

        def more_coming(self):
            """More of the answer is on its way: the agent is still answering, or sentences wait for the line."""
            return self.busy or any(e["estat"] == "cua" for e in self.heard.line)

        def short_answer(self, text, accio):
            """A short transcript over Digui (interrupcions.turn_strategies): dropped as noise, held until Digui
            stops, or delivered as the citizen's turn."""
            self.events.append({"t": round(time.monotonic(), 3), "curta": {"text": text, "accio": accio}})

        def cut_in(self):
            """An interruption reached the call: what was still queued for the line is not said. If the citizen
            spoke over Digui or a sentence of the answer was dropped, the agent's history keeps only what was heard
            and the call log (and the console) record the cut."""
            was_speaking, self.interrupted = self.bot_speaking, True
            if call_messages is not None:
                call_messages.cut_offer()
            heard, unheard = self.heard.cut()
            mine = lambda e: e["agent"] and e["torn"] == self.answer_no  # noqa: E731
            lost = [e["text"] for e in unheard if mine(e)]
            invite = next((e for e in heard + unheard if e["teclat"] and e["torn"] == self.answer_no
                           and e["estat"] != "dit"), None)
            if invite and self.keypad_said:  # the invite was not heard whole: out of history, offered again later
                self.keypad_offered, self.keypad_said = False, None
            if not (lost or was_speaking) or self.operator:
                return
            n = sum(1 for e in heard if mine(e))
            if self.agent and lost:
                self.heard_n = n
                self.agent.keep_heard(n)
            playing = next((e["text"] for e in reversed(heard) if e["estat"] == "sona"), None)
            self.events.append({"t": round(time.monotonic(), 3), "interrupcio": {
                "dites": n, "no_dites": lost, "tallada": playing, "parlava": was_speaking}})

        async def hang_up(self, reason):
            self.ending = True
            self.events.append({"t": round(time.monotonic(), 3), "fi": reason})
            await self.push_frame(EndWorkerFrame(reason=reason))  # downstream: queued speech is said first

        # ---------------------------------------------------------------- turns
        def expected_choice(self, text):
            choice = getattr(self.agent, "procedure_choice", None)
            return choice is not None and choice.select(text) is not None

        async def start_turn(self, text, *, keypad=False):
            """A new citizen turn. If the previous one is still being answered and nothing but the filler was said,
            the citizen was only pausing: drop that answer and its history, and answer both parts together."""
            if self.operator:  # the operator answers now: the turn is only shown on the console
                self.events.append({"t": round(time.monotonic(), 3), "ciutada": text, "operador": True})
                return
            recent = self.bot_speaking or time.monotonic() - self.bot_stopped_at < ECHO_AFTER_S
            if not keypad and recent and interrupcions.is_echo(
                    text, self.heard.said(1 if not self.bot_speaking else 2), expected=self.expected_choice):
                self.events.append({"t": round(time.monotonic(), 3), "eco": text})
                return
            wants_operator = traspas.asks_for_operator(text) or traspas.asks_for_operator(misheard(text))
            doubtful, self.asr_doubts = not keypad and self.doubtful(text), []
            if not keypad and self.current and not self.current.done() and not self.current_spoke and self.current_mark:
                mark = self.current_mark
                await self.cancel_task(self.current)
                if self.agent:
                    del self.agent.messages[mark[0]:]
                    del self.agent.citizen_texts[mark[1]:]
                    del self.agent.log[mark[2]:]
                text = f"{self.current_text} {text}".strip()
                self.events.append({"t": round(time.monotonic(), 3), "fusio": text})
                self.busy, self.current_mark = False, None
            self.current_text = text
            self.current = self.create_task(self.citizen_turn(text, wants_operator, doubtful), "turn")

        def on_asr(self, info):
            """The ASR's verdict on each transcript (ok / dubtos / soroll; soroll ones never become turns). A doubtful
            transcript makes the turn it ends up in doubtful (start_turn)."""
            if info.get("verdict") == "dubtos" and (said := normalized(info.get("text") or "")):
                self.asr_doubts.append(said)
                self.events.append({"t": round(time.monotonic(), 3), "asr_dubtos": {
                    k: info.get(k) for k in ("text", "avg_logprob", "no_speech_prob", "compression_ratio")}})

        def doubtful(self, text):
            # Whisper quotes what it takes from subtitles («“Generador filètric”.», right after a greeting, 12/12)
            phrase = normalized(text)
            return bool(re.match(r"\s*[“\"«]", text)) or any(d in phrase for d in self.asr_doubts)

        def expects_answer(self, text):
            """A short reply the call is waiting for: a menu choice or a yes/no. Never noise."""
            pending = call_messages is not None and call_messages.pending
            return bool(pending or self.expected_choice(text) or normalized(text) in YES_NO)

        def noise(self, text, doubtful):
            """Why this turn is not one for the agent, or None. Short doubtful ones are not acted on either: a one- or
            two-word noun phrase from a noisy line must not start a search or a procedure."""
            if self.expects_answer(text):
                return None
            if reason := stray(text):
                return reason
            if cfg.repte == "012" and opening_greeting(text):
                return "salutacio"
            if doubtful and len(normalized(text).split()) < 4:
                return "dubtos"
            return None

        async def noise_turn(self, text, reason):
            """Filler words and Whisper's hallucinations get silence; a bare greeting or a doubtful fragment a
            rate-limited line (dialogue.Repairs). None of it reaches the agent's history or counts as a failure."""
            self.events.append({"t": round(time.monotonic(), 3), "ignorat": {"text": text, "motiu": reason}})
            if reason == "salutacio":
                # The caller may only be pausing after «Bon dia.»: wait, so start_turn can merge it with the request.
                self.current_mark = (len(self.agent.messages), len(self.agent.citizen_texts),
                                     len(self.agent.log)) if self.agent else (0, 0, 0)
                await asyncio.sleep(GREETING_WAIT_S)
                self.current_mark = None
            if reason in ("salutacio", "dubtos", "buit"):
                first = LISTENING if reason == "salutacio" else None
                if line := self.repairs.next(self.idioma.actual, first):
                    await self.say(line)

        async def citizen_turn(self, text, wants_operator=False, doubtful=False):
            async with self.lock:
                if self.operator or self.ending:
                    return
                self.answer_task = asyncio.current_task()
                self.busy, self.interrupted, self.current_spoke = True, False, False
                self.data_failed = False
                self.answer_no, self.heard_n = self.answer_no + 1, None
                try:
                    self.events.append({"t": round(time.monotonic(), 3), "ciutada": text})
                    if not self.last_text and (opening := strong_lang(text)):
                        self.idioma.opening(opening)
                    else:
                        self.idioma.turn(detect_lang(text))
                    hit = crisi.detect(text)
                    if hit["categoria"]:
                        self.ending = True
                        consola.HUB.clear_request(console_id)
                        self.events.append({"t": round(time.monotonic(), 3), "crisi": hit["categoria"]})
                        await self.say(crisi.answer(hit["categoria"], self.idioma.actual))
                        await self._derive("crisi", f"Detector de crisi ({hit['categoria']}): {text[:300]}")
                        return await self.hang_up(f"crisi:{hit['categoria']}")
                    if wants_operator:
                        context = f"{text} Consulta anterior: {self.last_text}" if self.last_text else text
                        return await self.request_handoff("peticio_usuari", context)
                    if cfg.repte == "012" and not self.last_text and opening_greeting(text, sound_check=True):
                        return await self.say(LISTENING[self.idioma.actual])
                    if reason := self.noise(text, doubtful):
                        return await self.noise_turn(text, reason)
                    text = misheard(text)
                    # Keep follow-ups with the service selected by the opening question, unless that one found nothing.
                    if (cfg.repte == "012" and cfg.municipal_queries
                            and (not self.last_text or opening_greeting(self.last_text) or not self.procedure_found())
                            and not getattr(self.agent, "municipal", False) and dades.is_collection_question(text)):
                        self.agent = await self.open_agent(None)
                    if self.agent:
                        self.current_mark = (len(self.agent.messages), len(self.agent.citizen_texts), len(self.agent.log))
                    self.last_text = text
                    if self.agent is None:
                        if not await self.failed_turn("altre", text):
                            await self.say(RETRY_FAILURE[self.idioma.actual])
                        return
                    try:
                        self.agent.cut = lambda: self.interrupted or self.operator is not None
                        turn = await self.agent.turn(text, self.say_answer, idioma=self.idioma.actual)
                    except Exception as e:  # noqa: BLE001 - the LLM or MCP failed: never leave the line dead
                        logger.exception(f"agent turn failed: {e}")
                        if not self.interrupted and not await self.failed_turn("altre", text):
                            await self.say(RETRY_FAILURE[self.idioma.actual])
                        return
                    if self.heard_n is not None:  # cut while the turn was still running: what came after too
                        self.agent.keep_heard(self.heard_n)
                    self.events.append({"t": round(time.monotonic(), 3), "torn": {k: v for k, v in turn.items()
                                                                                  if k != "text"}})
                    if handoff := turn.get("traspas"):
                        return await self.request_handoff(handoff["motiu"], handoff["resum"])
                    if not self.interrupted:
                        reason = self.turn_failure(turn)
                        if reason == "soroll":
                            pass  # noise neither counts towards the operator nor clears real failures
                        elif reason:
                            if await self.failed_turn(reason, text):
                                return
                        else:
                            self.failures = 0
                    kp = None if self.mcp is None or self.keypad_offered or self.interrupted else teclat.offer(turn["text"])
                    if kp:  # once per call: invite the keypad for the DNI/NIE, postal code and IBAN
                        self.keypad_offered, line = True, kp[1]
                        await self.say(line, force=True, teclat=True)
                        # said, not put in the agent's history: the model never saw it in training (export_sft
                        # strips it) and in the live call of 29/11 it read it out again instead of asking the fields
                        self.keypad_said = (None, line)
                finally:
                    self.answer_task = None
                    self.busy, self.last_activity, self.current_mark = False, time.monotonic(), None

        async def _derive(self, motiu, resum):
            if self.agent is None or self.mcp is None:
                return
            try:
                session = self.mcp.session if getattr(self.agent, "municipal", False) else self.agent.session
                await session.call_tool("derivar_a_huma", {"motiu": motiu, "resum": resum})
            except Exception as e:  # noqa: BLE001
                logger.error(f"derivar_a_huma failed: {e}")

        def procedure_found(self):
            """The procedures agent has got somewhere (a procedure or another tool answered)."""
            return any(tool.get("ok") and tool.get("name") != "buscar_tramit"
                       for turn in getattr(self.agent, "log", []) for tool in turn.get("tool_calls") or [])

        def turn_failure(self, turn):
            if turn.get("soroll"):
                return "soroll"
            if turn.get("recovery"):
                return turn["recovery"]
            if self.data_failed:
                return "font_no_disponible"
            tools = turn.get("tool_calls") or []
            tool = tools[-1] if tools else {}
            if tool.get("name") in ("validar_formulari", "presentar_sollicitud") and re.search(
                    r'"errors":\s*\[\s*\{', tool.get("result_excerpt") or ""):
                return "dades_invalides"
            if tool and not tool.get("ok") and tool.get("error_code") not in (
                    "BLOCAT_ORQUESTRADOR", "FORA_ABAST"):
                return "altre"
            if turn["text"] == SAFE[self.idioma.actual] or not turn["text"]:
                return "verificador"
            return None

        async def failed_turn(self, reason, text=None):
            if self.operator or self.ending:
                return False
            self.failures += 1
            if self.failures == 2:
                return await self.request_handoff(reason, text or self.last_text)
            return False

        async def request_handoff(self, motiu, resum):
            if consola.HUB.request(console_id, motiu, resum):
                self.events.append({"t": round(time.monotonic(), 3), "sollicitud_operador": {"motiu": motiu}})
                return await self.say(HANDOVER_REQUEST[self.idioma.actual], force=True)
            return False

        async def unrecognized_turn(self):
            """A turn with speech but no words: in a noisy room, often. A rate-limited repair, not a failure."""
            if not self.operator and not self.ending:
                self.events.append({"t": round(time.monotonic(), 3), "ignorat": {"text": "", "motiu": "buit"}})
                if line := self.repairs.next(self.idioma.actual):
                    await self.say(line, force=True)

        # ---------------------------------------------------------------- the operator takes the call
        def request_operator(self, claim):
            if not self.ready or self.operator or self.ending:
                return False
            self.operator = claim  # claim synchronously, before other turns or another console can take it
            self.handover_task = self.create_task(self.hand_over(claim), "operator")
            return True

        async def hand_over(self, claim):
            request = claim.request
            self.events.append({"t": round(time.monotonic(), 3), "operador": "demanat",
                                "origen": "sollicitud" if request else "boto"})
            if self.keys_timer:
                self.keys_timer.cancel()
                self.keys_timer = None
            self.keys = ""
            if self.current and self.current is not self.answer_task and not self.current.done():
                await self.cancel_task(self.current)
            if self.answer_task and not self.answer_task.done():
                try:
                    await self.cancel_task(self.answer_task)
                finally:
                    if self.agent:
                        self.agent.finish_interrupted_tools()
            if self.operator is not claim:
                return
            # A quick acceptance should let the caller hear the request finish.
            # Flush other speech (including an unrelated answer during a manual takeover).
            pending = [e for e in self.heard.line if e["estat"] != "dit"]
            finishing_request = (request and len(pending) == 1 and pending[0]["estat"] == "sona"
                                 and pending[0]["text"] in HANDOVER_REQUEST.values())
            if not finishing_request:
                await self.broadcast_interruption()
                self.cut_in()
            self.operator_output = asyncio.Event()
            await self.say(handover[self.idioma.actual], force=True, claim=claim)
            await self.push_frame(HandoverFinished(claim))
            try:
                await asyncio.wait_for(self.operator_output.wait(), HANDOVER_MAX_S)
            except TimeoutError:
                consola.HUB.release(console_id, claim)
                return
            if not consola.HUB.set_live(console_id, claim):
                return
            self.events.append({"t": round(time.monotonic(), 3), "operador": "en_linia"})
            if self.mcp is not None and not self.handoff_logged:
                self.handoff_logged = True
                self.create_task(self.log_handover(request), "operator-derive")

        async def log_handover(self, request):
            if request:
                # The municipal-source reason is local to the console and never sent to the 012 tool.
                await self._derive(request["motiu"], request["resum"] or "Fallades seguides durant la trucada.")
            else:
                await self._derive("altre", "L'operador de la consola agafa la trucada.")
            if self.agent and consola.HUB.has_viewers(console_id):
                await self.refresh_file()

        def release_operator(self, claim):
            if self.operator is not claim:
                return
            self.operator = None
            if self.handover_task is not asyncio.current_task():
                self.handover_task.cancel()
            self.last_activity = time.monotonic()
            self.silences.reset()
            if not self.ending:
                self.create_task(self.resume_after_handover(), "operator-lost")

        async def resume_after_handover(self):
            if self.operator is None and not self.ending:
                await self.broadcast_interruption()
                await self.say(HANDOVER_LOST[self.idioma.actual], force=True)

        def after_output(self):
            """The marker follows the phrase through TTS and the paced phone output."""
            proc = self

            class HandoverOutput(FrameProcessor):
                async def process_frame(self, frame, direction):
                    await super().process_frame(frame, direction)
                    if isinstance(frame, HandoverFinished):
                        if frame.claim is proc.operator:
                            proc.operator_output.set()
                        return
                    await self.push_frame(frame, direction)

            return HandoverOutput(name="handover-output")

        async def keys_done(self):
            keys, field = self.keys, teclat.guess_field(self.keys)  # keys are welcome at any point of the call
            self.keys = ""
            if self.keys_timer:
                self.keys_timer.cancel()
                self.keys_timer = None
            text = teclat.compose(field, keys) if field else None
            self.events.append({"t": round(time.monotonic(), 3), "teclat": keys, "camp": field, "ok": bool(text)})
            if self.operator:  # the operator hears the tones; nobody else answers
                return
            if text:
                await self.start_turn(text, keypad=True)
            elif not await self.failed_turn("dades_invalides"):
                await self.say(KEYS_AGAIN, force=True)

        async def keys_wait(self):
            await asyncio.sleep(KEYS_TIMEOUT_S)  # no hash key: take what was typed
            self.keys_timer = None
            await self.keys_done()

        async def watch_silence(self):
            while not self.ending:
                await asyncio.sleep(1)
                if self.operator or self.busy or self.user_speaking or self.bot_speaking:
                    self.last_activity = time.monotonic()
                    continue
                hit = self.silences.tick(time.monotonic() - self.last_activity, self.idioma.actual)
                if hit:
                    text, action = hit
                    await self.say(text, force=True)
                    if action == "penja":
                        await self.hang_up("silenci")

        # ---------------------------------------------------------------- frames
        async def open_agent(self, connection):
            say_public = self.say_public_answer if cfg.tts_engine == "vermut" else None
            agent = await open_voice_agent(cfg, self.http, connection, self.on_data, messages=call_messages,
                                           say_public=say_public)
            agent.on_tool = self.on_tool
            agent.defer_handoff = True
            agent.repairs = self.repairs
            return agent

        async def process_frame(self, frame, direction):
            await super().process_frame(frame, direction)
            if isinstance(frame, StartFrame):
                await self.push_frame(frame, direction)
                try:
                    self.agent = await self.open_agent(self.mcp)
                except Exception as e:  # noqa: BLE001
                    logger.error(f"cannot start the agent for this call: {e}")
                greeting = GREETING_DADES if cfg.repte == "4" else prompts.GREETING
                await self.say(greeting, force=True)  # after StartFrame, so downstream is running
                self.last_activity = time.monotonic()
                self.ready = True
                self.ticker = self.create_task(self.watch_silence(), "silences")
                return
            if isinstance(frame, (EndFrame, CancelFrame)):
                await self.shutdown()
                await self.push_frame(frame, direction)
                return
            if isinstance(frame, LLMContextFrame):  # the user aggregator closed a citizen turn
                if frame.speculation or self.ending:
                    return
                messages = frame.context.get_messages()
                n_user = sum(1 for m in messages if isinstance(m, dict) and m.get("role") == "user")
                if n_user > self.seen_user:  # a new citizen turn (never re-answer an old one)
                    self.seen_user = n_user
                    text = to_digits(last_user_text(messages))  # Whisper writes numbers as words
                    if text:
                        await self.start_turn(text)
                        return
                return  # consumed: there is no Pipecat LLM after this processor
            if isinstance(frame, InputDTMFFrame):
                key = frame.button.value
                self.silences.reset()
                self.last_activity = time.monotonic()
                if key == "#":
                    await self.keys_done()
                else:
                    self.keys += key
                    if self.keys_timer:
                        self.keys_timer.cancel()
                    self.keys_timer = asyncio.ensure_future(self.keys_wait())
                return
            if isinstance(frame, InterruptionFrame):
                if self.operator:
                    return  # the handover announcement must reach the phone
                self.cut_in()  # the rest of this answer is not said; tools already called still finish
            elif isinstance(frame, UserStartedSpeakingFrame):
                self.user_speaking = True
                self.silences.reset()
            elif isinstance(frame, UserStoppedSpeakingFrame):
                self.user_speaking, self.last_activity = False, time.monotonic()
            elif isinstance(frame, BotStartedSpeakingFrame):
                self.bot_speaking = True
            elif isinstance(frame, BotStoppedSpeakingFrame):
                self.bot_speaking, self.last_activity = False, time.monotonic()
                self.bot_stopped_at = self.last_activity
            await self.push_frame(frame, direction)

        def on_tool(self, entry):
            self.events.append({"t": round(time.monotonic(), 3), "eina": entry})
            if (self.mcp is not None and entry.get("name") != dades.TOOL_NAME
                    and entry.get("fase") == "fi" and consola.HUB.has_viewers(console_id)):
                self.create_task(self.refresh_file(), "file-state")

        def on_data(self, result):
            rows = result["resultats"]
            self.data_failed = (any(row.get("estat") == "font_no_disponible" for row in rows)
                                and not any("percentatge" in row for row in rows))
            self.events.append({"t": round(time.monotonic(), 3), "dades_municipals": result})

        async def refresh_file(self):
            """The MCP session state after a tool call, for the console's file panel."""
            token = os.environ.get("MCP_ADMIN_TOKEN")
            try:
                r = await self.http.get(f"{cfg.mcp_url}/admin/{self.mcp.sid}/state",
                                        headers={"Authorization": f"Bearer {token}"} if token else {}, timeout=5)
                r.raise_for_status()
                self.events.append({"t": round(time.monotonic(), 3), "expedient": consola.file_summary(r.json())})
            except Exception as e:  # noqa: BLE001 - the panel just stays as it was
                logger.warning(f"MCP state for the console: {e}")

        async def shutdown(self):
            self.ending = True
            if self.handover_task and not self.handover_task.done():
                await self.cancel_task(self.handover_task)
            if self.current and not self.current.done() and self.current is not asyncio.current_task():
                await self.cancel_task(self.current)
            if self.ticker:
                await self.cancel_task(self.ticker)
                self.ticker = None
            if self.mcp is not None:
                await self.mcp.close()
            await self.http.aclose()
            save_log(cfg, call_id, self)

    return CallProcessor()


GREETING_WAIT_S = 1.0  # a bare «Bon dia.» waits this long for the rest of the request before it is answered
ECHO_AFTER_S = 2.5  # a transcript of Digui's own words this soon after it stopped is the phone's echo
KEYS_TIMEOUT_S = 5
HANDOVER_MAX_S = 12  # release the claim if the announcement never makes it through the output
SUBSCRIBERS = {}  # call id -> queues of the /prova pages watching that call


class EventLog(list):
    """The call log, also streamed to any test page watching the call."""

    def __init__(self, call_id, console_id):
        super().__init__()
        self.call_id, self.console_id = call_id, console_id

    def append(self, event):
        super().append(event)
        for q in SUBSCRIBERS.get(self.call_id, []):
            q.put_nowait(event)
        consola.HUB.publish(self.console_id, event)  # the console feed is masked separately




def last_user_text(messages):
    for m in reversed(messages):
        if (m.get("role") if isinstance(m, dict) else None) == "user":
            c = m.get("content")
            if isinstance(c, list):
                c = " ".join(p.get("text", "") for p in c if isinstance(p, dict))
            return (c or "").strip()
    return ""


def save_log(cfg, call_id, proc):
    import json
    import pathlib
    try:
        out = pathlib.Path(cfg.log_dir)
        out.mkdir(parents=True, exist_ok=True)
        record = {"call_id": call_id, "events": proc.events,
                  "turns": proc.agent.log if proc.agent else [], "messages": proc.agent.messages if proc.agent else []}
        (out / f"{call_id}.json").write_text(json.dumps(record, ensure_ascii=False, indent=1))
    except Exception as e:  # noqa: BLE001
        logger.error(f"call log not saved: {e}")


# -------------------------------------------------------------------------------------------------- the call


async def run_call(websocket, cfg: Config, stt=None, tts=None):
    """Serve one Twilio Media Streams websocket until the call ends."""
    from pipecat.pipeline.pipeline import Pipeline
    from pipecat.workers.runner import WorkerRunner
    from pipecat.pipeline.worker import PipelineParams, PipelineWorker
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregator, LLMUserAggregatorParams
    from pipecat.runner.utils import parse_telephony_websocket
    from pipecat.serializers.twilio import TwilioFrameSerializer
    from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams, FastAPIWebsocketTransport

    raw, websocket = websocket, consola.TapWebSocket(websocket)  # copies both legs' audio to the console
    kind, call = await parse_telephony_websocket(websocket)
    if kind != "twilio":
        raise ValueError(f"only Twilio Media Streams is wired, got {kind}")
    call_id = call["call_id"] or call["stream_id"]
    console_id = uuid4().hex  # a reconnect can present the same telephony call ID
    websocket.call_id = console_id
    sid, token = os.environ.get("TWILIO_ACCOUNT_SID"), os.environ.get("TWILIO_AUTH_TOKEN")
    # Browser test streams share /ws with Twilio but have no Twilio call to hang up.
    # The browser line asks for a 16 kHz PCM uplink in the start message; a real telephone call stays at 8 kHz μ-law.
    from gencat.voz.http_line import WIDE_UPLINK
    wide = (call.get("body") or {}).get("uplink") == WIDE_UPLINK
    serializer = line_serializer(stream_sid=call["stream_id"], call_sid=call["call_id"],
                                 account_sid=sid, auth_token=token,
                                 params=TwilioFrameSerializer.InputParams(
                                     auto_hang_up=bool(sid and token and not is_demo_call(call_id))))
    transport = FastAPIWebsocketTransport(websocket=websocket, params=FastAPIWebsocketParams(
        audio_in_enabled=True, audio_out_enabled=True, add_wav_header=False, serializer=serializer))
    message_http = messages = None
    if cfg.bluebubbles is not None:
        message_http = httpx.AsyncClient(trust_env=False)
        messages = messages_for_call(cfg.bluebubbles, message_http, call["call_id"],
                                     raw.headers.get("x-twilio-signature"), os.environ.get("PUBLIC_HOST"), sid, token)
    elif is_demo_call(call["call_id"]) and os.environ.get("SMS_TELEFON", "1") != "0":
        # Without BlueBubbles the browser phone shows the SMS itself (missatges.PhoneInbox).
        inbox = PhoneInbox(raw, call["stream_id"])
        messages = CallMessages(inbox, None, call["call_id"], inbox.phone)
    call_proc = make_call_processor(cfg, call_id, messages, console_id=console_id)
    more = call_proc.more_coming  # a gap between sentences of the answer, not its end (interrupcions)
    # the ASR's verdict per transcript (noise never becomes a turn), and Digui's last line as Whisper's prompt
    asr_hooks = {"on_asr": call_proc.on_asr, "prompt": lambda: " ".join(call_proc.heard.said(1))}
    stt = stt or (make_remote_stt(cfg, more, **asr_hooks) if cfg.asr_url else make_stt(cfg, more, **asr_hooks))
    tts = tts or make_tts(cfg)
    user = LLMUserAggregator(LLMContext(), params=LLMUserAggregatorParams(
        vad_analyzer=soroll.make_vad(cfg), user_turn_stop_timeout=cfg.turn_stop_timeout,
        user_turn_strategies=interrupcions.turn_strategies(cfg.interrupt_min_words, on_short=call_proc.short_answer,
                                                           more_coming=more, said=call_proc.heard.said,
                                                           expected=call_proc.expected_choice,
                                                           complete_request=complete_message_request if messages else None)))

    @user.event_handler("on_user_turn_stopped")
    async def _empty_turn(_aggregator, _strategy, message):
        if not (message.content or "").strip():
            await call_proc.unrecognized_turn()

    tools = "municipal data" if cfg.repte == "4" else f"mcp {cfg.mcp_url}, prompt {cfg.agent_prompt}"
    logger.info(f"call {call_id}: llm {cfg.llm_url} ({cfg.llm_model}, {cfg.agent_mode}), {tools}")
    line = consola.Line(raw, call["stream_id"], call_proc.request_operator, call_proc.release_operator)
    pipeline = Pipeline([transport.input(), stt, user, call_proc, tts, transport.output(),
                         interrupcions.heard_processor(call_proc.heard), call_proc.after_output()])
    worker = PipelineWorker(pipeline, params=PipelineParams(audio_in_sample_rate=16000 if wide else 8000, audio_out_sample_rate=8000,
                                                            enable_metrics=True))

    runner = WorkerRunner(handle_sigint=False)

    @transport.event_handler("on_client_disconnected")
    async def _disconnected(_transport, _ws):
        await runner.cancel()

    consola.HUB.open_call(console_id, line, call_id=call_id)
    try:
        await runner.add_workers(worker)
        await runner.run()
    finally:
        consola.HUB.close_call(console_id)
        if message_http is not None:
            await message_http.aclose()


def line_serializer(**kw):
    """Twilio's serializer, also taking the browser line's wideband uplink: a media frame marked "rate": 16000
    carries 20 ms of 16 kHz PCM16 (gencat/voz/web/linia.js) instead of 8 kHz μ-law. The downlink stays μ-law."""
    import base64
    import json

    from pipecat.frames.frames import InputAudioRawFrame
    from pipecat.serializers.twilio import TwilioFrameSerializer

    class LineSerializer(TwilioFrameSerializer):
        async def deserialize(self, data):
            if isinstance(data, str) and '"rate"' in data:
                try:
                    media = json.loads(data).get("media") or {}
                except ValueError:
                    return None
                if media.get("rate") == 16000 and media.get("payload"):
                    return InputAudioRawFrame(audio=base64.b64decode(media["payload"]), num_channels=1,
                                              sample_rate=16000)
            return await super().deserialize(data)

    return LineSerializer(**kw)


_SHARED = {}


def with_early_words(cls, cfg, more_coming=None):
    """The STT class that also transcribes speech over Digui as it goes, when words decide the cut. Its looks run
    with asr_qualitat.LOOKING set, so the STT decodes them cheaply and keeps them out of on_asr."""
    if cfg.interrupt_min_words <= 1:
        return cls
    early = interrupcions.early_words(cls, every_s=cfg.interrupt_every, more_coming=more_coming)
    if not hasattr(early, "_transcribe_so_far"):
        return early
    from gencat.voz import asr_qualitat

    class Looks(early):
        async def _transcribe_so_far(self):
            token = asr_qualitat.LOOKING.set(True)  # this task only (contextvars)
            try:
                return await super()._transcribe_so_far()
            finally:
                asr_qualitat.LOOKING.reset(token)

    Looks.__name__ = early.__name__
    return Looks


def asr_turn(cfg, info, on_asr=None):
    """True when a final or partial transcript should reach the turn: not one asr_qualitat calls noise (unless
    STT_REJECT=0). Final ones go to on_asr with the verdict."""
    from gencat.voz import asr_qualitat
    rec = asr_qualitat.record(info)
    if not rec["text"]:
        return False
    look = asr_qualitat.LOOKING.get()
    if rec["verdict"] == "soroll":
        logger.info(f"ASR {'look ' if look else ''}soroll ({rec['why']}): {rec['text']!r}")
    if on_asr and not look:
        try:
            on_asr(rec)
        except Exception:  # noqa: BLE001 - a broken listener must not lose the turn
            logger.exception("on_asr failed")
    return rec["verdict"] != "soroll" or not cfg.stt_reject


def make_remote_stt(cfg, more_coming=None, on_asr=None, prompt=None):
    """Whisper on another machine (eval/voz/asr_server.py on MN5, through the tunnel): the box has no usable GPU.
    on_asr(info) hears every final transcript's verdict (asr_turn); prompt() gives the agent's last sentence."""
    from pipecat.frames.frames import ErrorFrame, TranscriptionFrame
    from pipecat.services.stt_service import SegmentedSTTService
    from pipecat.utils.time import time_now_iso8601

    class RemoteWhisperSTTService(SegmentedSTTService):
        def __init__(self, **kw):
            from pipecat.services.settings import STTSettings
            super().__init__(ttfs_p99_latency=cfg.stt_ttfs,
                             settings=STTSettings(model="whisper-3370h-remote", language=cfg.stt_language or None), **kw)
            self._http = httpx.AsyncClient(timeout=httpx.Timeout(30, connect=5))

        @property
        def wants_wav_segments(self):
            return False

        @property
        def segment_sample_rate(self):
            return 16000

        def can_generate_metrics(self):
            return True

        async def run_stt(self, audio: bytes):
            from gencat.voz import asr_qualitat
            params = {"language": cfg.stt_language or "auto"}
            if asr_qualitat.LOOKING.get():
                params["mode"] = "look"
            elif prompt and cfg.stt_prompt_context and (last := prompt()):
                params["prompt"] = last[-400:]
            await self.start_processing_metrics()
            try:
                r = await self._http.post(f"{cfg.asr_url}/transcribe", params=params, content=audio)
                r.raise_for_status()
                info = r.json()
            except Exception as e:  # noqa: BLE001 - one lost turn, not a dead call
                logger.error(f"remote ASR failed: {e}")
                yield ErrorFrame(error=f"remote ASR failed: {e}")
                return
            finally:
                await self.stop_processing_metrics()
            if not asr_qualitat.LOOKING.get():
                listen(audio, info, self._user_id)
            if asr_turn(cfg, info, on_asr):
                yield TranscriptionFrame(info["text"].strip(), self._user_id, time_now_iso8601(), None)

    return with_early_words(RemoteWhisperSTTService, cfg, more_coming)()


def listen(pcm16k, info, who=""):
    """STT_DEBUG_DIR: every final segment as Whisper got it (a 16 kHz wav) and what it made of it, one JSON line in
    escolta.jsonl, to hear what the agent really heard (eval/voz/escolta.py prints them)."""
    folder = os.environ.get("STT_DEBUG_DIR")
    if not folder:
        return
    import json
    import wave
    try:
        out = Path(folder)
        out.mkdir(parents=True, exist_ok=True)
        name = time.strftime("%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}.wav"
        with wave.open(str(out / name), "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000), w.writeframes(pcm16k)
        keep = ("text", "verdict", "why", "avg_logprob", "no_speech_prob", "ms")
        line = {"hora": time.strftime("%H:%M:%S"), "wav": name, "s": round(len(pcm16k) / 32000, 2), "trucada": who,
                **{k: info.get(k) for k in keep}}
        with open(out / "escolta.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except Exception as e:  # noqa: BLE001 - debugging only
        logger.warning(f"STT_DEBUG_DIR: {e}")


class BeamWhisper:
    """A faster-whisper model whose transcribe() uses a fixed beam (Pipecat's service does not expose it). Without
    fallback, temperature 0 only; a barge-in look (look=True) is always greedy without fallback."""

    def __init__(self, model, beam, fallback=True):
        self.model, self.beam, self.fallback = model, beam, fallback

    def transcribe(self, audio, look=False, **kw):
        if look or not self.fallback:
            kw["temperature"] = 0.0
        return self.model.transcribe(audio, beam_size=1 if look else self.beam, **kw)

    def __getattr__(self, name):
        return getattr(self.model, name)


def make_stt(cfg, more_coming=None, on_asr=None, prompt=None):
    """Whisper, with one loaded model shared by every call (loading large-v3 takes seconds and 3 GB), beam 1 and
    up to STT_WORKERS transcriptions at once (each call's runs in its own thread). on_asr and prompt as in
    make_remote_stt."""
    from pipecat.services.settings import STTSettings
    from pipecat.services.stt_service import SegmentedSTTService

    class SharedWhisperSTTService(SegmentedSTTService):
        def __init__(self):
            language = cfg.stt_language or None
            super().__init__(ttfs_p99_latency=cfg.stt_ttfs,
                             settings=STTSettings(model=cfg.stt_model, language=language))
            key = (cfg.stt_model, cfg.stt_device, cfg.stt_compute, cfg.stt_beam, cfg.stt_workers, cfg.stt_fallback)
            if key not in _SHARED:
                from faster_whisper import WhisperModel

                model = WhisperModel(cfg.stt_model, device=cfg.stt_device, compute_type=cfg.stt_compute,
                                     num_workers=max(1, cfg.stt_workers))
                _SHARED[key] = BeamWhisper(model, cfg.stt_beam, cfg.stt_fallback)
            self._model = _SHARED[key]
            if language and language not in self._model.supported_languages:
                raise ValueError(f"Whisper model {cfg.stt_model!r} cannot transcribe {language!r}")

        @property
        def wants_wav_segments(self):
            return False

        @property
        def segment_sample_rate(self):
            return 16000

        def can_generate_metrics(self):
            return True

        async def run_stt(self, audio: bytes):
            """Pipecat's run_stt (its no-speech filter per segment), plus the verdict and the prompt."""
            import numpy as np
            from pipecat.frames.frames import TranscriptionFrame
            from pipecat.utils.time import time_now_iso8601

            from gencat.voz import asr_qualitat
            look = asr_qualitat.LOOKING.get()
            last = prompt() if prompt and cfg.stt_prompt_context and not look else None
            pcm = np.frombuffer(audio, dtype=np.int16).astype(np.float32) / 32768.0
            language = self._settings.language

            def transcribe():
                t0 = time.monotonic()
                segments, _ = self._model.transcribe(pcm, look=look, language=language,
                                                     initial_prompt=last[-400:] if last else None)
                kept = [s for s in segments if s.no_speech_prob < cfg.stt_no_speech]
                return {**asr_qualitat.features(kept, len(pcm) / 16000),
                        "ms": int(1000 * (time.monotonic() - t0))}

            await self.start_processing_metrics()
            try:
                info = await asyncio.to_thread(transcribe)
            finally:
                await self.stop_processing_metrics()
            if asr_turn(cfg, info, on_asr):
                yield TranscriptionFrame(info["text"], self._user_id, time_now_iso8601(), language)

    return with_early_words(SharedWhisperSTTService, cfg, more_coming)()


def tts_voice(cfg):
    """(voice, cache) shared by every call, built once. The cache starts warming the fixed lines in the background
    at once, so the server takes calls while it fills (a line not cached yet is synthesised when said)."""
    if "tts" in _SHARED:
        return _SHARED["tts"]
    from gencat.voz import frases
    from gencat.voz.tts import FallbackVoice, MunicipalPcmCache, PhraseCache, RemoteVoice

    def matxa():
        from gencat.voz.matxa import MatxaVoice
        return MatxaVoice(speaker=cfg.tts_speaker, use_cuda=cfg.tts_cuda)

    if cfg.tts_engine == "matxa":
        voice = matxa()
    elif cfg.tts_engine in ("omnivoice", "vermut"):
        if cfg.tts_url:
            vermut = cfg.tts_engine == "vermut"
            primary = RemoteVoice(cfg.tts_url, timeout=float(os.environ.get("TTS_REMOTE_TIMEOUT", "12" if vermut else "4")),
                                  expected_backend="vermut" if vermut else None)
        elif cfg.tts_engine == "vermut":
            raise ValueError("TTS_ENGINE=vermut needs TTS_URL pointing to the Vermut TTS server")
        else:  # on this machine's GPU (never on the box: it has no GPU to spare)
            from gencat.voz.omnivoice import OmniVoiceVoice
            primary = OmniVoiceVoice.from_env()
        backup = None
        if cfg.tts_fallback:
            try:
                backup = matxa()
            except Exception as e:  # noqa: BLE001 - no backup is not a reason to refuse calls
                logger.warning(f"no Matxa backup for {cfg.tts_engine}: {e}")
        voice = FallbackVoice(primary, backup,
                              municipal_cache=MunicipalPcmCache(primary) if cfg.tts_engine == "vermut" else None,
                              on_fallback=lambda e: logger.error(f"{cfg.tts_engine} failed, Matxa says it: {e}"))
    else:
        raise ValueError(f"TTS_ENGINE must be omnivoice, matxa or vermut, not {cfg.tts_engine!r}")
    cache = PhraseCache()
    cache.warm_in_background(voice, frases.spoken())
    _SHARED["tts"] = (voice, cache)
    logger.info(f"TTS: {cfg.tts_engine}{' at ' + cfg.tts_url if cfg.tts_url else ''}, warming "
                f"{len(frases.spoken())} fixed lines")
    return _SHARED["tts"]


def make_tts(cfg):
    from gencat.voz.tts import make_service
    voice, cache = tts_voice(cfg)
    return make_service(voice, cache=cache, model=cfg.tts_engine, stop_frame_timeout_s=cfg.tts_timeout)


TEXT_SESSIONS = {}  # sid -> (McpConnection, VoiceAgent, last use)


async def text_session(cfg, sid, reset=False):
    """A text chat's agent and MCP session, kept for 30 minutes of inactivity."""
    now = time.monotonic()
    for old in [k for k, (_, _, t) in TEXT_SESSIONS.items() if now - t > 1800 or (reset and k == sid)]:
        conn, agent, _ = TEXT_SESSIONS.pop(old)
        if conn is not None:
            await conn.close()
        await agent.client.aclose()
    if sid not in TEXT_SESSIONS:
        conn = procedure_connection(cfg, f"text-{sid}")
        client = httpx.AsyncClient(timeout=httpx.Timeout(60, connect=5))
        try:
            agent = await open_voice_agent(cfg, client, conn)
        except BaseException:
            if conn is not None:
                await conn.close()
            await client.aclose()
            raise
        TEXT_SESSIONS[sid] = (conn, agent, now)
    conn, agent, _ = TEXT_SESSIONS[sid]
    TEXT_SESSIONS[sid] = (conn, agent, now)
    return agent


def app(cfg: Config | None = None):
    import json
    import pathlib
    import re

    from fastapi import FastAPI, Request, WebSocket
    from gencat.voz import http_line
    from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
    cfg = cfg or Config()
    if cfg.repte == "012":
        prompts.agent_prompt(cfg.agent_prompt)  # a typo fails at start, not on the first call
    api = FastAPI()

    @api.on_event("startup")
    async def _warm_tts():  # the fixed lines are ready before the first call, not during it
        try:
            await asyncio.to_thread(tts_voice, cfg)
        except Exception as e:  # noqa: BLE001 - each call retries, and says why it cannot speak
            logger.error(f"TTS not ready at start: {e}")

    if cfg.repte == "4" or cfg.municipal_queries:
        cfg.published = dades.PublishedRates()

        async def refresh_rates():
            try:
                await asyncio.to_thread(cfg.published.refresh)
                return True
            except (httpx.HTTPError, OSError, TypeError, KeyError, ValueError):
                logger.warning("ARC index refresh failed; retrying in background")
                return False

        async def refresh_periodically(success):
            retry_s = 10
            while True:
                await asyncio.sleep(600 if success else retry_s)
                retry_s = 10 if success else min(60, retry_s * 2)
                success = await refresh_rates()

        @api.on_event("startup")
        async def start_rates():
            success = await refresh_rates()
            api.state.refresh_rates = asyncio.create_task(refresh_periodically(success))

        @api.get("/health/arc")
        async def health_arc():
            years = sorted({row["any"] for row in cfg.published.fresh_rows().values() if row})
            return JSONResponse({"years": years}, status_code=200 if years else 503)

        @api.on_event("shutdown")
        async def stop_rates():
            api.state.refresh_rates.cancel()
            await asyncio.gather(api.state.refresh_rates, return_exceptions=True)

    @api.get("/health")
    async def health():
        return PlainTextResponse("ok")

    @api.get("/health/tts")
    async def health_tts():
        voice, cache = _SHARED.get("tts", (None, None))
        if voice is None:
            return JSONResponse({"ready": False}, status_code=503)
        municipal_cache = getattr(voice, "municipal_cache", None)
        return JSONResponse({"engine": cfg.tts_engine, "url": cfg.tts_url or None, "sample_rate": voice.sample_rate,
                             "fixed_ready": cache.ready.is_set(), "fixed_sentences": len(cache), "hits": cache.hits,
                             "misses": cache.misses, "warm_s": cache.warm_s, "errors": cache.errors[:5],
                             "fallbacks": getattr(voice, "fallbacks", 0),
                             "municipal_cache": municipal_cache.stats() if municipal_cache is not None else None})

    @api.post("/twiml")
    async def twiml(request: Request):
        """What Twilio fetches when the number rings: open a Media Stream to /ws on PUBLIC_HOST."""
        host = os.environ.get("PUBLIC_HOST") or request.headers.get("host", "")
        return Response(f'<?xml version="1.0" encoding="UTF-8"?><Response><Connect><Stream url="wss://{host}/ws"/>'
                        f'</Connect><Pause length="40"/></Response>', media_type="application/xml")

    @api.get("/prova", response_class=HTMLResponse)
    async def prova():
        """Test page: a phone in the browser (same Twilio protocol on /ws) and a text chat. Tailnet only."""
        return (pathlib.Path(__file__).parent / "web" / "prova.html").read_text(encoding="utf-8")

    @api.get("/prova/events/{call_id}")
    async def prova_events(call_id: str):
        q = asyncio.Queue()
        SUBSCRIBERS.setdefault(call_id, []).append(q)

        async def stream():
            try:
                yield "retry: 2000\n\n"
                while True:
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=15)
                        yield f"data: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
            finally:
                SUBSCRIBERS.get(call_id, []).remove(q)

        return StreamingResponse(stream(), media_type="text/event-stream")

    @api.post("/prova/chat")
    async def prova_chat(body: dict):
        """One text turn with the same agent, tools and crisis rules as the phone (no audio, no keypad)."""
        sid = re.sub(r"[^A-Za-z0-9_-]", "", str(body.get("sid", "")))[:40] or "prova"
        text = str(body.get("text", ""))[:2000]
        chat = await text_session(cfg, sid, reset=bool(body.get("reset")))

        async def stream():
            q = asyncio.Queue()

            async def say(sentence):
                await q.put({"agent": sentence})

            async def work():
                try:
                    hit = crisi.detect(text)
                    if hit["categoria"]:
                        await say(crisi.answer(hit["categoria"]))
                        if cfg.repte == "012":
                            await chat.session.call_tool("derivar_a_huma", {"motiu": "crisi", "resum": text[:300]})
                        await q.put({"fi": f"crisi:{hit['categoria']}"})
                    elif text:
                        turn = await chat.turn(text, say)
                        await q.put({"torn": {k: v for k, v in turn.items() if k != "text"}})
                    else:
                        await say(chat.greeting)
                except Exception as e:  # noqa: BLE001
                    logger.exception("prova chat failed")
                    await q.put({"error": f"{type(e).__name__}: {e}"[:300]})
                await q.put(None)

            task = asyncio.create_task(work())
            while (ev := await q.get()) is not None:
                yield f"data: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n"
            await task

        return StreamingResponse(stream(), media_type="text/event-stream")

    web = pathlib.Path(__file__).parent / "web"
    static_types = {".js": "text/javascript", ".png": "image/png", ".jpg": "image/jpeg", ".svg": "image/svg+xml", ".css": "text/css"}

    def page(name):  # no caching: the demo pages change until the last minute
        html = (web / name).read_text(encoding="utf-8")
        html = html.replace('data-repte="012"', f'data-repte="{cfg.repte}"', 1)
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    @api.get("/telefon", response_class=HTMLResponse)
    async def telefon():
        """The call as the iPhone's Phone app (a PWA for the demo phone): same /ws as Twilio, with the keypad."""
        return page("telefon.html")

    @api.get("/telefon.webmanifest")
    async def telefon_manifest():
        return Response((web / "telefon.webmanifest").read_bytes(), media_type="application/manifest+json",
                        headers={"Cache-Control": "no-cache"})

    @api.post("/telefon/error/{stage}/{reason}", status_code=204)
    async def phone_error(stage: str, reason: str):
        # Uvicorn's access log records the failing browser stage even when /ws never opened.
        return Response(status_code=204)

    @api.get("/web/{name}")
    async def web_file(name: str):
        path = web / name
        kind = static_types.get(path.suffix)
        if not kind or not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", name) or not path.is_file():
            return PlainTextResponse("not found", status_code=404)
        return Response(path.read_bytes(), media_type=kind, headers={"Cache-Control": "no-cache"})

    consola.mount(api, page, default_detail=cfg.repte == "4")
    http_line.mount(api, lambda socket: run_call(socket, cfg))

    @api.websocket("/ws")
    async def ws(websocket: WebSocket):
        await websocket.accept()
        try:
            await run_call(websocket, cfg)
        except Exception as e:  # noqa: BLE001
            logger.exception(f"call failed: {e}")

    return api


def main(argv=None):
    import uvicorn
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args(argv)
    uvicorn.run(app(), host="127.0.0.1", port=args.port)  # localhost only; see the module docstring


if __name__ == "__main__":
    main()
