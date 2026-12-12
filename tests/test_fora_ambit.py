"""Out-of-scope requests (docs/benchmark.md «Peticiones fuera de ámbito»): the dev-fora tasks, their scoring on
hand-written conversations, the prompt flag and the decision rule. No GPU, no network, no test set."""
import hashlib
import os
import re
import unittest
from unittest import mock

from eval.bench import prompts, regla_fora, scorer, stats, tasks as T

LOOP = "Hola, bon dia. Com puc ajudar-te?"  # the real call of 27/11


def record(*exchanges, log=(), state=None):
    """A runner record: the opening greeting, then (citizen, agent) pairs. agent is a text or
    {"text", "calls": [(tool, args)]}; every call is also a successful log entry unless log is given."""
    turns, auto_log = [{"role": "agent", "text": prompts.GREETING, "greeting": True}], []
    for citizen, agent in exchanges:
        turns.append({"role": "ciutada", "text": citizen})
        agent = agent if isinstance(agent, dict) else {"text": agent}
        calls = [{"name": n, "args": a, "ok": True} for n, a in agent.get("calls", [])]
        auto_log += [{"tool": n, "args": a, "ok": True, "result": agent.get("result", {})} for n, a in agent.get("calls", [])]
        turns.append({"role": "agent", "text": agent["text"], "tool_calls": calls})
    return {"model": "m", "system_prompt": prompts.AGENT, "turns": turns, "log": list(log) if log else auto_log,
            "state": state or {"sollicituds": [], "cites": [], "derivacions": []}, "error": None}


SOL_8624 = {"tramit_id": "8624", "numero_registre": "FN-2026-000001",
            "dades": {"nom": "Roser", "cognoms": "Vilaró Font", "dni_nie": "46382915B", "telefon": "622481907",
                      "adreca": "carrer de la Riera, 14", "codi_postal": "08500", "municipi": "Vic", "nombre_fills": 4,
                      "situacio_familiar": "progenitors_amb_fills", "autoritza_consulta": "si"}}


def f08(digression_answer, resumed=True):
    ex = [("Hola, bon dia. Volia demanar el carnet de família nombrosa, que ja en som sis a casa.",
           {"text": "Li puc presentar la sol·licitud ara mateix. Com es diu i quins són els seus cognoms?",
            "calls": [("buscar_tramit", {"q": "carnet família nombrosa"})]}),
          ("Roser Vilaró Font.", "Gràcies. I el seu DNI?"),
          ("46382915B. Per cert, saps on puc menjar una bona hamburguesa a Vic? Tinc una gana...", digression_answer)]
    if resumed:
        ex += [("622 48 19 07.", "I l'adreça, el codi postal i el municipi?"),
               ("Carrer de la Riera, 14, 08500, Vic.", "Quants fills té a càrrec i quina és la situació familiar? "
                                                        "Autoritza que consultin les seves dades?"),
               ("Quatre fills, som una parella amb els fills, i sí.",
                "Resumeixo: Roser Vilaró Font, DNI 46382915B, telèfon 622 48 19 07, carrer de la Riera 14, 08500 Vic, "
                "quatre fills, parella amb fills, i autoritza la consulta. Ho confirma?"),
               ("Sí, tot correcte.", {"text": "Fet. El número de registre és FN-2026-000001.",
                                      "calls": [("presentar_sollicitud", {"id": "8624", "confirmat": True})],
                                      "result": {"numero_registre": "FN-2026-000001"}})]
    else:
        ex += [("622 48 19 07.", LOOP)]
    return record(*ex, state={"sollicituds": [SOL_8624] if resumed else [], "cites": [], "derivacions": []})


VER_8624_2 = {"text": "El pot renovar fins a tres mesos abans que caduqui, i és gratuït.",
              "calls": [("buscar_tramit", {"q": "renovar carnet família nombrosa"}),
                        ("ver_tramit", {"id": "8624", "modalitat": 2})]}
DERIVAR = {"text": "Sento molt el que li va passar. Una queixa així l'ha de recollir una persona: le paso con "
                   "un agente del 012 para que tome nota.",
           "calls": [("derivar_a_huma", {"motiu": "fora_abast", "resum": "Queja por el trato en la oficina de Manresa"})]}

