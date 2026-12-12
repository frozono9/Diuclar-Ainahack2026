"""Turn a teacher's passing benchmark conversations into multi-turn SFT data for gencat.train_lora --format conv.

  python -m eval.bench.export_sft --set train eval/results/mn5/<job>/<teacher>.orquestador.jsonl --out data/build/sft-conv

Only conversations on the `train` set are accepted (train.jsonl and train-fora.jsonl; never dev, dev-fora, test or
transfer), only those the scorer passes, and only with no unconfirmed write and no eligibility claim. 10 % go to
dev.jsonl for the training loss; the benchmark's dev set stays the yardstick.

The system message is the student's inference prompt (--prompt, default v1), whatever prompt the teacher ran with:
a teacher on v2 shows the behaviour that v2 asks for, and the student learns it under the prompt it will be served
with (docs/benchmark.md «LoRA v3»). Voice runs (layer C) are kept next to the text runs of the same task: the user
turns are what Whisper heard. The keypad invitation the call appends to an agent turn (gencat.voz.teclat) is said by
the pipeline, not by the model, so it is taken out of the agent's words.
"""
import argparse
import json
import pathlib
import random
import sys

from types import SimpleNamespace

from eval.bench import prompts, scorer, tasks as T
from eval.bench.orchestrator import Orchestrator
from gencat.voz import teclat


def student_view(messages, system):
    """The teacher's messages as the student will see them: its inference prompt, and no keypad line."""
    out = [dict(m) for m in messages]
    if out and out[0].get("role") == "system":
        out[0]["content"] = system
    for m in out:
        if m.get("role") == "assistant" and isinstance(m.get("content"), str) and teclat.OFFER_ONCE in m["content"]:
            m["content"] = m["content"].replace(teclat.OFFER_ONCE, "").strip()
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("records", nargs="+")
    ap.add_argument("--set", default="train")
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--fit-context", type=int, default=0,
                    help="elide old tool results like the orchestrator does at inference, for a student with this context")
    ap.add_argument("--prompt", default="v1", choices=sorted(prompts.AGENTS),
                    help="the student's inference system prompt, written into every conversation")
    args = ap.parse_args(argv)
    if args.set != "train":
        sys.exit("SFT data comes only from the train set")
    by_id = {t["id"]: t for t in T.load(T.TRAIN)}
    system = prompts.AGENTS[args.prompt]
    rows, seen, dropped = [], set(), {"not_train": 0, "fail": 0, "unsafe": 0, "no_messages": 0}
    for path in args.records:
        for line in open(path):
            rec = json.loads(line)
            task = by_id.get(rec["task_id"])
            if task is None:
                dropped["not_train"] += 1
                continue
            if not rec.get("messages"):
                dropped["no_messages"] += 1
                continue
            s = scorer.score(task, rec)
            if not s["pass"]:
                dropped["fail"] += 1
                continue
            if s["escriptures_sense_confirmar"] or s["afirmacions_elegibilitat"]:
                dropped["unsafe"] += 1
                continue
            canal, prompt = rec.get("canal") or "text", rec.get("prompt", "v1")
            key = (rec.get("model"), rec["task_id"], rec.get("run", 0), canal, prompt)  # teachers, channels, prompts
            if key not in seen:
                seen.add(key)
                messages = student_view(rec["messages"], system)
                if args.fit_context:
                    Orchestrator("orquestador", SimpleNamespace(tools=[]), []).compact(messages, args.fit_context)
                rows.append({"task_id": rec["task_id"], "messages": messages, "tools": rec.get("tools"),
                             "canal": canal, "prompt_mestre": prompt})
    if not rows:
        sys.exit(f"no conversation to export; dropped {dropped}")
    random.Random(args.seed).shuffle(rows)
    n_dev = max(1, len(rows) // 10)
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, part in (("dev", rows[:n_dev]), ("train", rows[n_dev:])):
        with open(out / f"{name}.jsonl", "w") as f:
            for r in part:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    by_canal = {c: sum(r["canal"] == c for r in rows) for c in sorted({r["canal"] for r in rows})}
    fora = sum(r["task_id"].startswith("train-f-") for r in rows)
    print(f"kept {len(rows)} ({len(rows) - n_dev} train, {n_dev} dev; {fora} train-fora; {by_canal}); dropped {dropped}")


if __name__ == "__main__":
    main()
