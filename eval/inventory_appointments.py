"""Refresh the appointment destinations in the Generalitat's public guides."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

from bs4 import BeautifulSoup

from gencat.discovery import _download, official_url

ROOT = Path(__file__).resolve().parents[1]
PATH = "ciutadania/atenem/demana-cita-oficina-atencio-ciutadana"


def action_links(entry):
    try:
        page, _, content = _download(entry["url"])
        soup = BeautifulSoup(content, "html.parser")
        actions = {}
        for anchor in soup.select("a[href]"):
            destination = urljoin(page, anchor["href"])
            parsed = urlsplit(destination)
            label = " ".join(anchor.stripped_strings)
            if not label or not official_url(destination):
                continue
            if parsed.hostname == "seu2.atc.gencat.cat" and "/cita-previa/" in parsed.path:
                kind = "anullar" if "/anullar" in parsed.path else "portal_cita"
            elif parsed.path.lower().endswith(".pdf") and "doc_cita_previa" in parsed.path:
                kind = "documentacio"
            else:
                continue
            actions.setdefault(destination, {"tipus": kind, "titol": label, "url": destination, "font": page})
        return {**entry, "accions": list(actions.values())}
    except (httpx.HTTPError, ValueError) as exc:
        return {**entry, "accions": [], "error": str(exc)}


def main():
    entries = []
    for language in ("ca", "es"):
        source = f"https://web.gencat.cat/{language}/{PATH}"
        url, _, content = _download(source)
        soup = BeautifulSoup(content, "html.parser")
        for anchor in soup.select(".gencat-card__manual-card a[href]"):
            card = anchor.find_parent(class_="gencat-card__manual-card")
            title = card.select_one("h3,h4,.gencat-card__card-title")
            label = (title or anchor).get_text(" ", strip=True)
            destination = urljoin(url, anchor["href"])
            if official_url(destination):
                entries.append({"llengua": language, "titol": label, "url": destination, "font": source})
    tax_services = []
    for language in ("ca", "es"):
        source = f"https://atc.gencat.cat/{language}/atencio/cita-previa/"
        url, _, content = _download(source)
        soup = BeautifulSoup(content, "html.parser")
        seen = set()
        for anchor in soup.find("h1").find_all_next("a", href=True):
            destination = urljoin(url, anchor["href"])
            if not destination.startswith(source) or destination == source or destination in seen:
                continue
            label = " ".join(anchor.stripped_strings)
            if label:
                seen.add(destination)
                tax_services.append({"llengua": language, "titol": label, "url": destination, "font": url})
    if not all(any(e["llengua"] == lang for e in entries) for lang in ("ca", "es")):
        raise ValueError("Missing appointment cards")
    with ThreadPoolExecutor(max_workers=4) as pool:
        tax_services = list(pool.map(action_links, tax_services))
    output = ROOT / "data/appointment-services.json"
    temp = output.with_suffix(".tmp")
    temp.write_text(json.dumps({"data": date.today().isoformat(), "serveis": entries, "cites_atc": tax_services}, ensure_ascii=False, indent=2) + "\n")
    temp.replace(output)
    print(len(entries), "guide entries,", len(tax_services), "tax appointment entries")


if __name__ == "__main__":
    main()
