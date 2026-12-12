"""Decision rule for LoRA v3 (docs/benchmark.md «LoRA v3»; fixed on 28/11, before any v3 data or result). Both
LoRAs run k=4 in `verificador` mode with prompt v1, as text, in the same job:

  1. on the 10 dev-fora tasks, LoRA v3 passes at least 8 (pass^1 averaged over the 4 runs, added over the tasks);
  2. on the 44 dev tasks, the paired difference v3 − v2 in that same mean is −3 points or better.

Both hold: LoRA v3 replaces LoRA v2 (models.tsv, the voice pipeline). Otherwise LoRA v2 stays. The thresholds are
those of the prompt v2 rule (eval/bench/regla_fora.py). Rows with another channel (voice) or prompt are other rows
of eval.bench.stats and do not count.

  python -m eval.bench.regla_lora3 scores.jsonl

scores.jsonl is eval.bench.scorer over both LoRAs' records with --set dev,dev-fora.
"""
import argparse
import json
import sys

from eval.bench import stats, tasks as T
from eval.bench.regla_fora import K, MAX_DROP, MIN_FORA

BASELINE = "salamandra-7b-fc-lora2+verificador"
CANDIDATE = "salamandra-7b-fc-lora3+verificador"


def decide(rows, baseline=BASELINE, candidate=CANDIDATE, fora_ids=None, dev_ids=None, k=K):
    fora_ids = sorted(fora_ids if fora_ids is not None else (t["id"] for t in T.load("dev-fora")))
    dev_ids = sorted(dev_ids if dev_ids is not None else (t["id"] for t in T.load("dev")))
    models = stats.by_model(rows)
    v2, v3 = models.get(baseline, {}), models.get(candidate, {})

    def means(runs, ids):
        return stats.pass_mean({t: runs[t] for t in ids if t in runs}, k)

    f2, f3, d2, d3 = means(v2, fora_ids), means(v3, fora_ids), means(v2, dev_ids), means(v3, dev_ids)
    missing = sorted({f"{name}:{t}" for name, got, ids in (("lora2", f2, fora_ids), ("lora3", f3, fora_ids),
                                                            ("lora2", d2, dev_ids), ("lora3", d3, dev_ids))
                      for t in ids if t not in got})
    out = {"baseline": baseline, "candidate": candidate, "k": k,
           "fora": {"tasques": len(fora_ids), "llindar": MIN_FORA,
                    "lora2": round(sum(f2.values()), 2), "lora3": round(sum(f3.values()), 2)},
           "dev": {"tasques": len(dev_ids), "llindar_punts": -MAX_DROP}}
    if missing:  # fewer than k runs (or no record) for some task: the rule cannot be applied
        out.update(veredicte="incomplet", falten=missing)
        return out
    out["fora"]["compleix"] = round(sum(f3.values()), 6) >= MIN_FORA
    out["fora"]["per_tasca"] = {t: {"lora2": f2[t], "lora3": f3[t]} for t in fora_ids}
    diff, lo, hi = stats.paired_bootstrap(d3, d2)
    out["dev"].update(lora2=round(100 * sum(d2.values()) / len(d2), 1),
                      lora3=round(100 * sum(d3.values()) / len(d3), 1),
                      diff=round(diff, 1), ci95=[round(lo, 1), round(hi, 1)], compleix=round(diff, 6) >= -MAX_DROP)
    keep = out["fora"]["compleix"] and out["dev"]["compleix"]
    out["veredicte"] = "LoRA v3 substitueix el v2" if keep else "LoRA v3 no passa: es queda el v2"
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("scores")
    ap.add_argument("--baseline", default=BASELINE, help="row of eval.bench.stats (model+mode)")
    ap.add_argument("--candidate", default=CANDIDATE)
    args = ap.parse_args(argv)
    rows = [json.loads(line) for line in open(args.scores) if line.strip()]
    out = decide(rows, args.baseline, args.candidate)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out["veredicte"] != "incomplet" else 2


if __name__ == "__main__":
    sys.exit(main())
