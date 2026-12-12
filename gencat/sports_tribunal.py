"""Search the Tribunal Català de l’Esport's public resolution index."""
import re
from functools import lru_cache
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from .discovery import _download, official_url
from .text import clip, fold, words, STOPWORDS

TRIBUNAL = "https://esport.gencat.cat/ca/SG_Esport/consell-catala-de-lesport/tribunal-catala-de-lesport/"
ARCHIVE = TRIBUNAL + "resolucions-tribunal-catala-de-lesport/"
CASE = re.compile(r"(?<!\d)(\d{1,4})\s*/\s*(20\d{2}|\d{2})\b")
DASH_CASE = re.compile(r"^(\d{1,4})\s*[-–]\s*(20\d{2}|\d{2})$")
DASH_IN_TITLE = re.compile(r"(?<!\d)(\d{1,3})\s*[-–]\s*(20\d{2}|\d{2})\b")
INTERNAL_ID = re.compile(r"(?<!\d)(\d{4,6})\s*[,–—-]\s*\d{1,4}\s*[/–-]")
SUBJECT = re.compile(r"\b(?:tribunal catala de l['’]esport|tribunal catalan del deporte|tce)\b")
LABELS = re.compile(r"\b(abstracte?|esport\s+o\s+activitat|mat[eè]ria)\s*:\s*", re.I)
SPORT_ALIASES = {"basquet": "basquetbol", "baloncesto": "basquetbol", "basketball": "basquetbol",
                 "hockey patines": "hoquei patins"}
MATTER_ALIASES = {"disciplina esportiva": "disciplinaria", "disciplinari": "disciplinaria",
                  "disciplina": "disciplinaria", "competicio": "competitiva", "competitiu": "competitiva"}
QUERY_ALIASES = {"alienacio": "alineacio", "alineacion": "alineacio"}


def _plain(value):
    return " ".join(words(value))


def _terms(value):
    return {QUERY_ALIASES.get(token, token) for token in words(value)} - STOPWORDS


def _keys(value):
    matches = CASE.findall(value)
    if not matches:
        alternate = DASH_CASE.fullmatch(value.strip()) or (INTERNAL_ID.search(value) and DASH_IN_TITLE.search(value))
        if alternate:
            matches = [alternate.groups()]
    return {f"{int(number)}/{year[-2:]}" for number, year in matches}


def _document(url):
    parsed = urlsplit(url)
    path = parsed.path.lower()
    return (official_url(url) and parsed.hostname == "esport.gencat.cat"
            and "/tribunal_cat_esport/resolucions/" in path and path.endswith(".pdf"))


@lru_cache(maxsize=2)
def _years(day):
    _, _, body = _download(ARCHIVE, timeout=12)
    found = {}
    for link in BeautifulSoup(body, "html.parser").select("a[href]"):
        label = link.get_text(" ", strip=True)
        target = urljoin(ARCHIVE, link["href"])
        if re.fullmatch(r"20\d{2}", label) and target == ARCHIVE + label + "/":
            found[int(label)] = target
    if not found:
        raise ValueError("L’arxiu no mostra els anys publicats.")
    return found


def _next_page(soup, url, source):
    link = soup.select_one("a.seguent[href]:not(.desactivat)")
    if not link:
        return None
    target = urljoin(url, link["href"])
    parsed = urlsplit(target)
    query = parse_qs(parsed.query)
    if (not official_url(target) or parsed.hostname != "esport.gencat.cat"
            or parsed.path != urlsplit(source).path + "index.html"
            or not any(re.fullmatch(r"page[a-f0-9-]{36}", key) and len(value) == 1 and value[0].isdigit()
                       for key, value in query.items())):
        raise ValueError("La paginació de l’arxiu ha canviat.")
    return target


def _entries(soup, page, year):
    for block in soup.select("li.destacat_noticies"):
        for link in block.select("a[href]"):
            target = urljoin(page, link["href"])
            if not _document(target):
                continue
            title = link.select_one(".list-group-item-wrapper-content") or link
            headline = title.get_text(" ", strip=True)
            row = {"any": year, "titol": headline, "url": target, "font": page}
            if match := CASE.search(headline) or DASH_IN_TITLE.search(headline):
                row["expedient"] = f"{match[1]}/{match[2][-2:]}"
            if match := INTERNAL_ID.search(headline):
                row["referencia_tribunal"] = match[1]
            description = block.select_one(".descripcio")
            if description:
                text = " ".join(description.stripped_strings)
                labels = list(LABELS.finditer(text))
                for index, marker in enumerate(labels):
                    field = fold(marker[1])
                    stop = labels[index + 1].start() if index + 1 < len(labels) else len(text)
                    value = " ".join(text[marker.end():stop].split())
                    field = "materia" if field == "materia" else "esport" if field.startswith("esport") else "abstracte"
                    if value:
                        row[field] = value
            yield row


