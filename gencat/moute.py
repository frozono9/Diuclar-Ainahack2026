"""Public stops, departures and service information from Mou-te."""
import json
import re
import ssl
from base64 import b64encode
from datetime import date, datetime, timedelta
from functools import lru_cache
from hashlib import sha256
from urllib.parse import quote, urlencode, urljoin
from uuid import uuid4

import httpx
import truststore
from bs4 import BeautifulSoup
from pyproj import Transformer

from .discovery import MADRID, _download, _plain, official_url, public_query
from .text import fold, words
from .transport import PLANNER

API = PLANNER + "MouteAPI/rest/"
LANG = {"ca": "ca_ES", "es": "es_ES", "en": "en_GB"}
ALERT_GROUPS = {
    "incidenciesRodalies": "Rodalies", "incidenciesFGC": "FGC",
    "incidenciesTransMet": "TransMet", "incidenciesAvisos": "Avisos",
}
TRIP_OPTIONS = {
    "_": 1, "departureReturn": "S", "maxGrups": 4, "do": "cercarXML",
    "geometria": 1, "maxMinutsCotxe": 20, "modeWcr": "xml", "multiPeticio": "false",
    "parkandride": "off", "pas": "fast", "preferencia": "R", "preferencia_bici": "100;0;0",
    "tempPeu": 30, "transport_altres": "on", "transport_bici": "off", "transport_bus": "on",
    "transport_cotxe": "off", "transport_fgc": "on", "transport_metro": "on", "transport_renfe": "on",
    "transport_rodalies": "on", "transport_tram": "on", "usCotxeString": "NO", "usBiciString": "NO",
    "velocitat_bici": "NORMAL", "mode": "TRANSIT,WALK", "router": "OTP",
}
ACTIVE_OPTIONS = {
    **dict.fromkeys(("transport_bus", "transport_tram", "transport_altres", "transport_metro",
                     "transport_renfe", "transport_fgc", "transport_rodalies"), "off"),
    "transport_bici": "on", "tempPeu": 60,
}
MULTIMODAL_OPTIONS = {"mode": "MULTIMODAL", "velocitat_bici": "MULTIMODAL", "max_temp_bici": 30}
TRIP_MODES = {
    "transport_public": {},
    "a_peu": {**ACTIVE_OPTIONS, "mode": "WALK", "velocitat_bici": "FALSE"},
    "bicicleta": {**ACTIVE_OPTIONS, "mode": "BICYCLE"},
    "bicicleta_i_transport": MULTIMODAL_OPTIONS,
    "cotxe_i_transport": {**MULTIMODAL_OPTIONS, "parkandride": "on",
                          "usCotxeString": "ORIGEN", "transport_cotxe": "on"},
}
BIKE_PREFERENCES = {"amigable": "100;0;0", "rapida": "0;100;0"}
LEG_MODES = {"99": "a_peu", "100": "a_peu", "11": "bicicleta", "107": "bicicleta", "103": "cotxe", "104": "cotxe"}
REQUIRED_LEGS = {
    "transport_public": {"transport_public"}, "a_peu": {"a_peu"}, "bicicleta": {"bicicleta"},
    "bicicleta_i_transport": {"bicicleta", "transport_public"},
    "cotxe_i_transport": {"cotxe", "transport_public"},
}
SHARE_TABS = {"transport_public": 0, "a_peu": 2}


