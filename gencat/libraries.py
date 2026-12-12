"""Read the official library directory and Atena's collective public catalogue."""
import html
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, urlencode

from bs4 import BeautifulSoup
import httpx
import xlrd

from .discovery import _download
from .education import _town
from .text import clip, fold, words

DIRECTORY = "https://cercadorbiblioteques.cultura.gencat.cat/start.do?set-locale=ca_ES"
DIRECTORY_HOST = "https://cercadorbiblioteques.cultura.gencat.cat"
EXPORT = DIRECTORY_HOST + "/export_directori_biblioteques.do"
CATALOGUES = "https://biblioteques.gencat.cat/ca/biblioteques/catalegs/"
ATENA = "https://cataleg.atena.biblioteques.cat/iii/encore/"
ALADI = "https://aladi.diba.cat/"
ARGUS = "https://argus.biblioteques.gencat.cat/"
ALADI_ACCOUNT = ALADI + "patroninfo*cat"
ARGUS_ACCOUNT = "https://elmeuargus.biblioteques.gencat.cat/patroninfo*cat"
DIGITAL = "https://biblioteca.ebiblio.cat/"
BEG = "https://catalegclassicbeg.cultura.gencat.cat/"
CARD = "https://biblioteques.gencat.cat/ca/biblioteques/Demaneu-el-carnet-de-BibliotequesCat/"
DIGITAL_GUIDE = "https://biblioteques.gencat.cat/ca/biblioteques/catalegs/eBiblio"
LOANS = "https://biblioteques.gencat.cat/ca/professionals/cepse/serveis/prestec_interbibliotecari/"
LISTS = {"totes": 1, "publiques": 2, "slpc": 3, "especialitzades": 4, "beg": 5, "universitaries": 6}
COLUMNS = {"comarca": "comarca", "ambit territorial": "ambit", "provincia": "provincia",
           "municipi": "municipi", "denominacio": "nom", "adreca": "adreca", "c p": "codi_postal",
           "telefon": "telefon", "adreca electronica": "correu"}
SERVICE_URLS = {"carnet": CARD, "digital": DIGITAL_GUIDE, "prestec": LOANS, "compte": DIGITAL_GUIDE, "catalegs": CATALOGUES}
SERVICE_MESSAGES = {
    "carnet": "Obre la guia del carnet i tria la demarcació. El canal i la comprovació d’identitat depenen de la xarxa.",
    "digital": "Obre Biblio Digital amb les credencials de la biblioteca per consultar els préstecs i les reserves.",
    "prestec": "Localitza l’edició a Atena. Identifica’t amb el carnet de la biblioteca per sol·licitar un préstec interbibliotecari.",
    "compte": "Obre el compte d’Aladí o Argus segons la teva xarxa per gestionar préstecs, reserves o el PIN.",
    "catalegs": "Tria Atena per cercar als fons col·lectius, Aladí o Argus per a les seves xarxes, o BEG per a biblioteques especialitzades.",
}


def _key(label):
    return " ".join(words(label))


def _town_key(label):
    place, separator, suffix = label.partition(",")
    return _key(f"{suffix} {place}" if separator else label)


def _address(code):
    return DIRECTORY_HOST + "/biblio.do?" + urlencode({"reqCode": "view", "on": "mapa", "codiBiblio": code})


def _map_codes():
    _, _, content = _download(DIRECTORY)
    source = content.decode("iso-8859-1")
    match = re.search(r'var biblios="([^\r\n]+)"\.split\("\|\|"\)', source)
    if not match:
        return {}
    codes = {}
    for record in match[1].split("||"):
        fields = record.split("|")
        if len(fields) != 10 or not re.fullmatch(r"[A-Z][0-9]{4,6}", fields[0]):
            continue
        key = (_key(html.unescape(fields[3])), _town_key(html.unescape(fields[6])))
        codes.setdefault(key, set()).add(fields[0])
    return {key: next(iter(ids)) for key, ids in codes.items() if len(ids) == 1}


def _sheet_records(group):
    source, _, content = _download(EXPORT, params={"reqCode": "excel", "llistat": LISTS[group]})
    try:
        book = xlrd.open_workbook(file_contents=content)
    except xlrd.XLRDError as exc:
        raise ValueError("El directori no ha retornat el full de càlcul publicat.") from exc
    with book:
        sheet = book.sheet_by_index(0)
        for row_number in range(min(sheet.nrows, 10)):
            columns = {_key(str(v)): i for i, v in enumerate(sheet.row_values(row_number))}
            if {"denominacio", "municipi"} <= set(columns):
                break
        else:
            raise ValueError("No s’han identificat les columnes del directori.")
        fields = {label: columns[key] for key, label in COLUMNS.items() if key in columns}
        records = [{label: str(sheet.cell_value(index, column)).strip() for label, column in fields.items()}
                   for index in range(row_number + 1, sheet.nrows)
                   if sheet.cell_value(index, fields["nom"]) and sheet.cell_value(index, fields["municipi"])]
    return source, records


