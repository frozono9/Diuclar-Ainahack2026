"""Read XVPCA observations and the timestamped Catalan air-quality index."""
import json
import re
from datetime import datetime

import httpx

from .discovery import MADRID, _download, _municipalities
from .sports import named_options, rows
from .text import fold, words

VIEWER = ("https://mediambient.gencat.cat/ca/05_ambits_dactuacio/atmosfera/qualitat_de_laire/"
          "vols-saber-que-respires")
FORECAST = VIEWER + "/pronostic/"
INDEX = "https://mediambient.gencat.cat/shared/json/quaire/estatICQA_.json"
PROVISIONAL = "https://mediambient.gencat.cat/shared/json/quaire/estat.json"
DATA = "https://analisi.transparenciacatalunya.cat/resource/"
AUTO = DATA + "tasf-thgu.json"
MANUAL = DATA + "qg74-87s9.json"
INTENT = re.compile(r"\b(?:qualitat (?:de )?(?:l )?aire|calidad (?:del )?aire|air quality|icqa|xvpca|"
                    r"contaminacio atmosferica|contaminacion atmosferica)\b")
POLLUTANT = re.compile(r"\b(?:pm\s*2[.,]5|pm\s*10|pm\s*1|no2|nox|o3|so2|h2s|c6h6|co|bap)\b")


def route_air(question):
    text = " ".join(words(question))
    if not INTENT.search(text):
        return None
    if re.search(r"\b(?:pronostic|pronostico|previsio|prevision|forecast|dema|manana|tomorrow)\b", text):
        return FORECAST
    return VIEWER


def _index(town, station, pollutant, offset, limit):
    source, _, body = _download(INDEX)
    payload = json.loads(body)
    stamp = datetime.strptime(payload["fecha"], "%Y%m%d%H%M").replace(tzinfo=MADRID)
    base = {"estat": "index_publicat", "font": source, "data_feed": stamp.isoformat(),
            "visor": VIEWER, "files": [], "seguent": None, "provisional": True}
    age = (datetime.now(MADRID) - stamp).total_seconds()
    if not -300 <= age <= 3 * 3600:
        return {**base, "estat": "index_desactualitzat"}
    matches = []
    for feature in payload["features"]:
        props = feature["properties"]
        if town and fold(props["localitat"]) != fold(town):
            continue
        if station and fold(station) not in {fold(props["nom"]), fold(feature["id"])}:
            continue
        try:
            observed = datetime.strptime(props["dataActualitzacio"], "%d/%m/%Y %H:%M").replace(tzinfo=MADRID)
        except (KeyError, ValueError, TypeError):
            continue
        if not -300 <= datetime.now(MADRID).timestamp() - observed.timestamp() <= 3 * 3600:
            continue
        values = [{"contaminant": p["abbr"], "valor": p["valor"], "unitats": p["um"],
                   "qualitat": p.get("qualitat2021")}
                  for p in props["contaminants"]
                  if p.get("valor") not in (None, "", "-") and (not pollutant or p["abbr"].upper() == pollutant)]
        matches.append({"estacio": props["nom"], "codi": feature["id"], "municipi": props["localitat"],
                        "observada": observed.isoformat(), "qualitat": props.get("qualitat2021"),
                        "contaminants": values})
    end = offset + limit
    return {**base, "estat": "index_publicat" if matches else "sense_estacio", "files": matches[offset:end],
            "seguent": end if len(matches) > end else None}


def _provisional(town, station, pollutant, offset, limit):
    source, _, body = _download(PROVISIONAL)
    payload = json.loads(body)
    day = datetime.strptime(payload["fecha"], "%Y%m%d%H%M").date()
    now = datetime.now(MADRID).timestamp()
    results = []
    for feature in payload["features"]:
        props = feature["properties"]
        if town and fold(props["localitat"]) != fold(town):
            continue
        if station and fold(station) not in {fold(props["nom"]), fold(feature["id"])}:
            continue
        for item in props["contaminants"]:
            if pollutant and item["abbr"].upper() != pollutant:
                continue
            for reading in reversed(item.get("dadesHoraries", [])):
                if reading.get("valor") in (None, "", "-"):
                    continue
                observed = datetime.combine(day, datetime.strptime(reading["hora"], "%H").time(), MADRID)
                if not -300 <= now - observed.timestamp() <= 3 * 3600:
                    continue
                results.append({"estacio": props["nom"], "codi": feature["id"], "municipi": props["localitat"],
                                "contaminant": item["abbr"], "valor": reading["valor"], "observada": observed.isoformat(),
                                "unitats": item.get("unitatMida"), "qualitat_contaminant": reading.get("qualitat2021")})
                break
    end = offset + limit
    return {"estat": "mesures_provisionals" if results else "sense_mesures_recents", "font": source,
            "data_observacio": day.isoformat(), "files": results[offset:end],
            "seguent": end if len(results) > end else None}


