"""Public EMAS registrations and certification catalogues published by the Generalitat."""
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from functools import lru_cache
from io import BytesIO
from time import time
from urllib.parse import urljoin, urlsplit

import httpx
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .discovery import _download, official_url
from .environmental_assessment import _get
from .text import fold, words

BASE = "https://mediambient.gencat.cat/ca/05_ambits_dactuacio/empresa_i_produccio_sostenible/"
LABELS = BASE + "ecoproductes_i_ecoserveis/etiquetatge_ecologic_i_declaracions_ambientals_de_producte/"
EMAS_HOME = BASE + "sistemes-gestio/sistemes-gestio-ambiental/emas/"
EMAS = EMAS_HOME + "Organitzacions-registrades-i-declaracions-ambientals/"
ECOLABEL = LABELS + "etiqueta_ecologica_de_la_ue/"
DISTINTIU = LABELS + "distintiu_de_garantia_de_qualitat_ambiental/"
REPOSITORY = "https://mediambient.repositori.gencat.cat/handle/20.500.14343/3201"
ECO_CATALOGUE = ECOLABEL + "productes_i_serveis_amb_letiqueta/"
SCHEMES = {"ecolabel": ECOLABEL, "distintiu": DISTINTIU}
SOURCES = {"emas": EMAS, "ecolabel": ECO_CATALOGUE, "distintiu": DISTINTIU}
SOURCES["referencies_ecolabel"] = ECO_CATALOGUE
GROUP = re.compile(r"^(\d{3})\s*[–-]\s*(\S.+)$")
EMAS_ID = re.compile(r"ES-CAT-\d{6}", re.I)
ECO_ID = re.compile(r"ES-CAT\s*/\s*(\d{3})\s*/\s*(\d{3})", re.I)
MONTH = r"gener|febrer|març|abril|maig|juny|juliol|agost|setembre|octubre|novembre|desembre"
COVER_MONTH = re.compile(r"\b(" + MONTH + r")\b.*\b(20\d{2})\b", re.I)
MONTHS = MONTH.split("|")


def _plain(node):
    return " ".join(node.get_text(" ", strip=True).split())


def _key(value):
    return " ".join(words(value or ""))


def _url(base, href):
    link = urljoin(base, href)
    if link.startswith("http://"):
        link = "https://" + link[7:]
    return link if official_url(link) else None


def _index(base, main):
    return [(url, _plain(link).split(" (Obre en ")[0]) for link in main.select("a[href]")
            if (url := _url(base, link["href"]))]


def _emas_section(url):
    source, soup = _get(url)
    records = []
    for card in soup.select("main .destacat_noticies_cont"):
        title = card.find("p", recursive=False)
        detail = card.select_one(".descripcio")
        if title is None or detail is None:
            continue
        registration = EMAS_ID.search(_plain(detail))
        if not registration:
            continue
        fields = {}
        for term in detail.select("strong"):
            fragments = []
            for part in term.next_siblings:
                if getattr(part, "name", None) in {"br", "strong"}:
                    break
                fragments.append(str(part) if not getattr(part, "name", None) else _plain(part))
            fields[_key(_plain(term))] = " ".join("".join(fragments).split())
        link = title.find("a", href=True)
        pdf = _url(source, link["href"]) if link else None
        records.append({"nom": _plain(title).split(" (Obre en ")[0], "codi": registration[0].upper(),
                        "activitat": fields.get("activitat"), "adreca_font": fields.get("adreca"),
                        "url": pdf or source, "url_registre": source,
                        "declaracio": pdf if pdf and urlsplit(pdf).path.lower().endswith(".pdf") else None})
    if not records:
        raise ValueError("La secció EMAS no ha retornat fitxes llegibles.")
    return records


def _emas_read(url):
    try:
        return url, _emas_section(url)
    except (httpx.HTTPError, ValueError):
        return url, None


@lru_cache(maxsize=4)
def _emas(hour):
    source, soup = _get(EMAS)
    sections = [url for url, name in _index(source, soup.select_one("main"))
                if url.startswith(EMAS) and re.fullmatch(r"[A-Z] - [A-Z]", name)]
    if len(set(sections)) != 4:
        raise ValueError("El registre EMAS ha canviat l’índex.")
    with ThreadPoolExecutor(max_workers=4) as workers:
        loaded = list(workers.map(_emas_read, dict.fromkeys(sections)))
    return [record for _, records in loaded if records for record in records], [
        url for url, records in loaded if records is None]


