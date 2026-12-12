"""Public mediation registers and judicial guidance contacts."""
import re
from functools import lru_cache
from io import BytesIO
from time import time
from urllib.parse import urljoin, urlsplit
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

import httpx
from bs4 import BeautifulSoup, NavigableString

from .climate_office import _sheet_cells, _xml
from .discovery import _download, official_url
from .environmental_assessment import _get
from .justice import EMAIL, FACILITIES, _place, question_places
from .sports import rows as socrata_rows
from .text import words

BASE = "https://justicia.gencat.cat/ca/ambits/mediacio/mediacio_dretprivat/"
VICTIMS = "https://seujudicial.gencat.cat/ca/que-cal-fer-si/soc-victima-de/soc-victima-dun-delicte/"
SOURCES = {
    "soj": "https://seujudicial.gencat.cat/ca/que_cal_fer/orientacio_juridica",
    "som": BASE + "serveis_d_informacio_arre/",
    "privats": BASE + "professionals_mediacio/cens_serveis_privats/",
    "ciutadana": BASE + "professionals_mediacio/registre_mediacio_ciutadana/",
    "mediadors": BASE + "professionals_mediacio/registre_de_mediadors/",
    "mapa": BASE + "masc/mapa-de-serveis/",
    "siovd": VICTIMS + "servei-dinformacio-i-orientacio-telematica-a-la-victima-del-delicte",
}
CATEGORIES = {
    "soj": "Justícia|Oficines del Servei d'Orientació Jurídica||",
    "som": "Justícia|Serveis d'orientació mediadora (SOM)||",
}
PHONE = re.compile(r"(?<!\d)(?:\d[ .-]*){8}\d(?!\d)")
DATE = re.compile(r"\b\d{2}[./]\d{2}[./]\d{4}\b")


def _key(value):
    return " ".join(words(value))


def _text(node):
    return " ".join(node.get_text(" ", strip=True).split())


def _assets(source, main):
    for tag in main.select("a[href]"):
        yield urljoin(source, tag["href"])


@lru_cache(maxsize=5)
def _directory(mode, hour):
    category = CATEGORIES[mode].replace("'", "''")
    _, records = socrata_rows(FACILITIES, **{"$where": f"categoria='{category}'", "$limit": 500, "$order": "nom"})
    result = []
    for row in records:
        via, number = row.get("via", "").strip(), row.get("num", "").strip()
        if number and not re.search(rf"(?<!\w){re.escape(number)}(?!\w)", via, re.I):
            via = f"{via} {number}".strip()
        hours = row.get("propietats", "").partition("|")[2].split("|", 1)[0]
        result.append({"nom": row["nom"], "municipi": row.get("poblacio"), "comarca": row.get("comarca"),
                       "municipis_indicats_nom": question_places(row["nom"]),
                       "adreca": via, "telefon": row.get("telefon1"), "horari_font": _text(BeautifulSoup(hours, "html.parser")),
                       "url": f'{FACILITIES}?idequipament={row["idequipament"]}'})
    return result


def _register_rows(source, main):
    blocks = []
    for body in main.select("[data-crawling='principal-body']"):
        for element in body.descendants:
            if getattr(element, "name", None) == "strong" and not element.find_parent("strong"):
                if title := _text(element):
                    blocks.append((title, []))
            if isinstance(element, NavigableString) and blocks and not element.find_parent("strong"):
                if line := " ".join(element.split()):
                    blocks[-1][1].append(line)
    records = []
    for title, lines in blocks:
        town = None
        address = []
        contact = []
        for line in lines:
            if re.match(r"^(?:Tel\b|Telèfon\b|Fax\b|Correu\b)", line, re.I) or EMAIL.search(line):
                contact.append(line)
            elif not contact and (postal := re.search(r"\b\d{5}\b", line)):
                town = line[postal.end():].strip(" ,.-") or line[:postal.start()].strip(" ,.-")
                address.append(line)
            elif not contact:
                address.append(line)
        records.append({"nom": title, "municipi": town, "adreca": " · ".join(address),
                        "telefons": [phone for line in contact if not line.lower().startswith("fax")
                                     for phone in PHONE.findall(line)],
                        "correus": [email for line in contact for email in EMAIL.findall(line)], "url": source})
    return records


def _professional_rows(source, main):
    target = next((url for url in _assets(source, main) if official_url(url)
                   and urlsplit(url).path.lower().endswith(".xlsx")), None)
    if not target:
        raise ValueError("No s’ha trobat el full del registre.")
    file_url, _, body = _download(target, max_bytes=2_000_000)
    with ZipFile(BytesIO(body)) as archive:
        strings = ["".join(item.itertext()) for item in _xml(archive, "xl/sharedStrings.xml")]
        cells = _sheet_cells(_xml(archive, "xl/worksheets/sheet1.xml"), strings)
    header = ("partit judicial", "municipi", "ambits", "primer cognom", "segon cognom", "nom")
    if tuple(_key(cells.get(f"{col}9", "")) for col in "BCDEFG") != header:
        raise ValueError("Ha canviat la capçalera del registre de mediadors.")
    records = []
    fields = ("partit_judicial", "municipi", "ambits_font", "cognom1", "cognom2", "nom_propi",
              "adreca", "codi_postal", "telefon", "correu", "espai_accessible_font", "videoconferencia_font", "pertinenca")
    for index in sorted(int(cell[1:]) for cell in cells if re.fullmatch(r"G\d+", cell) and int(cell[1:]) > 9):
        row = {field: cells.get(f"{col}{index}", "").strip() or None for col, field in zip("BCDEFGHIJKLMN", fields)}
        if row["nom_propi"] and row["cognom1"] and row["ambits_font"]:
            name = " ".join(row.pop(field) for field in ("nom_propi", "cognom1", "cognom2") if row[field])
            records.append({**row, "nom": name, "fila_excel": index, "url": file_url})
    date = DATE.search(cells.get("B5", ""))
    return file_url, date[0] if date else None, records


