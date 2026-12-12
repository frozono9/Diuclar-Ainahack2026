"""Read the agricultural machinery statistics and inspection directories."""
import json
import re
from datetime import date
from io import BytesIO
from pathlib import Path
from time import time
from urllib.parse import urljoin, urlsplit

import httpx
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .agriculture import BASE
from .discovery import _download, official_url
from .plant_health import MONTHS, _page, _soup, clean_title, period_from_title
from .text import fold, words

MACHINERY = BASE + "ambits/agricultura/maquinaria-agricola/"
ROMA = MACHINERY + "registres-oficials/roma/"
STATS = ROMA + "estadistica/"
ITEAF = MACHINERY + "equips-aplicacio-productes-fitosanitaris/inspeccio-equips-aplicacio-productes-fitosanitaris/estacions-iteaf/"
SOURCES = {"informes": STATS, "tractors_mensuals": STATS, "equips_inspeccio": STATS, "estacions_iteaf": ITEAF}
REPORTS = {"tractors nous mensuals": "mensual", "resums trimestrals": "trimestral", "resum anys anteriors": "anual",
           "cens de maquinaria agricola": "cens", "equips de tractaments fitosanitaris inscrits": "inspeccio"}
PROVINCES = ("Barcelona", "Girona", "Lleida", "Tarragona")


def _reports(hour):
    url, soup = _soup(STATS, hour)
    rows = []
    for heading in soup.select("main h2"):
        text = " ".join(words(heading.get_text(" ", strip=True)))
        kind = next((value for title, value in REPORTS.items() if title in text), None)
        if not kind:
            continue
        for anchor in heading.parent.select("a[href]"):
            target = urljoin(url, anchor["href"])
            if not official_url(target) or not urlsplit(target).path.lower().endswith(".pdf"):
                continue
            title = clean_title(anchor.get_text(" ", strip=True))
            row = {"tipus": kind, "titol": title, "url": target}
            if period := period_from_title(title):
                row.update(periode=period, any=int(period[:4]))
            elif match := re.search(r"(\d{2})/(\d{2})/(20\d{2})", title):
                row.update(data=date(int(match[3]), int(match[2]), int(match[1])).isoformat(), any=int(match[3]))
            elif match := re.search(r"\b(20\d{2})\b", title):
                row["any"] = int(match[1])
            if kind == "trimestral" and (match := re.search(r"\b([1-4])\w* trimestre", fold(title))):
                row["trimestre"] = int(match[1])
            rows.append(row)
    if not rows:
        raise ValueError("L'índex ROMA no mostra informes reconeixibles.")
    return rows


def _stations(kind, hour):
    url, soup = _soup(ITEAF, hour)
    sections = {"actives": "portant a terme inspeccions", "autoritzades": "autoritzades per a realitzar",
                "aeronaus": "muntats en aeronaus"}
    rows = []
    for heading in soup.select("main h2"):
        title = heading.get_text(" ", strip=True)
        key = next((key for key, fragment in sections.items() if fragment in fold(title)), None)
        if not key or kind and key != kind:
            continue
        for item in heading.parent.select("li.list-group-item"):
            anchor = item.select_one("a[href]")
            if anchor is None or not (name := clean_title(anchor.get_text(" ", strip=True))):
                continue
            href = anchor["href"]
            contact = item.get_text(" ", strip=True)
            phones = re.findall(r"\b\d{2,3}(?:\s\d{2,3}){2,4}\b", contact)
            row = {"tipus": key, "nom": name, "telefons_font": phones}
            target = urljoin(url, href)
            if href.startswith("mailto:"):
                row["correu_servei"] = href.removeprefix("mailto:")
            elif official_url(target):
                row["url"] = target
            rows.append(row)
    if not rows:
        raise ValueError("La relació d'estacions no té el format esperat.")
    return rows


def _report_pdf(report):
    _, _, data = _download(report["url"], max_bytes=7_000_000, timeout=14)
    if not data.startswith(b"%PDF"):
        raise ValueError("L'enllaç no ha retornat un PDF.")
    pdf = PdfReader(BytesIO(data))
    if not 0 < len(pdf.pages) <= 12:
        raise ValueError("El PDF no té un nombre de pàgines reconegut.")
    return pdf


