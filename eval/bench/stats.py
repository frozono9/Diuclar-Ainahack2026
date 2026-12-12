"""Statistics over scored records: pass^k, paired bootstrap and exact McNemar.

Usage: python -m eval.bench.stats scores.jsonl [--baseline salamandra-7b-fc]
  scores.jsonl is the output of eval.bench.scorer (one line per task × model × run).
"""
import argparse
import collections
import json
import math
import random
import sys


def by_model(rows):
    """{model: {task_id: [pass of each run]}}"""
    out = collections.defaultdict(lambda: collections.defaultdict(list))
    for r in rows:
        mode = r.get("mode", "prompt")
        key = r["model"] if mode in ("prompt", "engine", "frontier") else f"{r['model']}+{mode}"
        if r.get("canal"):  # layer C: the same model heard through a phone line is another row
            key += f"@{r['canal']}"
        if r.get("prompt", "v1") != "v1":  # another agent system prompt (eval/bench/prompts.py) is another row
            key += f"+{r['prompt']}"
        out[key][r["task_id"]].append(bool(r["pass"]))
    return out


def pass_hat_k(runs, k):
    """pass^k per task (all of the first k runs pass); tasks with fewer than k runs are skipped."""
    return {t: all(v[:k]) for t, v in runs.items() if len(v) >= k}


def pass_mean(runs, k):
    """Mean pass^1 per task over its first k runs (k=4: «pass^1, media de k=4»); tasks with fewer runs are skipped."""
    return {t: sum(v[:k]) / k for t, v in runs.items() if len(v) >= k}


def paired_bootstrap(a, b, iters=10000, seed=0):
    """a, b: {task: bool or fraction} on the same tasks. Returns (diff in points, 95% CI low, high) for a − b."""
    tasks = sorted(set(a) & set(b))
    if not tasks:
        return None
    d = [float(a[t]) - float(b[t]) for t in tasks]
    rng, n = random.Random(seed), len(d)
    boots = sorted(sum(d[rng.randrange(n)] for _ in range(n)) / n for _ in range(iters))
    return (100 * sum(d) / n, 100 * boots[int(0.025 * iters)], 100 * boots[int(0.975 * iters) - 1])


def mcnemar_exact(a, b):
    """Two-sided exact McNemar p-value on discordant pairs."""
    tasks = set(a) & set(b)
    n01 = sum(1 for t in tasks if a[t] and not b[t])
    n10 = sum(1 for t in tasks if b[t] and not a[t])
    n = n01 + n10
    if n == 0:
        return 1.0
    k = min(n01, n10)
    p = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * p)


def summary(rows, baseline=None, k=1, mean=False):
    """pass^k per model, or with mean=True the mean pass^1 over k runs; paired against `baseline` if given."""
    models = by_model(rows)
    per_task = pass_mean if mean else pass_hat_k
    label = f"pass^1_mitjana_k{k}" if mean else f"pass^{k}"
    table = []
    for m, runs in sorted(models.items()):
        ph = per_task(runs, k)
        row = {"model": m, "tasks": len(ph), label: round(100 * sum(ph.values()) / max(1, len(ph)), 1)}
        if baseline and baseline in models and m != baseline:
            base = per_task(models[baseline], k)
            bs = paired_bootstrap(ph, base)
            if bs:
                row["vs_" + baseline] = {"diff": round(bs[0], 1), "ci95": [round(bs[1], 1), round(bs[2], 1)]}
                if not mean:  # McNemar needs one pass/fail per task
                    row["vs_" + baseline]["p_mcnemar"] = round(mcnemar_exact(ph, base), 4)
        table.append(row)
    return table


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("scores")
    ap.add_argument("--baseline")
    ap.add_argument("-k", type=int, default=1)
    ap.add_argument("--mitjana", action="store_true", help="mean pass^1 over the first k runs instead of pass^k")
    args = ap.parse_args(argv)
    rows = [json.loads(l) for l in open(args.scores) if l.strip()]
    for row in summary(rows, args.baseline, args.k, args.mitjana):
        print(json.dumps(row, ensure_ascii=False))


if __name__ == "__main__":
    sys.exit(main())
