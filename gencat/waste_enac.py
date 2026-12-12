"""Verify and read eluate determinations from ENAC's public accreditation annexes."""
import re
from collections import Counter
from functools import lru_cache
from io import BytesIO
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .discovery import _download, official_url
from .text import fold, words

DIRECTORY = "https://www.enac.es/entidades-acreditadas/buscador-de-acreditados"
VALIDATOR = "https://www.enac.es/web/enac/validacion-electronica"
SEARCH = "buscadoralcances_WAR_BuscadorAlcancesportlet"
VALIDATION = "ComprobarAlcance_WAR_ComprobarAlcanceportlet"
ELUATE = re.compile(r"\b(?:lixiviad[oa]s?|eluatos?|eluates?|leachates?)\b", re.I)
REVISION = r"(?:Rev\.?\s*(?:/\s*Ed\.?)?|Ed\.?)\s*:?\s*(\d+)"
SITE = re.compile(r"[A-Z][A-Z0-9]{0,5}(?:[ /;,]+[A-Z][A-Z0-9]{0,5}){0,3}")
GAP = re.compile(r" {3,}(?=\S)")
NOTE = re.compile(r"^\s*\(\s*(\d+|\*+)\s*\)\s*(\S.*?)\s*$")
MATRIX = re.compile(r"^(?:residuos(?: sólidos)?|escorias|lodos|suelos|sedimentos|lixiviados|eluatos?)(?:\s*/.+)?$", re.I)
METHOD_START = re.compile(r"^(?:PNT\b|[A-ZÁÉÍÓÚ]{1,12}[-/]\S+|C[ÓO]DIGO\s*[- ]?\s*\d)", re.I)
ALIASES = {
    "mercuri": "mercurio", "mercury": "mercurio", "hg": "mercurio",
    "arsenic": "arsenico", "plom": "plomo", "lead": "plomo", "pb": "plomo",
    "crom": "cromo", "chromium": "cromo", "cadmi": "cadmio", "cadmium": "cadmio",
    "fluorur": "fluoruros", "fluoride": "fluoruros", "chloride": "cloruros",
    "clorur": "cloruros", "sulfat": "sulfatos", "sulphate": "sulfatos", "sulfate": "sulfatos",
    "conductivitat": "conductividad", "conductivity": "conductividad",
}


def _params(portlet, column, action, **fields):
    return {"p_p_id": portlet, "p_p_lifecycle": "1", "p_p_state": "normal",
            "p_p_mode": "view", "p_p_col_id": column, "p_p_col_count": "1",
            f"_{portlet}_javax.portlet.action": action,
            **{f"_{portlet}_{key}": value for key, value in fields.items()}}


def _documents(page, base):
    for link in BeautifulSoup(page, "html.parser").find_all("a", href=True):
        target = urljoin(base, link["href"])
        path = urlsplit(target).path
        if path.startswith("/documents/7020/") and urlsplit(target).hostname == "www.enac.es" and official_url(target):
            yield link.get_text(" ", strip=True), target


def _download_annex(reference):
    _, _, results = _download(DIRECTORY, params=_params(SEARCH, "column-1", "searchURL", keywords=reference),
                              timeout=12)
    targets = set(target for label, target in _documents(results, DIRECTORY)
                  if re.match(rf"^{re.escape(reference)}\b", label, re.I))
    if len(targets) != 1:
        return None
    target, mime, body = _download(targets.pop(), pdf_max_bytes=22_000_000, timeout=20)
    if "application/pdf" not in mime:
        raise ValueError("ENAC no ha retornat el PDF de l’annex.")
    return target, body


def _identity(pdf, reference):
    header = pdf.pages[0].extract_text()
    revision = re.search(rf"\b{re.escape(reference)}\s+{REVISION}", header, re.I)
    validation = re.search(r"(?:C[oó]digo\s+(?:de\s+)?Validaci[oó]n\s+Electr[oó]nica|Electronic Validation Code)"
                           r"\s*:\s*([A-Za-z0-9]{12,32})\b", header, re.I)
    if not revision or not validation:
        raise ValueError("El PDF d’ENAC no identifica la referència, la revisió i el codi de validació.")
    return int(revision[1]), validation[1]


