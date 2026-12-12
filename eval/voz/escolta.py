"""What the agent really heard, as it happens: each segment Whisper got (STT_DEBUG_DIR) with its transcript and
verdict, and what Digui answered (the calls' logs in CALL_LOG_DIR), in time order.

    uv run python -m eval.voz.escolta [--dir out/escolta] [--calls out/trucades] [--last N] [--follow]
"""
import argparse
import json
import pathlib
import time

MARK = {"ok": "  ", "dubtos": "? ", "soroll": "✗ "}


def heard(folder):
    path = pathlib.Path(folder) / "escolta.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def show(line):
    verdict = line.get("verdict") or "ok"
    why = f" ({line['why']})" if verdict != "ok" and line.get("why") else ""
    lp = line.get("avg_logprob")
    conf = f" lp={lp:.2f}" if isinstance(lp, (int, float)) else ""
    print(f"{line['hora']}  {MARK.get(verdict, '  ')}OÍDO {line['s']:4.1f}s  «{line.get('text') or ''}»  "
          f"[{verdict}{why}{conf}]  {line['wav']}")


def answers(calls, since):
    """Digui's lines and ignored turns of the calls written after `since` (file mtime)."""
    out = []
    for path in sorted(pathlib.Path(calls).glob("*.json"), key=lambda p: p.stat().st_mtime):
        if path.stat().st_mtime < since:
            continue
        for event in json.loads(path.read_text(encoding="utf-8")).get("events", []):
            if "agent" in event:
                out.append(f"DIGUI  «{event['agent']}»")
            elif "ignorat" in event:
                out.append(f"IGNORAT «{event['ignorat'].get('text', '')}» ({event['ignorat'].get('motiu')})")
            elif "ciutada" in event:
                out.append(f"TORN   «{event['ciutada']}»")
        out.append(f"— fi de {path.stem}")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="out/escolta")
    ap.add_argument("--calls", default="out/trucades")
    ap.add_argument("--last", type=int, default=30)
    ap.add_argument("--follow", action="store_true")
    args = ap.parse_args(argv)
    lines = heard(args.dir)
    for line in lines[-args.last:]:
        show(line)
    if not args.follow:
        return
    seen = len(lines)
    while True:
        time.sleep(0.5)
        lines = heard(args.dir)
        for line in lines[seen:]:
            show(line)
        seen = len(lines)


if __name__ == "__main__":
    main()
