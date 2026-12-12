"""Public housing offices, protected-housing proceedings and municipal rent-zone evidence."""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs, quote, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup, NavigableString

from .discovery import MADRID, _download, official_url
from .education import _town
from .municipal_index import named_municipality
from .text import clip, fold, words

AGENCY = "https://agenciahabitatge.gencat.cat/ca/contacte/"
OFFICE_API = "https://agenciahabitatge.gencat.cat/_vti_bin/SearchService.svc/puntsinformacio"
REGISTER = "https://aplicacions.habitatge.gencat.cat/registre/"
PROCEEDINGS = REGISTER + "apuntate/01_sorteos.jsp"
NEWS = REGISTER + "noticias/03_noticias.jsp"
NEWS_DETAIL = REGISTER + "noticias/03_noticias_detalle.jsp"
SIGNUP = REGISTER + "paginas/pagina.jsp?idPagina=10"
LOCAL_GUIDE = "https://habitatge.gencat.cat/ca/ambits/Habitatge-proteccio-oficial/faqs-acces-habitatge/"
BARCELONA = "https://www.consorcihabitatge.barcelona/ca/acces-lhabitatge/registre-de-sollicitants"
ZONES = "https://habitatge.gencat.cat/ca/ambits/preus-ingressos-i-zones/limit-preu-lloguer/llistat-municipis-zmrt/"
RENT_GUIDE = "https://habitatge.gencat.cat/ca/ambits/preus-ingressos-i-zones/limit-preu-lloguer/"
OFFICE_TYPES = {"locals": "Oficines Locals d'Habitatge", "borses": "Borses d'Habitatge",
                "ofideute": "Oficina d'Ofideute", "territorials": "Serveis Territorials"}
OFFICE_FIELDS = {"Title": "nom", "Adreca": "adreca", "Municipi": "municipi", "Barri": "barri", "Horari": "horari",
                 "Telefon": "telefon", "Telefon2": "telefon_alternatiu", "Correu": "correu",
                 "CodiPostal": "codi_postal", "TramitaCedules": "tramita_cedules"}
DATE_LABELS = {"limit inscripcio": "limit_inscripcio", "public llistats provisionals": "llistes_provisionals",
               "fi termini allegacions": "fi_allegacions", "public llistats definitius": "llistes_definitives",
               "data sorteig": "data_sorteig"}
ROUTES = {"oficines": AGENCY, "adjudicacions": PROCEEDINGS, "anuncis": NEWS,
          "anunci": NEWS, "zones_tensades": ZONES, "registre": SIGNUP}


def _key(label):
    return " ".join(words(label))


def _town_key(label):
    before, separator, suffix = label.partition(",")
    if separator and _key(suffix) in {"el", "la", "els", "les", "l"}:
        label = f"{suffix} {before}"
    return _key(label)


def _plain(markup, sep=" "):
    return BeautifulSoup(str(markup or ""), "html.parser").get_text(sep, strip=True)


def _html(url, **params):
    source, _, body = _download(url, params=params or None, max_bytes=4_000_000)
    return source, BeautifulSoup(body, "html.parser")


def _url(base, link):
    url = quote(urljoin(base, link), safe=":/?&=%+@;,#[]()!'")
    return url if official_url(url) else None


def _date(value):
    if match := re.search(r"\b\d{2}/\d{2}/\d{4}\b", value):
        try:
            return datetime.strptime(match[0], "%d/%m/%Y").date().isoformat()
        except ValueError:
            return None
    return None


def _page(records, offset, limit):
    end = offset + limit
    return {"files": records[offset:end], "total": len(records), "seguent": end if end < len(records) else None}


def offices(town, office_type, offset, limit):
    if not town and office_type != "territorials":
        return {"estat": "cal_municipi", "font": AGENCY, "opcions": [], **_page([], offset, limit)}
    source, _, body = _download(OFFICE_API, params={"categoria": OFFICE_TYPES[office_type], "nom": town or ""})
    data = json.loads(body)
    if not isinstance(data, list):
        raise ValueError("El cercador d’oficines no ha retornat una llista.")
    records = []
    for raw in data:
        item = {}
        for name, label in OFFICE_FIELDS.items():
            value = _plain(raw.get(name), " · " if label == "horari" else " ")
            if value and value.casefold() not in {"none", "null"}:
                item[label] = value.zfill(5) if label == "codi_postal" and value.isdigit() else value
        if item.get("nom"):
            records.append(item)
    return {**_page(records, offset, limit), "estat": "punts_publicats" if records else "sense_coincidencies",
            "font": AGENCY, "font_dades": source, "municipi_consultat": town, "categoria": office_type}


