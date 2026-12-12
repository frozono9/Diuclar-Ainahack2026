"""Barge-in: the citizen cuts Digui off with INTERRUPT_MIN_WORDS (2) words over it; VAD alone (a cough, "mm") never
does. The cut clears the line (Twilio "clear" on /ws) and history keeps only what the citizen heard."""
import asyncio
import json
import pathlib
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from gencat.voz import consola, interrupcions
from gencat.voz.agent import FILLER, VoiceAgent
from tests.test_voz_agent import TOOLS, FakeLLM, FakeSession, sse


class FakeSocket:
    """The /ws websocket as the output transport sees it."""

    def __init__(self):
        from starlette.websockets import WebSocketState
        self.client_state = self.application_state = WebSocketState.CONNECTED
        self.sent = []

    async def send_text(self, data):
        self.sent.append(json.loads(data))

    async def send_bytes(self, data):
        self.sent.append(data)

    async def close(self, *args, **kw):
        from starlette.websockets import WebSocketState
        self.client_state = self.application_state = WebSocketState.DISCONNECTED


def line_events(frames, on_short=None):
    """Run the user aggregator (with the call's turn strategies) into the Twilio output: what /ws receives."""
    from pipecat.pipeline.pipeline import Pipeline
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregator, LLMUserAggregatorParams
    from pipecat.serializers.twilio import TwilioFrameSerializer
    from pipecat.tests.utils import run_test
    from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams, FastAPIWebsocketTransport
    from gencat.voz.interrupcions import turn_strategies

    ws = FakeSocket()
    transport = FastAPIWebsocketTransport(websocket=ws, params=FastAPIWebsocketParams(
        audio_out_enabled=True, add_wav_header=False, serializer=TwilioFrameSerializer(
        stream_sid="MZ1", params=TwilioFrameSerializer.InputParams(auto_hang_up=False))))
    user = LLMUserAggregator(LLMContext(), params=LLMUserAggregatorParams(user_turn_strategies=turn_strategies(2, on_short=on_short, settle_s=0.1)))
    down, _ = asyncio.run(run_test(Pipeline([user, transport.output()]), frames_to_send=frames))
    return [m.get("event") for m in ws.sent if isinstance(m, dict)], down


class CutTests(unittest.TestCase):
    def test_multiple_fillers_never_interrupt(self):
        from pipecat.frames.frames import InterimTranscriptionFrame, TranscriptionFrame
        for kind in (InterimTranscriptionFrame, TranscriptionFrame):
            with self.subTest(kind=kind):
                events, _ = line_events(self.frames(kind("Mmm, eh.", "", "now")))
                self.assertNotIn("clear", events)

    def frames(self, *rest):
        from pipecat.frames.frames import BotStartedSpeakingFrame, VADUserStartedSpeakingFrame
        from pipecat.tests.utils import SleepFrame
        return [BotStartedSpeakingFrame(), SleepFrame(0.05), VADUserStartedSpeakingFrame(), SleepFrame(0.05),
                *rest, SleepFrame(0.1)]

    def test_vad_and_one_word_over_digui_do_not_cut(self):
        from pipecat.frames.frames import InterimTranscriptionFrame, InterruptionFrame
        events, down = line_events(self.frames(InterimTranscriptionFrame("Mm.", "", "now")))
        self.assertNotIn("clear", events)
        self.assertFalse(any(isinstance(f, InterruptionFrame) for f in down))

    def test_two_words_over_digui_cut_and_clear_the_line(self):
        from pipecat.frames.frames import InterimTranscriptionFrame, InterruptionFrame
        events, down = line_events(self.frames(InterimTranscriptionFrame("Espera, un", "", "now")))
        self.assertIn("clear", events)
        self.assertTrue(any(isinstance(f, InterruptionFrame) for f in down))

    def test_with_digui_quiet_speech_starts_a_turn_at_once(self):
        from pipecat.frames.frames import UserStartedSpeakingFrame, VADUserStartedSpeakingFrame
        from pipecat.tests.utils import SleepFrame
        _, down = line_events([VADUserStartedSpeakingFrame(), SleepFrame(0.1)])
        self.assertTrue(any(isinstance(f, UserStartedSpeakingFrame) for f in down))


class EarlyWordsTests(unittest.TestCase):
    """The segmented Whisper only transcribes at the end of speech: over Digui it also transcribes as it goes."""

    def run_stt(self, bot_speaking):
        from pipecat.frames.frames import (BotStartedSpeakingFrame, InputAudioRawFrame, InterimTranscriptionFrame,
                                           TranscriptionFrame, VADUserStartedSpeakingFrame)
        from pipecat.services.settings import STTSettings
        from pipecat.services.stt_service import SegmentedSTTService
        from pipecat.tests.utils import SleepFrame
        from gencat.voz.interrupcions import early_words
        heard = []

        class Fake(SegmentedSTTService):
            def __init__(self, **kw):
                super().__init__(settings=STTSettings(model="fake", language="ca"), **kw)

            async def run_stt(self, audio):
                heard.append(len(audio))
                yield TranscriptionFrame("Espera un moment", "", "now")

        from pipecat.tests.utils import run_test
        stt = early_words(Fake, every_s=0.05, first_s=0.05)(sample_rate=8000)
        chunk = InputAudioRawFrame(audio=b"\x00\x10" * 160, sample_rate=8000, num_channels=1)
        frames = ([BotStartedSpeakingFrame()] if bot_speaking else []) + [VADUserStartedSpeakingFrame()]
        for _ in range(20):
            frames += [InputAudioRawFrame(audio=chunk.audio, sample_rate=8000, num_channels=1), SleepFrame(0.02)]
        down, _ = asyncio.run(run_test(stt, frames_to_send=frames))
        return [f.text for f in down if isinstance(f, InterimTranscriptionFrame)], heard

    def test_over_digui_words_arrive_while_the_citizen_speaks(self):
        interims, heard = self.run_stt(bot_speaking=True)
        self.assertTrue(interims)
        self.assertEqual(interims[0], "Espera un moment")
        self.assertLess(heard[0], heard[-1])  # each look covers more of the speech so far

    def test_with_digui_quiet_nothing_extra_is_transcribed(self):
        interims, heard = self.run_stt(bot_speaking=False)
        self.assertEqual((interims, heard), ([], []))


