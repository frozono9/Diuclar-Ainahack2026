"""Public forests, forestry plans, drove-road classifications and fire history."""
import json
import re
from datetime import date, timedelta
from pathlib import Path
from time import time
from urllib.parse import urljoin, urlsplit

from .agriculture import BASE
from .discovery import _download, official_url
from .forest_roads import lookup as road_lookup
from .plant_health import _location_key, _page, _soup, clean_title
from .territori import _catalogue, geography
from .text import fold, words
from .wfs import question_point

MAPS = BASE + "serveis/cartografia-sig/bases-cartografiques/boscos/"
GEOSERVICES = BASE + "serveis/cartografia-sig/serveis-web-geografics/"
PUBLIC_FORESTS = MAPS + "forest-publiques/"
HARVESTS = MAPS + "aprofitament-fustes-forest-publiques/"
CPF = "https://cpf.gencat.cat/ca/"
IOF = CPF + "linies-dactuacio/planificacio-forestal/"
ROADS = BASE + "ambits/medi-natural/camins-ramaders/"
CLASSIFICATIONS = ROADS + "dar_camins_ramaders_classificats/"
ROAD_MAP = "https://analisi.transparenciacatalunya.cat/d/dvad-g4rw"
FIRE_DATA = "https://analisi.transparenciacatalunya.cat/d/bks7-dkfd"
FIRE_API = "https://analisi.transparenciacatalunya.cat/resource/bks7-dkfd.json"
FIRE_FIELDS = "data_incendi,codi_comarca,comarca,codi_municipi,termemunic,haarbrades,hanoarbrad,hanoforest,haforestal"
FIRE_START, FIRE_END = date(2011, 1, 1), date(2024, 12, 31)
PAF = (BASE + "ambits/medi-natural/gestio-forestal/dar_funcions_boscos/dar_funcio_productiva/"
       "dar_programa_anual_aprofitaments_forests_publiques/dar_programa_anual_aprofitaments/")
SOURCES = {"forests": PUBLIC_FORESTS, "iof": IOF, "iof_conjunts": IOF, "adf": GEOSERVICES, "lots": HARVESTS,
           "perimetres": GEOSERVICES, "anys_perimetres": GEOSERVICES, "camins_classificacio": CLASSIFICATIONS,
           "camins_trams": BASE + "detalls/Article/Camins-ramaders",
           "incendis": FIRE_DATA, "resum_incendis": FIRE_DATA, "programes": PAF}
MAPS_CONFIG = {
    "forests": ("ESPAIS_NATURALS", "ESPAISNATURALS_FORESTS", "FO_CODI FOREST TIP_PROP CUP ELEN ORDENACIO CERTIFIC "
                "AREA_HA MUNICIPI COMARCA CONVENI", "FOREST", "MUNICIPI", "COMARCA", "FO_CODI"),
    "iof": ("VEGETACIO", "VEGETACIO_INSTRORDENFOREST", "PLA_CODI PLA_TIPUS PLA_NUM NOM PLA_VIG PLA_DEF",
            "NOM", None, None, "PLA_CODI"),
    "iof_conjunts": ("VEGETACIO", "VEGETACIO_PTGMFC", "CODI TIPUS NUMERO NOM APROVAT VIGENCIA ANY_A",
                     "NOM", None, None, "CODI"),
    "adf": ("VEGETACIO", "VEGETACIO_AGRUDEFENFOREST", "CODI_ADF NOM_ADF MUNICIPIS", "NOM_ADF", "MUNICIPIS", None, "CODI_ADF"),
    "lots": ("ESPAIS_NATURALS", "ESPAISNATURALS_APROF_FUSTA", "LOT COMARCA MUNICIPI APROFIT FOREST CUP PRODUCTE MODALITAT "
             "QUANTTOTAL QUANTSERRA QUANTTRITU PREUSERRA PREUTRITU PREUBASE PREUINDEX PLECTECNIC",
             "FOREST", "MUNICIPI", "COMARCA", "APROFIT"),
    "perimetres": ("VEGETACIO", "VEGETACIO_INCENDIS", "DATES_FOC CREMAT DATA_INCEN MUNICIPI_D TIPUS_IMAT DATA_IMATG "
                   "CODI_INCEN CODI_FINAL TOPONIM_PA", "TOPONIM_PA", "MUNICIPI_D", None, "CODI_INCEN"),
}
LOT_LAYERS = {2024: "ESPAISNATURALS_APROF_FUSTA", 2025: "ESPAISNATURALS_APROF_FUSTA_25"}


