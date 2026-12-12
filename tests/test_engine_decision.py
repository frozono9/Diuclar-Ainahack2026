"""Regression: a decision JSON cut by the token cap must keep its decision (Salamandra 7B base on vLLM: 45/45 derivar)."""
import unittest

from gencat.engine import _answer_has_sentence, parse_decision

HEAD = '{"accio":"respondre","fitxa":"A","modalitat":"1","pas":"documents","resposta":"'


class DecisionParsingTests(unittest.TestCase):
    def test_complete_json(self):
        d = parse_decision(HEAD + 'Necessites el DNI."}')
        self.assertEqual((d["accio"], d["fitxa"], d["resposta"]), ("respondre", "A", "Necessites el DNI."))
        self.assertNotIn("truncat", d)

    def test_cut_inside_answer_keeps_decision_and_full_sentences(self):
        d = parse_decision(HEAD + "Necessites el DNI. També el llibre de famíl")
        self.assertEqual((d["accio"], d["fitxa"], d["modalitat"]), ("respondre", "A", "1"))
        self.assertEqual(d["resposta"], "Necessites el DNI.")
        self.assertTrue(d["truncat"])

    def test_escaped_quotes_and_dangling_escape(self):
        d = parse_decision(HEAD + 'Digues \\"hola\\". I despr\\')
        self.assertEqual(d["resposta"], 'Digues "hola".')

    def test_cut_before_answer_falls_back_to_derivar(self):
        self.assertEqual(parse_decision('{"accio":"respondre","fitx')["accio"], "derivar")

    def test_first_sentence_only_counts_the_answer(self):
        self.assertTrue(_answer_has_sentence(HEAD + "Necessites el DNI. I"))
        self.assertFalse(_answer_has_sentence('{"accio":"x.","resposta":"Hola'))


if __name__ == "__main__":
    unittest.main()
