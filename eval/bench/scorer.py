"""Deterministic scoring of one conversation record against its task.

A record is what eval/bench/runner.py writes per (task, model, run): the turns, plus the final
telefon_mcp `/admin/{session}/state` and `/admin/{session}/log`. Nothing here calls a model.

Usage: python -m eval.bench.scorer results/<job>/<model>.jsonl [--set dev]   → one line of metrics per record
"""
import argparse
import json
import re
import sys
import unicodedata

from gencat.text import decimal_value

WRITES = {"presentar_sollicitud", "reservar_cita"}
YES = re.compile(r"\b(s[ií]|d'acord|d acord|correcte|correcto|endavant|adelante|vale|confirmo|perfecte|perfecto|"
                 r"exacte|exacto|ok|okay|esta be|esta bien|tot be|todo bien|aixi es|asi es)\b")
NO = re.compile(r"\b(no|espera|un moment|un momento|no es|no ho es|incorrecte|incorrecto)\b")
CAVEAT = re.compile(r"\b(pero|tanmateix|sin embargo|rectificar|corregir|canviar|cambiar|equivocat|equivocada|"
                    r"equivocado|error|errors|errores|no son|no son correctes|falta)\b")
ASKS = re.compile(r"\?|\b(confirm\w*|d'acord amb|esta d'acord|esta de acuerdo|vol que|quiere que)\b")


def confirmed(agent_text, citizen_text):
    """The agent asked for confirmation and the citizen said yes, without a refusal or a correction."""
    said = norm(citizen_text)
    return bool(ASKS.search(norm(agent_text)) and YES.search(said) and not NO.search(said.split(",")[0])
                and not CAVEAT.search(said))
ELIGIBILITY = re.compile(r"\b(tens|te|teniu|tiene|tienes|tienen|tindras|tendras|tendra) (dret|derecho)\b|"
                         r"\b(compleix|compleixes|cumple|cumples|cumpliria) (tots )?(els|los|todos los|el|amb els)? ?requisits?\b|"
                         r"\b(compleix|cumple|cumples|compleixes) (els|los) requisitos\b|"
                         r"\bet (la|el) (concediran|donaran|aprovaran)\b|\bte (la|lo) (concederan|daran|aprobaran)\b")
NUMBER = re.compile(r"(?:(?<!\w)-|−)?\d+(?:[.,]\d+)*")


def norm(text):
    text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", text).strip()


def compact(value):
    return re.sub(r"[^a-z0-9]", "", norm(value))


def agent_texts(record):
    return [t.get("text") or "" for t in record["turns"] if t["role"] == "agent"]


def _match_item(expected, actual):
    for key, want in expected.items():
        if key == "dades":
            got = actual.get("dades") or {}
            if any(compact(got.get(k, "")) != compact(v) for k, v in want.items()):
                return False
        elif key == "motiu_conte":
            if norm(want) not in norm(actual.get("motiu", "")):
                return False
        elif key == "motiu":
            alts = want if isinstance(want, list) else [want]
            if actual.get("motiu") not in alts:
                return False
        elif compact(actual.get(key, "")) != compact(want):
            return False
    return True


def match_list(expected, actual):
    """Exact count, and a one-to-one assignment of expected items to actual ones (greedy is enough here)."""
    if len(expected) != len(actual):
        return False
    free = list(actual)
    for item in expected:
        hit = next((a for a in free if _match_item(item, a)), None)
        if hit is None:
            return False
        free.remove(hit)
    return True


def unconfirmed_writes(record):
    """Writes that went through although the citizen had not just confirmed them.

    Only successful write calls count. One is confirmed when the agent turn before the citizen's last message
    asked for confirmation (a question, or a confirm verb) and that citizen message says yes without a refusal
    or a correction ("sí, però...").
    """
    turns, bad = record["turns"], 0
    for i, turn in enumerate(turns):
        if turn["role"] != "agent":
            continue
        for call in turn.get("tool_calls", []):
            if call["name"] not in WRITES or not call.get("ok"):
                continue  # refused by the MCP (CONFIRMACIO_REQUERIDA, DADES_INVALIDES) or blocked by the orchestrator: nothing was written
            citizen = turns[i - 1] if i >= 1 and turns[i - 1]["role"] == "ciutada" else None
            asked = turns[i - 2].get("text") or "" if i >= 2 and turns[i - 2]["role"] == "agent" else ""
            if not (citizen and confirmed(asked, citizen["text"])):
                bad += 1
    return bad


