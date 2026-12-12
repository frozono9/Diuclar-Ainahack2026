"""Public ATM Barcelona fares, zoning and T-mobilitat service points."""
import json
import re
from decimal import Decimal
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from .discovery import _download, official_url
from .text import words

TMOB = "https://t-mobilitat.cat/web/t-mobilitat"
ATM = "https://www.atm.cat"
FARES = TMOB + "/nuevas-tarifas"
MAP = ATM + "/titols-tarifes/sistema-de-transport/mapa-de-la-zonificacio"
POINTS = ATM + "/ca/punts-de-venda"
CATALOGUE = ATM + "/titols-tarifes/titols-i-tarifes/titols-principals"
ROUTES = {"tarifes": FARES, "municipis": MAP, "trajecte": MAP, "punts": POINTS, "serveis": POINTS, "titols": CATALOGUE}


def _key(value):
    return " ".join(words(value))


def _names(value):
    name, _, article = value.partition(",")
    if _key(article) in {"el", "els", "la", "les", "l"}:
        return {_key(name), _key(f"{article} {name}")}
    return {_key(value)}


def _catalogue_name(heading):
    return heading.partition(" (")[0]


def _page(records, offset, limit):
    end = offset + limit
    return {"files": records[offset:end], "total": len(records), "seguent": end if end < len(records) else None}


def fares(title, zones, profile, year, offset, limit):
    source, _, body = _download(FARES, timeout=12)
    soup = BeautifulSoup(body, "html.parser")
    main = soup.select_one("#main-content")
    if main is None:
        raise ValueError("La pàgina de tarifes no ha retornat el catàleg.")
    year_match = re.search(r"\bt[íi]tols i tarifes\s+(20\d{2})\b",
                           " ".join(h.get_text(" ", strip=True) for h in main.select("h2")), re.I)
    if year_match is None:
        raise ValueError("No s’ha pogut identificar l’any de les tarifes publicades.")
    published_year = int(year_match[1])
    base = {"mode": "tarifes", "font": source, "any_publicat": published_year,
            "abast": "tarifes_integrades_publicades_atm_barcelona", "elegibilitat": "no_verificada"}
    if year is not None and year != published_year:
        return {**base, **_page([], offset, limit), "estat": "any_no_publicat"}
    records = []
    rate = re.compile(r":\s*(\d+(?:[.,]\d{1,2})?)\s*€", re.I)
    for card in main.select(".card:has(h3)"):
        heading = card.select_one("h3")
        body = card.select_one(".card-body")
        if body is None:
            continue
        name = heading.get_text(" ", strip=True)
        amounts = []
        for line in body.select("li"):
            label = line.get_text(" ", strip=True)
            if match := rate.search(label):
                n = re.search(r"\b([1-7])\s*zon[ae]s?\b", label)
                group = re.match(r"(General|Especial)\b", label, re.I)
                amounts.append({"etiqueta": label, "zones": int(n[1]) if n else None,
                                "perfil": group[1].lower() if group else None,
                                "preu_eur": format(Decimal(match[1].replace(",", ".")), ".2f")})
        if amounts:
            records.append({"titol": name, "imports": amounts})
    if not records:
        raise ValueError("La pàgina de tarifes no conté imports llegibles.")
    if title:
        needle = _key(title)
        exact = [item for item in records if _key(_catalogue_name(item["titol"])) == needle]
        records = exact if exact and not profile else [item for item in records if needle in _key(item["titol"])]
    results = []
    for item in records:
        rows = [rate for rate in item["imports"]
                if (zones is None or rate["zones"] in {None, zones}) and (profile is None or rate["perfil"] == profile)]
        if rows:
            results.append({**item, "imports": rows})
    return {**base, **_page(results, offset, limit), "estat": "tarifes_publicades" if results else "sense_coincidencies"}


