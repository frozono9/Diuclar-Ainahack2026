"""Search the current public documents from the Generalitat's justice directory."""
import re
from functools import lru_cache
from io import BytesIO
from time import time
from urllib.parse import urljoin
from zipfile import BadZipFile, ZipFile
from xml.etree.ElementTree import ParseError

import httpx
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .climate_office import _sheet_cells, _xml
from .discovery import _download, _municipalities, official_url
from .environmental_assessment import _get
from .sports import named_options, rows as socrata_rows
from .text import words

DIRECTORY = "https://justicia.gencat.cat/ca/ambits/administracio-de-justicia/directori-seus"
ACCESS = "https://seujudicial.gencat.cat/ca/que_cal_fer/vull-accedir-a-un-edifici-judicial"
DUTY = "https://seujudicial.gencat.cat/ca/que_cal_fer/Soc-un-professional-del-dret/jutjats-de-guardia-i-judicis-rapids/"
JUDICIAL = "https://seujudicial.gencat.cat/ca/que-cal-fer-si/"
REGISTRY = JUDICIAL + "vull-fer-gestions-al-registre-civil"
CERTIFICATES = REGISTRY + "/certificats"
REGISTRY_CONTACT = "https://seujudicial.gencat.cat/ca/que_cal_fer/registre-civil/demanar-dia-i-hora/"
FACILITIES = "https://analisi.transparenciacatalunya.cat/resource/8gmd-gz7i.json"
LOCAL_ADDRESSES = {
    "calders": {
        "adreca": "Plaça Major 1", "codi_postal_font": "08275",
        "font_adreca": "https://www.calders.cat/serveis-i-tramits/oficines-municipals/jutjat-de-pau-i-registre-civil.html",
        "nota_adreca_font": "L’Ajuntament també indica el Casal Social a l’apartat d’horari. Confirma on t’atendran.",
    },
    "sant boi de llucanes": {
        "adreca": "Passeig Lluçanès 8", "codi_postal_font": "08589",
        "font_adreca": "https://www.santboidellucanes.cat/adreces-i-telefons/jutjat-de-pau.html",
    },
}
BIRTH = REGISTRY + "/naixement/inscripcio-de-naixement"
LATE_BIRTH = REGISTRY + "/naixement/inscripcio-de-naixement-fora-de-termini"
MARRIAGE = REGISTRY + "/matrimoni/ens-volem-casar/volem-celebrar-un-matrimoni-civil"
NATIONALITY_OPTION = REGISTRY + "/nacionalitat/opcio-de-nacionalitat"
NATIONALITY_OATH = REGISTRY + "/nacionalitat/jurament-o-promesa-de-nacionalitat"
NAME_CHANGE = REGISTRY + "/altres-tramits/canvi-de-nom-/canvi-de-nom-per-us"
APPOINTMENTS = {
    "registre_civil": REGISTRY_CONTACT,
    "certificats": JUDICIAL + "registre-civil/certificats/certificat-naixement-matrimoni-defuncio/dia-i-hora",
    "fe_de_vida": CERTIFICATES + "/fe-vida-estat/dia-i-hora",
    "apud_acta": JUDICIAL + "vull-demanar-dia-i-hora-cita-previa/apoderament/demanar-dia-i-hora",
    "inscripcio_naixement": BIRTH + "/demanar-dia-i-hora",
    "naixement_fora_termini": LATE_BIRTH + "/demanar-dia-i-hora",
    "expedient_matrimoni_civil": MARRIAGE + "/demanar-dia-i-hora",
    "opcio_nacionalitat": NATIONALITY_OPTION + "/demanar-dia-i-hora",
    "jura_nacionalitat": NATIONALITY_OATH + "/demanar-dia-i-hora",
    "canvi_nom_per_us": NAME_CHANGE + "/demanar-dia-i-hora",
}
SOURCES = {"organs": "tribunals d instancia", "pau": "oficines de justicia en els municipis"}
ARTICLES = {"el", "els", "es", "la", "les", "l"}
EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")


