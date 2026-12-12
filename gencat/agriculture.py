"""Published SIGPAC, DUN, livestock and agricultural map lookups."""
import csv
import io
import json
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from time import time
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from .discovery import _download, official_url
from .territori import _catalogue, geography
from .text import fold
from .wfs import question_point

BASE = "https://agricultura.gencat.cat/ca/"
SIGPAC = BASE + "ambits/desenvolupament-rural/sigpac/"
DUN = BASE + "ambits/desenvolupament-rural/declaracio-unica-agraria/"
CROPS = SIGPAC + "mapa-cultius/"
HOLDINGS = DUN + "dades-dun/mapa-explotacions-agricoles-dun-catalunya-2019/"
RER = BASE + "serveis/registres-oficials/ramaderia-sanitat-animal/registre-explotacions-ramaderes"
EDERAN = BASE + "ambits/ramaderia/dar_dejeccions_ramaderes_fertilitzants_nitrogenats/ederan/"
IRRIGATION = BASE + "serveis/cartografia-sig/bases-cartografiques/infraestructures/regadius/index.html"
ERVC = BASE + "ambits/agricultura/vinya/e-rvc/"
VINEYARD_DATA = "https://analisi.transparenciacatalunya.cat/resource/4y9x-23kr.json"
SIGPAC_VIEWER = "https://aplicacions.agricultura.gencat.cat/sigpac2/visor/"
CROP_VIEWER = "https://sig.gencat.cat/visors/Cultius_DUN_SIGPAC.html"
SOURCES = {"campanyes": SIGPAC, "capes": SIGPAC + "descarregues/", "parcelles": SIGPAC, "recintes": SIGPAC, "cultius": CROPS,
           "explotacions_agricoles": HOLDINGS, "recintes_fertilitzables": EDERAN, "regadius": IRRIGATION,
           "registre_ramader": RER, "vinyes": ERVC}

PARCEL_CODE = r"[0-9]{5}:[0-9]{1,4}:[0-9]{1,4}:[0-9]{1,4}:[0-9]{1,7}"
RECINTE_CODE = PARCEL_CODE + r":[0-9]{1,5}"
REGA = r"ES[0-9]{12}"
OFFICIAL_MARK = r"[0-9]{3}[0-9A-Z][0-9A-Z]{2}"
VINEYARD_CODE = r"[A-Z]{2}[0-9]{3,7}"
VINEYARD_FIELDS = ("codi_pv,municipi,codi_municipi,agregat,zona,poligon,parcela,recinte,"
                   "sup_total_grafica,varietat,campanya")
MAP_FIELDS = {
    "parcelles": "ID_PAR PRO MUN AGR ZON POL PAR HA",
    "recintes": "ID_REC ID_PAR CAMPANYA ID_MUN ID_COM MUNICIPI COMARCA PRO MUN AGR ZON POL PAR REC US HA SR CA PV "
                "PENDENT REGIO TIPUS_PAST INCIDENCIA",
    "cultius": "CAMPANYA ID_REC ID_MUN NOM_MUN NOM_COM NPROD NVAR GRUP_NOM REG_TIN NSIST_REG NPROD2A NVAR2A "
               "SUP_DEC_H SUP_NETA_H MUNICIPI COMARCA GRUP CULTIU SECA_REGAD SIST_REGAD VARIETAT CULTIU_SEC PRODUCTE2N HA",
    "explotacions_agricoles": "CAMPANYA NOM_PRO N_MUN_INE C_MUN_INE OTE CODI_DOP VENDA_PROX HA_DEC",
    "recintes_fertilitzables": "ID_REC CAMPANYA PROVINCIA COMARCA MUNICIPI PENDENT DATA_DADES COEF_REG_S "
                              "USO_SIGPAC SUP_SIGPAC ZV_NITRATS",
    "regadius": "ID_ACT_F TIPUS_REG NOM_ACTUAC DOTACIO SUP_BONA TIPUS_DOTA SITUACIO_F SITUACIO_A",
}
RER_FIELDS = {
    "MO": "marca_oficial", "CODI REGA": "codi_rega", "ESTAT EXPLOTACIÓ": "estat_explotacio",
    "COMARCA EXPLOTACIÓ": "comarca", "MUNICIPI EXPLOTACIÓ": "municipi", "TIPUS EXPLOTACIÓ": "tipus",
    "ESPÈCIE": "especie", "SUBESPÈCIE": "subespecie", "TIPUS SUBEXPLOTACIÓ": "tipus_subexplotacio",
    "ESTAT SUBEXPLOTACIÓ": "estat_subexplotacio", "CLASSIFICACIÓ ZOOTÈCNICA": "classificacio",
    "SISTEMA PRODUCTIU": "sistema_productiu", "CAPACITAT PRODUCTIVA": "capacitat_productiva_font",
    "CAP Nº TOTAL ANIMALS": "capacitat_total_animals_font", "DATA ACTUALITZACIÓ CAPACITAT": "data_capacitat_font",
}


