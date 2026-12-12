"""The OHEC's published RECMA registers and technical annex links."""
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from functools import lru_cache
from io import BytesIO
from urllib.parse import urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .discovery import _download, official_url
from .recma_scope import ANNEX_ONLY, SCOPES, available, field_status, label as scope_label, options as scope_options, read_fields
from .text import fold, words
from .waste_accreditation import lookup as waste_register

GUIDE = ("https://mediambient.gencat.cat/ca/05_ambits_dactuacio/empresa_i_produccio_sostenible/"
         "ohec/entitats_ha/")
FILES = "https://www.gencat.cat/mediamb/ohec/"
SECTORS = {
    "EC-PCAA": ("Prevenció i control ambiental d’activitats", "entitats_pcaa/ec-pcaa/", "eac_CA.pdf"),
    "V-PCAA": ("Verificació ambiental d’activitats", "entitats_pcaa/v-pcaa/", "vpcaa_CA.pdf"),
    "EC-A": ("Control de la contaminació atmosfèrica", "entitats-atmosferica-a/ec-a/", "ec_atm_CA.pdf"),
    "LA-A": ("Laboratoris de contaminació atmosfèrica", "entitats-atmosferica-a/la-a/", "la_atm_CA.pdf"),
    "EC-PCA": ("Control de la contaminació acústica", "entitats_acustica_pca/ec-pca-a-pca/", "epca_CA.pdf"),
    "A-PCA": ("Avaluació de la contaminació acústica", "entitats_acustica_pca/ec-pca-a-pca/", "epca_CA.pdf"),
    "V-GEH": ("Verificació d’emissions de gasos amb efecte d’hivernacle", "verificadors_geh/vgeh/", "vegeh_CA.pdf"),
    "V-EMAS": ("Verificació de gestió i auditoria ambiental EMAS", "verificadors-emas/", "https://gencat.cat/mediamb/ohec/vemas_ca.pdf"),
    "EC-RES": ("Control de residus i lixiviats", "caracteritzacio-residus-lixiviats-res/ec-res/", "ecres_CA.pdf"),
    "LA-RES": ("Laboratoris de residus i lixiviats", "caracteritzacio-residus-lixiviats-res/la-res/", "lares_CA.pdf"),
    "EC-SOL": ("Control de la contaminació del sòl", "entitats-sol/ec-sol/", "ecsol_CA.pdf"),
    "LA-AIG": ("Laboratoris de qualitat de l’aigua i abocaments", "entitats-aigua/la-aig/", "laaig_CA.pdf"),
    "EC-AIG": ("Control de la qualitat de l’aigua i abocaments", "entitats-aigua/ec-aig/", "ecaig_CA.pdf"),
    "ETIQUETATGE-I": ("Etiquetatge ecològic de tipus I", "etiquetatge_ecologic_tipus_i/etiquetatge-ecologic-i-habilitades/", None),
}
CODE = re.compile(r"\d{2,4}-(?:EC-PCAA|V-PCAA|EC-PCA|A-PCA|EC-AIG|LA-AIG|V-GEH|V-EMAS|EC-RES|LA-RES|EC-SOL|EC-A|LA-A)(?:-R)?", re.I)
PUBLISHED_CODE = re.compile(
    r"(?<![\w-])\d{2,4}(?:\s*-\s*| )(?:EC-PCAA|V-PCAA|EC-PCA|A-PCA|EC-AIG|LA-AIG|V-GEH|V-\s*EMAS|EC-RES|LA-RES|EC-SOL|EC-A|LA-A)(?:-R)?(?![\w-])")
ROW = re.compile(r"^\s*(" + PUBLISHED_CODE.pattern + r") {2,}(\S.*)")
EDITION = re.compile(r"(?:^| {2,})Ed\.?\s*(\d{1,4})(?!\d)", re.I)
DATED = re.compile(r"\b(\d{1,2})[./:]+(\d{1,2})[./:]+(\d{4})\b")
CONTACT_OR_MARK = re.compile(r"^(?:https?://|www\.|tel\b|a/e\b|c/e\b|@|\(?\*+\)?|X$|[\d., /-]+$)", re.I)
NOTICE = re.compile(r"\b(?:resoluci[oó]|comunicaci[oó]|baixa|ren[uú]ncia|suspensi[oó]|p[eè]rdua|no renovaci[oó])\b", re.I)
WASTE_MODES = {"EC-RES": "entitats_control_residus", "LA-RES": "laboratoris_residus"}