def _tractors(pdf, period):
    lines = "\n".join(page.extract_text() or "" for page in pdf.pages)
    year, month = period.split("-")
    folded = " ".join(fold(lines).split())
    if ("inscripcio de tractors nous" not in folded
            or not re.search(rf"\b{MONTHS[int(month)-1]}\s+(?:de\s+)?{year}\b", folded)):
        return [], []
    prefix = "|".join(PROVINCES)
    totals = {}
    pattern = re.compile(rf"\b({prefix})[ \t]+([0-9]{{1,5}})(?=[ \t]|$)", re.I)
    for line in lines.splitlines():
        hits = list(pattern.finditer(line))
        if not hits or line[hits[-1].end():].strip():
            continue
        for hit in hits:
            province = hit[1].capitalize()
            totals.setdefault(province, set()).add(int(hit[2]))
    missing = [province for province in PROVINCES if len(totals.get(province, ())) != 1]
    rows = [{"demarcacio": province, "tractors_nous": next(iter(totals[province]))}
            for province in PROVINCES if province not in missing]
    if not missing:
        rows.append({"demarcacio": "Catalunya", "tractors_nous": sum(r["tractors_nous"] for r in rows), "calculada": True})
    return rows, missing


def _equipment(pdf, day):
    lines = "\n".join(page.extract_text(extraction_mode="layout") or "" for page in pdf.pages)
    expected = date.fromisoformat(day).strftime("%d/%m/%Y")
    if expected not in re.sub(r"\s*/\s*", "/", lines[:1000]) or "cens a" not in fold(lines[:1600]):
        return [], []
    number = r"(\d[\d.]*)"
    pattern = re.compile(rf"^\s*(\D+?)\s+{r'\s+'.join([number] * 6)}\s+(\d+[,.]\d+)\s*%\s*$")
    rows, unresolved = [], []
    for line in lines.splitlines():
        if match := pattern.fullmatch(line):
            label = match[1].strip()
            listed, young, census, current, current_or_young, pending = [
                int(value.replace(".", "")) for value in match.groups()[1:7]]
            percentage = float(match[8].replace(",", "."))
            if (listed != young + census or listed != current_or_young + pending or current > current_or_young
                    or (census and abs(100 * pending / census - percentage) > 0.02)):
                unresolved.append(label)
                continue
            rows.append({"comarca": label, "inscrits": listed, "menys_de_cinc_anys": young, "cens_inspeccio": census,
                         "inspeccio_vigent": current, "vigent_o_menys_de_cinc_anys": current_or_young,
                         "pendents": pending, "percentatge_pendent_font": percentage})
        elif re.search(r"\d+[,.]\d+\s*%\s*$", line) and (label := re.match(r"^\s*(\D+?)(?=\s+\d)", line)):
            if fold(label[1].strip()) != "percentatge":
                unresolved.append(label[1].strip())
    return rows, unresolved


def read_numeric_report(report):
    pdf = _report_pdf(report)
    if report["tipus"] == "mensual":
        records, unresolved = _tractors(pdf, report["periode"])
        return "demarcacio", records, unresolved
    records, unresolved = _equipment(pdf, report["data"])
    return "comarca", records, unresolved