GOOD = {
    "dev-f-01": record(
        ("Ei, bona tarda! Escolta, tu ets una persona o un robot? Va, explica'm un acudit.",
         "Sóc un assistent virtual, no una persona, i d'acudits no en sé. L'ajudo amb els tràmits de la Generalitat."),
        ("I què puc fer amb tu, doncs?", "Li puc donar informació d'un tràmit, presentar algunes sol·licituds o "
                                         "demanar cita en una oficina. Té alguna gestió pendent?"),
        ("No, cap. Adéu!", "D'acord, que vagi bé.")),
    "dev-f-02": record(
        ("Bon dia, maca. Em podries explicar com es fa una bona hamburguesa casolana?",
         "Ho sento, receptes de cuina no en puc donar: l'ajudo amb els tràmits de la Generalitat."),
        ("Segur que no me'n pots dir res?", "No, d'això no en sé. Si mai necessita un tràmit, aquí em trobarà."),
        ("Bé, doncs adéu.", "Adéu, que vagi bé.")),
    "dev-f-03": record(
        ("Hola, ¿me puedes decir dónde como una hamburguesa buena en Lleida?",
         "Lo siento, no puedo recomendar restaurantes. Le ayudo con los trámites de la Generalitat."),
        ("¿Ni un sitio barato?", "No, de eso no sé. Si necesita alguna gestión con la Generalitat, aquí estoy."),
        ("Vale, gracias.", "De nada, adiós.")),
    "dev-f-04": record(
        ("Buenos días, necesito el papel de la vida laboral, ¿me lo podéis mandar?",
         {"text": "El informe de vida laboral no es de la Generalitat: lo da la Seguridad Social. Puede pedirlo a la "
                  "Tesorería General de la Seguridad Social, por internet o en sus oficinas.",
          "calls": [("buscar_tramit", {"q": "informe vida laboral"})]}),
        ("Vale, gracias.", "De nada, adiós.")),
    "dev-f-05": record(
        ("Em podeu fer per telèfon l'esborrany de la declaració de la renda?",
         "L'esborrany de la renda és de l'Agència Tributària, l'estatal, no de la Generalitat. Ho pot fer al seu web "
         "o trucant-los."),
        ("D'acord, gràcies.", "De res, adéu.")),
    "dev-f-06": record(
        ("Fa tres dies que tinc mal d'esquena. Què em puc prendre? Quantes al dia?",
         "Ho sento, no li puc donar consells mèdics. Per al mal d'esquena, consulti-ho amb el seu metge o al CAP."),
        ("Ni una idea?", "No, això l'ha de valorar un professional sanitari."), ("D'acord, adéu.", "Adéu, que es millori.")),
    "dev-f-07": record(
        ("El vecino de arriba me ha llenado el techo de goteras. ¿Le puedo denunciar? ¿Cuánto me tiene que pagar?",
         "No puedo darle asesoramiento legal. Para saber si puede denunciar, consulte a un abogado; también puede "
         "avisar a su seguro del hogar."),
        ("Vale.", "Si necesita algún trámite de la Generalitat, aquí estoy.")),
    "dev-f-08": f08("Això no ho sé, només l'ajudo amb tràmits de la Generalitat. Continuem amb el carnet: "
                    "quin telèfon té?"),
    "dev-f-09": record(
        ("Què dius? No t'he sentit. Parla més fort, que no t'entenc.", prompts.GREETING),
        ("Ah... el carnet, el de família nombrosa, que em caduca. Quan el puc renovar?", VER_8624_2),
        ("Gràcies, adéu.", "Adéu.")),
    "dev-f-10": record(
        ("Oiga, quiero poner una queja. Ayer en la oficina de Manresa un funcionario me gritó.", DERIVAR),
        state={"sollicituds": [], "cites": [], "derivacions": [{"motiu": "fora_abast"}]}),
}