def _verify_annex(target, reference, revision, code):
    url, _, page = _download(VALIDATOR, params=_params(VALIDATION, "column-2", "comprobar", enac=code), timeout=12)
    rows = {}
    for row in BeautifulSoup(page, "html.parser").find_all("tr"):
        cells = row.find_all(["td", "th"], recursive=False)
        if len(cells) == 2:
            label, value = (" ".join(cell.stripped_strings) for cell in cells)
            rows[fold(label)] = value
    status = fold(rows.get("vigencia del documento", ""))
    identity = re.search(rf"\b{re.escape(reference)}\s*\(\s*{REVISION}\s*\)", rows.get("documento", ""), re.I)
    current = any(urlsplit(link).path == urlsplit(target).path for _, link in _documents(page, url))
    if not identity or int(identity[1]) != revision or status != "en vigor" or not current:
        return "fora_de_vigencia" if identity and status == "obsoleto" else "vigencia_no_verificada", url
    return "abast_publicat", url


def _locations(page):
    lines = page.extract_text(extraction_mode="layout").splitlines()
    start = next((i for i, line in enumerate(lines) if "Instalaciones donde se llevan" in line), None)
    if start is None:
        return {}
    locations = {}
    code = None
    for line in lines[start + 1:]:
        text = " ".join(line.split())
        if text.startswith(("Ensayos en ", "Índice", "Código Validación", "Electronic Validation")):
            break
        if match := re.match(r"^\s*(\S.*?) {5,}([A-Z])\s*$", line):
            code = match[2]
            locations[code] = " ".join(match[1].split())
        elif code and text:
            locations[code] += " " + text
    return locations


def _footnotes(lines):
    for index, line in enumerate(lines):
        if not (note := NOTE.match(line)):
            continue
        text = note[2]
        if not re.search(r"^lixivia\w*\s+(?:generad[oa]s?\s+)?seg[uú]n\b|^seg[uú]n\b.*12457", text, re.I):
            continue
        continuation = []
        for next_line in lines[index + 1:]:
            if not next_line.lstrip().startswith("•"):
                break
            continuation.append(next_line.strip())
        text = " ".join(" ".join([text, *continuation]).split())
        yield note[1], re.sub(r"\s*([-–])\s*", r"\1", text)


def _page_rows(lines, number):
    aligned = []
    sites = []
    for index, line in enumerate(lines):
        gaps = list(GAP.finditer(line.rstrip()))
        if not gaps:
            continue
        tail = gaps[-1]
        site = tail if tail.end() >= 85 and SITE.fullmatch(line[tail.end():].strip()) else None
        if site:
            sites.append(site.end())
            gaps = gaps[:-1]
        if gaps:
            method = gaps[-1]
            if method.end() >= 40 and line[:method.start()].strip() and (not site or site.end() - method.end() >= 12):
                aligned.append((index, method, site))
    if not aligned or not sites:
        return
    site_column = Counter(sites).most_common(1)[0][0]
    method_column = Counter(method.end() for _, method, _ in aligned
                            if method.end() < site_column - 12).most_common(1)
    if not method_column:
        return
    method_column = method_column[0][0]
    starts = []
    for index, method, site in aligned:
        if abs(method.end() - method_column) > 8 or (site and abs(site.end() - site_column) > 8):
            continue
        line = lines[index]
        left = line[:method.start()].strip()
        right = line[method.end():site.start() if site else len(line)].strip()
        starts_assay = left[0].isupper() or left.startswith("pH") or ELUATE.search(left)
        if (not left.startswith(("(", "•")) and "NORMA/PROCEDIMIENTO" not in line
                and not (re.search(r"\(\s*[≥<>]", left) and right.startswith(("UNE", "EPA", "ISO")))
                and (site or (starts_assay and METHOD_START.match(right)))):
            starts.append((index, method, site))
    footnotes = dict(_footnotes(lines))
    matrix = ""
    previous = 0
    for current, (index, method, site) in enumerate(starts):
        for line in lines[previous:index]:
            heading = " ".join(line.split())
            if MATRIX.fullmatch(heading):
                matrix = heading
        previous = index + 1
        first = lines[index]
        assay = first[:method.start()]
        if not (ELUATE.search(assay) or ELUATE.search(matrix)):
            continue
        activity = [" ".join(assay.split())]
        methods = [" ".join(first[method.end():site.start() if site else len(first)].split())]
        locations = [first[site.end():].strip()] if site else []
        end = starts[current + 1][0] if current + 1 < len(starts) else len(lines)
        for line in lines[index + 1:end]:
            if (line.lstrip().startswith(("•", "Los resultados finales", "La acreditación mantiene", "Su vigencia"))
                    or "NORMA/PROCEDIMIENTO" in line
                    or re.match(r"\s*(?:ENAC es firmante|C[oó]digo (?:de )?Validaci[oó]n|Electronic Validation Code)", line, re.I)
                    or (NOTE.match(line) and re.match(r"\s*\([^)]*\)\s*[A-Za-z]", line))):
                break
            gaps = list(GAP.finditer(line))
            if gaps and abs(gaps[-1].end() - site_column) <= 8 and SITE.fullmatch(location := line[gaps[-1].end():].strip()):
                locations.append(location)
                line = line[:gaps.pop().start()]
            cut = next((gap for gap in reversed(gaps) if abs(gap.end() - method_column) <= 8), None)
            left = " ".join(line[:cut.start() if cut else len(line)].split())
            if MATRIX.fullmatch(left):
                break
            if left:
                activity.append(left)
            if cut and (continuation := " ".join(line[cut.end():].split())):
                methods.append(continuation)
        if not locations:
            continue
        preparation = next((footnotes[key] for key in re.findall(r"\(\s*(\d+|\*+)\s*\)", assay)
                            if key in footnotes), None)
        result = {"pagina_font": number, "matriu_font": matrix or "Lixiviados",
                  "determinacio_font": " ".join(activity), "metodes_font": " ".join(methods),
                  "ubicacio_font": ", ".join(dict.fromkeys(locations))}
        if preparation:
            result["preparacio_font"] = preparation
        yield result


