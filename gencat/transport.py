"""Read published FGC station timetables and link to the journey planner."""
import csv
import json
import re
from datetime import datetime
from functools import lru_cache
from io import StringIO

import httpx
from google.transit import gtfs_realtime_pb2 as gtfs

from .discovery import MADRID, _download
from .sports import named_options
from .text import words

PLANNER = "https://mou-te.gencat.cat/"
FGC = "https://dadesobertes.fgc.cat/explore/assets/viajes-de-hoy/"
RECORDS = "https://dadesobertes.fgc.cat/api/explore/v2.1/catalog/datasets/viajes-de-hoy/records"


def records(**params):
    url, _, body = _download(RECORDS, params=params)
    payload = json.loads(body)
    return url, payload["total_count"], payload["results"]


def timetable(station, day, earliest, limit):
    published = []
    while True:
        _, _, page = records(select="date,stop_name", group_by="date,stop_name",
                                 order_by="date asc,stop_name asc", limit=100, offset=len(published))
        published.extend(page)
        if len(page) < 100:
            break
    dates = sorted({r["date"][:10] for r in published})
    day = day or datetime.now(MADRID).date()
    result = {"font": FGC, "planificador": PLANNER, "dia_servei": day.isoformat(),
              "dies_publicats": dates, "tipus_horari": "programat", "horaris": []}
    if day.isoformat() not in dates:
        return {**result, "estat": "dia_no_publicat"}
    names = {}
    for item in published:
        if item["date"][:10] == day.isoformat():
            label = item["stop_name"]
            names.setdefault(" ".join(words(label)), set()).add(label)
            if label.startswith("Barcelona - "):
                names.setdefault(" ".join(words(label.partition(" - ")[2])), set()).add(label)
            if label.endswith(" Centre"):
                names.setdefault(" ".join(words(label.removesuffix(" Centre"))), set()).add(label)
    exact = names.get(" ".join(words(station)))
    matches = sorted(exact) if exact else named_options(station, names)
    if len(matches) != 1:
        return {**result, "estat": "cal_estacio", "opcions": matches}
    label = matches[0]
    params = {"where": "stop_name = " + json.dumps(label, ensure_ascii=False),
              "order_by": "departure_time asc,route_short_name asc,trip_headsign asc,stop_id asc",
              "select": "date,stop_id,route_short_name,trip_headsign,arrival_time,departure_time,platform_code",
              "limit": 100}
    rows = []
    sources = []
    offset = 0
    cutoff = earliest.isoformat() if earliest else "00:00:00"
    while len(rows) < limit:
        source, total, page = records(**params, offset=offset)
        sources.append(source)
        rows.extend(r for r in page if r["date"][:10] == day.isoformat() and r.get("departure_time", "") >= cutoff)
        offset += len(page)
        if offset >= total or not page:
            break
    return {**result, "estat": "horaris_publicats" if rows else "sense_horaris", "estacio": label,
            "url_consulta": sources[0], "pagines_consultades": sources, "horaris": rows[:limit]}


def transport_route(question):
    text = " ".join(words(question))
    fgc = re.search(r"\b(?:fgc|ferrocarrils de la generalitat)\b", text)
    if fgc:
        if re.search(r"\b(?:ocupacio|ocupacion|posicio|posicion|geotren)\b", text):
            return FGC_POSITIONS
        if re.search(r"\b(?:avisos?|alert[ae]s?|incidenc(?:ia|ies)|cancel(?:lacions?|aciones?))\b", text):
            return FGC_ALERTS
        if re.search(r"\b(?:retards?|retrasos?|temps real|tiempo real|directe|live)\b", text):
            return FGC_LIVE
    if fgc and re.search(r"\b(?:horaris?|horarios?|sortides?|salidas?|departs?|departure|trens?|trenes?)\b", text):
        if not re.search(r"\b(?:retards?|retrasos?|temps real|tiempo real|directe|live|com arribar|como llegar)\b", text):
            return FGC
    if re.search(r"\bmou te\b|\b(?:com arribar|como llegar|how to get)\b.*\b(?:transport public|transporte publico|public transport|bus|tren|metro)\b", text) or fgc:
        return PLANNER
    return None