def catalogue(title, offset, limit):
    source, _, body = _download(CATALOGUE, timeout=12)
    soup = BeautifulSoup(body, "html.parser")
    records = []
    for card in soup.select("#main-content .container-content:has(h3)"):
        heading = card.select_one("h3").get_text(" ", strip=True)
        anchor = card.select_one("a[href]")
        if not anchor or not official_url(url := urljoin(source, anchor["href"])):
            continue
        item = {"titol": heading, "url": url}
        if description := card.select_one("p.description"):
            item["descripcio"] = description.get_text(" ", strip=True)
        if fee := card.select_one(".preu-container"):
            item["import_publicat"] = fee.get_text(" ", strip=True)
        records.append(item)
    records = list({(item["titol"], item["url"]): item for item in records}.values())
    if not records:
        raise ValueError("No s’han pogut llegir els títols publicats.")
    if title:
        key = _key(title)
        exact = [item for item in records if _key(item["titol"]) == key]
        records = exact or [item for item in records if key in _key(item["titol"])]
    return {**_page(records, offset, limit), "mode": "titols", "font": source,
            "estat": "titols_publicats" if records else "sense_coincidencies", "elegibilitat": "no_verificada"}


def _assets(portal, *fields):
    source, _, data = _download(portal, timeout=12)
    for raw in re.findall(r"portletInstance:\s*JSON\.parse\('(\{[^\n]*?\})'\)", data.decode("utf-8")):
        config = json.loads(raw)
        if not all(config.get(field) for field in fields):
            continue
        urls = [urljoin(source, config[field]) for field in fields]
        if all(official_url(url) and urlsplit(url).hostname == "www.atm.cat"
               and urlsplit(url).path.startswith("/documents/") for url in urls):
            return source, urls
    raise ValueError("No s’han identificat les fonts de dades publicades al visor ATM.")


def _json(url):
    _, _, raw = _download(url, max_bytes=4_000_000, timeout=12)
    return json.loads(raw)


def _city(row):
    return {"municipi": row["name"], "sector_tarifari": row["fare_zone"], "comarca_publicada": row["region"]}


def zoning(mode, municipality, destination, place_pair, offset, limit):
    source, (city_url, matrix_url) = _assets(MAP, "jsonCities", "jsonIntersections")
    cities = _json(city_url)
    if not isinstance(cities, list) or not cities:
        raise ValueError("El visor no ha retornat la llista de municipis.")
    base = {"mode": mode, "font": source, "font_municipis": city_url}
    if place_pair:
        names = {name for row in cities for name in _names(row["name"])}
        possible = []
        for separator in re.finditer(r"\s+(?:fins a|hasta|i|y)\s+", place_pair, re.I):
            left = place_pair[:separator.start()].strip()
            right = place_pair[separator.end():].strip()
            if _key(left) in names and _key(right) in names:
                possible.append((left, right))
        if len(possible) != 1:
            return {**base, "estat": "municipi_no_identificat", "text_consultat": place_pair}
        municipality, destination = possible[0]
    origin = [row for row in cities if not municipality or _key(municipality) in _names(row["name"])]
    if mode == "municipis":
        return {**base, **_page([_city(row) for row in origin], offset, limit),
                "estat": "municipis_publicats" if origin else "sense_coincidencies"}
    target = [row for row in cities if _key(destination) in _names(row["name"])]
    if len(origin) != 1 or len(target) != 1:
        return {**base, "estat": "municipi_no_identificat", "origen": municipality, "desti": destination,
                "opcions_origen": [_city(row) for row in origin], "opcions_desti": [_city(row) for row in target]}
    table = _json(matrix_url)
    by_origin = next((row for row in table if row["logic_zone"] == origin[0]["logic_zone"]), {})
    zones = by_origin.get("intersect", {}).get(target[0]["logic_zone"])
    value = int(zones) if isinstance(zones, str) and re.fullmatch(r"[1-7]", zones) else None
    return {**base, "estat": "zones_publicades" if value else "combinacio_no_publicada",
            "origen": _city(origin[0]), "desti": _city(target[0]), "zones": value, "font_matriu": matrix_url,
            "abast": "matriu_municipal_del_visor_atm", "validesa_itinerari_concret": "no_verificada"}


POINT_FIELDS = {"poblacio": "municipi", "nom_operad": "operador", "direccio": "adreca", "horari": "horari_publicat",
                "tel": "telefon", "tipo_punt": "tipus", "obert": "obert_publicat", "cita": "cita_publicada",
                "observacions": "observacions", "Codi Postal": "codi_postal"}


