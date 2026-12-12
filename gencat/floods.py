"""Public flood cartography, INUNCAT points and ACA river observations."""
import json
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from functools import lru_cache
from time import time
from xml.etree.ElementTree import ParseError

import httpx

from .discovery import MADRID, _download
from .territori import geography
from .text import words
from .wfs import question_point

GUIDE = "https://aca.gencat.cat/ca/laigua/proteccio-i-conservacio/gestio-de-la-inundabilitat/"
INUNCAT = ("https://interior.gencat.cat/ca/arees_dactuacio/proteccio_civil/plans-proteccio-civil/"
           "plans-especials/inuncat/index.html")
PCIVIL = "https://pcivil.icgc.cat/pcivil/v2/index.html"
PCIVIL_WFS = "https://pcivil.icgc.cat/ogc/geoservei"
WMS = "https://servicios.idee.es/wms-inspire/riesgos-naturales/inundaciones"
ACA = "https://aca.gencat.cat/ca/laigua/consulta-de-dades/dades-obertes/dades-obertes-temps-real/"
VIEWER = "https://aplicacions.aca.gencat.cat/sdim2/visor/"
API = "https://aplicacions.aca.gencat.cat/sdim2/apirest/"
HISTORY = "https://analisi.transparenciacatalunya.cat/d/3yr3-vq6y"
HISTORY_API = "https://analisi.transparenciacatalunya.cat/resource/3yr3-vq6y.json"
SOURCES = {"pap": PCIVIL, "cartografia": GUIDE, "periodes_retorn": GUIDE, "estacions": ACA,
           "observacions": ACA, "historial": HISTORY}
ACA_LAYERS = {"flux_preferent": "AIGUA_ZFP", "domini_hidraulic": "AIGUA_DPH",
              "zona_geomorfologica": "AIGUA_LIGEO_ZIG", "trams_arpsi": "AIGUA_TRAMS_ARPSI",
              "inundacions_historiques": "AIGUA_INUNDACIONS_HISTORIQUES"}
PERIODS = {"fluvial_t10": "NZ.Flood.FluvialT10", "fluvial_t100": "NZ.Flood.FluvialT100",
           "fluvial_t500": "NZ.Flood.FluvialT500", "marina_t100": "NZ.Flood.MarinaT100",
           "marina_t500": "NZ.Flood.MarinaT500"}
VARIABLES = {"cabal": "Cabal riu", "nivell": "Nivell riu"}
PHONE = re.compile(r"(?<!\d)\d{3}[ .-]?\d{3}[ .-]?\d{3}(?!\d)")


def _json(url, params=None, max_bytes=2_000_000):
    _, mime, data = _download(url, params=params, max_bytes=max_bytes, timeout=14)
    if "json" not in mime:
        raise ValueError("Format JSON inesperat.")
    return json.loads(data)


def _normal(value):
    return " ".join(words(value or ""))


def _matches(query, *values):
    return set(words(query or "")) <= set(words(" ".join(str(v) for v in values if v)))


def _page(base, rows, offset, limit):
    end = offset + limit
    page = rows[offset:end]
    return {**base, "total": len(rows), "resultats": page,
            "estat": "resultats_publicats" if page else "sense_registres_publicats",
            "seguent": end if end < len(rows) else None}


