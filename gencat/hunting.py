"""Public hunting geography, notices and official season documents."""
import re
from datetime import date, timedelta
from functools import lru_cache
from io import BytesIO
from time import time
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .discovery import _download, official_url
from .territori import geography
from .text import words
from .wfs import question_point

HOME = "https://agricultura.gencat.cat/ca/ambits/medi-natural/casa/"
MAP_GUIDE = HOME + "terrenys-cinegetics/cartografia/"
VIEWER = "https://sig.gencat.cat/visors/Cacera.html"
CALENDAR = HOME + "guia-cacador/periodes-habils-caca/"
NOTICE = HOME + "autoritzacions-i-tramits/batudes-en-periode-habil.-comunicacio-i-resultat/"
DRAW_BASE = HOME + "guia-cacador/sortejos-i-subhastes/"
DRAW = DRAW_BASE + "convocatories-resultats/"
DEADLINES = DRAW_BASE + "sollicituds/"
PORTS = "https://parcsnaturals.gencat.cat/ca/xarxa-de-parcs/ports/gaudeix-del-parc/consells/regulacio-dactivitats/"
PERMIT = ("https://tramits.gencat.cat/ca/tramits/tramits-temes/"
          "9150_Permis-de-caca-a-les-reserves-nacionals-de-caca-de-Catalunya")
SOURCES = {"terrenys": MAP_GUIDE, "batudes": NOTICE, "temporada": CALENDAR, "sortejos": DRAW,
           "terminis": DEADLINES, "calendari_ports": PORTS}
SERVICE = "FAUNA"
AREAS = {"figures": "FAUNA_AGESCIN", "sectors": "FAUNA_APC_CATAL_SECTORS"}
MATRICULA = re.compile(r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)?", re.I)
CODE_IN_QUESTION = re.compile(r"\b(?:[BGILT]-(?:RF|RC)?\d{3,6}|(?:ZCC|RNC|RNI|RNP)-?\d{1,5}|ZAP)\b", re.I)
FIGURES = {"privada": "Àrea Privada de Caça", "local": "Àrea Local de Caça",
           "controlada": "Zona de Caça Controlada", "reserva_nacional": "Reserva Nacional de Caça",
           "refugi_de_caca": "Refugi de Caça", "refugi_de_fauna": "Refugi de Fauna Salvatge"}
SEASON = re.compile(r"\b(20\d{2})\s*[-/]\s*(?:20)?\d{2}\b")
MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
CATALAN_MONTHS = ("gener", "febrer", "marc", "abril", "maig", "juny", "juliol", "agost",
                  "setembre", "octubre", "novembre", "desembre")
PORTS_PLACES = ("beseit", "arnes", "horta de sant joan", "alfara de carles", "tortosa", "roquetes",
                "mas de barberans", "la senia", "pobla de benifassa", "vallcanera", "carlares")
AREAS_FIELDS = {"OBJECTID": "id_font", "MATRICULA": "matricula", "NOM": "nom", "FIGURA_CIN": "figura",
                "TM": "municipis_font", "COM": "comarques_font", "PROV": "provincia_font",
                "AREA_HA": "superficie_ha", "ID_SECTOR": "id_sector", "NOM_SECTOR": "nom_sector",
                "AREA_SECTO": "superficie_sector_ha", "DAT_ACT": "data_actualitzacio_font"}
NOTICE_FIELDS = {"OBJECTID": "id_font", "MATRICULA": "matricula", "ESPECIE": "especie_font",
                 "DATA_SOL": "data_comunicacio_font", "DATA_PREVI": "data_prevista_font", "DURADA_PRE": "durada_font"}


@lru_cache(maxsize=10)
def _document(url, hour):
    source, _, body = _download(url, max_bytes=2_500_000)
    return source, BeautifulSoup(body, "html.parser")


def _key(value):
    return " ".join(words(value or ""))


def _label(anchor):
    return re.sub(r"\(?\s*Obre en una nova finestra\s*\)?", "", " ".join(anchor.stripped_strings)).strip(" .")


def _links(container, base):
    seen = set()
    for anchor in container.select("a[href]"):
        href, title = anchor["href"].strip(), _label(anchor)
        if not title or href.startswith("#"):
            continue
        url = urljoin(base, href)
        if url not in seen and official_url(url):
            seen.add(url)
            yield title, url