def _editions(layers):
    definitions = (("parcelles", r"SIGPAC_PAR(\d{2})", 2000),
                   ("recintes", r"SIGPAC_REC(\d{2})", 2000),
                   ("cultius", r"AGRICULTURA_CULTIUS_DUN(\d{4})", 0),
                   ("cultius", r"AGRICULTURA_PARCELS_CULTIUS(\d{2})", 2000),
                   ("explotacions_agricoles", r"AGRICULTURA_MAPAEXPLOT_(\d{4})", 0))
    editions = {mode: {} for mode in MAP_FIELDS}
    for mode, pattern, century in definitions:
        for layer in layers:
            if match := re.fullmatch(pattern, layer):
                editions[mode][century + int(match[1])] = layer
    # The older crop layers report a distinct historical map. Prefer the parcel layer where both exist.
    for mode, layer in (("recintes_fertilitzables", "AGRICULTURA_EDERAN"), ("regadius", "AGRICULTURA_PLAREGADIUS")):
        if layer in layers:
            editions[mode][None] = layer
    return editions


def _layer_results(layers, editions, offset, limit):
    mapped = {layer: mode for mode, available in editions.items() for layer in available.values()}
    path = Path(__file__).resolve().parents[1] / "data/agriculture-wfs-audit.json"
    try:
        audit = json.loads(path.read_text())
    except (OSError, ValueError):
        audit = {}
    rows = [{**info, "mode_consulta": mapped.get(layer),
             "auditoria": audit.get("capes", {}).get(layer, {"estat": "no_verificada"})}
            for layer, info in layers.items()]
    end = offset + limit
    return {"estat": "resultats_publicats", "total": len(rows), "resultats": rows[offset:end],
            "auditoria_comprovada": audit.get("comprovada"), "seguent": end if end < len(rows) else None}


@lru_cache(maxsize=2)
def _rer(hour):
    source, _, html = _download(RER)
    for anchor in BeautifulSoup(html, "html.parser").select("main a[href]"):
        link = urljoin(source, anchor["href"])
        if (official_url(link) and urlsplit(link).path.endswith("/RER_llistat_explotacions_catalanes.csv")):
            match = re.search(r"\b\d{2}/\d{2}/\d{4}\b", anchor.get_text(" ", strip=True))
            date = datetime.strptime(match[0], "%d/%m/%Y").date().isoformat() if match else None
            break
    else:
        raise ValueError("El registre no enllaça el fitxer CSV.")
    url, _, body = _download(link, max_bytes=30_000_000, timeout=25)
    reader = csv.DictReader(io.StringIO(body.decode("utf-8-sig"), newline=""))
    if not reader.fieldnames or not RER_FIELDS.keys() <= set(reader.fieldnames):
        raise ValueError("El format de l'exportació del registre ha canviat.")
    rows = []
    for raw in reader:
        if None in raw or any(raw[key] is None for key in RER_FIELDS):
            raise ValueError("El registre ha retornat una fila incompleta.")
        row = {label: raw[field].strip() for field, label in RER_FIELDS.items() if raw[field].strip()}
        if row.get("codi_rega"):
            rows.append(row)
    return url, date, rows


