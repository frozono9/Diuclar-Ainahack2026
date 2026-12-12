"""Published fishing-zone attributes and distances to mapped inland stretches."""
import json
import math
import re
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from urllib.parse import urljoin
from xml.etree.ElementTree import ParseError

import httpx
from bs4 import BeautifulSoup
from pyproj import Transformer

from .discovery import _download, official_url
from .territori import SIG, _schema, _wfs
from .text import fold, words
from .wfs import question_point

GUIDE = "https://agricultura.gencat.cat/ca/ambits/medi-natural/pesca-continental/"
NORMATIVE = GUIDE + "normativa/"
MAP = "https://sig.gencat.cat/visors/Pesca.html"
LICENCE = "https://tramits.gencat.cat/ca/tramits/tramits-temes/Llicencia-de-pesca-recreativa-de-superficie"
PERMIT = "https://tramits.gencat.cat/ca/tramits/tramits-temes/8363_Permis-de-pesca-en-zona-controlada-i-competicions-esportives?moda=1"
LAYERS = {"controlada": "FAUNA_ZONESPESCACONTROLADA", "lliure_sense_mort": "FAUNA_ZONESLLIURESENSEMORT",
          "refugi": "FAUNA_REFUGIS"}
COMMON = {"RIU": "riu", "MUNICIPI": "municipi_font", "COMARCA": "comarca_font", "PROVINCIA": "provincia",
          "CONCA": "conca", "OBSERVACIO": "observacions"}
FIELDS = {
    "controlada": {**COMMON, "MATRICULA": "codi", "NOM_ZPC": "nom", "PERMIS": "permis_font", "MODALITAT": "modalitat",
                   "PER_HAB": "periode_habil_font", "DIA_DESC": "dia_descans_font", "CAPTURES": "captures_font",
                   "ART_ESQUER": "arts_esquers_font", "N_PERMISOS": "nombre_permisos_font",
                   "LIM_INF": "limit_inferior", "LIM_SUP": "limit_superior", "LONG_KM": "longitud_km",
                   "SUP_HA": "superficie_ha", "SOC_PESC": "societat"},
    "lliure_sense_mort": {**COMMON, "CODI_ZLLSM": "codi", "PERIODE_HABIL": "periode_habil_font",
                         "ARTS_I_ESQUERS_PERMESOS": "arts_esquers_font", "SOCIETAT_DE_PESCADORS": "societat",
                         "LIMIT_INFERIOR": "limit_inferior", "LIMIT_SUPERIOR": "limit_superior",
                         "LONGITUD_KM": "longitud_km", "SUP_HA": "superficie_ha"},
    "refugi": {"NOM": "nom", "LIMIT": "limits_font", "PROVINCIA": "provincia", "CONCA": "conca", "KM": "longitud_km"},
}
CODE = re.compile(r"\b(?:ZLLSM-)?[A-Z]{2,3}-\d{1,3}[A-Z]?\b", re.I)
PROJECTED = "EPSG:25831"


def _zone(kind, feature):
    props = feature["properties"]
    row = {"id_font": feature["id"], "tipus": kind}
    for field, key in FIELDS[kind].items():
        value = props.get(field)
        if isinstance(value, str):
            value = value.strip()
        if value is not None and value != "":
            row[key] = value
    return row


@lru_cache(maxsize=1)
def _projection():
    return Transformer.from_crs("EPSG:4326", PROJECTED, always_xy=True)