def _place(value):
    value = re.split(r"\s+-\s*|\s*-\s+", value, maxsplit=1)[0]
    name = words(value)
    if name and name[0] in ARTICLES:
        name = name[1:]
    elif re.search(r",\s*(?:el|els|es|la|les|l')\s*$", value, re.I):
        name = name[:-1]
    return " ".join(name)


@lru_cache(maxsize=3)
def _sources(hour):
    source, soup = _get(DIRECTORY)
    main = soup.select_one("main")
    if main is None:
        raise ValueError("El portal no mostra el directori judicial.")
    links = {}
    for tag in main.select("a[href]"):
        label = " ".join(words(tag.get_text(" ", strip=True)))
        url = urljoin(source, tag["href"])
        for mode, prefix in SOURCES.items():
            if label.startswith(prefix) and official_url(url):
                links.setdefault(mode, url)
    return source, links


def _marked_text(page):
    segments = {}
    markers = []

    def before(operator, operands, *_):
        if operator in {b"BDC", b"BMC"}:
            marks = operands[1] if operator == b"BDC" else None
            markers.append(marks.get("/MCID") if isinstance(marks, dict) else None)
        elif operator == b"EMC" and markers:
            markers.pop()

    def visit(text, _matrix, position, *_):
        if markers and markers[-1] is not None and text.strip():
            segments.setdefault(markers[-1], []).append((position[4], text.strip()))

    page.extract_text(visitor_operand_before=before, visitor_text=visit)
    return segments


def _children(element):
    kids = element.get("/K", [])
    return kids if isinstance(kids, list) else [kids]


def _page_id(element, inherited):
    page = element.get("/Pg")
    return page.get_object().indirect_reference.idnum if page is not None else inherited


def _tables(element):
    element = element.get_object()
    if not isinstance(element, dict):
        return
    if element.get("/S") == "/Table":
        yield element
    else:
        for child in _children(element):
            yield from _tables(child)


def _row_text(element, page_id, text_by_page):
    element = element.get_object()
    if isinstance(element, int):
        yield from text_by_page.get(page_id, {}).get(element, [])
    elif isinstance(element, dict):
        current = _page_id(element, page_id)
        if "/MCID" in element:
            yield from text_by_page.get(current, {}).get(element["/MCID"], [])
        else:
            for child in _children(element):
                yield from _row_text(child, current, text_by_page)


def _courts(pdf, source):
    page_numbers = {page.indirect_reference.idnum: index for index, page in enumerate(pdf.pages, 1)}
    text_by_page = {page.indirect_reference.idnum: _marked_text(page) for page in pdf.pages}
    header = ("Òrgan/Unitat", "Adreça", "Codi Postal", "Telèfon", "Correu electrònic")
    rows = []
    updated = None
    unparsed = 0
    root = pdf.trailer["/Root"]["/StructTreeRoot"]
    for child in _children(root):
        for table in _tables(child):
            table_page = _page_id(table, None)
            tagged = [(node.get_object(), list(_row_text(node, table_page, text_by_page))) for node in _children(table)]
            if len(tagged) < 2:
                continue
            heading = {value: x for x, value in tagged[1][1]}
            if not all(value in heading for value in header):
                for _, segments in tagged:
                    for _, label in segments:
                        if label.startswith("Data actualització:"):
                            updated = label.split(":", 1)[1].strip()
                continue
            town = " ".join(value for _, value in tagged[0][1])
            offsets = [heading[value] for value in header]
            previous = None
            for element, segments in tagged[2:]:
                columns = [[] for _ in header]
                # Excel centres some merged cells vertically and places their text out of reading order.
                # Use tagged rows for membership and the published column headings for field assignment.
                for x, value in segments:
                    index = min(range(len(header)), key=lambda col: abs(offsets[col] - x))
                    columns[index].append(value)
                name, address, postcode = (" ".join(parts) for parts in columns[:3])
                phones = list(dict.fromkeys(columns[3]))
                emails = list(dict.fromkeys(email for value in columns[4] for email in EMAIL.findall(value)))
                if name:
                    number = page_numbers[_page_id(element, table_page)]
                    previous = {"nom": name, "municipi": town, "adreca": address or None,
                                "codi_postal_font": postcode or None, "telefons": phones, "correus": emails,
                                "pagina": number, "url": f"{source}#page={number}"}
                    rows.append(previous)
                elif previous and not (address or postcode):
                    previous["telefons"].extend(phone for phone in phones if phone not in previous["telefons"])
                    previous["correus"].extend(email for email in emails if email not in previous["correus"])
                elif segments:
                    unparsed += 1
    return updated, rows, unparsed


