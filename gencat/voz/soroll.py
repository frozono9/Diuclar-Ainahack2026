"""Turn-taking in background noise: the VAD that decides when the citizen speaks.

Silero alone answers "is there a voice?", and a room full of people is full of voices: chatter opened citizen turns
(«Passa'm el metro quan...», live call 11/12) and kept the VAD "speaking". The near-field gate (LevelGate) adds
"is it loud enough to be the caller?": the caller speaks into the phone, centimetres from the microphone, and stands
out above the room by several dB; voices across the room do not. The gate tracks the ambient level from the frames
it does not take as the caller's (a percentile over the last seconds) and passes a frame to Silero's verdict only if
it is `margin_db` above it. Silero still runs on every frame, so its recurrent state follows the audio.

Assumption: the browser's automatic gain control is slow next to a 32 ms frame, so the caller still stands out above
the room within a turn; it does flatten the long-term level, which is why the gate is relative, never absolute.

Pipecat is imported inside the functions, like the rest of gencat.voz.
"""
import collections
import math

import numpy as np

FLOOR_DB = -70.0  # digital silence on the line: speech always stands out above this


def frame_db(pcm16: bytes) -> float:
    """The frame's RMS in dBFS (16-bit PCM)."""
    x = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0
    if x.size == 0:
        return FLOOR_DB
    return max(FLOOR_DB, 10 * math.log10(float(np.mean(x * x)) + 1e-12))


class LevelGate:
    """Says whether a frame stands out above the ambient level: `margin_db` over the `percentile` of the last
    `window_s` of frames. Only one in `slow` of the frames it passes (the caller's) goes into the ambient, so a turn
    does not raise it, but a room that gets louder for good is learnt within a few windows; the first `warmup_s`
    pass whatever their level (no ambient known yet)."""

    def __init__(self, margin_db=8.0, window_s=8.0, percentile=50.0, frame_s=0.032, warmup_s=0.5, slow=3):
        self.margin_db, self.percentile, self.slow, self.passed = margin_db, percentile, slow, 0
        self.ambient = collections.deque(maxlen=max(1, int(window_s / frame_s)))
        self.warmup = max(1, int(warmup_s / frame_s))
        self.level = FLOOR_DB

    def threshold(self):
        if len(self.ambient) < self.warmup:
            return FLOOR_DB
        return max(FLOOR_DB, float(np.percentile(self.ambient, self.percentile))) + self.margin_db

    def passes(self, db: float) -> bool:
        self.level = db
        ok = db >= self.threshold()
        if ok:
            self.passed += 1
        if not ok or len(self.ambient) < self.warmup or self.passed % self.slow == 0:
            self.ambient.append(db)
        return ok


class SpeechCap:
    """Pipecat never ends a turn while the VAD hears speech, so a room that keeps it "speaking" keeps the citizen's
    turn open. After `max_s` of speech without a stop, the VAD is held quiet for `hold_s` (longer than its stop_secs):
    the turn analyzer then decides on what it has. 0: off."""

    def __init__(self, max_s=0.0, hold_s=0.6, frame_s=0.032):
        self.max = int(max_s / frame_s) if max_s > 0 else 0
        self.hold_frames = max(1, int(hold_s / frame_s))
        self.run = self.held = 0
        self.caps = 0

    def mute(self, speaking: bool) -> bool:
        """True while this frame must count as silence. `speaking`: the VAD is in a speech segment."""
        if self.held:
            self.held -= 1
            return True
        self.run = self.run + 1 if speaking else 0
        if self.max and self.run >= self.max:
            self.run, self.held, self.caps = 0, self.hold_frames - 1, self.caps + 1
            return True
        return False


def make_vad(cfg):
    """The call's VAD: Silero with the configured params, behind the near-field gate (VAD_GATE_DB > 0) and the cap
    on one stretch of speech (VAD_MAX_SPEECH_S > 0); plain Silero when both are off."""
    from pipecat.audio.vad.silero import SileroVADAnalyzer
    from pipecat.audio.vad.vad_analyzer import VADParams, VADState

    params = VADParams(confidence=cfg.vad_confidence, start_secs=cfg.vad_start_s, stop_secs=cfg.vad_stop_s,
                       min_volume=cfg.vad_min_volume)
    if cfg.vad_gate_db <= 0 and cfg.vad_max_speech_s <= 0:
        return SileroVADAnalyzer(params=params)

    class NoiseRobustVADAnalyzer(SileroVADAnalyzer):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.gate = LevelGate(margin_db=cfg.vad_gate_db, window_s=cfg.vad_gate_window_s) if cfg.vad_gate_db > 0 \
                else None
            self.cap = SpeechCap(cfg.vad_max_speech_s, hold_s=cfg.vad_stop_s + 0.4)

        def voice_confidence(self, buffer) -> float:
            confidence = super().voice_confidence(buffer)  # always: Silero's state follows the audio
            if self.gate is not None and not self.gate.passes(frame_db(buffer)):
                confidence = 0.0
            if self.cap.mute(self._vad_state in (VADState.SPEAKING, VADState.STOPPING)):
                confidence = 0.0
            return confidence

    return NoiseRobustVADAnalyzer(params=params)
