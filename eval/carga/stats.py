"""The numbers of the load study: percentiles, the SLO check, capacity from a ladder, and cost per call.

Pure functions, no GPU and no I/O, so they are unit-tested (tests/test_carga.py).
"""
import math

# SLO, fixed before measuring (docs/carga.md): end of the citizen's speech → Digui's first audio, p95 ≤ 1.5 s, and no
# errors. A step with fewer than MIN_TURNS turns cannot show a p95: it passes only if every turn is within the bound.
SLO_P95_MS = 1500
MIN_TURNS = 20


def percentile(values, q):
    """q-th percentile (0–100) with linear interpolation between closest ranks (numpy's default). None if empty."""
    xs = sorted(v for v in values if v is not None)
    if not xs:
        return None
    if len(xs) == 1:
        return float(xs[0])
    pos = (len(xs) - 1) * q / 100
    lo, hi = math.floor(pos), math.ceil(pos)
    return float(xs[lo] + (xs[hi] - xs[lo]) * (pos - lo))


def describe(values):
    xs = [v for v in values if v is not None]
    if not xs:
        return {"n": 0, "mean": None, "p50": None, "p95": None, "max": None}
    return {"n": len(xs), "mean": sum(xs) / len(xs), "p50": percentile(xs, 50), "p95": percentile(xs, 95),
            "max": float(max(xs))}


def meets_slo(step, p95_ms=SLO_P95_MS, min_turns=MIN_TURNS):
    """(passes, reason). `step` is a ladder step summary: {"e2e_ms": describe(...), "errors": int}."""
    e2e = step.get("e2e_ms") or {}
    if step.get("errors", 0) > 0:
        return False, f"{step['errors']} errors"
    if not e2e.get("n"):
        return False, "no turns measured"
    if e2e["n"] < min_turns:  # too few for a p95: every turn must be within the bound
        ok = e2e["max"] <= p95_ms
        return ok, f"{e2e['n']} turns (< {min_turns}), max {e2e['max']:.0f} ms"
    if e2e["p95"] > p95_ms:
        return False, f"p95 {e2e['p95']:.0f} ms > {p95_ms} ms"
    return True, f"p95 {e2e['p95']:.0f} ms"


def capacity(steps, **kw):
    """Largest N of the ladder that meets the SLO with every smaller step also meeting it (the ladder stops at the
    first failure; a later pass would be noise). 0 if even the first step fails. Returns (N, first failing N or None)."""
    best, failed = 0, None
    for s in sorted(steps, key=lambda s: s["n"]):
        ok, _ = meets_slo(s, **kw)
        if not ok:
            failed = s["n"]
            break
        best = s["n"]
    return best, failed


def calls_per_hour(concurrent, mean_call_s):
    """Calls one GPU completes per hour when it always has `concurrent` calls in progress."""
    if not mean_call_s or mean_call_s <= 0:
        raise ValueError("mean call length must be positive")
    return concurrent * 3600 / mean_call_s


def cost(price_per_h, concurrent, mean_call_s, utilisation=1.0):
    """€ per call and € per call-minute for a GPU rented by the hour.

    utilisation: the share of the hour the GPU runs at capacity (1.0 = always full, the lower bound on cost). Real
    traffic has peaks, so a deployment sized for the peak pays more per call; the doc reports both.
    """
    if concurrent <= 0:
        return {"calls_per_h": 0.0, "eur_per_call": None, "eur_per_min": None}
    cph = calls_per_hour(concurrent, mean_call_s) * utilisation
    return {"calls_per_h": cph, "eur_per_call": price_per_h / cph,
            "eur_per_min": price_per_h / (concurrent * 60 * utilisation)}
