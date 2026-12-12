"""European Commission Safety Gate reports linked by the Catalan Consumer Agency."""
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.parse import urlsplit
from xml.etree import ElementTree

import httpx

from .discovery import _download
from .text import words

PORTAL = "https://ec.europa.eu/safety-gate-alerts/screen/webReport"
BASE = "https://ec.europa.eu/safety-gate-alerts"
INDEX = BASE + "/api/download/weeklyReport/list/xml/"
ATTRIBUTION = (
    "Alerts from the Rapid Alert System for dangerous non-food products, published free of charge "
    "on the Safety Gate website (https://ec.europa.eu/safety-gate-alerts) © European Union, 2005 – 2026"
)
DISCLAIMER = "https://api.tech.ec.europa.eu/justools-content/buckets/saga/folder/menu/filename/New_disclaimer_EN.pdf"
REPORT_PATH = r"/safety-gate-alerts/api/download/weeklyReport/detail/xml/\d+"
ALERT_PATH = r"/safety-gate-alerts/screen/webReport/alertDetail/-?\d+"
FIELDS = {
    "caseNumber": "referencia", "product": "producte", "brand": "marca", "name": "nom_comercial",
    "type_numberOfModel": "model", "batchNumber": "lot", "barcode": "codi_barres", "category": "categoria",
    "riskType": "tipus_risc", "danger": "risc_publicat", "measures": "mesures_publicades",
    "description": "descripcio", "notifyingCountry": "pais_notificador", "countryOfOrigin": "pais_origen",
    "level": "nivell_risc", "companyRecallCode": "codi_retirada", "productionDates": "dates_produccio",
    "URLrecall": "enllac_retirada_publicat",
}


def _url(url, path):
    parts = urlsplit(url)
    return (parts.scheme == "https" and parts.netloc == "ec.europa.eu"
            and bool(re.fullmatch(path, parts.path)) and not parts.fragment)


def _xml(url):
    source, mime, body = _download(url, max_bytes=4_000_000, timeout=14)
    if "xml" not in mime.casefold() or b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper():
        raise ValueError("El document de Safety Gate no és l’XML esperat.")
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError as error:
        raise ValueError("No s’ha pogut llegir l’XML de Safety Gate.") from error
    if root.tag != "Safety-Gate":
        raise ValueError("El document de Safety Gate no té l’estructura esperada.")
    return source, root


def _date(value, pattern):
    if value:
        try:
            return datetime.strptime(value, pattern).date().isoformat()
        except ValueError:
            pass
    return None


def _reports(language):
    source, root = _xml(INDEX + language)
    records = []
    for item in root.findall("weeklyReport"):
        ref = item.findtext("reference", "")
        match = re.fullmatch(r"Report-(\d{4})-(\d{1,3})", ref)
        url = item.findtext("URL", "").strip()
        published = _date(item.findtext("publicationDate"), "%d/%m/%Y")
        if match and _url(url, REPORT_PATH) and published:
            year, week = map(int, match.groups())
            records.append({"referencia": ref, "any": year, "setmana": week, "data_publicacio": published, "url": url})
    if not records:
        raise ValueError("Safety Gate no ha retornat informes llegibles.")
    records.sort(key=lambda row: (row["data_publicacio"], row["any"], row["setmana"]), reverse=True)
    return source, records


def _alerts(report, language):
    try:
        url, root = _xml(report["url"])
        year = int(root.findtext("report_year", "0"))
        week = int(root.findtext("report_week", "0"))
        if not _url(url, REPORT_PATH) or (year, week) != (report["any"], report["setmana"]):
            raise ValueError("L’identificador de l’informe no coincideix.")
        if root.findtext("report_language") != language:
            raise ValueError("L’informe no ha retornat l’idioma publicat.")
        alerts = []
        for item in root.findall("notifications"):
            row = {label: value.strip() for tag, label in FIELDS.items() if (value := item.findtext(tag, "")).strip()}
            detail = item.findtext("reference", "").strip()
            if not row.get("referencia") or not _url(detail, ALERT_PATH):
                continue
            row.update(titol=row.get("producte") or row.get("nom_comercial") or row.get("categoria") or row["referencia"],
                       url=detail, informe=report["referencia"], font=report["url"])
            if published := _date(item.findtext("publicationDate"), "%d-%m-%Y"):
                row["data_publicacio"] = published
            alerts.append(row)
        return alerts, None
    except (httpx.HTTPError, ValueError):
        return [], report["referencia"]


def _terms(*texts):
    return set(words(" ".join(value or "" for value in texts)))


def search(kind, year, week, query, country, risk, page, offset, limit, language):
    index, reports = _reports(language)
    selection = [row for row in reports if (year is None or row["any"] == year)
                 and (week is None or row["setmana"] == week)]
    base = {"font": index, "portal": PORTAL, "atribucio": ATTRIBUTION, "condicions_reutilitzacio": DISCLAIMER,
            "idioma_font": language,
            "tipus": kind, "any": year, "setmana": week}
    if language != "en":
        base["nota_idioma"] = "Traducció automàtica de la Comissió Europea. Preval la versió anglesa."
    if kind == "informes_safety_gate":
        end = offset + limit
        return {**base, "files": selection[offset:end], "total": len(selection),
                "estat": "informes_publicats" if selection else "sense_informes_publicats",
                "seguent": end if end < len(selection) else None}
    # Search in groups of four weekly reports. An unfiltered request shows the newest report.
    group_size = 4 if query or country or risk else 1
    start = (page - 1) * group_size
    current = selection[start:start + group_size]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda report: _alerts(report, language), current))
    matching = []
    unavailable = []
    for records, issue in results:
        if issue:
            unavailable.append(issue)
        for row in records:
            if (_terms(query) <= _terms(*(row.get(field) for field in FIELDS.values()))
                    and _terms(country) <= _terms(row.get("pais_notificador"))
                    and _terms(risk) <= _terms(row.get("tipus_risc"), row.get("nivell_risc"))):
                matching.append(row)
    end = offset + limit
    status = "informes_parcialment_disponibles" if unavailable else "avisos_publicats"
    if current and len(unavailable) == len(current):
        status = "informes_no_disponibles"
    elif not unavailable and not matching:
        status = "sense_coincidencies_als_informes" if current else "sense_informes_publicats"
    return {**base, "estat": status, "files": matching[offset:end], "total": len(matching),
            "seguent": end if end < len(matching) else None, "pagina": page,
            "pagina_seguent": page + 1 if start + group_size < len(selection) else None,
            "informes_consultats": [row["referencia"] for row in current if row["referencia"] not in unavailable],
            "informes_no_disponibles": unavailable, "abast": "alertes_publiques_dels_informes_consultats"}