class HeardTests(unittest.TestCase):
    def test_only_played_audio_publishes_sentence_start(self):
        played = []
        heard = interrupcions.Heard(on_audio_start=played.append)
        heard.queued("Un moment.", False, 2)
        heard.started(audible=False)
        heard.finished()
        heard.queued("La xifra.", True, 2)
        heard.started()
        self.assertEqual(played, [{"turn": 2, "text": "La xifra.", "answer": True}])

    """History keeps what the citizen heard: the sentence playing at the cut, not the ones still queued."""

    def call(self, replies, cut_after_started, *, slow=False):
        import gencat.voz.pipeline as p

        async def go():
            llm, session = FakeLLM(replies), SlowSession({}) if slow else FakeSession({})
            async with httpx.AsyncClient(transport=httpx.MockTransport(llm)) as client:
                proc = p.make_call_processor(p.Config(), "test-cut")
                proc.agent = VoiceAgent(client, "http://llm/v1", "m", session, SimpleNamespace(tools=TOOLS))
                said = []

                async def push_frame(frame, direction=None):
                    said.append(getattr(frame, "text", None))

                proc.push_frame = push_frame
                proc.create_task = lambda coro, name=None: asyncio.ensure_future(coro)
                await proc.citizen_turn("Quins papers necessito?")  # the whole answer is queued for the line
                proc.bot_speaking = True  # BotStartedSpeakingFrame
                for _ in range(cut_after_started):  # what the line has started to play (seen after the output)
                    proc.heard.started()
                proc.cut_in()  # what an InterruptionFrame reaching the call does
                return proc, said
        return asyncio.run(go())

    def test_the_unsaid_rest_of_the_answer_is_not_in_history(self):
        answer = "Necessites el llibre de família. També un certificat d'empadronament. I una foto."
        proc, said = self.call([sse(answer)], cut_after_started=1)
        self.assertEqual(len([s for s in said if s]), 3)  # all three were queued
        last = proc.agent.messages[-1]
        self.assertEqual((last["role"], last["content"]), ("assistant", "Necessites el llibre de família."))
        self.assertEqual(proc.agent.log[-1]["text"], "Necessites el llibre de família.")
        cut = next(e["interrupcio"] for e in proc.events if "interrupcio" in e)
        self.assertEqual(cut["dites"], 1)
        self.assertEqual(len(cut["no_dites"]), 2)
        self.assertEqual([a["tipus"] for a in consola.alerts(consola.mask({"interrupcio": cut}))], ["interrupcio"])

    def test_after_the_cut_digui_says_nothing_more_of_that_answer(self):
        async def go():
            import gencat.voz.pipeline as p
            said = []
            llm, session = FakeLLM([sse("Primera frase. Segona frase. Tercera frase.")]), FakeSession({})
            async with httpx.AsyncClient(transport=httpx.MockTransport(llm)) as client:
                proc = p.make_call_processor(p.Config(), "test-cut-2")
                proc.agent = VoiceAgent(client, "http://llm/v1", "m", session, SimpleNamespace(tools=TOOLS))

                async def push_frame(frame, direction=None):
                    said.append(frame.text)
                    if len(said) == 1:  # the citizen cuts in while the first sentence plays
                        proc.bot_speaking = True
                        proc.heard.started()
                        proc.cut_in()
                proc.push_frame = push_frame
                await proc.citizen_turn("Una pregunta")
                return proc, said
        proc, said = asyncio.run(go())
        self.assertEqual(said, ["Primera frase."])
        self.assertEqual(proc.agent.messages[-1]["content"], "Primera frase.")

    def test_a_cut_with_nothing_heard_leaves_no_empty_answer(self):
        proc, said = self.call([sse(None, [("buscar_tramit", {"q": "x"})]), sse("Ho he trobat. Et dic com.")],
                               cut_after_started=1, slow=True)  # only the filler had started
        self.assertIn(FILLER["ca"], said)
        roles = [m["role"] for m in proc.agent.messages]
        self.assertEqual(roles[-2:], ["assistant", "tool"])  # the tool still ran; no answer the citizen never heard