@lru_cache(maxsize=8)
def _summary_year(url, hour):
    try:
        _, _, content = _download(url, pdf_max_bytes=4_000_000)
        reader = PdfReader(BytesIO(content))
        if not reader.pages:
            return None
        text = " ".join(reader.pages[0].extract_text().split())
    except (PdfReadError, httpx.HTTPError, ValueError, TypeError, NotImplementedError):
        return None
    year = re.search(r"\b(?:temporada|campanya)\s+" + SEASON.pattern, text, re.IGNORECASE)
    return int(year[1]) if year else None


def _season(year, hour):
    source, page = _document(CALENDAR, hour)
    home, home_page = _document(HOME, hour)
    rows = {}
    for title, url in (*_links(page, source), *_links(home_page, home)):
        label, path = _key(title), urlsplit(url).path
        heading = SEASON.search(title)
        if not heading:
            continue
        row = {"titol": title, "url": url, "temporada_titol": int(heading[1])}
        if "resolucio de vedes" in label and urlsplit(url).hostname == "dogc.gencat.cat":
            row["tipus"] = "modificacio" if "modificacio" in label else "resolucio"
        elif any(label.startswith(prefix) for prefix in ("mitja veda", "caca major", "caca menor")) and path.endswith(".pdf"):
            row["tipus"] = "resum_orientatiu"
            if filename := SEASON.search(path):
                row["temporada_fitxer"] = int(filename[1])
                row["discrepancia_temporada"] = row["temporada_fitxer"] != row["temporada_titol"]
                if row["discrepancia_temporada"] and (content_year := _summary_year(url, hour)):
                    row["temporada_contingut"] = content_year
        else:
            continue
        rows.setdefault(url, row)
    if not rows:
        raise ValueError("La guia de vedes no publica els documents esperats.")
    available = sorted({r["temporada_titol"] for r in rows.values() if r["tipus"] == "resolucio"}, reverse=True)
    chosen = year if year is not None else next(iter(available), None)
    selected = [r for r in rows.values()
                if r.get("temporada_contingut", r.get("temporada_fitxer", r["temporada_titol"])) == chosen]
    return sorted(selected, key=lambda r: r["tipus"] == "resum_orientatiu"), {
        "temporada": chosen, "temporades_normativa_publicades": available,
        "estat_buit": "temporada_no_publicada", "font_modificacions": HOME,
    }


def _draws(year, query, hour):
    url, page = _document(DRAW, hour)
    rows = []
    for block in page.select(".llistat_collapse_cont > .panel"):
        heading = block.select_one(".panel-heading h2")
        if heading is None:
            continue
        title = " ".join(heading.stripped_strings)
        if not title:
            continue
        parent = block.find_parent(class_="fpca_article")
        marker = parent.select_one("h2") if parent else None
        year_match = re.search(r"\b20\d{2}\b", marker.get_text(" ", strip=True)) if marker else None
        item_year = int(year_match[0]) if year_match else None
        if year and item_year != year or query and _key(query) not in _key(title):
            continue
        anchor = heading.find("a", href=True)
        rows.append({"titol": title, "any_font": item_year,
                     "url": urljoin(url, anchor["href"]) if anchor and anchor["href"].startswith("#") else url,
                     "documents": [{"titol": label, "url": link} for label, link in _links(block, url)]})
    return rows, {"tramit_permis": PERMIT}


def _deadlines(query, hour):
    _, page = _document(DEADLINES, hour)
    rows = []
    for table in page.select("table"):
        headings = [_key(t.get_text(" ", strip=True)) for t in table.select("tr:first-child th, tr:first-child td")]
        if headings != ["especie", "tipus", "termini"]:
            continue
        species = []
        for line in table.select("tr"):
            cells = [td.get_text(" / ", strip=True) for td in line.find_all("td", recursive=False)]
            if len(cells) != 3 or _key(cells[2]) == "termini":
                continue
            name, category, window = cells
            if name:
                species = name.split(" / ")
            if not query or _key(query) in _key(" ".join(species)):
                rows.append({"especies_font": species, "tipus_font": category, "termini_font": window})
        return rows, {"tramit_permis": PERMIT, "abast": "terminis_generals_publicats"}
    raise ValueError("La guia de sol·licituds no publica la taula esperada.")


