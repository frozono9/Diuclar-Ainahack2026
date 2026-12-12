"""Generate synthetic citizen conversations with labels known by construction.

For each fitxa we pick target (modalitat, pas) pairs ourselves, then ask a teacher LLM (any
OpenAI-compatible server, e.g. Nemotron-49B on MN5 via vLLM) only to *phrase* the citizen's message
and a short spoken answer grounded in that pas. The labels never come from the teacher.

  python -m gencat.synth --url http://localhost:8000/v1 --model teacher --workers 64
Output: data/build/synth.jsonl (resumable: fitxes already present are skipped).
"""
import argparse
import json
import random
import re
import threading
from collections import defaultdict
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from .catalog import BUILD
from .retrieve import load_catalog
from .text import clip

REGISTERS = [
    ("col·loquial", "català col·loquial i directe, com algú que truca al 012 sense saber el nom oficial del tràmit"),
    ("col·loquial", "català col·loquial, explicant breument la seva situació personal"),
    ("formal", "català correcte i una mica formal"),
    ("errors", "català de mòbil, amb alguna falta d'ortografia i sense accents"),
    ("castellà", "castellà col·loquial (la persona parla en castellà)"),
    ("barreja", "català amb alguna paraula en castellà, com es parla al carrer"),
]
STEP_HINT = {
    "sollicitar": "vol demanar-lo o començar-lo i no sap com",
    "estat": "ja l'ha presentat i vol saber com va",
    "documentacio": "vol saber quins papers o documents necessita",
    "requisits": "vol saber si compleix les condicions o qui ho pot demanar",
    "terminis": "vol saber fins quan o quan ho pot demanar",
    "pagament": "ha de pagar una taxa i no sap com",
    "aportar": "li han demanat més documents o li falta un paper i l'ha d'enviar",
    "recurs": "no està d'acord amb la resolució i vol reclamar",
    "resposta": "vol saber quan li contestaran o com rebrà la resposta",
    "informacio": "vol entendre què és i si li serveix",
}
FIELD_STEPS = {"documentacio": "documentacio", "requisits": "requisits", "terminis": "terminis"}

SYSTEM = ("detailed thinking off\nEts un expert en atenció ciutadana de la Generalitat de Catalunya i escrius "
          "dades d'entrenament realistes en català. Respon només amb JSON vàlid.")


def evidence(f, m, pas):
    """Text the answer must be grounded in."""
    if f["kind"] != "tramit":
        return f["que_es"]
    if pas in FIELD_STEPS:
        return m.get(FIELD_STEPS[pas]) or ""
    if pas == "informacio":
        return f["que_es"]
    step = next((p for p in m["passos"] if p["tipus"] == pas), None)
    if not step:
        return ""
    text = step["descripcio"] or " ".join(c.get("text", "") for c in step["canals"].values())
    return text


def targets(f, rng, n=4):
    pairs = []
    for m in f["modalitats"][:6]:
        for p in dict.fromkeys(p["tipus"] for p in m["passos"]):
            if p in STEP_HINT and evidence(f, m, p).strip():
                pairs.append((m["n"], p))
        for field, pas in FIELD_STEPS.items():
            if m.get(field):
                pairs.append((m["n"], pas))
    pairs.append((1, "informacio"))
    weights = {"sollicitar": 3, "estat": 2, "documentacio": 2, "requisits": 2, "informacio": 1}
    pairs = list(dict.fromkeys(pairs))
    rng.shuffle(pairs)
    pairs.sort(key=lambda x: -weights.get(x[1], 1) * rng.random())
    return pairs[:n]


def tramit_prompt(f, rng):
    picks = targets(f, rng)
    mods = {m["n"]: m for m in f["modalitats"]}
    items = []
    for i, (mn, pas) in enumerate(picks):
        reg = REGISTERS[rng.randrange(len(REGISTERS))]
        items.append({"i": i, "modalitat": f"{mn}) {mods[mn]['titol']}", "pas": pas, "registre": reg[0], "estil": reg[1],
                      "necessitat": STEP_HINT[pas], "informacio_per_respondre": clip(evidence(f, mods[mn], pas), 600)})
    desc = [f"TRÀMIT: {f['titol']}", f"Què és: {clip(f['que_es'], 400)}", f"A qui va dirigit: {clip(f['a_qui'], 200)}",
            "Modalitats: " + "; ".join(f"{m['n']}) {m['titol']}" for m in f["modalitats"][:6])]
    multi = len(f["modalitats"]) > 1
    follow = None
    if len(picks) >= 2 and picks[0][0] == picks[1][0]:
        follow = {"primer": 0, "segon": 1}
    task = {
        "consultes": [{"i": it["i"], "consulta": "…"} for it in items],
        **({"vaga": {"consulta": "…"}} if multi else {}),
        **({"seguiment": {"consulta_curta": "…"}} if follow else {}),
    }
    for it in items:
        it.pop("informacio_per_respondre", None)
    second = items[1]["necessitat"] if follow else ""
    instructions = f"""{chr(10).join(desc)}

Per a cada element de CASOS escriu "consulta": el PRIMER missatge d'una persona real que contacta l'atenció ciutadana i que {{necessitat}}, amb l'estil indicat. No comencis amb «I», «Entès» ni «D'acord». No copiïs el títol oficial: fes servir paraules del dia a dia. Entre 5 i 30 paraules. Ha de quedar clar de quin tràmit i de quina modalitat parla, i quina és la seva necessitat.
{'Afegeix "vaga": una consulta curta i ambigua sobre aquest tràmit que no deixi clar quina modalitat vol.' if multi else ''}
{f'Afegeix "seguiment": "consulta_curta" és el SEGON missatge de la persona, després que l\'agent li respongui el cas 0. Ara la persona {second}. Molt curt (3-12 paraules), sense repetir el nom del tràmit, en la llengua del cas 0.' if follow else ''}

CASOS:
{json.dumps(items, ensure_ascii=False, indent=1)}

Respon amb aquest JSON:
{json.dumps(task, ensure_ascii=False)}"""
    return instructions, {"items": items, "follow": follow, "multi": multi}