def fake_stt(looks, text="Espera un moment", delay=0.0):
    """A SegmentedSTTService that records each look (audio bytes, segment) and answers `text`."""
    from pipecat.frames.frames import TranscriptionFrame
    from pipecat.services.settings import STTSettings
    from pipecat.services.stt_service import SegmentedSTTService

    class Fake(SegmentedSTTService):
        def __init__(self, **kw):
            super().__init__(settings=STTSettings(model="fake", language="ca"), **kw)

        async def run_stt(self, audio):
            looks.append((len(audio), self._segment_count))
            if delay:
                await asyncio.sleep(delay)
            yield TranscriptionFrame(text, "", "now")
    return Fake


def speech(n, frames=None):
    from pipecat.frames.frames import InputAudioRawFrame
    from pipecat.tests.utils import SleepFrame
    frames = frames if frames is not None else []
    for _ in range(n):
        frames += [InputAudioRawFrame(audio=b"\x00\x10" * 160, sample_rate=8000, num_channels=1), SleepFrame(0.02)]
    return frames


class EarlyWordsLimitsTests(unittest.TestCase):
    def test_the_looks_end_with_the_call(self):
        """As run_call does: a worker and a runner cancelled while the citizen still 'speaks' over Digui."""
        from pipecat.frames.frames import BotStartedSpeakingFrame, VADUserStartedSpeakingFrame
        from pipecat.pipeline.pipeline import Pipeline
        from pipecat.pipeline.worker import PipelineParams, PipelineWorker
        from pipecat.workers.runner import WorkerRunner
        from gencat.voz.interrupcions import early_words
        looks = []

        async def go():
            stt = early_words(fake_stt(looks, "Mm."), every_s=0.05, first_s=0.05)(sample_rate=8000)
            worker = PipelineWorker(Pipeline([stt]), params=PipelineParams(audio_in_sample_rate=8000))
            runner = WorkerRunner(handle_sigint=False)
            await runner.add_workers(worker)
            run = asyncio.create_task(runner.run())
            await asyncio.sleep(0.2)
            await worker.queue_frames([BotStartedSpeakingFrame(), VADUserStartedSpeakingFrame()] + speech(5, []))
            await asyncio.sleep(0.4)
            during = len(looks)
            await runner.cancel()
            await asyncio.wait_for(run, 5)
            ended = len(looks)
            await asyncio.sleep(0.3)
            return during, ended, len(looks), stt._early
        during, ended, later, task = asyncio.run(go())
        self.assertGreater(during, 0)
        self.assertEqual(later, ended)  # no look after the call ended
        self.assertTrue(task is None or task.done())

    def test_looks_are_bounded_in_audio_time_and_wait(self):
        from pipecat.frames.frames import BotStartedSpeakingFrame, InterimTranscriptionFrame, VADUserStartedSpeakingFrame
        from pipecat.tests.utils import run_test
        from gencat.voz.interrupcions import early_words
        looks = []
        stt = early_words(fake_stt(looks, delay=0.5), every_s=0.05, first_s=0.05, window_s=0.1, max_s=0.6,
                          look_timeout_s=0.1)(sample_rate=8000)
        down, _ = asyncio.run(run_test(stt, frames_to_send=speech(50, [BotStartedSpeakingFrame(),
                                                                       VADUserStartedSpeakingFrame()])))
        self.assertTrue(looks)
        self.assertLessEqual(len(looks), 6)  # stopped at max_s, each slow look given up after look_timeout_s
        self.assertTrue(all(n <= 1600 + 8000 + 44 for n, _ in looks))  # last window_s, trailing silence, WAV header
        self.assertFalse(any(isinstance(f, InterimTranscriptionFrame) for f in down))  # timed-out looks say nothing

    def test_a_new_segment_gets_its_own_looks(self):
        from pipecat.frames.frames import (BotStartedSpeakingFrame, VADUserStartedSpeakingFrame,
                                           VADUserStoppedSpeakingFrame)
        from pipecat.tests.utils import SleepFrame, run_test
        from gencat.voz.interrupcions import early_words
        looks = []
        stt = early_words(fake_stt(looks, delay=0.08), every_s=0.05, first_s=0.05)(sample_rate=8000)
        frames = speech(5, [BotStartedSpeakingFrame(), VADUserStartedSpeakingFrame()])
        frames += [VADUserStoppedSpeakingFrame(), SleepFrame(0.05), VADUserStartedSpeakingFrame()]
        asyncio.run(run_test(stt, frames_to_send=speech(10, frames)))
        segments = {seg for _, seg in looks}
        self.assertIn(2, segments)  # the second stretch of speech was looked at too


class ShortAnswerTests(unittest.TestCase):
    """A short answer over Digui ("Sí.") does not cut it, but it is answered once Digui stops; "mm" is not."""

    def run_line(self, text):
        from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, TranscriptionFrame,
                                           VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame)
        from pipecat.tests.utils import SleepFrame
        notes = []
        frames = [BotStartedSpeakingFrame(), SleepFrame(0.05), VADUserStartedSpeakingFrame(), SleepFrame(0.05),
                  VADUserStoppedSpeakingFrame(), TranscriptionFrame(text, "", "now", finalized=True), SleepFrame(0.1),
                  BotStoppedSpeakingFrame(), SleepFrame(0.4)]
        events, down = line_events(frames, on_short=lambda t, a: notes.append((t, a)))
        kinds = [type(f).__name__ for f in down]
        started = kinds.index("UserStartedSpeakingFrame") if "UserStartedSpeakingFrame" in kinds else None
        return events, kinds, started, notes

    def test_a_short_answer_waits_for_digui_to_stop(self):
        events, kinds, started, notes = self.run_line("Sí.")
        self.assertIsNotNone(started)  # the citizen's turn came, and only once Digui had stopped: nothing was cut
        self.assertLess(kinds.index("BotStoppedSpeakingFrame"), kinds.index("InterruptionFrame"))
        self.assertEqual([a for _, a in notes], ["ajornada", "lliurada"])

    def test_noise_over_digui_is_dropped(self):
        events, kinds, started, notes = self.run_line("Mm.")
        self.assertNotIn("clear", events)
        self.assertIsNone(started)
        self.assertEqual(notes, [("Mm.", "descartada")])


