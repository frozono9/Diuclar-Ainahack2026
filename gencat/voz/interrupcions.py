"""Barge-in: the citizen cuts Digui off by saying INTERRUPT_MIN_WORDS words (2) over it. VAD alone never does: a
cough, an "mm" or line noise while Digui speaks is not a turn.

- Turn start (turn_strategies): with Digui quiet, VAD starts a turn at once, as before; while Digui speaks, only a
  transcript of at least `min_words` words does (Pipecat's MinWordsUserTurnStartStrategy), and that turn's
  interruption stops the TTS, drops the line's queued audio and sends Twilio's "clear" on /ws. A shorter final
  transcript over Digui ("Sí.", "Vale.") does not cut it but is answered once Digui stops; noise ("mm") is dropped.
- Words while the citizen is still speaking (early_words): the Whisper here is segmented, one transcript at the end
  of speech, too late to cut anything. While Digui speaks, the last seconds of speech are transcribed every `every_s`
  and sent as an interim transcript, so the cut lands within about every_s + one transcription of the second word.
- What was heard (Heard, heard_processor): the line's playback order, seen after the output transport, says which
  queued sentences of the answer the citizen heard (at least started) when the cut came; the rest leave the
  agent's history.

Pipecat is imported inside the functions, like the rest of gencat.voz.
"""
import asyncio
import difflib
import re
import time
import unicodedata

# what a short transcript over Digui is when it is only a sound, not an answer (repeated letters folded: "mmm" → "m")
NOISE = {"m", "mh", "mhm", "hm", "eh", "ehm", "em", "ah", "oh", "uh", "um", "uhm", "ehem", "ejem", "aham"}
OPEN_ENDINGS = {"a", "al", "als", "amb", "con", "de", "del", "dels", "el", "els", "en", "i", "la", "las",
                "les", "los", "o", "para", "per", "por", "que", "y"}


def only_noise(text):
    words = re.findall(r"\w+", text.lower())
    return all(re.sub(r"(.)\1+", r"\1", w) in NOISE for w in words)


def _words(text):
    folded = unicodedata.normalize("NFKD", (text or "").lower()).encode("ascii", "ignore").decode()
    return re.findall(r"\w+", folded)


def is_echo(text, said, *, expected=None):
    """The transcript is Digui's own voice coming back through the phone's microphone: two words or more, and at
    least 70 % of its letters in runs of 4 or more found in order in one line Digui has played. Letters, not words:
    Whisper mangles the echo («Generalitat de catalanès» for «Generalitat de Catalunya», live call 29/11, which cut
    the greeting). Live call 29/11 too: «Què necessites?» became a citizen turn. A lone word ("Sí.") is never an echo."""
    words = _words(text)
    if len(words) < 2:
        return False
    heard = " ".join(words)
    for line in said:
        playback = " ".join(_words(line))
        blocks = difflib.SequenceMatcher(None, heard, playback, autojunk=False).get_matching_blocks()
        if sum(b.size for b in blocks if b.size >= 4) >= 0.7 * len(heard):
            # A caller choosing from a spoken menu will naturally reuse most of its words.
            # Keep rejecting verbatim playback, including a whole numbered option.
            if expected and heard not in playback and expected(text):
                continue
            return True
    return False


