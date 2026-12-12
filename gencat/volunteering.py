"""Public Connecta’t listings, training calendar and the official entity census."""
import json
import re
import ssl
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.parse import urlsplit

import httpx
import truststore
from bs4 import BeautifulSoup, NavigableString

from .discovery import MADRID, MUNICIPALITIES, _download, _municipalities
from .sports import named_options
from .text import clip, terms, words
from .volunteer_portals import PORTAL_SOURCES, chat_args as portal_chat_args

CONNECT = "https://connectat.voluntariat.gencat.cat/"
SEARCH = CONNECT + "Busqueda"
VOLUNTARIAT = "https://voluntariat.gencat.cat/"
AGENDA = VOLUNTARIAT + "persones-voluntaries/format-com-a-voluntari/agenda-de-cursos/"
EVENTS = VOLUNTARIAT + "wp-json/vg-events/v2/get_events/"
COURSE_CATALOG = VOLUNTARIAT + "curs/"
COURSE_RECORDS = VOLUNTARIAT + "wp-json/wp/v2/curs"
SCHOOLS = VOLUNTARIAT + "recursos-i-serveis/escoles-de-formacio/"
CENS = "https://dps.gencat.cat/cen/"
CENS_HOME = CENS + "prepararCercaEntitats.do"
CIVIL = "https://analisi.transparenciacatalunya.cat/d/pyz5-d9i2"
CIVIL_DATA = "https://analisi.transparenciacatalunya.cat/resource/pyz5-d9i2.json"
LISTS = {
    "propostes": ("237693", "lactivitatEsRealitzaAlMunicipi", "mbitDeLaProposta"),
    "campanyes": ("245180", "lactivitatEsRealitzaAlMunicipi", "mbitDeLaProposta"),
    "entitats": ("246171", "municipi", "ambits"),
}
SOURCES = {**PORTAL_SOURCES, **dict.fromkeys((*LISTS, "fitxa", "ambits"), SEARCH), "cursos": AGENDA,
           "cataleg_cursos": COURSE_CATALOG, "escoles": SCHOOLS,
           "proteccio_civil": CIVIL,
           **dict.fromkeys(("cens", "ambits_cens", "comarques_cens"), CENS_HOME)}
PUBLIC_ID = re.compile(r"/l/([1-9][0-9]{0,11})")
SUMMARY = re.compile(r"\bTens\s+([\d.]+)\s+(?:propost(?:a|es)|campany(?:a|es)|entitats?)\b")
FIELDS = {
    "data d inici de l activitat": "inici_font", "data de fi de l activitat": "fi_font",
    "data limit d inscripcio": "termini_font", "durada": "durada", "on": "lloc",
    "places disponibles": "places_publicades", "ambit": "ambit", "modalitat": "modalitat",
    "tipus de dedicacio": "dedicacio", "periodicitat": "periodicitat", "ambit d actuacio": "ambit",
    "numero de cens": "numero_cens",
}
CENS_FIELDS = {"nom de l entitat": "nom", "adreca": "adreca", "municipi": "municipi",
               "telefon": "telefon", "web": "web_publicada", "email": "correu_publicat", "ambit": "ambit"}


def _html(url, **params):
    final, mime, raw = _download(url, params=params or None, timeout=12)
    if "text/html" not in mime:
        raise ValueError("S'esperava una pàgina HTML.")
    return final, BeautifulSoup(raw, "html.parser")


def _key(text):
    return " ".join(words(text))


def _options(soup, selector):
    result = [{"codi": row["value"], "nom": row.get_text(" ", strip=True)}
              for row in soup.select(selector) if re.fullmatch(r"[1-9][0-9]*", row.get("value", ""))
              and row.get_text(" ", strip=True)]
    if not result:
        raise ValueError("No s'han trobat els filtres publicats.")
    return result


def _choose(value, options):
    key = _key(value)
    exact = [row for row in options if key in {_key(row["nom"]), row["codi"]}]
    if len(exact) == 1:
        return exact[0], []
    return None, exact or [row for row in options if set(key.split()) <= set(words(row["nom"]))][:20]