@lru_cache(maxsize=8)
def _pap_features(hour, bbox):
    options = {"map": "/opt/idec/dades/pcivil/risc_inundacions.map", "service": "WFS", "version": "2.0.0",
               "request": "GetFeature", "typeNames": "ms:Punts_actuacio_prioritaria",
               "outputFormat": "application/json; subtype=geojson", "srsName": "EPSG:4326",
               "count": 4000, "propertyName": "ID,CODI,NOM,INDRET,DESCRIPCIO,MUNICIPI,VALIDAT,DATA_MODIF"}
    if bbox:
        options["bbox"] = ",".join(map(str, (*bbox, "CRS:84")))
    rows, seen = [], set()
    for offset in range(0, 16_000, 4000):
        data = _json(PCIVIL_WFS, {**options, "startIndex": offset}, max_bytes=8_000_000)
        if data.get("crs", {}).get("properties", {}).get("name", "").rsplit(":", 1)[-1] != "CRS84":
            raise ValueError("CRS de la font PAP inesperat.")
        features = data["features"]
        for entry in features:
            props = entry["properties"]
            coords = entry["geometry"]["coordinates"]
            oid = props["ID"]
            if oid in seen or len(coords) != 2 or not (-180 <= coords[0] <= 180 and -90 <= coords[1] <= 90):
                raise ValueError("Ordre o geometria inesperats a la capa PAP.")
            seen.add(oid)
            rows.append({"id": oid, "codi": props.get("CODI"), "nom": PHONE.sub("", props.get("NOM") or ""),
                         "municipi": props.get("MUNICIPI"), "indret": PHONE.sub("", props.get("INDRET") or ""),
                         "descripcio": PHONE.sub("", props.get("DESCRIPCIO") or ""),
                         "validacio_font": props.get("VALIDAT"), "data_modificacio_font": props.get("DATA_MODIF"),
                         "punt_wgs84": [coords[1], coords[0]]})
        if len(features) < 4000:
            return rows
    raise ValueError("La capa PAP supera el límit de lectura.")


