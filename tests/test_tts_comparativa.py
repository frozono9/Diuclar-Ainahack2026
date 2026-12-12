"""eval/tts: the CER pieces and the test set (no GPU, no network)."""
import json
import pathlib
import unittest

from eval.tts.comparativa import canon, edits, timing

HERE = pathlib.Path(__file__).resolve().parent.parent / "eval" / "tts"


class Metric(unittest.TestCase):
    def test_edits(self):
        self.assertEqual(edits("kitten", "sitting"), 3)
        self.assertEqual(edits("", "abc"), 3)
        self.assertEqual(edits("dni".split(), "dni".split()), 0)

    def test_acronym_spelled_or_written_counts_the_same(self):
        self.assertEqual(canon("Ara necessito el teu de ena i."), canon("Ara necessito el teu DNI."))
        self.assertEqual(canon("El número de registre és erra ge ce dos zero dos sis."),
                         canon("El número de registre és RGC 2026."))

    def test_numbers_in_words_or_digits_count_the_same(self):
        self.assertEqual(canon("el dos de juny de dos mil vint-i-set"), canon("el 2 de juny de 2027"))

    def test_first_audio_uses_the_stream_chunk_when_there_is_one(self):
        rows = [{"k": 0, "secs": 2.0, "rtf": 0.5, "audio_s": 4.0, "primer_fragment_s": 0.3},
                {"k": 1, "secs": 1.0, "rtf": 0.5, "audio_s": 2.0}]
        self.assertEqual(timing({"frases": rows})["primer_p50_ms"], 300)


class Frases(unittest.TestCase):
    def test_set(self):
        with open(HERE / "frases.jsonl") as f:
            items = [json.loads(line) for line in f]
        self.assertEqual(len(items), 20)
        self.assertEqual(sum(it["listen"] for it in items), 5)
        self.assertTrue(all(it["spoken"] and all(f.startswith("dev-") for f in it["font"]) for it in items))
        self.assertFalse(any(ch.isdigit() for it in items for s in it["spoken"] for ch in s))  # all said in words


if __name__ == "__main__":
    unittest.main()