FGC_ALERTS = "https://dadesobertes.fgc.cat/explore/assets/alerts-gtfs_realtime/"
FGC_LIVE = "https://dadesobertes.fgc.cat/explore/assets/trip-updates-gtfs_realtime/"
FGC_POSITIONS = "https://dadesobertes.fgc.cat/explore/assets/vehicle-positions-gtfs_realtime/"
FEEDS = {"avisos": FGC_ALERTS, "sortides": FGC_LIVE, "posicions": FGC_POSITIONS}
CATALOG = RECORDS.rsplit("/", 2)[0]
MAX_FEED_AGE = 300


def _feed(mode):
    dataset = FEEDS[mode].rstrip("/").rsplit("/", 1)[-1]
    endpoint = f"{CATALOG}/{dataset}"
    _, _, body = _download(endpoint + "/records", params={"limit": 1})
    file_url = json.loads(body)["results"][0]["file"]["url"]
    if not file_url.startswith(endpoint + "/files/"):
        raise ValueError("URL del fitxer inesperada.")
    source, _, payload = _download(file_url)
    message = gtfs.FeedMessage.FromString(payload)
    if not message.IsInitialized():
        raise ValueError("Fitxer GTFS-Realtime incomplet.")
    return source, message


@lru_cache(maxsize=1)
def _trip_catalog(hour):
    endpoint = CATALOG + "/gtfs_zip"
    _, _, body = _download(endpoint + "/records", params={"limit": 20})
    matches = [r["file"]["url"] for r in json.loads(body)["results"] if r["file"]["filename"] == "trips.txt"]
    if len(matches) != 1 or not matches[0].startswith(endpoint + "/files/"):
        raise ValueError("Fitxer de viatges GTFS no disponible.")
    source, _, raw = _download(matches[0], max_bytes=8_000_000)
    trips = {r["trip_id"]: {"ruta": r["route_id"], "destinacio": r["trip_headsign"]}
             for r in csv.DictReader(StringIO(raw.decode("utf-8-sig")))}
    return source, trips


def _stations():
    all_stops = []
    while True:
        _, _, body = _download(CATALOG + "/gtfs_stops/records",
                              params={"limit": 100, "offset": len(all_stops), "order_by": "stop_id"})
        batch = json.loads(body)["results"]
        all_stops.extend(batch)
        if len(batch) < 100:
            break
    labels = {row["stop_id"]: row["stop_name"] for row in all_stops}
    aliases = {}
    for label in set(labels.values()):
        variants = [label, label.removeprefix("Barcelona - "), label.removesuffix(" Centre")]
        for variant in variants:
            aliases.setdefault(" ".join(words(variant)), set()).add(label)
    return labels, aliases


def _iso(timestamp):
    return datetime.fromtimestamp(timestamp, MADRID).isoformat() if timestamp else None


def _advisories(feed, labels, station, now, language, trips):
    notices = []
    for entity in feed.entity:
        if entity.is_deleted or not entity.HasField("alert"):
            continue
        alert = entity.alert
        if alert.active_period and not any(
            (not p.HasField("start") or p.start <= now) and (not p.HasField("end") or now < p.end)
            for p in alert.active_period
        ):
            continue
        scopes = [{**({"estacio": labels.get(s.stop_id, s.stop_id)} if s.stop_id else {}),
                   **({"ruta": s.route_id} if s.route_id else {}),
                   **({"viatge": s.trip.trip_id, **trips.get(s.trip.trip_id, {})} if s.trip.trip_id else {}),
                   **({"operador": s.agency_id} if s.agency_id else {})}
                  for s in alert.informed_entity]
        if station and not any(scope.get("estacio") in (station, None) for scope in scopes):
            continue
        translations = {t.language: t.text for t in alert.header_text.translation}
        description = {t.language: t.text for t in alert.description_text.translation}
        notices.append({"id": entity.id, "efecte": gtfs.Alert.Effect.Name(alert.effect),
                        "titol": translations.get(language) or translations.get("ca") or next(iter(translations.values()), ""),
                        "descripcio": description.get(language) or description.get("ca") or next(iter(description.values()), ""),
                        "abast": scopes, "periodes": [{"des_de": _iso(p.start), "fins": _iso(p.end)}
                                                     for p in alert.active_period]})
    return sorted(notices, key=lambda row: row["efecte"] in {"UNKNOWN_EFFECT", "OTHER_EFFECT"})