def _page(result, rows, offset, limit, source_total=None):
    available = len(rows)
    total = available if source_total is None else source_total
    partial = available < total
    page = rows[offset:offset + limit]
    if page:
        status = "resultats_publicats"
    elif offset < total:
        status = "fora_mostra_publicada"
    else:
        status = "sense_resultats"
    return {**result, "estat": status, "total_font": total, "mostra_disponible": available,
            "mostra_parcial": partial, "resultats": page,
            "seguent": offset + limit if offset + limit < available else None}


def _date(text):
    if text:
        for fmt in ("%d/%m/%Y", "%Y-%m-%d"):
            try:
                return datetime.strptime(text, fmt).date()
            except ValueError:
                continue
    return None


def _registration(row, url=None):
    deadline = _date(row.get("termini_font"))
    row["inscripcio"] = {"termini_passat": deadline < datetime.now(MADRID).date() if deadline else None,
                         "execucio": "no_verificada"}
    if url:
        row["inscripcio"].update(url=url, acces="compte")


def _labeled_fields(node):
    output = {}
    for label in node.select("b, strong"):
        field = FIELDS.get(_key(label.get_text(" ", strip=True)))
        if not field:
            continue
        pieces = []
        for element in label.next_siblings:
            if element.name in {"br", "b", "strong", "div", "p"}:
                break
            if isinstance(element, NavigableString):
                value = element.strip()
            elif element.name in {"span", "a"}:
                value = element.get_text(" ", strip=True)
            else:
                continue
            if value:
                pieces.append(value)
        if pieces:
            output[field] = clip(" ".join(pieces), 400)
    return output


def _card(link, mode):
    match = PUBLIC_ID.fullmatch(link["href"])
    container = link.find_parent("div", class_="col-lg-10")
    if not match or container is None:
        raise ValueError("Format inesperat de la targeta de Connecta’t.")
    row = {"id": int(match[1]), "nom": link.get_text(" ", strip=True), "url": CONNECT.rstrip("/") + link["href"]}
    if mode == "entitats":
        section = container.select_one(".descripcio")
        if section is None:
            return row
        for icon, field in (("geolocation", "adreca"), ("globe", "web_publicada")):
            if marker := section.select_one(f"p svg.lexicon-icon-{icon}"):
                row[field] = marker.find_parent("p").get_text(" ", strip=True)
        if themes := section.select_one("p b"):
            if _key(themes.get_text()) == "ambits":
                row["ambit"] = " ".join(tag.get_text(" ", strip=True)
                                        for tag in themes.find_next_siblings("span"))
        return row
    row.update(_labeled_fields(container))
    if organizer := container.select_one("h5 a"):
        row["entitat"] = organizer.get_text(" ", strip=True)
        if match := PUBLIC_ID.fullmatch(organizer.get("href", "")):
            row["entitat_id"] = int(match[1])
    if description := container.select_one("p"):
        row["descripcio"] = clip(description.get_text(" ", strip=True), 450)
    _registration(row)
    return row


def _connect_options():
    _, soup = _html(SEARCH)
    return _options(soup, "select#ambits option[value]")


def _listings(result, query, municipality, theme, offset, limit):
    object_id, municipality_field, theme_field = LISTS[result["mode"]]
    params = {"q": query or "", "type": "com.liferay.object.model.ObjectDefinition#" + object_id}
    if municipality:
        choices = named_options(municipality, _municipalities())
        if len(choices) != 1:
            return {**result, "estat": "cal_municipi", "opcions": [name for name, _ in choices], "resultats": []}
        name, code = choices[0]
        result["municipi"] = name
        params[f"nestedFieldArray.{municipality_field}.value_keyword_lowercase"] = str(int(code[:5]))
    if theme:
        chosen, options = _choose(theme, _connect_options())
        if not chosen:
            return {**result, "estat": "cal_ambit", "opcions": options, "resultats": []}
        result["ambit"] = chosen["nom"]
        params[f"nestedFieldArray.{theme_field}.value_keyword_lowercase"] = chosen["codi"]
    url, soup = _html(SEARCH, **params)
    scope = soup.select_one(".portlet-search-results .portlet-body")
    count = SUMMARY.search(scope.get_text(" ", strip=True)) if scope else None
    if not count:
        raise ValueError("El cercador no ha publicat el total de resultats.")
    rows = [_card(link, result["mode"]) for link in scope.select('h3 a[href^="/l/"]')]
    total = int(count[1].replace(".", ""))
    if not rows and total or total < len(rows):
        raise ValueError("El recompte publicat no coincideix amb les targetes.")
    return _page({**result, "url_consulta": url}, rows, offset, limit, total)


