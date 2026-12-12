"""Public directories for language and environmental volunteering."""
import json
import re
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

import httpx
from bs4 import BeautifulSoup

from .discovery import MADRID, MUNICIPALITIES, _download, _municipalities
from .sports import named_options
from .text import words

VXL = "https://www.vxl.cat/collaboradors-vxl/"
VXL_ENTITIES = VXL + "entitats"
VXL_BUSINESSES = VXL + "establiments"
ENVIRONMENT = "https://voluntariatambiental.cat/"
ENV_API = ENVIRONMENT + "wp-json/wp/v2/"
VXL_MODES = {"vxl_entitats": VXL_ENTITIES, "vxl_establiments": VXL_BUSINESSES}
ENV_MODES = dict.fromkeys(("ambient_activitats", "ambient_arxiu", "ambient_fitxa", "ambient_filtres"), ENVIRONMENT + "#!/llistat")
PORTAL_SOURCES = {**VXL_MODES, "vxl_filtres": VXL_ENTITIES, **ENV_MODES}
VXL_FIELDS = {"municipi", "comarca", "sector", "cnl"}
ENV_FIELDS = {"comarca", "tipus", "organitzador", "public", "espai_natural", "categories"}
VXL_ROWS = {"vxl_entitats": ".block-entity.accordion", "vxl_establiments": ".block-establishment.accordion"}
ENV_EVENT_FIELDS = "id,title,link,inici,final,lloc_poblacio,loc,obert,categories,comarca,organitzador,tipus,public,espai_natural"


def _key(value):
    return " ".join(words(value))


def _pick(value, options):
    value_key = _key(value)
    exact = [option for option in options if value_key in {str(option["codi"]), _key(option["nom"])}]
    if len(exact) == 1:
        return exact[0], []
    return None, (exact or [option for option in options if value_key in _key(option["nom"])])[:20]


def _result(base, rows, offset, limit, **extra):
    end = offset + limit
    visible = rows[offset:end]
    return {**base, **extra, "estat": "resultats_publicats" if visible else "sense_resultats",
            "resultats": visible, "total_font": len(rows), "seguent": end if end < len(rows) else None}


def _vxl_page(source, params):
    url, mime, raw = _download(source, params=params or None, timeout=14)
    if "text/html" not in mime:
        raise ValueError("S'esperava el directori de VxL.")
    soup = BeautifulSoup(raw, "html.parser")
    form = soup.select_one(f'form[action="{urlsplit(source).path}"]')
    if form is None:
        raise ValueError("Falta el formulari de VxL.")
    return url, soup, form


def _vxl_options(form, field):
    options = [{"codi": int(option["value"]), "nom": option.get_text(" ", strip=True)}
               for option in form.select(f'select[name="{field}"] option[value]')
               if option["value"].isdigit()]
    if not options:
        raise ValueError("Falten les opcions de VxL.")
    return options


def _vxl_row(card, url):
    heading = card.select_one("button h3")
    block = card.select_one(".accordion-content > div")
    if heading is None or block is None:
        raise ValueError("Fitxa de VxL inesperada.")
    row = {"nom": heading.get_text(" ", strip=True), "url": url}
    location = []
    for line in block.find_all(["div", "a"], recursive=False):
        value = line.get_text(" ", strip=True)
        if not value:
            continue
        if line.name == "a":
            row["web_publicada"] = value
        elif line.select_one("a[href^='tel:']"):
            row["telefon"] = value
        elif re.fullmatch(r"[^\s@]+@[^\s@]+", value):
            row["correu_publicat"] = value
        else:
            location.append(value)
    row["adreca_font"] = " · ".join(location)
    for index, value in enumerate(location):
        if re.fullmatch(r"[0-9]{5}", value):
            row["codi_postal"] = value
            if index + 1 < len(location):
                row["municipi"] = location[index + 1]
            break
    return row


def _vxl_result_page(source, params, page, fields):
    query = {**params, "page": page} if page else params
    try:
        return _vxl_page(source, query)
    except httpx.HTTPStatusError as exc:
        if not params or exc.response.status_code != 500:
            raise
        # Some views only answer the complete native form submission.
        native = {field: query.get(field, "All") for field in fields}
        if page:
            native["page"] = page
        return _vxl_page(source, native)