class TurnEndTests(unittest.TestCase):
    """Through Pipecat's real turn controller, with the SmartTurn prediction controlled by the test."""

    def test_unfinished_question_still_reaches_the_agent_after_a_short_pause(self):
        from pipecat.frames.frames import TranscriptionFrame, VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame
        from pipecat.tests.utils import SleepFrame
        frames = [VADUserStartedSpeakingFrame(), *speech(4, []), VADUserStoppedSpeakingFrame(stop_secs=0.2),
                  TranscriptionFrame("Vull saber el percentatge de...", "", "now", finalized=True), SleepFrame(0.9)]
        clock = self.run_aggregator(frames, more_coming=lambda: False, stt=False)
        self.assertGreaterEqual(clock.times["LLMContextFrame"] - clock.times["VADUserStoppedSpeakingFrame"], 0.4)
        self.assertLess(clock.times["LLMContextFrame"], clock.times["EndFrame"])

    def test_pause_after_preposition_does_not_split_the_query(self):
        from pipecat.frames.frames import TranscriptionFrame, VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame
        from pipecat.tests.utils import SleepFrame
        frames = []
        for text in ("Vull saber el percentatge de...", "Barcelona el 2024."):
            frames.extend([VADUserStartedSpeakingFrame(), *speech(4, []), VADUserStoppedSpeakingFrame(stop_secs=0.2),
                           TranscriptionFrame(text, "", "now", finalized=True), SleepFrame(0.25)])
        clock = self.run_aggregator(frames, more_coming=lambda: False, stt=False)
        self.assertEqual([m['content'] for m in clock.context if m['role'] == 'user'],
                         ["Vull saber el percentatge de... Barcelona el 2024."])
        self.assertLess(clock.times["LLMContextFrame"], clock.times["EndFrame"])

    def run_aggregator(self, frames, more_coming, stt=True, *, complete=True, text="Sí, és clar.", messaging=False):
        from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState
        from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
        from pipecat.frames.frames import LLMContextFrame
        from pipecat.pipeline.pipeline import Pipeline
        from pipecat.processors.aggregators.llm_context import LLMContext
        from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregator, LLMUserAggregatorParams
        from pipecat.processors.frame_processor import FrameProcessor
        from pipecat.tests.utils import run_test
        from gencat.voz.interrupcions import turn_strategies
        from gencat.voz.missatges import complete_message_request
        import time as _time

        class Clock(FrameProcessor):
            """Times what reaches it: the turn's LLMContextFrame, and the marks the test sends."""

            def __init__(self):
                super().__init__(name="clock")
                self.times = {}

            async def process_frame(self, frame, direction):
                await super().process_frame(frame, direction)
                name = getattr(frame, "name_mark", None) or type(frame).__name__
                self.times.setdefault(name, _time.monotonic())
                if isinstance(frame, LLMContextFrame):
                    self.context = frame.context.get_messages()
                await self.push_frame(frame, direction)

        strategies = turn_strategies(2, more_coming=more_coming,
                                     complete_request=complete_message_request if messaging else None)
        user = LLMUserAggregator(LLMContext(), params=LLMUserAggregatorParams(user_turn_strategies=strategies,
                                                                             user_turn_stop_timeout=5.0))
        clock = Clock()
        looks = []
        stages = ([early_stt(looks, text)] if stt else []) + [user, clock]
        model = (patch.object(LocalSmartTurnAnalyzerV3, "analyze_end_of_turn",
                              return_value=(EndOfTurnState.COMPLETE, None)) if complete else
                 patch.object(LocalSmartTurnAnalyzerV3, "_predict_endpoint",
                              return_value={"prediction": 0, "probability": 0.0}))
        with model:
            asyncio.run(run_test(Pipeline(stages), frames_to_send=frames))
        return clock

    def test_complete_message_request_closes_while_smart_turn_is_incomplete(self):
        from pipecat.frames.frames import VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame
        from pipecat.tests.utils import SleepFrame
        text = "Enviem els resultats i l’enllaç oficial per missatge. Si us plau."
        frames = [VADUserStartedSpeakingFrame(), *speech(10, []), VADUserStoppedSpeakingFrame(stop_secs=0.2),
                  SleepFrame(0.6)]
        clock = self.run_aggregator(frames, more_coming=lambda: False, complete=False, text=text, messaging=True)
        self.assertIn("LLMContextFrame", clock.times)
        self.assertLess(clock.times["LLMContextFrame"], clock.times["EndFrame"])
        self.assertEqual(clock.context[-1], {"role": "user", "content": text})

    def test_message_request_across_two_asr_segments_closes_after_last_segment(self):
        from pipecat.frames.frames import (TranscriptionFrame, VADUserStartedSpeakingFrame,
                                           VADUserStoppedSpeakingFrame)
        from pipecat.tests.utils import SleepFrame
        frames = [VADUserStartedSpeakingFrame(), *speech(4, []), VADUserStoppedSpeakingFrame(stop_secs=0.2),
                  TranscriptionFrame("Enviem els resultats i l’enllaç oficial per missatge.", "", "now"),
                  VADUserStartedSpeakingFrame(), *speech(4, []), VADUserStoppedSpeakingFrame(stop_secs=0.2),
                  TranscriptionFrame("Si us plau.", "", "now", finalized=True), SleepFrame(0.2)]
        clock = self.run_aggregator(frames, more_coming=lambda: False, stt=False, complete=False, messaging=True)
        self.assertIn("LLMContextFrame", clock.times)
        self.assertLess(clock.times["LLMContextFrame"], clock.times["EndFrame"])

    def test_smart_turn_keeps_control_of_other_pauses(self):
        from pipecat.frames.frames import (InterimTranscriptionFrame, TranscriptionFrame,
                                           VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame)
        from pipecat.tests.utils import SleepFrame
        request = "Envia'm l'enllaç oficial."

        def final(text):
            return TranscriptionFrame(text, "", "now", finalized=True)

        for label, following in (
            ("incomplete request", [final("Envia'm.")]),
            ("DNI", [final("El meu DNI és un dos tres.")]),
            ("consent", [final("Sí.")]),
            ("interim", [InterimTranscriptionFrame(request, "", "now")]),
            ("segment superseded", [TranscriptionFrame(request, "", "now", finalized=False)]),
            ("speech resumed", [VADUserStartedSpeakingFrame(), SleepFrame(0.05), final(request)]),
            ("second segment", [final("El meu DNI és un dos tres."), SleepFrame(0.05), final(request)]),
        ):
            with self.subTest(label):
                frames = [VADUserStartedSpeakingFrame(), *speech(4, []), VADUserStoppedSpeakingFrame(stop_secs=0.2),
                          *following, SleepFrame(0.15)]
                clock = self.run_aggregator(frames, more_coming=lambda: False, stt=False, complete=False, messaging=True)
                if "LLMContextFrame" in clock.times:
                    self.assertLess(clock.times["EndFrame"], clock.times["LLMContextFrame"])

    def test_a_reply_right_after_digui_is_not_delayed(self):
        from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame,
                                           VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame)
        from pipecat.tests.utils import SleepFrame
        frames = [BotStartedSpeakingFrame(), SleepFrame(0.1), BotStoppedSpeakingFrame(), SleepFrame(0.1),
                  VADUserStartedSpeakingFrame()] + speech(10, [])
        stop = VADUserStoppedSpeakingFrame(stop_secs=0.2)
        frames += [stop, SleepFrame(1.5)]
        clock = self.run_aggregator(frames, more_coming=lambda: False)
        self.assertIn("LLMContextFrame", clock.times)
        took = clock.times["LLMContextFrame"] - clock.times["VADUserStoppedSpeakingFrame"]
        self.assertLess(took, 0.5)  # settling would add STT_TTFS - stop_secs (0.8 s) on top

    def test_a_held_short_answer_joins_the_turn_that_follows(self):
        from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, TranscriptionFrame,
                                           VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame)
        from pipecat.tests.utils import SleepFrame
        frames = [BotStartedSpeakingFrame(), SleepFrame(0.05), VADUserStartedSpeakingFrame(), SleepFrame(0.05),
                  VADUserStoppedSpeakingFrame(), TranscriptionFrame("Sí.", "", "now", finalized=True),
                  SleepFrame(0.05), VADUserStartedSpeakingFrame(), SleepFrame(0.05),
                  BotStoppedSpeakingFrame(), SleepFrame(0.1),  # Digui ends while the citizen goes on
                  VADUserStoppedSpeakingFrame(),
                  TranscriptionFrame("vull el segon.", "", "now", finalized=True), SleepFrame(1.0)]
        clock = self.run_aggregator(frames, more_coming=lambda: False, stt=False)
        users = [m["content"] for m in clock.context if m.get("role") == "user"]
        self.assertEqual(users, ["Sí. vull el segon."])


