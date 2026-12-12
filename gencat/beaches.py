"""Public beach services, coastal safety observations and ACA annual classifications."""
import json
import re
from datetime import datetime, timezone
from functools import lru_cache
from io import BytesIO
from time import time
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from pypdf import PdfReader

from .discovery import MADRID, _download, official_url
from .text import words

SAFETY = "https://interior.gencat.cat/ca/arees_dactuacio/proteccio_civil/estatplatges/"
VIEWER = "https://interior.gencat.cat/.content/home/dadesobertes/visorplatges/index.html"
INTERIOR_API = "https://platges.interior.gencat.cat/api/"
ACA = "https://aca.gencat.cat/ca/laigua/estat-del-medi-hidric/qualitat-de-les-aiguees-de-bany/"
PLATGESCAT = "https://platgescat.aca.gencat.cat/platgescat/"
ARCHIVE = "https://analisi.transparenciacatalunya.cat/d/4baz-cjv2"
ARCHIVE_API = "https://analisi.transparenciacatalunya.cat/resource/4baz-cjv2.json"
SOURCES = {"estat": SAFETY, "serveis": VIEWER, "qualitat_anual": ACA, "qualitat_actual": PLATGESCAT}
CLASSES = {"Excel·lent", "Bona", "Suficient", "Insuficient", "Sense classificar"}
FLAGS = {"verda", "groga", "vermella"}
LIVE_FIELDS = {"bandera_font": "Bandera", "motiu_font": "MotiuBandera", "meduses_font": "Meduses",
               "estat_mar_font": "EstatMar", "transparencia_font": "TransparenciaAigua",
               "temperatura_font": "Temperatura", "mar_de_fons_font": "MarDeFons"}
ARCHIVE_FIELDS = {"bandera_font": "estat_bandera", "motiu_font": "estat_motiubandera", "meduses_font": "estat_meduses",
                  "estat_mar_font": "estat_estatmar", "transparencia_font": "estat_transparenciaaigua",
                  "temperatura_font": "estat_temperatura", "mar_de_fons_font": "estat_mardefons"}


def _key(value):
    return " ".join(words(value or ""))


def _municipal_key(value):
    return " ".join({"st": "sant", "sta": "santa"}.get(token, token) for token in words(value))


def _matches(row, municipality, query):
    if municipality and _municipal_key(municipality) not in {_municipal_key(row["municipi"]), row.get("codi_municipi")}:
        return False
    if not query:
        return True
    tokens = set(words(query)) - {"platja", "playa", "de", "la", "del"}
    return _key(query) == _key(row.get("codi_platja")) or bool(
        tokens and tokens <= set(words(row["nom"]) + words(row["municipi"])))


def _json(url, params=None):
    _, mime, body = _download(url, params=params, max_bytes=3_000_000, timeout=15)
    rows = json.loads(body) if "json" in mime else None
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Format inesperat de les dades de platges.")
    return rows


def _schedule(value):
    periods = []
    for interval in (value or "").split(";"):
        fields = interval.split(",", 3)
        if len(fields) == 4:
            start, end, days, hours = fields
            periods.append({"des_de_font": start, "fins_a_font": end,
                            "dies_setmana_iso": [int(day) for day in (days or "1234567") if day in "1234567"],
                            "franges_font": [part for part in hours.split("|") if part]})
    return periods


@lru_cache(maxsize=2)
def _directory(hour):
    records = _json(INTERIOR_API + "platges")
    rows = []
    for record in records:
        town = record["municipi"]
        lat, lon = (float(value) for value in record["Coordenades"].split(","))
        rows.append({"codi_platja": record["CodiPlatja"], "nom": record["Platja"], "municipi": town["Municipi"],
                     "codi_municipi": town["CodiMunicipi"], "costa_font": town.get("Costa"),
                     "latitud": lat, "longitud": lon, "horaris_socorrisme_font": record.get("Horaris") or None,
                     "horaris_socorrisme": _schedule(record.get("Horaris")),
                     "entorn_font": record.get("Entorn") or None, "sediment_font": record.get("Sediment") or None,
                     "longitud_arenal_font": record.get("Longitud") or None,
                     "serveis_font": {key: value for key, value in record.items() if isinstance(value, bool)}})
    return sorted(rows, key=lambda row: (_key(row["municipi"]), _key(row["nom"]), row["codi_platja"]))