def _peace(content, source):
    with ZipFile(BytesIO(content)) as archive:
        strings = ["".join(item.itertext()) for item in _xml(archive, "xl/sharedStrings.xml")]
        cells = _sheet_cells(_xml(archive, "xl/worksheets/sheet1.xml"), strings)
    expected = {"A1": "jutjats de pau ojm", "C1": "partit judicial", "D1": "comarca", "F1": "telefon",
                "G1": "adreca generica jutjat de pau", "I1": "seu agrupacio"}
    if any(" ".join(words(cells.get(key, ""))) != name for key, name in expected.items()):
        raise ValueError("Ha canviat la capçalera del directori municipal.")
    rows = []
    for index in sorted(int(cell[1:]) for cell in cells if re.fullmatch(r"A\d+", cell) and cell != "A1"):
        town, district, county, phone, email, hub = (cells.get(f"{col}{index}", "").strip() for col in "ACDFGI")
        if town and district:
            rows.append({"nom": f"Oficina de justícia · {town}", "municipi": town, "partit_judicial": district,
                         "comarca": county, "seu_agrupacio_font": hub or None, "telefons": [phone] if phone else [],
                         "correus": EMAIL.findall(email), "fila_excel": index, "url": source})
    return None, rows, 0


@lru_cache(maxsize=3)
def _peace_facilities(hour):
    _, facilities = socrata_rows(
        FACILITIES, **{"$select": "idequipament,poblacio,comarca,via,num,cpostal,telefon1",
                       "$where": "categoria='Justícia|Jutjats de pau||'", "$limit": 2000},
    )
    by_place = {}
    for row in facilities:
        if row.get("poblacio") and row.get("via"):
            by_place.setdefault(_place(row["poblacio"]), []).append(row)
    return by_place


def _office_addresses(offices, hour):
    if not offices:
        return []
    try:
        facilities = _peace_facilities(hour)
    except (httpx.HTTPError, ValueError, KeyError):
        facilities = None
    enriched = []
    for row in offices:
        place = _place(row["municipi"])
        if local := LOCAL_ADDRESSES.get(place):
            enriched.append({**row, **local, "estat_adreca": "adreca_publicada"})
            continue
        if facilities is None:
            enriched.append({**row, "estat_adreca": "font_no_disponible"})
            continue
        town = facilities.get(place, [])
        phones = {re.sub(r"\D", "", phone) for value in row["telefons"] for phone in re.split(r"[a-zA-Z/]", value)}
        phones.discard("")
        matched_phone = [item for item in town if re.sub(r"\D", "", item.get("telefon1", "")) in phones]
        matched_county = [item for item in town if words(item.get("comarca", "")) == words(row["comarca"])]
        addresses = {}
        for facility in matched_phone or matched_county:
            address = " ".join(facility[field].strip() for field in ("via", "num") if facility.get(field))
            postal = facility.get("cpostal")
            postal = postal.zfill(5) if postal else None
            addresses.setdefault((address, postal), facility)
        if len(addresses) == 1:
            (address, postal), facility = next(iter(addresses.items()))
            enriched.append({**row, "estat_adreca": "adreca_publicada", "adreca": address, "codi_postal_font": postal,
                             "font_adreca": f'{FACILITIES}?idequipament={facility["idequipament"]}'})
        else:
            enriched.append({**row, "estat_adreca": "adreca_no_confirmada"})
    return enriched


