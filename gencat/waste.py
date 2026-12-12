"""Read public guidance and registers from the Agència de Residus de Catalunya."""
import json
import re
import ssl
from datetime import datetime
from functools import lru_cache
from io import BytesIO
from time import time
from urllib.parse import parse_qs, urljoin, urlsplit
from xml.etree import ElementTree
from zipfile import ZipFile

import httpx
import truststore
from bs4 import BeautifulSoup

from .discovery import MADRID, _download, _municipalities, public_query
from .municipal_index import named_municipality
from .sports import named_options
from .text import fold, words
from .waste_accreditation import REGISTERS as ACCREDITATION, STANDARD, lookup as accreditation_lookup

ARC = "https://residus.gencat.cat/"
GUIDE = ARC + "ca/consultes_i_tramits_-_nou/consultes"
CAT_GUIDE = GUIDE + "/consulta_al_cataleg_de_residus_de_catalunya/index.html"
CRC = ARC + "web/.content/home/consultes_i_tramits_-_nou/consultes/consulta_al_cataleg_de_residus_de_catalunya/CRC_dades_obertes.xlsx"
RESIDU = "https://www.residuonvas.cat/"
POINTS = RESIDU + "ca/punts-recollida"
POINT_GUIDANCE = ARC + ("ca/ambits_dactuacio/valoritzacio_reciclatge/instal_lacions_de_gestio/"
                        "deixalleries/funcionament_d_una_deixalleria/que_podem_dur_a_la_deixalleria/")
# The municipal and AMB directories publish the relocated fixed facility.
SANT_JUST_POINT = {
    "id": 69, "nom": "Deixalleria de Sant Just Desvern", "tipus_font": "DEIX",
    "municipi_font": "Sant Just Desvern", "codi_postal": "08960",
    "adreca_font": "Carrer Ponce de León, 22 (davant de l’ITV)",
    "telefon_font": "93 473 31 16",
    "url": ("https://www.amb.cat/ca/web/medi-ambient/residus/instalacions-i-equipaments/"
            "detall/-/equipament/deixalleria-de-sant-just-desvern/333980/11818"),
}
SDR = "https://sdr.arc.cat/"
LOGIN = SDR + "sdr/GetLogin.do"
NIMA = SDR + "sdr/ListNimas.do"
PLANT_SEARCH = SDR + "modemp3/llistarGrmGestors.action"
PLANT_DETAIL = SDR + "modemp3/consultarGrmGestors.action"
PLANT_TYPES = {"plantes_municipals": "MUN", "plantes_runes": "RUN"}
DOC_GUIDE = SDR + "fitxes/GetDocumentacio.do"
DOC_CALC = SDR + "fitxes/SetDocumentacio.do"
CRC_SEARCH = SDR + "residus4/ListResidus.do"
CRC_FORM_FIELDS = "codiCrc,crcId,descResidu,classeResidu,catalegResidu,,,,residu_obres"
LER = re.compile(r"(?:\d{2}|\d{4}|\d{6}(?:-\d{1,2})?)\*?")
ENTITY_PATHS = {"agents": "modemp3/listAgents.action?agentNegociant=A",
                "negociants": "modemp3/listAgents.action?agentNegociant=N",
                "operadors": "modemp3/listOperadors.action", "srap": "sigs3/llistarSra.action",
                "destins_vmne": "terres/llistarVmneDestins.action"}
ENTITY_FORMS = {
    "agents": ("beanListEntAgent", "nom", "codiAgentNegociant"),
    "negociants": ("beanListEntAgent", "nom", "codiAgentNegociant"),
    "operadors": ("beanListEntOperadors", "raoSocial", "nomClau"),
    "srap": ("formSra", "empRaoSocial", "codiSrap"),
    "destins_vmne": ("formVmneDestins", "raoSocial", "codiValoritzador"),
}
SOURCES = {"on_va": RESIDU + "ca", "deixalleries": POINTS, "cataleg": CAT_GUIDE,
           "gestors": SDR + "modemp/ListGestors.do", "transportistes": SDR + "modemp/ListTransportistes.do",
           "estadistiques": "https://analisi.transparenciacatalunya.cat/d/69zu-w48s", "documents_trasllat": DOC_GUIDE,
           **{mode: PLANT_SEARCH + "?residus=" + code for mode, code in PLANT_TYPES.items()},
           **{mode: SDR + path for mode, path in ENTITY_PATHS.items()}, "nima": NIMA + "?menu=P",
           **{mode: spec[1] for mode, spec in ACCREDITATION.items()}}
STATS_API = "https://analisi.transparenciacatalunya.cat/resource/69zu-w48s.json"
OOXML = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
CAT_FIELDS = ("codi_ler", "descripcio", "classe_font", "prioritat_font", "vies_font", "subvies_font")
POINT_FIELDS = {"horaris": "horari_font", "telefon": "telefon_font", "residus valoritzables": "residus_valoritzables_font",
                "residus especials": "residus_especials_font"}
REGISTERS = {"gestors": ("FormListGestors", "nomGestor", "codiGestor", "ConsGestor.do"),
             "transportistes": ("FormListTransportistes", "nomTransportista", "codiTransportista",
                                "/trans/EditTransConsGrups.do")}