def _detail(result, entry_id):
    url = CONNECT + f"l/{entry_id}"
    try:
        final, soup = _html(url)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in {404, 410}:
            raise
        return {**result, "estat": "fitxa_no_publicada", "resultats": []}
    if urlsplit(final).hostname != urlsplit(CONNECT).hostname:
        raise ValueError("Destinació inesperada.")
    heading = soup.select_one("h2.component-heading")
    sections = soup.select("div.component-html")
    row = {"id": entry_id, "url": final}
    for section in sections:
        row.update(_labeled_fields(section))
    contacts = next((label.find_parent("p") for label in soup.select(".component-html p b")
                     if _key(label.get_text()) == "dades de contacte"), None)
    if not heading or not (contacts or row.keys() & {"inici_font", "fi_font", "ambit"}):
        return {**result, "estat": "fitxa_no_publicada", "resultats": []}
    row["nom"] = heading.get_text(" ", strip=True)
    if row.keys() & {"inici_font", "fi_font", "termini_font"}:
        row["tipus"] = "proposta_o_campanya"
        cta = soup.select_one('a.botonInscribir[href="/login"], a.botonInscribir[href="' + CONNECT + 'login"]')
        _registration(row, CONNECT + "login" if cta else None)
    else:
        row["tipus"] = "entitat"
        if contacts:
            for line in contacts.find_next_siblings("p"):
                value = line.get_text(" ", strip=True)
                if _key(value).startswith("numero de cens "):
                    row["numero_cens"] = value.partition(":")[2].strip()
                elif link := line.select_one("a.break-line"):
                    row["web_publicada"] = link.get_text(" ", strip=True)
                elif value:
                    row.setdefault("adreca", value)
        actions = {"seguir": "seguir", "enviar missatge": "enviar_missatge"}
        row["accions"] = [{"accio": actions[label], "url": CONNECT + "login", "acces": "compte",
                           "execucio": "no_verificada"}
                          for action in soup.select('a.botonInscribir[href="/login"]')
                          if (label := _key(action.get_text(" ", strip=True))) in actions]
    return _page({**result, "url_consulta": url}, [row], 0, 1)


def _courses(result, query, municipality, first_day, last_day, offset, limit):
    url, _, raw = _download(EVENTS, timeout=12)
    payload = json.loads(raw)
    if not isinstance(payload, list):
        raise ValueError("Format inesperat del calendari.")
    rows = []
    tokens = set(terms(query)) if query else set()
    for item in payload:
        title = BeautifulSoup(item["title"], "html.parser").get_text(" ", strip=True)
        public_link = item.get("link", "")
        parts = urlsplit(public_link)
        if parts.scheme != "https" or parts.netloc != urlsplit(VOLUNTARIAT).netloc or not parts.path.startswith("/convocatoria/"):
            raise ValueError("Fitxa de curs inesperada.")
        start = _date(item.get("data_inici")) or _date(item.get("start"))
        end = _date(item.get("data_fi")) or start
        if ((first_day and (not end or end < first_day)) or (last_day and (not start or start > last_day))
                or municipality and _key(item.get("municipi") or "") != _key(municipality)):
            continue
        fields = ("modalitat", "escola", "durada", "categoria", "municipi")
        searchable = " ".join([title, *(item.get(key) or "" for key in fields)])
        if not tokens <= set(terms(searchable)):
            continue
        rows.append({"nom": title, "url": public_link, **{key: item.get(key) for key in fields},
                     "inici_font": item.get("data_inici"), "fi_font": item.get("data_fi"),
                     "termini_font": item.get("data_limit"), "dies_solts": item.get("dies_solts")})
    return _page({**result, "url_consulta": url}, rows, offset, limit)


