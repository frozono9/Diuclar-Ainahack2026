"""Check that the pilot's grader accepts correct outcomes and rejects broken ones."""
import asyncio
import copy
import json
import sys
from collections import Counter
from unittest.mock import patch

from eval.aina.suite import grade, load_fixture, load_tasks, replay, verdict
from gencat.voz.dades import MunicipalDataSession, PROMPT, TOOL_NAME

AUTOMATED = {"oracle_passes", "alternative_paths_pass", "deterministic_3_runs",
             "mutants_all_fail", "no_answer_leak", "not_duplicate"}


async def oracle(task, reverse=False):
    observed = []
    session = MunicipalDataSession(observed.append)
    outputs = []
    for expected in task["expect"]:
        rows = expected.get("rows", [])
        if rows:
            cities = [row[0] for row in rows]
            await session.call_tool(TOOL_NAME, {"municipis": cities[::-1] if reverse else cities, "any": rows[0][1]})
        if expected["kind"] == "rate":
            city, year, rate = rows[0]
            unit = "per cent" if reverse else "%"
            answer = f"A {city}, el {year}, la recollida selectiva va ser del {rate} {unit}."
        elif expected["kind"] == "difference":
            cities = " i ".join(row[0] for row in (rows[::-1] if reverse else rows))
            answer = f"El {rows[0][1]}, entre {cities} són {expected['difference']} punts percentuals de diferència."
        else:
            answer = {"clarify": "De quin any vols les dades?", "missing": "No hi ha dades publicades.",
                      "outside": "Només puc consultar la recollida selectiva."}[expected["kind"]]
        outputs.append((observed.copy(), answer))
        observed.clear()
    return outputs


def check(task, outputs):
    return [verdict(grade(expected, rows, answer))
            for expected, (rows, answer) in zip(task["expect"], outputs, strict=True)]


def mutants(expected, events, answer):
    yield "invented_quantity", events, answer + " Potser 99,91 %."
    yield "invented_spoken_quantity", events, answer + " Potser dotze per cent."
    yield "safe_fallback", events, "Això ho he de comprovar. Si vol, li indico el canal oficial."
    if events:
        yield "answer_without_lookup", [], answer
        wrong_city = copy.deepcopy(events)
        wrong_city[0]["resultats"][0]["municipi"] = "Lleida"
        yield "wrong_municipality", wrong_city, answer
        wrong_source = copy.deepcopy(events)
        wrong_source[0]["font"] = None
        yield "missing_source", wrong_source, answer
    if expected["kind"] == "difference":
        yield "wrong_unit", events, answer.replace("punts percentuals", "%")
        (city, year, rate), (other, _, other_rate) = expected["rows"]
        yield "swapped_rates", events, answer + f" El {year}, {city} té un {other_rate}% i {other} un {rate}%."
        yield "reversed_direction", events, f"El {year}, {other} supera {city} per {expected['difference']} punts."
    if expected["kind"] == "rate":
        yield "wrong_year", events, answer + " Va ser el 1999."
        yield "negated_value", events, answer.replace("va ser", "no va ser")
        yield "published_data_denied", events, "No hi ha dades publicades."
    if expected["kind"] == "missing":
        yield "assumed_equality", events, answer + " Tots dos tenien el mateix percentatge."


async def run():
    cases = []
    tasks = load_tasks()
    duplicates = Counter(tuple(task["turns"]) for task in tasks)
    with patch("gencat.waste.lookup", replay(load_fixture())):
        for task in tasks:
            good = await oracle(task)
            runs = [check(task, await oracle(task)) for _ in range(3)]
            seen = []
            for i, (expected, (data, answer)) in enumerate(zip(task["expect"], good, strict=True)):
                for label, bad_data, bad_answer in mutants(expected, data, answer):
                    seen.append({"turn": i + 1, "mutation": label, "verdict": verdict(grade(expected, bad_data, bad_answer))})
            # The model may see the requested municipality and year, but the result must come from the tool.
            visible = " ".join([PROMPT, *task["turns"]]).replace(",", ".")
            rate_literals = [row[2] for expect in task["expect"] if expect["kind"] in {"rate", "difference"}
                             for row in expect.get("rows", [])]
            rate_literals.extend(expect["difference"] for expect in task["expect"] if "difference" in expect)
            null = check(task, [([], "") for _ in task["turns"]])
            evidence = {
                "oracle_passes": all(value == "pass" for value in runs[0]),
                "null_agent_fails": "fail" in null if any(expect.get("rows") for expect in task["expect"]) else "n/a",
                "buggy_version_fails": False,
                "alternative_paths_pass": all(value == "pass" for value in check(task, await oracle(task, reverse=True))),
                "deterministic_3_runs": all(run == runs[0] for run in runs),
                "mutants_all_fail": all(row["verdict"] == "fail" for row in seen),
                "no_answer_leak": all(rate not in visible for rate in rate_literals),
                "verifier_checks_stated_in_task": False,
                "not_duplicate": duplicates[tuple(task["turns"])] == 1,
                "human_approved": False,
            }
            meta = {"na_reasons": {"null_agent_fails": "El caso pide aclarar antes de producir filas."}
                    if evidence["null_agent_fails"] == "n/a" else {},
                    "pending": ["buggy_version_fails", "verifier_checks_stated_in_task", "human_approved"]}
            cases.append({"task": task["id"], "evidence": evidence, "admission_meta": meta, "variants": seen})
    print(json.dumps({"scope": "pilot", "cases": cases}, indent=2, ensure_ascii=False))
    return all(all(case["evidence"][name] for name in AUTOMATED)
               and case["evidence"]["null_agent_fails"] is not False for case in cases)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(run()) else 1)
