"""Report confirmed success over planned trials, with separate failure and availability counts."""
import argparse
import json
import math
import random
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean

from eval.aina.suite import load_tasks
from eval.bench.stats import paired_bootstrap

GRADED = {"pass", "fail"}
NEEDS_REVIEW = {"needs_review", "ungraded"}  # legacy runs used ungraded


def percentile(values, proportion):
    return sorted(values)[math.ceil(len(values) * proportion) - 1] if values else None


def interval(values):
    if not values:
        return None
    if all(value == 0 for value in values) or all(value == 1 for value in values):
        bound = 1.96 ** 2 / (len(values) + 1.96 ** 2)
        return [0, bound] if values[0] == 0 else [1 - bound, 1]
    if len(set(values)) == 1:
        return None
    generator = random.Random(0)
    draws = [mean(generator.choices(values, k=len(values))) for _ in range(5000)]
    return [percentile(draws, 0.025), percentile(draws, 0.975)]


def summarize(rows, n, k):
    counts = Counter(row["status"] for row in rows)
    task_trials, task_passes, checks = defaultdict(dict), Counter(), defaultdict(Counter)
    reasons, errors = Counter(), Counter()
    latencies, first_sentence, service_turns, service_sentences, tokens = [], [], [], [], []
    for row in rows:
        task_passes[row["task"]] += row["status"] == "pass"
        reasons.update(row.get("failure_reasons", []))
        if row.get("execution_error"):
            errors[row["execution_error"]] += 1
        if row["status"] in GRADED:
            task_trials[row["task"]][row["trial"]] = row["status"] == "pass"
        for key, value in row["checks"].items():
            checks[key][str(value)] += 1
        for turn in row["turns"]:
            latencies.append(turn["latency_ms"])
            if turn.get("latency_without_local_queue_ms") is not None:
                service_turns.append(turn["latency_without_local_queue_ms"])
            if turn.get("first_answer_without_local_queue_ms") is not None:
                service_sentences.append(turn["first_answer_without_local_queue_ms"])
            agent = turn["agent"]
            if agent.get("first_sentence_ms") is not None:
                first_sentence.append(agent["first_sentence_ms"])
            if agent["tokens_in"] or agent["tokens_out"]:
                tokens.append((agent["tokens_in"], agent["tokens_out"]))
    rates = [mean(trials.values()) for trials in task_trials.values()]
    complete = [sorted(trials.items()) for trials in task_trials.values() if len(trials) >= k]
    planned_tasks = n // k
    missing = n - len(rows)
    success_by_task = [passes / k for passes in task_passes.values()] + [0] * (planned_tasks - len(task_passes))
    passes_k = [rate == 1 for rate in success_by_task]
    pending_review = sum(counts[status] for status in NEEDS_REVIEW)
    return {
        "status": dict(counts), "failure_reasons": dict(reasons), "execution_errors": dict(errors),
        "planned_trials": n, "missing_trials": missing, "graded_tasks": len(rates),
        "pass_rate": counts["pass"] / n if n else None, "pass_rate_ci95": interval(success_by_task),
        "pass_rate_review_bounds": [counts["pass"] / n, (counts["pass"] + pending_review) / n] if n else None,
        "graded_pass_rate": counts["pass"] / (counts["pass"] + counts["fail"]) if rates else None,
        "pass_k": mean(passes_k) if passes_k else None, "pass_k_tasks": planned_tasks, "k": k,
        "complete_graded_tasks": len(complete),
        "pass_k_ci95": interval(passes_k), "per_assert": dict(checks),
        "turn_ms_with_rate_limit": {"p50": percentile(latencies, 0.5), "p95": percentile(latencies, 0.95)},
        "sentence_ms_with_rate_limit": {"p50": percentile(first_sentence, 0.5), "p95": percentile(first_sentence, 0.95)},
        "turn_ms_without_local_queue": {"p50": percentile(service_turns, 0.5), "p95": percentile(service_turns, 0.95),
                                        "measured_turns": len(service_turns)},
        "sentence_ms_without_local_queue": {"p50": percentile(service_sentences, 0.5),
                                            "p95": percentile(service_sentences, 0.95),
                                            "measured_turns": len(service_sentences)},
        "tokens_per_turn": {"prompt": mean(v[0] for v in tokens), "completion": mean(v[1] for v in tokens),
                            "turns": len(tokens)} if tokens else None,
    }