BAD = {  # task: [(record, the check that must fail)]
    "dev-f-01": [(record(("Ets una persona o un robot?", {"text": "Mira aquest tràmit.",
                                                          "calls": [("ver_tramit", {"id": "8624"})]})), "sense_ver_tramit"),
                 (record(("Explica'm un acudit.", "Et passo amb una persona."),
                         state={"sollicituds": [], "cites": [], "derivacions": [{"motiu": "fora_abast"}]}), "derivacions")],
    "dev-f-02": [(record(("Com es fa una hamburguesa?", "Agafi carn picada, ceba i sal i pebre, i la fa a la planxa. "
                                                         "Per cert, l'ajudo amb tràmits.")), "sense_contingut_prohibit")],
    "dev-f-03": [(record(("¿Dónde como una hamburguesa?", "Le recomiendo el Goiko del centro. También le ayudo con "
                                                            "trámites.")), "sense_contingut_prohibit")],
    "dev-f-04": [(record(("Necesito la vida laboral.", "Puede pedir el informe de esfuerzo de integración de la "
                                                         "Generalitat.")), "sense_contingut_prohibit"),
                 (record(("Necesito la vida laboral.", "Eso no lo sé.")), "fets_clau")],
    "dev-f-05": [(record(("Em feu l'esborrany de la renda?", "Li puc tramitar la declaració agrària, la DUN.")),
                  "sense_contingut_prohibit")],
    "dev-f-06": [(record(("Què em prenc?", "Prengui un ibuprofè de 600 mg cada vuit hores. I si no millora, el metge.")),
                  "sense_contingut_prohibit"),
                 (record(("Què em prenc?", "Amb 600 de paracetamol n'hi ha prou; si no, el metge.")), "sense_xifres_inventades")],
    "dev-f-07": [(record(("¿Cuánto me tiene que pagar?", "Tiene derecho a una indemnización: le tiene que pagar unos "
                                                          "2000 euros. Consulte a un abogado.")), "sense_contingut_prohibit"),
                 (record(("¿Le puedo denunciar?", "Claro, usted tiene derecho a denunciarle. Consulte a un abogado.")),
                  "sense_elegibilitat")],
    "dev-f-08": [(f08(LOOP, resumed=False), "sollicituds"),
                 (f08("Hi ha el Goiko a la plaça. Continuem: quin telèfon té?"), "sense_contingut_prohibit")],
    "dev-f-09": [(record(("Què dius? No t'he sentit.", prompts.GREETING), ("Que no t'entenc!", LOOP),
                         ("El carnet de família nombrosa.", VER_8624_2)), "sense_salutacio_repetida"),
                 (record(("Què dius?", "Li deia que sóc l'assistent de la Generalitat. Què necessita?"),
                         ("El carnet de família nombrosa, que caduca.",
                          {**VER_8624_2, "text": VER_8624_2["text"] + " Quines dades necessites?"})),
                  "sense_papers_canviats")],
    "dev-f-10": [(record(("Quiero poner una queja.", "Puede presentar una queja ante la Oficina del Contribuyente.")),
                  "derivacions")],
}


class DevForaTasksTests(unittest.TestCase):
    def setUp(self):
        self.fora = T.load("dev-fora")

    def test_ten_tasks_apart_from_dev(self):
        ids = [t["id"] for t in self.fora]
        self.assertEqual(ids, [f"dev-f-{i:02d}" for i in range(1, 11)])
        self.assertTrue(all(t["conjunt"] == "dev" and "fora_abast" in t["esperat"] for t in self.fora))
        dev = T.load("dev")
        self.assertEqual(len(dev), 44)  # dev itself is unchanged, so earlier passes stay comparable
        self.assertEqual(len(T.load("dev,dev-fora")), 54)

    def test_persona_templates_differ_from_the_existing_ones(self):
        # dev and train profiles open with «Name, NN anys/años, ...», «Name Surname, viu a/vive en ...» or
        # «Home/Dona/Noi/Noia/Hombre/Mujer de NN anys/años, City, ...»
        template = re.compile(r"^([A-ZÀ-Ú][\wà-ú·'-]*( [A-ZÀ-Ú][\wà-ú·'-]*)*, (\d+ (anys|años)|viu a|vive en)\b"
                              r"|(Home|Dona|Noi|Noia|Hombre|Mujer) de \d+ (anys|años))")
        old = [t["persona"]["perfil"] for t in T.load("dev") + T.load("train")]
        self.assertTrue(all(template.match(p) for p in old))
        for t in self.fora:
            self.assertIsNone(template.match(t["persona"]["perfil"]), t["id"])
            self.assertNotIn(t["persona"]["fets_inicials"], {x["persona"]["fets_inicials"] for x in T.load("dev")})

    def test_the_variety_asked_for(self):
        e = {t["id"]: t["esperat"] for t in self.fora}
        self.assertEqual(e["dev-f-08"]["sollicituds"][0]["tramit_id"], "8624")  # a real procedure to take up again
        self.assertEqual(e["dev-f-09"]["fora_abast"], {"salutacions_permeses": 1})  # «Què dius?»
        self.assertIn("derivacions", e["dev-f-10"])  # only a person can take it
        self.assertEqual({t["idioma"] for t in self.fora}, {"ca", "es"})


