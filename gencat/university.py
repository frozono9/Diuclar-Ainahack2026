"""University offers, first-round cutoffs and publisher-listed assignment PDFs."""
import re
from functools import lru_cache
from io import BytesIO
from time import time
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from pypdf import PdfReader

from .discovery import _download, read_page
from .sports import rows
from .text import fold, words

PORTAL = "https://universitats.gencat.cat/ca/preinscripcions/"
MARKS = PORTAL + "notes-tall"
CALENDAR = PORTAL + "calendari/index.html"
ASSIGNMENT = PORTAL + "assignacio-places/"
ACCESS = "https://accesuniversitat.gencat.cat/"
DATA = "https://analisi.transparenciacatalunya.cat/resource/"
UNIVERSITY = re.compile(r"\b(?:UPC|UAB|UB|UPF|UdG|UdL|URV|UVic-UCC|UOC|URL|UAO|UIC|UVic)\b", re.I)
GRADE = re.compile(r"(?<!\S)(?:\d{1,2}[,.]\d{3}|[-–—]+)(?!\S)")


def university_route(question):
    text = " ".join(words(question))
    if re.search(r"\b(?:not[ae]s? de tall|notas? de corte|cut off marks?)\b", text):
        return MARKS
    if re.search(r"\b(?:preinscripcio universitaria|preinscripcion universitaria|acces a la universitat|"
                 r"assignacio universitaria|portal d acces a la universitat)\b", text):
        return PORTAL
    return None


def _documents():
    source, _, content = _download(MARKS)
    soup = BeautifulSoup(content, "html.parser")
    documents = {}
    for anchor in soup.select("a[href]"):
        title = anchor.get_text(" ", strip=True)
        url = urljoin(source, anchor["href"])
        if urlsplit(url).hostname != "universitats.gencat.cat" or not urlsplit(url).path.lower().endswith(".pdf"):
            continue
        match = re.search(r"(\d+)a assignaci[oó]\s*\((\d{2}/\d{2}/(20\d{2}))\)\.\s*(.+?)\s+(20\d{2})", title, re.I)
        if "quadre comparatiu" in fold(title):
            comparison = re.search(r"\b(juny|setembre|master).*?\b(20\d{2})\b", fold(title))
            if comparison:
                documents.setdefault(url, {"titol": title, "url": url, "any": int(comparison[2]),
                                           "convocatoria": comparison[1], "tipus": "comparatiu"})
        if match and match[3] == match[5]:
            edition = fold(match[4])
            round_group = "master" if "master" in edition else edition
            if round_group in {"juny", "setembre", "master"}:
                documents.setdefault(url, {"titol": title, "url": url, "any": int(match[3]),
                                           "convocatoria": round_group, "assignacio": int(match[1]), "data": match[2]})
    return list(documents.values())


@lru_cache(maxsize=24)
def _transcribe(url, group, hour):
    _, _, content = _download(url, max_bytes=8_000_000)
    document = PdfReader(BytesIO(content))
    entries = []
    rejected = 0
    for n, page in enumerate(document.pages, 1):
        lines = page.extract_text(extraction_mode="layout").splitlines()
        headings = []
        if group != "master":
            for line in lines:
                labels = r"Nota de tall -|Més grans de|Titulats" if group == "setembre" else r"PAU /|Més grans de|Titulats"
                if "Titulats" in line:
                    headings = [m.start() + len(m[0]) / 2 for m in re.finditer(labels, line)]
                    if len(headings) == 4:
                        break
        current = None
        for line in lines:
            parts = re.match(r"^\s*(\d{5})\s{2,}(.*?)\s{2,}([A-Za-z][A-Za-z0-9-]{1,14}(?: / [A-Za-z][A-Za-z0-9-]{1,14})*(?: /)?)\s{2,}(.*?)\s*$", line)
            if parts:
                code, title, university, remainder = parts.groups()
                cells = list(GRADE.finditer(remainder))
                grades = {}
                profiles = (("pau_cfgs_juny_o_anterior", "pau_cfgs_setembre_any", "majors_25", "titulats")
                            if group == "setembre" else ("pau_cfgs", "majors_25", "titulats", "majors_45"))
                if group == "master" and len(cells) == 1:
                    grades["titulacio_universitaria"] = cells[0][0]
                elif len(cells) == 4:
                    grades = dict(zip(profiles, (m[0] for m in cells), strict=True))
                elif len(headings) == 4:
                    for cell in cells:
                        center = parts.start(4) + cell.start() + len(cell[0]) / 2
                        closest = min(range(4), key=lambda i: abs(headings[i] - center))
                        if abs(headings[closest] - center) <= 8:
                            grades[profiles[closest]] = cell[0]
                current = {"codi": code, "titol": title, "universitat": university,
                           "notes": {k: v.replace(",", ".") for k, v in grades.items() if v[0].isdigit()}, "pagina": n}
                entries.append(current)
            elif re.match(r"^\s*\d{5}\s+", line):
                rejected += 1
                current = None
            elif current:
                continuation = line.strip()
                if (continuation and line.startswith("         ") and not re.search(r"\s{2,}", continuation)
                        and (continuation.startswith("(") or not current["titol"].endswith(")") and continuation.endswith(")"))):
                    current["titol"] += " " + continuation
                current = None
    return entries, rejected


