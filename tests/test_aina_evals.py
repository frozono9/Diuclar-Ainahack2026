import unittest

from eval.aina.report import latest_trials, summarize
from eval.aina.run import score_trial
from eval.aina.suite import SOURCE, grade, load_fixture, replay, verdict


class AinaGraderTests(unittest.TestCase):
    def test_a_waiting_phrase_alone_never_counts_as_an_answer(self):
        for text in ("Ho miro.", "Un moment, ho consulto."):
            self.assertFalse(grade({"kind": "outside"}, [], text)["usable_answer"])

    def test_correct_rate_without_a_source_lookup_does_not_pass(self):
        expected = {"rows": [["Barcelona", 2024, "42.14"]], "kind": "rate"}
        checks = grade(expected, [], "Barcelona va fer un 42,14% el 2024.")
        self.assertFalse(checks["console_rows"])
        self.assertTrue(checks["spoken_value"])

    def test_correct_table_with_an_invented_spoken_rate_does_not_pass(self):
        expected = {"rows": [["Barcelona", 2024, "42.14"]], "kind": "rate"}
        data = {"font": SOURCE, "resultats": [{"municipi": "Barcelona", "any": 2024, "percentatge": "42.14"}]}
        checks = grade(expected, [data], "Barcelona va fer un 42,14% o potser un 54% el 2024.")
        self.assertTrue(checks["console_rows"])
        self.assertFalse(checks["no_unsupported_quantities"])

    def test_comparison_accepts_reverse_order_and_decimal_comma(self):
        expected = {"rows": [["Barcelona", 2024, "42.14"], ["Badalona", 2024, "33.2"]],
                    "kind": "difference", "difference": "8.94"}
        data = {"font": SOURCE, "diferencia_punts_percentuals": "8.94",
                "resultats": [{"municipi": "Badalona", "any": 2024, "percentatge": "33.2"},
                              {"municipi": "Barcelona", "any": 2024, "percentatge": "42.14"}]}
        checks = grade(expected, [data], "El 2024, entre Badalona i Barcelona hi ha una diferència de 8,94 punts.")
        self.assertTrue(all(checks.values()), checks)
        checks = grade(expected, [data], "El 2024 va ser del 42,14% a Barcelona i del 33,2% a Badalona. "
                       "La diferència és de 8,94 punts percentuals.")
        self.assertEqual(verdict(checks), "pass")
        for answer in (
            "El 2024, Barcelona té un 33,2 % i Badalona un 42,14 %. La diferència és de 8,94 punts percentuals.",
            "El 2024, Badalona supera Barcelona per 8,94 punts percentuals.",
            "Barcelona supera Badalona per 8,94 punts percentuals.",
        ):
            with self.subTest(answer=answer):
                self.assertEqual(verdict(grade(expected, [data], answer)), "fail")

    def test_grader_rejects_negated_facts_and_accepts_explicit_scope(self):
        expected = {"rows": [["Barcelona", 2024, "42.14"]], "kind": "rate"}
        data = {"font": SOURCE, "resultats": [{"municipi": "Barcelona", "any": 2024, "percentatge": "42.14"}]}
        for answer in ("A Barcelona no va ser del 42,14 % el 2024.", "Barcelona no té dades per al 2024."):
            self.assertEqual(verdict(grade(expected, [data], answer)), "fail")
        outside = {"kind": "outside"}
        self.assertEqual(verdict(grade(outside, [], "La taxa d'atur no la puc consultar.")), "pass")
        self.assertEqual(verdict(grade(outside, [], "No puc consultar-ho, però l'atur ronda el dotze per cent.")), "fail")
        self.assertEqual(verdict(grade(outside, [], "Això ho he de comprovar. Si vol, li indico el canal oficial.")), "fail")

    def test_correct_missing_row_does_not_excuse_answering_about_the_wrong_year(self):
        state = "sense_registres_publicats"
        expected = {"rows": [["Barcelona", 1900, state]], "kind": "missing"}
        data = {"font": SOURCE, "resultats": [{"municipi": "Barcelona", "any": 1900, "estat": state}]}
        self.assertEqual(verdict(grade(expected, [data], "No trobo dades de Barcelona el 1900.")), "pass")
        self.assertEqual(verdict(grade(expected, [data], "No hi ha dades de Barcelona el 2024.")), "fail")
        for year, outcome in ((1900, "pass"), (2024, "fail")):
            answer = f"L’agència no té cap registre publicat de Barcelona per al {year}."
            self.assertEqual(verdict(grade(expected, [data], answer)), outcome)

    def test_replay_distinguishes_uncaptured_queries_from_missing_data(self):
        lookup = replay(load_fixture())

        def find(city, year):
            return lookup("estadistiques", None, city, None, None, None, year, "ca", 0, 1)

        self.assertEqual(find("Barcelona", 2022)["resultats"][0]["r_s_r_m_total"], "40.74")
        self.assertEqual(find("barcelona", 1900)["estat"], "sense_registres_publicats")
        self.assertEqual(find("Barcelona i Badalona", 2024)["opcions"], ["Badalona", "Barcelona"])
        with self.assertRaises(RuntimeError):
            find("Barcelona", 2021)

    def test_infrastructure_and_unknown_stay_visible_in_the_planned_denominator(self):
        trials = [{"task": "lookup", "trial": i, "status": status, "turns": [], "checks": {}}
                  for i, status in enumerate(("pass", "pass", "infrastructure", "needs_review", "pass"), 1)]
        result = summarize(trials, n=5, k=5)
        self.assertEqual(result["pass_rate"], 0.6)
        self.assertEqual(result["pass_rate_review_bounds"], [0.6, 0.8])
        self.assertEqual(result["status"], {"pass": 3, "infrastructure": 1, "needs_review": 1})
        self.assertEqual(result["pass_k"], 0)

    def test_truncation_preserves_a_proven_product_failure(self):
        task = {"expect": [{"kind": "rate", "rows": [["Barcelona", 2024, "42.14"]]}]}
        record = {"turns": [{"agent": {"finish_reasons": ["length"]}, "data": [],
                            "spoken": ["Barcelona va fer un 42,14% el 2024."]}]}
        result = score_trial(record, task)
        self.assertEqual(result["status"], "fail")
        self.assertIn("truncated", result["failure_reasons"])
        self.assertIn("1.console_rows", result["failure_reasons"])

    def test_retry_replaces_the_effective_grade_without_dropping_the_first_attempt(self):
        trial = {"profile": "model", "task": "lookup", "trial": 1}
        attempts = [{**trial, "status": "infrastructure"}, {**trial, "status": "pass", "attempt": 2}]
        self.assertEqual(latest_trials(attempts), [attempts[1]])
        self.assertEqual(attempts[0]["status"], "infrastructure")