def _pdf(url):
    try:
        source, _, body = _download(url, timeout=12, pdf_max_bytes=9_000_000)
    except httpx.TimeoutException:
        source, _, body = _download(url, timeout=18, pdf_max_bytes=9_000_000)
    if not body.startswith(b"%PDF-"):
        raise ValueError("El catàleg no ha retornat un PDF.")
    return source, PdfReader(BytesIO(body))


def _edition(pdf):
    match = COVER_MONTH.search(" ".join(pdf.pages[0].extract_text().split()))
    if not match:
        raise ValueError("No s’ha pogut identificar l’edició del catàleg.")
    return f"{match[2]}-{MONTHS.index(match[1].lower()) + 1:02d}"


def _eco_records(pdf, source):
    # Licence codes start the award sections after the cover, index and category list.
    groups = {}
    group = None
    valid_until = None
    previous = None
    records = []
    current = None
    summary = False
    for page_number, page in enumerate(pdf.pages, 1):
        for line in (item.strip() for item in page.extract_text(extraction_mode="layout").splitlines()):
            if not line or re.match(r"^(?:Carrer Foc|08038 Barcelona|Tel\.)", line):
                continue
            if records and line.startswith("Quadre resum d"):
                summary = True
                break
            if header := GROUP.fullmatch(line):
                if re.search(r"\.{4,}", header[2]):
                    continue
                group = header[1]
                groups[group] = header[2]
                current = previous = valid_until = None
                continue
            if line.startswith("Vigència"):
                if match := re.search(r"(\d{2})/(\d{2})/(\d{4})", line):
                    valid_until = date(int(match[3]), int(match[2]), int(match[1])).isoformat()
                continue
            if code := ECO_ID.fullmatch(re.sub(r"\s+", "", line)):
                if not group or code[1] != group or not previous:
                    raise ValueError("La llicència publicada no coincideix amb la categoria.")
                if current and current["referencies_font"] and current["referencies_font"][-1] == previous:
                    current["referencies_font"].pop()
                    current["pagines_referencies"].pop()
                current = {"nom": previous, "codi": f"ES-CAT/{code[1]}/{code[2]}", "categoria": group,
                           "nom_categoria": groups[group], "validesa_categoria_font": valid_until,
                           "pagina": page_number, "url": f"{source}#page={page_number}",
                           "referencies_font": [], "pagines_referencies": []}
                records.append(current)
            elif current:
                current["referencies_font"].append(line)
                current["pagines_referencies"].append(page_number)
            previous = line
        if summary:
            break
    if not records or len({row["codi"] for row in records}) != len(records):
        raise ValueError("El catàleg Ecolabel no conté codis de llicència únics.")
    return records


def _positioned(page):
    lines = defaultdict(list)

    def collect(text, cm, tm, font, size):
        if text.strip() and 64 < tm[5] < 739:
            lines[round(tm[5], 1)].append((text.strip(), "Bold" in str((font or {}).get("/BaseFont", "")), size))
    page.extract_text(visitor_text=collect)
    grouped = []
    for height, parts in sorted(lines.items(), reverse=True):
        is_holder = all(bold and 9 < size < 11 for _, bold, size in parts)
        if (is_holder and grouped and grouped[-1][1] and grouped[-1][0] - height <= 15):
            grouped[-1][2].extend(parts)
            grouped[-1] = height, is_holder, grouped[-1][2]
        else:
            grouped.append((height, is_holder, parts))
    return [(parts, is_holder) for _, is_holder, parts in grouped]


def _distintiu_records(pdf, source):
    records = []
    group = None
    current = None
    reading = False
    for page_number, page in enumerate(pdf.pages, 1):
        for parts, holder in _positioned(page):
            line = " ".join(term for term, _, _ in parts)
            label, bold, size = parts[0]
            if line.startswith("Atorgaments del Distintiu de garantia") and size >= 14:
                reading = True
            if not reading:
                continue
            if line.startswith("Quadre resum d"):
                return records
            if bold and size >= 14 and re.fullmatch(r"\d{3}", label):
                group = (label, line[3:].lstrip(" -–"))
                current = None
                continue
            if not group:
                continue
            # Holder labels use a fully bold body line, including across a wrapped company name.
            location = re.search(r"\(([^()]*)\)\s*(?:\(\d+ [^()]+\))?\s*$", line)
            if holder:
                name = line[:location.start()].strip() if location else line
                current = {"nom": name, "localitat_font": location[1].strip() if location else None,
                           "categoria": group[0], "nom_categoria": group[1], "pagina": page_number,
                           "url": f"{source}#page={page_number}", "referencies_font": []}
                records.append(current)
            elif current and size < 11:
                current["referencies_font"].append(line)
    return records


