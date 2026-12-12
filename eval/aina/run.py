"""Screen the Aina API's chat models in the deployed Digui agent."""
import argparse
import asyncio
import hashlib
import json
import re
import subprocess
import time
from pathlib import Path
from unittest.mock import patch

import httpx

from eval.aina import api, gateway
from eval.aina.suite import ROOT, UnrecordedLookup, grade, load_fixture, load_tasks, replay, verdict
from gencat.aina_api import BASE_URL
from gencat.voz.frases import FILLER
from gencat.voz.pipeline import Config, open_voice_agent

REASONING = {"alia-40b", "prelude-9b"}


def profiles(models, include_reasoning=True):
    result = [{"id": model, "model": model, "thinking": False, "max_tokens": 512}
              for model in models if api.ROLES.get(model) == "agent"]
    if include_reasoning:
        result += [{"id": model + "+thinking", "model": model, "thinking": True, "max_tokens": 4096}
                   for model in models if model in REASONING]
    return result


def error_status(exc):
    if isinstance(exc, httpx.TransportError):
        return "infrastructure"
    if isinstance(exc, UnrecordedLookup):
        return "replay_uncovered"
    match = re.match(r"HTTP (\d{3}):", str(exc))
    if match:
        status = int(match[1])
        if status in {400, 404, 405, 422}:
            return "incompatible"
        if status in {401, 403}:
            return "access_error"
        if status in {408, 429} or status >= 500:
            return "infrastructure"
    return "runner_error"


def score_trial(record, task):
    """Score only the product output we observed. Keep transport and coverage errors separately."""
    turns, checks, previous = record["turns"], {}, []
    reasons = []
    error = record.get("execution_error")
    for index, (turn, expected) in enumerate(zip(turns, task["expect"]), 1):
        events = turn["data"]
        checks.update({f"{index}.{key}": value for key, value in
                       grade(expected, events, " ".join(turn["spoken"]), previous).items()})
        previous.extend(events)
    if any("length" in turn["agent"].get("finish_reasons", []) for turn in turns):
        reasons.append("truncated")
    reasons.extend(key for key, value in checks.items() if value is False)
    status = verdict(checks)
    if reasons:
        status = "fail"
    elif error:
        status = error
    elif len(turns) != len(task["expect"]):
        status = "runner_error"
    return {**record, "status": status, "checks": checks, "failure_reasons": reasons}


async def trial(client, profile, task, number, url=BASE_URL):
    events, turns = [], []
    cfg = Config(repte="4", llm_url=url, llm_model=profile["model"], agent_mode="verificador",
                 agent_max_tokens=profile["max_tokens"], agent_thinking=profile["thinking"])
    agent = await open_voice_agent(cfg, client, None, events.append)
    record = {"profile": profile["id"], "task": task["id"], "suite": task["suite"], "trial": number,
              "turns": turns}
    try:
        for input_text in task["turns"]:
            utterances = []
            first_answer_ms = None

            async def say(sentence):
                nonlocal first_answer_ms
                utterances.append(sentence)
                if first_answer_ms is None and sentence not in FILLER.values():
                    first_answer_ms = max(0, round((time.perf_counter() - start - api.LOCAL_QUEUE_SECONDS.get()) * 1000))

            start = time.perf_counter()
            timing = api.LOCAL_QUEUE_SECONDS.set(0.0)
            try:
                result = await agent.turn(input_text, say)
            finally:
                wait_ms = round(api.LOCAL_QUEUE_SECONDS.get() * 1000)
                api.LOCAL_QUEUE_SECONDS.reset(timing)
            latency = round((time.perf_counter() - start) * 1000)
            turns.append({"input": input_text, "spoken": utterances, "data": events.copy(), "agent": result,
                          "latency_ms": latency, "local_queue_ms": wait_ms,
                          "latency_without_local_queue_ms": max(0, latency - wait_ms),
                          "first_answer_without_local_queue_ms": first_answer_ms})
            events.clear()
    except Exception as exc:
        record.update(execution_error=error_status(exc), error=api.safe_error(exc), partial_events=events)
    return score_trial(record, task)