def _ports_columns(header, dates, year):
    months = [CATALAN_MONTHS.index(token) + 1 for token in words(header) if token in CATALAN_MONTHS]
    spans = list(re.finditer(r"\b\d{1,2}\b", dates))
    starts = [0, *(i for i in range(1, len(spans)) if int(spans[i][0]) <= int(spans[i-1][0]))]
    if not months or len(starts) != len(months):
        raise ValueError("El calendari dels Ports té columnes de data desconegudes.")
    columns = []
    for entry, month, start, end in zip(range(len(months)), months, starts, [*starts[1:], len(spans)]):
        if entry and month < months[entry - 1]:
            year += 1
        for cell in spans[start:end]:
            columns.append(((cell.start() + cell.end() - 1) / 2, date(year, month, int(cell[0]))))
    return columns


@lru_cache(maxsize=4)
def _ports_calendar(hour):
    url, soup = _document(PORTS, hour)
    pdf = next((link for title, link in _links(soup, url)
                if _key(title) == "calendari de batudes" and urlsplit(link).path.endswith(".pdf")), None)
    if not pdf:
        raise ValueError("El parc no publica l’enllaç esperat del calendari.")
    _, _, raw = _download(pdf, pdf_max_bytes=2_000_000)
    try:
        pages = PdfReader(BytesIO(raw)).pages
        if len(pages) != 1:
            raise ValueError("El calendari dels Ports ha canviat de format.")
        lines = [line.rstrip() for line in pages[0].extract_text(extraction_mode="layout").splitlines() if line.strip()]
    except (PdfReadError, NotImplementedError) as error:
        raise ValueError("El calendari PDF dels Ports no es pot llegir.") from error
    header = next((i for i, line in enumerate(lines) if "municipi o propietat" in _key(line)), None)
    season = SEASON.search(" ".join(lines[:header])) if header is not None else None
    if not season or len(lines) < header + 4:
        raise ValueError("El calendari no publica la capçalera esperada.")
    columns = _ports_columns(lines[header], lines[header + 2], int(season[1]))
    rows = []
    for line in lines[header + 3:]:
        totals = re.search(r"\s+(\d+)\s+(\d+)\s+(\d+)\s*$", line)
        if not totals:
            raise ValueError("El calendari no publica els totals esperats.")
        split = int(columns[0][0]) - 1
        place = line[:split].strip()
        marked = []
        for mark in re.finditer(r"\bX\b", line, re.IGNORECASE):
            if not split <= mark.start() < totals.start():
                continue
            position, day = min(columns, key=lambda col: abs(col[0] - mark.start()))
            if abs(position - mark.start()) > 1.25:
                raise ValueError("Una marca del calendari no coincideix amb una data publicada.")
            marked.append(day)
        saturdays, other, total = map(int, totals.groups())
        if (not place or len(marked) != total or len(set(marked)) != total
                or sum(d.weekday() == 5 for d in marked) != saturdays or saturdays + other != total):
            raise ValueError("Les dates extretes no coincideixen amb els totals publicats.")
        rows.extend({"lloc_font": place, "dia": day.isoformat(), "estat": "previsio_publicada"} for day in marked)
    if not rows:
        raise ValueError("El calendari dels Ports no publica dates llegibles.")
    return pdf, sorted(rows, key=lambda r: (r["dia"], r["lloc_font"])), int(season[1]), [d for _, d in columns]


def _map_result(layer, fields, point, bbox, offset, limit, filters=None, text_filters=None):
    result = geography("elements", SERVICE, layer, None, bbox, point, False, offset, limit, filters,
                       public_fields=fields, order_by="OBJECTID", text_filters=text_filters)
    for row in result["resultats"]:
        row["propietats"] = {fields[key]: value.strip() if isinstance(value, str) else value
                             for key, value in row["propietats"].items() if key in fields and value is not None}
    return result


def map_lookup(mode, query, code, county, kind, day, point, bbox, offset, limit, figure=None):
    filters = {"MATRICULA": code.upper()} if code else {}
    if mode == "batudes":
        if day:
            filters["DATA_PREVI"] = f"{day.day:02d}-{MONTHS[day.month - 1]}-{str(day.year)[-2:]}"
        result = _map_result("FAUNA_BATUDES", NOTICE_FIELDS, point, bbox, offset, limit, filters)
        return {**result, "mode": mode, "font": NOTICE, "visor": VIEWER,
                "dia_consultat": day.isoformat() if day else None, "vigencia": "vigencia_no_verificada",
                "abast": "previsions_comunicades"}
    text_filters = {k: v for k, v in {"NOM": query, "COM": county}.items() if v}
    if figure is not None:
        filters["FIGURA_CIN"] = FIGURES[figure]
    result = _map_result(AREAS[kind], AREAS_FIELDS, point, bbox, offset, limit, filters, text_filters)
    return {**result, "mode": mode, "font": MAP_GUIDE, "visor": VIEWER, "abast": "limits_cartografics_orientatius"}


