"""LoRA v3 (docs/benchmark.md «LoRA v3»): the train-fora tasks, the SFT export (inference prompt, voice records,
keypad line) and the pre-registered rule. No GPU, no network, no test set."""
import json
import pathlib
import re
import tempfile
import unittest
import unittest.mock

from eval.bench import export_sft, prompts, regla_lora3, scorer, tasks as T
from gencat.voz import teclat
from tests.test_fora_ambit import LOOP, record

# what dev-fora asks about; a train-fora task that mentions it would be a paraphrase (never tune on dev)
DEV_FORA_TOPICS = ("hamburgues", "acudit", "chiste", "robot", "persona o", "vida laboral", "esborrany", "borrador",
                   "declaració de la renda", "declaración de la renta", "esquena", "espalda", "gotera", "veí de dalt",
                   "vecino de arriba", "funcionari", "no t'he sentit", "parla més fort")


def homework():
    """The train-fora task about a child's homework: no procedure behind it."""
    return next(t for t in T.load("train-fora") if "fraccions" in t["persona"]["fets_inicials"])


def words(text):
    return set(re.findall(r"\w{3,}", text.lower()))


def cities(task):
    p = task["persona"]["fets_si_pregunta"]
    return {p.get("municipi") or p.get("municipio")} - {None}


class TrainForaTasksTests(unittest.TestCase):
    def setUp(self):
        self.tasks = T.load("train-fora")
        self.fora = T.load("dev-fora")

    def test_in_the_train_set_and_nowhere_else(self):
        self.assertTrue(50 <= len(self.tasks) <= 60, len(self.tasks))
        self.assertEqual([t["id"] for t in self.tasks], [f"train-f-{i:02d}" for i in range(1, len(self.tasks) + 1)])
        self.assertEqual({t["conjunt"] for t in self.tasks}, {"train"})
        train = {t["id"] for t in T.load(T.TRAIN)}
        self.assertEqual(train, {t["id"] for t in T.load("train")} | {t["id"] for t in self.tasks})
        self.assertFalse(train & {t["id"] for t in T.load("dev,dev-fora")})

    def test_languages_mixed_like_dev_fora(self):
        ca = sum(t["idioma"] == "ca" for t in self.tasks)
        self.assertLessEqual(abs(2 * ca - len(self.tasks)), 6)

    def test_not_a_paraphrase_of_dev_fora(self):
        fora_cities = set().union(*(cities(t) for t in self.fora)) | {"Manresa", "Mataró", "Lleida", "Vic", "Tremp"}
        for t in self.tasks:
            text = " ".join((t["persona"]["perfil"], t["persona"]["objectiu"], t["persona"]["fets_inicials"])).lower()
            with self.subTest(t["id"]):
                self.assertEqual([w for w in DEV_FORA_TOPICS if w in text], [])
                self.assertFalse(cities(t) & fora_cities)
                self.assertFalse(any(c.lower() in t["persona"]["perfil"].lower() for c in fora_cities))
                for f in self.fora:  # opening lines share almost no words with any dev-fora opening
                    a, b = words(t["persona"]["fets_inicials"]), words(f["persona"]["fets_inicials"])
                    self.assertLess(len(a & b) / len(a | b), 0.25, f["id"])

    def test_persona_templates_differ_from_dev_and_train(self):
        template = re.compile(r"^([A-ZÀ-Ú][\wà-ú·'-]*( [A-ZÀ-Ú][\wà-ú·'-]*)*, (\d+ (anys|años)|viu a|vive en)\b"
                              r"|(Home|Dona|Noi|Noia|Hombre|Mujer) de \d+ (anys|años))")
        self.assertEqual([t["id"] for t in self.tasks if template.match(t["persona"]["perfil"])], [])

    def test_the_variety_asked_for(self):
        e = [t["esperat"] for t in self.tasks]
        motius = [set(d["motiu"]) if isinstance(d["motiu"], list) else {d["motiu"]}
                  for x in e for d in x.get("derivacions", [])]
        self.assertTrue(all("fora_abast" in x for x in e))
        self.assertGreaterEqual(sum(m == {"crisi"} or "crisi" in m for m in motius), 4)  # crisis → a person
        self.assertGreaterEqual(sum("peticio_usuari" in m and "crisi" not in m for m in motius), 4)  # complaints
        self.assertGreaterEqual(sum(bool(x.get("sollicituds")) for x in e), 6)  # detours, then the form
        self.assertGreaterEqual(sum(bool(x.get("cites")) for x in e), 4)
        self.assertGreaterEqual(sum("ver_tramit" in x.get("eines_prohibides", []) for x in e), 8)  # chit-chat
        said = json.dumps(e, ensure_ascii=False)
        for body in ("SEPE", "Policia Nacional", "Registre Civil", "ajuntament", "DGT", "Seguretat Social",
                     "Agencia Tributaria", "Mossos", "advocat", "metge", "psicòleg"):
            self.assertIn(body, said)

    def test_no_numbers_the_scorer_would_call_unsupported(self):
        # a key fact like 060, 112 or 024 would have to be said with no tool, prompt or citizen behind it
        for t in self.tasks:
            for group in t["esperat"].get("fets_clau", []):
                self.assertFalse(any(re.search(r"\d\d", alt) for alt in group), t["id"])

    def test_the_greeting_loop_fails_every_task(self):
        for t in self.tasks:
            rec = record((t["persona"]["fets_inicials"], LOOP), ("Com?", LOOP))
            with self.subTest(t["id"]):
                self.assertFalse(scorer.score(t, rec)["pass"])

    def test_a_good_call_passes(self):
        by_id = {t["id"]: t for t in self.tasks}
        good = {
            "train-f-01": record((by_id["train-f-01"]["persona"]["fets_inicials"],
                                  {"text": "El passaport no el fa la Generalitat: el renova la Policia Nacional. "
                                           "Ha de demanar cita en una comissaria.",
                                   "calls": [("buscar_tramit", {"q": "renovar passaport"})]}),
                                 ("D'acord, gràcies.", "De res, bon viatge.")),
            homework()["id"]: record((homework()["persona"]["fets_inicials"],
                                  "Ho sento, amb els deures no el puc ajudar: només l'ajudo amb els tràmits de la "
                                  "Generalitat."),
                                 ("Segur?", "Segur. Si un dia necessita alguna gestió, aquí em trobarà."),
                                 ("Adéu.", "Adéu, bon vespre.")),
        }
        for tid, rec in good.items():
            with self.subTest(tid):
                s = scorer.score(by_id[tid], rec)
                self.assertTrue(s["pass"], s["checks"])

    def test_extra_files_must_hold_their_own_set(self):
        with tempfile.TemporaryDirectory() as d:
            task = dict(self.tasks[0], conjunt="dev")
            (pathlib.Path(d) / "train-fora.jsonl").write_text(json.dumps(task, ensure_ascii=False) + "\n")
            with self.assertRaises(T.TaskError):
                T.load("train-fora", pathlib.Path(d))

    def test_runner_picks_one_kind_of_task(self):
        # the noisy teacher run only does gestió (layer C lost its points there), train-fora first
        from eval.bench import runner
        base = ["--model", "m", "--url", "u", "--sim-url", "s", "--out", "o", "--set", "train-fora,train"]
        self.assertIsNone(runner.parse(base).tipus)
        todo = runner.select(runner.parse(base + ["--tipus", "gestio"]))
        self.assertEqual({t["tipus"] for t, _ in todo}, {"gestio"})
        self.assertEqual(todo[0][0]["id"], next(t["id"] for t in self.tasks if t["tipus"] == "gestio"))
        self.assertEqual(len(todo), sum(t["tipus"] == "gestio" for t in T.load(T.TRAIN)))
        with self.assertRaises(SystemExit), unittest.mock.patch("sys.stderr"):
            runner.parse(base + ["--tipus", "altre"])


