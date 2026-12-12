"""Check public reader coverage for each distinct directory destination."""
import argparse
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx

from gencat.discovery import official_url, public_query, read_page

ROOT = Path(__file__).resolve().parents[1]


def inspect(url):
    parsed = urlsplit(url)
    candidate = urlunsplit(parsed._replace(scheme="https"))
    if not official_url(candidate) or not public_query(candidate):
        return {"status": "browser_handoff"}
    try:
        page = read_page(candidate)
        return {"status": page["estat"], "url": page["url"], "title": page.get("titol"),
                "links_returned": len(page.get("enllacos", [])),
                "controls_formulari": page.get("controls_formulari", []),
                **({"passos_publicats": page["passos_publicats"]} if "passos_publicats" in page else {})}
    except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
        return {"status": "reader_unavailable", "reason": str(exc)[:350]}


def save_reader_status(report):
    summary = {"checked": report["checked"], "destinations": {
        url: item["status"] for url, item in report["destinations"].items()}}
    summary["form_controls"] = {url: item["controls_formulari"] for url, item in report["destinations"].items()
                                if item.get("controls_formulari")}
    path = ROOT / "data/directory-reader-status.json"
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    temp.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reuse-today", action="store_true")
    parser.add_argument("--retry-unavailable", action="store_true", help="Recheck failed links when reusing a same-day audit")
    args = parser.parse_args()
    output = ROOT / "eval/results/directory-destinations.json"
    previous = {}
    if args.reuse_today and output.exists():
        saved = json.loads(output.read_text())
        if saved.get("schema_version") in (2, 3, 4, 5) and saved["checked"][:10] == datetime.now(timezone.utc).date().isoformat():
            previous = {url: result for url, result in saved["destinations"].items()
                        if result["status"] != "browser_handoff" or not official_url(
                            urlunsplit(urlsplit(url)._replace(scheme="https")))}
        if saved.get("schema_version") == 2:
            previous = {url: item for url, item in previous.items()
                        if urlsplit(url).hostname != "citaprevia.serveiocupacio.gencat.cat"}
        if saved.get("schema_version") in (2, 3):
            previous = {url: item for url, item in previous.items()
                        if urlsplit(url).hostname != "citasalut.gencat.cat"}
        if saved.get("schema_version") in (2, 3, 4):
            previous = {url: item for url, item in previous.items()
                        if item.get("reason") != "La pàgina no conté text públic."}
    if args.retry_unavailable:
        previous = {url: item for url, item in previous.items() if item["status"] != "reader_unavailable"}
    inventory = json.loads((ROOT / "data/service-directories.json").read_text())
    urls = sorted({url for page in inventory["directories"] for url in page["links"]})
    pending = [url for url in urls if url not in previous]
    outcomes = {url: previous[url] for url in urls if url in previous}
    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes.update(zip(pending, pool.map(inspect, pending), strict=True))
    report = {"schema_version": 5, "checked": datetime.now(timezone.utc).isoformat(), "directory_date": inventory["date"],
              "counts": dict(Counter(item["status"] for item in outcomes.values())), "destinations": outcomes}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    save_reader_status(report)
    print(report["counts"])


if __name__ == "__main__":
    main()