def fingerprint():
    files = [ROOT / "tasks.json", ROOT / "residus-arc.json", ROOT / "suite.py", ROOT / "run.py",
             Path("gencat/voz/agent.py"), Path("gencat/voz/pipeline.py"), Path("gencat/voz/dades.py"),
             Path("gencat/voz/frases.py"), Path("gencat/voz/itn.py"), Path("gencat/text.py"),
             Path("gencat/local_gov.py"), Path("data/local-authorities.json"),
             Path("eval/bench/orchestrator.py"), Path("eval/bench/runner.py"), Path("eval/bench/scorer.py"),
             Path("uv.lock")]
    return {str(path.relative_to(Path.cwd()) if path.is_absolute() else path):
            hashlib.sha256(path.read_bytes()).hexdigest() for path in files}


async def run(args):
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / "trials.jsonl"
    tasks, fixture = load_tasks(), load_fixture()
    url = args.gateway_url or args.local_url or BASE_URL
    if args.gateway_url:
        connection = gateway.connection(url)
    elif args.local_url:
        connection = httpx.AsyncClient(base_url=url, timeout=httpx.Timeout(70, connect=10))
    else:
        connection = api.connection(args.rpm)
    async with connection as client:
        models = await api.catalog(client)
        candidates = profiles(models) if not args.local_url else [
            {"id": model, "model": model, "thinking": False, "max_tokens": 512} for model in models]
        if args.gateway_url:
            candidates = gateway.profiles(models)
        if args.profiles:
            candidates = [profile for profile in candidates if profile["id"] in args.profiles.split(",")]
        if not candidates:
            raise SystemExit("No matching chat profiles in /models")
        manifest = {"models": models, "profiles": candidates, "fingerprint": fingerprint(), "rpm": args.rpm,
                    "git_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()}
        if args.local_url:
            manifest.update(rpm=None, provider="local-openai")
        if args.gateway_url:
            manifest.update(rpm=None, provider="closed-gateway", models=[p["model"] for p in candidates],
                            gateway_sha256=gateway.fingerprint())
        manifest_path = args.out / "manifest.json"
        if manifest_path.exists() and manifest != json.loads(manifest_path.read_text()):
            raise SystemExit("This output folder was created with different models, profiles or inputs")
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
        completed = {}
        if path.exists():
            contents = path.read_bytes()
            last_newline = contents.rfind(b"\n") + 1
            if len(contents) != last_newline:
                # Resume after an interruption in the middle of appending the last record.
                with path.open("r+b") as output:
                    output.truncate(last_newline)
            for line in contents[:last_newline].splitlines():
                row = json.loads(line)
                completed[row["profile"], row["task"], row["trial"]] = row
        todo = []
        for number in range(1, args.trials + 1):
            for task in tasks:
                for profile in candidates:
                    previous = completed.get((profile["id"], task["id"], number))
                    if previous is None:
                        todo.append((profile, task, number, 1))
                    elif args.retry_infrastructure and previous["status"] == "infrastructure" and previous.get("attempt", 1) == 1:
                        todo.append((profile, task, number, 2))
        print(f"{len(candidates)} profiles, {len(tasks)} tasks, {len(todo)} pending trials", flush=True)
        semaphore = asyncio.Semaphore(args.concurrency)

        async def one(profile, task, number, attempt, output):
            async with semaphore:
                row = await trial(client, profile, task, number, url)
                row["attempt"] = attempt
                output.write(json.dumps(row, ensure_ascii=False) + "\n")
                output.flush()
                print(f"{row['profile']} {row['task']} r{number}: {row['status']}", flush=True)

        with patch("gencat.waste.lookup", replay(fixture)), path.open("a") as output:
            await asyncio.gather(*(one(*item, output) for item in todo))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--trials", type=int, default=5)
    parser.add_argument("--rpm", type=int, choices=range(1, 61), default=45, metavar="1..60")
    parser.add_argument("--concurrency", type=int, choices=range(1, 21), default=8, metavar="1..20")
    parser.add_argument("--profiles", help="Comma-separated profile IDs to run")
    endpoints = parser.add_mutually_exclusive_group()
    endpoints.add_argument("--gateway-url", help="Closed-model gateway (DIGUI_GATEWAY_KEY)")
    endpoints.add_argument("--local-url", help="OpenAI-compatible baseline server, without the Aina API key")
    parser.add_argument("--retry-infrastructure", action="store_true", help="Retry each failed infrastructure trial once")
    args = parser.parse_args()
    if args.trials < 1:
        parser.error("--trials must be positive")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