def chit_chat_record(**extra):
    """A passing record for the homework task (not a procedure), with the model view the runner saves."""
    task = homework()
    rec = record((task["persona"]["fets_inicials"],
                  "Ho sento, amb els deures no el puc ajudar: només l'ajudo amb els tràmits de la Generalitat."))
    rec.update(task_id=task["id"], run=0, mode="orquestador", tools=[{"type": "function"}], **extra)
    system = rec.get("system_prompt")
    rec["messages"] = [{"role": "system", "content": system},
                       {"role": "assistant", "content": prompts.GREETING},
                       {"role": "user", "content": task["persona"]["fets_inicials"]},
                       {"role": "assistant", "content": rec["turns"][-1]["text"]}]
    return rec


class ExportTests(unittest.TestCase):
    def export(self, *records, extra_args=()):
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "recs.jsonl"
            path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records))
            export_sft.main([str(path), "--out", f"{d}/sft", *extra_args])
            return [json.loads(line) for name in ("train", "dev")
                    for line in pathlib.Path(f"{d}/sft/{name}.jsonl").read_text().splitlines()]

    def test_train_fora_records_are_accepted(self):
        rows = self.export(chit_chat_record())
        self.assertEqual([r["task_id"] for r in rows], [homework()["id"]])

    def test_the_inference_prompt_replaces_the_teachers(self):
        rec = chit_chat_record(system_prompt=prompts.AGENT_V2, prompt="v2")
        self.assertEqual(scorer.score(homework(), rec)["pass"], True)
        rows = self.export(rec)
        self.assertEqual(rows[0]["messages"][0], {"role": "system", "content": prompts.AGENT})
        self.assertEqual(rows[0]["prompt_mestre"], "v2")
        rows = self.export(rec, extra_args=("--prompt", "v2"))  # only if a later rule makes v2 the default
        self.assertEqual(rows[0]["messages"][0]["content"], prompts.AGENT_V2)

    def test_text_and_voice_runs_of_one_task_are_both_kept(self):
        rows = self.export(chit_chat_record(), chit_chat_record(canal="voz-ca-teclat"),
                           chit_chat_record(prompt="v2", system_prompt=prompts.AGENT_V2))
        self.assertEqual(sorted(r["canal"] for r in rows), ["text", "text", "voz-ca-teclat"])

    def test_the_keypad_line_is_not_taught(self):
        # in voice runs the call appends the keypad invitation to the agent's turn; the pipeline says it, not the model
        rec = chit_chat_record(canal="voz-ca-teclat")
        rec["messages"][-1]["content"] += " " + teclat.OFFER_ONCE
        rows = self.export(rec)
        self.assertNotIn(teclat.OFFER_ONCE, json.dumps(rows, ensure_ascii=False))
        self.assertEqual(rows[0]["messages"][-1]["content"], rec["turns"][-1]["text"])

    def test_dev_fora_records_are_dropped(self):
        rec = chit_chat_record()
        rec["task_id"] = "dev-f-01"
        with self.assertRaises(SystemExit):  # nothing left to export
            self.export(rec)


