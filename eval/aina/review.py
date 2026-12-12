"""Export blinded transcript examples and a separate map to the original trials."""
import argparse
import hashlib
import json
import random
from pathlib import Path

from eval.aina.report import read_trials
from eval.aina.suite import load_tasks


def export(folders, out, seed):
    task_info = {task["id"]: task for task in load_tasks()}
    examples, mapping = {}, {}
    for folder in folders:
        for row in read_trials(folder):
            if row["status"] not in {"pass", "fail", "needs_review", "ungraded", "truncated"}:
                continue
            turns = [{"input": turn["input"], "spoken": turn["spoken"], "console": turn["data"]}
                     for turn in row["turns"]]
            identity = json.dumps([row["task"], turns], ensure_ascii=False, sort_keys=True)
            review_id = hashlib.sha256(identity.encode()).hexdigest()[:16]
            examples[review_id] = {"id": review_id, "task": row["task"], "turns": turns,
                                   "expected": task_info[row["task"]]["expect"], "review": None}
            mapping.setdefault(review_id, []).append({"run": str(folder), "profile": row["profile"],
                                                      "trial": row["trial"], "status": row["status"],
                                                      "checks": row["checks"]})
    # Keep every distinct anomalous transcript and one positive control per task.
    generator = random.Random(seed)
    review_ids = list(examples)
    generator.shuffle(review_ids)
    covered = set()
    chosen = []
    for key in review_ids:
        case = examples[key]["task"]
        if any(ref["status"] != "pass" for ref in mapping[key]):
            chosen.append(key)
        elif case not in covered:
            covered.add(case)
            chosen.append(key)

    out.mkdir(parents=True, exist_ok=True)
    with (out / "blind-review.jsonl").open("w") as stream:
        for key in chosen:
            stream.write(json.dumps(examples[key], ensure_ascii=False) + "\n")
    (out / "blind-review-map.json").write_text(json.dumps({key: mapping[key] for key in chosen}, indent=2) + "\n")
    print(f"{len(chosen)} examples selected from {len(examples)} distinct transcripts")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=20261211)
    args = parser.parse_args()
    export(args.runs, args.out, args.seed)


if __name__ == "__main__":
    main()
