"""Public services and published records from the Catalan Consumer Agency."""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from .discovery import MADRID, _download, official_url
from .rapna import ROUTES as RAPNA_ROUTES
from .redress import ROUTES as REDRESS_ROUTES
from .safety_gate import PORTAL as SAFETY_GATE
from .text import words

AGENCY = "https://consum.gencat.cat"
OFFICES = AGENCY + "/ca/lagencia/organismes-de-consum/la-teva-oficina-de-consum/"
TOWNS = AGENCY + "/.content/administratiu/js/poblacions.js"
COMPANIES = (AGENCY + "/ca/empreses/aspectes-voluntaris/adhesio-al-sistema-arbitral-de-consum/"
             "empreses-adherides-cercador/index.html")
NOTICES = AGENCY + "/ca/actualitat/noticies-avisos-i-alertes/"
FOOD_ALERTS = "https://acsa.gencat.cat/ca/actualitat/alertes_i_notificacions/"
PHARMA_ALERTS = "https://canalsalut.gencat.cat/ca/professionals/medicaments/seguretat/alertes-farmaceutiques/"
MEDICINES = "https://medicaments.gencat.cat/ca/ciutadania/seguretat/alertes-i-notes-informatives/"
SHORTAGES = MEDICINES + "desproveiments/"
CIMA_API = "https://cima.aemps.es/cima/rest/psuministro"
CIMA_GUIDE = "https://www.aemps.gob.es/profesional-sanitario-2/problemas-de-suministro-de-medicamentos/"
NOTICE_LISTS = {
    "productes_insegurs": (NOTICES, "996e66bd-f544-11e7-a139-005056924a59"),
    "noticies_i_avisos": (NOTICES, "e7a9d40d-f543-11e7-a139-005056924a59"),
    "aliments": (FOOD_ALERTS + "alertes-alimentaries-dinteres-general/", "929ebd41-75ac-11e6-901a-005056924a59"),
    "allergens": (FOOD_ALERTS + "alertes-sobre-allergies-i-intolerancies-alimentaries/", "d10414fb-b616-11e6-a8a7-005056924a59"),
    "complements_alimentaris": (FOOD_ALERTS + "alertes-alimentaries-de-complements-alimentaris/", "a88c9aea-a5c5-11ec-b378-005056924a59"),
    "alertes_farmaceutiques": (PHARMA_ALERTS, "7b634e7a-1626-11f1-bc6a-005056ba51b2"),
}
PHARMA_ARCHIVES = {
    "seguretat_medicaments": (PHARMA_ALERTS + "seguretat/",),
    "qualitat_medicaments": (PHARMA_ALERTS + "qualitat/",),
    "avisos_desproveiment": (PHARMA_ALERTS + "alternatives-desproveiment/",),
    "medicaments_illegals": (PHARMA_ALERTS + "medicaments-illegals/", MEDICINES + "ilegals/"),
    "productes_sanitaris": (PHARMA_ALERTS + "productes-sanitaris/", MEDICINES + "productes-sanitaris/"),
    "cosmetics": (PHARMA_ALERTS + "productes-cosmetics/", MEDICINES + "productes-cosmetics/"),
    "altres_alertes_farmaceutiques": (PHARMA_ALERTS + "altres/",),
}
SAFETY_GATE_TYPES = {"safety_gate", "informes_safety_gate"}
ROUTES = {"oficines": OFFICES, "empreses": COMPANIES, "avisos": NOTICES, **REDRESS_ROUTES}
JS_STRING = r"'((?:[^'\\]|\\.)*)'"


def consumer_source(args):
    if args["mode"] != "avisos":
        return ROUTES[args["mode"]]
    kind = args.get("tipus", "productes_insegurs")
    if kind in SAFETY_GATE_TYPES:
        return SAFETY_GATE
    if kind in RAPNA_ROUTES:
        return RAPNA_ROUTES[kind]
    if kind == "desproveiments":
        return SHORTAGES
    if kind == "desproveiments_aemps":
        return CIMA_GUIDE
    return (NOTICE_LISTS.get(kind) or PHARMA_ARCHIVES[kind])[0]