def _pap(base, query, municipality, bbox, offset, limit):
    entries = _pap_features(int(time()) // 3600, tuple(bbox) if bbox else None)
    rows = [dict(row) for row in entries if (not municipality or _normal(row["municipi"]) == _normal(municipality))
            and (not query or _matches(query, row["nom"], row["codi"], row["indret"], row["municipi"], row["descripcio"]))]
    rows.sort(key=lambda row: (row["municipi"] or "", row["id"]))
    return _page({**base, "abast": "inventari_de_punts_inuncat", "capa_font": PCIVIL_WFS}, rows, offset, limit)


def _cartography(base, point, bbox, layer, offset, limit):
    if not (point or bbox):
        return {**base, "estat": "cal_punt_o_area", "capes": {}}
    layers = {layer: ACA_LAYERS[layer]} if layer else ACA_LAYERS

    def read(item):
        kind, name = item
        try:
            data = geography("elements", "AIGUA", name, None, bbox, point, False, offset, limit)
        except (httpx.HTTPError, KeyError, ValueError, TypeError, ParseError):
            data = {"capa": name, "estat": "font_no_disponible", "resultats": []}
        return kind, data

    with ThreadPoolExecutor(max_workers=len(layers)) as pool:
        results = dict(pool.map(read, layers.items()))
    success = sum(item["estat"] in {"resultats_publicats", "sense_resultats"} for item in results.values())
    status = "resultat_cartografic" if success == len(results) else "resultat_parcial" if success else "font_no_disponible"
    return {**base, "estat": status, "abast": "cartografia_publicada_aca", "punt_wgs84": point,
            "bbox_wgs84": bbox, "capes": results}


def _periods(base, point, layer):
    if not point:
        return {**base, "estat": "cal_punt_o_area", "capes": {}}
    lat, lon = point
    layers = {layer: PERIODS[layer]} if layer else PERIODS

    def read(item):
        key, name = item
        params = {"SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetFeatureInfo",
                  "LAYERS": name, "QUERY_LAYERS": name, "CRS": "CRS:84",
                  "BBOX": f"{lon - .001},{lat - .001},{lon + .001},{lat + .001}",
                  "WIDTH": 101, "HEIGHT": 101, "I": 50, "J": 50, "FORMAT": "image/png",
                  "INFO_FORMAT": "text/plain", "FEATURE_COUNT": 1}
        try:
            url, mime, raw = _download(WMS, params=params, timeout=14, max_bytes=70_000)
            if "text/plain" not in mime:
                raise ValueError("Format GetFeatureInfo inesperat.")
            body = raw.decode("utf-8").strip()
            match = re.search(r"^GRAY_INDEX\s*=\s*([-+0-9.eE]+)\s*$", body, re.M)
            if match and math.isfinite(value := float(match[1])):
                status = "codi_raster_no_interpretat" if value < 0 or value == 999 else "valor_raster_publicat"
                return key, {"estat": status, "valor_font": value, "capa": name, "url_consulta": url}
            if body.lower().rstrip(".") in {"", "no results were found", "no features were found", "search returned no results"}:
                return key, {"estat": "sense_valor_raster", "capa": name, "url_consulta": url}
            raise ValueError("Resposta GetFeatureInfo desconeguda.")
        except (httpx.HTTPError, ValueError):
            return key, {"estat": "font_no_disponible", "capa": name, "url_consulta": WMS}

    with ThreadPoolExecutor(max_workers=len(layers)) as pool:
        results = dict(pool.map(read, layers.items()))
    successful = sum(row["estat"] != "font_no_disponible" for row in results.values())
    return {**base, "estat": "resultat_cartografic" if successful == len(results) else
            "resultat_parcial" if successful else "font_no_disponible", "punt_wgs84": point,
            "abast": "mostra_raster_publicada", "capes": results}


@lru_cache(maxsize=4)
def _stations(hour):
    content = _json(API + "catalog", {"componentType": "aforament"})
    entries = {}
    for provider in content["providers"]:
        if provider["provider"] != "AFORAMENT-EST":
            continue
        for sensor in provider["sensors"]:
            if not sensor.get("publicAccess") or not sensor.get("componentPublicAccess"):
                continue
            code = sensor["component"]
            meta = sensor.get("componentAdditionalInfo") or {}
            row = entries.setdefault(code, {"codi": code, "nom": sensor["componentDesc"],
                      "municipi": meta.get("Terme municipal"), "riu": meta.get("Riu"),
                      "conca": meta.get("Conca"), "subconca": meta.get("Subconca"),
                      "districte_font": meta.get("Districte fluvial"), "estat_font": meta.get("Estat"), "sensors": []})
            row["sensors"].append({"codi": sensor["sensor"], "variable": sensor.get("description"),
                                   "unitat": sensor.get("unit"), "estat_font": sensor.get("state")})
    if not entries:
        raise ValueError("No s'han publicat estacions d'aforament.")
    return list(entries.values())


def _readings(base, query, municipality, station, variable, offset, limit, now):
    entries = _stations(int(time()) // 3600)
    rows = [row for row in entries if (not station or station.upper() == row["codi"])
            and (not municipality or _normal(row["municipi"]) == _normal(municipality))
            and (not query or _matches(query, row["nom"], row["riu"], row["conca"], row["municipi"]))]
    rows.sort(key=lambda row: (row["nom"], row["codi"]))
    content = _page({**base, "url_consulta": VIEWER}, rows, offset, limit)
    if base["mode"] == "estacions" or not content["resultats"]:
        return content
    feed = _json(API + "data/AFORAMENT-EST")
    published = {row["sensor"]: row.get("observations") or [] for row in feed["sensors"]}
    joined = []
    for station_row in content["resultats"]:
        readings = []
        for sensor in station_row["sensors"]:
            if variable and sensor["variable"] != VARIABLES[variable]:
                continue
            values = published.get(sensor["codi"], [])
            latest = max((value for value in values if type(value.get("time")) is int),
                         key=lambda value: value["time"], default=None)
            if latest is None:
                readings.append({**sensor, "estat_mesura": "sense_mesura_publicada"})
                continue
            sample = datetime.fromtimestamp(latest["time"] / 1000, timezone.utc)
            readings.append({**sensor, "estat_mesura": "mostra_publicada", "valor_font": latest.get("value"),
                             "instant_epoch_utc": sample.isoformat(), "data_text_font": latest.get("timestamp"),
                             "edat_epoch_segons": int((now - sample).total_seconds())})
        joined.append({**station_row, "sensors": readings})
    return {**content, "resultats": joined, "abast": "darrera_mostra_del_sensor"}


def _historical(base, query, station, variable, first_day, last_day, offset, limit):
    bounds = []
    params = {"$limit": limit + 1, "$offset": offset, "$order": "dia desc,hora desc,:id"}
    if first_day:
        bounds.append(f"dia >= '{first_day.isoformat()}T00:00:00'")
    if last_day:
        bounds.append(f"dia < '{(last_day + timedelta(days=1)).isoformat()}T00:00:00'")
    if bounds:
        params["$where"] = " AND ".join(bounds)
    if query:
        params["$q"] = query
    if station:
        params["codi_estacio"] = station.upper()
    if variable:
        params["tipus_variable"] = VARIABLES[variable]
    rows = _json(HISTORY_API, params)
    if not isinstance(rows, list):
        raise ValueError("L'historial ha retornat un format inesperat.")
    return {**base, "abast": "registre_historic_aca", "resultats": rows[:limit],
            "estat": "resultats_publicats" if rows else "sense_registres_publicats",
            "seguent": offset + limit if len(rows) > limit else None}


def lookup(mode, query, municipality, station, variable, first_day, last_day, point, bbox, layer, offset, limit):
    now = datetime.now(MADRID)
    base = {"mode": mode, "font": SOURCES[mode], "consultada": now.isoformat()}
    if mode == "pap":
        return _pap(base, query, municipality, bbox, offset, limit)
    if mode == "cartografia":
        return _cartography(base, point, bbox, layer, offset, limit)
    if mode == "periodes_retorn":
        return _periods(base, point, layer)
    if mode == "historial":
        return _historical(base, query, station, variable, first_day, last_day, offset, limit)
    return _readings(base, query, municipality, station, variable, offset, limit, now)


def chat_args(question):
    slug = _normal(question)
    if re.search(r"\b(?:pap|punts d actuacio prioritaria|puntos de actuacion prioritaria)\b", slug):
        mode = "pap"
    elif re.search(r"\b(?:zona(?:s|es)? inundable(?:s)?|inundabilitat|inundabilidad|flux preferent|flood zone)\b", slug):
        mode = "periodes_retorn" if re.search(r"\b(?:periode de retorn|periodo de retorno|t10|t100|t500)\b", slug) else "cartografia"
    elif re.search(r"\b(?:cabal(?:s)?|caudal(?:es)?|aforaments?|nivell del riu|nivel del rio|river flow)\b", slug) and not re.search(
            r"\b(?:tramits?|autoritzacio|concessio|concesion|sollicitar|cabals? de manteniment|cabals? ecologics?)\b", slug):
        mode = "historial" if re.search(r"\b(?:historic|historial|historico)\b", slug) else "observacions"
    else:
        return None
    args = {"mode": mode}
    if mode in {"cartografia", "periodes_retorn"}:
        if point := question_point(question):
            args["punt"] = point
        if "flux preferent" in slug:
            args["capa"] = "flux_preferent"
        if mode == "periodes_retorn" and (period := re.search(r"\bt(10|100|500)\b", slug)):
            args["capa"] = "fluvial_t" + period[1]
    elif mode != "historial" and (place := re.search(r"\b(?:a|en)\s+([^?!.]+)[?!.]*$", question, re.I)):
        args["municipi"] = place[1].strip()
    if mode in {"observacions", "historial"}:
        if re.search(r"\b(?:cabal(?:s)?|caudal(?:es)?|river flow)\b", slug):
            args["variable"] = "cabal"
        elif re.search(r"\b(?:nivell|nivel)\b", slug):
            args["variable"] = "nivell"
        needle = re.search(r"\b(?:del riu|del rio|riu|rio|cabal del|caudal del)\s+(.+?)"
                           r"(?:\s+(?:avui|ara|hoy|ahora|a\s+[^?!.]+))?[?!.]*$", question, re.I)
        if needle:
            args["q"] = needle[1].strip()
    return args
