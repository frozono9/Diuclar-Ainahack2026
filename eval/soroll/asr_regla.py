"""Tune gencat/voz/asr_qualitat.py's thresholds on the benchmark's rows: tune split to choose, test split to check.

    uv run python -m eval.soroll.asr_regla out/soroll-asr/exp [--cfg base] [--max-loss 1.5]

Objective: reject as much noise-only text as possible while the rule calls `soroll` at most --max-loss % of the
real utterances at ≥ 10 dB (clean included) that Whisper transcribed. Prints the grid's best point, the current
module's numbers on both splits, and the noise-only transcripts the rule still lets through.
"""
import argparse
import itertools
import json
import pathlib

from gencat.voz import asr_qualitat as q

GRID = {"AVG_LOGPROB_SOROLL": [-1.2, -1.0, -0.9, -0.8, -0.7, -0.6],
        "NO_SPEECH_SOROLL": [0.3, 0.4, 0.5, 0.6, 0.8],
        "AVG_LOGPROB_DUBTOS": [-0.6, -0.5, -0.4, -0.3]}


def load(out, cfg):
    rows = [json.loads(line) for line in open(pathlib.Path(out) / "rows.jsonl")]
    return [r for r in rows if r["cfg"] == cfg]


def rates(rows, split=None):
    rs = [r for r in rows if split in (None, r["split"])]
    speech = [r for r in rs if r["kind"] == "veu" and (r["snr"] is None or r["snr"] >= 10) and r["text"].strip()]
    speech5 = [r for r in rs if r["kind"] == "veu" and r["snr"] is not None and r["snr"] <= 5 and r["text"].strip()]
    noise = [r for r in rs if r["kind"] == "soroll"]
    v = lambda r: q.verdict(r)  # noqa: E731
    pct = lambda a, b: round(100 * a / b, 1) if b else 0.0  # noqa: E731
    return {"speech_n": len(speech), "speech_lost": pct(sum(v(r) == "soroll" for r in speech), len(speech)),
            "speech_dubtos": pct(sum(v(r) == "dubtos" for r in speech), len(speech)),
            "speech5_lost": pct(sum(v(r) == "soroll" for r in speech5), len(speech5)),
            "noise_n": len(noise), "noise_text": pct(sum(bool(r["text"].strip()) for r in noise), len(noise)),
            "noise_ok": pct(sum(v(r) == "ok" for r in noise), len(noise)),
            "noise_dubtos": pct(sum(v(r) == "dubtos" for r in noise), len(noise))}


def search(rows, max_loss):
    saved = {k: getattr(q, k) for k in GRID}
    best = None
    for values in itertools.product(*GRID.values()):
        for k, val in zip(GRID, values):
            setattr(q, k, val)
        if q.AVG_LOGPROB_DUBTOS <= q.AVG_LOGPROB_SOROLL:
            continue
        r = rates(rows, "tune")
        if r["speech_lost"] > max_loss:
            continue
        # fewest noise clips through as ok, then fewest speech doubts
        key = (r["noise_ok"], r["speech_dubtos"], r["speech_lost"])
        if best is None or key < best[0]:
            best = (key, dict(zip(GRID, values)), r)
    for k, val in saved.items():
        setattr(q, k, val)
    return best


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--cfg", default="base")
    ap.add_argument("--max-loss", type=float, default=1.5)
    args = ap.parse_args(argv)
    rows = load(args.out, args.cfg)
    print("current module:", {k: getattr(q, k) for k in GRID})
    for split in ("tune", "test", None):
        print(f"  {split or 'all'}: {rates(rows, split)}")
    best = search(rows, args.max_loss)
    if best:
        print("best on tune:", best[1], best[2])
        for k, val in best[1].items():
            setattr(q, k, val)
        print("  same on test:", rates(rows, "test"))
    print("noise-only let through (current or best):")
    for r in rows:
        if r["kind"] == "soroll" and q.verdict(r) != "soroll":
            print(f"  {q.verdict(r):6} {r['noise']:10} lp={r['avg_logprob']} ns={r['no_speech_prob']} "
                  f"cr={r['compression_ratio']} t={r['temperature']} {r['text']!r}")
    print("speech ≥10 dB the rule rejects:")
    for r in rows:
        if r["kind"] == "veu" and (r["snr"] is None or r["snr"] >= 10) and r["text"].strip() and \
                q.verdict(r) == "soroll":
            print(f"  {q.reason(r)[1]:10} {r['noise']} {r['snr']} lp={r['avg_logprob']} ns={r['no_speech_prob']} "
                  f"{r['text']!r} ← {r['ref']!r}")


if __name__ == "__main__":
    main()