def _read_index_page(url):
    try:
        return _download(url, timeout=12)
    except httpx.TimeoutException:
        return _download(url, timeout=15)


@lru_cache(maxsize=24)
def _year(year, source, day):
    pages = set()
    records = {}
    target = source
    while target:
        if target in pages or len(pages) >= 50:
            raise ValueError("Paginació repetida o incompleta de l’arxiu.")
        pages.add(target)
        url, _, body = _read_index_page(target)
        soup = BeautifulSoup(body, "html.parser")
        batch = list(_entries(soup, url, year))
        if not batch:
            raise ValueError("La pàgina no mostra cap entrada verificable.")
        for row in batch:
            records.setdefault(row["url"], row)
        target = _next_page(soup, url, source)
    return list(records.values()), len(pages)


def lookup(mode, year, case, sport, matter, query, offset, limit, day):
    years = _years(day)
    base = {"font": ARCHIVE, "anys_publicats": sorted(years, reverse=True), "resultats": [],
            "seguent": None, "total": 0}
    if mode == "anys":
        return {**base, "estat": "anys_publicats",
                "anys": [{"any": item, "url": years[item]} for item in base["anys_publicats"]]}
    keys = _keys(case) if case else set()
    tribunal_ref = None
    if case:
        if match := INTERNAL_ID.search(case):
            tribunal_ref = match[1]
        elif case.strip().isdigit():
            tribunal_ref = case.strip()
    if len(keys) == 1 and year is None:
        suffix = next(iter(keys)).split("/")[-1]
        year = 2000 + int(suffix)
    if year is None:
        return {**base, "estat": "cal_any", "anys_consultats": []}
    if year not in years:
        return {**base, "estat": "any_no_publicat", "any": year, "anys_consultats": []}
    try:
        records, scanned_pages = _year(year, years[year], day)
    except (httpx.HTTPError, ValueError):
        return {**base, "estat": "font_no_disponible", "anys_pendents": [year], "anys_consultats": []}
    terms = _terms(query or "")
    sport_key = _plain(sport or "")
    matter_key = _plain(matter or "")
    matched = []
    for row in records:
        raw_sport = _plain(row.get("esport", ""))
        raw_matter = _plain(row.get("materia", ""))
        if (case and not (keys or tribunal_ref)
                or keys and not (keys & _keys(row.get("expedient", "")))
                or tribunal_ref and tribunal_ref != row.get("referencia_tribunal")
                or sport_key and SPORT_ALIASES.get(sport_key, sport_key) != SPORT_ALIASES.get(raw_sport, raw_sport)
                or matter_key and MATTER_ALIASES.get(matter_key, matter_key) != MATTER_ALIASES.get(raw_matter, raw_matter)
                or not terms <= _terms(" ".join(row.get(k, "") for k in ("titol", "abstracte", "esport", "materia")))):
            continue
        matched.append(row)
    result = [{**row, "abstracte": clip(row["abstracte"], 400)} if row.get("abstracte") else row
              for row in matched[offset:offset + limit]]
    return {**base, "estat": "resultats_publicats" if matched else "sense_resultats",
            "resultats": result, "total": len(matched), "anys_consultats": [year], "pagines_font": scanned_pages,
            "seguent": offset + limit if offset + limit < len(matched) else None}


def arguments(question):
    text = fold(question)
    if not SUBJECT.search(text):
        return None
    if re.search(r"\b(?:presentar|interposar|interponer|enviar|contactar|contacte|contacto|bustia|cita|"
                 r"recorrer|recurrir|impugnar|recurs contra|recurso contra)\b", text):
        return None
    result = {}
    if match := CASE.search(text) or DASH_IN_TITLE.search(text):
        internal = INTERNAL_ID.search(text)
        start = internal.start() if internal and internal.start() < match.start() < internal.end() else match.start()
        result["expedient"] = text[start:match.end()]
    elif match := re.search(r"\b(?:expedient|expediente|referencia)\s+(?:num\.?\s*)?(\d{4,6})\b", text):
        result["expedient"] = match[1]
    if match := re.search(r"(?<![/\d])\b20\d{2}\b", text):
        result["any"] = int(match[0])
    if match := re.search(r"\b(?:futbol sala|futbol|basquetbol|basquet|baloncesto|hoquei patins|patinatge)\b", text):
        result["esport"] = match[0]
    if match := re.search(r"\b(?:disciplinari[as]?|disciplina esportiva|competitiu|competitiva|electoral)\b", text):
        result["materia"] = match[0]
    if match := re.search(r'[«“"]([^»”"]+)[»”"]', question):
        result["q"] = match[1]
    elif topic := re.search(r"\bsobre (.+?)(?=\s+(?:l['’]any|de l['’]any|de|del|en|el)\s+20\d{2}\b|[?!.]*$)", text):
        result["q"] = topic[1]
    if not result and not re.search(r"\b(?:resoluci\w*|arxiu|archivo|expedient|anys|anos)\b", text):
        return None
    return result or {"mode": "anys"}