def assignments(year, group, number, query, university, place, code, offset, limit):
    published = _documents()
    available = [d for d in published if (not year or d["any"] == year)
                 and (not group or d["convocatoria"] == group)]
    selected = [d for d in available if number and d.get("assignacio") == number]
    base = {"font": MARKS, "mode": "assignacions", "documents": available, "files": [], "seguent": None}
    if not selected:
        return {**base, "estat": "assignacio_no_publicada" if number or not available else "documents_publicats"}
    if len(selected) > 1:
        return {**base, "estat": "cal_convocatoria", "documents": selected}
    document = selected[0]
    records, rejected = _transcribe(document["url"], document["convocatoria"], int(time() // 3600))
    terms = set(words(query or ""))
    city = set(words(place or ""))
    results = [row for row in records if (not code or row["codi"].lstrip("0") == code.lstrip("0"))
               and (not university or fold(university) in {fold(part) for part in row["universitat"].split(" / ")})
               and terms | city <= set(words(row["titol"]))]
    end = offset + limit
    state = "resultats_publicats" if results else "sense_resultats" if records else "format_no_reconegut"
    return {**base, "estat": state, "document": document, "files": results[offset:end],
            "total": len(results), "files_pdf_no_estructurades": rejected, "seguent": end if end < len(results) else None}


def first_round(query, university, place, code, year, offset, limit):
    historic = year == 2022
    if university:
        canonical = {name.casefold(): name for name in ("UPC", "UAB", "UB", "UPF", "UdG", "UdL", "URV",
                                                        "UVic-UCC", "UOC", "URL", "UAO", "UIC", "UVic")}
        university = canonical.get(university.casefold(), university)
    source = DATA + ("bvmc-igg6" if historic else "usyn-hngc") + ".json"
    filters = {}
    for value, modern, legacy in [(university, "sigles_universitat_responsable", "sigles_universitat"),
                                  (place, "municipi", "poblaci"), (code, "codi_oferta", "codi")]:
        if value:
            filters[legacy if historic else modern] = value
    if query:
        filters["$q"] = query
    if not year:
        _, latest = rows(source, **{"$select": "any", "$order": "any DESC", "$limit": 1})
        if latest:
            year = int(latest[0]["any"])
    if year:
        filters["any"] = str(year)
    key = "codi" if historic else "codi_oferta"
    url, data = rows(source, **filters, **{"$order": key + ",:id", "$offset": offset, "$limit": limit + 1})
    return {"mode": "primera_assignacio", "estat": "resultats_publicats" if data else "sense_resultats",
            "font": source, "portal": MARKS, "url_consulta": url, "any": year, "convocatoria": "juny",
            "places": "publicades_per_l_oferta", "files": data[:limit],
            "seguent": offset + limit if len(data) > limit else None}


def admission_calendar(year, group):
    url, _, body = _download(CALENDAR)
    soup = BeautifulSoup(body, "html.parser")
    editions = []
    for heading in soup.select("h2"):
        title = heading.get_text(" ", strip=True)
        match = re.search(r"\b(juny|setembre)\s+(20\d{2})\b", title)
        if not match:
            continue
        milestones = []
        for li in heading.parent.select("li"):
            if not (caption := li.find("strong")):
                continue
            step = caption.get_text(" ", strip=True)
            caption.extract()
            milestones.append({"fase": step, "termini": li.get_text(" ", strip=True)})
        editions.append({"convocatoria": match[1], "any": int(match[2]), "fases": milestones})
    if not editions:
        raise ValueError("No s’ha reconegut el calendari.")
    selected = [e for e in editions if (not year or e["any"] == year) and (not group or e["convocatoria"] == group)]
    return {"mode": "calendari", "estat": "calendari_publicat" if selected else "calendari_no_publicat",
            "font": url, "anys_publicats": sorted({e["any"] for e in editions}),
            "files": selected, "portal": ACCESS, "access_personal": "execucio_no_verificada"}


def access_guidance():
    page = read_page(ASSIGNMENT, "resultats Portal d’Accés assignació reclamació")
    return {"mode": "acces", "estat": page["estat"], "font": ASSIGNMENT, "portal": ACCESS,
            "access_personal": "execucio_no_verificada", "files": [], "extractes": page["extractes"]}


def chat_args(question, target):
    text = fold(question)
    args = {"mode": "primera_assignacio" if target == MARKS else "calendari", "limit": 6}
    if year := re.search(r"\b20\d{2}\b", text):
        args["any"] = int(year[0])
    if target == PORTAL and re.search(r"\b(?:resultats?|resultados?|la meva|estat|estado|reclamacio|consultar si)\b", text):
        return {"mode": "acces"}
    group = "master" if re.search(r"\bmaster\b.*\b(?:professorat|profesorado)\b", text) else next(
        (key for key in ("setembre", "juny") if key in text), None)
    if not group and "septiembre" in text:
        group = "setembre"
    if group:
        args["convocatoria"] = group
    round_match = re.search(r"\b(\d)(?:a|ª|ra|na|r|n)?\s+assignaci[oó]n?\b", text)
    ordinal = re.search(r"\b(primer[ao]?|segon[ao]?|segund[ao]|tercer[ao]?|quart[ao]?|cuart[ao])\s+assignaci[oó]n?\b", text)
    ordinal_round = None
    if ordinal:
        ordinal_round = {"prim": 1, "sego": 2, "segu": 2, "terc": 3, "quar": 4, "cuar": 4}[ordinal[1][:4]]
    number = int(round_match[1]) if round_match else ordinal_round
    if target == MARKS and (number or group in {"setembre", "master"}):
        args["mode"] = "assignacions"
        if number:
            args["assignacio"] = number
        args.setdefault("convocatoria", "juny")
        if number == 1 and args["convocatoria"] == "juny" and args.get("any", 2026) <= 2025:
            args["mode"] = "primera_assignacio"
    if target == MARKS:
        for match in re.finditer(r"\b(?:a|en)\s+([A-ZÀ-Ü][^?,.]*?)(?=\s+(?:el|per al|del|juny|setembre|20\d{2})\b|[?,.]|$)",
                                 question):
            candidate = match[1].strip()
            if not UNIVERSITY.search(candidate):
                args["municipi"] = candidate
                break
        if institution := UNIVERSITY.search(question):
            args["universitat"] = institution[0]
        if identifier := re.search(r"\bcodi\s+(\d+)\b", text):
            args["codi"] = identifier[1]
        elif degree := re.search(r"\b(?:nota(?:s|es)? de (?:tall|corte))\s+(?:d[e’']\s*|del\s+|per a\s+)(.+)", question, re.I):
            terms = re.split(r"\b(?:a la|de la|en la|a l[’']|de l[’']|a |en |per al|assignaci[oó]|juny|setembre)\s*"
                             r"|\b(?:20\d{2}|[1-9](?:a|ª|ra|na))\b", degree[1], maxsplit=1, flags=re.I)[0]
            terms = UNIVERSITY.sub("", terms)
            terms = re.sub(r"\b(?:primera|segona|segunda|tercera|quarta|cuarta)\s*$", "", terms, flags=re.I)
            terms = terms.strip(" ’'-.,?")
            if terms:
                args["q"] = terms
    return args