def moute_args(question):
    text = fold(question)
    planner = re.search(r"\b(?:mou[ -]te|bus interurba|autobus interurbano|transport public|transporte publico|public transport)\b", text)
    travel = next((mode for pattern, mode in (
        (r"\b(?:park.and.ride|cotxe i (?:tren|bus|transport public)|coche y (?:tren|bus|transporte publico))\b", "cotxe_i_transport"),
        (r"\b(?:bike.and.ride|(?:bicicleta|bici) (?:i|y) (?:tren|bus|transport public|transporte publico))\b", "bicicleta_i_transport"),
        (r"\b(?:en biciclet[ae]|en bici|amb bici(?:cleta)?|by bike|cycling)\b", "bicicleta"),
        (r"\b(?:a peu|a pie|on foot|walking)\b", "a_peu"),
    ) if re.search(pattern, text)), None)
    if re.search(r"\b(?:itinerari[os]?|ruta|com arribar|como llegar|how to get)\b", text):
        if not planner and not travel:
            return None
        timing = r"\b(?:avui|hoy|today|dem[aà]|ma[ñn]ana|tomorrow|\d{4}-\d{2}-\d{2})\b|\b(?:[01]?\d|2[0-3]):[0-5]\d\b"
        pair = re.search(
            r"\b(?:d['’]|des de\s+|de\s+|desde\s+|from\s+)(.+?)\s+(?:a|fins a|hasta|to)\s+(.+?)"
            r"(?=\s+(?:amb|en|con|by|using|a|on)\s+(?:mou[ -]te|transport|transporte|public transport|bus|tren|metro"
            r"|bici(?:cleta)?|bike|peu|pie|foot|cotxe|coche|park.and.ride|bike.and.ride)\b"
            r"|\s+(?:(?:a les|a las|at)\s+)?(?:" + timing + r")|[?;]|$)", question, re.I,
        )
        if not pair:
            return None
        args = {"mode": "itineraris", "origen": pair[1].strip(), "desti": pair[2].strip()}
        if travel:
            args["mobilitat"] = travel
        if day := re.search(r"\b\d{4}-\d{2}-\d{2}\b", text):
            try:
                args["dia"] = date.fromisoformat(day[0]).isoformat()
            except ValueError:
                return None
        elif re.search(r"\b(?:dema|manana|tomorrow)\b", text):
            args["dia"] = (datetime.now(MADRID).date() + timedelta(days=1)).isoformat()
        if hour := re.search(r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b", text):
            args["hora"] = hour[0].zfill(5)
            if re.search(r"\b(?:arribar (?:a les|abans de)|llegar (?:a las|antes de)|arrive (?:at|by|before))\b", text):
                args["criteri_hora"] = "arribada"
        return args
    if not planner:
        return None
    if destination := re.search(
        r"\b(?:enlla[cç]|link|enlace)\s+(?:de\s+mou[ -]te\s+)?(?:per arribar a|para llegar a|to)\s+(.+?)[?!]*$",
        question, re.I,
    ):
        return {"mode": "enllac_desti", "desti": destination[1].strip()}
    stop = re.search(r"\b\d{6,8}(?:-[a-zA-Z0-9]{1,8}){0,2}\b", question)
    if stop and re.search(r"\b(?:sortides?|salidas?|departures?|horaris?|horarios?)\b", text):
        return {"mode": "sortides", "parada": stop[0]}
    if stop and re.search(r"\b(?:linies?|lineas?|lines?)\b", text):
        return {"mode": "linies", "parada": stop[0]}
    if re.search(r"\b(?:incidencies?|incidencias?|reports?)\b.*\b(?:usuaris|passatgers|usuarios|viajeros|passengers)\b", text):
        return {"mode": "incidencies_usuaris"}
    if re.search(r"\b(?:incidencies?|incidencias?|avisos?|alerts?)\b", text):
        return {"mode": "avisos"}
    if re.search(r"\b(?:novetats|noticies|novedades|noticias|news)\b", text):
        return {"mode": "novetats"}
    place = re.search(r"\b(?:de|des de|a|en|near|in)\s+(.+?)(?:\s+(?:amb|segons|con|using)\s+mou[ -]te\b|[?;]|$)",
                      question, re.I)
    if re.search(r"\b(?:aparcaments?|aparcamiento|park.and.ride|parking)\b", text):
        live = re.search(r"\b(?:temps real|tiempo real|live|ocupacio|ocupacion|places lliures|plazas libres)\b", text)
        return {"mode": "aparcament_directe" if live else "aparcament",
                **({"q": place[1].strip()} if place else {})}
    if place and re.search(r"\b(?:parades?|paradas?|stops?|sortides?|salidas?|departures?|linies?|lineas?|lines?)\b", text):
        return {"mode": "parades", "q": place[1].strip()}
    return None


def _geocode(query, lang, *, places=False):
    source = API + "geocode"
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    with httpx.Client(verify=context, timeout=8) as client, client.stream(
        "POST", source, json={"options": {"language": lang, "mode": "all"},
                              "query": query.lower(), "zone": 1},
    ) as response:
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_bytes():
            if len(body) + len(chunk) > 1_000_000:
                raise ValueError("Resposta de parades massa gran.")
            body.extend(chunk)
    payload = json.loads(body)
    rows = []
    for record in payload["address"]:
        stop = record.get("INSTANCE") or record
        kind = stop.get("type")
        address = stop.get("address") or {}
        if kind != "STOP" and (not places or kind not in {"POI", "ADDRESS"} or address.get("streetNumber")):
            continue
        coordinates = stop["location"]
        if kind == "STOP":
            row = {"id": stop["id"], "nom": stop["stopPlaceName"], "municipi": address.get("city")}
        else:
            if not stop.get("description") or coordinates.get("crs") != "EPSG_4326":
                continue
            identity = f'{kind}:{stop.get("id")}:{coordinates["x"]}:{coordinates["y"]}:{stop["description"]}'
            row = {"id": "lloc-" + sha256(identity.encode()).hexdigest()[:12], "nom": stop["description"],
                   "municipi": address.get("city"), "tipus": "punt_interes" if kind == "POI" else "via_publica",
                   "tipus_punt": kind}
        if coordinates.get("crs") == "EPSG_4326":
            row.update(longitud=coordinates["x"], latitud=coordinates["y"])
        if stop.get("category"):
            row["tipus"] = stop["category"].get("name")
        rows.append(row)
    return source, rows


def _find_stops(query, lang):
    source, rows = _geocode(query, lang)
    terms = words(query)
    if rows or not 2 <= len(terms) <= 6:
        return source, rows
    # Mou-te can return a stop for “Sants” and miss the same stop for “Barcelona Sants”.
    _, candidates = _geocode(terms[-1], lang)
    return source, [row for row in candidates if set(terms) <= set(words(" ".join(
        str(row.get(key) or "") for key in ("nom", "municipi", "tipus")
    )))]


def _json(path, **params):
    source, _, raw = _download(API + path, params=params)
    return source, json.loads(raw) if raw else {}


def _line(row):
    notes = [_plain(note) for note in row.get("notes") or []]
    return {"id": row["idLinia"], "codi": row.get("nomLinia"), "nom": row.get("descripcioLinia"),
            "operador": (row.get("operador") or {}).get("nom"),
            "a_demanda": str(row.get("ondemand")).lower() in {"1", "true"}
            or any(re.search(r"\b(?:a la demanda|a demanda|reserva previa)\b", fold(note)) for note in notes),
            "notes": notes}


def _departures(payload):
    stop = payload["parada"]
    lines = {row["idLinia"]: _line(row) for row in stop["lineas"]["linia"]}
    now = datetime.now(MADRID).replace(tzinfo=None, second=0, microsecond=0)
    rows = []
    for departure in payload["sortides"]["sortida"]:
        when = datetime(*(int(departure[key]) for key in ("any", "mes", "dia", "hora", "minuts")))
        if when < now:
            continue
        line = lines.get(departure["liniaId"], {})
        realtime = str(departure.get("realtime")).lower()
        rows.append({"hora_local": when.isoformat(timespec="minutes"),
                     "tipus_hora": {"true": "temps_real", "false": "programada"}.get(realtime, "no_indicat"),
                     "linia_id": departure["liniaId"], "linia": line.get("codi"),
                     "operador": line.get("operador"), "desti": departure.get("direccio")})
    return stop["descripcio"], sorted(rows, key=lambda row: row["hora_local"])


def _notice(title, date, description):
    markup = BeautifulSoup(description or "", "html.parser")
    links = [urljoin(PLANNER, link["href"]) for link in markup.select("a[href]")]
    return {"titol": _plain(title), "data_font": date,
            "descripcio": markup.get_text(" ", strip=True),
            "enllacos_oficials": list(dict.fromkeys(link for link in links if official_url(link)))}


def _parking(row, language):
    return {"id_parada": row.get("stopId"), "nom": row["parkingName"],
            "tipus": (row.get("parkingTypeDescription") or {}).get(language),
            "longitud": float(str(row["xwgs84"]).replace(",", ".")),
            "latitud": float(str(row["ywgs84"]).replace(",", ".")),
            "places_cotxe": int(row["parkingCarPlaces"]) if str(row.get("parkingCarPlaces")).isdigit() else None,
            "places_bici": int(row["parkingBikePlaces"]) if str(row.get("parkingBikePlaces")).isdigit() else None}


def _parking_live(rows):
    active = {str(row["id"]): row for row in rows if (row.get("active") or {}).get("value") is True}
    if not active:
        return []
    _, catalogue = _json("parking")
    names = {str(row["translateId"]): row for row in catalogue["parkings"] if row.get("translateId")}
    output = []
    for identifier, row in active.items():
        info = names.get(identifier) or {}
        output.append({"id": identifier, "nom": info.get("parkingName"), "id_parada": info.get("stopId"),
                       "places_cotxe": (row.get("totalSpotNumber") or {}).get("value"),
                       "places_lliures": (row.get("availableSpotNumber") or {}).get("value"),
                       "places_pmr_font": (row.get("extraSpotNumberPMR") or {}).get("value")})
    return output


@lru_cache(maxsize=1)
def _moute_projection():
    return Transformer.from_crs("EPSG:4326", "EPSG:23031", always_xy=True)


def _place_terms(name, municipality=None):
    parts = words(name)
    city = words(municipality or "")
    if city and parts[-len(city):] != city:
        parts = [*parts, *city]
    return set(parts) - {"de", "del", "la", "el", "l", "les", "los", "las"}


def _trip_stop(query, stop_id, lang):
    _, rows = _find_stops(query, lang)
    if not rows and (bare := re.sub(r"^[lL]['’]", "", query)) != query:
        _, rows = _find_stops(bare, lang)
    options = [row for row in rows if "longitud" in row and "latitud" in row]
    if not options or (stop_id and stop_id.startswith("lloc-")):
        _, places = _geocode(query, lang, places=True)
        terms = _place_terms(query)
        options = list({row["id"]: row for row in places if row["id"].startswith("lloc-") and
                        terms <= _place_terms(row["nom"], row.get("municipi"))}.values())
        exact = [row for row in options if terms == _place_terms(row["nom"], row.get("municipi"))]
        if not stop_id and exact:
            options = exact
    if stop_id:
        return next((row for row in options if row["id"] == stop_id), None), options
    exact = [row for row in options if words(query) == words(row["nom"])]
    matches = exact or options
    return (matches[0] if len(matches) == 1 else None), matches


def _leg(row):
    line = row.get("linia") or {}
    kind = row.get("tipusTransport")
    return {"origen": (row.get("paradaOrigen") or {}).get("descripcio"),
            "desti": (row.get("paradaDesti") or {}).get("descripcio"),
            "hora_sortida": row["horaSortidaEtapa"].replace(".", ":"),
            "hora_arribada": row["horaArribadaEtapa"].replace(".", ":"),
            "durada": row.get("duracioEtapa"), "distancia_m": row.get("distancia"),
            "mode": LEG_MODES.get(str(kind), "transport_public"),
            "tipus_transport_font": kind, "linia": line.get("nomLinia"),
            "operador": row.get("nomOperador") or (line.get("operador") or {}).get("nom"),
            "a_demanda": row.get("isBusOnDemand") is True or row.get("busOnDemand") is True,
            "maniobres": [{"direccio": step.get("maniobra"), "carrer": step.get("carrer"),
                           "distancia_m": step.get("distance")}
                          for step in (row.get("llistaManiobres") or {}).get("maniobra", [])]}


def _share_request(params, origin, destination):
    """Encode the web client's request object, which its router can replay."""
    request = {key: value for key, value in params.items() if key not in {"_", "language"}}
    request.update(id=str(uuid4()), walking=["30", "30", "60"], bicing=[None, "30", None, ""],
                   velBici=[None, "RAPID", None, "NORMAL"])
    # The web client adds its own leading zero when it rebuilds the request.
    request["hora"] = str(int(params["hora"]))
    request["minut"] = str(int(params["minut"]))
    slugs = []
    for key, field, point in (("origen", "origin", origin), ("desti", "destination", destination)):
        label = params[f"{key}_adreca"]
        coords = [point["longitud"], point["latitud"]]
        instance = {"description": label, "location": dict(zip(("x", "y"), coords)),
                    "type": "STOP" if params[f"{key}_tipus"] == "E" else "ADDRESS"}
        if instance["type"] == "STOP":
            instance["id"] = point["id"]
        request[field] = {"place": label, "response": {"INSTANCE": instance}, "coordinates": coords}
        request[f"{key}_adrecaNom"] = request.pop(f"{key}_adreca_nom")
        request[f"{key}_adrecaCoordenades"] = request.pop(f"{key}_adreca_coordenades")
        slugs.append(quote(".".join(words(label)) or field, safe=""))
    encoded = b64encode(json.dumps(request, ensure_ascii=True, separators=(",", ":")).encode("ascii")).decode("ascii")
    return PLANNER + "itinerary/" + "/".join(slugs), "?" + urlencode({"info": encoded})


def _share_result(base, query, travel, entry):
    group, position = str(entry.get("grup") or ""), str(entry.get("pos") or "")
    if travel in SHARE_TABS and group.isdecimal() and position.isdecimal():
        return base + f"/{group}/{position}/{SHARE_TABS[travel]}" + query
    return None


def destination_link(query, stop_id, coordinates, language):
    result = {"mode": "enllac_desti", "font": PLANNER, "resultats": []}
    if coordinates is None:
        point, options = _trip_stop(query, stop_id, LANG[language])
        if point is None:
            return {**result, "estat": "cal_parada", "opcions_desti": options, "url_consulta": API + "geocode"}
    else:
        lat, lon = coordinates
        point = {"nom": query or f"{lat}, {lon}", "latitud": lat, "longitud": lon}
    label = quote(point["nom"], safe="")
    position = f'{point["longitud"]}/{point["latitud"]}'
    kind = point.get("tipus_punt") or ("STOP" if point.get("id") else "ADDRESS")
    source_id = point["id"] if kind == "STOP" else "undefined"
    link = f"{PLANNER}itinerary/{label}/{position}"
    embed = f"{PLANNER}mini-moute.html#/{language}/minimoute/false/moute/{position}/{source_id}/{label}/to_{kind}"
    return {**result, "estat": "enllac_publicat", "desti": point, "url_consulta": link,
            "enllac_desti": link, "url_incrustable": embed}


def itineraries(origin, destination, origin_id, destination_id, day, hour, time_mode, language, offset, limit,
                *, origin_coords=None, destination_coords=None, travel="transport_public", bike_preference=None):
    lang = LANG[language]
    now = datetime.now(MADRID)
    query_day = day or now.date()
    query_time = hour or now.time()
    result = {"mode": "itineraris", "font": PLANNER, "zona_horaria": "Europe/Madrid",
              "dia_consulta": query_day.isoformat(), "hora_consulta": query_time.isoformat(timespec="minutes"),
              "criteri_hora": time_mode, "mobilitat": travel, "resultats": []}
    params = {**TRIP_OPTIONS, **TRIP_MODES[travel], "language": lang, "data": query_day.strftime("%d/%m/%Y"),
              "hora": query_time.strftime("%H"), "minut": query_time.strftime("%M"),
              "horaSA": "A" if time_mode == "arribada" else "S"}
    if travel == "bicicleta":
        result["preferencia_bici"] = bike_preference or "amigable"
        params["preferencia_bici"] = BIKE_PREFERENCES[result["preferencia_bici"]]
    link_parts = []
    unresolved = False
    endpoints = (("origen", origin, origin_id, origin_coords),
                 ("desti", destination, destination_id, destination_coords))
    for key, query, stop_id, coordinates in endpoints:
        if coordinates is None:
            point, options = _trip_stop(query, stop_id, lang)
        else:
            lat, lon = coordinates
            point, options = {"nom": query or f"{lat}, {lon}", "latitud": lat, "longitud": lon}, []
        if point is None:
            result["opcions_" + key] = options
            unresolved = True
            continue
        result[key] = point
        x, y = _moute_projection().transform(point["longitud"], point["latitud"], errcheck=True)
        municipality = point.get("municipi")
        label = point["nom"]
        if municipality and not label.endswith(", " + municipality):
            label += ", " + municipality
        is_stop = "id" in point and not point["id"].startswith("lloc-")
        params.update({f"{key}_adreca": label, f"{key}_adreca_nom": label,
                       f"{key}_adreca_coordenades": f"{x},{y}", f"{key}_tipus": "E" if is_stop else "A"})
        if is_stop:
            params[f"{key}_resultado_unico"] = point["id"] + ";@STOP_ID"
        link_parts.extend((quote(label, safe=""), str(point["longitud"]), str(point["latitud"])))
    if unresolved:
        return {**result, "estat": "cal_parada", "url_consulta": API + "geocode"}
    result["planificador"] = PLANNER + "itinerary/" + "/".join(link_parts)
    share_path, share_query = _share_request(params, result["origen"], result["desti"])
    result["enllac_cerca"] = share_path + share_query
    source, _, raw = _download(API + "trip", params=params, max_bytes=4_000_000, timeout=12)
    rows = []
    payload = json.loads(raw)
    for entry in payload["llistaItineraris"]["itinerari"]:
        legs = [_leg(row) for row in entry["llistaEtapes"]["etapa"]]
        if REQUIRED_LEGS[travel] <= {leg["mode"] for leg in legs}:
            rows.append({"dia_sortida": entry["dataSortida"], "hora_sortida": entry["horaSortida"].replace(".", ":"),
                         "hora_arribada": entry["horaArribada"].replace(".", ":"),
                         "durada": entry["duracio"], "etapes": legs,
                         "enllac_resultat": _share_result(share_path, share_query, travel, entry)
                         if offset <= len(rows) < offset + limit else None})
    notices = (payload.get("missatges") or {}).get("missatge", [])
    failed = any(str(item.get("codi__error")).lower() == "error" for item in notices)
    return {**result, "estat": "resultats_publicats" if rows else "error_calcul" if failed else "sense_resultats",
            "missatges_font": [{"codi": row.get("codi__error"), "missatge": row.get("codi__missatge")}
                              for row in notices],
            "url_consulta": source, "total": len(rows), "resultats": rows[offset:offset + limit],
            "seguent": offset + limit if offset + limit < len(rows) else None}


def moute(mode, q, stop, lat, lon, language, offset, limit):
    lang = LANG[language]
    result = {"mode": mode, "font": PLANNER}
    if mode == "parades":
        source, rows = _find_stops(q, lang)
    elif mode == "properes":
        source, payload = _json("infrastructure/nearbyotp", coordX=lon, coordY=lat, radius=500, language=lang)
        rows = [{"id": row["id"], "nom": row["desc"], "distancia_m": row.get("distance"),
                 "distancia_a_peu_m": row.get("walkDistance")}
                for row in payload["transports"] if str(row.get("type")) == "0"]
        result["radi_m"] = 500
    elif mode == "linies":
        source, payload = _json("infrastructure/stop/linesNEW", paradaId=stop, language=lang)
        rows = [_line(row) for row in (payload["lines"] if payload else [])]
        result["id_parada"] = stop
    elif mode == "sortides":
        source, payload = _json("infrastructure/nextdeparturesNEW", paradaId=stop,
                                useRealTime="true", language=lang)
        label, rows = _departures(payload) if payload else (None, [])
        result.update(id_parada=stop, parada=label, zona_horaria="Europe/Madrid",
                      font_limitada=bool(payload) and len(payload["sortides"]["sortida"]) >= 1000)
    elif mode == "avisos":
        source, payload = _json("incidents/new")
        rows = [{"grup": group, "id": row.get("infoID"), **_notice(row.get("titol"), row.get("data"),
                 row.get("descripcio")), "prioritat": row.get("prioritat"), "idioma": row.get("idioma")}
                for key, group in ALERT_GROUPS.items() for row in payload[key]["incidencia"]]
    elif mode == "incidencies_usuaris":
        source, payload = _json("incidencia", serviceId="UserReportedIssue", language=lang)
        rows = [{"id_parada": row.get("stopId"), "parada": row.get("stopName"),
                 "linia": row.get("routeId") or row.get("liniaId"),
                 "data_font": row.get("data"),
                 "descripcio": description if public_query(description) else ""}
                for row in payload if (description := _plain(row.get("descripcio")))]
        if not payload:
            return {**result, "estat": "sense_incidencies_publicades", "url_consulta": source,
                    "total": 0, "resultats": [], "seguent": None}
    elif mode == "novetats":
        source, payload = _json("notes", language=lang)
        rows = [_notice(row.get("title"), row.get("date"), row.get("description"))
                for row in payload["infoNotes"]]
    elif mode == "aparcament":
        source, payload = _json("parking")
        rows = [_parking(row, language) for row in payload["parkings"]]
    else:
        source, payload = _json("parking/RT")
        rows = _parking_live(payload["parkings"])
        if not rows:
            return {**result, "estat": "sense_dades_temps_real", "url_consulta": source,
                    "total": 0, "resultats": [], "seguent": None}
    if q and mode in {"avisos", "novetats", "aparcament", "aparcament_directe"}:
        matches = set(words(q))
        rows = [row for row in rows if matches <= set(words(" ".join(
            str(row.get(key) or "") for key in ("nom", "titol", "descripcio", "grup")
        )))]
    return {**result, "estat": "resultats_publicats" if rows else "sense_resultats",
            "url_consulta": source, "total": len(rows), "resultats": rows[offset:offset + limit],
            "seguent": offset + limit if offset + limit < len(rows) else None}