@lru_cache(maxsize=4)
def _directory(mode, hour):
    landing, sources = _sources(hour)
    source, _, content = _download(sources[mode], timeout=16, max_bytes=3_000_000)
    if mode == "organs":
        updated, rows, unparsed = _courts(PdfReader(BytesIO(content)), source)
    else:
        updated, rows, unparsed = _peace(content, source)
    if not rows:
        raise ValueError("El directori no ha retornat cap contacte.")
    return landing, source, updated, rows, unparsed


@lru_cache(maxsize=3)
def _registry_contacts(hour):
    contact_url, contacts_page = _get(REGISTRY_CONTACT)
    contacts = {}
    for paragraph in contacts_page.select("p:has(strong):has(a[href^='mailto:'])"):
        town = paragraph.strong.get_text(" ", strip=True)
        phones = re.findall(r"(?<=Tel\.)\s*([\d\s]{9,})", paragraph.get_text(" ", strip=True))
        contacts[_place(town)] = {"nom": town, "municipi": town, "canal": "contacte_registre_civil", "url": contact_url,
                                  "telefons": [" ".join(phone.split()) for phone in phones],
                                  "correus": EMAIL.findall(paragraph.select_one("a[href^='mailto:']")["href"])}
    return contact_url, contacts


@lru_cache(maxsize=12)
def _appointment(topic, hour):
    if topic == "registre_civil":
        source, contacts = _registry_contacts(hour)
        return source, list(contacts.values()), 0
    source, soup = _get(APPOINTMENTS[topic])
    rows = []
    unparsed = 0
    for item in soup.select("li > a[href]"):
        town = item.get_text(" ", strip=True)
        url = urljoin(source, item["href"])
        note = " ".join(item.parent.get_text(" ", strip=True).removeprefix(town).strip().split())
        if "/citpre/citpre.do?" in url and official_url(url):
            channel = "cita_generalitat"
        elif url.startswith("https://sede.administracionespublicas.gob.es/icpplustiej/"):
            channel = "cita_estatal"
        elif url.rstrip("/") in {REGISTRY_CONTACT.rstrip("/"), REGISTRY + "/demanar-dia-i-hora"}:
            # These hyperlinks publish a contact directory instead of a booking screen.
            try:
                _, contacts = _registry_contacts(hour)
            except (httpx.HTTPError, ValueError):
                contacts = {}
            if contact := contacts.get(_place(town)):
                rows.append({**contact, "nom": town, "municipi": town})
            else:
                unparsed += 1
                rows.append({"nom": town, "municipi": town, "canal": "contacte_registre_civil",
                             "url": url, "telefons": [], "correus": []})
            continue
        else:
            continue
        if town:
            rows.append({"nom": town, "municipi": town, "canal": channel, "url": url,
                         "instruccions_font": note or None, "telefons": [], "correus": []})
    return source, rows, unparsed


def lookup(mode, town, district, county, query, topic, start, limit):
    hour = int(time()) // 3600
    guide = APPOINTMENTS[topic] if mode == "cites" else DIRECTORY
    try:
        if mode == "cites":
            source, rows, unparsed = _appointment(topic, hour)
            landing, updated = source, None
            if not rows:
                raise ValueError("La pàgina no mostra contactes de cita.")
        else:
            landing, source, updated, rows, unparsed = _directory(mode, hour)
    except (httpx.HTTPError, ValueError, KeyError, IndexError, BadZipFile, ParseError, PdfReadError):
        return {"mode": mode, "font": guide, "estat": "font_no_disponible", "resultats": [], "seguent": None}
    aliases = {_place(town)} if town else set()
    if aliases & {"rapita", "sant carles de la rapita"}:
        aliases.update(("rapita", "sant carles de la rapita"))
    tokens = set(words(query or ""))
    filtered = [row for row in rows if (not aliases or _place(row["municipi"]) in aliases)
                and (not district or _place(row.get("partit_judicial", row["municipi"])) == _place(district))
                and (not county or words(row.get("comarca", "")) == words(county))
                and tokens <= set(words(row["nom"]))]
    end = start + limit
    visible = filtered[start:end]
    if mode == "pau":
        visible = _office_addresses(visible, hour)
    return {"mode": mode, "font": landing, "fitxer_oficial": source, "actualitzacio_fitxer_font": updated,
            "estat": "lectura_parcial" if unparsed else "correcte" if filtered else "sense_resultats",
            "linies_no_interpretades": unparsed, "total": len(filtered),
            "resultats": visible, "seguent": end if end < len(filtered) else None,
            "guia_acces": ACCESS, "guia_guardia": DUTY,
            **({"tipus_cita": topic, "guia_registre": REGISTRY, "execucio": "no_verificada"} if mode == "cites" else {})}