def _vxl_lookup(base, query, municipality, county, sector, centre, field, offset, limit):
    source = base["font"]
    if base["mode"] == "vxl_filtres":
        _, _, form = _vxl_page(source, {})
        options = _vxl_options(form, field)
        options = [option for option in options if not query or _key(query) in _key(option["nom"])]
        return _result(base, options, offset, limit, camp=field)

    params = {}
    fields = []
    filters = {"municipi": municipality, "comarca": county, "sector": sector, "cnl": centre}
    if any(filters.values()):
        _, _, form = _vxl_page(source, {})
        fields = [select["name"] for select in form.select("select[name]") if select["name"] in VXL_FIELDS]
        for name, value in filters.items():
            if not value:
                continue
            option, alternatives = _pick(value, _vxl_options(form, name))
            if option is None:
                return {**base, "estat": "cal_filtre", "camp": name, "opcions": alternatives, "resultats": []}
            params[name] = option["codi"]
    page_size = 20
    page, skip = divmod(offset, page_size)
    rows = []
    first_url = None
    has_more = True
    while len(rows) < limit and has_more:
        try:
            url, soup, _ = _vxl_result_page(source, params, page, fields)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code < 500:
                raise
            return {**base, "url_consulta": first_url or str(exc.request.url), "filtres": params,
                    "estat": "resultats_parcials" if rows else "font_no_disponible", "resultats": rows,
                    "total_font": None, "paginacio": "font_no_disponible", "pagina_font": page + 1,
                    "http_font": exc.response.status_code, "seguent": offset + len(rows) if rows else None}
        first_url = first_url or url
        cards = soup.select(VXL_ROWS[base["mode"]])
        has_more = soup.select_one(".pager__item--next a") is not None
        if len(cards) > page_size or (has_more and len(cards) != page_size):
            raise ValueError("Ha canviat la paginació del directori de VxL.")
        rows.extend(_vxl_row(card, url) for card in cards[skip:])
        skip = 0
        page += 1
    return {**base, "url_consulta": first_url, "estat": "resultats_publicats" if rows else "sense_resultats",
            "filtres": params, "resultats": rows[:limit], "total_font": None,
            "seguent": offset + limit if len(rows) > limit or has_more else None}


def _environment_json(path, params, timeout=14):
    _, mime, raw = _download(ENV_API + path, params=params, timeout=timeout)
    if "json" not in mime:
        raise ValueError("S'esperava el JSON del portal ambiental.")
    return json.loads(raw)


def _environment_pages(path, params, page_size=100, timeout=14):
    entries = []
    for offset in range(0, 1000, page_size):
        rows = _environment_json(path, {**params, "per_page": page_size, "offset": offset}, timeout=timeout)
        if not isinstance(rows, list):
            raise ValueError("Llistat ambiental inesperat.")
        entries.extend(rows)
        if len(rows) < page_size:
            return entries
    raise ValueError("El portal supera el límit de lectura.")


def _environment_options(field, query=None):
    params = {"_fields": "id,name,slug,link,count"}
    if query:
        params["search"] = query
    return [{"codi": item["id"], "nom": BeautifulSoup(item["name"], "html.parser").get_text(" ", strip=True),
             "slug": item["slug"], "url": item["link"], "entrades_font": item["count"]}
            for item in _environment_pages(field, params)]


def _environment_date(value):
    return datetime.fromtimestamp(int(value), MADRID) if value not in (None, "", 0, "0") else None


def _environment_row(item):
    url = item["link"]
    if not url.startswith(ENVIRONMENT + "activitat/"):
        raise ValueError("Fitxa ambiental inesperada.")
    first = _environment_date(item.get("inici"))
    last = _environment_date(item.get("final"))
    return {"id": item["id"], "nom": BeautifulSoup(item["title"]["rendered"], "html.parser").get_text(" ", strip=True),
            "url": url, "lloc": item.get("loc"), "municipi_font": item.get("lloc_poblacio"),
            "inici_font": first.isoformat() if first else None, "fi_font": last.isoformat() if last else None,
            "llarga_durada": first is None and last is None,
            "classificacio": {name: item.get(name, []) for name in sorted(ENV_FIELDS)},
            "inscripcio": {"execucio": "no_verificada"}}


def _environment_featured(base, offset, limit):
    _, _, raw = _download(ENVIRONMENT, timeout=12)
    soup = BeautifulSoup(raw, "html.parser")
    rows = []
    for card in soup.select(".llistat_activitats article.una_activitat"):
        link = card.select_one("h2 a[href]")
        if not link or not link["href"].startswith(ENVIRONMENT + "activitat/"):
            continue
        when = card.select_one(".una_activitat_data")
        where = card.select_one(".una_activitat_lloc")
        rows.append({"nom": link.get_text(" ", strip=True), "url": link["href"],
                     "dates_publicades": when.get_text(" ", strip=True) if when else None,
                     "lloc": where.get_text(" ", strip=True) if where else None,
                     "inscripcio": {"execucio": "no_verificada"}})
    if not rows:
        raise ValueError("Falten les activitats destacades.")
    page = _result(base, rows, offset, limit, abast="activitats_destacades", url_consulta=ENVIRONMENT)
    return {**page, "estat": "resultats_parcials", "total_font": None, "mostra_disponible": len(rows),
            "mostra_parcial": True, "agenda": "font_no_disponible"}


def _municipality_county(municipality):
    matches = named_options(municipality, _municipalities())
    if len(matches) != 1:
        return None
    _, code = matches[0]
    _, _, raw = _download(MUNICIPALITIES, params={"$select": "comarca", "codi_municipi": code})
    rows = json.loads(raw)
    return rows[0].get("comarca") if len(rows) == 1 else None