def _canonical(code):
    return re.sub(r"[ -]+", "-", code)


def _date(text):
    if match := DATED.search(text):
        try:
            return date(int(match[3]), int(match[2]), int(match[1])).isoformat()
        except ValueError:
            pass
    return None


def _on_page(page):
    links = {}
    for reference in page.get("/Annots") or []:
        action = reference.get_object().get("/A") or {}
        if not (uri := action.get("/URI")):
            continue
        parsed = urlsplit(uri)
        secure = urlunsplit(parsed._replace(scheme="https")) if parsed.scheme == "http" else uri
        if not official_url(secure):
            continue
        filename = urlsplit(secure).path.rsplit("/", 1)[-1].lower()
        if re.fullmatch(r"\d{2,4}[a-z]+\.pdf", filename):
            links[filename] = secure
    return links


def _detail(match, continuation, header, number, url, links):
    code, rest = _canonical(match[1]), match[2]
    edition = EDITION.search(rest)
    if not edition:
        return None
    edition_column = match.start(2) + edition.start(1)
    first = " ".join(rest[:edition.start()].split())
    parts = [first] if first else []
    name_start = match.start(2) if first else match.end(1) + 2
    name_end = edition_column - 12
    issue = _date(rest[edition.end():])
    for line in continuation:
        if not issue:
            date_match = next((value for value in DATED.finditer(line) if abs(value.start() - edition_column) <= 12), None)
            if date_match:
                issue = _date(date_match[0])
        fragment = " ".join(line[max(0, name_start - 5):name_end].split())
        if not fragment:
            continue
        if CONTACT_OR_MARK.search(fragment) or "@" in fragment:
            break
        parts.append(fragment)
    filename = code.replace("-", "").lower() + ".pdf"
    annex = links.get(filename)
    if not annex and code.endswith("-R"):
        annex = links.get(filename.removesuffix("r.pdf") + ".pdf")
    name = re.sub(r"\bS ([AL])\b", r"S\1", " ".join(parts))
    if not name:
        return None
    sector = code.split("-", 1)[1].removesuffix("-R")
    scope = read_fields(sector, header, [match.string, *continuation], match.start(2) + edition.end())
    return {"codi": code, "nom": name, "sector": sector,
            "edicio_annex_font": edition[1], "data_annex_font": issue,
            "pagina": number, "url": f"{url}#page={number}", **scope,
            **({"annex_tecnic": annex} if annex else {})}


def read_pdf(body, source):
    pdf = PdfReader(BytesIO(body))
    listings = {}
    notes = {}
    expected = set()
    revised = None
    for number, page in enumerate(pdf.pages, 1):
        lines = page.extract_text(extraction_mode="layout").splitlines()
        if number == 1:
            revised = _date("\n".join(lines[:15]))
            expected = {_canonical(code[0]) for line in lines for code in PUBLISHED_CODE.finditer(line)}
        matches = [(i, match) for i, line in enumerate(lines) if (match := ROW.match(line))]
        annexes = _on_page(page)
        header = lines[:matches[0][0]] if matches else []
        for index, (position, match) in enumerate(matches):
            code = _canonical(match[1])
            # The register's first page has a visual index. Its actual tables contain the annex edition.
            end = matches[index + 1][0] if index + 1 < len(matches) else len(lines)
            block = []
            for line in lines[position + 1:end]:
                if re.search(r"Annex Relaci|Pàg\.|Avís legal|Codi CCAE|Es pot obtenir més informació|"
                             r"SUSPENSIONS TEMPORALS|RETIRADES I PÈRDUES|RENÚNCIES A L.HABILITACIÓ", line):
                    break
                block.append(line)
            if row := _detail(match, block, header, number, source, annexes):
                listings[code] = row
            elif number > 1 and NOTICE.search(match[2]):
                explanation = match[2] + " " + " ".join(line.strip() for line in block)
                notes.setdefault(code, []).append({"nota": " ".join(explanation.split()), "pagina": number,
                                                  "url": f"{source}#page={number}"})
    if not revised or not listings:
        raise ValueError("La taula o la revisió del registre RECMA no s’ha identificat.")
    for code, record in listings.items():
        record["estat_font"] = "amb_avis_publicat" if code in notes else "a_la_taula_publicada"
    for code, notices in notes.items():
        if code not in listings:
            sector = code.split("-", 1)[1].removesuffix("-R")
            listings[code] = {"codi": code, "sector": sector, "nom": None, "estat_font": "nomes_avis_publicat",
                              "url": notices[0]["url"]}
        listings[code]["avisos_font"] = notices
    return revised, list(listings.values()), sorted(expected - listings.keys())