def early_stt(looks, text):
    from gencat.voz.interrupcions import early_words
    return early_words(fake_stt(looks, text), every_s=0.05, first_s=0.05)(sample_rate=8000, ttfs_p99_latency=1.0)


class EarlyWordsSettleTests(unittest.TestCase):
    def interims_after_stop(self, more):
        from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame,
                                           InterimTranscriptionFrame, VADUserStartedSpeakingFrame)
        from pipecat.tests.utils import run_test
        from gencat.voz.interrupcions import early_words
        looks = []
        stt = early_words(fake_stt(looks), every_s=0.05, first_s=0.05, settle_s=0.5,
                          more_coming=lambda: more)(sample_rate=8000)
        frames = speech(5, [BotStartedSpeakingFrame(), VADUserStartedSpeakingFrame()])
        frames = speech(15, frames + [BotStoppedSpeakingFrame()])
        down, _ = asyncio.run(run_test(stt, frames_to_send=frames))
        kinds = [type(f).__name__ for f in down]
        stopped = kinds.index("BotStoppedSpeakingFrame")
        return sum(1 for f in down[stopped:] if isinstance(f, InterimTranscriptionFrame))

    def test_looks_go_on_through_a_gap_between_sentences(self):
        self.assertGreater(self.interims_after_stop(more=True), 0)

    def test_looks_stop_when_digui_has_finished(self):
        self.assertEqual(self.interims_after_stop(more=False), 0)


