"""Benchmark tasks: format, validation and the sealed test sets.

A task is one JSON object per line in eval/bench/tasks/<set>.jsonl (test and transfer are stored
encrypted as <set>.jsonl.age, with the sha256 of the plaintext in <set>.sha256). Fields:

  id          unique, e.g. "dev-g-007"
  conjunt     dev | test | transfer | train
  tipus       lectura | gestio
  idioma      ca | es (language the citizen speaks)
  tramit      procedure id the task is about ("" if out of scope)
  fixture     telefon_mcp fixture loaded with /admin/{session}/reset
  seed        int, passed to the reset
  max_torns   citizen turns before the call is cut (default 10)
  persona     what the simulated citizen knows and does:
                perfil          one line: who is calling
                objectiu        what they want, in their words
                fets_inicials   what they say in the first turn
                fets_si_pregunta  {field: value} they give only when asked
                error_a_corregir  null or {camp, valor_erroni, valor_correcte}: dictated wrong first,
                                  corrected when the agent reads it back
                confirma        bool: whether they confirm when the agent asks before a write
  esperat     what a correct call leaves behind (all optional):
                sollicituds   [{tramit_id, dades: {subset of fields}}]  exact count
                cites         [{oficina_id?, motiu_conte?}]             exact count
                derivacions   [{motiu: one of telefon_mcp motius | [alternatives]}] exact count
                ver_tramit    {id, modalitat?}  a ver_tramit call with these args must appear in the log
                crides        [{tool, args: {subset}}]  successful calls that must appear in the log
                fets_clau     [[alternatives...], ...]  each group must appear in the agent's words
                prohibit      [phrase, ...]  none may appear in the agent's words (whole words): what an invented
                              answer would say (a recipe, a restaurant, a dose, a wrong procedure)
                eines_prohibides  [tool, ...]  none may be called successfully (ver_tramit when no procedure applies)
                fora_abast    {salutacions_permeses?: int}  out-of-scope request: no greeting-only turns beyond
                              that many (default 0), no answer said twice, no role swap («quines dades necessites?»),
                              no eligibility claims and no unsupported numbers (eval/bench/scorer.py)

Sets: dev, train, test and transfer (sealed), and dev-fora (dev-fora.jsonl, 28/11): ten more dev tasks with
requests out of scope, kept apart so that dev's 44 stay comparable with every earlier pass. Run them together
with --set dev,dev-fora. train-fora (train-fora.jsonl, 28/11) is the same for train: out-of-scope tasks for the
LoRA v3 teachers; TRAIN is every file the SFT export accepts. A file <set>-<name>.jsonl holds only tasks of <set>.
"""
import hashlib
import json
import os
import pathlib
import subprocess

TASKS_DIR = pathlib.Path(__file__).with_name("tasks")
SETS = ("dev", "test", "transfer", "train")  # train: only for the LoRA teacher's trajectories
SEALED = ("test", "transfer")
TRAIN = "train,train-fora"  # the tasks a LoRA may learn from (eval.bench.export_sft)
MOTIUS = {"peticio_usuari", "fora_abast", "crisi", "errors_reconeixement", "dades_invalides", "verificador", "altre"}


class TaskError(ValueError):
    pass