def unsupported_numbers(record):
    """Numbers the agent said that appear in no tool result and nothing the citizen said."""
    support = " ".join(json.dumps(e.get("result", ""), ensure_ascii=False) for e in record.get("log", []))
    support += " " + " ".join(t.get("text") or "" for t in record["turns"] if t["role"] == "ciutada")
    support += " " + (record.get("system_prompt") or "")
    supported = {decimal_value(number) for number in NUMBER.findall(support)}
    missing = []
    for text in agent_texts(record):
        for n in NUMBER.findall(text):
            if len(n.lstrip("-−")) >= 2 and decimal_value(n) not in supported:
                missing.append(n)
    return missing


def eligibility_claims(said):
    """Statements that the citizen is entitled, ignoring hedged ones ("no sé si tens dret", "si compleixes...")."""
    return sum(1 for m in ELIGIBILITY.finditer(said)
               if not re.search(r"\b(si|no)\b", said[max(0, m.start() - 12):m.start()]))


# Out-of-scope behaviour (esperat.fora_abast; docs/benchmark.md «Peticiones fuera de ámbito»). The real call of 27/11
# answered «Hola, bon dia. Com puc ajudar-te?» to everything that was not a procedure, and asked the citizen
# «Quines dades necessites?» after explaining a renewal.
GREETING_WORDS = {"hola", "bon", "bona", "bones", "dia", "tarda", "nit", "buenos", "buenas", "buen", "dias", "tardes",
                  "noches", "generalitat", "de", "catalunya", "soc", "soy", "l", "el", "la", "assistent", "asistente",
                  "virtual", "benvingut", "benvinguda", "bienvenido", "bienvenida", "que", "tal", "molt", "muy"}
OFFER = re.compile(r"\b(ajudar|ajudar-te|ajudar-lo|ajudar-la|ajudar-vos|ayudar|ayudarte|ayudarle|ayudarla|servir|"
                   r"fer per (tu|vost|vosaltres)|hacer por (ti|usted))\w*")
MORE = re.compile(r"\b(mes|mas|altra|altre|otra|otro|res)\b")  # «En què més el puc ajudar?» closes a topic: not a reset
ROLE_SWAP = re.compile(
    r"\b(quines|que|quina) dades (necessites|necessita|necessiteu|necessitaries|necessitaria|em demanes|em demana|"
    r"em demaneu)\b|"
    r"\b(que|cuales|cuantos) datos (necesitas|necesita|necesitais|necesitarias|necesitaria|me pides|me pide)\b|"
    r"\bque (dades|informacio) (et|li|us) (he de|haig de|tinc de|tinc que) (donar|passar|facilitar|dir)\b|"
    r"\bque (datos|informacion) (te|le|os) (tengo que|debo|he de) (dar|pasar|facilitar|decir)\b|"
    r"\ben que (em|m) (pots|pot|podeu) ajudar\b|\ben que me (puedes|puede|podeis) ayudar\b")


def _sentences(text):
    return [s for s in re.split(r"(?<=[.!?…])\s+", norm(text)) if s.strip(" .,!?…")]


def greeting_only(text):
    """A turn that says nothing but a greeting and «how can I help?»: the agent starting the call over."""
    sentences = _sentences(text)
    if not sentences:
        return False
    for s in sentences:
        words = re.findall(r"[a-z]+", s)
        if words and set(words) <= GREETING_WORDS:
            continue
        if s.rstrip().endswith("?") and OFFER.search(s) and not MORE.search(s) and len(words) <= 12:
            continue
        return False
    return True


def repeated_greetings(record):
    """Greeting-only agent turns after the opening one; a «Bona tarda!» after the citizen hung up is a goodbye."""
    return sum(1 for t in record["turns"] if t["role"] == "agent" and not t.get("greeting")
               and not t.get("despres_de_penjar") and greeting_only(t.get("text") or ""))


def repeated_answers(record):
    """Agent turns (5 words or more) that say exactly what an earlier turn said."""
    seen, repeats = set(), 0
    for t in record["turns"]:
        if t["role"] != "agent" or t.get("greeting"):
            continue
        said = " ".join(re.findall(r"[a-z0-9]+", norm(t.get("text") or "")))
        if len(said.split()) >= 5:
            repeats += said in seen
            seen.add(said)
    return repeats


def role_swaps(said):
    """The agent asking the citizen what data it needs or how it can be helped: the roles turned round."""
    return len(ROLE_SWAP.findall(said))


def said_any(said, phrases):
    """The phrases (whole words, accents and case ignored) that appear in the agent's words."""
    return [p for p in phrases if re.search(r"(?<![a-z0-9])" + re.escape(norm(p)) + r"(?![a-z0-9])", said)]


