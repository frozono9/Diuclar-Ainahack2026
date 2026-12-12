"""Read the OHEC's official LA-RES and EC-RES PDF registers."""
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from functools import lru_cache
from io import BytesIO
from urllib.parse import urlsplit, urlunsplit

import httpx
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from . import waste_enac, waste_rva
from .discovery import _download, official_url
from .text import fold, words

OHEC = "https://mediambient.gencat.cat/ca/05_ambits_dactuacio/empresa_i_produccio_sostenible/ohec/entitats_ha/caracteritzacio-residus-lixiviats-res/"
REGISTERS = {"laboratoris_residus": ("LA-RES", OHEC + "la-res/", "https://www.gencat.cat/mediamb/ohec/lares_CA.pdf"),
             "entitats_control_residus": ("EC-RES", OHEC + "ec-res/", "https://www.gencat.cat/mediamb/ohec/ecres_CA.pdf")}
SUBFIELDS = ("GRE", "DC", "MOS", "MOS-DC")
DATE_PATTERN = r"(\d{2})[./:](\d{2})[./:](\d{4})"
STANDARD = re.compile(r"\b(?:UNE(?:[ -]+EN)?(?:[ -]+ISO)?|EN(?:[ -]+ISO)?|ISO)\s+\d{3,6}(?:[-–]\d+)*(?![\w-])", re.I)
ANNEX_ALTERNATES = {"039-LA-RES-R": "https://www.gencat.cat/mediamb/oaec/docs/res/annexa/039laresr.pdf"}
ACCREDITOR_SEARCH = {"ENAC": waste_enac.DIRECTORY,
                     "RvA": waste_rva.REGISTER}


def _date(value):
    match = re.search(DATE_PATTERN, value)
    return date(int(match[3]), int(match[2]), int(match[1])).isoformat() if match else None


def _page_links(page, family):
    links = {}
    for ref in page.get("/Annots") or []:
        action = ref.get_object().get("/A") or {}
        if not (uri := action.get("/URI")):
            continue
        url = urlsplit(uri)
        if url.scheme == "http":
            url = url._replace(scheme="https")
        target = urlunsplit(url)
        pattern = rf"/mediamb/ohec/(\d{{1,4}}){family.lower().replace('-', '')}r?\.pdf"
        match = re.fullmatch(pattern, url.path, re.I)
        if match and official_url(target):
            links[int(match[1])] = target
    return links


def _subfield_headers(lines):
    for line in lines:
        labels = {match[0]: match.start() + len(match[0]) / 2
                  for match in re.finditer(r"\b(?:GRE|DC|MOS-DC|MOS)\b", line)}
        if set(labels) == set(SUBFIELDS):
            return labels
    raise ValueError("La taula EC-RES no identifica els subcamps.")


def _entry(match, block, annex, headers):
    row = {"codi": match["code"], "nom": match["name"].strip(),
           "edicio_annex_font": match["edition"], "data_annex_font": None}
    edition_column = match.start("edition_label")
    name_column = match.start("name") - 3
    contact_started = False
    scopes = set()
    for index, line in enumerate([match.string, *block]):
        if index:
            date_match = next((term for term in re.finditer(DATE_PATTERN, line)
                               if abs(term.start() - edition_column) <= 8), None)
            if not row["data_annex_font"]:
                row["data_annex_font"] = _date(date_match[0]) if date_match else None
            fragment_stop = min(edition_column - 3, date_match.start()) if date_match else edition_column - 3
            fragment = line[name_column:fragment_stop].strip()
            if fragment and not contact_started:
                contact_started = bool(re.search(r"https?://|www\.|@|^(?:tel\.|c/e|\d)", fragment, re.I))
                if not contact_started:
                    row["nom"] += " " + fragment
        for mark in re.finditer(r"(?<!\S)X(?!\S)", line[edition_column:]):
            position = edition_column + mark.start() + 0.5
            if not headers:
                continue
            field = min(headers, key=lambda name: abs(headers[name] - position))
            if abs(headers[field] - position) > 9:
                raise ValueError("La marca d’un subcamp no es pot atribuir.")
            scopes.add(field)
    row["nom"] = " ".join(row["nom"].split())
    if annex:
        row["annex_tecnic"] = annex
    if headers:
        row["subcamps_publicats"] = [field for field in SUBFIELDS if field in scopes]
    return row


