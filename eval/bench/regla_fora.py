"""Decision rule for the out-of-scope prompt v2 (docs/benchmark.md, «Peticiones fuera de ámbito»; fixed on 28/11,
before any result). Both prompts run k=4 on the same model and mode, in the same job:

  1. on the 10 dev-fora tasks, v2 passes at least 8 (pass^1 averaged over the 4 runs, added over the tasks);
  2. on the 44 dev tasks, the paired difference v2 − v1 in that same mean is −3 points or better.

Both hold: v2 stays (and becomes the default). Otherwise the next step is LoRA v3.

  python -m eval.bench.regla_fora scores.jsonl [--model salamandra-7b-fc-lora2+verificador]

scores.jsonl is eval.bench.scorer over both prompts' records with --set dev,dev-fora.
"""
import argparse
import json
import sys

from eval.bench import stats, tasks as T

K = 4
MIN_FORA = 8  # tasks out of 10
MAX_DROP = 3.0  # points
MODEL = "salamandra-7b-fc-lora2+verificador"


def decide(rows, model=MODEL, fora_ids=None, dev_ids=None, k=K):
    fora_ids = sorted(fora_ids if fora_ids is not None else (t["id"] for t in T.load("dev-fora")))
    dev_ids = sorted(dev_ids if dev_ids is not None else (t["id"] for t in T.load("dev")))
    models = stats.by_model(rows)
    v1, v2 = models.get(model, {}), models.get(f"{model}+v2", {})

    def means(runs, ids):
        return stats.pass_mean({t: runs[t] for t in ids if t in runs}, k)

    f1, f2, d1, d2 = means(v1, fora_ids), means(v2, fora_ids), means(v1, dev_ids), means(v2, dev_ids)
    missing = sorted({f"{name}:{t}" for name, got, ids in (("v1", f1, fora_ids), ("v2", f2, fora_ids),
                                                            ("v1", d1, dev_ids), ("v2", d2, dev_ids))
                      for t in ids if t not in got})
    out = {"model": model, "k": k, "fora": {"tasques": len(fora_ids), "llindar": MIN_FORA,
                                             "v1": round(sum(f1.values()), 2), "v2": round(sum(f2.values()), 2)},
           "dev": {"tasques": len(dev_ids), "llindar_punts": -MAX_DROP}}
    if missing:  # fewer than k runs (or no record) for some task: the rule cannot be applied
        out.update(veredicte="incomplet", falten=missing)
        return out
    out["fora"]["compleix"] = round(sum(f2.values()), 6) >= MIN_FORA
    out["fora"]["per_tasca"] = {t: {"v1": f1[t], "v2": f2[t]} for t in fora_ids}  # mean pass^1 of each task
    diff, lo, hi = stats.paired_bootstrap(d2, d1)
    out["dev"].update(v1=round(100 * sum(d1.values()) / len(d1), 1), v2=round(100 * sum(d2.values()) / len(d2), 1),
                      diff=round(diff, 1), ci95=[round(lo, 1), round(hi, 1)], compleix=round(diff, 6) >= -MAX_DROP)
    keep = out["fora"]["compleix"] and out["dev"]["compleix"]
    out["veredicte"] = "v2 es queda" if keep else "v2 no passa: següent pas, LoRA v3"
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("scores")
    ap.add_argument("--model", default=MODEL, help="the v1 row of eval.bench.stats (model+mode); v2 is <model>+v2")
    args = ap.parse_args(argv)
    rows = [json.loads(line) for line in open(args.scores) if line.strip()]
    out = decide(rows, args.model)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out["veredicte"] != "incomplet" else 2


if __name__ == "__main__":
    sys.exit(main())