@lru_cache(maxsize=12)
def _data(mode, hour):
    guide = SOURCES[mode]
    if mode in CATEGORIES:
        return guide, None, _directory(mode, hour), None
    source, soup = _get(guide)
    main = soup.select_one("main") or soup
    if mode == "mediadors":
        return _professional_rows(source, main) + (None,)
    if mode == "mapa":
        link = next((tag["src"] for tag in main.select("iframe[src]")
                     if urlsplit(tag["src"]).hostname == "app.powerbi.com"), None)
        return source, None, [], link
    if mode == "siovd":
        paragraph = next((p for p in soup.select("p") if "(SIOVD)" in _text(p) and EMAIL.search(_text(p))), None)
        if paragraph is None:
            raise ValueError("No s’ha trobat el contacte del SIOVD.")
        text = _text(paragraph)
        hours = re.search(r"de dilluns a divendres, de \d+ a \d+ hores", text, re.I)
        row = {"nom": "Servei d’informació i orientació a persones víctimes d’un delicte (SIOVD)",
               "telefons": PHONE.findall(text), "correus": EMAIL.findall(text),
               "horari_font": hours[0] if hours else None, "url": source}
        return source, None, [row], None
    stamp = re.search(r"Data d.actualització:\s*(" + DATE.pattern + ")", _text(main))
    return source, stamp[1] if stamp else None, _register_rows(source, main), None


def _municipalities(row):
    places = [row.get("municipi") or "", *row.get("municipis_indicats_nom", [])]
    return {_place(place) for place in places}


def lookup(mode, town, district, scope, query, accessible, video, start, limit):
    guide = SOURCES[mode]
    base = {"mode": mode, "font": guide, "resultats": [], "seguent": None}
    try:
        source, date, rows, viewer = _data(mode, int(time()) // 3600)
    except (httpx.HTTPError, ValueError, KeyError, IndexError, BadZipFile, ParseError):
        return {**base, "estat": "font_no_disponible"}
    if mode == "mapa":
        return {**base, "estat": "consulta_client_no_verificada" if viewer else "font_no_disponible",
                "visor": viewer}
    if not rows:
        return {**base, "estat": "font_no_disponible"}
    terms = set(words(query or ""))
    visible = [row for row in rows if (not town or _place(town) in _municipalities(row))
               and (not district or _place(district) == _place(row.get("partit_judicial") or ""))
               and (not scope or _key(scope) in _key(row.get("ambits_font") or ""))
               and (not accessible or _key(row.get("espai_accessible_font") or "") == "si")
               and (not video or _key(row.get("videoconferencia_font") or "") == "si")
               and terms <= set(words(row["nom"]))]
    end = start + limit
    return {**base, "estat": "correcte" if visible else "sense_resultats", "fitxer_oficial": source,
            "data_font": date, "total": len(visible), "resultats": visible[start:end],
            "seguent": end if end < len(visible) else None}


def arguments(question):
    text = _key(question)
    candidates = (
        (r"siovd|telefon d atencio a (?:les )?victimes|telefon.*victima.*delicte|orientacio.*victima.*delicte|"
         r"soc victima d un delicte|he estat victima d un delicte", "siovd"),
        (r"mapa (?:de )?(?:serveis )?(?:masc|mediacio)|mapa de serveis i professionals", "mapa"),
        (r"registre (?:de |dels )?mediadors|mediadors? (?:en actiu|actius)|"
         r"mediador(?:a|s|es)? (?:familiars?|de familia|de dret privat)", "mediadors"),
        (r"mediacio ciutadana|mediacion ciudadana|mediacio comunitaria", "ciutadana"),
        (r"cens.*mediacio|serveis privats de mediacio|servicios privados de mediacion", "privats"),
        (r"orientacio mediadora|orientacion mediadora|serveis? som|oficina som|telefon del som", "som"),
        (r"orientacio juridica|orientacion juridica|soj", "soj"),
    )
    for pattern, mode in candidates:
        if re.search(rf"\b(?:{pattern})\b", text):
            args = {"mode": mode}
            if mode == "mediadors":
                if re.search(r"\bfamilia(?:rs?)?\b", text):
                    args["ambit"] = "família"
                elif "dret privat" in text:
                    args["ambit"] = "dret privat"
                if re.search(r"\b(?:espai accessible|accessibilitat|despatx accessible)\b", text):
                    args["espai_accessible"] = True
                if re.search(r"\b(?:video ?conferencia|en linia)\b", text):
                    args["videoconferencia"] = True
            return args
    return None