def _read_register(content, family):
    pdf = PdfReader(BytesIO(content))
    code = rf"\d{{3}}-{family}(?:-R)?"
    line_entry = re.compile(rf"^\s*(?P<code>{code})\s+(?P<name>\S.*?)\s{{2,}}(?P<edition_label>Ed\.?\s*(?P<edition>\d+))\b")
    cover = pdf.pages[0].extract_text(extraction_mode="layout")
    revision_mark = cover.find("Revisió:")
    revised = _date("\n".join(cover[revision_mark:].splitlines()[:5])) if revision_mark != -1 else None
    expected = set(re.findall(rf"\b{code}\b", cover))
    entries, suspended = {}, {}
    suspension_heading = re.compile(r"SUSPENSIONS? TEMPORALS?", re.I)
    for number, page in enumerate(pdf.pages[1:], 2):
        lines = page.extract_text(extraction_mode="layout").splitlines()
        boundary = next((i for i, line in enumerate(lines) if suspension_heading.search(line)), len(lines))
        headings = _subfield_headers(lines) if family == "EC-RES" and any(line_entry.match(line) for line in lines) else {}
        anchors = [(i, match) for i, line in enumerate(lines[:boundary]) if (match := line_entry.match(line))]
        links = _page_links(page, family)
        for index, (start, match) in enumerate(anchors):
            end = anchors[index + 1][0] if index + 1 < len(anchors) else boundary
            block = []
            for line in lines[start + 1:end]:
                if re.search(r"Avís legal|Annex Relació Entitats Habilitades", line):
                    break
                block.append(line)
            identifier = match["code"]
            if identifier in entries:
                raise ValueError("El registre publica entrades duplicades.")
            entries[identifier] = {**_entry(match, block, links.get(int(identifier.split("-")[0])), headings),
                                   "tipus": family, "pagina_pdf": number}
        current = None
        for line in lines[boundary + 1:]:
            if re.search(r"Avís legal|Annex Relació Entitats Habilitades", line):
                break
            clean = " ".join(line.split())
            if match := re.match(rf"({code})\s+(.+)", clean):
                current = match[1]
                suspended.setdefault(current, []).append(match[2])
            elif current and clean:
                suspended[current][-1] += " " + clean
    if not entries or expected != set(entries) or not revised or suspended.keys() - entries.keys():
        raise ValueError("La portada, els avisos i la taula d’entitats no coincideixen.")
    for identifier, notices in suspended.items():
        entries[identifier]["avisos_suspensio_font"] = notices
        entries[identifier]["subcamps_suspesos"] = [
            field for field in SUBFIELDS if any(f"({field})" in item for item in notices)]
    return revised, list(entries.values())


@lru_cache(maxsize=4)
def _records(mode, day):
    family, _, pdf_url = REGISTERS[mode]
    target, mime, body = _download(pdf_url, pdf_max_bytes=4_000_000, timeout=20)
    if "application/pdf" not in mime:
        raise ValueError("L’OHEC no ha retornat el PDF del registre.")
    revised, records = _read_register(body, family)
    return target, revised, records


class AnnexMismatch(ValueError):
    """The annex identity differs from the register."""


def _read_lab_annex(body, code, edition, issued):
    pdf = PdfReader(BytesIO(body))
    page = pdf.pages[0]
    lines = page.extract_text(extraction_mode="layout").splitlines()
    header = "\n".join(lines[:15])
    parsed_edition = re.search(r"\b(?:EDICIÓ|REVISIÓ)\s*:\s*(?:Ed\.?\s*)?(\d+)", header, re.I)
    if (not re.search(rf"(?<![\w-]){re.escape(code)}(?![\w-])", header)
            or not parsed_edition or int(parsed_edition[1]) != int(edition)
            or not issued or _date(header) != issued):
        raise AnnexMismatch("L’annex no coincideix amb l’edició o el codi del registre.")
    start = next((i for i, line in enumerate(lines) if "MATRIUS" in fold(line).upper()
                  and "DETERMINACIONS" in fold(line).upper()), None)
    if start is None:
        raise ValueError("L’annex no identifica la taula de matrius.")
    heading = fold(lines[start])
    left, right = heading.index("matrius") - 13, heading.index("determinacions") - 5
    table = []
    for line in lines[start + 1:]:
        if re.match(r"\s*(?:DIRECCIO\s+TECNICA|DELEGACIONS\s+TECNIQUES|\(\*\)|\d\s+(?:correspon|les dades))", fold(line)):
            break
        table.append(line)
    matrices = " ".join(" ".join(line[left:right].split()) for line in table if line[left:right].strip())
    determinations = " ".join(" ".join(line[right:].split()) for line in table if line[right:].strip())
    if not matrices or not determinations:
        raise ValueError("La taula no mostra l’abast i les determinacions.")
    standards = list(dict.fromkeys(match[0].upper() for match in STANDARD.finditer(matrices)))
    reference = re.search(r"\bENAC\s+(?:num\.?\s*)?(\d+/LE\d+)\b", fold(determinations), re.I)
    accreditor = "ENAC"
    if not reference:
        reference = re.search(r"\bRVA\s+(?:num\.?\s*)?(L\s*\d+)\b", fold(determinations), re.I)
        accreditor = "RvA"
    result = {"pagina_annex": 1, "matrius_font": matrices, "normes_preparacio_font": standards}
    if reference:
        result.update(determinacions="annex_acreditador", organisme_acreditador=accreditor,
                      referencia_acreditacio=reference[1].upper(), cercador_acreditador=ACCREDITOR_SEARCH[accreditor])
    else:
        result.update(determinacions="text_publicat", determinacions_font=determinations)
    return result


