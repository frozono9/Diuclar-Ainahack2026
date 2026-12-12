"""Re-read every life-event step's official source and confirm its quoted passage is still published.

    uv run python -m eval.check_journeys
"""
import re
import sys
from concurrent.futures import ThreadPoolExecutor

from gencat.discovery import official_url, read_page
from gencat.journeys import catalogue, plan
from gencat.text import fold


def norm(text):
    return re.sub(r"[^a-z0-9]+", " ", fold(text)).strip()


def check(item):
    journey, step = item
    label = f"{journey['id']}#{step['ordre']}"
    for key in ("font", "url"):
        if step.get(key) and not official_url(step[key]):
            return label, f"{key} not on an official host: {step[key]}"
    quote = step.get("cita_font")
    if not quote:
        return label, "missing cita_font"
    try:
        page = read_page(step["font"], quote)
    except Exception as exc:  # noqa: BLE001 - report any reader failure
        return label, f"source unreadable: {exc}"
    text = norm(" ".join(page.get("extractes", [])))
    # Quotes may elide with [...]; every fragment must be present.
    missing = [part for part in re.split(r"\[\.\.\.\]|…", quote) if norm(part) and norm(part) not in text]
    return label, f"quote not found: {missing[0][:80]}" if missing else None


def main():
    items = [(j, s) for j in catalogue()["fets"] for s in j["passos"]]
    with ThreadPoolExecutor(8) as pool:
        failures = [(label, err) for label, err in pool.map(check, items) if err]
    for journey in catalogue()["fets"]:
        assert plan(journey_id=journey["id"])["estat"] == "pla"
    assert plan("m'he mudat a Manresa", municipi="Manresa")["passos"][0]["contacte_ajuntament"]["telefon"]
    for label, err in failures:
        print("FAIL", label, err)
    print(f"{len(items) - len(failures)}/{len(items)} journey steps verified against their official sources.")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
