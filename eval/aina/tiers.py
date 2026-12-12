"""Publish the municipal benchmark by model tier from the last trial of each task/repetition."""
import argparse
import json
from collections import Counter, defaultdict
from html import escape
from pathlib import Path

from eval.aina.report import latest_trials, read_attempts
from eval.aina.suite import load_tasks

# Parameter counts are total parameters. An Aina alias without a named weights release is kept separate.
TIERS = {
    "Pesos publicats · fins a 10B": ("salamandra-7b-fc-lora2", "salamandra-7b-fc", "salamandra-7b-base",
                                     "prelude-9b", "prelude-9b+thinking"),
    "Pesos publicats · més de 10B": ("alia-40b", "alia-40b+thinking"),
    "Models tancats": ("gpt-6.2-astra", "gpt-6.2-sol", "claude-fable-5-2", "claude-haiku-5-5"),
    "Altres àlies de l’API Aina": ("glm5.3", "glm5.3-flash", "gemma4", "qwen3.6", "qwen4-35b-a3b",
                                   "deepseek-v4-flash"),
}
RATES_USD_M = {"gpt-6.2-astra": (8, 40), "gpt-6.2-sol": (2, 10),
               "claude-fable-5-2": (8, 40), "claude-haiku-5-5": (0.10, 0.50)}


def collect(folders, repetitions):
    runs = defaultdict(list)
    for folder in folders:
        by_model = defaultdict(list)
        for row in read_attempts(folder):
            by_model[row["profile"]].append(row)
        overlap = set(runs) & set(by_model)
        if overlap:
            raise ValueError(f"Supply a single run per profile: {overlap}")
        runs.update(by_model)
    tasks = {task["id"] for task in load_tasks()}
    planned = {(task, rep) for task in tasks for rep in range(1, repetitions + 1)}
    report = {}
    for model, attempts in runs.items():
        rows = latest_trials(attempts)
        if {(r["task"], r["trial"]) for r in rows} != planned:
            raise ValueError(f"Incomplete or unexpected trial set for {model}")
        counts = Counter(r["status"] for r in rows)
        turns = [t["agent"] for r in attempts for t in r["turns"]]
        complete = (bool(turns) and not any(r.get("execution_error") for r in attempts)
                    and all(t.get("tokens_in") and t.get("tokens_out")
                            and t["rounds"] == len(t.get("generation", [])) for t in turns))
        source_tokens = sum(t["tokens_in"] for t in turns)
        output_tokens = sum(t["tokens_out"] for t in turns)
        data = {"planned": len(planned), "status": dict(counts), "attempts": len(attempts),
                "tokens_in": source_tokens, "tokens_out": output_tokens}
        if complete and model in RATES_USD_M:
            i, o = RATES_USD_M[model]
            total = (source_tokens * i + output_tokens * o) / 1_000_000
            data.update(standard_uncached_usd=round(total, 8),
                        usd_per_attempt=round(total / len(attempts), 8),
                        usd_per_success=round(total / counts["pass"], 8) if counts["pass"] else None)
        report[model] = data
    unknown = set(report) - {model for group in TIERS.values() for model in group}
    if unknown:
        raise ValueError(f"Classify the model before publishing it: {unknown}")
    return report


def render(report):
    sections = []
    for group, models in TIERS.items():
        rows = []
        for model in models:
            if model not in report:
                continue
            data = report[model]
            planned, counts = data["planned"], data["status"]
            passed = counts.get("pass", 0)
            if counts.get("infrastructure") == planned:
                label, pct = "Sense resposta · 429", 0
            elif counts.get("incompatible") == planned:
                label, pct = "API incompatible", 0
            else:
                label, pct = f"{passed}/{planned}", 100 * passed / planned
            rows.append(f'<div class="row"><span>{escape(model)}</span><div class="track">'
                        f'<div style="width:{pct}%"></div></div><b>{label}</b></div>')
        sections.append(f"<section><h2>{escape(group)}</h2>{''.join(rows)}</section>")
    return """<!doctype html><html lang="ca"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Consultes municipals resoltes</title><style>
*{box-sizing:border-box}body{font:16px/1.35 system-ui,sans-serif;color:#202524;background:white;margin:0;padding:24px}
h1{font-size:25px;margin:0}h2{font-size:17px;margin:18px 0 4px}p{margin:4px 0;color:#46524e}.row{display:grid;
grid-template-columns:minmax(155px,1fr) 1.1fr minmax(110px,.65fr);align-items:center;gap:12px;padding:3px 0}
.track{height:9px;background:#edf0ee;border-radius:4px}.track div{height:100%;background:#167054;border-radius:4px}
b{font-variant-numeric:tabular-nums;font-size:14px}@media(max-width:500px){body{padding:10px}.row{grid-template-columns:
minmax(0,1.5fr) .5fr minmax(0,1fr);font-size:13px;gap:5px}}</style>
<h1>Consultes municipals resoltes</h1><p>Vuit casos, cinc repeticions. Mateixos torns, eina i criteris.</p>
""" + "\n".join(sections) + "</html>\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    report = collect(args.runs, 5)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "tiers.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    (args.out / "tiers.html").write_text(render(report))
