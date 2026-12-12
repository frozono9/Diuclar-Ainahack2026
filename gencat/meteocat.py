"""Meteocat public forecasts, warning map data, XEMA records and climate atlas."""
import json
import re
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from time import time

import httpx
from bs4 import BeautifulSoup

from .discovery import MADRID, _download, _municipalities
from .sports import named_options
from .text import words

HOME = "https://www.meteo.cat/"
GENERAL = HOME + "prediccio/general"
UVI = HOME + "prediccio/uvi"
LEGEND = HOME + "prediccio/llegenda"
MOUNTAIN = {"pirineu": (HOME + "prediccio/pirineu", "mapaPirineu", 3),
            "esqui": (HOME + "prediccio/esqui", "mapaEsqui", 2)}
VIEWERS = {"platges": HOME + "prediccio/platges", "mar_obert": HOME + "prediccio/maritim",
           "radar": HOME + "observacions/radar", "llamps": HOME + "observacions/llamps"}
VIEWER_OPERATIONS = {"platges": "meteo-platges", "mar_obert": "meteo-mar-obert",
                     "radar": "meteo-radar", "llamps": "meteo-llamps"}
MARINE = "https://static-m.meteo.cat/content/maritim/"
MARINE_REGIONS = {"CB": "Costa Brava", "CC": "Costa Central", "CD": "Costa Daurada"}
OPEN_DATA = "https://analisi.transparenciacatalunya.cat/"
DATASETS = {"estacions": "yqwd-vj5e", "variables": "4fb2-n3yi", "mesures": "nzvn-apee",
            "diaries": "7bvh-jvq2", "atles_mitjanes": "9ehv-pmf5", "atles_extrems": "tqdx-tz5i"}
SOURCES = {**{mode: OPEN_DATA + "d/" + dataset for mode, dataset in DATASETS.items()},
           **dict.fromkeys(("avisos", "prediccio_general", "prediccio_comarcal"), GENERAL), "uvi": UVI,
           **{mode: source for mode, (source, _, _) in MOUNTAIN.items()}, "estacions_esqui": MOUNTAIN["esqui"][0],
           **VIEWERS}
STATIONS = "codi_estacio,nom_estacio,latitud,longitud,altitud,nom_municipi,nom_comarca,nom_xarxa,nom_estat_ema,data_inici,data_fi"
VARIABLES = "codi_variable,nom_variable,unitat,acronim,codi_tipus_var"
DAYS = ("dilluns", "dimarts", "dimecres", "dijous", "divendres", "dissabte", "diumenge")
PERIODS = {"00-06": 0, "06-12": 6, "12-18": 12, "18-00": 18}


def _key(value):
    return " ".join(words(value or ""))


def _exact(value, options):
    direct = {identifier for identifier, name in options if _key(value) == _key(name) or value == str(identifier)}
    return next(iter(direct)) if len(direct) == 1 else None


def _page(base, rows, offset, limit):
    page = rows[offset:offset + limit]
    return {**base, "total": len(rows), "resultats": page,
            "estat": "resultats_publicats" if page else "sense_registres_publicats",
            "seguent": offset + limit if offset + limit < len(rows) else None}


def _data(mode, params):
    url, mime, raw = _download(OPEN_DATA + "resource/" + DATASETS[mode] + ".json", params=params, timeout=15)
    if "json" not in mime:
        raise ValueError("El servei no ha retornat JSON.")
    rows = json.loads(raw)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Resposta de dades inesperada.")
    return url, rows


def _html(url):
    _, mime, body = _download(url, timeout=13)
    if "html" not in mime:
        raise ValueError("La font de Meteocat no ha retornat HTML.")
    return body.decode("utf-8")


def _embedded(html, field):
    match = re.search(field, html, re.M)
    if not match:
        raise ValueError("No s’han trobat les dades del visor.")
    data, _ = json.JSONDecoder().raw_decode(html[match.end():])
    if not isinstance(data, list):
        raise ValueError("Format inesperat del visor.")
    return data