def _branch_details(code):
    url, _, body = _download(_address(code))
    soup = BeautifulSoup(body.decode("iso-8859-1"), "html.parser")
    result = {"font": url, "estat": "fitxa_no_extreta", "horari_actual": "no_verificat"}
    for label in soup.select("td.titolbloc strong"):
        title = _key(label.get_text(" ", strip=True))
        if title in {"horari hivern", "horari estiu"}:
            table = label.find_parent("table")
            if table:
                schedule = [row.get_text(" · ", strip=True) for row in table.find_all("tr", recursive=False)][1:]
                if schedule:
                    result[title.replace(" ", "_")] = [clip(row, 700) for row in schedule if row]
        elif title in {"serveis", "acces"}:
            row = label.find_parent("tr").find_next_sibling("tr")
            if row and (value := row.get_text(" · ", strip=True)):
                result[title] = clip(value, 1100)
    if len(result) > 3:
        result["estat"] = "detalls_publicats"
    return result


def branches(group, place, query, details, offset, limit):
    options = _town(place)
    if place and len(options) != 1:
        return {"estat": "cal_municipi", "font": DIRECTORY, "files": [],
                "opcions": [label for label, _ in options], "seguent": None}
    town = options[0][0] if options else None
    source, records = _sheet_records(group)
    terms = set(words(query or ""))
    selected = [row for row in records if (not town or _town_key(row["municipi"]) == _town_key(town))
                and terms <= set(words(row["nom"]))]
    end = offset + limit
    visible = selected[offset:end]
    if visible:
        try:
            codes = _map_codes()
        except (httpx.HTTPError, ValueError):
            codes = {}
        for row in visible:
            if code := codes.get((_key(row["nom"]), _town_key(row["municipi"]))):
                row.update(codi=code, url=_address(code))
        if details:
            def add_details(row):
                code = row.get("codi")
                if not code:
                    row["fitxa"] = {"estat": "fitxa_no_localitzada"}
                    return
                try:
                    row["fitxa"] = _branch_details(code)
                except (httpx.HTTPError, ValueError):
                    row["fitxa"] = {"estat": "fitxa_no_disponible", "font": row["url"]}

            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(add_details, visible))
    return {"estat": "resultats_publicats" if visible else "sense_resultats", "font": DIRECTORY,
            "font_dades": source, "total": len(selected), "files": visible,
            "seguent": end if end < len(selected) else None}


def catalogue(query, page, offset, limit):
    # Encore uses zero-based page numbers in the links published on its results page.
    segment = "C__S" + quote(query, safe="")
    if page > 1:
        segment += f"__P{page - 1}__Orightresult__X0"
    url = ATENA + "search/" + segment + "?lang=cat"
    _, _, body = _download(url, max_bytes=5_000_000)
    soup = BeautifulSoup(body, "html.parser")
    results = soup.select_one(".encore-results-layout")
    if not results:
        return {"estat": "cataleg_no_verificat", "font": url, "files": [], "seguent": None}
    records = []
    for row in results.select(".search-result-item[id^=resultRecord-b]"):
        identifier = row["id"].removeprefix("resultRecord-")
        title = row.select_one('a[id^="recordDisplayLink2Component"]')
        if not title or not re.fullmatch(r"b[0-9]{3,12}", identifier):
            continue
        record = {"id": identifier, "titol": title.get_text(" ", strip=True),
                  "url": ATENA + "record/C__R" + identifier + "?lang=cat"}
        for field, selector in (("autor", 'a[id^="authorDisplayLinkComponent"]'), ("format", ".itemMediaDescription"),
                                ("any_publicat", ".itemMediaYear"), ("institucions", "a.institutionCount")):
            if value := row.select_one(selector):
                record[field] = value.get_text(" ", strip=True)
        records.append(record)
    summary = results.select_one(".noResultsHideMessage")
    next_page = any(fold(a.get_text(" ", strip=True)) in {"seguent", "next"}
                    for a in results.select(".pagination1 a"))
    end = offset + limit
    visible = records[offset:end]
    return {"estat": "resultats_publicats" if visible else "sense_resultats", "font": url,
            "pagina": page, "resum_cataleg": " ".join(summary.stripped_strings) if summary else None,
            "files": visible, "seguent": end if end < len(records) else None,
            "pagina_seguent": page + 1 if next_page else None}