def _course_directory(result, query, offset, limit):
    wanted = set(terms(query)) if query else set()
    rows = []
    if result["mode"] == "escoles":
        url, soup = _html(SCHOOLS)
        links = soup.select('main a[href^="' + VOLUNTARIAT + 'escola/"]')
        if not links:
            raise ValueError("No s'ha trobat el directori d'escoles.")
        rows = [{"nom": a.get_text(" ", strip=True), "url": a["href"]} for a in links]
    else:
        for index in range(0, 1000, 100):
            url, _, raw = _download(COURSE_RECORDS, params={"_fields": "id,link,title", "per_page": 100,
                                    "offset": index, "orderby": "id", "order": "asc"}, timeout=12)
            entries = json.loads(raw)
            if not isinstance(entries, list):
                raise ValueError("Format inesperat del catàleg de cursos.")
            for entry in entries:
                link = entry["link"]
                if not link.startswith(COURSE_CATALOG) or link == COURSE_CATALOG:
                    raise ValueError("Fitxa del catàleg inesperada.")
                title = BeautifulSoup(entry["title"]["rendered"], "html.parser").get_text(" ", strip=True)
                rows.append({"nom": title, "id": entry["id"], "url": link})
            if len(entries) < 100:
                break
        else:
            raise ValueError("El catàleg supera el límit de lectura.")
        url = COURSE_CATALOG
    return _page({**result, "url_consulta": url}, [row for row in rows if wanted <= set(terms(row["nom"]))], offset, limit)


def _civil_register(result, query, municipality, county, offset, limit):
    params = {"$select": "nom,nombre_de_voluntaris,n_mero_de_registre,ine5,municipi,comarca,prov_ncia",
              "$limit": 1000, "$order": "municipi,n_mero_de_registre"}
    _, _, raw = _download(CIVIL_DATA, params=params)
    payload = json.loads(raw)
    if not isinstance(payload, list) or len(payload) >= 1000:
        raise ValueError("Format inesperat del registre de protecció civil.")
    rows = []
    for item in payload:
        if municipality and _key(item.get("municipi", "")) != _key(municipality):
            continue
        if county and _key(item.get("comarca", "")) != _key(county):
            continue
        name = item["nom"]
        registration = item.get("n_mero_de_registre")
        if query:
            matched = query == registration if query.isdigit() else set(terms(query)) <= set(terms(name))
            if not matched:
                continue
        rows.append({"nom": name, "municipi": item.get("municipi"), "comarca": item.get("comarca"),
                     "provincia": item.get("prov_ncia"), "codi_ine": item.get("ine5"), "numero_registre": registration,
                     "nombre_de_voluntaris_font": item.get("nombre_de_voluntaris")})
    return _page({**result, "url_consulta": CIVIL}, rows, offset, limit)


def _census_response(data):
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    with httpx.Client(verify=context, timeout=15, headers={"User-Agent": "Gencat-MCP/0.1 (public search)"}) as client:
        with client.stream("POST", CENS + "cercaEntitats.do", data=data) as response:
            response.raise_for_status()
            payload = bytearray()
            for chunk in response.iter_bytes():
                if len(payload) + len(chunk) > 8_000_000:
                    raise ValueError("Resposta del cens massa gran.")
                payload.extend(chunk)
    return BeautifulSoup(bytes(payload), "html.parser")


def _census_page(data, page):
    soup = _census_response({**data, "pagina": str(page)})
    published = soup.get_text(" ", strip=True)
    if "No s'han trobat resultats" in published:
        return 0, []
    total = re.search(r"S'han trobat\s+([\d.]+)\s+coincid", published)
    if not total:
        raise ValueError("El cens no ha publicat el recompte.")
    rows, current, current_county = [], None, None
    for line in soup.select("table#appreeconsulta tr"):
        if cell := line.select_one(".appreetitolcomarca"):
            current_county = cell.get_text(" ", strip=True)
            continue
        if cell := line.select_one("td.appreecamp"):
            field = CENS_FIELDS.get(_key(cell.get_text(" ", strip=True)))
            value = cell.find_next_sibling("td")
            if not field or value is None:
                continue
            if field == "nom":
                current = {"comarca": current_county}
                rows.append(current)
            if current is not None:
                current[field] = value.get_text(" ", strip=True)
    return int(total[1].replace(".", "")), rows