def _register(code, mark, municipality, county, species, offset, limit, hour):
    source, date, rows = _rer(hour)
    filters = {key: fold(value.strip()) for key, value in
               (("codi_rega", code), ("marca_oficial", mark), ("municipi", municipality),
                ("comarca", county), ("especie", species)) if value}
    matches = [r for r in rows if all(fold(r.get(key, "")) == value for key, value in filters.items())]
    end = offset + limit
    return {"url_consulta": source, "data_edicio_font": date, "total": len(matches),
            "total_explotacions": len({row["codi_rega"] for row in matches}),
            "estat": "resultats_publicats" if matches else "sense_resultats",
            "resultats": matches[offset:end], "seguent": end if end < len(matches) else None}


def _vineyards(year, code, municipality, variety, offset, limit):
    filters = {}
    if year is not None:
        filters["campanya"] = str(year)
    if code:
        filters["codi_pv"] = code.upper()
    conditions = []
    if municipality:
        name = municipality.upper().replace("’", "'").replace("'", "''")
        conditions.append(f"upper(municipi) = '{name}'")
    if variety:
        name = variety.upper().replace("'", "''")
        conditions.append(f"contains(upper(varietat), '{name}')")
    if conditions:
        filters["$where"] = " AND ".join(conditions)
    params = {**filters, "$select": VINEYARD_FIELDS, "$order": "codi_pv,:id", "$limit": limit + 1, "$offset": offset}
    url, _, raw = _download(VINEYARD_DATA, params=params, timeout=12)
    rows = json.loads(raw)
    _, _, raw = _download(VINEYARD_DATA, params={**filters, "$select": "count(*) as total"}, timeout=12)
    total = int(json.loads(raw)[0]["total"])
    return {"url_consulta": url, "estat": "resultats_publicats" if total else "sense_resultats",
            "total": total, "resultats": rows[:limit], "seguent": offset + limit if len(rows) > limit else None}


def lookup(mode, year, code, mark, municipality, county, species, variety, point, bbox, shape, offset, limit):
    base = {"mode": mode, "font": SOURCES[mode]}
    hour = int(time()) // 3600
    if mode == "registre_ramader":
        return {**base, **_register(code, mark, municipality, county, species, offset, limit, hour)}
    if mode == "vinyes":
        return {**base, **_vineyards(year, code, municipality, variety, offset, limit)}
    catalog, layers = _catalogue("AGRICULTURA", hour)
    editions = _editions(layers)
    if mode == "capes":
        return {**base, "url_consulta": catalog, **_layer_results(layers, editions, offset, limit)}
    if mode == "campanyes":
        rows = [{"mode": name, "campanyes": sorted(y for y in available if y is not None),
                 "capa_sense_campanya": available.get(None)} for name, available in editions.items()]
        return {**base, "url_consulta": catalog, "estat": "resultats_publicats", "total": len(rows),
                "resultats": rows[offset:offset + limit], "seguent": offset + limit if offset + limit < len(rows) else None}
    available = editions[mode]
    years = sorted(y for y in available if y is not None)
    year = year if year is not None else years[-1] if years else None
    base.update(campanya=year, campanyes_publicades=years)
    if year not in available:
        return {**base, "estat": "campanya_no_publicada", "url_consulta": catalog, "resultats": []}
    layer = available[year]
    if mode == "regadius":
        base["pla_font"] = "2008-2020"
    filters = {}
    if code and mode == "cultius" and layer.startswith("AGRICULTURA_CULTIUS_DUN"):
        return {**base, "estat": "cal_punt_o_area", "visor": CROP_VIEWER, "resultats": []}
    if code:
        filters["ID_PAR" if mode == "parcelles" else "ID_REC"] = code
    fields = (*MAP_FIELDS[mode].split(), "OBJECTID")
    result = geography("elements", "AGRICULTURA", layer, None, bbox, point, shape, offset, limit, filters,
                       public_fields=fields, order_by="OBJECTID", timeout=25 if code else 10)
    viewer = {"recintes": SIGPAC_VIEWER, "parcelles": SIGPAC_VIEWER, "cultius": CROP_VIEWER}.get(mode)
    return {**result, **base, "visor": viewer}


