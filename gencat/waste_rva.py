"""Read explicit eluate determinations in the RvA scope referenced by LA-RES."""
import re
from collections import Counter
from datetime import date, timedelta
from functools import lru_cache
from io import BytesIO
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .discovery import _download, official_url
from .text import words

REGISTER = "https://www.rva.nl/en/alle-geaccrediteerden/l005/"
SCOPE_PATH = "/wp-content/uploads/scopes_files/home/rva-ftp/L005-sce.pdf"
IDENTITY = r"Registration number:\s*L\s*005\b"
VALIDITY = r"This annex is valid from:\s*(\d{2}-\d{2}-\d{4})\s+to\s+(\d{2}-\d{2}-\d{4})"
ROW_START = re.compile(r"^\s*(\d+|[a-z])\.\s{2,}")
ROW_COLUMNS = re.compile(r"^\s*(\d+|[a-z])\. {2,}(\S.*?) {2,}(\S.*?) {2,}(\S.*?) {2,}([A-Z]{2})\s*$")
PARAMETER_ALIASES = {
    "mercuri": "mercury", "mercurio": "mercury", "hg": "mercury",
    "arsenic": "arsenic", "arsenico": "arsenic",
    "plom": "lead", "plomo": "lead", "pb": "lead",
    "crom": "chromium", "cromo": "chromium",
    "fluorur": "fluoride", "fluoruro": "fluoride",
    "cianur": "cyanide", "cianuro": "cyanide",
    "conductivitat": "conductivity", "conductividad": "conductivity",
    "cadmi": "cadmium", "cadmio": "cadmium",
    "sulfat": "sulphate", "sulfato": "sulphate", "sulfate": "sulphate",
    "clorur": "chloride", "cloruro": "chloride",
}


def _scope_link(page):
    for link in BeautifulSoup(page, "html.parser").find_all("a", href=True):
        target = urljoin(REGISTER, link["href"])
        parsed = urlsplit(target)
        if parsed.hostname == "www.rva.nl" and parsed.path == SCOPE_PATH and official_url(target):
            return target
    raise ValueError("L’RvA no enllaça l’abast en anglès.")


def _activities(lines, page):
    columns = Counter(tuple(m.start(i) for i in (2, 3, 4, 5))
                      for line in lines if (m := ROW_COLUMNS.match(line)))
    if not columns:
        return
    matrix_start, activity, reference, location = columns.most_common(1)[0][0]
    # The linked PDF centres some cells vertically, while the pypdf layout
    # groups the first text from each column on the numbered row.
    for start, line in enumerate(lines):
        if not (number := ROW_START.match(line)):
            continue
        matches = [line]
        for following in lines[start + 1:]:
            indent = len(following) - len(following.lstrip())
            if not following.strip() or not any(abs(indent - column) <= 1
                                                for column in (matrix_start, activity, reference)):
                break
            matches.append(following)
        matrix = " ".join(part for line in matches if (part := line[number.end():activity - 2].strip()))
        if not re.search(r"\b(?:eluates?|leachates?)\b", matrix, re.I):
            continue
        text = " ".join(part for line in matches if (part := line[activity - 2:reference - 2].strip()))
        methods = " ".join(part for line in matches if (part := line[reference - 2:location - 2].strip()))
        site = matches[0][location - 2:].strip()
        if text and re.match(r"(?:MP|MA)-\d{5}-NL\b", methods) and re.fullmatch(r"[A-Z]{2}", site):
            yield {"fila_font": number[1], "pagina_font": page, "matriu_font": matrix,
                   "determinacio_font": text, "metodes_font": methods, "ubicacio_font": site}


def _read_scope(body, target, day):
    pdf = PdfReader(BytesIO(body))
    if not 1 <= len(pdf.pages) <= 100:
        raise ValueError("Abast RvA fora dels límits de lectura.")
    pages = [page.extract_text(extraction_mode="layout").splitlines() for page in pdf.pages]
    header = "\n".join(pages[0][:16])
    validity = re.search(VALIDITY, header, re.I)
    if not validity or not re.search(IDENTITY, header) or not re.search(r"\bAL-West B\.\s*V\.", header):
        raise ValueError("L’annex RvA no coincideix amb L 005 i AL-West.")
    start, end = (date.fromisoformat("-".join(reversed(value.split("-")))) for value in validity.groups())
    today = date(1970, 1, 1) + timedelta(days=day)
    metadata = {"font_acreditador": target, "fitxa_acreditador": REGISTER,
                "valid_des_de": start.isoformat(), "valid_fins": end.isoformat()}
    if not start <= today <= end:
        return {**metadata, "estat": "fora_de_vigencia"}
    activities = [row for page, lines in enumerate(pages, 1) for row in _activities(lines, page)]
    if not activities:
        raise ValueError("L’annex RvA no mostra files llegibles per a eluats.")
    flexible = [page for page, lines in enumerate(pages, 1)
                if any("water" in line.casefold() and "leachate" in line.casefold() for line in lines)
                and any("flexible scope" in line.casefold() for line in lines)]
    return {**metadata, "estat": "abast_publicat",
            "determinacions_eluats": activities, "pagines_abast_flexible": flexible}


@lru_cache(maxsize=8)
def _live_scope(day):
    _, _, page = _download(REGISTER, timeout=12)
    target, mime, body = _download(_scope_link(page), pdf_max_bytes=4_000_000, timeout=15)
    if "application/pdf" not in mime:
        raise ValueError("L’RvA no ha retornat un PDF.")
    return _read_scope(body, target, day)


def lookup(day, method):
    try:
        scope = _live_scope(day)
    except httpx.HTTPError:
        return {"estat": "font_no_disponible", "fitxa_acreditador": REGISTER}
    except (ValueError, PdfReadError, IndexError, TypeError):
        return {"estat": "lectura_no_verificada", "fitxa_acreditador": REGISTER}
    if not method or scope["estat"] != "abast_publicat":
        return scope
    term = " ".join(words(method))
    needle = f" {PARAMETER_ALIASES.get(term, term)} "
    matches = []
    for row in scope["determinacions_eluats"]:
        text = row["determinacio_font"]
        if re.fullmatch(r"(?:eluates?|leachates?)", row["matriu_font"], re.I):
            text += " " + row["metodes_font"]
        if needle in (" " + " ".join(words(text)) + " "):
            matches.append(row)
    return {**scope, "determinacions_eluats": matches}