def _census(result, query, county, municipality, theme, offset, limit):
    mode = result["mode"]
    inferred_county = None
    if municipality and not county:
        places = named_options(municipality, _municipalities())
        if len(places) != 1:
            return {**result, "estat": "cal_municipi", "opcions": [name for name, _ in places], "resultats": []}
        municipality, code = places[0]
        _, _, raw = _download(MUNICIPALITIES, params={"$select": "comarca,codi_comarca", "codi_municipi": code})
        matches = json.loads(raw)
        county_code = str(matches[0].get("codi_comarca") or "") if len(matches) == 1 else ""
        if not county_code.isdigit():
            return {**result, "estat": "cal_comarca", "opcions": [], "resultats": []}
        inferred_county = matches[0]["comarca"]
        county = str(int(county_code))
    if county or theme or mode != "cens":
        _, form = _html(CENS_HOME)
    if mode == "ambits_cens":
        return _page(result, _options(form, 'select[name="ambit"] option'), offset, limit)
    counties = []
    if county or mode == "comarques_cens":
        counties = [row for row in _options(form, 'select[name="codCom"] option') if row["codi"] != "99"]
    if mode == "comarques_cens":
        return _page(result, counties, offset, limit)
    data = {"nomEntitat": query or "", "codCom": "", "codMun": "", "munSel": "", "ambit": ""}
    if county:
        chosen, options = _choose(county, counties)
        if not chosen:
            if inferred_county:
                return {**result, "estat": "comarca_no_publicada", "comarca": inferred_county, "resultats": []}
            return {**result, "estat": "cal_comarca", "opcions": options, "resultats": []}
        result["comarca"] = chosen["nom"]
        data["codCom"] = chosen["codi"]
        if municipality:
            # The census populates its municipality selector after a county is selected.
            _, _, raw = _download(CENS + "LoadMunicipis", params={"command": "changeComarca", "com": chosen["codi"]})
            places = _options(BeautifulSoup(raw, "html.parser"), "option")
            place, options = _choose(municipality, places)
            if not place:
                return {**result, "estat": "cal_municipi", "opcions": options, "resultats": []}
            data["codMun"] = data["munSel"] = place["codi"]
            result["municipi"] = place["nom"]
    if theme:
        chosen, options = _choose(theme, _options(form, 'select[name="ambit"] option'))
        if not chosen:
            return {**result, "estat": "cal_ambit", "opcions": options, "resultats": []}
        data["ambit"] = chosen["codi"]
    total, first = _census_page(data, 1)
    if total < len(first) or (total and not first):
        raise ValueError("Recompte inesperat del cens.")
    end = min(total, offset + limit)
    rows = []
    if offset < end:
        size = len(first)
        start_page = 1 + offset // size
        end_page = 1 + (end - 1) // size
        if start_page == 1:
            rows = list(first)
        if end_page >= max(start_page, 2):
            with ThreadPoolExecutor(max_workers=4) as pool:
                pages = range(max(start_page, 2), end_page + 1)
                responses = pool.map(_census_page, (data for _ in pages), pages)
                for page, (page_total, records) in zip(pages, responses):
                    if page_total != total or len(records) != min(size, total - (page - 1) * size):
                        raise ValueError("El cens ha canviat durant la consulta.")
                    rows.extend(records)
        start_index = offset % size
        rows = rows[start_index:start_index + end - offset]
    return {**result, "total_font": total, "mostra_parcial": False, "resultats": rows,
            "estat": "resultats_publicats" if rows else "sense_resultats",
            "seguent": end if end < total else None}