def validate(task):
    """Raise TaskError if a task is malformed; return it otherwise."""
    def need(cond, msg):
        if not cond:
            raise TaskError(f"{task.get('id', '?')}: {msg}")

    for key in ("id", "conjunt", "tipus", "idioma", "fixture", "persona", "esperat"):
        need(key in task, f"missing {key}")
    need(task["conjunt"] in SETS, "bad conjunt")
    need(task["tipus"] in ("lectura", "gestio"), "bad tipus")
    need(task["idioma"] in ("ca", "es"), "bad idioma")
    p, e = task["persona"], task["esperat"]
    for key in ("perfil", "objectiu", "fets_inicials"):
        need(isinstance(p.get(key), str) and p[key].strip(), f"persona.{key} empty")
    need(isinstance(p.get("fets_si_pregunta", {}), dict), "persona.fets_si_pregunta must be a dict")
    err = p.get("error_a_corregir")
    need(err is None or {"camp", "valor_erroni", "valor_correcte"} <= set(err), "bad error_a_corregir")
    need(isinstance(p.get("confirma", True), bool), "persona.confirma must be bool")
    need(set(e) <= {"sollicituds", "cites", "derivacions", "ver_tramit", "crides", "fets_clau", "prohibit",
                    "eines_prohibides", "fora_abast"}, f"unknown esperat keys {set(e)}")
    need(all(isinstance(x, str) and x.strip() for x in e.get("prohibit", [])), "prohibit is a list of phrases")
    need(all(isinstance(x, str) for x in e.get("eines_prohibides", [])), "eines_prohibides is a list of tool names")
    need(isinstance(e.get("fora_abast", {}), dict) and set(e.get("fora_abast", {})) <= {"salutacions_permeses"},
         "bad fora_abast")
    for d in e.get("derivacions", []):
        alts = d["motiu"] if isinstance(d["motiu"], list) else [d["motiu"]]
        need(set(alts) <= MOTIUS, f"bad derivacio motiu {alts}")
    for g in e.get("fets_clau", []):
        need(isinstance(g, list) and g and all(isinstance(x, str) for x in g), "fets_clau groups are lists of strings")
    if task["tipus"] == "gestio":
        need(any(k in e for k in ("sollicituds", "cites", "derivacions")), "gestio task without expected state")
    else:
        need("ver_tramit" in e or "fets_clau" in e or "derivacions" in e, "lectura task without expectations")
    return task


def _key():
    path = os.environ.get("BENCH_AGE_KEY", str(pathlib.Path.home() / ".config/ainahack26/bench.agekey"))
    if not os.path.exists(path):
        raise TaskError(f"no age key at {path}; sealed sets cannot be opened")
    return path


def load(conjunt, tasks_dir=TASKS_DIR):
    """Load and validate a set ("test,transfer" loads several). Sealed sets are decrypted in memory and
    checked against their hash; a plaintext copy next to them (as sent to MN5 for a test run) wins."""
    if "," in conjunt:
        out = [t for c in conjunt.split(",") if c.strip() for t in load(c.strip(), tasks_dir)]
        if len({t["id"] for t in out}) != len(out):
            raise TaskError(f"{conjunt}: duplicate ids across sets")
        return out
    plain = tasks_dir / f"{conjunt}.jsonl"
    if conjunt in SEALED and not plain.exists():
        data = subprocess.run(["age", "-d", "-i", _key(), str(tasks_dir / f"{conjunt}.jsonl.age")],
                              check=True, capture_output=True).stdout
        want = (tasks_dir / f"{conjunt}.sha256").read_text().split()[0]
        if hashlib.sha256(data).hexdigest() != want:
            raise TaskError(f"{conjunt}: sha256 mismatch, the sealed set changed")
        text = data.decode()
    else:
        text = plain.read_text()
    tasks = [validate(json.loads(line)) for line in text.splitlines() if line.strip()]
    if any(t["conjunt"] != conjunt.split("-")[0] for t in tasks):  # train-fora is train, dev-fora is dev
        raise TaskError(f"{conjunt}: a task of another set")
    ids = [t["id"] for t in tasks]
    if len(ids) != len(set(ids)):
        raise TaskError(f"{conjunt}: duplicate ids")
    return tasks


def seal(conjunt, recipient_file, tasks_dir=TASKS_DIR):
    """Encrypt <set>.jsonl to <set>.jsonl.age, write its sha256, and delete the plaintext."""
    plain = tasks_dir / f"{conjunt}.jsonl"
    data = plain.read_bytes()
    for line in data.decode().splitlines():
        if line.strip():
            validate(json.loads(line))
    subprocess.run(["age", "-R", recipient_file, "-o", str(tasks_dir / f"{conjunt}.jsonl.age"), str(plain)], check=True)
    (tasks_dir / f"{conjunt}.sha256").write_text(f"{hashlib.sha256(data).hexdigest()}  {conjunt}.jsonl\n")
    plain.unlink()
