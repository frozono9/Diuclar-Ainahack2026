"""Read ICAEN's public registers and municipal energy statistics."""
import json
import re
from datetime import datetime, timezone
from functools import lru_cache
from time import time

from .discovery import MADRID, _download, _municipalities
from .sports import named_options
from .text import fold, words

OPEN = "https://analisi.transparenciacatalunya.cat/"
CHARGING = "https://xarxarecarrega.icaen.gencat.cat/ICAEN/"
CHARGING_FEED = "https://xarxarecarrega.icaen.gencat.cat/ows/wfs"
CERT_VIEWER = "https://certificacioenergetica.gencat.cat/icaen-visor/AppJava/services/certificats/show"
DATASETS = {
    "certificats": ("j6ii-t3w2", "codi_poblacio", "data_entrada desc,num_cas", (
        "num_cas", "adre_a", "numero", "codi_postal", "poblacio", "comarca", "data_entrada", "any_construccio",
        "zona_climatica", "us_edifici", "qualificaci_de_consum_d", "energia_prim_ria_no_renovable",
        "qualificacio_d_emissions", "emissions_de_co2", "consum_d_energia_final", "tipus_tramit")),
    "recarrega": ("tb2m-m33b", "codimun", "kw desc,id", (
        "id", "designaci_descriptiva", "municipi", "adre_a", "promotor_gestor", "acces", "tipus_velocitat",
        "tipus_connexi", "kw", "ac_dc", "latitud", "longitud", "nplaces_estaci", "tipus_vehicle")),
    "electricitat": ("8idm-becu", "cdmun", "any desc,municipi,codi_sector", (
        "any", "municipi", "comarca", "codi_sector", "descripcio_sector", "consum_kwh", "observacions")),
    "gas": ("qvqg-zag8", "cdmun", "any desc,municipi,sector", (
        "any", "municipi", "comarca", "sector", "consum_kwh_pcs", "observacions")),
    "autoconsum": ("2b4s-skfm", "codi_ine_municipi", "data_d_inscripci desc,n_mero_rac", (
        "n_mero_rac", "municipi", "comarca", "secci_registre", "subsecci_registre", "data_d_inscripci",
        "data_de_posada_en_servei", "pot_ncia", "tecnologia")),
}
SOURCES = {mode: OPEN + "d/" + data[0] for mode, data in DATASETS.items()}
SOURCES["recarrega_directe"] = CHARGING
TEXT_FILTERS = {"certificats": ("adre_a",), "recarrega": ("designaci_descriptiva", "adre_a", "promotor_gestor"),
                "electricitat": ("descripcio_sector",), "gas": ("sector",), "autoconsum": ("tecnologia",)}
CONNECTORS = {"ccs": "ccs", "chademo": "chademo", "tipus 2": "mennekes", "tipo 2": "mennekes",
              "mennekes": "mennekes", "schuko": "schuko", "tesla": "tesla"}
LIVE_CONNECTORS = {"ccs": "CCS", "cha": "CHAdeMO", "mnk1": "Mennekes 1", "mnk2": "Mennekes 2"}
LIVE_STATUS = {"0": "lliure", "1": "error", "2": "ocupat"}
MAX_STATUS_AGE_MIN = 20


def _literal(value):
    return "'" + value.replace("'", "''") + "'"


def _contains(field, text):
    return f"contains(lower({field}),{_literal(text.lower())})"


@lru_cache(maxsize=2)
def _charging_features(interval):
    _, mime, body = _download(CHARGING_FEED, max_bytes=4_000_000, timeout=15, params={
        "service": "WFS", "request": "GetFeature", "version": "1.1.0", "typeName": "icaen:estat_punt_recarrega_visor",
        "srsName": "EPSG:4326", "outputFormat": "application/json",
    })
    if "json" not in mime:
        raise ValueError("La capa de recàrrega no ha retornat GeoJSON.")
    payload = json.loads(body)
    features = payload["features"]
    if payload.get("type") != "FeatureCollection" or len(features) != payload.get("totalFeatures"):
        raise ValueError("La capa de recàrrega és incompleta.")
    return features


