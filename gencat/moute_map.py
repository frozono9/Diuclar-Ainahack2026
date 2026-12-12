"""Public Mou-te map catalogues, features and customer offices."""
import json
import re
from datetime import datetime
from functools import lru_cache

import httpx

from .discovery import MADRID, _download
from .text import fold, words
from .transport import PLANNER
from .wfs import CRS84, layer_catalogue, layer_fields

WFS = PLANNER + "geoserver3/moute/wfs"
OFFICE_FILES = {"ca": "oacs.geojson", "es": "oacs_ESP.geojson", "en": "oacs_ENG.geojson"}
OFFICE_SERVICES = PLANNER + "assets/jsons/serveis.json"
# These published views have no primary key. GeoServer requires an explicit sort for pagination.
VIEW_SORT = {
    **dict.fromkeys(("Metropolitans_Vista", "Metropolitans_Vista2", "TAD_Vista",
                     "Urbans_ROUTE_v", "Urbans_Vista"), "AGENCY,ROUTE,STOP_ORIGEN,STOP_DESTI"),
    "GEOSERVER_STOPS": "MOUTE_ID,PARADA_ID,GEOSERVER_CATEGORY,COORD_X,COORD_Y",
    "parades_ocupacio_vista": "ID,OWNER_ID,TYPE,SUBCATEGOR",
    "parades_ocupacio_vista_previ": "ID,OWNER_ID,TYPE,SUBCATEGOR",
}


def _get_wfs(request, **params):
    return _download(WFS, params={"service": "WFS", "version": "2.0.0", "request": request, **params},
                     max_bytes=2_000_000, timeout=9)


def _cache_hour():
    return datetime.now(MADRID).timestamp() // 3600


@lru_cache(maxsize=4)
def _catalogue(hour):
    source, _, raw = _get_wfs("GetCapabilities")
    return source, layer_catalogue(raw, "moute")


@lru_cache(maxsize=120)
def _fields(layer, hour):
    _, _, raw = _get_wfs("DescribeFeatureType", typeNames="moute:" + layer)
    return [name for name, kind in layer_fields(raw).items() if kind.startswith(("xsd:", "xs:"))]


def _search(text, *fields):
    return set(words(text)) <= set(words(" ".join(field for field in fields if field)))


def _page(source, rows, offset, limit, **metadata):
    return {"estat": "resultats_publicats" if rows else "sense_resultats", "url_consulta": source,
            "total": len(rows), "resultats": rows[offset:offset + limit],
            "seguent": offset + limit if offset + limit < len(rows) else None, **metadata}


def _offices(query, service, language, offset, limit):
    source, _, raw = _download(PLANNER + "assets/jsons/" + OFFICE_FILES[language])
    labels_source, _, label_raw = _download(OFFICE_SERVICES)
    labels = {row["id"]: row["descripcio_" + language] for row in json.loads(label_raw)["serveis"]}
    candidates = [key for key, label in labels.items() if service and
                  (fold(service) == fold(key) or _search(service, label))]
    rows = []
    for office in json.loads(raw)["features"]:
        p = office["properties"]
        if query and not _search(query, p.get("poblacio"), p.get("nom_operad"), p.get("direccio")):
            continue
        services = {key: label for key, label in labels.items() if p.get(key) == "tick.svg"}
        if service and not any(key in services for key in candidates):
            continue
        geometry = office["geometry"] or {}
        points = geometry.get("coordinates") or []
        if geometry.get("type") == "Point":
            points = [points]
        rows.append({"municipi": p.get("poblacio"), "operador": p.get("nom_operad"), "adreca": p.get("direccio"),
                     "telefon": p.get("tel"), "horari_font": p.get("horari"), "observacions": p.get("observacions"),
                     "obert_font": p.get("obert"), "cita_font": p.get("cita"), "url_operador": p.get("URL"),
                     "sector": p.get("sector"), "corona": p.get("corona"), "serveis": services,
                     "punts_wgs84": points})
    return _page(source, rows, offset, limit, font_serveis=labels_source, serveis_disponibles=labels)