@lru_cache(maxsize=4)
def _map_data(minute):
    html = _html(GENERAL)
    start = html.index("Meteocat.avisosSMP({")
    section = html[start:]
    counties = {}
    municipalities = {}
    for row in _embedded(section, r"Meteocat\.cercadorMunicipi\(\s*"):
        if county := row.get("comarca"):
            code = int(county["codi"])
            counties[code] = county["nom"]
            municipalities[row["codi"]] = code
    if not counties:
        raise ValueError("No s’ha pogut llegir l’índex comarcal.")
    return section, counties, municipalities


def _map_location(counties, municipalities, municipality, station_code, county):
    selected = municipalities.get(station_code) if municipality else None
    if county:
        filter_code = _exact(county, counties.items())
        if filter_code is None or municipality and filter_code != selected:
            return None, "cal_comarca"
        selected = filter_code
    if municipality and selected is None:
        return None, "cal_municipi"
    return selected, None


def _utc(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else None


def _display_utc(value):
    return value.isoformat().replace("+00:00", "Z")


def _interval(day, period):
    start = day + timedelta(hours=PERIODS[period])
    return start, start + timedelta(hours=6)


def _warnings(base, section, names, county, day, query, current_only, offset, limit, now):
    groups = _embedded(section, r"^\s*avisos:\s*")
    advance = _embedded(section, r"^\s*episodisPreavisos:\s*")
    rows, seen = [], set()
    day_start = datetime.combine(day, datetime.min.time(), MADRID) if day else None
    day_end = day_start + timedelta(days=1) if day_start else None
    for group in groups:
        for episode in group:
            meteor = episode["meteor"]["nom"]
            if query and _key(query) not in _key(meteor):
                continue
            episode_status = (episode.get("estat") or {}).get("nom")
            editions = [(_utc(report.get("dataEmisio")), report) for report in episode["avisos"]]
            if any(issued is None for issued, _ in editions):
                raise ValueError("Data d’emissió inesperada.")
            issued_editions = [(issued, report) for issued, report in editions if issued <= now]
            latest = max((issued for issued, _ in issued_editions), default=None)
            for _, report in (item for item in issued_editions if item[0] == latest):
                start, end, issued = (_utc(report.get(key)) for key in ("dataInici", "dataFi", "dataEmisio"))
                if not (start and end and issued):
                    raise ValueError("Vigència de l’avís inesperada.")
                if not day and (now >= end or _key(episode_status) != "obert"):
                    continue
                for evolution in report.get("evolucions") or []:
                    origin = _utc(evolution["dia"])
                    if origin is None:
                        raise ValueError("Dia de l’evolució inesperat.")
                    for period in evolution.get("periodes") or []:
                        if period["nom"] not in PERIODS:
                            raise ValueError("Franja horària inesperada.")
                        window_start, window_end = _interval(origin, period["nom"])
                        first, last = max(start, window_start), min(end, window_end)
                        if last <= first or (day_start and (last <= day_start or first >= day_end)):
                            continue
                        active = issued <= now and first <= now < last and _key(episode_status) == "obert"
                        if (current_only and not active) or (not day and now >= last):
                            continue
                        for impact in period.get("afectacions") or []:
                            code = int(impact["idComarca"])
                            if county is not None and code != county:
                                continue
                            identity = (meteor, issued, code, first, last, impact.get("perill"), impact.get("llindar"))
                            if identity in seen:
                                continue
                            seen.add(identity)
                            rows.append({"meteor": meteor, "tipus": report.get("tipus"), "estat_font": episode_status,
                                         "comarca": names.get(code), "codi_comarca": code, "actiu_ara": active,
                                         "emisio_utc": _display_utc(issued), "inici_utc": _display_utc(first),
                                         "fi_utc": _display_utc(last), "franja_font": period["nom"],
                                         "grau_perill_font": impact.get("perill"), "nivell_font": impact.get("nivell"),
                                         "llindar_font": impact.get("llindar"), "comentari": evolution.get("comentari")})
    rows.sort(key=lambda row: (row["inici_utc"], row["comarca"] or "", row["meteor"], row["emisio_utc"]))
    return _page({**base, "abast": "avisos_smp_del_visor", "preavisos_font": len(advance),
                  "preavisos_detall": "no_verificat" if advance else "sense_registres_publicats"},
                 rows, offset, limit)


def _forecast(base, section, names, county, day, offset, limit):
    rows = []
    for entry in _embedded(section, r"^\s*prediccions:\s*"):
        published = date.fromisoformat(entry["dia"].removesuffix("Z"))
        if day and published != day:
            continue
        if base["mode"] == "prediccio_general":
            if variables := (entry.get("general") or {}).get("variables"):
                rows.append({"dia": published.isoformat(), "variables": variables})
            continue
        forecast = entry.get("comarcal") or {}
        for code in ([county] if county is not None else sorted(names)):
            periods = {}
            for name in ("mati", "tarda"):
                period = forecast.get(name) or {}
                values = {kind: [{key: value for key, value in item.items() if key not in {"idComarca", "url"}}
                                 for item in (period.get(kind) or []) if item["idComarca"] == code]
                          for kind in ("cel", "calamarsa", "precipitacio")}
                if any(values.values()):
                    periods[name] = values
            temperatures = {kind: [item["temperatura"] for item in forecast.get(kind) or [] if item["idComarca"] == code]
                            for kind in ("minimes", "maximes")}
            if periods or any(temperatures.values()):
                rows.append({"dia": published.isoformat(), "comarca": names[code], "codi_comarca": code,
                             "franges": periods, **temperatures})
    return _page({**base, "llegenda": LEGEND}, rows, offset, limit)


def _uvi(base, names, county, day, offset, limit, now):
    soup = BeautifulSoup(_html(UVI), "html.parser")
    table = soup.select_one("main table")
    if not table:
        raise ValueError("No s’ha trobat la taula UVI.")
    first, second, *body = table.select("tr")
    labels = [_key(node.get_text(" ", strip=True)) for node in first.select("th")]
    dates = {f"{DAYS[d.weekday()]} {d.day}": d for delta in range(-1, 7) if (d := now.date() + timedelta(days=delta))}
    if any(label not in dates for label in labels) or len(second.select("th")) != 2 + 2 * len(labels):
        raise ValueError("Capçalera UVI inesperada o desactualitzada.")
    rows = []
    for row in body:
        cols = [cell.get_text(" ", strip=True) for cell in row.select("td,th")]
        if len(cols) != 2 + 2 * len(labels):
            continue
        if county is not None and _key(cols[0]) != _key(names[county]):
            continue
        for index, label in enumerate(labels):
            published = dates[label]
            if not day or published == day:
                rows.append({"comarca": cols[0], "capital": cols[1], "dia": published.isoformat(),
                             "uvi_maxim_font": cols[2 + 2 * index], "uvi_previst_font": cols[3 + 2 * index]})
    return _page(base, rows, offset, limit)


def _mountain(base, query, day, offset, limit):
    mode = base["mode"]
    source, initializer, arguments = MOUNTAIN[mode if mode in MOUNTAIN else "esqui"]
    html = _html(source).split(f"Meteocat.{initializer}(", 1)[1].lstrip()
    lists = []
    for _ in range(arguments):
        item, end = json.JSONDecoder().raw_decode(html)
        if not isinstance(item, list):
            raise ValueError("Format del visor de muntanya inesperat.")
        lists.append(item)
        html = html[end:].lstrip().removeprefix(",").lstrip()
    if mode == "estacions_esqui":
        stations = [{"codi": row["codi"], "nom": row["descripcio"], "coordenades_font": row.get("coordenades")}
                    for row in lists[1] if not query or _key(query) in _key(row["descripcio"])]
        return _page({**base, "abast": "estacions_del_visor"}, stations, offset, limit)
    rows = []
    for record in _embedded(html, r"^\)\.load\(\s*"):
        published = date.fromisoformat(record["dataPrediccio"].removesuffix("Z"))
        if day and published != day:
            continue
        for period in record.get("franjes") or []:
            for zone in period.get("zones") or []:
                if query and _key(query) not in _key(zone["nom"]):
                    continue
                raw = [{"nom": value["nom"], "valor_font": value["valor"], "periode_font": value.get("periode")}
                       for value in zone.get("variablesValors") or [] if value.get("valor") is not None]
                rows.append({"dia": published.isoformat(), "publicacio_font": record.get("dataPublicacio"),
                             "zona": zone["nom"], "franja_font": period["nom"], "variables": raw})
    return _page({**base, "abast": "zones_de_muntanya", "llegenda": LEGEND}, rows, offset, limit)


@lru_cache(maxsize=4)
def _variable_index(hour):
    _, rows = _data("variables", {"$select": VARIABLES, "$limit": 2000, "$order": "codi_variable,:id"})
    return {row["codi_variable"]: row for row in rows}


def _table(base, municipality, municipal_code, county, query, station, var, day, first_day, last_day, offset, limit):
    mode = base["mode"]
    params = {"$limit": limit + 1, "$offset": offset, "$order": ":id"}
    if query:
        params["$q"] = query
    if mode == "estacions":
        params.update({"$select": STATIONS, "$order": "nom_estacio,codi_estacio,:id"})
        if municipality:
            params["nom_municipi"] = municipality
        if county:
            params["nom_comarca"] = county
    if station:
        params["codi_estacio"] = station.upper()
    if var:
        params["codi_variable"] = var
    if mode.startswith("atles"):
        params["codi_municipi"] = municipal_code
        params["$order"] = "variable,:id"
    if mode in {"mesures", "diaries"}:
        params["$order"] = "data_lectura desc,id"
        first = day or first_day
        last = day or last_day
        bounds = []
        if first:
            bounds.append(f"data_lectura >= '{first.isoformat()}T00:00:00'")
        if last:
            stop = last + timedelta(days=1)
            bounds.append(f"data_lectura < '{stop.isoformat()}T00:00:00'")
        if bounds:
            params["$where"] = " AND ".join(bounds)
    url, rows = _data(mode, params)
    if mode == "mesures" and rows:
        index = _variable_index(int(time()) // 3600)
        rows = [{**row, "variable": (var_info := index.get(row["codi_variable"], {})).get("nom_variable"),
                 "unitat": var_info.get("unitat"),
                 "qualitat_font": { "T": "pendent_de_validacio", "V": "valid" }.get(row.get("codi_estat"), "no_etiquetada")}
                for row in rows]
    return {**base, "url_consulta": url, "resultats": rows[:limit],
            "estat": "resultats_publicats" if rows else "sense_registres_publicats",
            "seguent": offset + limit if len(rows) > limit else None}


@lru_cache(maxsize=2)
def _beach_index(hour):
    rows = _embedded(_html(VIEWERS["platges"]), r"\bmetadadesPuntsPlatges:\s*")
    if not rows:
        raise ValueError("Índex de platges buit.")
    return [{**row, "url": f'{VIEWERS["platges"]}/{row["slug"]}'} for row in rows
            if re.fullmatch(r"[a-z0-9-]+", row.get("slug") or "")]


def _beaches(base, municipality, query, day, offset, limit, now):
    choices = _beach_index(int(time()) // 3600)
    if municipality:
        choices = [row for row in choices if _key(municipality) == _key(row["municipi"])]
    if query:
        exact = [row for row in choices if _key(query) in {_key(row["nom"]), _key(row["slug"])}]
        needle = set(words(query))
        choices = exact or [row for row in choices if needle <= set(words(row["slug"]))]
    if len(choices) != 1 or not (query or day):
        return _page({**base, "tipus": "platges"}, choices, offset, limit)
    beach = choices[0]
    html = _html(beach["url"])
    start = html.index("function drawPlatja()")
    data = _embedded(html[start:], r"(?m)^\s*dades:\s*")
    rows = []
    for row in data:
        at = _utc(row["data"])
        if not at or (day and at.astimezone(MADRID).date() != day) or (not day and at < now):
            continue
        rows.append({"hora_utc": _display_utc(at), "variables": {
            item["nom"]: item["valor"] for item in row["variables"] if item["valor"] not in (None, -9999)}})
    return _page({**base, "tipus": "prediccio_horaria", "platja": beach, "url_consulta": beach["url"]},
                 rows, offset, limit)


@lru_cache(maxsize=9)
def _marine_region(code, hour):
    url = MARINE + "marendins" + code + ".html"
    html = BeautifulSoup(_html(url), "html.parser")
    rows = []
    for table in html.select('table[summary="Taula de dades mar obert"]'):
        if not table.caption:
            raise ValueError("La taula marítima no identifica la comarca.")
        sector = " ".join(table.caption.get_text(" ", strip=True).removeprefix("Predicció marítima per ").split())
        county = "Alt Empordà" if sector in {"Alt Empordà Nord", "Alt Empordà Sud"} else sector
        head, hours = table.select("thead tr")
        dates = [cell.get_text(" ", strip=True) for cell in head.select("th")[1:]
                 for _ in range(int(cell["colspan"]))]
        times = [cell.get_text(" ", strip=True) for cell in hours.select("th")]
        values = {}
        fields = {"alcada": "alcada_ona_font", "direccio": "direccio_vent_font",
                  "forca": "forca_vent_font", "velocitat": "velocitat_vent_font"}
        for row in table.select("tbody tr"):
            label = _key(row.select("th")[-1].get_text(" ", strip=True))
            if label == "simbol":
                kind = _key(row.select_one("th").get_text(" ", strip=True))
                field = {"mar": "estat_mar_font", "vent": "vent_font"}[kind]
            else:
                field = fields[label]
            values[field] = [cell.img.get("alt") if cell.img else cell.get_text(" ", strip=True) or None
                             for cell in row.select("td")]
        if len(values) != 6 or not all(len(column) == len(dates) for column in [times, *values.values()]):
            raise ValueError("Format inesperat de la predicció marítima.")
        rows.extend({"zona": MARINE_REGIONS[code], "comarca": county, "sector_font": sector, "dia_font": day,
                     "hora_font": at, "font": url, **dict(zip(values, forecast))}
                    for day, at, *forecast in zip(dates, times, *values.values()))
    if not rows:
        raise ValueError("Taules marítimes buides.")
    return rows


def _marine(base, county, query, offset, limit):
    zone = [code for code, name in MARINE_REGIONS.items() if _key(query) == _key(name)]
    rows = [row for code in zone or MARINE_REGIONS for row in _marine_region(code, int(time()) // 3600)]
    if county:
        rows = [row for row in rows if _key(county) == _key(row["comarca"])]
    if query and not zone:
        rows = [row for row in rows if _key(query) in {_key(row["comarca"]), _key(row["sector_font"])}]
    return _page(base, rows, offset, limit)


def _lightning(base, offset, limit):
    html = _html(base["font"])
    start = html.index("Meteocat.mapaLlamps.init({")
    section = html[start:html.index("});", start)]
    match = re.search(r"\bllamps:\s*'([^']*)'\s*===\s*''\s*\?\s*\[\]\s*:\s*JSON\.parse\(", section)
    edition = re.search(r"(?m)^\s*data:\s*'([^']*)'", section)
    if not match or not edition:
        raise ValueError("Format inesperat del mapa de llamps.")
    rows = []
    records = json.loads(match[1]) if match[1] else []
    if not isinstance(records, list):
        raise ValueError("Format inesperat de les descàrregues.")
    for event in records:
        if not event.get("lat") or not event.get("lon"):
            continue
        at = datetime.fromisoformat(event["dataHora"]).replace(tzinfo=timezone.utc)
        lat, lon = float(event["lat"]), float(event["lon"])
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            rows.append({"hora_utc": _display_utc(at), "latitud": lat, "longitud": lon})
    rows.sort(key=lambda row: row["hora_utc"], reverse=True)
    return _page({**base, "ambit": "Mapa públic Meteocat, inclou zones fora de Catalunya",
                  "instant_visor_utc": edition[1] or None}, rows, offset, limit)


def _radar(base, offset, limit, now):
    html = _html(base["font"])
    start = html.index("Meteocat.tempsActual.init({")
    section = html[start:html.index("});", start)]
    match = re.search(r"\bdataDarreraRadar:\s*'([^']*)'", section)
    if not match or not match[1]:
        raise ValueError("Hora XRAD no disponible.")
    at = datetime.strptime(match[1], "%m/%d/%Y %H:%MZ").replace(tzinfo=timezone.utc)
    tile = at.strftime("https://static-m.meteo.cat/tiles/radar/%Y/%m/%d/%H/%M/07/000/000/064/000/000/080.png")
    row = {"hora_utc": _display_utc(at), "hora_local": at.astimezone(MADRID).isoformat(),
           "minuts_antiguitat": round((now - at).total_seconds() / 60), "estat_mostra": "no_disponible"}
    try:
        _, mime, data = _download(tile, max_bytes=256_000)
        if mime.partition(";")[0] == "image/png" and data.startswith(b"\x89PNG\r\n\x1a\n"):
            row.update(estat_mostra="verificada", mostra_imatge=tile, mostra_zxy_tms=[7, 64, 80])
    except (httpx.HTTPError, ValueError):
        pass
    return _page(base, [row], offset, limit)


def lookup(mode, municipality, county, query, station, var, day, first_day, last_day, current_only, offset, limit):
    now = datetime.now(MADRID)
    base = {"mode": mode, "font": SOURCES[mode], "consultada": now.isoformat()}
    if mode == "platges":
        return _beaches(base, municipality, query, day, offset, limit, now)
    if mode == "mar_obert":
        return _marine(base, county, query, offset, limit)
    if mode == "llamps":
        return _lightning(base, offset, limit)
    if mode == "radar":
        return _radar(base, offset, limit, now)
    if mode in {*MOUNTAIN, "estacions_esqui"}:
        return _mountain(base, query, day, offset, limit)
    place, code = None, None
    if municipality:
        names = named_options(municipality, _municipalities())
        if len(names) != 1:
            return {**base, "estat": "cal_municipi", "opcions": [name for name, _ in names], "resultats": []}
        place, code = names[0]
    if mode.startswith("atles") and not place:
        return {**base, "estat": "cal_municipi", "opcions": [], "resultats": []}
    if mode not in DATASETS:
        section, names, municipalities = _map_data(int(time()) // 60)
        selected, missing = _map_location(names, municipalities, place, code, county)
        if missing:
            return {**base, "estat": missing, "resultats": []}
        if mode == "avisos":
            return _warnings(base, section, names, selected, day, query, current_only, offset, limit, now)
        if mode == "uvi":
            return _uvi(base, names, selected, day, offset, limit, now)
        return _forecast(base, section, names, selected, day, offset, limit)
    if county:
        _, names, _ = _map_data(int(time()) // 60)
        matched = _exact(county, names.items())
        if matched is None:
            return {**base, "estat": "cal_comarca", "resultats": []}
        county = names[matched]
    if mode in {"mesures", "diaries"} and not station:
        options = []
        if place or county:
            options = _table({**base, "mode": "estacions"}, place, code, county, None, None, None,
                             None, None, None, 0, min(limit, 8))["resultats"]
        return {**base, "estat": "cal_estacio", "opcions": options,
                "font_estacions": SOURCES["estacions"], "resultats": []}
    return _table(base, place, code, county, query, station, var, day, first_day, last_day, offset, limit)


def chat_args(question):
    text = _key(question)
    beach = re.search(r"\b(?:platja|playa)\s+(?:(?:de|del|d)\s+)?(.+)$", text)
    if re.search(r"\b(?:radar\s+(?:de\s+)?(?:meteocat|precipitacio|precipitacion|xrad|meteorologic(?:o)?)|xrad)\b", text):
        mode = "radar"
    elif re.search(r"\b(?:xdde|llamps de meteocat|mapa de (?:llamps|rayos)|descarregues electriques)\b", text):
        mode = "llamps"
    elif re.search(r"\b(?:maritim[ao]|mar obert|mar abierto)\b", text) and re.search(r"\b(?:prediccio|previsio|prediccion|prevision|pronostico|meteo)\b", text):
        mode = "mar_obert"
    elif re.search(r"\b(?:platja|platges|playas?)\b", text) and re.search(r"\b(?:prediccio|previsio|prevision|prediccion|pronostico|meteo|temps|tiempo|onatge|oleaje)\b", text):
        mode = "platges"
    elif re.search(r"\b(?:smp|avisos? meteorologics?|avisos? de (?:vent|pluja|neu|calor)|situacio meteorologica de perill)\b", text):
        mode = "avisos"
    elif re.search(r"\b(?:uvi|index ultraviolat|indice uv)\b", text):
        mode = "uvi"
    elif re.search(r"\b(?:atles climatic|atlas climatico)\b", text):
        mode = "atles_extrems" if re.search(r"\b(?:extrems|extremos)\b", text) else "atles_mitjanes"
    elif re.search(r"\b(?:prediccio comarcal|previsio comarcal|prediccion comarcal)\b", text):
        mode = "prediccio_comarcal"
    elif re.search(r"\b(?:prediccio general|previsio general|prediccion general)\b", text):
        mode = "prediccio_general"
    elif re.search(r"\b(?:prediccio|previsio|pronostico)\b.*\bpirineu\b", text):
        mode = "pirineu"
    elif re.search(r"\b(?:estacions|pistes) d esqui\b", text):
        mode = "esqui" if re.search(r"\b(?:prediccio|previsio|pronostico)\b", text) else "estacions_esqui"
    elif re.search(r"\b(?:xema|estacions meteorologiques|estaciones meteorologicas)\b", text):
        mode = "estacions"
        if re.search(r"\b(?:mesures|dades mesurades|observacions|observaciones|temperatura)\b", text):
            mode = "mesures"
        if re.search(r"\b(?:dades diaries|datos diarios)\b", text):
            mode = "diaries"
        if re.search(r"\bvariables\b", text):
            mode = "variables"
    else:
        return None
    if re.search(r"\b(?:sollicitar|clau api|certificat|certificado)\b", text):
        return None
    args = {"mode": mode}
    if mode in {"mar_obert", "platges"}:
        if mode == "platges" and beach and beach[1] not in {"avui", "dema", "hoy", "manana"}:
            args["q"] = re.sub(r"\s+(?:avui|dema|hoy|manana|today|tomorrow)$", "", beach[1])
        elif places := list(re.finditer(r"\b(?:a|al|en)\s+", question, re.I)):
            location = re.sub(r"\s+(?:avui|demà|hoy|mañana)$", "",
                              question[places[-1].end():].strip(" ?!."), flags=re.I)
            if location and _key(location.split()[0]) not in {"platja", "platges", "playa", "playas", "mar"}:
                args["municipi" if mode == "platges" else "q"] = location
    if mode in {"mesures", "diaries", "estacions"}:
        if station := re.search(r"\b(?:xema|estaci[oó]n?|station)\s+([A-Za-z0-9]{2})(?=\W|$)", question, re.I):
            if station[1].lower() not in {"de", "el", "la", "en", "al"}:
                args["estacio"] = station[1].upper()
    if mode in {"avisos", "uvi", "prediccio_comarcal", "estacions", "mesures", "diaries", "atles_mitjanes", "atles_extrems"} and (
            mode not in {"mesures", "diaries"} or "estacio" not in args):
        if place := re.search(r"\b(a|al|en)\s+([^?!.]+)[?!.]*$", question, re.I):
            location = re.sub(r"\s+(?:avui|demà|dema|hoy|mañana|ara|ahora)$", "", place[2].strip(), flags=re.I)
            location = re.sub(r"^(?:(?:la )?comarca (?:de|del)|(?:el )?municipi (?:de|del))\s+", "", location, flags=re.I)
            if _key(location) not in {"catalunya", "cataluna"}:
                field = "comarca" if (mode == "prediccio_comarcal" or "comarca" in text and not mode.startswith("atles")
                                      or mode in {"avisos", "uvi"} and place[1].lower() == "al") else "municipi"
                args[field] = location
    if mode in {"avisos", "uvi", "prediccio_general", "prediccio_comarcal", "mesures", "diaries", "platges", *MOUNTAIN}:
        if re.search(r"\b(?:dema|manana|tomorrow)\b", text):
            args["dia"] = (datetime.now(MADRID).date() + timedelta(days=1)).isoformat()
        elif re.search(r"\b(?:avui|hoy|today)\b", text):
            args["dia"] = datetime.now(MADRID).date().isoformat()
    if mode == "avisos":
        if phenomenon := re.search(r"\bavisos? de (vent|pluja|neu|calor)\b", text):
            args["q"] = phenomenon[1]
        if re.search(r"\b(?:ara|ahora|actualment|vigents)\b", text):
            args["actius_ara"] = True
    return args