def _key(value):
    return " ".join(words(value))


def _town_keys(value):
    name, separator, article = value.partition(",")
    if separator and _key(article) in {"el", "la", "els", "les", "l"}:
        return {_key(name), _key(article + " " + name)}
    return {_key(value)}


def _matches(value, query):
    return all(f" {token} " in f" {_key(value)} " for token in words(query or ""))


def _page(records, offset, limit):
    end = offset + limit
    return {"files": records[offset:end], "total": len(records),
            "seguent": end if end < len(records) else None}


def _html(url):
    source, _, body = _download(url, max_bytes=4_000_000, timeout=12)
    return source, BeautifulSoup(body, "html.parser")


def offices(town):
    result = {"font": OFFICES, "files": [], "seguent": None}
    if not town:
        return {**result, "estat": "cal_municipi", "opcions": []}
    _, _, script = _download(TOWNS)
    data = script.decode("utf-8-sig")
    counties = {identifier: name.replace("\\'", "'") for identifier, name in
                re.findall(r"new dbC\('(\d+)'," + JS_STRING + r",", data)}
    municipalities = [(label.replace("\\'", "'"), county) for county, label in
                      re.findall(r"new dbP\('\d+','\d+','(\d+)'," + JS_STRING + r"\)", data)]
    if not counties or not municipalities:
        raise ValueError("No s’ha pogut llegir el selector de municipis de Consum.")
    full = [(label, code) for label, code in municipalities if _key(town) in _town_keys(label)]
    if len(full) != 1:
        options = [label for label, _ in full]
        if not options and _key(town):
            options = [label for label, _ in municipalities if _matches(label, town)][:10]
        return {**result, "estat": "cal_municipi", "opcions": options}
    label, county_code = full[0]
    county = counties[county_code]
    # This publisher's form submits its municipality labels using ISO-8859-1.
    url = OFFICES + "?" + urlencode({"comarca": county, "municipi": label}, encoding="latin-1")
    source, soup = _html(url)
    records = []
    for heading in soup.select("#contenidorResultat h2.title"):
        info = heading.parent.select_one(".data_info")
        if not info:
            continue
        record = {"nom": heading.get_text(" ", strip=True)}
        fields = {"adreca": "adreca", "telefon": "telefon", "formulari de reclamacio": "formulari", "web": "web"}
        for entry in info.select("p.data"):
            key = fields.get(_key(entry.get_text(" ", strip=True)))
            content = entry.find_next_sibling("p", class_="datas")
            if not key or not content:
                continue
            if key in {"formulari", "web"}:
                anchor = content.find("a", href=True)
                if anchor:
                    try:
                        url = urljoin(source, anchor["href"])
                        parsed = urlsplit(url)
                        if parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username and not parsed.password:
                            record[key] = url
                    except ValueError:
                        continue
            else:
                record[key] = content.get_text(" ", strip=True)
        records.append(record)
    return {**result, "font": source, "municipi": label, "comarca": county, "files": records,
            "estat": "oficines_publicades" if records else "sense_oficina_publicada"}


def companies(query, town, sector, offset, limit):
    source, soup = _html(COMPANIES)
    table = next((table for table in soup.select("table")
                  if [_key(cell.get_text(" ", strip=True)) for cell in table.select("tr:first-child th")][:6]
                  == ["empresa", "municipi", "sector", "adreca", "nif", "informacio important"]), None)
    if table is None:
        raise ValueError("El cercador d’adhesions no ha retornat la taula publicada.")
    records = []
    for row in table.select("tr"):
        cells = row.find_all("td", recursive=False)
        if len(cells) < 6:
            continue
        name, municipality, category, _, _, conditions = (cell.get_text(" ", strip=True) for cell in cells[:6])
        if (not name or not _matches(name, query) or not _matches(category, sector)
                or town and not (_town_keys(town) & _town_keys(municipality))):
            continue
        item = {"nom": name, "municipi": municipality, "sector": category}
        if conditions.strip("- "):
            item["condicions_publicades"] = conditions
        records.append(item)
    return {**_page(records, offset, limit), "font": source,
            "estat": "adhesions_publicades" if records else "sense_coincidencies",
            "abast": "registre_empreses_i_entitats_adherides"}