def card_prompt(card):
    return f"""FITXA: {card['titol']}
Informació: {card['que_es']}

Escriu 12 primers missatges reals i variats de persones que necessiten això (6 en català col·loquial, 2 en català formal, 2 en castellà, 2 amb faltes i sense accents), de 4 a 25 paraules.
Respon amb: {{"consultes": [{{"consulta": "…"}}]}}"""


OUT_OF_SCOPE = """Escriu 40 missatges variats que una persona podria enviar a l'assistent de tràmits de la Generalitat però que NO són cap tràmit públic: preguntes sobre empreses privades (factura de la llum, banc, companyia de mòbil, botigues en línia), consells personals, el temps, receptes, esports, salutacions o agraïments («gràcies», «hola», «bon dia»), i peticions de parlar amb una persona. Barreja català col·loquial, formal i castellà.
"tipus" és "fora_abast", "salutacio" o "persona".
Respon amb: {"missatges": [{"text": "…", "tipus": "…"}]}"""


# ---- stage 2: answers written by Salamandra (native Catalan), grounded in the gold evidence ----------
ANSWER_SYSTEM = ("Ets un agent d'atenció ciutadana de la Generalitat de Catalunya (012). Respons per telèfon: 1 o 2 frases "
                 "curtes i clares, sense enllaços, llistes ni markdown. "
                 "Fes servir només la INFORMACIÓ donada: no inventis xifres, terminis, webs ni documents. "
                 "No diguis mai si la persona té dret o no a una ajuda.")


SPANISH = re.compile(r"¿|ñ|\b(quiero|necesito|cómo|como puedo|dónde|donde|tengo|hola buenas|qué|puedo|para|el paro|mi|estoy|gracias)\b", re.I)


def lang_note(text, registre=None):
    spanish = registre == "castellà" or (registre is None and len(SPANISH.findall(text)) >= 2)
    return "\n\nResponde solo en castellano." if spanish else "\n\nRespon només en català."


def answer_tasks(rec, by_id):
    """(slot, user prompt) pairs for every answer a synth record needs."""
    out, f = rec.get("out") or {}, by_id.get(rec["id"])
    if not isinstance(out, dict) or f is None and rec["kind"] != "oos":
        return
    for key in ("consultes", "missatges"):
        out[key] = [c for c in out.get(key) or [] if isinstance(c, dict)]
    if not isinstance(out.get("vaga"), dict):
        out.pop("vaga", None)
    if rec["kind"] == "tramit":
        mods = {m["n"]: m for m in f["modalitats"]}
        items = {it["i"]: it for it in rec["meta"]["items"]}
        for c in out.get("consultes", []):
            it = items.get(c.get("i"))
            if not it or not c.get("consulta"):
                continue
            m = mods[int(it["modalitat"].split(")")[0])]
            info = clip(evidence(f, m, it["pas"]), 700)
            yield (f"c{it['i']}", f"INFORMACIÓ (tràmit «{f['titol']}», {m['titol'].lower()}): {info}\n\n"
                                 f"PERSONA: {c['consulta']}\n\nRespon el pas concret que ha de fer ara." + lang_note(c["consulta"], it["registre"]))
        vaga = out.get("vaga") or {}
        if vaga.get("consulta"):
            opts = "; ".join(m["titol"] for m in f["modalitats"][:6])
            yield ("vaga", f"Tràmit «{f['titol']}». Té aquestes opcions: {opts}.\n\nPERSONA: {vaga['consulta']}\n\n"
                           "No queda clar quina opció necessita. Fes-li UNA sola pregunta curta per saber-ho, sense llistar-les totes."
                           + lang_note(vaga["consulta"]))
    elif rec["kind"] == "card":
        extra = (f" Aquesta gestió no és de la Generalitat sinó de: {f['administracio']}. Explica-ho i digues on ha d'anar."
                 if f["kind"] == "altra_admin" else "")
        for i, c in enumerate(out.get("consultes", [])):
            if c.get("consulta"):
                yield (f"c{i}", f"INFORMACIÓ: {f['que_es']}{extra}\n\nPERSONA: {c['consulta']}" + lang_note(c["consulta"]))
    elif rec["kind"] == "oos":
        how = {"fora_abast": "No és cap tràmit públic: digues amablement que només pots ajudar amb tràmits i serveis de la Generalitat.",
               "salutacio": "Saluda o respon l'agraïment i pregunta en quin tràmit pots ajudar.",
               "persona": "Digues que el pots passar amb el 012, l'atenció ciutadana de la Generalitat."}
        for i, m in enumerate(out.get("missatges", [])):
            if m.get("text") and m.get("tipus") in how:
                yield (f"m{i}", f"INFORMACIÓ: {how[m['tipus']]}\n\nPERSONA: {m['text']}" + lang_note(m["text"]))