def _local_register(town):
    _, soup = _html(LOCAL_GUIDE)
    anchor = next((p for p in soup.find_all("p") if "municipis que tenen registre propi" in fold(p.get_text(" ", strip=True))), None)
    items = anchor.find_next_sibling("ul") if anchor else None
    if not items or items.find_previous_sibling() is not anchor:
        return {"estat": "ambit_del_registre_no_verificat", "font": LOCAL_GUIDE,
                "destinacions": [LOCAL_GUIDE, SIGNUP, AGENCY]}
    local = {_town_key(li.get_text(" ", strip=True)) for li in items.select("li")}
    if _town_key(town) == "barcelona":
        return {"estat": "registre_barcelona", "font": LOCAL_GUIDE, "destinacions": [BARCELONA]}
    if _town_key(town) in local:
        return {"estat": "registre_local_publicat", "font": LOCAL_GUIDE, "destinacions": [LOCAL_GUIDE, AGENCY]}
    return {"estat": "registre_generalitat", "font": LOCAL_GUIDE, "destinacions": [SIGNUP, REGISTER]}


def registration(town):
    result = _local_register(town) if town else {"estat": "canals_publicats", "font": LOCAL_GUIDE,
                                                  "destinacions": [SIGNUP, LOCAL_GUIDE, BARCELONA]}
    return {**result, "municipi": town, "execucio": "no_verificada", "files": [], "seguent": None}


def _draw_rows(soup, source, include_closed):
    records = []
    for title in soup.select("span.txtMa"):
        table = title.find_parent("table")
        heading = table.find_previous("span", class_="tituloTipoExpediente") if table else None
        if not heading:
            continue
        label = heading.get_text(" ", strip=True)
        active = _key(label) == "expedients actius"
        if not active and (not include_closed or _key(label) != "expedients tancats"):
            continue
        record = {"titol": " ".join(title.stripped_strings), "estat_publicat": label, "url": source}
        for field in table.select("span.txtNa"):
            key = _key(field.get_text(" ", strip=True))
            value = field.next_sibling
            if not isinstance(value, NavigableString):
                continue
            if key == "municipi":
                record["municipi"] = value.strip()
            if key in DATE_LABELS and (found := _date(value)):
                record[DATE_LABELS[key]] = found
        bases = []
        for icon in table.select('a[href] img[alt="Bases"]'):
            if base := _url(source, icon.parent["href"]):
                bases.append(base)
        record["bases"] = list(dict.fromkeys(bases))
        if cutoff := record.get("limit_inscripcio"):
            record["limit_inscripcio_superat"] = cutoff < datetime.now(MADRID).date().isoformat()
        if record["titol"]:
            records.append(record)
    return records


def adjudications(town, include_closed, offset, limit):
    source, index = _html(PROCEEDINGS)
    active = []
    for anchor in index.select('a[href*="01_sorteos.jsp"][href*="ambito="]'):
        name = anchor.get_text(" ", strip=True)
        if name and (url := _url(source, anchor["href"])):
            active.append({"municipi": name, "url": url})
    if not town:
        return {**_page(active, offset, limit), "estat": "municipis_publicats", "font": source,
                "abast": "municipis_amb_procediment_obert_al_registre", "disponibilitat": "no_verificada"}
    municipality = next((option["value"] for option in index.select("select option[value]")
                         if _town_key(option.get_text(" ", strip=True)) == _town_key(town)
                         and option["value"].isdigit()), None)
    if not municipality:
        return {**_page([], offset, limit), "estat": "municipi_no_localitzat", "font": source,
                "municipi": town, "canals_alternatius": [BARCELONA] if _town_key(town) == "barcelona" else [LOCAL_GUIDE]}
    url, page = _html(PROCEEDINGS, ambito=municipality)
    records = _draw_rows(page, url, include_closed)
    return {**_page(records, offset, limit), "estat": "expedients_publicats" if records else "sense_expedients_publicats",
            "municipi": town, "font": url, "abast": "registre_HPO", "disponibilitat": "no_verificada",
            "canals_alternatius": [BARCELONA, NEWS] if _town_key(town) == "barcelona" else [NEWS, LOCAL_GUIDE]}


