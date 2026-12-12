"""Measure both phone latency budgets at a specified number of simultaneous calls."""
import argparse
import asyncio
import json
import math
from pathlib import Path

from eval.aina.demo_smoke import CASES, run


def summary(calls, concurrency=2):
    turns = [turn for call in calls for turn in call.get("latencies", [])]
    measures = {}
    for key, budget in (("first", 1.5), ("answer", 3.0)):
        samples = sorted(t[key] for t in turns if t.get(key) is not None)
        p95 = samples[math.ceil(0.95 * len(samples)) - 1] if samples else None
        measures[key] = {"samples": len(samples), "p95_s": p95, "budget_s": budget,
                         "pass": len(samples) >= 20 and len(samples) == len(calls) * len(CASES)
                         and samples[0] >= 0 and p95 <= budget}
    return {"calls": calls, "concurrency": concurrency, "measures": measures,
            "pass": all(c["passed"] for c in calls) and all(m["pass"] for m in measures.values())}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--clips", type=Path, required=True)
    parser.add_argument("--asr-url", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--groups", "--pairs", type=int, default=4)
    parser.add_argument("--concurrency", type=int, default=2)
    args = parser.parse_args()
    if min(args.groups, args.concurrency) < 1:
        parser.error("groups and concurrency must be positive")
    args.out.mkdir(parents=True, exist_ok=False)

    async def one(index):
        folder = args.out / f"call-{index:02}"
        try:
            ok = await run(args.port, args.clips, args.asr_url, folder, interrupt=bool(index % 2))
            record = json.loads((folder / "smoke.json").read_text())
            return {"index": index, "interrupt": bool(index % 2), "passed": ok,
                    "checks": record["passed"], "latencies": record["audio_latency_s"], "heard": record["heard"]}
        except Exception as exc:
            return {"index": index, "passed": False, "error": type(exc).__name__}

    results = []
    for group in range(args.groups):
        first = group * args.concurrency
        results.extend(await asyncio.gather(*(one(i) for i in range(first, first + args.concurrency))))
        report = summary(results, args.concurrency)
        (args.out / "summary.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        print(report["measures"], flush=True)
    return report["pass"]


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