@lru_cache(maxsize=32)
def _lab_annex(url, code, edition, issued, day):
    alternate = ANNEX_ALTERNATES.get(code)
    try:
        target, mime, body = _download(url, pdf_max_bytes=4_000_000, timeout=20)
    except httpx.HTTPStatusError as exc:
        if not alternate or exc.response.status_code not in {404, 410}:
            raise
        target, mime, body = _download(alternate, pdf_max_bytes=4_000_000, timeout=20)
    if "application/pdf" not in mime:
        raise ValueError("L’OHEC no ha retornat un document PDF.")
    return {"font_annex": target, **_read_lab_annex(body, code, edition, issued)}


def _scope_for(row, day):
    if not (url := row.get("annex_tecnic")):
        return {**row, "estat_annex": "enllac_no_publicat"}
    try:
        scope = _lab_annex(url, row["codi"], row["edicio_annex_font"], row["data_annex_font"], day)
        return {**row, "estat_annex": "verificat", "abast_annex": scope}
    except AnnexMismatch:
        return {**row, "estat_annex": "edicio_no_coincident"}
    except httpx.HTTPError:
        return {**row, "estat_annex": "font_no_disponible"}
    except (ValueError, PdfReadError, IndexError, TypeError):
        return {**row, "estat_annex": "lectura_no_verificada"}


def _with_accreditor(row, method, day):
    scope = row.get("abast_annex", {})
    reference = scope.get("referencia_acreditacio")
    if not reference:
        return row
    if scope.get("organisme_acreditador") == "ENAC":
        accredited = waste_enac.lookup(reference, day, method)
    elif reference.replace(" ", "") == "L005":
        accredited = waste_rva.lookup(day, method)
    else:
        return row
    return {**row, "abast_annex": {**scope, "abast_acreditador": accredited}}


def _scope_search(rows, method, day):
    with ThreadPoolExecutor(max_workers=5) as pool:
        detailed = list(pool.map(lambda row: _scope_for(row, day), rows))
        if not method:
            enriched = list(pool.map(lambda row: _with_accreditor(row, None, day), detailed))
            return {"annexos_cercats": len(detailed)}, enriched
    needle = " " + " ".join(words(method)) + " "
    verified, unresolved = [], []
    for row in detailed:
        scope = row.get("abast_annex", {})
        if any(needle in (" " + " ".join(words(standard)) + " ") for standard in scope.get("normes_preparacio_font", [])):
            verified.append({**row, "coincidencia_metode": "norma_preparacio"})
        elif "determinacions_font" in scope and needle in (" " + " ".join(words(scope["determinacions_font"])) + " "):
            verified.append({**row, "coincidencia_metode": "determinacio_font"})
        elif not scope or scope.get("determinacions") == "annex_acreditador":
            unresolved.append(row)
    pending = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for row in pool.map(lambda item: _with_accreditor(item, method, day), unresolved):
            if row.get("abast_annex", {}).get("abast_acreditador", {}).get("determinacions_eluats"):
                verified.append({**row, "coincidencia_metode": "determinacio_acreditador"})
                continue
            pending.append({key: row[key] for key in ("codi", "nom", "estat_annex", "annex_tecnic", "abast_annex") if key in row})
    return {"annexos_cercats": len(detailed), "metode_cercat": method, "annexos_pendents": pending}, verified


def lookup(mode, query, code, subfield, day, detail=False, method=None):
    url, revised, records = _records(mode, day)
    tokens = set(words(query)) if query else None
    rows = []
    for row in records:
        if code and row["codi"] != code.upper():
            continue
        if tokens and not tokens <= set(words(row["nom"])):
            continue
        if subfield and (subfield not in row["subcamps_publicats"] or subfield in row.get("subcamps_suspesos", [])
                         or row.get("avisos_suspensio_font") and not row.get("subcamps_suspesos")):
            continue
        rows.append(row)
    evidence = {"font_pdf": url, "revisio_font": revised}
    if detail or method:
        extra, rows = _scope_search(rows, method, day)
        evidence.update(extra)
    return evidence, rows