def _environment_lookup(base, query, municipality, filters, field, entry_id, first_day, last_day,
                        long_duration, offset, limit):
    mode = base["mode"]
    if mode == "ambient_filtres":
        return _result(base, _environment_options(field, query), offset, limit, camp=field)
    if mode == "ambient_fitxa":
        try:
            item = _environment_json(f"va_event/{entry_id}", {"_fields": ENV_EVENT_FIELDS + ",location"})
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {404, 410}:
                return {**base, "estat": "fitxa_no_publicada", "resultats": []}
            raise
        row = _environment_row(item)
        row["coordenades_font"] = item.get("location")
        return _result(base, [row], 0, 1, url_consulta=row["url"])

    params = {"_fields": ENV_EVENT_FIELDS, "orderby": "id", "order": "desc"}
    if query:
        params["search"] = query
    inferred_county = _municipality_county(municipality) if municipality and not filters["comarca"] else None
    if inferred_county:
        filters["comarca"] = inferred_county
    for name, value in filters.items():
        if not value:
            continue
        if value.isdigit():
            params[name] = int(value)
            continue
        choices, alternatives = _pick(value, _environment_options(name, value))
        if choices is None:
            if name == "comarca" and inferred_county:
                continue
            return {**base, "estat": "cal_filtre", "camp": name, "opcions": alternatives, "resultats": []}
        params[name] = choices["codi"]
    if mode == "ambient_arxiu":
        records = _environment_json("va_event", {**params, "offset": offset, "per_page": limit + 1})
        if not isinstance(records, list):
            raise ValueError("Arxiu ambiental inesperat.")
        rows = [_environment_row(event) for event in records[:limit]]
        return {**base, "abast": "fitxes_publicades", "estat": "resultats_publicats" if rows else "sense_resultats",
                "resultats": rows, "total_font": None, "seguent": offset + limit if len(records) > limit else None}
    params.update(future=1, order="asc")
    filtered = bool(query or any(name in params for name in ENV_FIELDS))
    try:
        events = _environment_pages("va_event", params, timeout=14 if filtered else 6)
    except (httpx.TimeoutException, httpx.HTTPStatusError) as exc:
        if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code < 500:
            raise
        if filtered or municipality or first_day or last_day or long_duration is False:
            raise
        return _environment_featured(base, offset, limit)
    rows = []
    today = datetime.now(MADRID).date()
    for item in events:
        start = _environment_date(item.get("inici"))
        end = _environment_date(item.get("final")) or start
        if end and end.date() < today:
            continue
        if first_day and (not end or end.date() < first_day):
            continue
        if last_day and (not start or start.date() > last_day):
            continue
        if long_duration is False and not (start or end):
            continue
        locations = {_key(item.get(name) or "") for name in ("lloc_poblacio", "loc")}
        if municipality and not any(f" {_key(municipality)} " in f" {location} " for location in locations):
            continue
        rows.append(_environment_row(item))
    rows.sort(key=lambda row: (row["inici_font"] is None, row["inici_font"] or "", row["id"]))
    return _result(base, rows, offset, limit, abast="agenda_publicada", url_consulta=base["font"],
                   comarca_inferida=inferred_county if "comarca" in params else None)


def lookup(mode, query, municipality, county, theme, entry_id, first_day, last_day, offset, limit, *,
           centre, field, organizer, audience, area, category, long_duration):
    base = {"mode": mode, "font": PORTAL_SOURCES[mode]}
    if mode.startswith("vxl_"):
        return _vxl_lookup(base, query, municipality, county, theme, centre, field, offset, limit)
    filters = {"comarca": county, "tipus": theme, "organitzador": organizer, "public": audience,
               "espai_natural": area, "categories": category}
    return _environment_lookup(base, query, municipality, filters, field, entry_id, first_day, last_day,
                               long_duration, offset, limit)


def chat_args(question):
    slug = _key(question)
    if re.search(r"\b(?:vxl|voluntariat per la llengua|voluntariado por la lengua)\b", slug):
        if re.search(r"\b(?:establiments?|establecimientos?|comercos?|comercios?)\b", slug):
            mode = "vxl_establiments"
        elif re.search(r"\b(?:entitats|entidades|collaboradors|colaboradores)\b", slug):
            mode = "vxl_entitats"
        else:
            return None
    elif re.search(r"\b(?:voluntariat|voluntariado) ambiental\b", slug) and re.search(
            r"\b(?:activitats?|actividades|agenda|properes|proximas|buscar|trobar|cercar|arxiu|archivo|historic|historico)\b", slug):
        if re.search(r"\b(?:publicar|donar d alta|registrar|connecta t|connectat)\b", slug):
            return None
        mode = ("ambient_arxiu" if re.search(r"\b(?:arxiu|archivo|historic|historico)\b", slug)
                else "ambient_activitats")
    else:
        return None
    args = {"mode": mode}
    if mode != "ambient_arxiu" and (match := re.search(r"\b(?:a|en)\s+([^?!.]+)[?!.]*$", question, re.I)):
        value = match[1].strip()
        if _key(value) not in {"catalunya", "cataluna", "el vxl"}:
            args["municipi"] = value
    return args