def arguments(question):
    text = fold(question)
    if re.search(r"\b(?:modificar|modificacio|allegar|allegacio|sollicitar|solicitar|alta|baixa|presentar|pagar|"
                 r"els meus|les meves|la meva|cedir|cessio|visor)\b", text):
        return None
    year = re.search(r"(?<![:\d])20(?:1[3-9]|[2-9][0-9])(?![:\d])", text)
    point = question_point(question)
    reference = re.search(rf"(?<!\d)(?:{RECINTE_CODE}|{PARCEL_CODE})(?![:\d])", question)
    rega = re.search(rf"\b{REGA}\b", question, re.I)
    if rega:
        return {"mode": "registre_ramader", "codi": rega[0].upper()}
    if mark := re.search(rf"\bmarca oficial\s+({OFFICIAL_MARK})\b", question, re.I):
        return {"mode": "registre_ramader", "marca": mark[1].upper()}
    if re.search(r"\b(?:parcel[.\s]*la(?: viticola| de vinya)|parcel[.\s]*les viticoles|vinyes inscrites)\b", text):
        args = {"mode": "vinyes"}
        if code := re.search(rf"\b{VINEYARD_CODE}\b", question, re.I):
            args["codi"] = code[0].upper()
        elif place := re.search(r"\b(?:a|en)\s+(.+?)[?!.]*$", question, re.I):
            args["municipi"] = place[1]
        return args
    if re.search(r"\b(?:mapa [a-z ]{0,16}cultius|cultiu declarat|cultius dun|cultivo declarado)\b", text):
        mode = "cultius"
    elif re.search(r"\b(?:fertilitzable[s]?|zona vulnerable [a-z ]{0,16}nitrats)\b", text):
        mode = "recintes_fertilitzables"
    elif re.search(r"\b(?:pla de regadius|pla de regadiu|plan de regadios)\b", text):
        mode = "regadius"
    elif re.search(r"\b(?:mapa d.explotacions agricoles|mapa de explotaciones agricolas)\b", text):
        mode = "explotacions_agricoles"
    elif re.search(r"\b(?:registre d.explotacions ramaderes|registro de explotaciones ganaderas)\b", text):
        mode = "registre_ramader"
    elif re.search(r"\bsigpac\b", text) or (reference and question.strip(" ?!.") == reference[0]):
        if re.search(r"\b(?:capes|capas|wfs|auditoria)\b", text):
            return {"mode": "capes"}
        if re.search(r"\b(?:campanyes|campanas|anys|edicio|historiques)\b", text):
            return {"mode": "campanyes"}
        parcel = (re.fullmatch(PARCEL_CODE, reference[0]) if reference
                  else re.search(r"\bparcel[.\s]*(?:la|les)\b", text))
        mode = "parcelles" if parcel else "recintes"
    else:
        return None
    args = {"mode": mode}
    if point and not reference and mode != "registre_ramader":
        args["punt"] = point
    if reference and mode in {"parcelles", "recintes", "cultius", "recintes_fertilitzables"}:
        if re.fullmatch(PARCEL_CODE if mode == "parcelles" else RECINTE_CODE, reference[0]):
            args["codi"] = reference[0]
    if year and mode not in {"registre_ramader", "recintes_fertilitzables", "regadius"}:
        args["any"] = int(year[0])
    if mode == "registre_ramader" and (place := re.search(r"\b(?:ramaderes|ganaderas)\s+(?:a|en)\s+(.+?)[?!.]*$", question, re.I)):
        args["municipi"] = place[1]
    return args