def _live_charging(base, now, municipality, query, code, minimum_kw, connector, available_only, offset, limit):
    rows = []
    needle = CONNECTORS.get(fold(connector), fold(connector)) if connector else None
    town = words(municipality) if municipality else None
    query_words = set(words(query)) if query else set()
    for feature in _charging_features(int(time()) // 20):
        props = feature["properties"]
        city = props.get("ciutat") or ""
        if town and words(city.split(",", 1)[0]) != town:
            continue
        if code and code != props["id"]:
            continue
        if query_words and not query_words <= set(words(" ".join(props.get(key) or "" for key in ("nom", "carrer", "ciutat")))):
            continue
        raw_time = props.get("data")
        try:
            at = datetime.fromisoformat(raw_time) if raw_time and props.get("tipus") == "dynamic" else None
        except ValueError:
            at = None
        age = (now - at).total_seconds() / 60 if at and at.tzinfo else None
        fresh = age is not None and 0 <= age <= MAX_STATUS_AGE_MIN
        plugs = []
        for suffix, label in LIVE_CONNECTORS.items():
            raw = props.get("estat" + suffix)
            if raw in ("-", "", None) or needle and needle not in fold(label):
                continue
            power = props.get("potencia" + suffix)
            try:
                kw = float(power) if power not in (None, "", "-") else None
            except ValueError:
                kw = None
            if minimum_kw is not None and (kw is None or kw < minimum_kw):
                continue
            status = LIVE_STATUS.get(raw, "desconegut") if fresh else "no_verificada"
            if not available_only or status == "lliure":
                plugs.append({"connector": label, "kw_font": kw, "estat": status})
        if (props.get("shucko") not in (None, "", "0", "-") and (not needle or needle == "schuko")
                and not available_only and minimum_kw is None):
            plugs.append({"connector": "Schuko", "kw_font": None, "estat": "no_verificada"})
        if not plugs and (available_only or minimum_kw is not None or connector):
            continue
        coords = (feature.get("geometry") or {}).get("coordinates")
        rows.append({"id": props["id"], "nom": props.get("nom"), "municipi_font": city,
                     "adreca_font": props.get("carrer"), "acces_font": props.get("tipus_acces"), "coordenades": coords,
                     "actualitzada_utc": at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if age is not None else None,
                     "antiguitat_min": round(age, 2) if age is not None else None,
                     "estat_font": "recent" if fresh else "sense_lectura_recent", "connectors": plugs})
    rows.sort(key=lambda row: (row["estat_font"] != "recent", row["antiguitat_min"] or 0, row["id"]))
    end = offset + limit
    page = rows[offset:end]
    return {**base, "font_dades": CHARGING_FEED, "visor": CHARGING, "llindar_min": MAX_STATUS_AGE_MIN,
            "total": len(rows), "estat": "resultats_publicats" if page else "sense_registres_publicats",
            "resultats": page, "seguent": end if end < len(rows) else None}


def lookup(mode, municipality, query, code, year, minimum_kw, connector, grade, available_only, offset, limit):
    now = datetime.now(MADRID)
    base = {"mode": mode, "font": SOURCES[mode], "consultada": now.isoformat()}
    if mode == "recarrega_directe":
        return _live_charging(base, now, municipality, query, code, minimum_kw, connector, available_only, offset, limit)
    dataset, town_field, order, fields = DATASETS[mode]
    conditions = []
    if municipality:
        names = named_options(municipality, _municipalities())
        if len(names) != 1:
            return {**base, "estat": "cal_municipi", "opcions": [name for name, _ in names], "resultats": []}
        name, municipal_code = names[0]
        base["municipi"] = name
        codes = {municipal_code, municipal_code[:5]}
        if mode == "recarrega":
            codes.update(code.lstrip("0") for code in tuple(codes))
        choices = ",".join(map(_literal, sorted(codes)))
        conditions.append(f"{town_field} in ({choices})")
    if code:
        field = {"certificats": "num_cas", "autoconsum": "n_mero_rac", "recarrega": "id"}[mode]
        conditions.append(f"upper({field})={_literal(code.upper())}")
    if query:
        conditions.append("(" + " or ".join(_contains(field, query) for field in TEXT_FILTERS[mode]) + ")")
    if year is not None:
        if mode in {"electricitat", "gas"}:
            conditions.append(f"any={year}")
        else:
            field = "data_entrada" if mode == "certificats" else "data_d_inscripci"
            conditions.append(f"date_extract_y({field})={year}")
    if minimum_kw is not None:
        conditions.append(f"kw >= {minimum_kw}")
    if connector:
        connector_name = CONNECTORS.get(fold(connector), connector)
        conditions.append(_contains("tipus_connexi", connector_name))
    if grade:
        conditions.append(f"qualificaci_de_consum_d={_literal(grade)}")
    if mode == "recarrega":
        base.update(visor=CHARGING, disponibilitat="no_inclosa_al_dataset")
    if mode == "certificats":
        base["cercador_etiquetes"] = CERT_VIEWER
    params = {"$select": ",".join(fields), "$order": order + ",:id", "$offset": offset, "$limit": limit + 1}
    if conditions:
        params["$where"] = " and ".join(conditions)
    _, mime, body = _download(OPEN + "resource/" + dataset + ".json", params=params, timeout=16)
    rows = json.loads(body) if "json" in mime else None
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Format inesperat del conjunt de dades de l’ICAEN.")
    return {**base, "estat": "resultats_publicats" if rows else "sense_registres_publicats", "resultats": rows[:limit],
            "seguent": offset + limit if len(rows) > limit else None}


def chat_args(question):
    text = fold(question)
    if re.search(r"\b(?:instal·?lar|instalar|donar d alta|inscriure|registrar|esmenar|rectificar|exempcio|sol[·.]?licitar|solicitar|tramitar|ajuts?|subvencions?|subvenciones?)\b", text):
        return None
    if re.search(r"\b(?:certificats?|certificados?|certificacio|certificacion|etiqueta)\b.*\benergetic(?:a|o)?s?\b", text):
        mode = "certificats"
    elif re.search(r"\b(?:punts?|puntos?|estacions?|estaciones?|carregadors?|cargadores?)\b.*\b(?:recarrega|recarga|electric[ao]s?)\b", text):
        mode = "recarrega_directe" if re.search(r"\b(?:ara|disponibles?|temps real|tiempo real|lliures?|libres?)\b", text) else "recarrega"
    elif re.search(r"\bautoconsum(?:o)?\b", text):
        mode = "autoconsum"
    elif re.search(r"\bconsum(?:o)?\b.*\b(?:electricitat|electric[oa]|electricidad|gas natural)\b", text):
        mode = "gas" if "gas natural" in text else "electricitat"
    else:
        return None
    args = {"mode": mode}
    if mode in {"certificats", "gas", "electricitat", "autoconsum"} and (year := re.search(r"\b(?:19\d{2}|20\d{2})\b", text)):
        args["any"] = int(year[0])
    if mode == "certificats" and (code := re.search(r"\b[A-Z0-9]{9}\b", question)):
        if any(c.isdigit() for c in code[0]) and any(c.isalpha() for c in code[0]):
            args["codi"] = code[0]
    if mode in {"recarrega", "recarrega_directe"}:
        if power := re.search(r"\b(\d+)\s*kw\b", text):
            if int(power[1]) <= 2000:
                args["potencia_minima_kw"] = float(power[1])
        if connector := re.search(r"\b(?:ccs|chademo|mennekes|schuko|tesla|tipus 2|tipo 2)\b", text):
            args["connector"] = connector[0]
    if mode == "recarrega_directe" and re.search(r"\b(?:disponibles?|lliures?|libres?)\b", text):
        args["nomes_lliures"] = True
    if "codi" not in args:
        places = list(re.finditer(r"\b(?:a|en|al)\s+", question, re.I))
        if places:
            place = question[places[-1].end():].strip(" ?!.")
            place = re.split(r"\s+(?:l’any|l'any|el|en|amb|con|de)\s+(?=\d|ccs|chademo)", place, maxsplit=1, flags=re.I)[0]
            if place and fold(place) not in {"catalunya", "cataluna"}:
                args["municipi"] = place
    return args
