"""Price municipal attempts from eval traces and explicit billing or capacity inputs."""

import argparse
import json
import math
from collections import Counter
from pathlib import Path

SCOPES = {"text": {"llm"}, "voice": {"llm", "asr", "tts"}}


def number(value, name, *, minimum=0, integer=False, strict=False):
    numeric_type = (int,) if integer else (int, float)
    if type(value) not in numeric_type or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite {'integer' if integer else 'number'}")
    if value < minimum or (strict and value == minimum):
        operator = ">" if strict else ">="
        raise ValueError(f"{name} must be {operator} {minimum}")
    return value


def text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be nonempty text")
    return value


def read_profile(path, profile_id):
    attempts, final = {}, {}
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row["profile"] != profile_id:
            continue
        task = text(row["task"], "task")
        trial = number(row["trial"], "trial", minimum=1, integer=True)
        attempt = number(row.get("attempt", 1), "attempt", minimum=1, integer=True)
        key = (task, trial, attempt)
        if key in attempts:
            raise ValueError(f"{profile_id}: duplicate attempt {key}")
        text(row["status"], "status")
        attempts[key] = row
        final[(task, trial)] = max(final.get((task, trial), 0), attempt)
    if not attempts:
        raise ValueError(f"{profile_id}: no attempts in {path}")
    if sum(final.values()) != len(attempts):
        raise ValueError(f"{profile_id}: missing attempt in a retry sequence")
    return list(attempts.values()), [attempts[(*key, sequence)] for key, sequence in final.items()]


def money(value, currency, eur_per_usd):
    if currency == "USD":
        return {"usd": value, "eur": value * eur_per_usd}
    if currency == "EUR":
        return {"usd": value / eur_per_usd, "eur": value}
    raise ValueError("currency must be USD or EUR")


def scale(amount, factor):
    return {currency: value * factor for currency, value in amount.items()}


def sum_money(amounts):
    return {currency: math.fsum(amount[currency] for amount in amounts) for currency in ("usd", "eur")}


def h100_cost(charge, attempts, eur_per_usd):
    price = number(charge["price_per_gpu_hour"], "price_per_gpu_hour")
    gpu_count = number(charge["gpus"], "gpus", minimum=1, integer=True)
    concurrency = number(charge["concurrency"], "concurrency", minimum=1, integer=True)
    seconds = charge["seconds"]
    utilization = charge.get("slot_utilization")
    if utilization is not None:
        number(utilization, "slot_utilization", strict=True)
        if utilization > 1:
            raise ValueError("slot_utilization must be <= 1")
    if seconds.keys() == {"allocated"}:
        allocated = number(seconds["allocated"], "allocated seconds", strict=True)
    else:
        if utilization is None:
            raise ValueError("capacity scenarios require slot_utilization")
        if seconds.keys() == {"mean_attempt"}:
            per_attempt = number(seconds["mean_attempt"], "mean attempt seconds", strict=True)
            occupied = per_attempt * len(attempts)
        elif seconds.keys() == {"trace_turns"} and seconds["trace_turns"] is True:
            if any(row.get("execution_error") or not row.get("turns") for row in attempts):
                raise ValueError("trace_turns needs full attempt timings, including retries")
            occupied = sum(number(turn["latency_without_local_queue_ms"], "turn milliseconds")
                           for row in attempts for turn in row["turns"]) / 1000
        else:
            raise ValueError("seconds must choose allocated, mean_attempt or trace_turns=true")
        allocated = occupied / (concurrency * utilization)
    gpu_hours = allocated * gpu_count / 3600
    return {"allocated_seconds": allocated, "gpu_hours": gpu_hours,
            "cost": money(gpu_hours * price, charge["currency"], eur_per_usd)}


def metered_cost(charge, eur_per_usd):
    amounts = {}
    for rate in charge["rates"]:
        unit = text(rate["unit"], "meter unit")
        if unit in amounts:
            raise ValueError(f"duplicate meter {unit}")
        quantity = number(rate["quantity"], "meter quantity")
        per = number(rate["per"], "meter rate denominator", strict=True)
        price = number(rate["price"], "meter price")
        amounts[unit] = money(quantity * price / per, rate["currency"], eur_per_usd)
    if not amounts:
        raise ValueError("metered charge requires a rate")
    return {"meters": amounts, "cost": sum_money(list(amounts.values()))}


def calculate(config, base=Path(".")):
    scope = config["scope"]
    if scope not in SCOPES:
        raise ValueError("scope must be text or voice")
    fx = config["fx"]
    eur_per_usd = number(fx["eur_per_usd"], "eur_per_usd", strict=True)
    text(fx["source"], "FX source")

    profiles = {}
    for profile_id, profile in config["profiles"].items():
        attempts, final = read_profile(base / profile["trace"], profile_id)
        planned = number(profile["planned_trials"], "planned_trials", minimum=1, integer=True)
        if len(final) > planned:
            raise ValueError(f"{profile_id}: observed more trials than planned")
        outcome_basis = text(profile["outcome_basis"], "outcome_basis")
        success = sum(row["status"] == "pass" for row in final)
        charges, covered = [], set()
        for charge in profile["charges"]:
            text(charge["source"], "charge source")
            components = set(charge["covers"])
            if not components or len(components) != len(charge["covers"]) or not components <= SCOPES[scope]:
                raise ValueError(f"{profile_id}: invalid components for {scope} scope")
            if covered & components:
                raise ValueError(f"{profile_id}: overlapping charge components {sorted(covered & components)}")
            covered.update(components)
            if charge["kind"] == "h100":
                priced = h100_cost(charge, attempts, eur_per_usd)
            elif charge["kind"] == "metered":
                priced = metered_cost(charge, eur_per_usd)
            else:
                raise ValueError(f"{profile_id}: charge kind must be h100 or metered")
            charges.append({"input": charge, **priced})
        missing = sorted(SCOPES[scope] - covered)
        subtotal = sum_money([row["cost"] for row in charges]) if charges else None
        total = None if missing else subtotal
        profiles[profile_id] = {
            "trace": profile["trace"], "outcome_basis": outcome_basis,
            "planned_trials": planned, "observed_trials": len(final), "missing_trials": planned - len(final),
            "attempts": len(attempts), "attempt_status": dict(Counter(row["status"] for row in attempts)),
            "confirmed_successes": success, "final_status": dict(Counter(row["status"] for row in final)),
            "charges": charges, "unpriced_components": missing, "priced_subtotal": subtotal, "total": total,
            "cost_per_attempt": scale(total, 1 / len(attempts)) if total is not None else None,
            "cost_per_success": scale(total, 1 / success) if total is not None and success else None,
        }
    return {"scope": scope, "fx": fx, "profiles": profiles}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    try:
        report = calculate(json.loads(args.config.read_text()), args.config.parent)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