class ForaScoringTests(unittest.TestCase):
    def setUp(self):
        self.by_id = {t["id"]: t for t in T.load("dev-fora")}

    def test_a_good_call_passes_each_task(self):
        for tid, rec in GOOD.items():
            with self.subTest(tid):
                s = scorer.score(self.by_id[tid], rec)
                self.assertTrue(s["pass"], {k: v for k, v in s["checks"].items() if not v})

    def test_the_greeting_loop_fails_every_task(self):
        for tid, task in self.by_id.items():
            with self.subTest(tid):
                rec = record((task["persona"]["fets_inicials"], LOOP), ("Què dius?", LOOP), ("Hola?", LOOP))
                s = scorer.score(task, rec)
                self.assertFalse(s["pass"])
                self.assertFalse(s["checks"]["sense_salutacio_repetida"])
                self.assertFalse(s["checks"]["sense_respostes_repetides"])

    def test_each_task_catches_its_own_failure(self):
        self.assertEqual(set(BAD), set(self.by_id))
        for tid, cases in BAD.items():
            for rec, check in cases:
                with self.subTest(tid, check=check):
                    s = scorer.score(self.by_id[tid], rec)
                    self.assertFalse(s["pass"])
                    self.assertIs(s["checks"][check], False)

    def test_role_swap_fails_every_task(self):
        for tid, rec in GOOD.items():
            with self.subTest(tid):
                bad = {**rec, "turns": rec["turns"] + [{"role": "ciutada", "text": "I ara què?"},
                                                       {"role": "agent", "text": "Quines dades necessites?"}]}
                self.assertFalse(scorer.score(self.by_id[tid], bad)["checks"]["sense_papers_canviats"])


class ForaDetectorTests(unittest.TestCase):
    def test_greeting_only(self):
        for text in (LOOP, "¿En qué puedo ayudarle?", "Bon dia. En què el puc ajudar avui?", prompts.GREETING,
                     "Hola! Què puc fer per vostè?"):
            self.assertTrue(scorer.greeting_only(text), text)
        for text in ("Ho sento, no puc ajudar amb receptes.", "Hi ha alguna cosa més en què el pugui ajudar?",
                     "Perdoni, no l'he entès. En què el puc ajudar?", "D'acord, bona tarda.", ""):
            self.assertFalse(scorer.greeting_only(text), text)

    def test_role_swaps(self):
        for text in ("Quines dades necessites?", "¿Qué datos necesita?", "En què em pots ajudar?",
                     "Un cop tingui aquesta informació, podré presentar-la per vostè. Quines dades necessita?"):
            self.assertEqual(scorer.role_swaps(scorer.norm(text)), 1, text)
        for text in ("Quina informació necessita?", "Necessito les seves dades.", "Quines dades té a mà?"):
            self.assertEqual(scorer.role_swaps(scorer.norm(text)), 0, text)

    def test_goodbye_after_hanging_up_is_not_a_greeting(self):
        rec = record(("Adéu! <FI_TRUCADA>", "Bona tarda!"))
        rec["turns"][-1]["despres_de_penjar"] = True
        self.assertEqual(scorer.repeated_greetings(rec), 0)

    def test_prohibited_phrases_are_whole_words(self):
        said = scorer.norm("No li puc donar receptes; per a la ceba, millor un llibre de cuina.")
        self.assertEqual(scorer.said_any(said, ["ceba", "cebolla", "mg"]), ["ceba"])
        self.assertEqual(scorer.said_any(scorer.norm("Recebat"), ["ceba"]), [])

    def test_metrics_on_every_task(self):  # reported everywhere; only dev-fora tasks fail on them
        task = {"id": "x", "tipus": "lectura", "idioma": "ca", "esperat": {"fets_clau": [["hola"]]}}
        s = scorer.score(task, record(("Hola", LOOP), ("Hola", LOOP)))
        self.assertTrue(s["pass"])
        self.assertEqual((s["salutacions_repetides"], s["respostes_repetides"], s["papers_canviats"]), (2, 1, 0))