def _fire_history(base, mode, year, start, end, town, county, offset, limit):
    first = max((value for value in (start, date(year, 1, 1) if year else None) if value), default=FIRE_START)
    last = min((value for value in (end, date(year, 12, 31) if year else None) if value), default=FIRE_END)
    base.update(cobertura_font=[FIRE_START.isoformat(), FIRE_END.isoformat()])
    if first > FIRE_END or last < FIRE_START:
        return {**_page(base, [], offset, limit), "estat": "interval_fora_cobertura"}
    if first > last:
        return {**_page(base, [], offset, limit), "estat": "interval_no_admes"}
    clipped = first < FIRE_START or last > FIRE_END
    first, last = max(first, FIRE_START), min(last, FIRE_END)
    conditions = [f"data_incendi >= '{first.isoformat()}T00:00:00'",
                  f"data_incendi < '{(last + timedelta(days=1)).isoformat()}T00:00:00'"]
    for field, value in (("termemunic", town), ("comarca", county)):
        if value:
            escaped = value.upper().replace("’", "'").replace("'", "''")
            conditions.append(f"upper({field}) = '{escaped}'")
    where = {"$where": " AND ".join(conditions)}
    base["interval_consultat"] = [first.isoformat(), last.isoformat()]
    if mode == "resum_incendis":
        source, _, body = _download(FIRE_API, params={
            **where,
            "$select": "date_extract_y(data_incendi) as any,count(*) as incendis,sum(haforestal) as hectareas_forestals,"
                       "sum(hanoforest) as hectareas_no_forestals",
            "$group": "any", "$order": "any DESC",
        }, timeout=12)
        rows = json.loads(body)
        result = _page({**base, "url_consulta": source}, rows, offset, limit)
    else:
        source, _, body = _download(FIRE_API, params={**where, "$select": FIRE_FIELDS, "$order": "data_incendi DESC,:id",
                                                      "$limit": limit + 1, "$offset": offset}, timeout=12)
        rows = json.loads(body)
        _, _, raw = _download(FIRE_API, params={**where, "$select": "count(*) as total"}, timeout=12)
        total = int(json.loads(raw)[0]["total"])
        result = {**base, "url_consulta": source, "estat": "resultats_publicats" if total else "sense_resultats",
                  "resultats": rows[:limit], "total": total, "seguent": offset + limit if len(rows) > limit else None}
    return {**result, "estat": "resultat_parcial"} if clipped else result


def _classifications(base, town, county, query, offset, limit, hour):
    url, soup = _soup(CLASSIFICATIONS, hour)
    rows = []
    terms = set(words(query or ""))
    for table in soup.select("main table"):
        for row in table.select("tr"):
            cells = row.select("td")
            if len(cells) != 4:
                continue
            province, region, municipality, status = (cell.get_text(" ", strip=True) for cell in cells)
            published = {"demarcacio": province, "comarca": region, "municipi": municipality, "estat_font": status}
            if (not town or _location_key(town) == _location_key(municipality)) and (
                    not county or _location_key(county) == _location_key(region)
            ) and terms <= set(words(" ".join(published.values()))):
                links = [urljoin(url, a["href"]) for a in row.select("a[href]")]
                rows.append({**published, "documents": [link for link in links if official_url(link)]})
    return _page({**base, "visor": ROAD_MAP}, rows, offset, limit)