def announcements(page, town, query, offset, limit):
    source, soup = _html(NEWS, numpagactual=page)
    records = []
    for anchor in soup.select("a.not[href]"):
        url = _url(source, anchor["href"])
        if not url or not re.fullmatch(r"\d{1,12}", identifier := parse_qs(urlsplit(url).query).get("idNoticia", [""])[0]):
            continue
        title = anchor.get_text(" ", strip=True)
        normalized = " " + _key(title) + " "
        if town and f" {_town_key(town)} " not in normalized or query and not set(words(query)) <= set(words(title)):
            continue
        published = anchor.parent.find_previous_sibling("div", class_="notizd")
        records.append({"id": identifier, "titol": title, "url": url,
                        "tipus_publicacio": "alerta" if fold(title).startswith("alerta") else "anunci",
                        "data_publicacio": _date(published.get_text(" ", strip=True)) if published else None})
    future = {int(value) for anchor in soup.select('a[href*="numpagactual="]')
              if (value := parse_qs(urlsplit(anchor["href"]).query).get("numpagactual", [""])[0]).isdigit()}
    return {**_page(records, offset, limit), "estat": "anuncis_publicats" if records else "sense_coincidencies_a_la_pagina",
            "font": source, "pagina": page, "pagina_seguent": min((n for n in future if n > page), default=None),
            "abast": "pagina_del_tauler_HPO", "disponibilitat": "no_verificada"}


def announcement(identifier, offset, limit):
    source, soup = _html(NEWS_DETAIL, idNoticia=identifier)
    main = soup.select_one("#contInt .ContenidoGral")
    if not main or not (title := main.find("strong")):
        return {**_page([], offset, limit), "estat": "anunci_no_localitzat", "font": source}
    docs = []
    for a in main.select("a[href]"):
        if (url := _url(source, a["href"])) and urlsplit(url).path.lower().endswith(".pdf"):
            docs.append({"titol": a.get_text(" ", strip=True), "url": url})
    return {**_page(docs, offset, limit), "estat": "anunci_publicat", "font": source,
            "titol": title.get_text(" ", strip=True), "data_publicacio": _date(main.get_text(" ", strip=True))}


def rent_zones(town, offset, limit):
    source, soup = _html(ZONES)
    records = []
    for heading in soup.select("[data-crawling=blocks] h2, [data-crawling=blocks] h3"):
        title = heading.get_text(" ", strip=True)
        match = re.search(r"dels\s+(\d+)\s+municipis.*?Resolució\s+([A-Z]+/\d+/\d{4})", title)
        if not match:
            continue
        labels = [li.get_text(" ", strip=True) for li in heading.parent.select("li")]
        if len(labels) != int(match[1]):
            raise ValueError("El llistat de municipis no coincideix amb el recompte publicat.")
        records.extend({"municipi": label, "resolucio": match[2]} for label in labels)
    if not records:
        raise ValueError("No s’han pogut identificar els llistats de municipis publicats.")
    selected = [row for row in records if not town or _town_key(row["municipi"]) == _town_key(town)]
    return {**_page(selected, offset, limit), "estat": "llistat_publicat" if selected else "municipi_no_figura_al_llistat",
            "font": source, "guia": RENT_GUIDE, "municipi": town, "abast": "llistats_publicats_per_Habitatge",
            "aplicacio_al_contracte": "no_verificada"}


def housing(mode, place, query, office_type, page, identifier, include_closed, offset, limit):
    options = _town(place)
    if place and len(options) != 1:
        return {"estat": "cal_municipi", "font": ROUTES[mode], "opcions": [name for name, _ in options],
                "files": [], "seguent": None}
    town = options[0][0] if options else None
    if mode == "oficines":
        return offices(town, office_type, offset, limit)
    if mode == "adjudicacions":
        return adjudications(town, include_closed, offset, limit)
    if mode == "anuncis":
        return announcements(page, town, query, offset, limit)
    if mode == "anunci":
        return announcement(identifier, offset, limit)
    if mode == "registre":
        return registration(town)
    return rent_zones(town, offset, limit)


