"""Recover links published inside online steps whose catalogue channel lacks a URL."""
import argparse
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from gencat.discovery import _download
from gencat.text import words

ROOT = Path(__file__).resolve().parents[1]


def load_page(url):
    if url.startswith("http://"):
        url = "https://" + url[7:]
    target, _, body = _download(url)
    return target, BeautifulSoup(body, "html.parser")


def collect(record):
    variants = record["modalitats"]
    missing = [(v, [s for s in v["passos"] if "internet" in s["canals"] and not s["canals"]["internet"]["url"]])
               for v in variants]
    results = []
    try:
        landing, index = load_page(record["url"])
    except (httpx.HTTPError, ValueError) as exc:
        return [{"modalitat": v["n"], "pas": s["n"], "estat": "font_no_disponible", "font": record["url"],
                 "error": str(exc)[:200]} for v, steps in missing for s in steps]
    choices = index.select(".modality-content a[href]")
    for variant, steps in missing:
        if not steps:
            continue
        source, page = landing, index
        state = "pas_no_identificat"
        if choices or len(variants) > 1:
            options = {urljoin(landing, a["href"]) for a in choices
                       if words(a.get_text(" ", strip=True)) == words(variant["titol"])}
            page = None
            state = "modalitat_no_identificada"
            if len(options) == 1:
                source = options.pop()
                try:
                    source, page = load_page(source)
                    state = "pas_no_identificat"
                except (httpx.HTTPError, ValueError):
                    state = "font_no_disponible"
        for step in steps:
            result = {"modalitat": variant["n"], "pas": step["n"], "estat": state, "font": source, "enllacos": []}
            results.append(result)
            if page is None:
                continue
            panel = page.find(id=f"step-{step['n']}")
            if not panel:
                prompt = next((t for t in page.stripped_strings
                               if t.startswith("Introdueix el teu municipi per obtenir els passos")), None)
                if prompt:
                    result.update(estat="cal_municipi", instruccio=prompt)
                continue
            header = panel.parent.select_one(".step-title")
            if header:
                if words(header.get_text(" ", strip=True)) != words(step["titol"]):
                    continue
                result["titol_pas"] = header.get_text(" ", strip=True)
            menu = next((m for m in panel.select(".menu") if m.select_one(".header .internet")), None)
            if menu is None and not header:
                continue
            if not header:
                prefix = words(step["canals"]["internet"]["text"])[:10]
                if len(prefix) < 3 or " ".join(prefix) not in " ".join(words(menu.get_text(" ", strip=True))):
                    continue
            result["estat"] = "sense_enllac_publicat"
            seen = set()
            if menu:
                anchors = menu.select(".content a[href]")
            else:
                anchors = [a for a in panel.select(".link-dotted a[href]") if not a.find_parent(class_="menu")]
            for a in anchors:
                href = a["href"].strip()
                target = urljoin(source, href)
                if not href or href.startswith("#") or urlsplit(target).scheme not in {"http", "https"} or target in seen:
                    continue
                title = a.get_text(" ", strip=True) or a.get("title") or a.get("aria-label")
                if title:
                    seen.add(target)
                    result["enllacos"].append({"titol": title, "url": target})
            if seen:
                result["estat"] = "enllacos_publicats" if menu else "enllacos_descripcio_pas"
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--retry-unresolved", action="store_true")
    args = parser.parse_args()
    path = ROOT / "data/procedure-channel-links.json"
    catalogue = json.loads((ROOT / "data/build/catalog.json").read_text())
    records = [r for r in catalogue["fitxes"] if r["kind"] == "tramit" and r["url"] and any(
        "internet" in s["canals"] and not s["canals"]["internet"]["url"]
        for v in r["modalitats"] for s in v["passos"])]
    evidence = {}
    if args.retry_unresolved and path.exists():
        saved = json.loads(path.read_text())
        if saved["catalogue"] == catalogue["snapshot"] and saved["checked"] == date.today().isoformat():
            evidence = saved["procedures"]
            records = [r for r in records if not evidence.get(r["id"]) or any(
                s["estat"] in {"pas_no_identificat", "font_no_disponible", "modalitat_no_identificada"}
                for s in evidence[r["id"]])]
    with ThreadPoolExecutor(max_workers=4) as pool:
        evidence.update(zip((r["id"] for r in records), pool.map(collect, records), strict=True))
    report = {"catalogue": catalogue["snapshot"], "checked": date.today().isoformat(), "procedures": evidence}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(path)
    print(dict(Counter(s["estat"] for v in evidence.values() for s in v)))


if __name__ == "__main__":
    main()