def answer(url, model, prompt):
    body = {"model": model, "temperature": 0.3, "max_tokens": 120,
            "messages": [{"role": "system", "content": ANSWER_SYSTEM}, {"role": "user", "content": prompt}]}
    req = urllib.request.Request(f"{url}/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json", "Authorization": "Bearer x"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.load(r)["choices"][0]["message"]["content"].strip()


def run_answers(args):
    by_id = {f["id"]: f for f in load_catalog()["fitxes"]}
    recs = [json.loads(l) for l in (BUILD / "synth.jsonl").read_text().splitlines() if l.strip()]
    tasks = [(ri, slot, p) for ri, rec in enumerate(recs) if "out" in rec for slot, p in answer_tasks(rec, by_id)]
    print(f"{len(tasks)} answers", flush=True)
    answers = defaultdict(dict)
    with ThreadPoolExecutor(args.workers) as pool:
        futs = {pool.submit(answer, args.url, args.model, p): (ri, slot) for ri, slot, p in tasks}
        for n, fut in enumerate(as_completed(futs), 1):
            ri, slot = futs[fut]
            try:
                answers[ri][slot] = fut.result()
            except Exception as e:  # noqa: BLE001
                answers[ri][slot] = None
            if n % 500 == 0:
                print(f"{n}/{len(tasks)}", flush=True)
    with (BUILD / "synth_answers.jsonl").open("w") as fh:
        for ri, rec in enumerate(recs):
            if "out" in rec:
                fh.write(json.dumps({**rec, "answers": answers.get(ri, {})}, ensure_ascii=False) + "\n")
    print("done")


def chat(url, model, prompt, max_tokens=1600, temperature=0.8):
    body = {"model": model, "temperature": temperature, "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"}}
    req = urllib.request.Request(f"{url}/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json", "Authorization": "Bearer x"})
    with urllib.request.urlopen(req, timeout=600) as r:
        text = json.load(r)["choices"][0]["message"]["content"]
    return json.loads(text[text.find("{"): text.rfind("}") + 1])


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--url", default="http://localhost:8000/v1")
    ap.add_argument("--model", default="teacher")
    ap.add_argument("--workers", type=int, default=64)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--answers", action="store_true", help="stage 2: write answers with --model (Salamandra)")
    args = ap.parse_args()
    if args.answers:
        return run_answers(args)
    fitxes = load_catalog()["fitxes"]
    out_path = BUILD / "synth.jsonl"
    done = set()
    if out_path.exists():
        done = {json.loads(l)["id"] for l in out_path.read_text().splitlines() if l.strip()}
    jobs = []
    for f in fitxes:
        if f["id"] in done:
            continue
        rng = random.Random(f"{args.seed}-{f['id']}")
        if f["kind"] == "tramit" and f["modalitats"]:
            prompt, meta = tramit_prompt(f, rng)
            jobs.append((f["id"], "tramit", prompt, meta))
        elif f["kind"] != "tramit":
            jobs.append((f["id"], "card", card_prompt(f), {}))
    for k in range(4):
        if f"OOS-{k}" not in done:
            jobs.append((f"OOS-{k}", "oos", OUT_OF_SCOPE, {}))
    if args.limit:
        jobs = jobs[: args.limit]
    lock = threading.Lock()
    print(f"{len(jobs)} jobs", flush=True)

    def run(job):
        fid, kind, prompt, meta = job
        for attempt in range(3):
            try:
                return {"id": fid, "kind": kind, "meta": meta,
                        "out": chat(args.url, args.model, prompt, temperature=0.9 if kind == "oos" else 0.8)}
            except Exception as e:  # noqa: BLE001 - teacher hiccups are retried, then skipped
                err = repr(e)
        return {"id": fid, "kind": kind, "meta": meta, "error": err}

    n = 0
    with ThreadPoolExecutor(args.workers) as pool, out_path.open("a") as out:
        for fut in as_completed(pool.submit(run, j) for j in jobs):
            rec = fut.result()
            with lock:
                out.write(json.dumps(rec, ensure_ascii=False) + "\n")
                out.flush()
            n += 1
            if n % 50 == 0:
                print(f"{n}/{len(jobs)}", flush=True)
    print("done")


if __name__ == "__main__":
    main()
