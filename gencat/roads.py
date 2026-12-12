"""Read public road incidents, camera locations and SCT restriction documents."""
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree as ET

import httpx
from bs4 import BeautifulSoup

from .discovery import MADRID, _download, official_url
from .education import _town
from .text import fold, words

CIT = "https://cit.transit.gencat.cat/cit/AppJava/views/incidents.xhtml"
MAP = "https://transit.gencat.cat/ca/informacio-viaria/estat-transit/mapa-continu-mct/"
DATA = "https://www.gencat.cat/transit/opendata/"
RSS = DATA + "incidenciesRSS.xml"
GML = DATA + "incidenciesGML.xml"
CAMERAS = DATA + "cameres.xml"
TRAFFIC = "https://transit.gencat.cat/ca/informacio-viaria/professionals-transport/"
RESTRICTIONS = TRAFFIC + "mesures-especials/consulta-restriccions/"
RESTRICTION_PDFS = RESTRICTIONS + "restriccions-pdf/"
ADR = TRAFFIC + "calculador-itineraris-adr/"
LIMITS = TRAFFIC + "limitacions-fisiques-existents-a-la-xarxa-viaria-interurbana/"
ROAD = re.compile(r"\b(?:[A-Z]{1,4}\s*-\s*|AP|BV|GI|LV|TV|[ACNBLT])([0-9]{1,5}[A-Z]?)\b", re.I)
KINDS = {
    "talls": r"\b(?:(?:calcada|carretera|via|incorporacio) tallada|(?:carril|ramal) tallat|"
             r"incorporacio a [a-z]+[ -]\d+[a-z]? tallada|corte total|(?:calzada|via) cortada|carril cortado)\b",
    "accidents": r"\b(?:accident\w*|sinistre\w*|col lisio\w*)\b",
    "obres": r"\b(?:obres|obras)\b",
    "retencions": r"\b(?:retencio\w*|congestio\w*)\b",
    "meteorologia": r"\b(?:m[ea]te[eo]rolog\w*|neu|nieve|gel|pluja|vent|inunda\w*)\b",
}
VEHICLES = {
    "tots": "Tot-tipus-mercaderies",
    "general": "Mercaderies-en-general",
    "mes_de_26_t": "Mes-de-26T",
    "perilloses": "Mercaderies-perilloses",
    "especials": "TE_VE",
}
ROAD_FIELDS = {"carretera": "carretera", "pk_inici": "pk_inici", "pk_fi": "pk_fi", "causa": "causa",
               "cap_a": "cap_a", "sentit": "sentit", "descripcio": "afectacio",
               "descripcio_tipus": "tipus_publicat", "font": "organisme"}


def road_code(raw):
    match = re.fullmatch(r"([A-Z]{1,4})[\s-]*([0-9]{1,5}[A-Z]?)", raw.strip(), re.I)
    return "-".join(match.groups()).upper() if match else None


def _time(raw):
    if not raw:
        return None
    try:
        value = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    # The RSS publisher's channel timestamp uses CET or CEST, abbreviations parsed without offsets.
    if value.tzinfo is None:
        zone = raw.rsplit(" ", 1)[-1]
        if zone not in {"CET", "CEST"}:
            return None
        value = value.replace(tzinfo=timezone(timedelta(hours=2 if zone == "CEST" else 1)))
    return value.astimezone(MADRID)


def _xml(url):
    source, _, body = _download(url, max_bytes=6_000_000)
    return source, ET.fromstring(body)


def _point(node):
    coordinates = node.findtext(".//{*}Point/{*}coordinates")
    if not coordinates:
        return {}
    try:
        lon, lat = map(float, coordinates.split(","))
    except ValueError:
        return {}
    return {"latitud": lat, "longitud": lon} if -180 <= lon <= 180 and -90 <= lat <= 90 else {}


def _geographic():
    source, body = _xml(GML)
    records = {}
    if body.tag.rsplit("}", 1)[-1] != "FeatureCollection":
        raise ValueError("El feed geogràfic no ha retornat una col·lecció d’incidències.")
    for row in body.findall("./{*}featureMember/*"):
        identifier = row.findtext("{*}identificador")
        if identifier:
            records[identifier] = {**{label: text for key, label in ROAD_FIELDS.items()
                                      if (text := row.findtext("{*}" + key))}, **_point(row)}
    return source, records


def _bulletin():
    source, body = _xml(RSS)
    channel = body.find("channel")
    if channel is None:
        raise ValueError("El canal d’incidències no ha retornat un RSS vàlid.")
    return source, _time(channel.findtext("pubDate")), channel.findall("item")


def _town_key(text):
    name, comma, article = text.partition(",")
    return " ".join(words(f"{article} {name}" if comma else text))


def _matches_place(label, town):
    target = _town_key(town)
    return _town_key(label) == target or any(_town_key(segment) == target for segment in
                                             re.split(r"\s+[-–/]\s+", label))