def _valid(value):
    return value is not None and value not in ("", "N/A")


def _observation(record, timestamp, fields):
    values = {key: record[source] for key, source in fields.items() if _valid(record.get(source))}
    return {"observada_utc": timestamp.isoformat().replace("+00:00", "Z"), **values,
            "estat_bandera": "publicada" if values.get("bandera_font") in FLAGS else "sense_bandera_publicada"}


def _historical(day):
    select = ",".join(("codiplatja", "platja", "municipi_municipi", "municipi_codimunicipi", "estat_data",
                       *ARCHIVE_FIELDS.values()))
    records = _json(ARCHIVE_API, {"$where": f"estat_data like '{day:%d/%m/%Y}T%'", "$select": select,
                                  "$limit": 5000, "$order": "estat_data desc,:id"})
    rows = []
    for report in records:
        at = datetime.fromisoformat(f'{day.isoformat()}T{report["estat_data"].split("T", 1)[1]}')
        rows.append({"codi_platja": report["codiplatja"], "nom": report["platja"],
                     "municipi": report["municipi_municipi"], "codi_municipi": report["municipi_codimunicipi"],
                     **_observation(report, at, ARCHIVE_FIELDS)})
    return rows


def _live(day):
    reports = {}
    for report in _json(INTERIOR_API + "estats/today"):
        at = datetime.fromisoformat(report["Data"])
        if at.tzinfo is None:
            raise ValueError("El visor no ha publicat la zona horària de l’observació.")
        if at.astimezone(MADRID).date() != day:
            continue
        at = at.astimezone(timezone.utc)
        code = report["CodiPlatja"]
        if code not in reports or reports[code][0] < at:
            reports[code] = (at, _observation(report, at, LIVE_FIELDS))
    return reports


@lru_cache(maxsize=4)
def _annual_rows(url):
    _, mime, body = _download(url, pdf_max_bytes=8_000_000, timeout=16)
    if "pdf" not in mime:
        raise ValueError("L’informe de qualitat no és un PDF.")
    pdf = PdfReader(BytesIO(body))
    rows, municipality, area = [], None, None
    for page_number, page in enumerate(pdf.pages, 1):
        lines = page.extract_text(extraction_mode="layout").splitlines()
        for line in lines:
            if "Annex 1:" in line:
                area = "costanera"
            elif "Annex 2:" in line:
                area = "interior"
        if not area:
            continue
        column = next((line.lower().index("zona de bany") for line in lines
                       if "municipi" in line.lower() and "zona de bany" in line.lower()
                       and "qualitat" in line.lower()), None)
        if column is None:
            continue
        for line in lines:
            cells = re.split(r" {2,}", line[column:].strip())
            if len(cells) < 2 or cells[-1] not in CLASSES:
                continue
            municipality = line[:column].strip() or municipality
            if not municipality:
                raise ValueError("La taula de qualitat no identifica el municipi.")
            rows.append({"municipi": municipality, "nom": " ".join(cells[:-1]), "qualitat_font": cells[-1],
                         "tipus_zona": area, "pagina_pdf": page_number})
    if not rows or {row["tipus_zona"] for row in rows} != {"costanera", "interior"}:
        raise ValueError("No s’han pogut llegir els annexos de l’informe de bany.")
    return rows


@lru_cache(maxsize=2)
def _annual_report(hour):
    target, mime, body = _download(ACA, timeout=15)
    if "html" not in mime:
        raise ValueError("La guia de l’ACA no ha retornat HTML.")
    links = []
    for link in BeautifulSoup(body, "html.parser").select("a[href]"):
        title = _key(link.get_text(" ", strip=True))
        if "informe anual" in title and "aigues de bany" in title and (year := re.search(r"\b20\d{2}\b", title)):
            url = urljoin(target, link["href"])
            if official_url(url) and url.endswith(".pdf"):
                links.append((int(year[0]), url))
    if not links:
        raise ValueError("La guia de l’ACA no enllaça l’informe anual.")
    return max(links)