def _departures(feed, labels, station, now, trips):
    departures = []
    for entity in feed.entity:
        if entity.is_deleted or not entity.HasField("trip_update"):
            continue
        update = entity.trip_update
        if update.trip.schedule_relationship in (gtfs.TripDescriptor.CANCELED, gtfs.TripDescriptor.DELETED):
            continue
        if update.timestamp and not 0 <= now - update.timestamp <= MAX_FEED_AGE:
            continue
        trip = trips.get(update.trip.trip_id, {})
        if trip.get("destinacio") == station:
            continue
        for stop in update.stop_time_update:
            if labels.get(stop.stop_id) != station or stop.schedule_relationship in (
                gtfs.TripUpdate.StopTimeUpdate.SKIPPED, gtfs.TripUpdate.StopTimeUpdate.NO_DATA
            ):
                continue
            departure = stop.departure
            if departure.time < now:
                continue
            row = {"viatge": update.trip.trip_id, "parada": stop.stop_id, "sortida": _iso(departure.time),
                   "actualitzacio": _iso(update.timestamp), **trip}
            if departure.HasField("delay"):
                row["retard_segons"] = departure.delay
            if update.trip.route_id:
                row["ruta"] = update.trip.route_id
            departures.append(row)
    return sorted(departures, key=lambda r: r["sortida"])


def _positions(feed, labels, station, now, trips):
    positions = []
    for entity in feed.entity:
        if entity.is_deleted or not entity.HasField("vehicle"):
            continue
        vehicle = entity.vehicle
        if not vehicle.HasField("position") or not -30 <= now - vehicle.timestamp <= MAX_FEED_AGE:
            continue
        stop = labels.get(vehicle.stop_id, vehicle.stop_id)
        if station and stop != station:
            continue
        row = {"viatge": vehicle.trip.trip_id, "parada": stop, "instant": _iso(vehicle.timestamp),
               "latitud": vehicle.position.latitude, "longitud": vehicle.position.longitude,
               "moviment": gtfs.VehiclePosition.VehicleStopStatus.Name(vehicle.current_status),
               **trips.get(vehicle.trip.trip_id, {})}
        if vehicle.HasField("occupancy_status"):
            row["ocupacio"] = gtfs.VehiclePosition.OccupancyStatus.Name(vehicle.occupancy_status)
        positions.append(row)
    return positions


def realtime(mode, query, language, offset, limit, route=None):
    result = {"mode": mode, "font": FEEDS[mode], "planificador": PLANNER, "resultats": [],
              "seguent": None, "cobertura": "Registres presents al feed de l’operador."}
    if mode == "sortides" and not query:
        return {**result, "estat": "cal_estacio", "opcions": []}
    labels, aliases = _stations()
    station = None
    if query:
        choices = sorted(aliases.get(" ".join(words(query)), [])) or named_options(query, aliases)
        if len(choices) != 1:
            return {**result, "estat": "cal_estacio", "opcions": choices}
        station = choices[0]
        result["estacio"] = station
    source, message = _feed(mode)
    now = datetime.now(MADRID).timestamp()
    age = now - message.header.timestamp
    result.update(url_consulta=source, publicada=_iso(message.header.timestamp), edat_segons=int(age))
    if not -30 <= age <= MAX_FEED_AGE:
        return {**result, "estat": "feed_desactualitzat"}
    if message.header.incrementality != gtfs.FeedHeader.FULL_DATASET:
        return {**result, "estat": "feed_parcial"}
    try:
        trip_source, trips = _trip_catalog(int(now // 3600))
        result["font_viatges"] = trip_source
    except (httpx.HTTPError, KeyError, ValueError):
        result["estat_viatges"] = "font_no_disponible"
        trips = {}
    if mode == "avisos":
        rows = _advisories(message, labels, station, now, language, trips)
    elif mode == "sortides":
        rows = _departures(message, labels, station, now, trips)
    else:
        rows = _positions(message, labels, station, now, trips)
    if route:
        def matches(row):
            scopes = row.get("abast", [row])
            return any(scope.get("ruta", "").casefold() == route.casefold()
                       and (not station or scope.get("estacio") in (None, station)) for scope in scopes)
        rows = [row for row in rows if matches(row)]
        result["ruta"] = route
    end = offset + limit
    return {**result, "estat": "resultats_publicats" if rows[offset:end] else "sense_resultats",
            "total": len(rows), "resultats": rows[offset:end], "seguent": end if len(rows) > end else None}