def _pk_span(value):
    m = re.fullmatch(r"\s*([0-9]+(?:[.,][0-9]+)?)(?:\s*-\s*([0-9]+(?:[.,][0-9]+)?))?\s*", value)
    if not m:
        return None
    a, b = (float(x.replace(",", ".")) if x is not None else None for x in m.groups())
    return sorted((a, b if b is not None else a))


def _page(rows, offset, limit):
    end = offset + limit
    return {"files": rows[offset:end], "total": len(rows), "seguent": end if end < len(rows) else None}


def incidents(road, town, kind, km, offset, limit):
    with ThreadPoolExecutor(max_workers=2) as executor:
        extra = executor.submit(_geographic)
        source, timestamp, members = _bulletin()
        try:
            geographic_source, geography = extra.result()
        except (httpx.HTTPError, ET.ParseError, ValueError):
            geographic_source, geography = None, {}
    now = datetime.now(timezone.utc)
    age = int((now - timestamp).total_seconds()) if timestamp else None
    records = []
    for item in members:
        detail = item.findtext("description") or ""
        fields = [text.strip() for text in detail.split("|")]
        identifier = item.findtext("guid") or ""
        merged = geography.get(identifier, {})
        title = item.findtext("title") or ""
        route = (fields[0] if len(fields) == 5 else merged.get("carretera")) or ""
        place = fields[1] if len(fields) == 5 else ""
        if road and road_code(route) != road or town and not _matches_place(place, town):
            continue
        text = " ".join(filter(None, (title, detail, merged.get("tipus_publicat"), merged.get("afectacio"), merged.get("causa"))))
        if kind and not re.search(KINDS[kind], fold(text)):
            continue
        span = _pk_span(fields[3].removeprefix("Punt km.").strip()) if len(fields) == 5 else None
        if km is not None and (not span or not span[0] <= km <= span[1]):
            continue
        time = _time(item.findtext("pubDate"))
        records.append({**merged, "id": identifier, "carretera": route, "municipi_publicat": place,
                        "titol": title, "text_publicat": detail, "data_incident": time.isoformat() if time else None})
    records.sort(key=lambda row: (row["data_incident"] or "", row["id"]), reverse=True)
    freshness = "hora_font_no_verificada" if age is None or age < -300 else "endarrerida" if age > 1800 else "recent"
    return {**_page(records, offset, limit), "estat": "incidencies_publicades" if records else "sense_coincidencies",
            "font": source, "font_geografica": geographic_source, "portal": CIT,
            "publicada": timestamp.isoformat() if timestamp else None, "antiguitat_segons": age, "estat_feed": freshness,
            "cobertura": "incidencies_publicades_al_butlleti_SCT"}


def camera_locations(road, town, km, offset, limit):
    source, body = _xml(CAMERAS)
    if body.tag.rsplit("}", 1)[-1] != "FeatureCollection":
        raise ValueError("El directori de càmeres no ha retornat una col·lecció.")
    records = []
    for row in body.findall("./{*}featureMember/*"):
        route, place = row.findtext("{*}carretera") or "", row.findtext("{*}municipi") or ""
        if road and road_code(route) != road or town and not _matches_place(place, town):
            continue
        link = urlsplit(row.findtext("{*}link") or "")
        image = urlunsplit(link._replace(scheme="https"))
        pk = row.findtext("{*}pk")
        record = {"carretera": route, "municipi": place, "pk": pk, **_point(row),
                  "imatge": image if official_url(image) and link.hostname == "mct.gencat.cat" else None}
        if km is not None and (point := _pk_span(pk or "")):
            record["distancia_pk"] = round(abs(point[0] - km), 3)
        records.append(record)
    if km is not None:
        records.sort(key=lambda row: row.get("distancia_pk", float("inf")))
    return {**_page(records, offset, limit), "estat": "cameres_publicades" if records else "sense_coincidencies",
            "font": source, "portal": MAP, "estat_imatges": "enllacos_publicats"}


def restrictions(day, vehicle, road, offset, limit):
    source, _, body = _download(RESTRICTION_PDFS)
    soup = BeautifulSoup(body, "html.parser")
    month = f"{day.month:02d}"
    pattern = re.compile(rf"/{month}-[^/]+/Restriccions-{month}-[^/]+-{day.year}_([^/]+)\.pdf$", re.I)
    records = {}
    for anchor in soup.select("main a[href], [data-crawling=principal-body] a[href]"):
        url = urljoin(source, anchor["href"])
        path = urlsplit(url).path
        match = pattern.search(path)
        if not match or not official_url(url):
            continue
        category = next((key for key, value in VEHICLES.items() if value.casefold() == match[1].casefold()), None)
        if category and (not vehicle or category == vehicle):
            records[url] = {"titol": anchor.get_text(" ", strip=True), "tipus_vehicle": category, "url": url}
    rules = []
    _, _, body = _download(RESTRICTIONS)
    soup = BeautifulSoup(body, "html.parser")
    for anchor in soup.select("[data-crawling=principal-body] a[href]"):
        url = urljoin(RESTRICTIONS, anchor["href"])
        label = anchor.get_text(" ", strip=True)
        if urlsplit(url).hostname == "dogc.gencat.cat" and str(day.year) in label and url not in {row["url"] for row in rules}:
            rules.append({"titol": label, "url": url})
    return {**_page(list(records.values()), offset, limit), "estat": "documents_publicats" if records else "mes_no_localitzat",
            "font": source, "portal": RESTRICTIONS, "dia_consultat": day.isoformat(),
            "carretera": road, "resolucions": rules, "aplicacio_al_trajecte": "no_verificada"}