def document_lookup(mode, query, year, offset, limit, day=None):
    hour = int(time()) // 3600
    if mode == "temporada":
        rows, extra = _season(year, hour)
    elif mode == "sortejos":
        rows, extra = _draws(year, query, hour)
    elif mode == "calendari_ports":
        pdf, published, season, dates = _ports_calendar(hour)
        rows = [r for r in published if (not day or r["dia"] == day.isoformat())
                and (not query or _key(query) in _key(r["lloc_font"]))]
        extra = {"pdf_calendari": pdf, "temporada": season, "abast": "reserva_nacional_caca_ports_tortosa_beseit",
                 "interval_calendari": [dates[0].isoformat(), dates[-1].isoformat()],
                 "estat_buit": "dia_fora_interval" if day and not dates[0] <= day <= dates[-1] else "sense_previsio_al_calendari"}
    else:
        rows, extra = _deadlines(query, hour)
    end = offset + limit
    status = extra.pop("estat_buit", "sense_resultats")
    return {"mode": mode, "font": SOURCES[mode], **extra, "estat": "resultats_publicats" if rows else status,
            "resultats": rows[offset:end], "total": len(rows), "seguent": end if end < len(rows) else None}


def arguments(question, today):
    text = _key(question)
    if re.search(r"\b(?:comunicar|notificar|autoritzacio|autorizacion|sol ?licitar|solicitar|tramitar|wfs)\b", text):
        return None
    code = CODE_IN_QUESTION.search(question)
    point = question_point(question)
    year = re.search(r"\b20\d{2}\b", text)
    if re.search(r"\b(?:batudes?|batidas?)\b", text):
        args = {"mode": "batudes"}
        day = re.search(r"\b20\d{2}-\d{2}-\d{2}\b", question)
        if day:
            try:
                args["dia"] = date.fromisoformat(day[0]).isoformat()
            except ValueError:
                return None
        elif re.search(r"\b(?:avui|hoy)\b", text):
            args["dia"] = today.isoformat()
        elif re.search(r"\b(?:dema|manana)\b", text):
            args["dia"] = (today + timedelta(days=1)).isoformat()
        if place := next((name for name in PORTS_PLACES if re.search(rf"\b{name}\b", text)), None):
            return {**args, "mode": "calendari_ports", "q": place}
        if re.search(r"\b(?:els ports|als ports|dels ports|los ports)\b", text):
            return {**args, "mode": "calendari_ports"}
    elif re.search(r"\b(?:resolucio de vedes|resolucion de vedas|periodes? habil[s]? de ca(?:ca|cera)|"
                   r"temporada de (?:caca|caza)|mitja veda)\b", text):
        return {"mode": "temporada", **({"any": int(year[0])} if year else {})}
    elif re.search(r"\b(?:terminis?|plazos?)\b.*\b(?:permisos? de (?:caca|caza)|reserva nacional)\b", text):
        return {"mode": "terminis"}
    elif re.search(r"\b(?:sortejos?|subhastes?|subastas?)\b.*\b(?:caca|caza|montgri|rnc|zcc|montserrat)\b", text):
        args = {"mode": "sortejos", **({"any": int(year[0])} if year else {})}
        for place in ("montgri", "montserrat", "freser", "cerdanya", "cadi", "pallars", "vall de boi"):
            if re.search(rf"\b{place}\b", text):
                args["q"] = place
                break
        return args
    elif (code and re.search(r"\b(?:caca|caza|cinegetic\w*|vedat|apc|zcc|rnc)\b", text)
          or point and re.search(r"\b(?:cacar|cazar)\b", text)
          or re.search(r"\b(?:terrenys? cinegetics?|are(?:a|es) (?:privad(?:a|es) |locals? )?de caca|zon(?:a|es) de caca|"
                       r"reserv(?:a|es) nacionals? de caca|cartografia de caca|visor de caca)\b", text)):
        args = {"mode": "terrenys"}
        for pattern, figure in (("controlada", "controlada"), ("nacionals?", "reserva_nacional"),
                                ("privad(?:a|es)", "privada"), ("locals?", "local")):
            if not code and re.search(rf"\b{pattern}\b", text):
                args["figura"] = figure
                break
    else:
        return None
    if code:
        args["matricula"] = code[0].upper()
    if point:
        args["punt"] = point
    return args