def _pdf_url(filename):
    return filename if filename.startswith("https://") else FILES + filename


@lru_cache(maxsize=24)
def _read(path, day):
    source, _, body = _download(path, pdf_max_bytes=6_000_000, timeout=22)
    if not body.startswith(b"%PDF-"):
        raise ValueError("La font no ha retornat el PDF RECMA.")
    revised, entries, pending = read_pdf(body, source)
    return source, revised, entries, pending


def _register(sector, day):
    title, path, file = SECTORS[sector]
    base = {"sector": sector, "nom": title, "url": GUIDE + path}
    try:
        if sector in WASTE_MODES:
            evidence, entries = waste_register(WASTE_MODES[sector], None, None, None, day)
            entries = [{**row, "sector": sector, "url": evidence["font_pdf"],
                        "estat_font": "amb_avis_publicat" if row.get("avisos_suspensio_font")
                        else "a_la_taula_publicada"} for row in entries]
            if sector == "EC-RES":
                for row in entries:
                    suspended = set(row.get("subcamps_suspesos", []))
                    row.update(camps_marcats_font=sorted(set(row["subcamps_publicats"]) - suspended),
                               limitacions_camps_font=dict.fromkeys(suspended, "suspensio"),
                               estat_lectura_camps="llegit")
                    if row.get("avisos_suspensio_font") and not suspended:
                        row["limitacio_general_font"] = "avis_scope_no_desglossat"
            source, revised, pending = evidence["font_pdf"], evidence["revisio_font"], []
        elif file:
            source, revised, entries, pending = _read(_pdf_url(file), day)
            entries = [row for row in entries if row["sector"] == sector]
            pending = [code for code in pending if code.split("-", 1)[1].removesuffix("-R") == sector]
        else:
            source, _, body = _download(base["url"])
            html = BeautifulSoup(body, "html.parser").select_one("main")
            if not html or "no existeix cap entitat habilitada" not in fold(html.get_text(" ", strip=True)):
                raise ValueError("Cal verificar la pàgina d’etiquetatge ecològic.")
            revised, entries, pending = None, [], []
    except (httpx.HTTPError, PdfReadError, ValueError, KeyError):
        return {**base, "estat_font": "font_no_disponible"}, []
    state = "lectura_parcial" if pending else "resultats_publicats" if entries else "sense_entitats_publicades"
    return {**base, "font_registre": source, "revisio_font": revised, "estat_font": state, "codis_pendents": pending}, entries