def _segment_distance(x, y, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = dx * dx + dy * dy
    ratio = min(1, max(0, ((x - a[0]) * dx + (y - a[1]) * dy) / length)) if length else 0
    return math.hypot(x - a[0] - ratio * dx, y - a[1] - ratio * dy)


def _distance(geometry, xy):
    if not geometry or geometry.get("type") not in {"LineString", "MultiLineString"}:
        raise ValueError("La capa de pesca no ha retornat una línia.")
    lines = geometry["coordinates"]
    if geometry["type"] == "LineString":
        lines = [lines]
    return min(_segment_distance(*xy, a, b) for line in lines for a, b in zip(line, line[1:]))


@lru_cache(maxsize=20)
def _features(kind, xy, radius, hour):
    layer = LAYERS[kind]
    _, fields = _schema("FAUNA", layer, hour)
    if "OBJECTID" not in fields or not FIELDS[kind].keys() <= fields.keys():
        raise ValueError("Els camps de la capa han canviat.")
    params = {"typeNames": f"FAUNA:{layer}", "count": 200, "outputFormat": "application/json",
              "srsName": PROJECTED, "sortBy": "OBJECTID"}
    attrs = ["OBJECTID", *FIELDS[kind]]
    if xy:
        attrs.append("SHAPE")
        x, y = xy
        params["bbox"] = f"{x-radius},{y-radius},{x+radius},{y+radius},{PROJECTED}"
    params["propertyName"] = ",".join(attrs)
    seen = set()
    rows = []
    for start in range(0, 2000, 200):
        source, _, raw = _wfs("FAUNA", "GetFeature", **params, startIndex=start)
        data = json.loads(raw)
        crs = (data.get("crs") or {}).get("properties", {}).get("name", "")
        if data.get("type") != "FeatureCollection" or (xy and data.get("features") and not crs.endswith(":25831")):
            raise ValueError("Format o projecció inesperats a la capa de pesca.")
        features = data["features"]
        for feature in features:
            row = _zone(kind, feature)
            identifier = row["id_font"]
            if identifier in seen:
                raise ValueError("La capa ha repetit un element durant la lectura.")
            seen.add(identifier)
            if xy:
                distance = _distance(feature["geometry"], xy)
                if distance > radius:
                    continue
                row["distancia_tram_m"] = round(distance, 1)
            rows.append(row)
        if len(features) < 200:
            expected = data.get("numberMatched")
            if type(expected) is int and expected != len(seen):
                raise ValueError("La capa no ha retornat tots els elements anunciats.")
            return rows, source
    raise ValueError("La capa supera el límit de lectura.")


def _normal(value):
    return " ".join(words(value or ""))


def _read_layer(kind, xy, radius, hour):
    try:
        return kind, *_features(kind, xy, radius, hour)
    except (httpx.HTTPError, ValueError, KeyError, TypeError, ParseError):
        return kind, None, SIG + "FAUNA/wfs"


def _regulations():
    _, _, html = _download(NORMATIVE, timeout=15)
    links = {}
    for link in BeautifulSoup(html, "html.parser").select("a[href]"):
        title = link.get_text(" ", strip=True)
        if not re.search(r"ordena la pesca.*(?:aigües continentals|temporada)", title, re.I):
            continue
        target = urljoin(NORMATIVE, link["href"])
        if official_url(target):
            links[target] = {"titol": title.replace("(Obre en una nova finestra)", "").strip(), "url": target}
    return list(links.values())


def lookup(mode, kind, query, code, municipality, basin, point, radius, offset, limit, hour):
    base = {"font": GUIDE, "visor": MAP, "normativa": NORMATIVE, "llicencia": LICENCE, "permis_zpc": PERMIT,
            "mode": mode, "resultats": [], "seguent": None}
    if mode == "normativa":
        rows = _regulations()
        return {**base, "estat": "resultats_publicats" if rows else "normativa_no_identificada", "resultats": rows}
    selected = [kind] if kind else list(LAYERS)
    xy = None
    if point:
        lat, lon = point
        xy = _projection().transform(lon, lat)
    rows, sources, unavailable, without_municipality = [], {}, [], []
    with ThreadPoolExecutor(max_workers=len(selected)) as pool:
        for current, features, source in pool.map(lambda item: _read_layer(item, xy, radius, hour), selected):
            sources[current] = source
            if features is None:
                unavailable.append(current)
            elif municipality and "municipi_font" not in FIELDS[current].values():
                without_municipality.append(current)
            else:
                rows.extend(features)
    terms = set(words(query or ""))
    matched = [r for r in rows if (not code or _normal(r.get("codi")) == _normal(code))
               and (not municipality or _normal(municipality) in {_normal(v) for v in
                    re.split(r"[,;/]", r.get("municipi_font", ""))})
               and (not basin or _normal(r.get("conca")) == _normal(basin))
               and terms <= set(words(" ".join(r.get(key, "") for key in ("nom", "codi", "riu", "conca",
                                                                         "municipi_font", "comarca_font"))))]
    matched.sort(key=lambda r: (r.get("distancia_tram_m", 0), r.get("codi", ""), r.get("nom", ""), r["id_font"]))
    end = offset + limit
    if len(unavailable) == len(selected):
        status = "font_no_disponible"
    elif unavailable or without_municipality:
        status = "resultat_parcial"
    else:
        status = "resultats_publicats" if matched else "sense_resultats"
    return {**base, "estat": status, "capes_no_disponibles": unavailable, "capes_sense_municipi": without_municipality,
            "fonts_capes": sources, "punt_wgs84": point, "radi_m": radius if point else None, "total": len(matched),
            "resultats": matched[offset:end], "seguent": end if end < len(matched) else None}


def arguments(question):
    text = fold(question)
    if not re.search(r"\b(?:pesc(?:a|ar)|zpc|zllsm)\b", text):
        return None
    if re.search(r"\b(?:llicencia|licencia|reimprimir|pagar|comprar|sollicitar|solicitar|esportiva|subaquatica|"
                 r"maritima|permisos especials)\b", text):
        return None
    if re.search(r"\b(?:permis|permiso)\b", text) and not (CODE.search(question) or question_point(question)):
        return None
    if re.search(r"\b(?:normativa|temporada|periodes habils)\b", text) and not CODE.search(question):
        return {"mode": "normativa"}
    args = {}
    if point := question_point(question):
        args["punt"] = point
    if code := CODE.search(question):
        args["codi"] = code[0]
    if re.search(r"\brefugis?\b", text):
        args["tipus"] = "refugi"
    elif re.search(r"\b(?:lliure sense mort|libre sin muerte)\b", text):
        args["tipus"] = "lliure_sense_mort"
    elif re.search(r"\b(?:pesca controlada|zpc)\b", text):
        args["tipus"] = "controlada"
    if not args.get("punt") and not args.get("codi"):
        if place := re.search(r"\b(?:pesca(?:\s+continental)?|pescar|controlada|mort)\s+(?:a|en)\s+(.+?)[?!.]*$",
                              question, re.I):
            args["q"] = place[1]
    if args or re.search(r"\b(?:pesca continental|zones de pesca|trams de pesca)\b", text):
        return args or {"mode": "zones"}
    return None