def notices(kind, page, query, offset, limit):
    portal, identifier = NOTICE_LISTS[kind]
    parameter = "page" + identifier
    url = portal if page == 1 else portal + "index.html?" + urlencode({parameter: page, "googleoff": 1})
    source, soup = _html(url)
    listing = soup.select_one(f'.formatter_body[id$="_{identifier}"]')
    if listing is None:
        raise ValueError("No s’ha pogut llegir la llista d’avisos publicada.")
    next_page = listing.select_one("a.seguent[href]:not(.desactivat):not([href='#'])")
    current = listing.select_one("a.actiu2[href]")
    actual = int(parse_qs(urlsplit(current["href"]).query)[parameter][0]) if current else page
    if actual != page:
        return {**_page([], offset, limit), "font": source, "tipus": kind, "pagina": page,
                "estat": "pagina_no_publicada", "pagina_seguent": None, "darrera_pagina": actual}
    records = []
    cards = listing.select(".destacat_noticies_cont")
    if not cards and page == 1:
        raise ValueError("La primera pàgina d’avisos no conté fitxes llegibles.")
    for card in cards:
        anchor = card.select_one("a[href]")
        if not anchor:
            continue
        title = anchor.get_text(" ", strip=True)
        url = urljoin(source, anchor["href"])
        if not title or not _matches(title, query) or not official_url(url):
            continue
        record = {"titol": title, "url": url}
        if date := card.select_one(".dataLista"):
            try:
                record["data_publicacio"] = datetime.strptime(date.get_text(strip=True), "%d/%m/%Y").date().isoformat()
            except ValueError:
                pass
        records.append(record)
    return {**_page(records, offset, limit), "font": source, "tipus": kind, "pagina": page,
            "estat": "avisos_publicats" if records else "sense_coincidencies_en_aquesta_pagina",
            "pagina_seguent": page + 1 if next_page else None, "abast": "titols_de_la_pagina_indicada"}


def pharmaceutical_archive(kind, year, query, offset, limit):
    records = []
    available_years = set()
    sources = []
    for portal in PHARMA_ARCHIVES[kind]:
        source, soup = _html(portal)
        pattern = re.compile(re.escape(portal) + r"(\d{4})/([^/?#]+/)?$")
        by_year = {}
        items = []
        for anchor in soup.select("article a[href]"):
            url = urljoin(source, anchor["href"])
            if match := pattern.fullmatch(url):
                if match[2]:
                    items.append((anchor, url, int(match[1])))
                else:
                    by_year[int(match[1])] = url
        available_years.update(by_year)
        if year is not None and year not in by_year:
            continue
        if year is not None:
            source, soup = _html(by_year[year])
            items = []
            for anchor in soup.select("article a[href]"):
                url = urljoin(source, anchor["href"])
                if match := pattern.fullmatch(url):
                    if match[2] and int(match[1]) == year:
                        items.append((anchor, url, year))
        sources.append(source)
        for anchor, url, published_year in items:
            title = anchor.get_text(" ", strip=True)
            if title and _matches(title, query):
                records.append({"titol": title, "url": url, "any_publicat": published_year, "font": source})
    # The public and professional notices can cover the same event with different information and URLs.
    records = list({item["url"]: item for item in records}.values())
    records.sort(key=lambda item: item["any_publicat"], reverse=True)
    if year is not None and year not in available_years:
        status = "any_no_publicat"
    elif not records:
        status = "sense_coincidencies" if query else "sense_avisos_publicats"
    else:
        status = "avisos_publicats"
    return {**_page(records, offset, limit), "font": sources[0] if sources else PHARMA_ARCHIVES[kind][0],
            "fonts_arxiu": sources, "tipus": kind, "estat": status, "anys_publicats": sorted(available_years, reverse=True),
            "any": year, "abast": "titols_del_cataleg_public", "disponibilitat_local": "no_verificada"}


