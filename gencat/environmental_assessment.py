"""Public environmental assessment records and consultation notices."""
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import lru_cache
from time import time
from urllib.parse import urlencode, urljoin, urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from .discovery import _download, official_url
from .text import fold, words

PARTICIPATION = ("https://mediambient.gencat.cat/ca/05_ambits_dactuacio/"
                 "avaluacio_ambiental/participacio_publica/")
BANK = PARTICIPATION + "banc_de_dades_davaluacio_ambiental/"
ARCHIVE = BANK + "resolucions_plans_programes_anteriors_a_2009/"
PENDING = BANK + "resolucions-avaluacio-impacte-ambiental-projectes-pendents-publicacio-dogc/"
PORTAL = "https://dtes.gencat.cat/portalAA/AppJava/"
LISTS = {"plans": "consultaPlansInformacio.do", "projectes": "consultaProjectesInformacio.do",
         "consultes_plans": "consultaPlansParticipacio.do", "consultes_projectes": "consultaProjectesParticipacio.do"}
DETAIL = {"plans": "documentExpedientPlansInform.do", "projectes": "documentExpedientInform.do",
          "consultes_plans": "documentExpedientPlans.do", "consultes_projectes": "documentExpedient.do"}
SOURCES = {mode: PORTAL + path + "?reqCode=inici" for mode, path in LISTS.items()}
SOURCES.update(opcions=BANK, documents=BANK, arxiu=ARCHIVE, pendents_dogc=PENDING)
FIELDS = {"ambit": "tipusAmbit", "municipi": "tipusMunicipi", "planejament": "tipusPlanejament",
          "figura": "tipusFiguraPlanejament", "tipologia": "tipusTipologia", "tramit": "tipusTramit",
          "tipus_document": "codi"}
MODES = {
    "plans": {"ambit", "municipi", "planejament", "figura", "tipus_document"},
    "projectes": {"ambit", "municipi", "tipologia", "tramit", "tipus_document"},
    "consultes_plans": {"ambit", "planejament"},
    "consultes_projectes": {"ambit", "tipologia"},
}
TOTAL = re.compile(r"(\d+)\s+resultats?\.\s+Pàgina\s*\(\s*(\d+)\s+de\s+(\d+)\s*\)", re.I)
CASE = re.compile(r'javascript:veureDocument\(("?)(\d+)\1(?:,"(\d{4}-\d{2}-\d{2})","(\d+)")?\);?')
FILE = re.compile(r"javascript:obrirDocument\((\d+)\);?")
MADRID = ZoneInfo("Europe/Madrid")


def _key(value):
    return " ".join(words(value))


def _get(url, params=None):
    source, mime, body = _download(url, params=params, max_bytes=5_000_000)
    if "html" not in mime:
        raise ValueError("S'esperava una pàgina HTML del portal")
    return source, BeautifulSoup(body, "html.parser")


@lru_cache(maxsize=12)
def _options(origin, hour):
    _, soup = _get(SOURCES[origin])
    options = {}
    for field in sorted(MODES[origin]):
        select = soup.find("select", attrs={"name": FIELDS[field]})
        if select is None:
            raise ValueError("El portal ha canviat el formulari")
        options[field] = [{"codi": option["value"], "nom": option.get_text(" ", strip=True)}
                          for option in select.select("option[value]") if option["value"]]
    return options


def _result(mode, source, entries, total, next_page, **fields):
    return {"mode": mode, "font": SOURCES[mode], "url_consulta": source, **fields,
            "estat": "resultats_publicats" if total else "sense_resultats",
            "resultats": entries, "total": total, "pagina_seguent": next_page}


def _table(soup, expected_page):
    match = TOTAL.search(soup.get_text(" ", strip=True))
    if not match:
        raise ValueError("El portal no ha retornat el recompte")
    total, page, pages = map(int, match.groups())
    if expected_page > pages and total:
        return [], total, None
    if page != expected_page and total:
        raise ValueError("El portal ha retornat una pàgina diferent")
    rows = [row.select('td[id^="vlCol["]') for row in soup.select("table.classicLook tr")]
    rows = [row for row in rows if row]
    if total and not rows:
        raise ValueError("El portal ha canviat la taula")
    return rows, total, page + 1 if page < pages else None