def traffic(mode, raw_road, place, kind, km, day, vehicle, offset, limit):
    road = road_code(raw_road) if raw_road else None
    if raw_road and not road or km is not None and not road:
        raise ValueError("Indica una carretera vàlida, com ara AP-7, per aplicar el filtre de punt quilomètric.")
    if mode == "restriccions":
        return restrictions(day or datetime.now(MADRID).date(), vehicle, road, offset, limit)
    options = _town(place)
    if place and len(options) != 1:
        return {"estat": "cal_municipi", "opcions": [name for name, _ in options], "font": CIT,
                "files": [], "total": 0, "seguent": None}
    town = options[0][0] if options else None
    if mode == "cameres":
        return camera_locations(road, town, km, offset, limit)
    return incidents(road, town, kind, km, offset, limit)


def chat_args(question):
    text = fold(question)
    if re.search(r"\b(?:radars?|mult[ae]s?|perm[ií]s|expedients?|avisar|comunicar|sollicitar)\b", text):
        return None
    road = ROAD.search(question)
    if not road and re.search(r"\b(?:fgc|rodalies|ferrocarril\w*|trens?|trenes?|metro)\b", text):
        return None
    if re.search(r"\b(?:adr|ximp)\b", text):
        return {"mode": "portal", "url": ADR}
    if re.search(r"\b(?:galib|galibo|limitacions fisiques|altura maxima|alcada maxima)\b", text):
        return {"mode": "portal", "url": LIMITS}
    if re.search(r"\b(?:restriccions?|restricciones?)\b", text) and re.search(
        r"\b(?:carreter\w*|transit|trafico|camions?|camion(?:es)?|mercaderi\w*|circulacio\w*)\b", text
    ):
        args = {"mode": "restriccions"}
        if road:
            args["carretera"] = road[0]
        if day := re.search(r"\b[0-9]{4}-[0-9]{2}-[0-9]{2}\b", text):
            args["dia"] = day[0]
        elif re.search(r"\b(?:dema|manana)\b", text):
            args["dia"] = (datetime.now(MADRID).date() + timedelta(days=1)).isoformat()
        if re.search(r"\b(?:perilloses|peligrosas)\b", text):
            args["vehicle"] = "perilloses"
        elif re.search(r"\b(?:mes de|mas de) 26\s*(?:t|tones|toneladas)\b", text):
            args["vehicle"] = "mes_de_26_t"
        elif re.search(r"\b(?:transports? especials?|transportes? especiales?)\b", text):
            args["vehicle"] = "especials"
        return args
    context = bool(road or re.search(r"\b(?:transit|trafico|traffic|carreter\w*|autopist\w*|autovi\w*|viari\w*)\b", text))
    if not context:
        return None
    camera = re.search(r"\b(?:cameres?|camaras?|camera)\b", text)
    activity = re.search(r"\b(?:incidenc\w*|accident\w*|retenci\w*|congesti\w*|obres|obras|tallad\w*|cortad\w*|estat|estado|transit|trafico|traffic)\b", text)
    if not (camera or activity):
        return None
    if re.search(r"\b(?:ahir|ayer|dema|manana|[0-9]{4}-[0-9]{2}-[0-9]{2})\b", text):
        return {"mode": "portal", "url": MAP}
    args = {"mode": "cameres" if camera else "incidencies"}
    if road:
        args["carretera"] = road[0]
        if point := re.search(r"\b(?:pk|km|punt quilometric)\.?\s*(\d{1,5}(?:[.,]\d+)?)\b", text):
            args["pk"] = float(point[1].replace(",", "."))
    elif re.search(r"\b(?:a|en|around|prop de)\s+\w+", text) and not re.search(r"\b(?:catalunya|cataluna)\b", text):
        args["municipi"] = question
    if not camera:
        for kind, token in (("talls", r"tallad\w*|cortad\w*"), ("accidents", r"accident\w*"),
                            ("obres", r"obres|obras"), ("retencions", r"retenci\w*|congesti\w*")):
            if re.search(rf"\b(?:{token})\b", text):
                args["tipus"] = kind
                break
    return args
