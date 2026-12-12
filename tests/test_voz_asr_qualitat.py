"""The ASR verdict (gencat/voz/asr_qualitat.py): noise, background voices and Whisper's hallucinations are `soroll`,
unreliable speech `dubtos`, and a clear request `ok`."""
import unittest

from gencat.voz import asr_qualitat as q


def info(text, lp=-0.2, ns=0.05, cr=1.2, temp=0.0):
    return {"text": text, "avg_logprob": lp, "no_speech_prob": ns, "compression_ratio": cr, "temperature": temp}


class Verdict(unittest.TestCase):
    def test_clear_requests_pass(self):
        for text in ("Vull renovar la T-jove.", "Sí.", "No.", "La segona.", "I a Badalona?", "Vale."):
            self.assertEqual(q.verdict(info(text)), "ok", text)

    def test_empty_and_known_hallucinations(self):
        self.assertEqual(q.reason(info("")), ("soroll", "buit"))
        self.assertEqual(q.reason(info("   ")), ("soroll", "buit"))
        for text in ("Subtítols realitzats per la comunitat d'Amara.org", "Gràcies per veure el vídeo!", "[Música]"):
            self.assertEqual(q.verdict(info(text)), "soroll", text)

    def test_fillers_alone_are_noise(self):
        for text in ("Ah.", "Eh...", "I luego...", "Mmm."):
            self.assertEqual(q.verdict(info(text)), "soroll", text)

    def test_confidence(self):
        self.assertEqual(q.reason(info("Igual si caigui a la Xocho.", lp=-1.3)), ("soroll", "logprob"))
        self.assertEqual(q.reason(info("Passa'm el metro quan.", lp=-0.8, ns=0.7)), ("soroll", "no_speech"))
        self.assertEqual(q.reason(info("Passa'm el metro quan.", lp=-0.8, ns=0.1)), ("dubtos", "logprob"))
        self.assertEqual(q.reason(info("Vull el carnet jove.", temp=0.6)), ("dubtos", "temperatura"))
        self.assertEqual(q.reason(info("sí sí sí sí sí sí sí sí sí", cr=3.1)), ("soroll", "repeticio"))

    def test_without_confidence_the_text_is_trusted(self):
        self.assertEqual(q.reason({"text": "Vull parlar amb una persona."}), ("ok", "sense_confianca"))
        self.assertEqual(q.verdict({"text": "Ah."}), "soroll")


class Features(unittest.TestCase):
    def test_from_segments(self):
        segs = [{"text": " Vull renovar", "tokens": [1, 2, 3], "avg_logprob": -0.1, "no_speech_prob": 0.02,
                 "compression_ratio": 1.1, "temperature": 0.0},
                {"text": " la T-jove.", "tokens": [4], "avg_logprob": -0.9, "no_speech_prob": 0.3,
                 "compression_ratio": 0.9, "temperature": 0.2}]
        f = q.features(segs, duration_s=2.0)
        self.assertEqual(f["text"], "Vull renovar la T-jove.")
        self.assertAlmostEqual(f["avg_logprob"], (-0.1 * 3 - 0.9) / 4)
        self.assertEqual((f["no_speech_prob"], f["compression_ratio"], f["temperature"]), (0.3, 1.1, 0.2))
        self.assertEqual(f["n_segments"], 2)

    def test_no_segments(self):
        f = q.features([])
        self.assertEqual((f["text"], f["avg_logprob"]), ("", None))
        self.assertEqual(q.verdict(f), "soroll")


class PipelineHook(unittest.TestCase):
    """gencat.voz.pipeline.asr_turn: what make_remote_stt and make_stt do with each transcript."""

    def setUp(self):
        from gencat.voz import pipeline
        self.turn, self.cfg, self.seen = pipeline.asr_turn, pipeline.Config(), []

    def test_noise_is_no_turn_but_is_reported(self):
        self.assertFalse(self.turn(self.cfg, info("Igual si caigui a la Xocho.", lp=-1.4), self.seen.append))
        self.assertEqual(self.seen[0]["verdict"], "soroll")
        self.assertEqual(set(self.seen[0]), {"text", "verdict", "why", "avg_logprob", "no_speech_prob",
                                             "compression_ratio", "ms"})
        self.assertTrue(self.turn(self.cfg, info("Vull renovar la T-jove."), self.seen.append))
        self.assertEqual(self.seen[1]["verdict"], "ok")

    def test_old_server_and_rejection_off(self):
        self.assertTrue(self.turn(self.cfg, {"text": "Vull la T-jove.", "ms": 300}))
        self.assertFalse(self.turn(self.cfg, {"text": "", "ms": 300}))
        self.cfg.stt_reject = False
        self.assertTrue(self.turn(self.cfg, info("Ah.", lp=-1.5)))

    def test_barge_in_looks_skip_on_asr(self):
        token = q.LOOKING.set(True)
        try:
            self.assertFalse(self.turn(self.cfg, info("Ah."), self.seen.append))
            self.assertTrue(self.turn(self.cfg, info("Vull parlar amb una persona."), self.seen.append))
        finally:
            q.LOOKING.reset(token)
        self.assertEqual(self.seen, [])


if __name__ == "__main__":
    unittest.main()
