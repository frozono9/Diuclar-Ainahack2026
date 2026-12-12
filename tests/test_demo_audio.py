import unittest

from eval.aina.demo_smoke import PhonePlayback


class TestPhonePlayback(unittest.TestCase):
    def test_single_decimal_digit_before_a_spoken_unit(self):
        from decimal import Decimal
        from eval.aina.demo_smoke import spoken_quantities

        self.assertEqual(spoken_quantities("un quaranta-vuit coma set per cent"),
                         {(Decimal("48.7"), "rate")})
        self.assertEqual(spoken_quantities("un quaranta-vuit coma zero set per cent"),
                         {(Decimal("48.07"), "rate")})

    def test_clarification_keeps_its_slot_between_two_console_rows(self):
        from eval.aina.demo_municipis import SOURCE, grade_call

        def publication(t, city):
            return {"t": t, "dades_municipals": {"font": SOURCE, "resultats": [
                {"municipi": city, "any": 2024, "percentatge": "10"}]}}

        trace = {"caller_starts": [1, 10, 20], "audio_latency_s": [],
                 "heard": ["Amposta, 10 %.", "De quin municipi parles?", "Berga, 10 %."],
                 "events": [publication(5, "Amposta"), publication(25, "Berga")]}
        result = grade_call(["Amposta", "Valls", "Berga"], trace)
        self.assertEqual(result["requested_rows"], [True, False, True])
        self.assertEqual(result["checks"], [True, False, True])
        self.assertFalse(result["passed"])

    def test_burst_is_played_in_order_and_clear_discards_only_queued_audio(self):
        player = PhonePlayback()
        player.push(1, b"a" * 800)
        player.push(1.02, b"b" * 800)
        player.push(1.03, b"c" * 800)
        self.assertAlmostEqual(player.chunks[1][0], 1.15)
        player.clear(1.20)
        self.assertEqual([pcm for _, pcm in player.chunks], [b"a" * 800, b"b" * 400])
        player.push(2, b"d" * 160)
        self.assertAlmostEqual(player.chunks[-1][0], 2.05)