@lru_cache(maxsize=6)
def _catalogue(scheme, hour):
    if scheme == "ecolabel":
        source, soup = _get(ECO_CATALOGUE)
        urls = [url for url, _ in _index(source, soup.select_one("main"))
                if urlsplit(url).path.lower().endswith(".pdf")]
    else:
        source, soup = _get(REPOSITORY)
        urls = [url for url, _ in _index(source, soup)
                if "/bitstream/handle/20.500.14343/3201/" in url and urlsplit(url).path.lower().endswith(".pdf")]
    if not urls:
        raise ValueError("No s’ha trobat el catàleg publicat.")
    def load(url):
        try:
            pdf_source, pdf = _pdf(url)
            return url, (_edition(pdf), pdf_source, pdf)
        except (httpx.HTTPError, PdfReadError, ValueError):
            return url, None

    with ThreadPoolExecutor(max_workers=3) as workers:
        loaded = list(workers.map(load, dict.fromkeys(urls)))
    editions = [edition for _, edition in loaded if edition]
    failures = [url for url, edition in loaded if edition is None]
    if not editions:
        raise ValueError("Cap edició del catàleg es pot llegir.")
    edition, pdf_source, pdf = max(editions, key=lambda item: item[0])
    records = _eco_records(pdf, pdf_source) if scheme == "ecolabel" else _distintiu_records(pdf, pdf_source)
    if not records:
        raise ValueError("No s’han trobat atorgaments al PDF.")
    summary = " ".join(pdf.pages[-1].extract_text().split())
    pattern = r"Total companies\s+(\d+)" if scheme == "distintiu" else r"Catalan Awards\s*:\s*(\d+)"
    count = re.search(pattern, summary, re.I)
    total = int(count[1]) if count else None
    return edition, pdf_source, records, failures, total


@lru_cache(maxsize=6)
def _category_index(scheme, hour):
    guide = SCHEMES[scheme] + "categories_i_sol_licituds/"
    source, soup = _get(guide)
    index = [{"nom": name, "url": url, "id_categoria": urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]}
             for url, name in _index(source, soup.select_one("main"))
             if url.startswith(guide) and urlsplit(url).path.rstrip("/") != urlsplit(guide).path.rstrip("/")]
    index = list({row["url"]: row for row in index}.values())
    if not index:
        raise ValueError("La font no ha publicat categories.")
    return source, index


def _rows(mode, scheme, category):
    hour = int(time()) // 3600
    metadata = {}
    if mode in {"categories", "documents_categoria"}:
        source, rows = _category_index(scheme, hour)
        if mode == "documents_categoria":
            selected = [row for row in rows if category == row["id_categoria"]]
            if not selected:
                return source, [], {"categoria_no_trobada": category}
            target, soup = _get(selected[0]["url"])
            documents = []
            for link in soup.select("main a[href]"):
                url = urljoin(target, link["href"])
                host = urlsplit(url).hostname
                if url not in {row["url"] for row in rows} and (_url(target, link["href"])
                        or (host in {"eur-lex.europa.eu", "ec.europa.eu"} and urlsplit(url).scheme == "https")):
                    documents.append({"nom": _plain(link).split(" (Obre en ")[0], "url": url})
            return target, documents, {"categoria": selected[0]}
        return source, rows, metadata
    if mode == "emas":
        rows, unavailable = _emas(hour)
        return EMAS, rows, {"fonts_no_disponibles": unavailable}
    edition, pdf, rows, failures, published_total = _catalogue(mode, hour)
    metadata.update(edicio_font=edition, pdf_font=pdf, fonts_no_disponibles=failures, abast="edicio_publicada",
                    entrades_llegides=len(rows))
    if published_total is not None:
        metadata["total_resum_editor"] = published_total
        metadata["unitat_resum_editor"] = "entitats" if mode == "distintiu" else "atorgaments"
    return SOURCES[mode], rows, metadata