def _programmes(base, year, offset, limit, hour):
    url, soup = _soup(PAF, hour)
    editions = {}
    for link in soup.select("main a[href]"):
        target = urljoin(url, link["href"])
        if not target.startswith(PAF) or not official_url(target):
            continue
        if match := re.search(r"\b(20\d{2})\b", clean_title(link.get_text(" ", strip=True))):
            editions[int(match[1])] = target
    if not editions:
        raise ValueError("L'índex de programes no publica cap anualitat reconeixible.")
    years = sorted(editions, reverse=True)
    selected = year if year is not None else years[0]
    if selected not in editions:
        return {**_page(base, [], offset, limit), "estat": "edicio_no_publicada", "anys_publicats": years}
    source, page = _soup(editions[selected], hour)
    rows = []
    for link in page.select("main a[href]"):
        target = urljoin(source, link["href"])
        if not official_url(target) or not urlsplit(target).path.lower().endswith(".pdf"):
            continue
        title = clean_title(link.get_text(" ", strip=True))
        if not re.search(r"\b(?:aprofitaments?|condicionants|resolucio|plecs?)\b", fold(title)):
            continue
        path_year = re.search(r"/(20\d{2})/", urlsplit(target).path)
        rows.append({"titol": title, "url": target, "any_directori_document": int(path_year[1]) if path_year else None})
    return _page({**base, "any": selected, "anys_publicats": years, "url_consulta": source}, rows, offset, limit)


def _mapped(base, mode, q, code, cup, municipality, county, year, point, bbox, geometry, offset, limit, hour):
    service, layer, names, title_field, town_field, county_field, code_field = MAPS_CONFIG[mode]
    if mode == "lots":
        year = year if year is not None else max(LOT_LAYERS)
        base.update(any=year, anys_publicats=sorted(LOT_LAYERS))
        if year not in LOT_LAYERS:
            return {**_page(base, [], offset, limit), "estat": "edicio_no_publicada"}
        layer = LOT_LAYERS[year]
    if mode == "perimetres" and year:
        base["any"] = year
        layer = f"VEGETACIO_INCENDIS{year}"
        _, layers = _catalogue(service, hour)
        if layer not in layers:
            years = [int(match[1]) for name in layers if (match := re.fullmatch(r"VEGETACIO_INCENDIS(\d{4})", name))]
            return {**_page(base, [], offset, limit), "estat": "edicio_no_publicada", "anys_publicats": years}
    exact = {}
    if code:
        exact[code_field] = int(code) if mode in {"forests", "iof"} else code
    if cup:
        exact["CUP"] = cup
    partial = {field: value for field, value in ((title_field, q), (town_field, municipality), (county_field, county))
               if field and value}
    result = geography("elements", service, layer, None, bbox, point, geometry, offset, limit, exact,
                       public_fields=(*names.split(), "OBJECTID"), order_by="OBJECTID", text_filters=partial)
    return {**result, **base}


def lookup(mode, q, code, cup, municipality, county, year, start, end, point, bbox, geometry, offset, limit,
           road_kind=None, radius=250):
    base = {"mode": mode, "font": SOURCES[mode]}
    hour = int(time()) // 3600
    if mode in {"incendis", "resum_incendis"}:
        return _fire_history(base, mode, year, start, end, municipality, county, offset, limit)
    if mode == "camins_classificacio":
        return _classifications(base, municipality, county, q, offset, limit, hour)
    if mode == "camins_trams":
        return road_lookup(base, road_kind, q, code, municipality, point, radius, geometry, offset, limit, hour)
    if mode == "programes":
        return _programmes(base, year, offset, limit, hour)
    if mode == "anys_perimetres":
        url, layers = _catalogue("VEGETACIO", hour)
        try:
            audit = json.loads((Path(__file__).resolve().parents[1] / "data/forestry-wfs-audit.json").read_text())
        except (OSError, ValueError):
            audit = {}
        return _page({**base, "url_consulta": url, "auditoria_comprovada": audit.get("comprovada")},
                     [{"any": int(match[1]), "capa": name,
                       "auditoria": audit.get("capes", {}).get(name, {"estat": "no_verificada"})}
                      for name in reversed(list(layers))
                      if (match := re.fullmatch(r"VEGETACIO_INCENDIS(\d{4})", name))], offset, limit)
    return _mapped(base, mode, q, code, cup, municipality, county, year, point, bbox, geometry, offset, limit, hour)