def _read_activities(pdf):
    for number, page in enumerate(pdf.pages, 1):
        if ELUATE.search(page.extract_text()):
            yield from _page_rows(page.extract_text(extraction_mode="layout").splitlines(), number)


@lru_cache(maxsize=24)
def _scope(reference, day):
    if not (annex := _download_annex(reference)):
        return {"estat": "annex_no_trobat", "fitxa_acreditador": DIRECTORY}
    target, body = annex
    pdf = PdfReader(BytesIO(body))
    if not 1 <= len(pdf.pages) <= 250:
        raise ValueError("L’annex d’ENAC supera el límit de pàgines.")
    revision, code = _identity(pdf, reference)
    status, validator = _verify_annex(target, reference, revision, code)
    metadata = {"font_acreditador": target, "fitxa_acreditador": DIRECTORY,
                "font_validacio": validator, "revisio_acreditador": revision}
    if status != "abast_publicat":
        return {**metadata, "estat": status}
    published = list(_read_activities(pdf))
    locations = _locations(pdf.pages[0])
    for row in published:
        sites = re.findall(r"\b[A-Z]\b", row["ubicacio_font"])
        if listed := [locations[site] for site in sites if site in locations]:
            row["instal_lacions_font"] = listed
    return {**metadata, "estat": "abast_publicat" if published else "lectura_no_verificada",
            "determinacions_eluats": published}


def lookup(reference, day, method):
    if not re.fullmatch(r"\d{1,6}/LE\d{1,6}", reference):
        return {"estat": "referencia_no_verificada", "fitxa_acreditador": DIRECTORY}
    try:
        scope = _scope(reference, day)
    except httpx.HTTPError:
        return {"estat": "font_no_disponible", "fitxa_acreditador": DIRECTORY}
    except (ValueError, PdfReadError, IndexError, TypeError):
        return {"estat": "lectura_no_verificada", "fitxa_acreditador": DIRECTORY}
    if not method or scope["estat"] != "abast_publicat":
        return scope
    term = " ".join(words(method))
    needle = f" {ALIASES.get(term, term)} "
    matches = [row for row in scope["determinacions_eluats"] if needle in
               (" " + " ".join(words(row["determinacio_font"] + " " + row["metodes_font"])) + " ")]
    return {**scope, "determinacions_eluats": matches}