class SlowSession(FakeSession):
    async def call_tool(self, name, args):
        await asyncio.sleep(1.0)  # the tool takes a while: the call is busy after the filler
        return await super().call_tool(name, args)


class CallLineTests(unittest.TestCase):
    """The call as run_call builds it, minus the microphone: aggregator → CallProcessor → TTS → /ws output →
    heard_processor, on a real worker and runner. BotStarted/StoppedSpeaking come upstream from the real output
    transport. The citizen acts when the line reaches a point, and the call ends once `done` holds."""

    ANSWER = "Primera frase. Segona frase. Tercera frase. Quarta frase. Cinquena frase."

    def call(self, when, then, done, replies=None, slow=None, session=None, *, citizen_text="Quins papers necessito?",
             accept_handoff=False):
        import tempfile
        import gencat.voz.pipeline as p
        from pipecat.frames.frames import (BotStoppedSpeakingFrame, EndFrame, TranscriptionFrame,
                                           VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame)
        from pipecat.pipeline.pipeline import Pipeline
        from pipecat.pipeline.worker import PipelineParams, PipelineWorker
        from pipecat.processors.aggregators.llm_context import LLMContext
        from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregator, LLMUserAggregatorParams
        from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
        from pipecat.serializers.twilio import TwilioFrameSerializer
        from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams, FastAPIWebsocketTransport
        from pipecat.workers.runner import WorkerRunner
        from gencat.voz import interrupcions
        from gencat.voz.tts import make_service
        import time as _time

        class Voice:
            sample_rate = 8000

            def say_pcm16(self, text, language=None):
                if slow and slow in text:
                    _time.sleep(1.5)  # slower than the two before it take to play: a gap on the line
                return b"\x00\x01" * 2400  # 0.3 s

        tmp = tempfile.mkdtemp()
        proc = p.make_call_processor(p.Config(log_dir=tmp), "test-line")
        llm = FakeLLM(replies or [sse(self.ANSWER), sse("D'acord.")])
        proc.http = httpx.AsyncClient(transport=httpx.MockTransport(llm))
        session = session or FakeSession({})

        async def open_mcp():
            return session, SimpleNamespace(tools=TOOLS)
        proc.mcp.open = open_mcp
        ws = FakeSocket()

        async def go():
            changed, greeted = asyncio.Event(), asyncio.Event()
            for obj, name in ((proc.heard, "started"), (proc.heard, "finished"), (proc.events, "append")):
                def hook(*a, _f=getattr(obj, name)):
                    r = _f(*a)
                    changed.set()
                    return r
                setattr(obj, name, hook)

            async def until(pred, timeout=15):
                while not pred(proc):
                    changed.clear()
                    await asyncio.wait_for(changed.wait(), timeout)

            class Citizen(FrameProcessor):
                async def process_frame(self, frame, direction):
                    await super().process_frame(frame, direction)
                    if isinstance(frame, BotStoppedSpeakingFrame) and direction == FrameDirection.UPSTREAM:
                        greeted.set()
                    await self.push_frame(frame, direction)

            citizen = Citizen(name="citizen")
            transport = FastAPIWebsocketTransport(websocket=ws, params=FastAPIWebsocketParams(
                audio_out_enabled=True, add_wav_header=False, serializer=TwilioFrameSerializer(
                    stream_sid="MZ1", params=TwilioFrameSerializer.InputParams(auto_hang_up=False))))
            user = LLMUserAggregator(LLMContext(), params=LLMUserAggregatorParams(
                user_turn_stop_timeout=0.4, user_turn_strategies=interrupcions.turn_strategies(
                    2, on_short=proc.short_answer, more_coming=proc.more_coming)))
            pipeline = Pipeline([citizen, user, proc, make_service(Voice()), transport.output(),
                                 interrupcions.heard_processor(proc.heard), proc.after_output()])
            worker = PipelineWorker(pipeline, cancel_on_idle_timeout=False,
                                    params=PipelineParams(audio_out_sample_rate=8000))
            runner = WorkerRunner(handle_sigint=False)
            await runner.add_workers(worker)
            run = asyncio.create_task(runner.run())
            await asyncio.wait_for(greeted.wait(), 15)
            for f in (VADUserStartedSpeakingFrame(), TranscriptionFrame(citizen_text, "", "now",
                                                                        finalized=True),
                      VADUserStoppedSpeakingFrame()):
                await citizen.push_frame(f)
            await until(when)
            if accept_handoff:
                hub = consola.HUB
                owner = hub.listen()
                self.assertFalse(hub.live)
                self.assertIsNotNone(hub.take_over("test-line", owner))
                await hub.operator_audio(owner, b"\x97" * 160)
                self.assertFalse(hub.live)
            for f in then:
                if isinstance(f, (int, float)):
                    await asyncio.sleep(f)  # the citizen speaking for a moment
                else:
                    await citizen.push_frame(f)
            await until(done)
            if accept_handoff:
                import base64
                self.assertTrue(hub.live)
                await hub.operator_audio(owner, b"\x98" * 160)
                sent = [base64.b64decode(m["media"]["payload"]) for m in ws.sent if m.get("event") == "media"]
                self.assertIn(b"\x98" * 160, sent)
                self.assertNotIn(b"\x97" * 160, sent)
            await worker.queue_frame(EndFrame())
            await asyncio.wait_for(run, 15)
        if accept_handoff:
            from unittest.mock import patch
            hub = consola.Hub()
            hub.open_call("test-line", consola.Line(ws, "MZ1", proc.request_operator, proc.release_operator))
            with patch.object(consola, "HUB", hub):
                asyncio.run(go())
        else:
            asyncio.run(go())
        record = json.loads(next(pathlib.Path(tmp).glob("*.json")).read_text())
        return proc, record, [m.get("event") for m in ws.sent if isinstance(m, dict)]

    @staticmethod
    def playing(n):
        """The n-th sentence of the answer has started on the line (seen after the output transport)."""
        return lambda proc: sum(1 for e in proc.heard.line if e["agent"] and e["estat"] != "cua") >= n

    @staticmethod
    def logged(key, n=1):
        return lambda proc: sum(1 for e in proc.events if key in e) >= n

    def answers(self, record):
        return [m["content"] for m in record["messages"] if m["role"] == "assistant"][1:]  # after the greeting

    def test_operator_audio_only_reaches_the_phone_after_the_handover_announcement(self):
        from gencat.voz.frases import HANDOVER, HANDOVER_REQUEST
        session = FakeSession({})
        def playing_request(proc):
            return any(e["text"] == HANDOVER_REQUEST["ca"] and e["estat"] == "sona" for e in proc.heard.line)

        _, record, _ = self.call(playing_request, [], lambda p: any(e.get("operador") == "en_linia" for e in p.events),
                                 citizen_text="Vull parlar amb una persona.", accept_handoff=True, session=session)
        starts = {e["audio_start"]["text"]: e["t"] for e in record["events"] if "audio_start" in e}
        self.assertGreaterEqual(starts[HANDOVER["ca"]] - starts[HANDOVER_REQUEST["ca"]], 0.25)
        self.assertIn(HANDOVER_REQUEST["ca"], [event.get("agent") for event in record["events"]])
        self.assertIn(HANDOVER["ca"], [event.get("agent") for event in record["events"]])
        self.assertEqual(session.calls, [
            ("derivar_a_huma", {"motiu": "peticio_usuari", "resum": "Vull parlar amb una persona."}),
        ])

    def test_a_cut_during_the_fourth_sentence_keeps_the_four(self):
        from pipecat.frames.frames import InterimTranscriptionFrame, VADUserStartedSpeakingFrame
        proc, record, events = self.call(self.playing(4), [VADUserStartedSpeakingFrame(), 0.1,
                                                           InterimTranscriptionFrame("Espera un moment", "", "now")],
                                         self.logged("interrupcio"))
        self.assertIn("clear", events)
        self.assertEqual(self.answers(record), ["Primera frase. Segona frase. Tercera frase. Quarta frase."])
        cut = next(e["interrupcio"] for e in record["events"] if "interrupcio" in e)
        self.assertEqual((cut["dites"], cut["no_dites"]), (4, ["Cinquena frase."]))

    def test_a_cut_in_a_gap_keeps_what_was_played(self):
        from pipecat.frames.frames import InterimTranscriptionFrame, VADUserStartedSpeakingFrame
        done_two = lambda proc: sum(1 for e in proc.heard.line if e["agent"] and e["estat"] == "dit") >= 2  # noqa
        proc, record, events = self.call(done_two, [0.15, VADUserStartedSpeakingFrame(), 0.1,
                                                    InterimTranscriptionFrame("Espera un moment", "", "now")],
                                         self.logged("interrupcio"), slow="Tercera")
        self.assertEqual(self.answers(record), ["Primera frase. Segona frase."])
        self.assertEqual([m["role"] for m in record["messages"]][-2:], ["user", "assistant"])

    def test_a_short_answer_over_digui_is_answered_after(self):
        from pipecat.frames.frames import TranscriptionFrame, VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame
        proc, record, events = self.call(self.playing(2), [VADUserStartedSpeakingFrame(), 0.1,
                                                           VADUserStoppedSpeakingFrame(),
                                                           TranscriptionFrame("Sí.", "", "now", finalized=True)],
                                         self.logged("torn", 2))
        self.assertEqual(self.answers(record), [self.ANSWER, "D'acord."])  # nothing cut, then "Sí." answered
        self.assertEqual([m["content"] for m in record["messages"] if m["role"] == "user"],
                         ["Quins papers necessito?", "Sí."])
        self.assertTrue(any(e.get("curta", {}).get("accio") == "ajornada" for e in record["events"]))

    def test_a_short_answer_over_the_filler_waits_for_the_answer(self):
        from pipecat.frames.frames import TranscriptionFrame, VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame
        session = SlowSession({})
        filler = lambda proc: any(e["text"] == FILLER["ca"] and e["estat"] != "cua" for e in proc.heard.line)  # noqa
        proc, record, events = self.call(filler, [VADUserStartedSpeakingFrame(), 0.1, VADUserStoppedSpeakingFrame(),
                                                  TranscriptionFrame("Vale.", "", "now", finalized=True)],
                                         self.logged("torn", 2), session=session,
                                         replies=[sse(None, [("buscar_tramit", {"q": "x"})]), sse("Ho he trobat."),
                                                  sse("D'acord.")])
        self.assertFalse(any("fusio" in e for e in record["events"]))  # the turn was not restarted
        self.assertEqual([c[0] for c in session.calls], ["buscar_tramit"])
        self.assertEqual([m["content"] for m in record["messages"] if m["role"] == "user"],
                         ["Quins papers necessito?", "Vale."])