@lru_cache(maxsize=40)
def _annex(url, code, edition, issue, day):
    try:
        source, _, body = _download(url, pdf_max_bytes=6_000_000, timeout=15)
        if not body.startswith(b"%PDF-"):
            return {"estat_annex": "format_no_verificat"}
        pdf = PdfReader(BytesIO(body))
        header = "\n".join(pdf.pages[0].extract_text(extraction_mode="layout").splitlines()[:28])
    except httpx.HTTPStatusError as error:
        return {"estat_annex": "document_no_disponible", "http_annex": error.response.status_code}
    except (httpx.HTTPError, ValueError, PdfReadError, IndexError):
        return {"estat_annex": "document_no_verificat"}
    codes = {_canonical(match[0]) for match in PUBLISHED_CODE.finditer(header)}
    revision = re.search(r"\b(?:revisio|edicio)\s*:\s*(?:ed\.?\s*)?(\d+)", fold(header))
    published_date = re.search(r"\bdata\s*:\s*(" + DATED.pattern + r")", fold(header))
    annex_date = _date(published_date[1]) if published_date else None
    evidence = {"url_annex_verificat": source, "pagines_annex": len(pdf.pages), "data_annex_comprovada": annex_date}
    if code not in codes or not revision or not edition:
        return {**evidence, "estat_annex": "identitat_no_verificada"}
    if int(revision[1]) != int(edition) or (issue and annex_date != issue):
        return {**evidence, "estat_annex": "diferencia_amb_el_registre"}
    status = "codi_edicio_i_data_verificats" if issue else "codi_i_edicio_verificats"
    return {**evidence, "estat_annex": status, "edicio_annex_comprovada": revision[1]}


def accreditations(mode, sector, code, query, offset, limit, verify_annex=False, field=None, field_filter=None):
    if code:
        sector = code.split("-", 1)[1].removesuffix("-R")
    sectors = (sector,) if sector else tuple(SECTORS)
    if mode == "ambits_habilitacio":
        entries = [{"sector": key, "nom": SECTORS[key][0], "url": GUIDE + SECTORS[key][1],
                    "font_registre": _pdf_url(SECTORS[key][2]) if SECTORS[key][2] else None,
                    "opcions_camp": scope_options(key)} for key in sectors]
        sources = []
    else:
        day = date.today()
        with ThreadPoolExecutor(max_workers=5) as workers:
            registers = list(workers.map(lambda sector: _register(sector, day), sectors))
        sources = [source for source, _ in registers]
        terms = set(words(query or ""))
        entries = [record for _, rows in registers for record in rows
                   if (not code or code == record["codi"]) and
                   (not terms or terms <= set(words(record.get("nom") or " ".join(
                       notice["nota"] for notice in record.get("avisos_font", [])))))]
        if verify_annex:
            entries = [{**row, **(_annex(url, row["codi"], row.get("edicio_annex_font"),
                                         row.get("data_annex_font"), day)
                                  if (url := row.get("annex_tecnic")) else {"estat_annex": "sense_enllac_publicat"})}
                       for row in entries]
    metadata = {}
    if mode == "camps_habilitacio":
        fields = {name for row in entries for name in row.get("camps_marcats_font", [])}
        fields.update(name for row in entries for name in row.get("limitacions_camps_font", {}))
        fields.update(SCOPES.get(sector, ()))
        register = sources[0].get("font_registre", sources[0]["url"])
        entries = [{"codi_camp": name, "nom": scope_label(sector, name), "sector": sector,
                    "url": register} for name in sorted(fields)]
        metadata.update(sector=sector)
    if field:
        results = [(row, field_status(row, field)) for row in entries]
        counts = Counter(state for _, state in results)
        uncertain = {"no_verificat", "subcamp_no_desglossat", "avis_scope_no_desglossat", "marques_en_conflicte"}
        selectors = {"marcat": {"marcat"}, "limitacio": {"suspensio", "suspensio_general", "perdua", "renuncia",
                                                        "subcamps_especificats"}, "pendent": uncertain}
        wanted = selectors.get(field_filter or "marcat")
        entries = [{**row, "estat_camp": state} for row, state in results if wanted is None or state in wanted]
        metadata.update(camp=field, recomptes_del_camp=dict(counts), casos_pendents=sum(counts[k] for k in uncertain))
    if any(source["estat_font"] in {"font_no_disponible", "lectura_parcial"} for source in sources):
        status = "lectura_parcial" if entries or any(source["estat_font"] != "font_no_disponible" for source in sources) else "font_no_disponible"
    elif field and metadata["casos_pendents"] and not entries:
        status = "sense_resultats_verificables"
    elif mode == "camps_habilitacio" and sector in ANNEX_ONLY:
        status = "camps_a_l_annex"
    else:
        status = "resultats_publicats" if entries else "sense_resultats"
    return {"mode": mode, "font": GUIDE, "estat": status, "fonts_consultades": sources,
            "total": len(entries), "seguent": offset + limit if offset + limit < len(entries) else None,
            "resultats": entries[offset:offset + limit], **metadata}