PRODUCERS = {"industrial": "2", "no_industrial": "3", "ens_local": "4"}
TREATMENTS = {"valoritzacio": "1", "valoritzacio_energetica_incineracio": "4", "eliminacio": "5"}
TRANSPORTS = {"individual": "1", "itinerant": "2"}
ORIGINS = {"obres": "7", "entre_gestors_o_industrial": "8"}


def _key(value):
    return " ".join(words(value or ""))


def _text(node):
    return node.get_text(" ", strip=True) if node else ""


def _html(url, params=None):
    target, mime, body = _download(url, params=params, timeout=14)
    if "html" not in mime:
        raise ValueError("La font de residus no ha retornat HTML.")
    return target, BeautifulSoup(body, "html.parser")


def _page(base, rows, offset, limit):
    return _result(base, rows[offset:offset + limit], len(rows), offset, limit)


def _result(base, rows, total, offset, limit):
    return {**base, "total": total, "resultats": rows, "estat": "resultats_publicats" if rows else "sense_registres_publicats",
            "seguent": offset + limit if offset + limit < total else None}


def _client():
    return httpx.Client(verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT), timeout=14,
                        headers={"User-Agent": "Gencat-MCP/0.1 (public search)"})


def _request(client, method, url, kind, data=None, params=None):
    with client.stream(method, url, data=data, params=params) as response:
        response.raise_for_status()
        if kind not in response.headers.get("content-type", ""):
            raise ValueError("Format inesperat del servei de residus.")
        body = bytearray()
        for chunk in response.iter_bytes():
            body.extend(chunk)
            if len(body) > 1_500_000:
                raise ValueError("Resposta superior al límit de lectura.")
    return bytes(body)


def _form_fields(form):
    fields = {field["name"]: field.get("value", "") for field in form.select('input[name][type="hidden"]')}
    for select in form.select("select[name]"):
        option = select.select_one("option[selected]") or select.select_one("option")
        if option:
            fields[select["name"]] = option.get("value", "")
    return fields


def _paging_total(document, rows):
    pager = re.search(r"\bresultats:\s*\d+\s+a\s+\d+\s+de\s+(\d+)", _text(document.select_one("#paginat")), re.I)
    return int(pager[1]) if pager else len(rows)


def _sdr_paged(client, base, fields, offset, limit, parse, initial_url=None):
    url = base["font"]
    initial = BeautifulSoup(_request(client, "POST", initial_url or url, "html", fields), "html.parser")
    first, total = parse(initial)
    rows = first[:limit] if offset == 0 else []
    next_url = url + ("&" if "?" in url else "?") + "fromSession=true"
    while offset + len(rows) < min(total, offset + limit):
        fields["posInicial"] = str(offset + len(rows) + 1)
        document = BeautifulSoup(_request(client, "POST", next_url, "html", fields), "html.parser")
        batch, _ = parse(document)
        if not batch:
            raise ValueError("El registre no ha retornat la pàgina demanada.")
        rows.extend(batch[:limit - len(rows)])
    return _result(base, rows, total, offset, limit)


def _household(base, query, language, offset, limit):
    prefix = f"/{language}/residus/"
    target, page = _html(RESIDU.rstrip("/") + prefix + "buscar", {"paraulesclau": query})
    if not page.main:
        raise ValueError("La cerca de residus no mostra el cos de resultats.")
    matches = {}
    for link in page.main.select("a[href]"):
        href = link["href"]
        if re.fullmatch(re.escape(prefix) + r"[a-z0-9-]+", href) and (title := _text(link)):
            matches.setdefault(urljoin(target, href), title)
    # Each item has its own guidance page. Keep detail fetches bounded when a search is broad.
    detail_limit = min(limit, 8)
    rows = []
    ordered = sorted(matches.items(), key=lambda pair: (_key(pair[1]), pair[0]))
    for url, title in ordered[offset:offset + detail_limit]:
        _, article = _html(url)
        destination = article.select_one("main .cell-2 .category")
        if not destination or not _text(destination.select_one("h3")):
            raise ValueError("La fitxa de residu no indica la fracció.")
        rows.append({"nom": title, "fraccio_font": _text(destination.select_one("h3")),
                     "indicacions_font": _text(destination.select_one(".text")),
                     "proces_font": [_text(node) for node in article.select("main .process figcaption")],
                     "url": url})
    return _result({**base, "font": RESIDU + language, "url_consulta": target}, rows, len(matches), offset, detail_limit)


@lru_cache(maxsize=2)
def _points(hour):
    with _client() as client:
        # The viewer's all-points option returns the same directory for different map centres.
        body = _request(client, "POST", POINTS + "/retrieve", "json",
                        {"type": -1, "lang": "ca", "lat": 41.3851, "lng": 2.1734})
    records = json.loads(body)
    if not isinstance(records, list) or not records:
        raise ValueError("El mapa no ha retornat el directori de punts.")
    rows = []
    for row in records:
        parts = BeautifulSoup(row["info"], "html.parser").get_text("\n", strip=True).splitlines()
        postal = next((i for i, line in enumerate(parts) if re.fullmatch(r"\d{5}\s+\S.*", line)), None)
        geo = {}
        if postal is not None:
            code, town = parts[postal].split(maxsplit=1)
            geo = {"codi_postal": code, "municipi_font": town,
                   "adreca_font": ", ".join(parts[1:postal])}
        fields = {}
        for line in parts:
            label, separator, value = line.partition(":")
            if separator and _key(label) in POINT_FIELDS:
                fields[POINT_FIELDS[_key(label)]] = value.strip()
        rows.append({"id": row["id"], "nom": row["name"], "tipus_font": row["type"], "latitud": row["lat"],
                     "longitud": row["lng"], **geo, **fields})
    return rows