def arguments(question):
    text = fold(question)
    if re.search(r"\b(?:tramitar|sollicitar|presentar|descarregar el meu|prorroga|comunicar|permis|autoritzar|modificar|"
                 r"classificar|ocupacio|renovar|crear|ajuts?|subvencions?)\b", text):
        return None
    year = re.search(r"\b(?:19[89]\d|20\d{2})\b", text)
    coords = question_point(question)
    if re.search(r"\b(?:incendis?|incendios?) forestals?\b", text):
        if re.search(r"\b(?:avui|actuals?|ara|alerta|perill|risc)\b", text):
            return None
        if re.search(r"\b(?:edicions|anys|capes)\b", text) and "perimetre" in text:
            return {"mode": "anys_perimetres"}
        if coords or re.search(r"\bperimetres?\b", text):
            mode = "perimetres"
        elif year or re.search(r"\b(?:historic|historial|quants|estadistiques)\b", text):
            mode = "resum_incendis" if re.search(r"\b(?:quants|resum|total|estadistiques)\b", text) else "incendis"
        else:
            return None
    elif re.search(r"\b(?:cam(?:i|ins) ramaders?|vias? pecuarias?)\b", text):
        mode = "camins_trams" if coords or re.search(r"\b(?:tracat|mapa|trams)\b", text) else "camins_classificacio"
    elif re.search(r"\b(?:programa anual d.aprofitaments|programa d.aprofitaments forestals)\b", text):
        mode = "programes"
    elif re.search(r"\b(?:lots de fusta|oferta publica de fusta|subhasta de fusta)\b", text):
        mode = "lots"
    elif re.search(r"\b(?:ptgmfc|plans? forestals? conjunts?)\b", text):
        mode = "iof_conjunts"
    elif re.search(r"\b(?:iof|ptgmf|psgf|instruments? d.ordenacio forestal)\b", text):
        if not coords and not re.search(r"\b(?:mapa|codi|capa|cartograf)\w*", text):
            return None
        mode = "iof"
    elif re.search(r"\b(?:adf|agrupacions? de defensa forestal)\b", text):
        if re.search(r"\b(?:registre|registrar|inscri\w*|certificat|junta)\b", text):
            return None
        mode = "adf"
    elif re.search(r"\b(?:forests? (?:publica|publiques)|bosc(?:os)? publics?|forest d.utilitat publica|cup)\b", text):
        mode = "forests"
    else:
        return None
    result = {"mode": mode}
    if year and mode in {"perimetres", "resum_incendis", "incendis", "lots", "programes"}:
        result["any"] = int(year[0])
    if coords and (mode in MAPS_CONFIG or mode == "camins_trams"):
        result["punt"] = coords
    elif mode in {"forests", "iof", "iof_conjunts", "adf", "camins_trams"} and (
            match := re.search(r"\bcodi\s+(\d{1,9})\b", text)):
        result["codi"] = match[1]
    elif mode == "camins_trams" and (route := re.search(r"\btrams?\s+(?:de|del)\s+(?:la\s+)?(.+?)[?!.]*$", question, re.I)):
        result["q"] = route[1]
    elif mode in {"forests", "adf", "camins_classificacio", "camins_trams", "incendis", "resum_incendis", "lots"}:
        if place := re.search(r"\b(?:a|en)\s+([^0-9]+?)(?:\s+(?:el |l.any |durant )?20\d{2})?[?!.]*$",
                              question, re.I):
            place = place[1].strip()
            if place.lower().startswith("la comarca"):
                result["comarca"] = re.sub(r"^la comarca\s+(?:del?\b|d['’])\s*", "", place, flags=re.I)
            else:
                result["municipi"] = place
    return result