class KeypadCutTests(unittest.TestCase):
    def processor(self, replies):
        import gencat.voz.pipeline as p
        proc = p.make_call_processor(p.Config(), "test-kp")
        client = httpx.AsyncClient(transport=httpx.MockTransport(FakeLLM(replies)))
        proc.agent = VoiceAgent(client, "http://llm/v1", "m", FakeSession({}), SimpleNamespace(tools=TOOLS))

        async def push_frame(frame, direction=None):
            pass
        proc.push_frame = push_frame
        return proc

    def test_a_cut_during_the_keypad_invite_takes_it_out(self):
        async def go():
            proc = self.processor([sse("Per continuar, necessito el teu DNI.")])
            await proc.citizen_turn("Vull demanar l'ajut.")
            invited = proc.keypad_offered
            proc.bot_speaking = True
            proc.heard.started(), proc.heard.finished(), proc.heard.started()  # the answer played; the invite plays
            proc.cut_in()
            return proc, invited
        proc, invited = asyncio.run(go())
        self.assertTrue(invited)
        self.assertEqual(proc.agent.messages[-1]["content"], "Per continuar, necessito el teu DNI.")
        self.assertFalse(proc.keypad_offered)  # it can be offered again

    def test_a_cut_before_the_invite_sounds_takes_it_out_too(self):
        async def go():
            proc = self.processor([sse("Per continuar, necessito el teu DNI.")])
            await proc.citizen_turn("Vull demanar l'ajut.")
            proc.heard.started(), proc.heard.finished()  # the answer played, Digui quiet; the invite not yet
            proc.cut_in()
            return proc
        proc = asyncio.run(go())
        self.assertEqual(proc.agent.messages[-1]["content"], "Per continuar, necessito el teu DNI.")
        self.assertFalse(proc.keypad_offered)

    def test_after_a_cut_the_next_answer_is_followed_in_step(self):
        """The cut sentence never gets its TTSStoppedFrame; the next answer, invite included, must still be
        followed sentence by sentence, so a later cut does not take a heard invite out."""
        async def go():
            proc = self.processor([sse("Una cosa. Una altra."), sse("Per continuar, necessito el teu DNI.")])
            await proc.citizen_turn("Una pregunta.")
            proc.bot_speaking = True
            proc.heard.started()
            proc.cut_in()  # cut during "Una cosa."
            proc.bot_speaking = False
            await proc.citizen_turn("Vull demanar l'ajut.")
            line = proc.keypad_said[1]
            for _ in range(2):  # the answer and the invite, both played whole
                proc.heard.started(), proc.heard.finished()
            proc.cut_in()  # the citizen's next turn starts
            return proc, line
        proc, line = asyncio.run(go())
        self.assertTrue(proc.keypad_offered)  # heard whole: not offered again
        self.assertNotIn(line, proc.agent.messages[-1]["content"])  # said, never in the history (live call 29/11)