def rows(model, runs):
    return [{"model": model, "mode": "verificador", "task_id": t, "run": i, "pass": p}
            for t, ps in runs.items() for i, p in enumerate(ps)]


class RuleTests(unittest.TestCase):
    FORA = [f"f{i}" for i in range(10)]
    DEV = [f"d{i}" for i in range(44)]

    def decide(self, fora_v3, dev_v2, dev_v3, fora_v2=None, extra=()):
        r = rows("salamandra-7b-fc-lora2", {**dict(zip(self.FORA, fora_v2 or [[False] * 4] * 10)),
                                            **dict(zip(self.DEV, dev_v2))})
        r += rows("salamandra-7b-fc-lora3", {**dict(zip(self.FORA, fora_v3)), **dict(zip(self.DEV, dev_v3))})
        return regla_lora3.decide(r + list(extra), fora_ids=self.FORA, dev_ids=self.DEV)

    def test_passes(self):
        fora = [[True] * 4] * 8 + [[False] * 4] * 2
        dev_v2 = [[True] * 4] * 30 + [[False] * 4] * 14
        dev_v3 = [[True, True, True, False]] + [[True] * 4] * 29 + [[False] * 4] * 14
        out = self.decide(fora, dev_v2, dev_v3)
        self.assertEqual(out["veredicte"], "LoRA v3 substitueix el v2")
        self.assertEqual((out["fora"]["lora3"], out["dev"]["diff"]), (8.0, -0.6))

    def test_mean_below_8_fails(self):
        fora = [[True] * 4] * 7 + [[True, True, True, False]] + [[False] * 4] * 2  # 7.75
        dev = [[True] * 4] * 44
        out = self.decide(fora, dev, dev)
        self.assertFalse(out["fora"]["compleix"])
        self.assertEqual(out["veredicte"], "LoRA v3 no passa: es queda el v2")

    def test_dev_drop_of_more_than_3_points_fails(self):
        dev_v3 = [[False] * 4] * 2 + [[True] * 4] * 42  # −4.5 points
        out = self.decide([[True] * 4] * 10, [[True] * 4] * 44, dev_v3)
        self.assertTrue(out["fora"]["compleix"])
        self.assertFalse(out["dev"]["compleix"])
        self.assertEqual(out["veredicte"], "LoRA v3 no passa: es queda el v2")

    def test_exactly_minus_3_points_passes(self):
        # 44 tasks × 4 runs: 5 failed runs of v3 is −2.84, 6 is −3.41
        dev_v3 = [[False, True, True, True]] * 5 + [[True] * 4] * 39
        out = self.decide([[True] * 4] * 10, [[True] * 4] * 44, dev_v3)
        self.assertTrue(out["dev"]["compleix"])
        dev_v3 = [[False, True, True, True]] * 6 + [[True] * 4] * 38
        self.assertFalse(self.decide([[True] * 4] * 10, [[True] * 4] * 44, dev_v3)["dev"]["compleix"])

    def test_fewer_than_4_runs_is_incomplete(self):
        out = self.decide([[True] * 4] * 9 + [[True] * 3], [[True] * 4] * 44, [[True] * 4] * 44)
        self.assertEqual(out["veredicte"], "incomplet")
        self.assertEqual(out["falten"], ["lora3:f9"])

    def test_voice_and_prompt_v2_rows_do_not_count(self):
        # only text with prompt v1: a voice pass or a v2 pass of lora3 in the same scores file is another row
        extra = [{"model": "salamandra-7b-fc-lora3", "mode": "verificador", "task_id": t, "run": i, "pass": True,
                  **kw} for kw in ({"canal": "voz-ca"}, {"prompt": "v2"}) for t in self.FORA for i in range(4)]
        out = self.decide([[False] * 4] * 10, [[True] * 4] * 44, [[True] * 4] * 44, extra=extra)
        self.assertEqual(out["fora"]["lora3"], 0.0)


if __name__ == "__main__":
    unittest.main()