def chat_args(question):
    text = fold(question)
    if re.search(r"\b(?:zona\w*\s+(?:de mercat residencial )?tens(?:ad|ionad)\w*|mercat residencial tensat|mercado residencial tensionado)\b", text):
        return {"mode": "zones_tensades", "municipi": question}
    if re.search(r"\b(?:serveis?|oficin\w*) territorials? d habitatge\b", " ".join(words(question))):
        return {"mode": "oficines", "tipus_oficina": "territorials"}
    if re.search(r"\b(?:ofideute|oficin\w*\s+(?:local\w*\s+)?(?:d )?habitatge|"
                 r"oficin\w*\s+(?:local\w*\s+)?de vivienda|bors\w* de mediacio|bolsa de mediacion)\b",
                 " ".join(words(question))):
        kind = "ofideute" if "ofideute" in text else "borses" if re.search(r"\b(?:bors|bols)", text) else "locals"
        return {"mode": "oficines", "tipus_oficina": kind, "municipi": question}
    hpo = re.search(r"\b(?:hpo|vpo|habitatg\w* (?:amb )?protegit\w*|habitatg\w* (?:amb|de) proteccio oficial|"
                    r"promocions? (?:d[e’'] )?proteccio oficial|viviend\w* (?:de proteccion oficial|protegid\w*))\b", text)
    if not hpo:
        return None
    if re.search(r"\b(?:registre|registro|inscri\w*|apunt\w*)\b", text):
        return {"mode": "registre", **({"municipi": question} if re.search(r"\b(?:a|en)\s+\w+", text) else {})}
    if re.search(r"\b(?:anuncis?|anuncios?|avisos?|alertes?)\b", text):
        if identifier := re.search(r"\b(?:anunci|anuncio)\s+(?:hpo\s+)?([0-9]{1,12})\b", text):
            return {"mode": "anunci", "id_anunci": identifier[1]}
        return {"mode": "anuncis", **({"municipi": question} if re.search(r"\b(?:a|en)\s+\w+", text) else {})}
    if re.search(r"\b(?:adjudic\w*|promocio\w*|promocion\w*|sortei\w*|ofert\w*|disponib\w*|trobar|buscar)\b", text):
        return {"mode": "adjudicacions", **({"municipi": question} if re.search(r"\b(?:a|en)\s+\w+", text) else {})}
    return None


# Additional publishers are keyed by the authority they serve.
MUNICIPAL_HPO = {"Sant Just Desvern": "https://promunsa.cat/concursos-i-licitacions/immobles/"}
@lru_cache(maxsize=1)
def _published_calls():
    path = Path(__file__).resolve().parents[1] / "data" / "municipal-hpo.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


MONTHS = dict(zip(
    "gener febrer març abril maig juny juliol agost setembre octubre novembre desembre".split(),
    range(1, 13),
))
HPO_DATE = r"(\d{1,2}) d(?:e |[’'])(" + "|".join(MONTHS) + r") de (\d{4})"


def _publisher_page(url):
    source, _, body = _download(url, timeout=4, max_bytes=2_000_000)
    if urlsplit(source).netloc != urlsplit(url).netloc:
        raise ValueError("La pàgina ha canviat de publicador.")
    return source, BeautifulSoup(body, "html.parser")


def _read_municipal_call(url):
    source, soup = _publisher_page(url)
    heading = soup.find("h1")
    if not heading:
        return None
    title = heading.get_text(" ", strip=True)
    if not re.search(r"\b(?:convocatoria|adjudicacio)\b", fold(title)):
        return None
    content = " ".join(soup.stripped_strings)
    deadline = re.search(r"(?:es poden presentar fins al|finalitza (?:el )?(?:\w+ )?) "
                         + HPO_DATE, content, re.IGNORECASE)
    if not deadline:
        return None
    day, month, year = deadline.groups()
    cutoff = date(int(year), MONTHS[month.lower()], int(day)).isoformat()
    published = soup.find("time")
    published_at = published.get("datetime", "")[:10] if published else ""
    today = datetime.now(MADRID).date().isoformat()
    if cutoff < today or (published_at and published_at > today):
        return None

    links = {}
    for a in soup.select("a[href]"):
        label = fold(a.get_text(" ", strip=True))
        href = _url(source, a["href"])
        if not href:
            continue
        if "registre electronic" in label and urlsplit(href).hostname == "seu-e.cat":
            links["url_tramitar"] = href
        elif "sollicitud" in label and "annex" in label and href.lower().endswith(".pdf"):
            links["formulari"] = href
    return {
        "titol": title, "url": source, "limit_inscripcio": cutoff,
        "limit_publicat": f"{day} de {month} de {year}",
        "requereix_registre": "resolucio favorable d inscripcio" in _key(content),
        **links,
    }