def _features(layer, bbox, geometry, offset, limit):
    catalogue, layers = _catalogue(_cache_hour())
    if layer not in layers:
        return {"estat": "capa_no_publicada", "url_consulta": catalogue, "resultats": [], "capa": layer}
    params = {"typeNames": "moute:" + layer, "srsName": CRS84, "outputFormat": "application/json",
              "startIndex": offset, "count": limit}
    if bbox and layer == "rodalies":
        # The layer has measured lines. GeoServer rejects its BBOX filter but accepts this intersection.
        west, south, east, north = bbox
        ring = f"{west} {south},{east} {south},{east} {north},{west} {north},{west} {south}"
        params["CQL_FILTER"] = f"INTERSECTS(the_geom,SRID=4326;POLYGON (({ring})))"
    elif bbox:
        params["bbox"] = ",".join(map(str, (*bbox, CRS84)))
    if layer in VIEW_SORT:
        params["sortBy"] = VIEW_SORT[layer]
    if not geometry and (fields := _fields(layer, _cache_hour())):
        params["propertyName"] = ",".join(fields)
    try:
        source, _, raw = _get_wfs("GetFeature", **params)
    except httpx.HTTPStatusError as exc:
        return {"estat": "capa_no_disponible", "url_consulta": catalogue, "resultats": [],
                "capa": layer, "extensio_wgs84": bbox, "http_font": exc.response.status_code}
    payload = json.loads(raw)
    rows = [{"id": row["id"], "propietats": row.get("properties") or {},
             **({"geometria": row.get("geometry")} if geometry else {})} for row in payload["features"]]
    matched = payload.get("numberMatched")
    total = matched if type(matched) is int else None
    next_offset = offset + len(rows)
    return {"estat": "resultats_publicats" if rows else "sense_resultats", "url_consulta": source,
            "capa": layer, "total": total, "resultats": rows,
            "seguent": next_offset if len(rows) == limit and (total is None or next_offset < total) else None,
            "extensio_wgs84": bbox, "instant_resposta_font": payload.get("timeStamp")}


def _zbe(point):
    lat, lon = point
    source, _, raw = _get_wfs("GetFeature", typeNames="moute:zbe", outputFormat="application/json",
                              count=10, propertyName="TP_AMBIT",
                              CQL_FILTER=f"INTERSECTS(the_geom,SRID=4326;POINT ({lon} {lat}))")
    rows = [{"id": row["id"], "nom_font": row["properties"].get("TP_AMBIT")} for row in json.loads(raw)["features"]]
    return {"estat": "resultat_cartografic", "url_consulta": source, "punt_wgs84": point,
            "dins_capa_moute": bool(rows), "resultats": rows}


def map_lookup(mode, query, service, layer, bbox, point, geometry, language, offset, limit):
    if mode == "oficines":
        payload = _offices(query, service, language, offset, limit)
    elif mode == "capes":
        source, layers = _catalogue(_cache_hour())
        rows = sorted(layers.values(), key=lambda row: row["capa"].casefold())
        if query:
            rows = [row for row in rows if fold(query) in fold(" ".join(
                row[key] or "" for key in ("capa", "titol_font", "descripcio_font")
            ))]
        payload = _page(source, rows, offset, limit)
    elif mode == "elements":
        payload = _features(layer, bbox, geometry, offset, limit)
    else:
        payload = _zbe(point)
    return {"mode": mode, "font": PLANNER, **payload}


def map_args(question):
    text = fold(question)
    brand = re.search(r"\bmou[ -]te\b", text)
    if re.search(r"\b(?:oficines?|oficinas?|offices?)\b", text) and (
        brand or re.search(r"\b(?:t[ -]mobilitat|transport public|transporte publico|public transport)\b", text)
    ):
        place = re.search(r"\b(?:a|en|in)\s+(.+?)(?=\s+(?:amb|segons|using|de|del)\s+mou[ -]te\b|[?;]|$)",
                          question, re.I)
        return {"mode": "oficines", **({"q": place[1].strip()} if place else {})}
    if brand and re.search(r"\b(?:zbe|zona de baixes emissions|low.emission zone)\b", text):
        if coordinates := re.search(r"(?<![\d.])(4[0-4]\.\d+)\s*[,;]\s*(-?\d\.\d+)", question):
            point = [float(x) for x in coordinates.groups()]
            if -1 <= point[1] <= 4 and 40 <= point[0] <= 44:
                return {"mode": "zbe", "punt": point}
    if brand and re.search(r"\b(?:capes|capas|layers|mapa|map)\b", text):
        return {"mode": "capes"}
    return None