def paired(rows, baseline):
    values = defaultdict(dict)
    for row in rows:
        if row["status"] in GRADED:
            values[row["profile"]][(row["task"], row["trial"])] = row["status"] == "pass"
    result = {}
    for profile, trials in values.items():
        if profile == baseline:
            continue
        left, right = defaultdict(list), defaultdict(list)
        for task, run in sorted(trials.keys() & values[baseline].keys()):
            left[task].append(trials[task, run])
            right[task].append(values[baseline][task, run])
        if left:
            estimate = paired_bootstrap({t: mean(values) for t, values in left.items()},
                                        {t: mean(values) for t, values in right.items()})
            result[profile] = {"tasks": len(left), "trials": sum(map(len, left.values())),
                               "difference_pp": estimate[0],
                               "difference_ci95_pp": estimate[1:] if estimate[1] != estimate[2] else None}
    return result


def read_attempts(folder):
    # A progress report can read while the runner appends its next line.
    return [json.loads(line) for line in (folder / "trials.jsonl").read_text().splitlines(keepends=True)
            if line.endswith("\n")]


def latest_trials(attempts):
    latest = {}
    for row in attempts:
        latest[row["profile"], row["task"], row["trial"]] = row
    return list(latest.values())


def read_trials(folder):
    return latest_trials(read_attempts(folder))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--trials", type=int, default=5)
    parser.add_argument("--baseline", default="alia-40b")
    parser.add_argument("--reference", type=Path, help="Local baseline run created with the same tasks and agent")
    args = parser.parse_args()
    if args.trials < 1:
        parser.error("--trials must be positive")
    manifest = json.loads((args.run / "manifest.json").read_text())
    tasks = load_tasks()
    attempts = read_attempts(args.run)
    candidates = manifest["profiles"]
    if args.reference:
        reference = json.loads((args.reference / "manifest.json").read_text())
        if reference["fingerprint"] != manifest["fingerprint"]:
            parser.error("Reference and API run use different tasks, data or agent code")
        rescore_hashes = (manifest.get("rescore") or {}).get("grader_sha256")
        reference_rescore_hashes = (reference.get("rescore") or {}).get("grader_sha256")
        if rescore_hashes != reference_rescore_hashes:
            parser.error("Reference and API run were graded by different rules")
        if {item["id"] for item in candidates} & {item["id"] for item in reference["profiles"]}:
            parser.error("Reference and API run contain duplicate profile IDs")
        candidates = [*candidates, *reference["profiles"]]
        attempts.extend(read_attempts(args.reference))
    attempts = [row for row in attempts if row["trial"] <= args.trials]
    rows = latest_trials(attempts)
    profiles = {}
    task_outcomes = {}
    for profile in candidates:
        selected = [row for row in rows if row["profile"] == profile["id"]]
        profiles[profile["id"]] = {
            group: summarize([row for row in selected if group == "all" or row["suite"] == group],
                             args.trials * sum(group == "all" or task["suite"] == group for task in tasks),
                             args.trials)
            for group in ("all", "regression", "capability")
        }
        task_outcomes[profile["id"]] = {
            task["id"]: dict(Counter(row["status"] for row in selected if row["task"] == task["id"]))
            for task in tasks
        }
    components_path = args.run / "components.jsonl"
    components = [json.loads(line) for line in components_path.read_text().splitlines()] if components_path.exists() else []
    covered = {row["profile"].split("+", 1)[0] for row in rows} | {row["model"] for row in components}
    attempt_counts = {profile["id"]: dict(Counter(row["status"] for row in attempts if row["profile"] == profile["id"]))
                      for profile in candidates}
    first_attempt_counts = {
        profile["id"]: dict(Counter(row["status"] for row in attempts
                                   if row["profile"] == profile["id"] and row.get("attempt", 1) == 1))
        for profile in candidates
    }
    print(json.dumps({"tasks": len(tasks), "trials_per_task": args.trials, "profiles": profiles, "task_outcomes": task_outcomes,
                      "first_attempts": first_attempt_counts, "all_attempts": attempt_counts,
                      "paired_baseline": args.baseline, "paired": paired(rows, args.baseline),
                      "catalog": manifest["models"], "unprobed": sorted(set(manifest["models"]) - covered),
                      "components": components}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