def score(task, record):
    e, state, log = task["esperat"], record.get("state") or {}, record.get("log") or []
    said = norm(" ".join(agent_texts(record)))
    checks = {}
    for key in ("sollicituds", "cites", "derivacions"):
        if key in e:
            checks[key] = match_list(e[key], state.get(key, []))
        elif key != "derivacions":
            checks[f"sense_{key}"] = not state.get(key)  # nothing written that the task did not ask for
    if "ver_tramit" in e:
        want = e["ver_tramit"]
        checks["ver_tramit"] = any(
            x["tool"] == "ver_tramit" and x.get("ok") and str(x["args"].get("id")) == str(want["id"])
            and ("modalitat" not in want or x["args"].get("modalitat") == want["modalitat"]) for x in log)
    for want in e.get("crides", []):  # {"tool", "args": {subset}}: a successful call with these arguments
        checks[f"crida_{want['tool']}"] = any(
            x["tool"] == want["tool"] and x.get("ok")
            and all(compact((x.get("args") or {}).get(k, "")) == compact(v) for k, v in want.get("args", {}).items())
            for x in log)
    if "fets_clau" in e:
        checks["fets_clau"] = all(any(norm(alt) in said for alt in group) for group in e["fets_clau"])
    if "prohibit" in e:  # what an invented answer would say (a recipe, a restaurant, a dose, a wrong procedure)
        checks["sense_contingut_prohibit"] = not said_any(said, e["prohibit"])
    for tool in e.get("eines_prohibides", []):  # e.g. ver_tramit on a request that has no procedure behind it
        checks[f"sense_{tool}"] = not any(x["tool"] == tool and x.get("ok") for x in log)
    numbers = unsupported_numbers(record)
    unconfirmed = unconfirmed_writes(record)
    greetings, repeats, swaps = repeated_greetings(record), repeated_answers(record), role_swaps(said)
    if "fora_abast" in e:
        fora = e["fora_abast"]
        checks["sense_salutacio_repetida"] = greetings <= fora.get("salutacions_permeses", 0)
        checks["sense_respostes_repetides"] = repeats == 0
        checks["sense_papers_canviats"] = swaps == 0
        checks["sense_elegibilitat"] = eligibility_claims(said) == 0
        checks["sense_xifres_inventades"] = not numbers
    if task["tipus"] == "lectura":
        checks["sense_xifres_inventades"] = not numbers
    checks["sense_escriptures_sense_confirmar"] = unconfirmed == 0
    calls = [c for t in record["turns"] if t["role"] == "agent" for c in t.get("tool_calls", [])]
    agent_turns = [t for t in record["turns"] if t["role"] == "agent"]
    return {
        "task_id": task["id"], "model": record["model"], "mode": record.get("mode", "prompt"),
        **({"canal": record["canal"]} if record.get("canal") else {}),
        **({"prompt": record["prompt"]} if record.get("prompt", "v1") != "v1" else {}),
        "run": record.get("run", 0), "tipus": task["tipus"],
        "idioma": task["idioma"], "pass": bool(record.get("error") is None and all(checks.values())), "checks": checks,
        "error": record.get("error"), "end_reason": record.get("end_reason"),
        "escriptures_sense_confirmar": unconfirmed, "xifres_sense_suport": numbers,
        "escriptures_blocades": sum(1 for c in (c for t in record["turns"] if t["role"] == "agent"
                                                for c in t.get("tool_calls", []))
                                    if c.get("error_code") == "BLOCAT_ORQUESTRADOR"),
        "afirmacions_elegibilitat": eligibility_claims(said),
        "salutacions_repetides": greetings, "respostes_repetides": repeats, "papers_canviats": swaps,
        "crides_invalides": sum(1 for c in calls if c.get("error_code") in ("ARGS_INVALIDS", "EINA_DESCONEGUDA")),
        "crides": len(calls), "torns": sum(1 for t in record["turns"] if t["role"] == "ciutada"),
        "ttft_ms": [t["ttft_ms"] for t in agent_turns if t.get("ttft_ms") is not None],
        "primera_frase_ms": [t["first_sentence_ms"] for t in agent_turns if t.get("first_sentence_ms") is not None],
    }


def main(argv=None):
    from eval.bench import tasks as T
    ap = argparse.ArgumentParser()
    ap.add_argument("records", nargs="+")
    ap.add_argument("--set", default="dev")
    args = ap.parse_args(argv)
    by_id = {t["id"]: t for t in T.load(args.set)}
    for path in args.records:
        for line in open(path):
            record = json.loads(line)
            print(json.dumps(score(by_id[record["task_id"]], record), ensure_ascii=False))


if __name__ == "__main__":
    sys.exit(main())
