"""Public Catalan arbitration-board and European dispute-resolution directories."""
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from .discovery import _download, official_url
from .text import words

BOARDS = "https://consum.gencat.cat/ca/lagencia/organismes-de-consum/juntes-arbitrals-de-consum/Catalunya"
ADR = "https://consumer-redress.ec.europa.eu/list-alternative-dispute-resolution-adr-bodies_es"
ROUTES = {"juntes": BOARDS, "ral_ue": ADR}


def _matches(value, query):
    return set(words(query or "")) <= set(words(value))


def _page(rows, offset, limit):
    end = offset + limit
    return {"files": rows[offset:end], "total": len(rows), "seguent": end if end < len(rows) else None}


def boards(municipality, query, offset, limit):
    source, _, body = _download(BOARDS, timeout=12)
    soup = BeautifulSoup(body, "html.parser")
    container = soup.select_one('[data-crawling="principal-body"]:has(a[href^="mailto:"])')
    if container is None:
        raise ValueError("El directori de juntes no ha retornat les dades de contacte.")
    records = []
    current = None
    for block in container.find_all(["p", "div"], recursive=False):
        text = block.get_text(" ", strip=True)
        if block.find("strong") and text.startswith("Junta Arbitral"):
            current = {"nom": text, "adreca": [], "url": source}
            current["ambit"] = ("transport" if text == "Junta Arbitral del Transport" else
                                "catalunya" if text == "Junta Arbitral de Consum de Catalunya" else "municipal")
            records.append(current)
        elif current and text:
            if email := block.select_one('a[href^="mailto:"]'):
                current["correu"] = email["href"].removeprefix("mailto:")
                if phone := re.search(r"\b\d(?:\s*\d){8}\b", text):
                    current["telefon"] = phone[0]
            else:
                current["adreca"].append(text)
                if location := re.fullmatch(r"(\d{5})\s+(.+)", text):
                    current.update(codi_postal=location[1], municipi=location[2])
    if not records:
        raise ValueError("El directori de juntes no mostra entrades llegibles.")
    visible = []
    for row in records:
        if (not _matches(row["nom"], query)
                or (municipality and words(row.get("municipi", "")) != words(municipality))):
            continue
        visible.append({**row, "adreca": ", ".join(row["adreca"])})
    return {**_page(visible, offset, limit), "font": source, "mode": "juntes",
            "estat": "juntes_publicades" if visible else "sense_coincidencies", "competencia": "no_verificada"}


def european_bodies(page, query, offset, limit):
    source, _, body = _download(ADR, params={"page": page - 1} if page > 1 else None, timeout=12)
    soup = BeautifulSoup(body, "html.parser")
    current = soup.select_one(".ecl-pagination__item--current .ecl-pagination__text--summary")
    actual = int(current.get_text(strip=True)) if current else page
    next_link = soup.select_one(".ecl-pagination__item--next a[href]")
    listing = soup.select("main .ecl-content-item a[data-ecl-title-link][href]")
    records = []
    result = {"mode": "ral_ue", "font": source, "pagina": page, "idioma_font": "en",
              "abast": "titols_de_la_pagina_indicada", "pagina_seguent": None}
    if actual != page or not listing and page > 1:
        return {**_page([], offset, limit), **result, "estat": "pagina_no_publicada"}
    if not listing:
        raise ValueError("La Comissió no ha retornat la llista d’entitats.")
    for anchor in listing:
        title = anchor.get_text(" ", strip=True)
        url = urljoin(source, anchor["href"])
        if _matches(title, query) and official_url(url):
            country, separator, name = title.partition(" - ")
            record = {"nom": name if separator else title, "url": url}
            if separator:
                record["pais_publicat"] = country
            records.append(record)
    return {**_page(records, offset, limit), **result,
            "estat": "entitats_publicades" if records else "sense_coincidencies_en_aquesta_pagina",
            "pagina_seguent": page + 1 if next_link else None}