def lookup(mode, municipality, query, day, offset, limit):
    now = datetime.now(MADRID)
    hour = int(time()) // 3600
    base = {"mode": mode, "font": SOURCES[mode], "consultada": now.isoformat()}
    if mode == "qualitat_actual":
        return {**base, "estat": "obrir_visor_oficial", "url_consulta": PLATGESCAT,
                "lectura_mostres": "no_verificada", "resultats": []}
    if mode == "qualitat_anual":
        year, url = _annual_report(hour)
        base.update(any=year, url_consulta=url, visor_aca=PLATGESCAT, tipus_dada="classificacio_anual",
                    abast="zones_llistades_als_annexos")
        rows = [row for row in _annual_rows(url) if _matches(row, municipality, query)]
    elif day and day != now.date():
        base.update(dia=day.isoformat(), tipus_dada="observacions_arxiu", url_consulta=ARCHIVE)
        rows = [row for row in _historical(day) if _matches(row, municipality, query)]
    else:
        rows = [row for row in _directory(hour) if _matches(row, municipality, query)]
        if mode == "estat":
            observations = _live(now.date())
            base.update(dia=now.date().isoformat(), tipus_dada="observacions_avui", url_consulta=VIEWER,
                        estat_feed="amb_observacions" if observations else "sense_observacions_avui")
            rows = [{"codi_platja": row["codi_platja"], "nom": row["nom"], "municipi": row["municipi"],
                     "estat_bandera": "sense_observacio_avui",
                     **observations.get(row["codi_platja"], (None, {}))[1]} for row in rows]
    page = rows[offset:offset + limit]
    return {**base, "estat": "resultats_publicats" if page else "sense_registres_publicats", "total": len(rows),
            "resultats": page, "seguent": offset + limit if offset + limit < len(rows) else None}


def chat_args(question):
    text = _key(question)
    if re.search(r"\b(?:qualitat|calidad)\b.*\b(?:bany|bano|platja|platges|playa|playas)\b|\bplatgescat\b", text):
        mode = "qualitat_actual" if re.search(r"\b(?:ara|avui|ahora|hoy|actual|platgescat|mostres|muestras)\b", text) else "qualitat_anual"
    elif re.search(r"\b(?:platja|platges|playa|playas)\b", text) and re.search(
            r"\b(?:socorrista|socorristes|socorrisme|serveis|servicios|dutxes|duchas|accessibilitat|accesible|vigilades)\b", text):
        mode = "serveis"
    elif re.search(r"\b(?:estat de les platges|estado de las playas|platja segura|seguretat del bany|bany segur)\b", text) or (
            re.search(r"\b(?:platja|platges|playa|playas)\b", text)
            and re.search(r"\b(?:bandera|banderes|banderas|meduses|medusas|banyar|banyarse|banar|banarse)\b", text)):
        if "bandera blava" in text or "bandera azul" in text:
            mode = "serveis"
        else:
            mode = "estat"
    else:
        return None
    args = {"mode": mode}
    if mode == "estat" and (day := re.search(r"\b\d{4}-\d{2}-\d{2}\b", question)):
        args["dia"] = day[0]
    location = re.sub(r"\b(?:(?:el|dia|del)\s+)?\d{4}-\d{2}-\d{2}\b", "", question, flags=re.I).strip(" ?!.")
    beach = re.search(r"\b(?:platja|playa)\s+(?:de\s+|del\s+|d['’])?(.+)$", location, re.I)
    if beach and _key(beach[1]) not in {"segura", "avui", "hoy"}:
        args["q"] = re.sub(r"\s+(?:avui|hoy)$", "", beach[1], flags=re.I)
    elif places := list(re.finditer(r"\b(?:a|al|en)\s+([^?!.]+)", location, re.I)):
        name = re.split(r"\b(?:a|al|en)\s+", places[-1][1], flags=re.I)[-1].strip()
        if _key(name) not in {"catalunya", "cataluna"}:
            args["municipi"] = re.sub(r"\s+(?:avui|hoy)$", "", name, flags=re.I)
    return args
