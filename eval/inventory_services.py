"""Inventory named destinations published in Gencat's public directories."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

BASE = "https://web.gencat.cat"
SEEDS = ["/ca/ciutadania", "/ca/seu-electronica", "/ca/cercador/que-puc-cercar",
         "/ca/inici/actualitat/directori-aplicacions-mobils", "/ca/generalitat",
         "/ca/ens-locals/serveis-tramits", "/es/ciutadania/territori-paisatge-urbanisme",
         "/ca/ciutadania/atenem/demana-cita-oficina-atencio-ciutadana",
         "/es/ciutadania/atenem/demana-cita-oficina-atencio-ciutadana",
         "/ca/generalitat/treballar-generalitat/oposicions",
         "/ca/generalitat/treballar-generalitat/oposicions/altres-convocatories"]


def collect(url):
    try:
        response = httpx.get(url, follow_redirects=True, timeout=15)
        response.raise_for_status()
        soup = BeautifulSoup(response.content, "html.parser")
        for element in soup.select("footer, nav, .footer"):
            element.decompose()
        heading = soup.find("h1") or soup.title
        if not heading:
            raise ValueError("Missing page heading")
        links = {}
        descriptions = {}
        authenticated = []
        auth_section = None
        if url == BASE + "/ca/seu-electronica":
            evidence = soup.find(string=lambda t: t and "necessites un sistema d’identificació digital" in t)
            if evidence:
                auth_section = evidence.find_previous("h2")
        for anchor in heading.find_all_next("a", href=True):
            target = urljoin(str(response.url), anchor["href"])
            if urlsplit(target).scheme not in {"http", "https"} or anchor["href"].startswith("#"):
                continue
            title = anchor.get_text(" ", strip=True).removeprefix("S'obre en una nova pestanya").strip()
            if title in {"Ves-hi", "Saber-ne més", ""}:
                previous = anchor.find_previous(["h2", "h3", "h4"])
                if previous:
                    title = previous.get_text(" ", strip=True)
            if title and target != str(response.url):
                links.setdefault(target, title)
                card = anchor.find_parent(class_="gencat-card__manual-card")
                description = card.select_one(".gencat-card__description") if card else None
                if card and auth_section and anchor.find_previous("h2") is auth_section:
                    authenticated.append(target)
                if description:
                    descriptions[target] = " ".join(description.stripped_strings)
        page_title = heading.get_text(" ", strip=True) or (soup.title.get_text(" ", strip=True) if soup.title else "")
        return {"source": url, "title": page_title or urlsplit(url).hostname, "links": links,
                "descriptions": descriptions, "authenticated_services": authenticated}
    except (httpx.HTTPError, ValueError) as exc:
        return {"source": url, "error": str(exc), "links": {}}


def main():
    with ThreadPoolExecutor(max_workers=4) as pool:
        pages = list(pool.map(collect, [BASE + path for path in SEEDS]))
        topics = [url for url in pages[0]["links"] if url.startswith(BASE + "/ca/ciutadania/")
                  and len(urlsplit(url).path.strip("/").split("/")) == 3]
        portals = [url.replace("http://", "https://", 1)
                   for url, label in pages[2]["links"].items()
                   if label.endswith(".gencat.cat") and urlsplit(url).hostname.endswith(".gencat.cat")]
        job_routes = next(p for p in pages if p["source"].endswith("/altres-convocatories"))
        employers = [url for url in job_routes["links"] if
                     (urlsplit(url).hostname or "").endswith(".gencat.cat")
                     and (urlsplit(url).hostname != "web.gencat.cat" or "/laboral/" in urlsplit(url).path)]
        pages.extend(pool.map(collect, dict.fromkeys(topics + portals + employers)))
    destinations = {link for page in pages for link in page["links"]}
    report = {"date": date.today().isoformat(), "directories": pages, "distinct_destinations": len(destinations)}
    path = Path(__file__).resolve().parents[1] / "data" / "service-directories.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print(len(pages), "directories,", len(destinations), "destinations,", sum("error" in p for p in pages), "errors")


if __name__ == "__main__":
    main()