def _observations(mode, town_code, pollutant, station, day, offset, limit):
    is_auto = mode == "automatica"
    source = AUTO if is_auto else MANUAL
    filters = {}
    if town_code:
        filters["codi_ine"] = town_code[:5]
    if pollutant:
        filters["contaminant" if is_auto else "nom_contaminant"] = pollutant
    if station:
        filters["codi_eoi" if re.fullmatch(r"\d{8}", station) else "nom_estacio"] = station
    base = {"font": source, "visor": VIEWER, "files": [], "seguent": None}
    specific_day = day is not None
    if not day:
        sort = "data DESC" if is_auto else "ano DESC,mes DESC"
        _, latest = rows(source, **filters, **{"$order": sort, "$limit": 1,
                            "$select": "data" if is_auto else "ano,mes"})
        if not latest:
            return {**base, "estat": "sense_mesures"}
        if is_auto:
            day = datetime.fromisoformat(latest[0]["data"]).date()
        else:
            day = datetime(int(latest[0]["ano"]), int(latest[0]["mes"]), 1).date()
    if is_auto:
        filters["data"] = day.isoformat() + "T00:00:00.000"
    else:
        filters.update(ano=day.year, mes=day.month)
    url, data = rows(source, **filters, **{"$order": "codi_eoi,magnitud,:id", "$offset": offset, "$limit": limit + 1})
    if is_auto:
        keys = [f"h{i:02}" for i in range(1, 25)]
    elif specific_day:
        keys = [f"d{day.day:02}"]
    else:
        keys = [f"d{i:02}" for i in range(1, 32)]
    published = []
    for row in data[:limit]:
        values = {k: row[k] for k in keys if k in row}
        published.append({"estacio": row["nom_estacio"], "codi": row["codi_eoi"],
                          "municipi": row["municipi" if is_auto else "nom_municipi"],
                          "contaminant": row["contaminant" if is_auto else "nom_contaminant"],
                          "unitats": row["unitats"], "valors": values})
    return {**base, "estat": "mesures_publicades" if any(p["valors"] for p in published) else "sense_mesures",
            "data_observacio": day.isoformat() if is_auto or specific_day else day.isoformat()[:7],
            "serie": "horaria" if is_auto else "diaria", "url_consulta": url, "files": published,
            "seguent": offset + limit if len(data) > limit else None}


def air(mode, place, station, contaminant, day, offset, limit):
    town, code = None, None
    if place:
        municipalities = _municipalities()
        exact = municipalities.get(" ".join(words(place)))
        choices = sorted(exact) if exact else named_options(place, municipalities)
        if not exact and len(choices) > 1 and not re.search(r"\bLes\b", place):
            choices = [(name, ine) for name, ine in choices if fold(name) != "les"]
        if len(choices) != 1:
            return {"estat": "cal_municipi", "opcions": [name for name, _ in choices], "files": [], "visor": VIEWER}
        town, code = choices[0]
    if not (town or station):
        return {"estat": "cal_municipi", "opcions": [], "files": [], "visor": VIEWER}
    pollutant = contaminant.upper().replace(",", ".").replace(" ", "") if contaminant else None
    if mode == "index":
        try:
            result = _index(town, station, pollutant, offset, limit)
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            result = {"estat": "index_no_disponible", "font": INDEX, "visor": VIEWER, "files": []}
        if result["estat"] != "index_publicat":
            try:
                result["lectures_provisionals"] = _provisional(town, station, pollutant, offset, limit)
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                result["lectures_provisionals"] = {"estat": "font_no_disponible", "font": PROVISIONAL}
        if result["estat"] != "index_publicat" and result["lectures_provisionals"]["estat"] != "mesures_provisionals":
            try:
                result["arxiu_automatic"] = _observations("automatica", code, pollutant, station, None, offset, limit)
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                result["arxiu_automatic"] = {"estat": "font_no_disponible", "font": AUTO}
    else:
        result = _observations(mode, code, pollutant, station, day, offset, limit)
    return {**result, "municipi": town, "mode": mode}
