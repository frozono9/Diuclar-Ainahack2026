"""Call profiles for the load test, read from the real layer C voice traces.

Each trace row is one call: the agent's full message history (system prompt, greeting, what it heard, its tool calls
and their results), the per-turn records (citizen speech length, rounds, tokens) and the MCP log. A profile keeps what
the load generator needs to replay the call without the MCP or the simulator:

  - per citizen turn: how long the citizen spoke (audio_s; typed turns have none), what the agent heard;
  - per agent round: the assistant message the trace kept and the tool results that followed it;
  - the trace's own numbers (tokens in and out, rounds, regenerations), to compare with the replay.

Tool results elided by the orchestrator's compaction are restored from the MCP log, so the replay sees each result
the way the agent saw it on that turn (the replay compacts again, with the same rule).

    python -m eval.carga.perfil [trace.jsonl ...]     # profile summary (turns, speech, rounds, tokens)
"""
import argparse
import glob
import json
import pathlib

from eval.carga import stats

ELIDED = "[omès: resultat antic d'una eina; torna-la a cridar si el necessites]"
TRACES = pathlib.Path("/home/nicolas-rosales/.t3/worktrees/ainahack26/T-2711-voz/eval/results")
# layer C with ASR `ca`: the test run (final-* already includes the 10 re-run calls) and the two dev runs, with and
# without the keypad. `auto` is left out: same agent, a different ASR setting.
DEFAULT_GLOBS = ["vozC/final-ca.jsonl", "vozC-dev/salamandra-*.jsonl", "vozC-dev2/salamandra-*.jsonl"]
TYPED_S = 5.0  # a turn typed on the keypad with nothing spoken: assumed typing time


def default_paths():
    return sorted(p for g in DEFAULT_GLOBS for p in glob.glob(str(TRACES / g)))


def _result_text(result):
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


def profile(row):
    """One trace row → a call profile, or None when the history cannot be split by turn (a level-2 compaction
    dropped old exchanges from the saved history)."""
    msgs = row["messages"]
    citizen = [t for t in row["turns"] if t["role"] == "ciutada"]
    agent = [t for t in row["turns"] if t["role"] == "agent" and not t.get("greeting")]
    users = [i for i, m in enumerate(msgs) if m["role"] == "user"]
    if not (len(citizen) == len(agent) == len(users)) or len(msgs) < 2 or msgs[0]["role"] != "system":
        return None
    log = list(row.get("log") or [])
    names = {}  # tool_call_id → tool name
    for m in msgs:
        for c in m.get("tool_calls") or []:
            names[c["id"]] = c["function"]["name"]
    turns = []
    for k, start in enumerate(users):
        end = users[k + 1] if k + 1 < len(users) else len(msgs)
        rounds, cur = [], None
        tool_entries = list(agent[k].get("tool_calls") or [])
        for m in msgs[start + 1:end]:
            if m["role"] == "assistant":
                cur = {"assistant": m, "tools": []}
                rounds.append(cur)
            elif m["role"] == "tool" and cur is not None:
                content = m["content"]
                name = names.get(m.get("tool_call_id"), "")
                from_mcp = not content.startswith(("BLOCAT_ORQUESTRADOR", "ARGS_INVALIDS", "EINA_DESCONEGUDA"))
                entry = log.pop(0) if from_mcp and log and log[0].get("tool") == name else None
                if content == ELIDED and entry is not None and "result" in entry:
                    content = _result_text(entry["result"])
                info = tool_entries.pop(0) if tool_entries else {"name": name, "ok": True}
                cur["tools"].append({"tool_call_id": m.get("tool_call_id"), "name": name, "content": content,
                                     "ok": bool(info.get("ok")), "ms": (entry or {}).get("ms", 0.0)})
        if not rounds:  # the turn's reply was lost from history; nothing to replay
            return None
        c, a = citizen[k], agent[k]
        turns.append({
            "audio_s": c.get("audio_s"),
            "typed": bool(c.get("teclat")),
            "heard": msgs[start]["content"],
            "rounds": rounds,
            "trace": {"rounds": a.get("rounds", len(rounds)), "tokens_in": a.get("tokens_in", 0),
                      "tokens_out": a.get("tokens_out", 0), "regenerated": "rebutjat" in (a.get("verificador") or {}),
                      "tool_calls": len(a.get("tool_calls") or []), "ttft_ms": a.get("ttft_ms"),
                      "first_sentence_ms": a.get("first_sentence_ms"), "chars": len(a.get("text") or "")},
        })
    return {"id": f"{row.get('canal', '')}/{row['task_id']}/r{row.get('run', 1)}", "task_id": row["task_id"],
            "system": msgs[0], "greeting": msgs[1], "tools": row["tools"], "turns": turns}