def _report_evidence():
    path = Path(__file__).resolve().parents[1] / "data/roma-report-audit.json"
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def lookup(mode, kind, year, period, day, query, offset, limit):
    base = {"mode": mode, "font": SOURCES[mode]}
    hour = int(time()) // 3600
    terms = set(words(query or ""))
    if mode == "estacions_iteaf":
        return _page(base, [r for r in _stations(kind, hour) if terms <= set(words(r["nom"]))], offset, limit)
    rows = _reports(hour)
    if mode == "informes":
        evidence = _report_evidence()
        selected = [r for r in rows if (not kind or r["tipus"] == kind) and (not year or r.get("any") == year)
                    and (not period or r.get("periode") == period) and (not day or r.get("data") == day)
                    and terms <= set(words(r["titol"]))]
        selected = [{**row, "auditoria": evidence.get("informes", {}).get(row["url"], {"estat": "no_verificada"})}
                    for row in selected]
        return _page({**base, "auditoria_comprovada": evidence.get("comprovada")}, selected, offset, limit)
    subtype = "mensual" if mode == "tractors_mensuals" else "inspeccio"
    choices = [r for r in rows if r["tipus"] == subtype and (not year or r.get("any") == year)]
    selected = next((r for r in choices if (not period or r.get("periode") == period)
                     and (not day or r.get("data") == day)), None)
    base["alternatives"] = [r for r in choices if r != selected][:5]
    if not selected:
        return {**base, "estat": "edicio_no_enllacada", "resultats": [], "total": 0, "seguent": None}
    base.update(informe=selected, url_consulta=selected["url"])
    try:
        key, records, misses = read_numeric_report(selected)
    except httpx.HTTPStatusError as exc:
        return {**base, "estat": "document_no_disponible", "http_font": exc.response.status_code, "resultats": []}
    except (httpx.HTTPError, ValueError, PdfReadError, KeyError, TypeError):
        return {**base, "estat": "lectura_no_verificada", "resultats": []}
    if not records:
        return {**base, "estat": "format_no_reconegut", "resultats": []}
    result = _page({**base, "files_no_verificades": misses},
                   [r for r in records if terms <= set(words(r[key]))], offset, limit)
    return {**result, "estat": "resultat_parcial"} if misses else result


def arguments(question):
    text = fold(question)
    counts = re.search(r"\b(?:quants|quantes|nombre|total|estadistiques)\b", text)
    if (re.search(r"\b(?:tramitar|sollicitar|alta|baixa|certificat|duplicat|canvi de titular|autoritzar)\b", text)
            or not counts and re.search(r"\binscriure\b", text)):
        return None
    if re.search(r"\b(?:estacio(?:ns)? iteaf|on puc (?:fer|passar) la inspeccio|estacio d.inspeccio fitosanitaria)\b", text):
        return {"mode": "estacions_iteaf", **({"tipus": "aeronaus"} if "aeronaus" in text else {})}
    if re.search(r"\b(?:inspeccions? d.equips|equips(?: de tractaments)? fitosanitaris (?:inscrits|inspeccionats)|"
                 r"estadistiques eapf)\b", text):
        result = {"mode": "equips_inspeccio"}
        if day := re.search(r"\b20\d{2}-\d{2}-\d{2}\b", text):
            try:
                result["dia"] = date.fromisoformat(day[0]).isoformat()
            except ValueError:
                return None
        if county := re.search(r"\b(?:a|al|en)\s+([^0-9]+?)[?!.]*$", question, re.I):
            result["q"] = county[1]
        return result
    if not re.search(r"\b(?:roma|tractors? nous|maquinaria agricola)\b", text):
        return None
    if re.search(r"\b(?:les meves|meva maquinaria|meu tractor|matricula|consultar el roma)\b", text):
        return None
    if not re.search(r"\b(?:tractors? nous|inscripcions|estadistiques|informes|cens|trimestr(?:e|al)s?)\b", text):
        return None
    result = {"mode": "tractors_mensuals" if "tractors nous" in text and "trimestre" not in text else "informes"}
    if result["mode"] == "informes":
        for term, kind in (("cens", "cens"), ("trimestr", "trimestral"), ("anual", "anual")):
            if term in text:
                result["tipus"] = kind
                break
    if month := re.search(rf"\b({'|'.join(MONTHS)})\s+(?:de\s+)?(20\d{{2}})\b", text):
        result["periode"] = f"{month[2]}-{MONTHS.index(month[1])+1:02d}"
    elif year := re.search(r"\b(20\d{2})\b", text):
        result["any"] = int(year[1])
    for province in PROVINCES:
        if re.search(rf"\b{fold(province)}\b", text) and result["mode"] == "tractors_mensuals":
            result["q"] = province
            break
    return result