def holdings(identifier, place, offset, limit):
    url = ATENA + "record/C__R" + identifier + "?lang=cat"
    _, _, body = _download(url, max_bytes=6_000_000)
    soup = BeautifulSoup(body, "html.parser")
    groups = [a.get_text(" ", strip=True) for a in soup.select(".innreach-holdings-nav a")]
    table = soup.select_one("#dpCentralHoldingsDetails")
    result = {"font": url, "id": identifier, "institucions_publicades": groups[:150],
              "estat": "exemplars_no_verificats", "files": [], "seguent": None}
    if not table:
        return result
    rows = []
    for tr in table.select("tr"):
        values = [cell.get_text(" ", strip=True) for cell in tr.find_all("td", recursive=False)]
        if len(values) == 5 and values[1]:
            institution, branch, _, shelf, status = values
            rows.append({"institucio": institution, "biblioteca": branch, "topografic": shelf, "estat_publicat": status})
    if not rows:
        return result
    if place:
        aliases = {_town_key(place)}
        options = _town(place)
        if len(options) == 1:
            aliases.add(_town_key(options[0][0]))
        rows = [row for row in rows if _town_key(row["institucio"]) in aliases]
    end = offset + limit
    return {**result, "estat": "exemplars_publicats" if rows else "sense_exemplars_del_lloc_a_la_fitxa",
            "files": rows[offset:end], "total": len(rows), "seguent": end if end < len(rows) else None,
            "reserva": "requereix_carnet", "disponibilitat": "estat_publicat_al_cataleg"}


def service(operation):
    destinations = {
        "carnet": [CARD], "digital": [DIGITAL, DIGITAL_GUIDE], "prestec": [ATENA, LOANS],
        "compte": [ALADI_ACCOUNT, ARGUS_ACCOUNT, DIGITAL_GUIDE],
        "catalegs": [ATENA, ALADI, ARGUS, DIGITAL, BEG, CATALOGUES],
    }
    return {"estat": "canals_publicats", "operacio": operation, "font": SERVICE_URLS[operation],
            "destinacions": destinations[operation], "avis": SERVICE_MESSAGES[operation],
            "execucio": "consulta_publica" if operation == "catalegs" else "no_verificada",
            "files": [], "seguent": None}


def chat_args(question):
    text = fold(question)
    if re.search(r"\b(?:patrimoni\w*|subvenc\w*|ajuts?|ofertes? de feina|oposicio\w*)\b", text):
        return None
    if identifier := re.search(r"\b(b[0-9]{3,12})\b", text):
        if re.search(r"\b(?:exemplars?|disponib\w*|atena)\b", text):
            args = {"mode": "exemplars", "id_atena": identifier[1]}
            if place := re.search(r"(?i)\s+(?:a|en)\s+(.+?)\s*[?!.]*$", question):
                args["municipi"] = place[1]
            return args
    for pattern, action in (
        (r"\b(?:biblio digital|ebiblio\w*)\b|\bprestec digital\b", "digital"),
        (r"\b(?:prestec interbibliotecari|prestamo interbibliotecario)\b", "prestec"),
        (r"\b(?:renovar|pin|reserves|reservas)\b.*\b(?:bibliote\w*|aladi|argus)\b", "compte"),
        (r"\b(?:carnet|tarjeta)\b.*\bbibliote\w*\b", "carnet"),
    ):
        if re.search(pattern, text):
            return {"mode": "serveis", "operacio": action}
    quoted = re.search(r'["“«]([^"”»]{2,180})["”»]', question)
    if quoted and re.search(r"\b(?:atena|cataleg|catalogo|llibre|libro|book)\b", text):
        return {"mode": "cataleg", "q": quoted[1]}
    if re.search(r"\b(?:atena|cataleg de bibliote\w*|catalogo de bibliote\w*)\b", text):
        if title := re.search(r"(?i)\b(?:cerca|busca|troba)\s+(.+?)\s+(?:a|en|al)\s+(?:el\s+)?(?:catàleg\s+)?Atena\b", question):
            return {"mode": "cataleg", "q": title[1].strip(" ?!")}
        return {"mode": "cataleg"}
    if re.search(r"\b(?:aladi|argus|catalegs de bibliote\w*|catalogos de bibliote\w*)\b|\bcataleg\b.*\bbeg\b", text):
        return {"mode": "serveis", "operacio": "catalegs"}
    if re.search(r"\b(?:biblioteca|biblioteques|bibliotecas?|bibliobusos?|library|libraries)\b", text) and re.search(
        r"\b(?:on|donde|where|quines|quinas|cerca|busca|directori|horari\w*|telefon\w*|prop|llista)\b", text
    ):
        group = "especialitzades" if "especialitzad" in text else "universitaries" if "universitari" in text else "publiques"
        args = {"mode": "directori", "grup": group, "detall": "horari" in text}
        if quoted:
            return {**args, "q": quoted[1]}
        if name := re.search(r"\b[Bb]iblioteca\s+([A-ZÀ-Ü][\w’'-]*(?:\s+[A-ZÀ-Ü][\w’'-]*)*)[?!.]*$", question):
            return {**args, "q": name[1]}
        return {**args, "municipi": question}
    return None