def turn_strategies(min_words, on_short=None, settle_s=0.8, more_coming=None, said=None, *, complete_request=None,
                    expected=None):
    """The user aggregator's turn strategies for a call. Pipecat's default start strategies cut on VAD at min_words <= 1.
    `on_short(text, accio)` hears about short transcripts over Digui: "descartada" (noise), "ajornada" (held until
    Digui stops), "lliurada" (that turn started) and "eco" (Digui's own voice, `is_echo` against `said()`, dropped).
    `complete_request(text)` can close a turn on its first finalized transcript after VAD stop.

    The output transport sends BotStoppedSpeakingFrame after every sentence (each is its own TTS context). When
    `more_coming()` says more of the answer is on its way, Digui counts as quiet only `settle_s` later, so the gap
    before the next sentence does not let VAD or one word cut it; otherwise Digui is quiet at once."""
    from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, TranscriptionFrame,
                                       VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame)
    from pipecat.turns.user_start import MinWordsUserTurnStartStrategy, VADUserTurnStartStrategy
    from pipecat.turns.user_turn_strategies import UserTurnStrategies
    from pipecat.utils.text.word_count import count_spoken_words

    stop = None
    if min_words > 1 or complete_request is not None:
        from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
        from pipecat.turns.user_stop import TurnAnalyzerUserTurnStopStrategy

        class ConversationStop(TurnAnalyzerUserTurnStopStrategy):
            transcript = ""
            continuation = None

            async def _cancel_continuation(self):
                if self.continuation is not None:
                    await self.task_manager.cancel_task(self.continuation)
                    self.continuation = None

            async def cleanup(self):
                await self._cancel_continuation()
                await super().cleanup()

            async def _after_pause(self):
                await asyncio.sleep(0.45)
                self.continuation = None
                await super().report_user_turn_stopped()

            async def report_user_turn_stopped(self, **kwargs):
                # SmartTurn sometimes closes a question at a hesitation, e.g. «la recollida de…».
                words = _words(self.transcript)
                if self._vad_stopped and len(words) >= 2 and words[-1] in OPEN_ENDINGS:
                    if self.continuation is None:
                        self.continuation = self.task_manager.create_task(self._after_pause(), "digui-pause")
                    return
                await super().report_user_turn_stopped(**kwargs)

            async def _reset(self):
                await self._cancel_continuation()
                self.transcript = ""
                await super()._reset()

            async def process_frame(self, frame):
                if isinstance(frame, (VADUserStartedSpeakingFrame, TranscriptionFrame)):
                    await self._cancel_continuation()
                if isinstance(frame, TranscriptionFrame):
                    # Segmented Whisper emits separate final text for each stretch of speech,
                    # including a trailing "si us plau". Consider the whole current turn.
                    self.transcript = f"{self.transcript} {frame.text}".strip()
                    if frame.finalized and self._vad_stopped and complete_request and complete_request(self.transcript):
                        await self.report_user_turn_stopped()
                        return
                await super().process_frame(frame)

        stop = [ConversationStop(turn_analyzer=LocalSmartTurnAnalyzerV3())]
    if min_words <= 1:
        return UserTurnStrategies(stop=stop) if stop else None
    note = on_short or (lambda text, accio: None)
    more = more_coming or (lambda: False)
    played = said or (lambda: [])

    class Settled:
        """Mixin: `_digui` is True from BotStartedSpeaking until `settle_s` after BotStoppedSpeaking, when
        `_digui_quiet()` runs."""

        def _init_settled(self):
            self._digui, self._settle = False, None

        async def _digui_started(self):
            self._digui = True
            if self._settle:
                await self.cancel_task(self._settle)
                self._settle = None

        async def _digui_stopped(self):
            if not self._digui or self._settle is not None:
                return
            if more():  # a gap between sentences of an answer still being said
                self._settle = self.create_task(self._settle_after(), "digui-settle")
            else:
                self._digui = False
                await self._digui_quiet()

        async def _settle_after(self):
            await asyncio.sleep(settle_s)
            self._settle, self._digui = None, False
            await self._digui_quiet()

        async def _digui_quiet(self):
            pass

        async def cleanup(self):
            if self._settle:
                await self.cancel_task(self._settle)
                self._settle = None
            await super().cleanup()

    class QuietVADUserTurnStartStrategy(Settled, VADUserTurnStartStrategy):
        """VAD starts a turn only while Digui is quiet; over Digui the words decide. Speech that began over Digui
        and is still going when Digui settles starts the turn then."""

        def __init__(self, **kw):
            super().__init__(**kw)
            self._init_settled()
            self._vad = False

        async def process_frame(self, frame):
            if isinstance(frame, BotStartedSpeakingFrame):
                await self._digui_started()
            elif isinstance(frame, BotStoppedSpeakingFrame):
                await self._digui_stopped()
            elif isinstance(frame, VADUserStartedSpeakingFrame):
                self._vad = True
                if not self._digui:
                    await self.report_user_turn_started()
            elif isinstance(frame, VADUserStoppedSpeakingFrame):
                self._vad = False

        async def _digui_quiet(self):
            if self._vad:
                await self.report_user_turn_started()

    class ShortAnswersMinWordsStrategy(Settled, MinWordsUserTurnStartStrategy):
        """MinWords (1 word with Digui quiet, min_words over it), keeping a short final answer over Digui for when
        it settles instead of dropping it."""

        def __init__(self, **kw):
            super().__init__(**kw)
            self._init_settled()
            self._held, self._vad = [], False

        async def process_frame(self, frame):
            if isinstance(frame, VADUserStartedSpeakingFrame):
                self._vad = True
            elif isinstance(frame, VADUserStoppedSpeakingFrame):
                self._vad = False
            await super().process_frame(frame)

        async def handle_user_turn_started(self):
            await super().handle_user_turn_started()
            held, self._held = self._held, []
            if held:  # the held answer opens this turn, whoever started it
                note(" ".join(f.text for f in held), "lliurada")
                for f in held:  # queued behind this turn's start; uninterruptible, so its interruption keeps them
                    f.interruptible = False
                    f.finalized = f.finalized and not self._vad  # the citizen goes on: more transcript to come
                    await self.push_frame(f)

        async def _handle_bot_started_speaking(self, frame):
            await self._digui_started()
            self._bot_speaking = True

        async def _handle_bot_stopped_speaking(self, frame):
            await self._digui_stopped()  # _bot_speaking stays True until Digui is quiet

        async def _digui_quiet(self):
            self._bot_speaking = False
            # not while the call is still answering (the filler during a tool call): a turn now would restart
            # it; the answer stays held for the next time Digui is quiet, or for the next turn
            if self._held and not more():
                await self.report_user_turn_started()

        async def _handle_transcription(self, frame):
            if self._bot_speaking and only_noise(frame.text):
                await self.trigger_reset_aggregation()
                if isinstance(frame, TranscriptionFrame):
                    note(frame.text, "descartada")
                return
            if self._bot_speaking and is_echo(frame.text, played(), expected=expected):  # interim or final
                await self.trigger_reset_aggregation()
                if isinstance(frame, TranscriptionFrame):
                    note(frame.text, "eco")
                return
            if (self._bot_speaking and isinstance(frame, TranscriptionFrame)
                    and count_spoken_words(frame.text) < self._min_words):
                await self.trigger_reset_aggregation()
                self._held.append(frame)
                note(frame.text, "ajornada")
                return
            await super()._handle_transcription(frame)

    # ShortAnswers first: it must see a VAD start before QuietVAD starts the turn on it
    return UserTurnStrategies(start=[ShortAnswersMinWordsStrategy(min_words=min_words, use_interim=True),
                                     QuietVADUserTurnStartStrategy()], stop=stop)