class EchoTests(unittest.TestCase):
    """Live call 29/11: the iPhone's microphone picked up Digui; the echo cut the greeting and became turns."""

    def test_digui_coming_back_is_echo_and_the_citizen_is_not(self):
        from gencat.voz.interrupcions import is_echo
        greeting = ["Generalitat de Catalunya, bon dia. Sóc l'assistent virtual. En què el puc ajudar?"]
        self.assertTrue(is_echo("Generalitat de Catalunya.", greeting))
        self.assertTrue(is_echo("Generalitat de catalanès.", greeting))  # Whisper's version of the echo, 29/11
        self.assertTrue(is_echo("Generalitat de catalanès, bon dia, sóc", greeting))
        self.assertFalse(is_echo("Hola, molt bones, què tal? Com et dius?",
                                 ["Hola, sóc l'assistent virtual de la Generalitat de Catalunya."]))
        self.assertFalse(is_echo("Vale, ho vull fer presencialment. On he d'anar?",
                                 ["Per internet, necessites un certificat digital o l'idCAT Mòbil."]))
        self.assertTrue(is_echo("Què necessites?", ["Puc ajudar-te amb tràmits.", "Què necessites?"]))
        self.assertFalse(is_echo("Sí.", ["Sí, t'escolto."]))  # one word is an answer, never an echo
        self.assertFalse(is_echo("Hola, hola, hola, hola.", greeting))
        self.assertFalse(is_echo("Espera, espera, que no t'he dit una cosa.", greeting))
        self.assertFalse(is_echo("Vull el títol de família nombrosa.", ["Quin necessites?"]))


if __name__ == "__main__":
    unittest.main()