def _field_args(text, sector):
    if not sector:
        return {}
    match = re.search(r"\b(?:subcamp|camp|subcampo|campo)\s+(?:(?:d.actuacio|de actuacion)\s+)?"
                      r"([a-z0-9-]+(?:\.\d{1,2})?)"
                      r"(?:\s+(?:nivell|nivel)\s+([12]))?", text)
    field = match[1].upper() if match else None
    if field in {"IND", "GRE"} and match[2] and sector == "EC-PCAA":
        field += "-" + match[2]
    if sector in {"EC-PCA", "A-PCA"} and not field:
        if re.search(r"\b(?:vibracions?|vibraciones)\b", text):
            field = "NV"
        elif re.search(r"\b(?:nivells? de soroll|niveles? de ruido)\b", text):
            field = "NS"
        elif re.search(r"\b(?:qualitat acustica de l.edificacio|calidad acustica de la edificacion)\b", text):
            field = "QE"
    if not field or not available(sector, field):
        return {}
    mode = "limitacio" if re.search(r"\b(?:suspes[oa]s?|suspensio|suspendid[oa]s?|perdua)\b", text) else "marcat"
    return {"camp": field, "estat_camp": mode}


def arguments(question):
    text = fold(question)
    if (re.search(r"\b(?:tramitar|sollicitar|solicitar|obtenir|obtener|renovar|renuncia|baixa|baja|modificar|comunicar|pagar)\b", text)
            or re.search(r"\b(?:pq[- ]21|model d.habilitacio|formulari d.habilitacio|on es el cercador|donde esta el buscador)\b", text)):
        return None
    if match := CODE.search(question):
        code = match[0].upper()
        result = {"mode": "habilitacions", "codi_recma": code}
        if field := _field_args(text, code.split("-", 1)[1].removesuffix("-R")):
            result.update(camp=field["camp"], estat_camp="tots")
        if re.search(r"\b(?:annex|anexo)\b", text):
            result["verificar_annex"] = True
        return result
    sector = next((key for key in sorted(SECTORS, key=len, reverse=True)
                   if re.search(rf"(?<![\w-]){re.escape(key.lower())}(?![\w-])", text)), None)
    if not sector:
        if re.search(r"\bverificadors?\b.*\bemas\b", text):
            sector = "V-EMAS"
        elif re.search(r"\blaboratoris?\b", text) and re.search(r"\bhabilitats?\b", text):
            if re.search(r"\b(?:aigua|aigues|abocaments)\b", text):
                sector = "LA-AIG"
            elif re.search(r"\b(?:aire|atmosferica)\b", text):
                sector = "LA-A"
        elif re.search(r"\b(?:habilitades|habilitadas|recma)\b", text) and re.search(
                r"\b(?:vibracions|vibraciones|nivells? de soroll|niveles? de ruido|qualitat acustica de l.edificacio)\b", text):
            sector = "EC-PCA"
    if not sector and not re.search(
        r"\b(?:recma|registre d.entitats collaboradores|cercador d.entitats collaboradores|"
        r"entitats collaboradores de medi ambient|entitats ambientals habilitades)\b", text
    ):
        return None
    filters = {"sector": sector, **_field_args(text, sector)} if sector else {}
    if sector and re.search(r"\b(?:quins camps publica|llista de camps|lista de campos|opcions de camp)\b", text):
        return {"mode": "camps_habilitacio", "sector": sector}
    if title := re.search(r'["«]([^"»]{2,180})["»]', question):
        filters["q"] = title[1]
    return {"mode": "habilitacions" if filters or "recma" in text else "ambits_habilitacio", **filters}