def early_words(base, every_s=0.3, first_s=0.5, window_s=5.0, max_s=8.0, look_timeout_s=2.0, settle_s=0.8,
                more_coming=None):
    """`base` (a SegmentedSTTService) that, while Digui speaks over the citizen, transcribes the last `window_s` of
    the citizen's speech every `every_s` (the first look `first_s` after VAD start) and pushes it as an
    InterimTranscriptionFrame. A look gets `look_timeout_s` (the final transcript keeps its own timeout); after a
    slow look the next waits a whole `every_s`. Looks stop at the end of speech (the final transcript follows as
    always), when the turn starts, Digui stops (`settle_s` later if `more_coming()`: a gap between sentences),
    `max_s` into the speech, or the call ends."""
    from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, InterimTranscriptionFrame,
                                       InterruptionFrame, TranscriptionFrame, UserStartedSpeakingFrame,
                                       VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame)
    from pipecat.utils.time import time_now_iso8601

    max_looks = int(max_s / every_s) + 1

    class EarlyWords(base):
        def __init__(self, *args, **kw):
            super().__init__(*args, **kw)
            self._bot_speaking = self._citizen_speaking = self._ended = False
            self._early = self._quiet = None

        async def process_frame(self, frame, direction):
            await super().process_frame(frame, direction)
            if isinstance(frame, BotStartedSpeakingFrame):
                self._bot_speaking = True
                await self._drop_quiet()
                await self._look(restart=False)
            elif isinstance(frame, BotStoppedSpeakingFrame):
                if more_coming and more_coming():
                    if self._quiet is None:
                        self._quiet = self.create_task(self._quiet_after(), "early-words-settle")
                else:
                    self._bot_speaking = False
            elif isinstance(frame, VADUserStartedSpeakingFrame):
                self._citizen_speaking = True
                await self._look(restart=True)  # a new stretch of speech: its own looks, from its start
            elif isinstance(frame, VADUserStoppedSpeakingFrame):
                self._citizen_speaking = False
            elif isinstance(frame, (UserStartedSpeakingFrame, InterruptionFrame)):
                self._citizen_speaking = False  # the turn started: its words come at the end of speech

        async def stop(self, frame):
            await self._end()
            await super().stop(frame)

        async def cancel(self, frame):
            await self._end()
            await super().cancel(frame)

        async def cleanup(self):
            await self._end()
            await super().cleanup()

        async def _quiet_after(self):
            await asyncio.sleep(settle_s)
            self._quiet, self._bot_speaking = None, False

        async def _drop_quiet(self):
            task, self._quiet = self._quiet, None
            if task and not task.done():
                await self.cancel_task(task)

        async def _end(self):
            self._ended, self._bot_speaking, self._citizen_speaking = True, False, False
            await self._drop_quiet()
            task, self._early = self._early, None
            if task and not task.done():
                await self.cancel_task(task)

        async def _look(self, restart):
            if self._ended or not (self._bot_speaking and self._citizen_speaking):
                return
            if self._early and not self._early.done():
                if not restart:
                    return
                await self.cancel_task(self._early)
            self._early = self.create_task(self._early_words(self._segment_count), "early-words")

        def _live(self, segment, since, looks):
            return (not self._ended and self._bot_speaking and self._citizen_speaking
                    and self._segment_count == segment and looks < max_looks and time.monotonic() - since < max_s)

        async def _early_words(self, segment):
            since, looks = time.monotonic(), 0
            await asyncio.sleep(first_s)
            while self._live(segment, since, looks):
                t0, looks = time.monotonic(), looks + 1
                try:
                    text = await asyncio.wait_for(self._transcribe_so_far(), look_timeout_s)
                except asyncio.TimeoutError:
                    text = ""
                if text and self._live(segment, since, looks - 1):
                    await self.push_frame(InterimTranscriptionFrame(text, self._user_id, time_now_iso8601(),
                                                                    self._settings.language))
                spent = time.monotonic() - t0
                await asyncio.sleep(every_s - spent if spent < every_s else every_s)  # never back to back

        async def _transcribe_so_far(self):
            from pipecat.audio.utils import pcm_to_wav
            # the open segment's last window_s, as _handle_user_stopped_speaking would cut it (pipecat 1.17's buffer)
            pcm = bytes(self._speech_buffer._buffer)[-int(self.sample_rate * window_s) * 2:] + self._trailing_silence()
            pcm = await self._segment_resampler.resample(pcm, self.sample_rate, self.segment_sample_rate)
            audio = pcm_to_wav(pcm, self.segment_sample_rate) if self.wants_wav_segments else pcm
            text = ""
            try:
                async for frame in self.run_stt(audio):
                    if isinstance(frame, TranscriptionFrame):
                        text += f" {frame.text}"
            except Exception:  # noqa: BLE001 - a lost look only delays the cut; the final transcript still comes
                return ""
            return text.strip()

    EarlyWords.__name__ = f"EarlyWords{base.__name__}"
    return EarlyWords