def lookup(mode, query, municipality, county, theme, entry_id, first_day, last_day, offset, limit):
    result = {"mode": mode, "font": SOURCES[mode]}
    if mode in LISTS:
        return _listings(result, query, municipality, theme, offset, limit)
    if mode == "ambits":
        return _page(result, _connect_options(), offset, limit)
    if mode == "fitxa":
        return _detail(result, entry_id)
    if mode == "cursos":
        return _courses(result, query, municipality, first_day, last_day, offset, limit)
    if mode in {"cataleg_cursos", "escoles"}:
        return _course_directory(result, query, offset, limit)
    if mode == "proteccio_civil":
        return _civil_register(result, query, municipality, county, offset, limit)
    return _census(result, query, county, municipality, theme, offset, limit)


def chat_args(question):
    if special := portal_chat_args(question):
        return special
    text = _key(question)
    civil = bool(re.search(r"\b(?:associacio(?:ns)?|asociacion(?:es)?|registre|registro|avpc)\b.*\bproteccion? civil\b", text))
    if not civil and not re.search(r"\b(?:voluntariat|voluntariado|volunteering|connecta t|connectat)\b", text):
        return None
    if re.search(r"\b(?:punts? de voluntariat|subvencions?|ajuts?|registre d associacions)\b", text):
        return None
    if match := re.search(r"https://connectat\.voluntariat\.gencat\.cat/l/([1-9][0-9]{0,11})\b", question):
        return {"mode": "fitxa", "id": int(match[1])}
    if match := re.search(r"\bfitxa (?:de )?(?:connecta t|connectat) ([1-9][0-9]{0,11})\b", text):
        return {"mode": "fitxa", "id": int(match[1])}
    if civil:
        mode = "proteccio_civil"
    elif re.search(r"\b(?:cens|censo)\b", text):
        mode = "cens"
    elif re.search(r"\b(?:escoles|escuelas|schools)\b", text):
        mode = "escoles"
    elif re.search(r"\b(?:cataleg|catalogo|catalog|catalogue)\b", text) and re.search(r"\bcurs(?:os)?\b", text):
        mode = "cataleg_cursos"
    elif re.search(r"\b(?:cursos?|formacio|formacion|training)\b", text):
        mode = "cursos"
    elif re.search(r"\b(?:ambits|ambitos|themes)\b", text):
        return {"mode": "ambits"}
    elif re.search(r"\b(?:entitats|entidades|organitzacions|organizaciones)\b", text):
        mode = "entitats"
    elif re.search(r"\b(?:campanyes|campanas|campaigns)\b", text):
        mode = "campanyes"
    elif re.search(r"\b(?:propostes|propuestas|oportunitats|oportunidades|oportunitat|opportunities|fer voluntariat|hacer voluntariado)\b", text):
        mode = "propostes"
    else:
        return None
    args = {"mode": mode}
    if mode in {*LISTS, "cursos", "cens", "proteccio_civil"}:
        if city := re.search(r"\b(?:a|en|in)\s+([^?!.]+)[?!.]*$", question, re.I):
            if mode == "cursos" and _key(city[1]) in {"linia", "linea", "distancia"}:
                args["q"] = "En línia"
            elif _key(city[1]) not in {"connecta t", "connectat", "catalunya", "cataluna", "catalonia"}:
                args["municipi"] = city[1].strip()
    if mode in LISTS:
        thematic_terms = {"gent gran": "Gent gran", "personas mayores": "Gent gran", "medi ambient": "Defensa del medi ambient",
                          "medio ambiente": "Defensa del medi ambient", "animals": "Protecció dels animals"}
        for term, label in thematic_terms.items():
            if f" {term} " in f" {text} ":
                args["ambit"] = label
                break
    if match := re.search(
        r"\b(?:propostes|propuestas|oportunitats?|oportunidades|cursos?|formacio|formació)\s+(?:de\s+)?"
        r"voluntari(?:at|ado)\s+(?:sobre|per a|de|en el sector de)\s+(.+?)(?:\s+(?:a|en)\s+[^?!.]+)?[?!.]*$",
        question, re.I,
    ) and "ambit" not in args:
        args["q"] = match[1].strip()
    if mode == "cens":
        if name := re.search(r'["«“]([^"»”]+)["»”]', question):
            args["q"] = name[1].strip()
    return args
