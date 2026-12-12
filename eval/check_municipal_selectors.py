"""Audit the public selector rows for procedure steps that require a municipality."""
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from bs4 import BeautifulSoup

from gencat.discovery import MUNICIPAL_SELECTOR, _download, municipal_destination

ROOT = Path(__file__).resolve().parents[1]
def check(item):
    identifier, url = item
    _, _, page = _download(url)
    assert BeautifulSoup(page, "html.parser").select_one("#tramitMunicipal").get_text(strip=True) == identifier
    source, _, body = _download(MUNICIPAL_SELECTOR, params={"tramit": identifier})
    rows = json.loads(body)
    outcomes = Counter()
    names = set()
    for row in rows:
        assert row["name"] and row["name"] not in names
        names.add(row["name"])
        status, _ = municipal_destination(row)
        outcomes[status] += 1
    return identifier, {"font": source, "municipis": len(names), "resultats": dict(outcomes)}


def main():
    data = json.loads((ROOT / "data/procedure-channel-links.json").read_text())
    sources = {identifier: step["font"] for identifier, steps in data["procedures"].items()
               for step in steps if step["estat"] == "cal_municipi"}
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = dict(pool.map(check, sources.items()))
    path = ROOT / "eval/results/municipal-selectors.json"
    path.write_text(json.dumps({"checked": date.today().isoformat(), "procedures": results},
                               ensure_ascii=False, indent=2) + "\n")
    counts = Counter()
    for item in results.values():
        counts.update(item["resultats"])
    print(len(results), "selectors,", sum(counts.values()), "rows,", dict(counts))


if __name__ == "__main__":
    main()