def arguments(question):
    text = " ".join(words(question))
    if re.search(r"\b(cita|dia i hora|dia y hora)\b", text):
        if re.search(r"\b(apoderament|apoderamiento|apud acta)\b", text):
            return {"mode": "cites", "tipus_cita": "apud_acta"}
        if re.search(r"\b(fe de vida|fe de vida i estat)\b", text):
            return {"mode": "cites", "tipus_cita": "fe_de_vida"}
        if (re.search(r"\b(certificat|certificado)\b", text)
                and re.search(r"\b(naixement|nacimiento|matrimoni|matrimonio|defuncio|defuncion)\b", text)):
            return {"mode": "cites", "tipus_cita": "certificats"}
        for pattern, topic in (
            (r"(?:inscripcio|inscriure|inscripcion|inscribir).*naixement.*fora de termini", "naixement_fora_termini"),
            (r"inscripcio de naixement|inscriure.*naixement|inscripcion de nacimiento", "inscripcio_naixement"),
            (r"expedient matrimonial|expedient de matrimoni|expediente matrimonial|casar nos pel civil", "expedient_matrimoni_civil"),
            (r"opcio de nacionalitat|opcion de nacionalidad", "opcio_nacionalitat"),
            (r"jura(?:ment)? (?:de )?nacionalitat|jura de nacionalidad|promesa de nacionalitat", "jura_nacionalitat"),
            (r"canvi de nom per us|cambio de nombre por uso", "canvi_nom_per_us"),
        ):
            if re.search(rf"\b(?:{pattern})\b", text):
                return {"mode": "cites", "tipus_cita": topic}
        if re.search(r"\b(registre civil|registro civil)\b", text):
            return {"mode": "cites", "tipus_cita": "registre_civil"}
    if re.search(r"\b(cita|certificat|certificado|inscripcio|inscribir|presentar|expedient|expediente|"
                 r"notificacions?|notificaciones?|apoderament|apoderamiento|tramitar|tramit|tramite|casar|matrimoni)\b", text):
        return None
    mode = None
    query = None
    if re.search(r"\b(jutjats? de pau|juzgados? de paz|oficina de justicia)\b", text):
        mode = "pau"
    elif re.search(r"\b(jutjats?|juzgados?|tribunals?|fiscalia|registre civil|registro civil)\b", text):
        mode = "organs"
        for pattern, name in ((r"registre civil|registro civil", "registre civil"),
                              (r"fiscalia", "fiscalia"), (r"guardia", "guardia"),
                              (r"atencio ciutadana|atencion ciudadana", "atencio ciutadana")):
            if re.search(rf"\b(?:{pattern})\b", text):
                query = name
                break
        if match := re.search(r"\b(?:civil|penal|social|mercantil|instruccio)(?: placa)?(?: num(?:ero)?)? (\d+)\b", text):
            query = match[0]
            query = re.sub(r"\bnumero\b", "num", query)
    return {key: value for key, value in {"mode": mode, "q": query}.items() if value} if mode else None


def question_places(question):
    text = " ".join(words(question))
    text = re.sub(r"\b(?:jutjats? de pau|juzgados? de paz)\b", "", text)
    try:
        return [name for name, _ in named_options(text, _municipalities())]
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return []