def _point_lookup(base, municipality, postcode, query, offset, limit):
    tokens = set(words(query)) if query else set()
    if _key(municipality) == "sant just desvern" and not tokens and postcode in (None, "08960"):
        return _page({**base, "font": SANT_JUST_POINT["url"]}, [SANT_JUST_POINT], offset, limit)
    points = [SANT_JUST_POINT if row["id"] == SANT_JUST_POINT["id"] else row
              for row in _points(int(time()) // 3600)]
    rows = [row for row in points
            if (not municipality or _key(row.get("municipi_font")) == _key(municipality))
            and (not postcode or row.get("codi_postal") == postcode)
            and (not tokens or tokens <= set(words(" ".join(str(row.get(key, "")) for key in
                ("nom", "adreca_font", "residus_valoritzables_font", "residus_especials_font")))))]
    return _page(base, rows, offset, limit)


@lru_cache(maxsize=2)
def _catalogue(day):
    _, mime, body = _download(CRC, timeout=16)
    if "spreadsheet" not in mime:
        raise ValueError("El catàleg no ha retornat un Excel.")
    with ZipFile(BytesIO(body)) as workbook:
        for member in ("xl/sharedStrings.xml", "xl/worksheets/sheet1.xml"):
            if workbook.getinfo(member).file_size > 8_000_000:
                raise ValueError("L’Excel supera el límit de lectura.")
        shared = ["".join(part.text or "" for part in item.iter(OOXML + "t"))
                  for item in ElementTree.fromstring(workbook.read("xl/sharedStrings.xml"))]
        sheet = ElementTree.fromstring(workbook.read("xl/worksheets/sheet1.xml"))
    rows = []
    for line in sheet.iter(OOXML + "row"):
        values = {}
        for cell in line:
            field = re.fullmatch(r"([A-F])\d+", cell.get("r", ""))
            value = cell.findtext(OOXML + "v")
            if field and value is not None:
                values[CAT_FIELDS[ord(field[1]) - ord("A")]] = shared[int(value)] if cell.get("t") == "s" else value
        code = values.get("codi_ler", "").strip()
        if LER.fullmatch(code) and values.get("descripcio"):
            rows.append({**values, "codi_ler": code, "fila_excel": int(line.get("r"))})
    if not rows:
        raise ValueError("No s’han trobat codis al catàleg.")
    return rows


def _catalogue_lookup(base, code, query, offset, limit):
    tokens = set(words(query)) if query else set()
    rows = [row for row in _catalogue(int(time()) // 86400)
            if (not code or row["codi_ler"].removesuffix("*") == code.removesuffix("*"))
            and (not tokens or tokens <= set(words(row["descripcio"])))]
    return _page({**base, "fitxer_oficial": CRC}, rows, offset, limit)


def _register_rows(document, url, mode, link_path):
    table = document.select_one("table.llistat")
    if not table or not table.select_one("th"):
        raise ValueError("El registre no mostra la taula de resultats.")
    rows = []
    for tr in table.select("tr"):
        cells = tr.find_all("td", recursive=False)
        link = tr.select_one("a[href]")
        if not link or not urlsplit(link["href"]).path.endswith(link_path):
            continue
        values = [_text(cell) for cell in cells]
        if mode == "gestors":
            code, name, town, county = values
        else:
            name, town, county = values
            code = parse_qs(urlsplit(link["href"]).query)["codiTransportista"][0]
        rows.append({"codi": code, "nom": name, "municipi_font": town, "comarca_font": county,
                     "url": urljoin(url, link["href"])})
    return rows, _paging_total(document, rows)


def _register_lookup(base, mode, query, code, county, offset, limit):
    url = SOURCES[mode]
    form_id, name_field, code_field, link_path = REGISTERS[mode]
    with _client() as client:
        page = BeautifulSoup(_request(client, "GET", url, "html"), "html.parser")
        form = page.find("form", id=form_id)
        if not form:
            raise ValueError("El registre no mostra el formulari públic.")
        fields = _form_fields(form)
        if county:
            choices = [option for option in form.select('select[name="codiComarca"] option')
                       if _key(_text(option)) == _key(county)]
            if len(choices) != 1:
                return {**base, "estat": "cal_comarca", "resultats": []}
            fields["codiComarca"] = choices[0]["value"]
        fields.update({name_field: query or "", code_field: code or "", "posInicial": "1"})
        return _sdr_paged(client, base, fields, offset, limit,
                          lambda result: _register_rows(result, url, mode, link_path))


def _plant_detail(base, group, code, offset, limit):
    url, document = _html(PLANT_DETAIL, {"oid": code})
    form = document.find("form", id="formGrmGestors")
    if not form or not form.select_one('input[name="residus"]'):
        raise ValueError("El registre no mostra la fitxa.")
    if form.select_one('input[name="residus"]')["value"] != group:
        return _page(base, [], offset, limit)
    labels = {"nom": "nom", "estat": "estat_font", "tipus de residu gestionat": "residu_gestionat_font",
              "adreca fisica": "adreca_font", "nom del titular": "titular_font"}
    row = {"codi": code, "url": url}
    for label in form.select(".form-group label"):
        key = labels.get(_key(_text(label)))
        if key:
            row[key] = " ".join(_text(label.parent).removeprefix(_text(label)).split())
    if not row.get("nom"):
        raise ValueError("La fitxa no identifica la instal·lació.")
    return _page(base, [row], offset, limit)


def _plant_rows(document):
    table = document.select_one("table.llistat")
    if table is None or not table.select_one("th"):
        raise ValueError("El registre no mostra la taula d’instal·lacions.")
    rows = []
    for tr in table.select("tr"):
        anchor = tr.select_one("a[href]")
        match = re.fullmatch(r"javascript:editar\('(\d+)'\s*\);", anchor["href"]) if anchor else None
        if match:
            name, town, area = map(_text, tr.find_all("td", recursive=False))
            rows.append({"codi": match[1], "nom": name, "municipi_font": town, "ambit_font": area,
                         "url": PLANT_DETAIL + "?oid=" + match[1]})
    return rows, _paging_total(document, rows)


def _plant_lookup(base, mode, query, municipality, county, code, filters, offset, limit):
    group = PLANT_TYPES[mode]
    if code:
        return _plant_detail(base, group, code, offset, limit)
    with _client() as client:
        page = BeautifulSoup(_request(client, "GET", base["font"], "html"), "html.parser")
        form = page.find("form", id="formGrmGestors")
        if not form:
            raise ValueError("El registre no mostra el formulari.")
        fields = _form_fields(form)
        if municipality:
            places = named_options(municipality, _municipalities())
            if len(places) != 1:
                return {**base, "estat": "cal_municipi", "opcions": [name for name, _ in places], "resultats": []}
            fields["nomMunicipi"], fields["codiMunicipi"] = places[0]
        for value, name, missing in ((county, "comarca", "cal_comarca"), (filters.get("tipus_planta"), "planta", "cal_tipus_planta")):
            if value:
                options = [option for option in form.select(f'select[name="{name}"] option') if _text(option) != "-"]
                matches = [option for option in options if _key(value) in {_key(_text(option)), _key(option["value"])}]
                if len(matches) != 1:
                    return {**base, "estat": missing, "opcions": [_text(option) for option in options], "resultats": []}
                fields[name] = matches[0]["value"]
        status = filters.get("estat_planta")
        fields.update(raoSocial=query or "", posInicial="1", estat={"servei": "F", "construccio": "C"}.get(status, ""))
        return _sdr_paged(client, base, fields, offset, limit, _plant_rows, initial_url=PLANT_SEARCH)


def _sdr_waste_code(client, code):
    search = code.replace("-", "") if len(code.partition("-")[2]) == 2 else code
    result = BeautifulSoup(_request(client, "GET", CRC_SEARCH, "html", params={"camps": CRC_FORM_FIELDS}), "html.parser")
    form = result.find("form", id="FormListResidus")
    if not form:
        raise ValueError("L’SDR no mostra el cercador de codis.")
    fields = {**_form_fields(form), "selCodiResidu": search, "posInicial": "1"}
    source = _request(client, "POST", CRC_SEARCH, "html", fields).decode("latin1")
    # The lookup dialog publishes the selected ID and classification as JS string literals.
    record = re.compile(r'new dbdades\("' + re.escape(search) +
                        r'","(\d+)","(?:[^"\\]|\\.)*","(ES|NE)",(?:"[^"]*",){4}"([SN])"\)')
    matches = set(record.findall(source))
    return next(iter(matches)) if len(matches) == 1 else None


def _entity_rows(document, mode):
    table = document.select_one("table.llistat")
    if not table or not table.select_one("th"):
        raise ValueError("L’SDR no mostra la taula del registre.")
    rows = []
    for tr in table.select("tr"):
        cells = tr.find_all("td", recursive=False)
        anchor = tr.select_one("a[href]")
        if not cells or not anchor:
            continue
        link = anchor["href"]
        columns = [_text(cell) for cell in cells]
        extra = {}
        if mode == "srap":
            match = re.fullmatch(r"javascript:editar\('(\d+)'\s*,\s*'([SN])'\);", link)
            if not match:
                continue
            code, kind, name, _, flux = columns
            path = f"sigs3/consultarRegistreSRAP.action?oid={match[1]}&srapCatalunya={match[2]}"
            extra = {"tipus_font": kind, "flux_font": flux,
                     "abast_font": "catalunya" if match[2] == "S" else "fora_de_catalunya"}
        elif mode == "destins_vmne":
            match = re.fullmatch(r"javascript:editar\('(\d+)'\s*\);", link)
            if not match:
                continue
            code, name, address, town = columns
            path = f"terres/consultarVmneDestins.action?oid={match[1]}"
            extra = {"adreca_desti_font": address, "municipi_font": town}
        else:
            expected = r"consultarOperadors\.action\?operadorid=\d+" if mode == "operadors" else r"consultarAgent\.action\?oid=\d+"
            if not re.fullmatch(expected, link):
                continue
            code, name, town, postcode = columns
            path = "modemp3/" + link
            extra = {"municipi_font": town, "codi_postal": postcode}
            if mode in {"agents", "negociants"}:
                prefix = code.split("-", 1)[0]
                series = {"A": "agent", "N": "negociant"}.get(prefix)
                if series:
                    extra["serie_codi_font"] = series
                    if (mode == "agents") != (series == "agent"):
                        extra["serie_diferent_del_registre"] = True
        if public_query(name):
            extra["nom"] = name
        rows.append({"codi": code, **extra, "url": SDR + path})
    return rows, _paging_total(document, rows)


def _entity_lookup(base, mode, query, municipality, county, postcode, code, filters, offset, limit):
    url = base["font"]
    form_id, name_field, code_field = ENTITY_FORMS[mode]
    with _client() as client:
        document = BeautifulSoup(_request(client, "GET", url, "html"), "html.parser")
        form = document.find("form", id=form_id)
        if not form:
            raise ValueError("L’SDR no mostra el formulari del registre.")
        fields = _form_fields(form)
        fields.update({name_field: query or "", code_field: code.upper() if code else "", "posInicial": "1"})
        if municipality:
            places = named_options(municipality, _municipalities())
            if len(places) != 1:
                return {**base, "estat": "cal_municipi", "opcions": [name for name, _ in places], "resultats": []}
            fields["nomMunicipi"], fields["codiMunicipi"] = places[0]
        if postcode:
            fields["codiPostal"] = postcode
        for value, name, missing in ((county, "comarca", "cal_comarca"), (filters.get("flux_srap"), "codiflux", "cal_flux_srap")):
            if not value:
                continue
            options = [option for option in form.select(f'select[name="{name}"] option') if _text(option) not in {"", "-"}]
            matches = [option for option in options if _key(value) in {_key(_text(option)), _key(option["value"])}]
            if len(matches) != 1:
                return {**base, "estat": missing, "opcions": [_text(option) for option in options], "resultats": []}
            fields[name] = matches[0]["value"]
        if kind := filters.get("tipus_srap"):
            fields["tipusSrap"] = {"individual": "I", "collectiu": "C"}[kind]
        if waste := filters.get("codi_residu"):
            selected = _sdr_waste_code(client, waste.removesuffix("*"))
            if not selected:
                return {**base, "estat": "codi_no_trobat_sdr", "resultats": []}
            fields["codiResidu"] = waste.removesuffix("*").replace("-", "")
            fields["crcId"] = selected[0]
        result = _sdr_paged(client, base, fields, offset, limit, lambda page: _entity_rows(page, mode))
    return result


def _nima_lookup(base, code, offset, limit):
    if not code:
        return {**base, "estat": "cal_codi_nima", "resultats": []}
    with _client() as client:
        document = BeautifulSoup(_request(client, "GET", base["font"], "html"), "html.parser")
        form = document.find("form", id="FormListNimas")
        if not form:
            raise ValueError("L’SDR no mostra el formulari de cerca.")
        fields = {**_form_fields(form), "cercaNima": code, "cercaNif": "", "posInicial": "1"}
        result = BeautifulSoup(_request(client, "POST", NIMA, "html", fields), "html.parser")
    table = result.select_one("table.llistat")
    if not table or not table.select_one("th"):
        raise ValueError("L’SDR no mostra la taula d’identificadors.")
    rows = []
    for tr in table.select("tr"):
        columns = [_text(cell) for cell in tr.find_all("td", recursive=False)]
        if len(columns) != 5 or not re.fullmatch(r"\d{10}", columns[0]):
            continue
        identifier, codes, address, postal, town = columns
        rows.append({"nima": identifier, "coincidencia": "exacta" if identifier == code else "altre_registre_retornat",
                     "codis_registre_font": [part.strip() for part in codes.split(",") if part.strip() and public_query(part)],
                     "adreca_instal_lacio_font": address, "codi_postal": postal, "municipi_font": town})
    rows.sort(key=lambda row: row["nima"] != code)
    published = _paging_total(result, rows)
    if published != len(rows):
        raise ValueError("La resposta NIMA no inclou tots els resultats que declara.")
    return _page({**base, "nima_cercat": code, "coincidencia_exacta": any(row["nima"] == code for row in rows)},
                 rows, offset, limit)


def _documents(base, code, options):
    base.update(abast="orientacio_sdr", tramitacio="no_executada")
    producer = options.get("tipus_productor")
    if producer == "ens_local":
        _, guide = _html(DOC_GUIDE)
        link = guide.select_one('input[name="linkGuiaEnsLocals"][value]')
        if not link or not link["value"].startswith(ARC):
            raise ValueError("No s’ha trobat la guia dels ens locals.")
        return {**base, "estat": "guia_ens_locals", "url_consulta": link["value"], "resultats": []}
    mandatory = {"codi": code, **{field: options.get(field) for field in ("tipus_productor", "tractament", "quantitat", "transport")}}
    missing = [field for field, value in mandatory.items() if value is None]
    if missing:
        return {**base, "estat": "cal_dades_trasllat", "camps_pendents": missing, "resultats": []}
    _, guide = _html(DOC_GUIDE)
    code = code.removesuffix("*")
    quantity = format(options["quantitat"].normalize(), "f")
    units = guide.select_one('input[name="codisResidusPerUnitats"][value]')
    if not units:
        raise ValueError("El formulari no identifica les unitats de quantitat.")
    unit = "unitats" if code.replace("-", "") in units["value"].split(",") else "tones"
    if not options.get("unitat") or options["unitat"] != unit:
        return {**base, "estat": "cal_unitat_trasllat", "unitat_esperada": unit, "resultats": []}
    with _client() as client:
        selected = _sdr_waste_code(client, code)
        if not selected:
            return {**base, "estat": "codi_no_trobat_sdr", "resultats": []}
        identifier, hazard, construction = selected
        origin = options.get("origen_construccio")
        if construction == "S" and not origin:
            return {**base, "estat": "cal_dades_trasllat", "camps_pendents": ["origen_construccio"], "resultats": []}
        payload = json.loads(_request(client, "GET", DOC_CALC, "json", params={
            "accio": "jsonDocNecessaria", "codiProductor": "", "tipusProductor": PRODUCERS[producer],
            "tipusGestio": TREATMENTS[options["tractament"]], "crcId": identifier, "classeResidu": hazard,
            "quTransport_value": quantity,
            "tipusTransport": TRANSPORTS[options["transport"]],
            "origenResidusConstruccio": ORIGINS[origin] if construction == "S" else "",
        }))
    if payload.get("success") != "true":
        return {**base, "estat": "consulta_rebutjada_sdr", "missatge_font": payload.get("error"), "resultats": []}
    if payload.get("viaResiduIncompatible") == "true" or payload.get("estatIncompatible") == "true":
        reason = "via_incompatible" if payload.get("viaResiduIncompatible") == "true" else "estat_incompatible"
        return {**base, "estat": reason, "resultats": []}
    warning_keys = {"msgD05": "caracteritzacio_basica_diposit", "msgR01": "analitica_pci_i_certificat_si_forn_alternatiu"}
    criteria = {**options, "quantitat": quantity}
    if construction != "S":
        criteria.pop("origen_construccio", None)
    return _page(base, [{"codi_ler": code, "classe_sdr": hazard, "criteris": criteria,
                         "document_previ_font": payload.get("docPrevi") or None,
                         "document_trasllat_font": payload["docTrasllat"],
                         "avisos_font": [label for key, label in warning_keys.items() if payload.get(key) in (True, "true")]}], 0, 1)


def _statistics(base, municipality, year, offset, limit):
    filters = {}
    if municipality:
        places = named_options(municipality, _municipalities())
        if len(places) != 1:
            return {**base, "estat": "cal_municipi", "opcions": [name for name, _ in places], "resultats": []}
        name, code = places[0]
        codes = ",".join("'" + value + "'" for value in sorted({code, code.lstrip("0")}))
        filters["$where"] = f"codi_municipi in ({codes})"
        base["municipi"] = name
    if year is not None:
        filters["any"] = str(year)
    _, mime, data = _download(STATS_API, params={**filters, "$order": "any desc,municipi,:id", "$offset": offset,
                                                "$limit": limit + 1}, timeout=15)
    rows = json.loads(data) if "json" in mime else None
    if not isinstance(rows, list):
        raise ValueError("Les estadístiques no han retornat una llista.")
    return {**base, "resultats": rows[:limit], "estat": "resultats_publicats" if rows else "sense_registres_publicats",
            "seguent": offset + limit if len(rows) > limit else None}


def lookup(mode, query, municipality, county, postcode, code, year, language, offset, limit, options=None):
    base = {"mode": mode, "font": SOURCES[mode], "consultada": datetime.now(MADRID).isoformat()}
    if mode == "on_va":
        return _household(base, query, language, offset, limit)
    if mode == "deixalleries":
        return _point_lookup(base, municipality, postcode, query, offset, limit)
    if mode == "cataleg":
        return _catalogue_lookup(base, code, query, offset, limit)
    if mode in PLANT_TYPES:
        return _plant_lookup(base, mode, query, municipality, county, code, options or {}, offset, limit)
    if mode in ENTITY_FORMS:
        return _entity_lookup(base, mode, query, municipality, county, postcode, code, options or {}, offset, limit)
    if mode == "nima":
        return _nima_lookup(base, code, offset, limit)
    if mode in ACCREDITATION:
        filters = options or {}
        evidence, rows = accreditation_lookup(mode, query, code, filters.get("subcamp_res"), int(time()) // 86400,
                                               detail=filters.get("detall_annex_res", False), method=filters.get("metode_res"))
        result = _page({**base, **evidence}, rows, offset, limit)
        if not rows and evidence.get("annexos_pendents"):
            result["estat"] = "determinacions_pendents_de_verificacio"
        return result
    if mode == "documents_trasllat":
        return _documents(base, code, options or {})
    if mode in REGISTERS:
        result = _register_lookup(base, mode, query, code, county, offset, limit)
        if mode == "gestors" and code and len(result["resultats"]) == 1 and result["resultats"][0]["codi"] == code.upper():
            row = result["resultats"][0]
            try:
                _, detail = _html(row["url"])
                headings = {"activitat": "activitat_font", "operacions autoritzades": "operacions_font"}
                for table in detail.select("table.llistat"):
                    field = headings.get(_key(_text(table.select_one("th"))))
                    if field:
                        row[field] = [_text(cell) for cell in table.select("td") if _text(cell)]
            except (httpx.HTTPError, ValueError):
                row["estat_fitxa"] = "font_no_disponible"
        return result
    return _statistics(base, municipality, year, offset, limit)


def document_args(question):
    text = fold(question)
    args = {}
    if code := re.search(r"\b(\d{2})[ -]?(\d{2})[ -]?(\d{2})(-\d{1,2})?(\*)?(?![\w\d])", text):
        args["codi"] = "".join(value or "" for value in code.groups())
    if re.search(r"\b(?:ens (?:local|supralocal)|ajuntament|ayuntamiento)\b", text):
        args["tipus_productor"] = "ens_local"
    elif re.search(r"\bno industrial\b", text):
        args["tipus_productor"] = "no_industrial"
    elif re.search(r"\bproductor industrial\b", text) or text.strip(" ?!.") == "industrial":
        args["tipus_productor"] = "industrial"
    if re.search(r"\b(?:valoritzacio energetica|valorizacion energetica)\b", text):
        if re.search(r"\binciner\w*\b", text):
            args["tractament"] = "valoritzacio_energetica_incineracio"
    elif re.search(r"\b(?:valoritzacio|valorizacion|eliminacio|eliminacion)\b", text):
        args["tractament"] = "eliminacio" if "eliminacio" in text else "valoritzacio"
    amount = re.search(r"\b(\d+(?:[.,]\d{1,4})?)\s*(?:t|tn|ton(?:a|es)|toneladas?|unitats?|unidades?)\b", text)
    if amount:
        args["quantitat"] = amount[1].replace(",", ".")
    if re.search(r"\b(?:unitats?|unidades?)\b", text):
        args["unitat"] = "unitats"
    elif re.search(r"\b(?:ton(?:a|es)|toneladas?)\b|\d\s*(?:t|tn)\b", text):
        args["unitat"] = "tones"
    if transport := re.search(r"\b(?:individual|itinerant[e]?)\b", text):
        args["transport"] = "individual" if transport[0] == "individual" else "itinerant"
    if "entre gestors" in text or "entre gestores" in text:
        args["origen_construccio"] = "entre_gestors_o_industrial"
    elif re.search(r"\b(?:d.obra|de les obres|origen obres|origen obra|d.unes obres)\b", text):
        args["origen_construccio"] = "obres"
    return args


def chat_args(question):
    text = fold(question)
    if re.search(r"\b(?:darig|dari|declaracio|declaracion|donar d alta|dar de alta|inscriure|tramitar|inscripcio|inscripcion|registre d alta)\b", text):
        return None
    if re.search(r"\b(?:alta|baixa|afegir|nova comunicacio)\b.*\b(?:agents?|negociants?|vmne|obres? receptores?|obra receptora)\b", text):
        return None
    if re.search(r"\bnima\b", text) and re.search(r"\b(?:codi|codigo|consult\w*|sdr|nima\b.*\d{10})\b", text):
        result = {"mode": "nima"}
        if code := re.search(r"\bnima(?:\s+|\s*[:#]\s*)(\d{10})\b", text):
            result["codi"] = code[1]
        return result
    if re.search(r"\b(?:la-res|ec-res)\b|\b(?:laboratoris?|laboratorios?|entitats? de control)\b.*\b(?:residus?|residuos?|lixiviats?|lixiviados?)\b", text):
        mode = "entitats_control_residus" if re.search(r"\bec-res\b|\bentitats? de control\b", text) else "laboratoris_residus"
        args = {"mode": mode}
        if code := re.search(r"\b\d{3}-(?:LA|EC)-RES(?:-R)?\b", question, re.I):
            args["codi"] = code[0].upper()
        if mode == "entitats_control_residus" and (subcamp := re.search(r"\b(?:GRE|DC|MOS-DC|MOS)\b", question, re.I)):
            args["subcamp_res"] = subcamp[0].upper()
        if mode == "laboratoris_residus":
            if method := STANDARD.search(question):
                args["metode_res"] = method[0]
            elif method := re.search(r"\b(?:analitzar|analizar|determinaci[oó] de|determinaci[oó]n de)\s+(.+?)[?!.]*$", question, re.I):
                args["metode_res"] = method[1]
            elif re.search(r"\b(?:abast|annex tecnic|alcance|anexo tecnico)\b", text):
                args["detall_annex_res"] = True
        return args
    if re.search(r"\b(?:documentacio|documentacion|documents?|documentos?)\b.*\b(?:trasllat|traslado|gestionar el meu residu)\b", text):
        return {"mode": "documents_trasllat", **document_args(question)}
    entities = (("agents", r"agents?"), ("negociants", r"negociants?|negociantes?"), ("operadors", r"operadors?|operadores?"))
    if re.search(r"\b(?:destins? vmne|vmne|obres? recep(?:tor|tora|tors|tores)|obras? receptoras?)\b", text):
        return _entity_args(question, "destins_vmne")
    if re.search(r"\b(?:srap|sirap|scrap)\b|responsabilitat ampliada del productor", text):
        return _entity_args(question, "srap")
    for mode, noun in entities:
        if re.search(rf"\b(?:{noun})\b", text) and re.search(r"\b(?:residu(?:s|os)?|sdr)\b", text):
            return _entity_args(question, mode)
    if re.search(r"\b(?:cataleg de residus|catalogo de residuos|codi ler|codigo ler)\b", text):
        args = {"mode": "cataleg"}
        if code := document_args(question).get("codi"):
            args["codi"] = code
        return args
    if re.search(r"\b(?:plantes?|plantas?|instal[·.]?lacions?|instalaciones?)\b", text) and re.search(
            r"\b(?:residus municipals|residuos municipales|runes|escombros|residus de (?:la )?construccio|residuos de (?:la )?construccion)\b", text):
        mode = "plantes_municipals" if re.search(r"\b(?:residus municipals|residuos municipales)\b", text) else "plantes_runes"
    elif re.search(r"\b(?:deixalleri(?:a|es)|punts? verds?|puntos? limpios?)\b", text):
        mode = "deixalleries"
    elif re.search(r"\b(?:estadistiques|estadisticas|recollida selectiva|recogida selectiva)\b", text) and re.search(r"\b(?:residus|residuos|selectiva)\b", text):
        mode = "estadistiques"
    elif re.search(r"\b(?:gestors?|gestores?|transportistes?|transportistas?)\b", text) and "residu" in text:
        mode = "transportistes" if re.search(r"\btransportist", text) else "gestors"
    else:
        item = re.search(r"\b(?:on (?:puc )?(?:llen[çc](?:ar|o)|tir(?:ar|o)|recicl(?:ar|o))|"
                         r"(?:a\s*)?d[oó]nde (?:puedo )?(?:tirar|tiro|reciclar|reciclo)|"
                         r"where (?:can|do) i (?:dispose of|recycle|throw away))\s+(.*)$", question, re.I)
        if item:
            town = named_municipality(question)
            if town and re.search(r"\b(?:runa|runes|escombros|ferralla|metalls?|chatarra)\b", text):
                return {"mode": "deixalleries", "municipi": town}
            term = re.sub(r"^(?:(?:l['’])|(?:(?:el|la|les|los|las|un|una|uns|unes|a|an|the)\s+))", "", item[1], flags=re.I)
            args = {"mode": "on_va", "q": term.strip(" ?!.")}
            if re.search(r"\b(?:a)?donde\b", text):
                args["llengua"] = "es"
            elif re.search(r"\bwhere (?:can|do) i\b", text):
                args["llengua"] = "en"
            return args if args["q"] else None
        return None
    args = {"mode": mode}
    place_text = question
    if mode in PLANT_TYPES:
        if code := re.search(r"\b(?:codi|codigo|fitxa|ficha)\s+(\d{1,8})\b", text):
            return {**args, "codi": code[1]}
        if status := re.search(r"\ben (?:servei|servicio|construccio[n]?)\b", text):
            args["estat_planta"] = "construccio" if "constru" in status[0] else "servei"
            place_text = re.sub(r"\ben (?:servei|servicio|construcci[oó][n]?)\b", "", question, flags=re.I)
    if mode == "estadistiques" and (year := re.search(r"\b20\d{2}\b", text)):
        args["any"] = int(year[0])
    if mode == "deixalleries" and (postal := re.search(r"\b\d{5}\b", text)):
        args["codi_postal"] = postal[0]
    places = list(re.finditer(r"\b(?:a|al|en)\s+", place_text, re.I))
    if places:
        place = place_text[places[-1].end():].strip(" ?!.")
        if mode == "deixalleries" and (material := re.fullmatch(r"(.+?)\s+que\s+(?:accept\w*|admet\w*)\s+(.+)", place, re.I)):
            place = material[1]
            args["q"] = material[2]
        place = re.sub(r"\s+(?:(?:l['’]any|el|del|en)\s+)?20\d{2}$", "", place)
        if place and not place.isdigit() and _key(place) not in {"catalunya", "cataluna"}:
            if mode == "deixalleries":
                place = named_municipality(f"a {place}") or place
            args["comarca" if mode in REGISTERS else "municipi"] = place
    if mode in REGISTERS and (code := re.search(r"\b[ET]-[\d.]+", question, re.I)):
        args["codi"] = code[0].upper().rstrip(".")
    elif mode in REGISTERS and "comarca" not in args:
        term = re.search(r"\bresidu(?:s|os)\s+(.+)$", question, re.I)
        if term and _key(term[1]) not in {"autoritzats", "autoritzat", "autorizados", "autorizado", "de catalunya"}:
            args["q"] = term[1].strip(" ?!.")
    return args


def _entity_args(question, mode):
    args = {"mode": mode}
    text = fold(question)
    patterns = {"agents": r"A-", "negociants": r"N-", "operadors": r"OPE-",
                "srap": r"(?:09SIR|09SCR)-", "destins_vmne": r"VMNE-"}
    if code := re.search(rf"\b{patterns[mode]}\d{{3,8}}\b", question, re.I):
        args["codi"] = code[0].upper()
    if mode == "srap":
        labels = {"raee": "RAEE", "piles": "PILES", "pilas": "PILES", "envasos": "ENV", "envases": "ENV",
                  "vehicles": "VFU", "vehiculos": "VFU", "pneumatics": "PFU", "neumaticos": "PFU"}
        if flux := next((token for token in words(question) if token in labels), None):
            args["flux_srap"] = labels[flux]
        if kind := re.search(r"\b(?:individual|col\s?lectiu|colectivo)\b", text):
            args["tipus_srap"] = "individual" if kind[0] == "individual" else "collectiu"
        return args
    if mode != "destins_vmne":
        if postcode := re.search(r"\b(?:codi postal|codigo postal|cp)\s+(\d{5})\b", text):
            args["codi_postal"] = postcode[1]
        if ler := re.search(r"\bLER\s+((?:\d{2}[ -]?){2}\d{2}(?:-\d{1,2})?\*?)", question, re.I):
            args["codi_residu"] = ler[1]
    end = re.split(r"\s+(?:amb|con|codi|codigo)\s+", question, maxsplit=1, flags=re.I)[0]
    if place := re.search(r"\b(?:a|al|en)\s+([^?!.]+)$", end.strip(" ?!."), re.I):
        name = place[1].strip()
        if _key(name) not in {"catalunya", "cataluna"}:
            args["municipi"] = name
    return args