def _document_params(case_id, deadline=None, phase=None):
    params = {"reqCode": "detallExpedient", "idExpedient": case_id}
    if deadline and phase:
        params.update(dataPublicacioWebFi=deadline, idDescripcioTCW=phase)
    return params


def _case(origin, cells):
    *values, _ = [cell.get_text(" ", strip=True) for cell in cells]
    consultation = origin.startswith("consultes_")
    action = next((match for tag in cells[-1].select("[onclick]")
                   if (match := CASE.fullmatch(tag["onclick"]))), None)
    if not action:
        raise ValueError("El portal ha canviat l’acció de consulta")
    _, case_id, deadline, phase = action.groups()
    detail = PORTAL + DETAIL[origin] + "?" + urlencode(_document_params(case_id, deadline, phase))
    if consultation:
        area, town, kind, code, name, question, date_label = values
        published_date = datetime.strptime(date_label, "%d-%m-%Y").date()
        if deadline != published_date.isoformat() or not phase:
            raise ValueError("La data de l'acció i de la taula no coincideixen")
        today = datetime.now(MADRID).date()
        fields = {"pregunta_publicada": question, "termini_publicat": deadline, "fase": int(phase),
                  "estat_termini": "data_final_passada" if published_date < today else "termini_publicat_en_curs"}
    else:
        year, area, town, kind, subtype, code, name = values
        fields = {"any_publicat": year, "figura_o_tramit": subtype}
    if town in {"-", "--", "—"}:
        town = ""
    town_cell = cells[1 if consultation else 2]
    town_status = "sense_valor_publicat"
    if town:
        town_status = "publicat"
    elif town_cell.select_one('span[id^="nomMunicipi"]'):
        town_status = "carrega_dinamica"
    return {"nom": name, "codi_expedient": code, "id_expedient": int(case_id), "ambit": area,
            "municipis_font": town or None, "estat_municipis": town_status,
            "tipus": kind, "url": detail, **fields}