def load(paths=None):
    """(profiles, skipped): every call that replays cleanly from the given trace files."""
    out, skipped = [], 0
    for p in paths or default_paths():
        with open(p) as f:
            for line in f:
                row = json.loads(line)
                if row.get("error"):
                    skipped += 1
                    continue
                prof = profile(row)
                if prof is None:
                    skipped += 1
                else:
                    out.append(prof)
    return out, skipped


def speech_s(turn):
    """How long the citizen takes to give this turn: speech, or typing for a keypad-only turn."""
    return turn["audio_s"] if turn["audio_s"] is not None else TYPED_S


def summary(profiles, agent_chars_per_s=None):
    """Numbers that describe the traffic: per call and per turn. agent_chars_per_s (Matxa's speaking rate) turns the
    agent's words into seconds of audio, so the mean call length can be estimated from the traces alone."""
    turns = [t for p in profiles for t in p["turns"]]
    per_call_speech = [sum(speech_s(t) for t in p["turns"]) for p in profiles]
    out = {
        "calls": len(profiles),
        "turns": len(turns),
        "turns_per_call": stats.describe([len(p["turns"]) for p in profiles]),
        "citizen_speech_s": stats.describe([speech_s(t) for t in turns]),
        "citizen_speech_per_call_s": stats.describe(per_call_speech),
        "rounds_per_turn": stats.describe([t["trace"]["rounds"] for t in turns]),
        "replayed_rounds_per_turn": stats.describe([len(t["rounds"]) for t in turns]),
        "tool_turns": sum(1 for t in turns if t["trace"]["tool_calls"]) / max(1, len(turns)),
        "regenerated_turns": sum(1 for t in turns if t["trace"]["regenerated"]) / max(1, len(turns)),
        "tokens_in_per_turn": stats.describe([t["trace"]["tokens_in"] for t in turns]),
        "tokens_out_per_turn": stats.describe([t["trace"]["tokens_out"] for t in turns]),
        "typed_only_turns": sum(1 for t in turns if t["audio_s"] is None),
    }
    if agent_chars_per_s:
        greeting = len(profiles[0]["greeting"]["content"]) if profiles else 0
        agent_s = [(greeting + sum(t["trace"]["chars"] for t in p["turns"])) / agent_chars_per_s for p in profiles]
        out["agent_speech_per_call_s"] = stats.describe(agent_s)
        out["call_s_estimate"] = stats.describe([a + b for a, b in zip(agent_s, per_call_speech)])
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--chars-per-s", type=float, default=None, help="agent speaking rate (Matxa), for call length")
    ap.add_argument("--export", default=None, help="write the profiles to this .jsonl.gz (for the GPU machine)")
    args = ap.parse_args(argv)
    profiles, skipped = load(args.paths or None)
    if args.export:
        import gzip
        with gzip.open(args.export, "wt") as f:
            for p in profiles:
                f.write(json.dumps(p, ensure_ascii=False) + "\n")
    print(json.dumps({"skipped": skipped, **summary(profiles, args.chars_per_s)}, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