def lookup(mode, scheme, query, registration, category, offset, limit):
    source, rows, metadata = _rows("ecolabel" if mode == "referencies_ecolabel" else mode, scheme, category)
    if mode == "referencies_ecolabel":
        licence = next((row for row in rows if row.get("codi") == registration), None)
        rows = [{"nom": line, "url": f'{metadata["pdf_font"]}#page={page}', "codi": licence["codi"],
                 "linia": index, "pagina": page}
                for index, (line, page) in enumerate(zip(licence["referencies_font"],
                                                        licence["pagines_referencies"], strict=True), 1)] if licence else []
        if licence:
            metadata["titular_llicencia"] = licence["nom"]
    terms = set(words(query or ""))
    found = []
    for row in rows:
        if registration and row.get("codi") != registration:
            continue
        if category and mode in SCHEMES and category != row["categoria"]:
            continue
        fields = (row.get("nom"), row.get("codi"), row.get("activitat"), row.get("adreca_font"),
                  row.get("localitat_font"), row.get("nom_categoria"))
        refer = row.get("referencies_font", [])
        if terms and not terms <= set(words(" ".join(field for field in (*fields, *refer) if field))):
            continue
        public = {key: value for key, value in row.items() if key not in {"referencies_font", "pagines_referencies"}}
        if refer:
            matches = [line for line in refer if terms & set(words(line))] if terms else []
            public.update(extractes_font=(matches or refer)[:5], linies_font=len(refer))
        found.append(public)
    known_gap = "total_resum_editor" in metadata and metadata["total_resum_editor"] != metadata["entrades_llegides"]
    status = ("lectura_parcial" if metadata.get("fonts_no_disponibles") or known_gap
              else "resultats_publicats" if found else "sense_resultats")
    return {"mode": mode, "font": source, "estat": status, "total": len(found), **metadata,
            "resultats": found[offset:offset + limit], "seguent": offset + limit if offset + limit < len(found) else None}


def arguments(question):
    text = fold(question)
    if re.search(r"\b(?:sollicitar|solicitar|obtenir|obtener|renovar|inscriure|inscribir|modificar|actualitzar|ampliar|pagar|"
                 r"recurs|recurso|subvenci[oó]\w*|verificadors|verificadores|obrir|abrir|cercador europeu|cataleg europeu)\b", text):
        return None
    code = EMAS_ID.search(question) or ECO_ID.search(question)
    if code and EMAS_ID.fullmatch(code[0]):
        return {"mode": "emas", "codi": code[0].upper()}
    if code and (match := ECO_ID.fullmatch(code[0])):
        references = re.search(r"\b(?:llista de productes|referencies|referencias|productes de la llicencia)\b", text)
        return {"mode": "referencies_ecolabel" if references else "ecolabel", "codi": f"ES-CAT/{match[1]}/{match[2]}"}
    if re.search(r"\b(?:v-emas|recma)\b", text):
        return None
    if re.search(r"\b(?:ecolabel|etiqueta ecologica de la (?:ue|unio europea|union europea))\b", text):
        mode = "ecolabel"
    elif re.search(r"\b(?:distintiu|distintivo) de garantia de (?:qualitat|calidad) ambiental\b|\bamb distintiu\b", text):
        mode = "distintiu"
    elif re.search(r"\bemas\b", text) and re.search(
            r"\b(?:registre|registro|declaracions?|declaraciones?|organitzacions|organizaciones|empreses|empresas|centres)\b", text):
        mode = "emas"
    else:
        return None
    args = {"mode": mode}
    if title := re.search(r'["«]([^"»]{2,180})["»]', question):
        args["q"] = title[1]
    if mode in SCHEMES and re.search(r"\b(?:categories|categorias)\b", text):
        args.update(mode="categories", esquema=mode)
    elif place := re.search(r"\b(?:a|en) ([A-ZÀ-Ü][\w’'·-]*(?: [\w’'·-]+){0,3})[?.!]*\s*$", question):
        if _key(place[1]) not in {"catalunya", "cataluna", "gencat"}:
            args.setdefault("q", place[1])
    if args["mode"] == "distintiu":
        for pattern, category in ((r"\bcampings?\b", "090"), (r"\bhotels?|establiments hotelers\b", "140"),
                                  (r"\bturisme rural\b", "160"), (r"\bcentres esportius\b", "320"),
                                  (r"\bestabliments de restauracio\b", "370")):
            if re.search(pattern, text):
                args["categoria"] = category
                break
    return args
