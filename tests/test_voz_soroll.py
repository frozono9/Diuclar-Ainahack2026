"""The near-field gate: room chatter does not count as the caller's voice, the caller still does (gencat.voz.soroll)."""
import unittest

import numpy as np

from gencat.voz.soroll import FLOOR_DB, LevelGate, SpeechCap, frame_db


def pcm(db, n=256, seed=0):
    x = np.random.default_rng(seed).standard_normal(n)
    x *= 10 ** (db / 20) / np.sqrt(np.mean(x ** 2))
    return (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()


class FrameDb(unittest.TestCase):
    def test_level(self):
        self.assertAlmostEqual(frame_db(pcm(-30)), -30, delta=0.2)
        self.assertEqual(frame_db(b"\x00\x00" * 256), FLOOR_DB)


class Gate(unittest.TestCase):
    def test_quiet_line_lets_speech_through(self):
        g = LevelGate(margin_db=8)
        for _ in range(100):
            g.passes(-80)
        self.assertTrue(g.passes(-40))

    def test_room_does_not_pass_but_caller_does(self):
        g, rng = LevelGate(margin_db=8), np.random.default_rng(1)
        room = [g.passes(-35 + rng.normal(0, 2)) for _ in range(300)]
        self.assertLess(sum(room[30:]) / len(room[30:]), 0.02)  # the room's own swings stay under the margin
        self.assertTrue(g.passes(-22))  # the caller, 13 dB above it

    def test_long_turn_does_not_raise_the_ambient(self):
        g = LevelGate(margin_db=8, window_s=8)
        for _ in range(250):
            g.passes(-40)
        caller = [g.passes(-25) for _ in range(190)]  # 6 s of the caller: not learnt as ambient
        self.assertTrue(all(caller))

    def test_louder_room_is_learnt(self):
        g = LevelGate(margin_db=8, window_s=4)
        for _ in range(200):
            g.passes(-50)
        for _ in range(600):
            g.passes(-38)  # the room gets louder for good: it stands out at first, then is learnt
        self.assertFalse(g.passes(-36))

    def test_warmup_passes(self):
        g = LevelGate(margin_db=8, warmup_s=0.5)
        self.assertTrue(g.passes(-60))


class Cap(unittest.TestCase):
    def test_noise_cannot_hold_speech_open(self):
        cap = SpeechCap(max_s=1.0, hold_s=0.4)
        muted = [cap.mute(True) for _ in range(60)]  # 1.9 s of "speech"
        self.assertFalse(any(muted[:30]))
        self.assertTrue(all(muted[30:42]))  # held quiet long enough for the VAD to stop
        self.assertFalse(muted[43])
        self.assertEqual(cap.caps, 1)

    def test_pauses_reset_it_and_off_by_default(self):
        cap = SpeechCap(max_s=1.0)
        for _ in range(5):
            self.assertFalse(any(cap.mute(True) for _ in range(25)))
            cap.mute(False)
        self.assertFalse(any(SpeechCap().mute(True) for _ in range(1000)))


if __name__ == "__main__":
    unittest.main()