class Heard:
    """What Digui queued for the line, in order, and how far the line has played it: "cua" (queued), "sona" (its
    audio started) or "dit" (all played). The line plays in order, so position is enough to follow it. The current
    answer's lines stay until the next answer queues its first, so a cut can count everything heard of it."""

    def __init__(self, on_audio_start=None):
        # {"text", "agent" (a sentence of the agent's answer), "torn" (answer number), "teclat" (keypad invite),
        #  "estat"}
        self.line = []
        self.on_audio_start = on_audio_start

    def queued(self, text, agent, torn, teclat=False):
        self.line = [e for e in self.line if e["torn"] == torn or e["estat"] != "dit"]
        self.line.append({"text": text, "agent": agent, "torn": torn, "teclat": teclat, "estat": "cua"})

    def started(self, audible=True):
        for e in self.line:
            if e["estat"] == "cua":
                e["estat"] = "sona"
                if audible and self.on_audio_start:
                    self.on_audio_start({"turn": e["torn"], "text": e["text"], "answer": e["agent"]})
                return

    def finished(self, audible=True):
        for e in self.line:
            if e["estat"] == "sona":
                e["estat"] = "dit"
                e["audible"] = audible
                return

    def said(self, last=2):
        """The last lines the line has started playing: an echo is of what is sounding or just sounded. Not more,
        or a citizen picking an option Digui listed a moment ago ("El títol de família nombrosa") would be dropped."""
        return [e["text"] for e in self.line if e["estat"] != "cua"][-last:]

    def cut(self):
        """An interruption: what was still queued is dropped. Returns (heard, unheard) as they were; the heard stay,
        all done: the sentence cut short gets no TTSStoppedFrame, and must not take the next answer's."""
        heard = [dict(e) for e in self.line if e["estat"] != "cua"]
        unheard = [e for e in self.line if e["estat"] == "cua"]
        self.line = [{**e, "estat": "dit"} for e in heard]
        return heard, unheard


def heard_processor(heard):
    """Goes after transport.output(): frames come out of it as the line plays them. A sentence has started when
    its first audio has played (its TTSStartedFrame comes out before, while it may still be synthesised)."""
    from pipecat.frames.frames import InterruptionFrame, OutputAudioRawFrame, TTSStartedFrame, TTSStoppedFrame
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    class HeardProcessor(FrameProcessor):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.opened = False  # a sentence's TTSStartedFrame came out, its audio not yet

        async def process_frame(self, frame, direction):
            await super().process_frame(frame, direction)
            if isinstance(frame, InterruptionFrame):
                self.opened = False  # the sentence that was opening is dropped with the rest
            elif direction == FrameDirection.DOWNSTREAM:
                if isinstance(frame, TTSStartedFrame):
                    self.opened = True
                elif isinstance(frame, OutputAudioRawFrame) and self.opened:
                    self.opened = False
                    heard.started()
                elif isinstance(frame, TTSStoppedFrame):
                    audible = not self.opened
                    if self.opened:  # no audio at all: keep the positions in step
                        self.opened = False
                        heard.started(audible=False)
                    heard.finished(audible)
            await self.push_frame(frame, direction)

    return HeardProcessor(name="heard")