def query(mode, origin, q, filters, case_id, deadline, phase, page, limit):
    if mode in {"arxiu", "pendents_dogc"}:
        return archive(mode, q, filters.get("ambit"), page, limit)
    if mode == "documents":
        return documents(origin, case_id, deadline, phase, page)
    native_filters = {field: value for field, value in filters.items()
                      if field != "municipi" or not origin.startswith("consultes_")}
    if mode == "opcions" or native_filters:
        options = _options(origin, int(time()) // 3600)
        if mode == "opcions":
            entries = [{"filtre": field, **item} for field, items in options.items() for item in items
                       if not q or _key(q) in _key(item["nom"]) or q == item["codi"]]
            start = (page - 1) * limit
            return _result(mode, SOURCES[origin], entries[start:start + limit], len(entries),
                           page + 1 if start + limit < len(entries) else None, origen=origin, pagina=page)
    params = {"reqCode": "search", "pagingPageexpedientsId": page}
    consultation = origin.startswith("consultes_")
    if q and not consultation:
        params["nomExpedient"] = q
    for field, value in native_filters.items():
        matches = [item for item in options[field] if value == item["codi"] or _key(value) == _key(item["nom"])]
        if len(matches) != 1:
            return {"mode": mode, "font": SOURCES[origin], "estat": "filtre_no_resolt", "filtre": field,
                    "candidats": [item for item in options[field] if _key(value) in _key(item["nom"])][:15],
                    "resultats": []}
        params[FIELDS[field]] = matches[0]["codi"]
    endpoint = PORTAL + LISTS[origin]
    if consultation and (q or filters.get("municipi")):
        return _filter_consultations(origin, endpoint, params, q, filters.get("municipi"), page, limit)
    source, soup = _get(endpoint, params)
    if page > 1 and "Access Denied Error" in soup.get_text(" ", strip=True):
        _, first = _get(endpoint, {**params, "pagingPageexpedientsId": 1})
        match = TOTAL.search(first.get_text(" ", strip=True))
        if match and page > int(match[3]):
            return {**_result(mode, source, [], int(match[1]), None, pagina=page),
                    "estat": "pagina_fora_abast", "ultima_pagina": int(match[3])}
    rows, total, next_page = _table(soup, page)
    entries = [_case(origin, cells) for cells in rows]
    extra = {"instruccions_participacio": PARTICIPATION} if consultation else {}
    return _result(mode, source, entries, total, next_page, origen=origin, pagina=page, **extra)


def _filter_consultations(origin, endpoint, params, q, town, page, limit):
    source, soup = _get(endpoint, {**params, "pagingPageexpedientsId": 1})
    rows, _, next_page = _table(soup, 1)
    while next_page:
        _, soup = _get(endpoint, {**params, "pagingPageexpedientsId": next_page})
        more, _, next_page = _table(soup, next_page)
        rows.extend(more)
    search = set(words(q or ""))
    entries = []
    missing_towns = 0
    for cells in rows:
        case = _case(origin, cells)
        if search and not search <= set(words(case["nom"] + " " + case["codi_expedient"])):
            continue
        if town:
            published = case["municipis_font"]
            if not published:
                missing_towns += 1
                continue
            if _key(town) not in {_key(name) for name in re.split(r"[;,]", published)}:
                continue
        entries.append(case)
    start = (page - 1) * limit
    result = _result(origin, source, entries[start:start + limit], len(entries),
                     page + 1 if start + limit < len(entries) else None,
                     origen=origin, pagina=page, instruccions_participacio=PARTICIPATION,
                     expedients_sense_municipi=missing_towns)
    if not entries and missing_towns:
        result["estat"] = "sense_coincidencies_verificables"
    return result


def documents(origin, case_id, deadline, phase, page):
    endpoint = PORTAL + DETAIL[origin]
    params = {**_document_params(case_id, deadline, phase), "pagingPagedocumentsId": page}
    source, soup = _get(endpoint, params)
    if "Access Denied Error" in soup.get_text(" ", strip=True):
        return {"mode": "documents", "font": BANK, "url_consulta": source, "resultats": [],
                "estat": "expedient_no_accessible", "id_expedient": case_id, "origen": origin}
    rows, total, next_page = _table(soup, page)
    entries = []
    for kind, description, *date_cells, action in rows:
        match = next((match for tag in action.select("[onclick]")
                      if (match := FILE.fullmatch(tag["onclick"]))), None)
        link = endpoint + "?reqCode=descarregarFitxer&idDoc=" + match[1] if match else None
        entries.append({"nom": description.get_text(" ", strip=True), "tipus": kind.get_text(" ", strip=True),
                        "data_publicada": date_cells[0].get_text(" ", strip=True) if date_cells else None,
                        "url": link,
                        "estat_document": "enllac_publicat" if link else "format_enllac_no_verificat"})
    return _result("documents", source, entries, total, next_page, id_expedient=case_id, origen=origin, pagina=page)


def _pdf(source, link):
    url = urljoin(source, link)
    return url if official_url(url) and urlsplit(url).path.lower().endswith(".pdf") else None


def _pending(source, soup):
    panels = soup.select("main .panel.panel-default")
    if not panels:
        raise ValueError("No s’han trobat els àmbits publicats")
    for panel in panels:
        title = panel.select_one("h2")
        if not title:
            continue
        for link in panel.select("a[href]"):
            if url := _pdf(source, link["href"]):
                name = link.get_text(" ", strip=True).removesuffix(" (Obre en una nova finestra)")
                yield {"nom": name, "ambit": title.get_text(" ", strip=True), "url": url,
                       "classificacio_font": "pendent_publicacio_dogc"}


def _history_region(area, category, url):
    source, soup = _get(url)
    entries = []
    for table in soup.select("main table"):
        for row in table.select("tr"):
            cells = row.find_all("td", recursive=False)
            if len(cells) < 3:
                continue
            links = [url for link in row.select("a[href]") if (url := _pdf(source, link["href"]))]
            if not links:
                continue
            entries.append({"nom": cells[0].get_text(" ", strip=True), "ambit": area,
                            "codi_expedient": cells[1].get_text(" ", strip=True),
                            "municipi": cells[2].get_text(" ", strip=True),
                            "tipus": category, "url": links[0], "documents": links, "url_registre": source})
    return entries


def archive(mode, q, area, page, limit):
    source, soup = _get(SOURCES[mode])
    if mode == "pendents_dogc":
        entries = list(_pending(source, soup))
    else:
        regions = []
        for link in soup.select("main li a[href]"):
            url = urljoin(source, link["href"])
            path = urlsplit(url).path.rstrip("/")
            if not url.startswith(ARCHIVE) or path.count("/") != urlsplit(ARCHIVE).path.rstrip("/").count("/") + 2:
                continue
            name = link.get_text(" ", strip=True)
            if not area or _key(area) == _key(name):
                category = path.split("/")[-2].replace("_", " ")
                regions.append((name, category, url))
        if not regions and not area:
            raise ValueError("No s’han trobat les seccions de l’arxiu")
        with ThreadPoolExecutor(max_workers=4) as workers:
            entries = [entry for group in workers.map(lambda region: _history_region(*region), regions) for entry in group]
    if area:
        entries = [entry for entry in entries if _key(area) == _key(entry["ambit"])]
    if q:
        terms = set(words(q))
        entries = [entry for entry in entries if terms <= set(words(" ".join(
            [entry["nom"], entry.get("municipi", ""), entry.get("codi_expedient", "")])))]
    start = (page - 1) * limit
    return _result(mode, source, entries[start:start + limit], len(entries),
                   page + 1 if start + limit < len(entries) else None, pagina=page)


def arguments(question):
    text = fold(question)
    if (not re.search(r"\b(?:avaluacio ambiental|evaluacion ambiental|impacte ambiental|impacto ambiental)\b", text)
            or re.search(r"\b(?:presentar|presento|tramitar|respondre|responder|enviar|eacat|alegaciones|allegacions|hipermapa|visor|shp|shapefile)\b", text)
            or re.search(r"\b(?:on es|donde esta|enllac al|enlace al) (?:el )?(?:cercador|buscador)\b", text)):
        return None
    area = re.search(r"\b(?:àmbit|ámbito)(?: territorial)?(?: (?:de|del))? ([\w ’'·-]{2,80})[?.!]*\s*$",
                     question, re.I)
    filters = {"ambit": area[1].strip()} if area else {}
    if re.search(r"\b(?:pendents?|pendientes?)\b", text) and "dogc" in text:
        return {"mode": "pendents_dogc", **filters}
    if re.search(r"\b(?:historic|historica|historic[oa]s|arxiu|archivo|anteriors? a 2009)\b", text):
        return {"mode": "arxiu", **filters}
    plan = bool(re.search(r"\b(?:plans?|planes|programes?|programas?|estrategica)\b", text))
    consultation = bool(re.search(r"\b(?:en consulta|en participacio|consultes|consultas|participacio publica|participacion publica)\b", text))
    if not consultation and not re.search(
        r"\b(?:banc de dades|banco de datos|cerca(?:r|dor)?|busca(?:r|dor)?|expedients?|expedientes?|resolucions?|resoluciones?|documents?|documentos?)\b", text
    ):
        return None
    mode = ("consultes_" if consultation else "") + ("plans" if plan else "projectes")
    if town := re.search(r"\b(?:municipi|municipio) (?:de|del) ([\w ’'·-]{2,80})[?.!]*\s*$",
                         question, re.I):
        filters["municipi"] = town[1].strip()
    if title := re.search(r'["«]([^"»]{2,180})["»]', question):
        filters["q"] = title[1]
    return {"mode": mode, **filters}