def medicine_shortages(query, offset, limit):
    source, soup = _html(SHORTAGES)
    rows = soup.select("article .panel-collapse .cos_bloc li")
    if not rows:
        raise ValueError("No s’ha pogut llegir el llistat de desproveïments.")
    records = []
    for row in rows:
        title = row.get_text(" ", strip=True)
        if title and _matches(title, query):
            anchor = row.find_parent(class_="panel-collapse")
            item = {"titol": title, "url": source + "#" + anchor["id"]}
            if code := re.search(r"\bC\.\s*N\.\s*(\d{6})\b", title, re.I):
                item["codi_nacional"] = code[1]
            records.append(item)
    return {**_page(records, offset, limit), "font": source, "portal_estatal": CIMA_GUIDE,
            "tipus": "desproveiments", "estat": "avisos_publicats" if records else "sense_coincidencies",
            "abast": "llistat_public_de_medicaments_i_farmacia", "disponibilitat_local": "no_verificada"}


def national_shortages(query, offset, limit):
    by_code = re.fullmatch(r"\d{6}", query or "")
    endpoint = CIMA_API + "/" + by_code[0] if by_code else CIMA_API

    def load(page):
        source, _, body = _download(endpoint, params={"pagina": page, "pagesize": 500}, timeout=12)
        data = json.loads(body)
        if (not isinstance(data, dict) or data.get("pagina") != page
                or not isinstance(data.get("resultados"), list) or not isinstance(data.get("totalFilas"), int)):
            raise ValueError("CIMA no ha retornat la pàgina de desproveïments esperada.")
        return source, data

    source, first = load(1)
    size = first.get("tamanioPagina", 0)
    count = first["totalFilas"]
    if not isinstance(size, int) or size <= 0 or not 0 <= count <= 10_000:
        raise ValueError("La paginació de CIMA no és verificable.")
    pages = range(2, (count + size - 1) // size + 1)
    with ThreadPoolExecutor(max_workers=4) as pool:
        rest = [page for _, page in pool.map(load, pages)]
    all_pages = [first, *rest]
    if sum(len(page["resultados"]) for page in all_pages) != count or any(
        page["totalFilas"] != count for page in all_pages
    ):
        raise ValueError("El llistat de CIMA ha canviat durant la consulta.")
    records = []
    for page in all_pages:
        for row in page["resultados"]:
            title, code = row.get("nombre"), row.get("cn")
            if row.get("activo") is not True or not title or not re.fullmatch(r"\d{6}", str(code)):
                continue
            if not by_code and not _matches(title, query):
                continue
            item = {"titol": title, "codi_nacional": code, "url": CIMA_API + "/" + str(code)}
            for field, label in (("fini", "inici_publicat"), ("ffin", "fi_prevista")):
                if isinstance(value := row.get(field), (int, float)):
                    item[label] = datetime.fromtimestamp(value / 1000, MADRID).date().isoformat()
            records.append(item)
    return {**_page(records, offset, limit), "font": source, "portal_estatal": CIMA_GUIDE,
            "tipus": "desproveiments_aemps", "estat": "avisos_publicats" if records else "sense_coincidencies",
            "abast": "problemes_actius_publicats_per_aemps", "disponibilitat_local": "no_verificada"}


_ALERT_QUERIES = (
    ("allergens", r"\b(?:alert\w*|avis\w*)\b.*\b(?:al lerg\w*|all?erg\w*|intoleranc\w*)\b"),
    ("complements_alimentaris", r"\b(?:alert\w*|avis\w*|retir\w*)\b.*\b(?:complements? alimentaris?|complementos? alimentarios?)\b"),
    ("aliments", r"\b(?:alertes? alimentaries?|alertas? alimentarias?|avisos? alimentaris?|retir\w* (?:d|de) aliments)\b"),
    ("altres_alertes_farmaceutiques", r"\b(?:altres alertes farmaceutiques|otras alertas farmaceuticas)\b"),
    ("avisos_desproveiment", r"\b(?:alert\w*|avis\w*|alternativ\w*)\b.*\b(?:desproveiment\w*|desabastecimiento\w*)\b"),
    ("desproveiments_aemps", r"\b(?:cima|aemps)\b.*\b(?:desproveiments?|desabastecimientos?|subministrament|suministro)\b|"
                           r"\b(?:desproveiments?|desabastecimientos?|subministrament|suministro)\b.*\b(?:cima|aemps)\b"),
    ("desproveiments", r"\b(?:desproveiments?|desabastecimientos?|problemes de subministrament|problemas de suministro)\b"
                       r".*\b(?:medicaments?|medicamentos?|farmaci\w*)\b"),
    ("medicaments_illegals", r"\b(?:medicaments? illegals?|medicamentos? ilegales?)\b"),
    ("productes_sanitaris", r"\b(?:alert\w*|avis\w*|retir\w*)\b.*\b(?:productes? sanitaris?|productos? sanitarios?)\b"),
    ("cosmetics", r"\b(?:alert\w*|avis\w*|retir\w*)\b.*\b(?:cosmetics?|cosmeticos?)\b"),
    ("seguretat_medicaments", r"\b(?:alert\w*|avis\w*)\b.*\bsegure(?:tat|dad)\b.*\b(?:medicaments?|medicamentos?)\b"),
    ("qualitat_medicaments", r"\b(?:alert\w*|avis\w*|retir\w*)\b.*\b(?:qualitat|calidad)\b.*\b(?:medicaments?|medicamentos?)\b"),
    ("alertes_farmaceutiques", r"\b(?:alert\w*|avis\w*)\b.*\b(?:farmaceutic\w*|medicaments?|medicamentos?)\b"),
)


def chat_args(question):
    key = _key(question)
    if re.search(r"\b(?:junt[ae]s? arbitrals?|juntas? arbitrales?) (?:de )?consum(?:o)?\b", key):
        args = {"mode": "juntes"}
        if place := re.search(r"\bconsum(?:o)?\s+(?:de|d['’]|a|en)\s*(.+?)\s*[?.!]*$", question, re.I):
            label = place[1]
            if _key(label) != "catalunya":
                args["municipi"] = label
            elif re.search(r"\bjunta arbitral\b", key):
                args["q"] = "Junta Arbitral de Consum de Catalunya"
        return args
    if re.search(r"\b(?:ral ue|adr eu|resolucio alternativa de litigis|resolucion alternativa de litigios)\b", key):
        args = {"mode": "ral_ue"}
        if term := re.search(r"[«“\"]([^»”\"]+)[»”\"]", question):
            args["q"] = term[1]
        if page := re.search(r"\bpagina (\d{1,4})\b", key):
            args["pagina"] = int(page[1])
        return args
    if re.search(r"\b(?:rapna|siri red de alertas|red (?:nacional )?de alertas|"
                 r"xarxa (?:estatal|espanyola) d alertes|xarxa d alertes (?:estatal|espanyola)|"
                 r"productes insegurs a (?:l estat espanyol|espanya)|productos inseguros en espana)\b", key):
        kind = "rapna"
        if re.search(r"\b(?:filtres|filtros|categor(?:ies|ias)|organs notificadors)\b", key):
            kind = "rapna_filtres"
        elif re.search(r"\b(?:arxiu|archivo|historics?|historicos?|antigues|antiguas)\b", key):
            kind = "rapna_arxiu"
        args = {"mode": "avisos", "tipus": kind}
        if kind != "rapna_filtres":
            if term := re.search(r"[«“\"]([^»”\"]+)[»”\"]", question):
                args["q"] = term[1]
            if ref := re.search(r"\b[0-9]{1,5}/(?:19|20)[0-9]{2}\b", question):
                args["referencia"] = ref[0]
            if year := re.search(r"(?<![/\d])(?:19|20)\d{2}\b", question):
                args["any"] = int(year[0])
        if kind == "rapna_arxiu" and args.get("referencia") and re.search(r"\b(?:pdf|document|documento)\b", key):
            return {"mode": "avisos", "tipus": "rapna_document", "referencia": args["referencia"]}
        return args
    if re.search(r"\b(?:safety gate|rapex|productes insegurs a la unio europea|productos inseguros en la union europea)\b", key):
        kind = "informes_safety_gate" if re.search(r"\b(?:informes|reports)\b", key) else "safety_gate"
        args = {"mode": "avisos", "tipus": kind}
        if kind == "safety_gate":
            term = re.search(r"[«“\"]([^»”\"]+)[»”\"]", question)
            if not term:
                term = re.search(r"\b(?:[A-Z]{1,3}/\d{4,6}/\d{2}|\d{13})\b", question, re.I)
            if term:
                args["q"] = term[1] if term.lastindex else term[0]
        if year := re.search(r"(?<![/\d])(?:19|20)\d{2}\b", question):
            args["any"] = int(year[0])
        if week := re.search(r"\b(?:setmana|semana|week) (\d{1,2})\b", key):
            args["setmana"] = int(week[1])
        return args
    for kind, pattern in _ALERT_QUERIES:
        if re.search(pattern, key):
            args = {"mode": "avisos", "tipus": kind}
            if match := re.search(r"[«“\"]([^»”\"]+)[»”\"]", question):
                args["q"] = match[1]
            if kind in PHARMA_ARCHIVES and (year := re.search(r"\b(?:19|20)\d{2}\b", question)):
                args["any"] = int(year[0])
            return args
    if re.search(r"\b(?:omic|ocic|oficina(?:s|es)? (?:de |del )?consum(?:o)?|"
                 r"oficina municipal d informacio al consumidor)\b", key):
        match = re.search(
            r"\b(?:omic|ocic|consum(?:o)?|consumidor)\s+(?:(?:a|en|de)\s+|d['’])(.+?)\s*[?.!]*$",
            question, re.I,
        )
        if match:
            return {"mode": "oficines", "municipi": match[1]}
        return {"mode": "oficines"}
    if re.search(r"\b(?:arbitratge|arbitraje|arbitrals?)\b", key) and re.search(
        r"\b(?:adherid\w*|adhesions?|empres\w*|comerc\w*)\b", key
    ):
        match = re.search(r"[«“\"]([^»”\"]+)[»”\"]", question)
        if not match:
            match = re.search(
                r"^[¿? ]*(.+?)\s+(?:(?:est[àa]|figura)\s+)?adherid[ao]\s+(?:a[ll]?|en)\b",
                question, re.I,
            )
        return {"mode": "empreses", **({"q": match[1]} if match else {})}
    if re.search(r"\b(?:productes? insegurs?|productos? inseguros?|alert(?:a|es|as) de (?:seguretat|consum|consumo)"
                 r"|retirad\w* (?:del? )?(?:productes?|productos?))\b", key):
        match = re.search(r"[«“\"]([^»”\"]+)[»”\"]", question)
        return {"mode": "avisos", **({"q": match[1]} if match else {})}
    if re.search(r"\b(?:noticies i avisos de consum|avisos de l agencia catalana del consum|avisos de consum)\b", key):
        return {"mode": "avisos", "tipus": "noticies_i_avisos"}
    return None