def _municipal_calls(index):
    source, soup = _publisher_page(index)
    urls = {}
    for a in soup.select("a[href]"):
        url = _url(source, a["href"])
        title = fold(a.get_text(" ", strip=True))
        if (url and urlsplit(url).netloc == urlsplit(source).netloc
                and re.search(r"\bconvocatoria", title)
                and re.search(r"\b(?:proteccio oficial|hpo)\b", title)):
            urls[url] = None

    def read(url):
        try:
            return _read_municipal_call(url)
        except (httpx.HTTPError, ValueError):
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        return [row for row in pool.map(read, list(urls)[:6]) if row]


def open_housing(place):
    """Verify application deadlines across the HPO register and known local publishers."""
    town = named_municipality(place)
    if not town:
        try:
            towns = _town(place)
        except (httpx.HTTPError, ValueError):
            towns = []
        if len(towns) != 1:
            return {"opcions": [name for name, _ in towns], "resultats": [], "fonts": []}
        town = towns[0][0]
    publisher = MUNICIPAL_HPO.get(town)
    now = datetime.now(MADRID)
    today = now.date().isoformat()
    published = _published_calls().get(town)
    if publisher and published:
        checked = datetime.fromisoformat(published["checked_at"])
        recent = [row for row in published["calls"] if row["limit_inscripcio"] >= today]
        if recent and timedelta(0) <= now - checked < timedelta(hours=24):
            return {"municipi": town, "resultats": recent, "fonts": [publisher], "comprovada": checked.date().isoformat()}

    def regional():
        try:
            data = adjudications(town, False, 0, 100)
        except (httpx.HTTPError, ValueError):
            return [], PROCEEDINGS
        return [row for row in data["files"] if row.get("limit_inscripcio", "") >= today], data["font"]

    if publisher:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(regional)
            try:
                local = _municipal_calls(publisher)
            except (httpx.HTTPError, ValueError):
                local = []
            region, registry = pending.result()
    else:
        local = []
        region, registry = regional()
    return {"municipi": town, "resultats": local + region,
            "fonts": [url for url in (publisher, registry) if url]}


def open_housing_reply(place):
    value = open_housing(place)
    town = value.get("municipi")
    if not town:
        options = value["opcions"]
        return "Quin municipi vols consultar?" + (" " + " o ".join(options) + "?" if options else ""), None
    calls = value["resultats"]
    if not calls:
        return (f"No he pogut confirmar cap termini obert per a {town} a les fonts consultades. "
                "Comprova els darrers avisos als portals oficials.", {
                    "titol": f"Habitatge protegit · {town}", "url": value["fonts"][0], "sources": value["fonts"],
                })
    first, *more = calls
    lines = []
    alternatives = []
    for record in calls:
        cutoff = record.get("limit_publicat") or datetime.fromisoformat(record["limit_inscripcio"]).strftime("%d/%m/%Y")
        lines.append(f"{clip(record['titol'], 180)}. Termini publicat fins al {cutoff}.")
        if record.get("requereix_registre"):
            lines.append("Cal constar al Registre de Sol·licitants d’HPO per al municipi en la modalitat de lloguer.")
        if record.get("formulari"):
            alternatives.append({"titol": "Descarregar l’annex de sol·licitud", "url": record["formulari"]})
    if checked := value.get("comprovada"):
        lines.append("Font municipal consultada el " + datetime.fromisoformat(checked).strftime("%d/%m/%Y") + ".")
    alternatives.extend({"titol": row["titol"], "url": row["url"]} for row in more)
    card = {"titol": f"Convocatòries d’habitatge protegit · {town}", "url": first["url"],
            "alternatives": alternatives, "sources": list(dict.fromkeys([first["url"], *value["fonts"]]))}
    if first.get("url_tramitar"):
        card.update(url_tramitar=first["url_tramitar"], url_tramitar_titol="Obrir el registre electrònic")
    return " ".join(lines), card