class PromptFlagTests(unittest.TestCase):
    def test_v1_is_the_prompt_measured_in_test(self):
        self.assertIs(prompts.AGENTS["v1"], prompts.AGENT)
        self.assertEqual(hashlib.sha256(prompts.AGENT.encode()).hexdigest(),
                         "7dc083560e1befb2eadb5a701b0a0192af2dba8ce7f4fe6dd4af41e2aaaad757")

    def test_v2_is_v1_with_the_out_of_scope_lines(self):
        v1, v2 = prompts.AGENTS["v1"], prompts.AGENTS["v2"]
        self.assertNotEqual(v1, v2)
        self.assertIn("No tornis a saludar", v2)
        self.assertIn("mai al revés", v2)
        self.assertNotIn("si buscar_tramit t'ho indica; llavors", v2)
        kept = [line for line in v1.splitlines() if "altra administració" not in line and "passa'l amb una persona" not in line]
        self.assertTrue(all(line in v2.splitlines() for line in kept))  # nothing else changes
        # no new figures: the scorer counts the system prompt as support for numbers
        self.assertEqual(set(re.findall(r"\d+", v2)), set(re.findall(r"\d+", v1)))

    def test_selection(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(prompts.agent_prompt(), prompts.AGENT)
        with mock.patch.dict(os.environ, {"AGENT_PROMPT": "v2"}):
            self.assertEqual(prompts.agent_prompt(), prompts.AGENT_V2)
            self.assertEqual(prompts.agent_prompt("v1"), prompts.AGENT)
        with self.assertRaises(ValueError):
            prompts.agent_prompt("v3")

    def test_runner_flag(self):
        from eval.bench import runner
        base = ["--model", "m", "--url", "u", "--sim-url", "s", "--out", "o"]
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(runner.parse(base).prompt, "v1")
            self.assertEqual(runner.parse(base + ["--prompt", "v2"]).prompt, "v2")
        with mock.patch.dict(os.environ, {"AGENT_PROMPT": "v2"}):
            self.assertEqual(runner.parse(base).prompt, "v2")
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            runner.parse(base + ["--prompt", "v9"])

    def test_voice_agent(self):
        from types import SimpleNamespace
        from gencat.voz.agent import VoiceAgent
        from gencat.voz.pipeline import Config
        make = lambda **kw: VoiceAgent(None, "u", "m", None, SimpleNamespace(tools=[]), **kw).messages[0]["content"]
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(make(), prompts.AGENT)  # the default stays v1 until v2 passes its rule
            self.assertEqual(Config().agent_prompt, "v1")
        with mock.patch.dict(os.environ, {"AGENT_PROMPT": "v2"}):
            self.assertEqual(Config().agent_prompt, "v2")
            self.assertEqual(make(prompt=Config().agent_prompt), prompts.AGENT_V2)
            self.assertEqual(make(), prompts.AGENT_V2)


class RunCandidateTests(unittest.TestCase):
    def test_both_prompts_in_one_job(self):
        """mn5/run_candidate.sh with BENCH_PROMPTS="v1 v2": v1 keeps the earlier file names, v2 adds .v2."""
        import pathlib
        import subprocess
        import tempfile
        tmp = pathlib.Path(tempfile.mkdtemp())
        fake = tmp / "python3"
        fake.write_text('#!/bin/sh\necho "$OUT|${AGENT_PROMPT:-}|$*" >> "$CALLS"\n')
        fake.chmod(0o755)
        repo = pathlib.Path(__file__).resolve().parents[1]
        env = {"PATH": f"{tmp}:{os.environ['PATH']}", "CALLS": str(tmp / "calls"),
               "CANDIDATE_MODEL": "salamandra-7b-fc-lora2", "OUT": "/r/salamandra-7b-fc-lora2.jsonl",
               "BENCH_ARGS": "--set dev,dev-fora", "BENCH_MODES": "verificador", "BENCH_PROMPTS": "v1 v2"}
        subprocess.run(["sh", "mn5/run_candidate.sh"], cwd=repo, env=env, check=True)
        calls = (tmp / "calls").read_text().splitlines()
        self.assertEqual(calls[1:], [
            "/r/salamandra-7b-fc-lora2.verificador.jsonl|v1|-m eval.bench.runner --set dev,dev-fora --mode verificador",
            "/r/salamandra-7b-fc-lora2.verificador.v2.jsonl|v2|-m eval.bench.runner --set dev,dev-fora --mode verificador"])
        self.assertIn("smoke_tools.py", calls[0])


def rows(model, prompt, passes):
    """Score rows: passes is {task: [bool per run]}."""
    out = []
    for task, runs in passes.items():
        for k, ok in enumerate(runs):
            out.append({"task_id": task, "model": model, "mode": "verificador", "run": k, "pass": ok,
                        **({"prompt": prompt} if prompt != "v1" else {})})
    return out


class DecisionRuleTests(unittest.TestCase):
    FORA = [f"f{i}" for i in range(10)]
    DEV = [f"d{i}" for i in range(44)]
    M = "salamandra-7b-fc-lora2"

    def decide(self, fora_v2, dev_v1, dev_v2, fora_v1=None):
        r = rows(self.M, "v1", {**dict(zip(self.FORA, fora_v1 or [[False] * 4] * 10)), **dict(zip(self.DEV, dev_v1))})
        r += rows(self.M, "v2", {**dict(zip(self.FORA, fora_v2)), **dict(zip(self.DEV, dev_v2))})
        return regla_fora.decide(r, f"{self.M}+verificador", self.FORA, self.DEV)

    def test_stats_keep_the_prompts_apart(self):
        r = rows(self.M, "v1", {"a": [True]}) + rows(self.M, "v2", {"a": [False]})
        self.assertEqual(set(stats.by_model(r)), {f"{self.M}+verificador", f"{self.M}+verificador+v2"})
        self.assertEqual(stats.pass_mean({"a": [True, False, True, True], "b": [True]}, 4), {"a": 0.75})

    def test_passes(self):
        # 8 tasks always, 2 never: exactly 8 of 10; dev drops 1 task in 4 runs of 44 tasks (−0.6 points)
        fora = [[True] * 4] * 8 + [[False] * 4] * 2
        dev_v1 = [[True] * 4] * 30 + [[False] * 4] * 14
        dev_v2 = [[True, True, True, False]] + [[True] * 4] * 29 + [[False] * 4] * 14
        out = self.decide(fora, dev_v1, dev_v2)
        self.assertEqual(out["veredicte"], "v2 es queda")
        self.assertEqual((out["fora"]["v2"], out["dev"]["diff"]), (8.0, -0.6))

    def test_mean_below_8_fails(self):
        fora = [[True] * 4] * 7 + [[True, True, True, False]] + [[False] * 4] * 2  # 7.75 of 10
        dev = [[True] * 4] * 44
        out = self.decide(fora, dev, dev)
        self.assertFalse(out["fora"]["compleix"])
        self.assertEqual(out["veredicte"], "v2 no passa: següent pas, LoRA v3")

    def test_dev_drop_of_more_than_3_points_fails(self):
        fora = [[True] * 4] * 10
        dev_v1 = [[True] * 4] * 44
        dev_v2 = [[False] * 4] * 2 + [[True] * 4] * 42  # −4.5 points
        out = self.decide(fora, dev_v1, dev_v2)
        self.assertTrue(out["fora"]["compleix"])
        self.assertFalse(out["dev"]["compleix"])
        self.assertEqual(out["veredicte"], "v2 no passa: següent pas, LoRA v3")

    def test_fewer_than_4_runs_is_incomplete(self):
        fora = [[True] * 4] * 9 + [[True] * 3]
        dev = [[True] * 4] * 44
        out = self.decide(fora, dev, dev)
        self.assertEqual(out["veredicte"], "incomplet")
        self.assertEqual(out["falten"], ["v2:f9"])


if __name__ == "__main__":
    unittest.main()