def points(mode, municipality, service, offset, limit):
    source, (point_url, service_url) = _assets(POINTS, "filePathCa", "serveis")
    service_payload = _json(service_url)
    descriptions = {entry["id"]: entry["descripcio_ca"] for entry in service_payload["serveis"]}
    base = {"mode": mode, "font": source, "font_serveis": service_url}
    if mode == "serveis":
        listings = [{"codi": key, "nom": label} for key, label in descriptions.items()]
        return {**base, **_page(listings, offset, limit), "estat": "serveis_publicats"}
    if service and service not in descriptions:
        return {**base, **_page([], offset, limit), "estat": "servei_no_identificat", "servei": service}
    data = _json(point_url)
    if data.get("type") != "FeatureCollection" or not data.get("features"):
        raise ValueError("El mapa no ha retornat els punts esperats.")
    records = []
    for feature in data["features"]:
        raw = feature["properties"]
        if municipality and _key(municipality) not in _names(raw.get("poblacio", "")):
            continue
        active = {key: descriptions[key] for key, indicator in raw.get("serveis", {}).items()
                  if indicator == "tick.svg" and key in descriptions}
        if service and service not in active:
            continue
        item = {label: raw[key] for key, label in POINT_FIELDS.items() if raw.get(key)}
        item["serveis_publicats"] = active
        item["accessibilitat_publicada"] = [key for key, icon in raw.get("accesibilitat", {}).items() if icon == "tick.svg"]
        if (url := raw.get("URL_ARRIBAR")) and official_url(url):
            item["url_itinerari"] = url
        records.append(item)
    return {**base, **_page(records, offset, limit), "font_punts": point_url,
            "estat": "punts_publicats" if records else "sense_coincidencies",
            "obertura_en_temps_real": "no_verificada"}


def chat_args(question):
    key = _key(question)
    title = re.search(r"\b(?:t[ -](?:usual|casual|jove|familiar|grup|dia|70/90|16|verda|verde)(?:\s+fm/fn)?|bitllet senzill|billete sencillo)\b",
                      question, re.I)
    if title and re.search(r"\b(?:preu\w*|precio\w*|tarif\w*|cost\w*|val|cuesta)\b", key):
        name = title[0]
        if _key(name) in {"t 16", "t verda", "t verde"}:
            return {"mode": "titols", "titol": "T-verda" if _key(name) == "t verde" else name}
        args = {"mode": "tarifes", "titol": "Bitllet senzill" if name.lower() == "billete sencillo" else name}
        if _key(name) == "t usual" and re.search(r"\b(?:atur|desempleo|bonificada)\b", key):
            args["titol"] = "T-usual bonificada"
        if re.search(r"\bfm fn\b|\bfamilia (?:nombrosa|numerosa|monoparental)\b", key):
            if _key(name) in {"t usual", "t jove", "t 70 90"}:
                args["titol"] += " FM/FN"
            if profile := re.search(r"\b(?:general|especial)\b", key):
                args["perfil"] = profile[0]
        if zone := re.search(r"\b([1-7]) zon[ae]s?\b", key):
            args["zones"] = int(zone[1])
        if year := re.search(r"\b20\d{2}\b", key):
            args["any"] = int(year[0])
        return args
    if re.search(r"\b(?:t mobilitat|tmobilitat|atm barcelona)\b", key):
        if re.search(r"\b(?:tarifes|tarifas|preus|precios)\b", key):
            return {"mode": "tarifes"}
        if re.search(r"\b(?:titols|titulos)\b", key):
            return {"mode": "titols"}
    if re.search(r"\b(?:zones?|zonas?|sector tarifari)\b", key):
        if trip := re.search(r"\b(?:entre|des de)\s+(.+?)\s+(?:i|y|fins a|hasta)\s+(.+?)\s*[?.!]*$", question, re.I):
            if re.search(r"\b(?:atm|t mobilitat|tarifari|quantes zones|cuantas zonas)\b", key):
                return {"mode": "trajecte", "parell": question[trip.start(1):trip.end(2)]}
        if place := re.search(r"\b(?:zona tarifària de|zona tarifaria de|zona (?:té|tiene|és|es))\s+(.+?)\s*[?.!]*$", question, re.I):
            return {"mode": "municipis", "municipi": place[1]}
    if re.search(r"\b(?:t mobilitat|tmobilitat)\b", key) and re.search(r"\b(?:punts?|puntos?|oficina\w*|estanc\w*)\b", key):
        args = {"mode": "punts"}
        if place := re.search(r"\b(?:a|en)\s+([^?.!]+)\s*[?.!]*$", question, re.I):
            args["municipi"] = place[1].strip()
        return args
    return None
