"""Public fares, calculator matrices and recharge points of Catalonia's regional ATMs."""
import ast
import json
import re
from decimal import Decimal
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from .discovery import _download, official_url
from .tmobilitat import ROUTES as BARCELONA_ROUTES, _key, _names, _page, chat_args as barcelona_args

PORTALS = {
    "girona": "https://www.atmgirona.cat/",
    "lleida": "https://atmlleida.cat/",
    "tarragona": "https://www.atmcamptarragona.cat/",
}
NOTICES = "https://www.atm.cat/ca/web/observatori/w/tarifes-del-sistema-de-tp-dogc"
REGIONAL_PATHS = {"tarifes": "tarifes/", "titols": "tarifes/", "municipis": "comptador-de-zones/",
                  "trajecte": "comptador-de-zones/", "punts": "xarxa-de-venda-i-recarrega/",
                  "serveis": "xarxa-de-venda-i-recarrega/"}
NOTICE_PATTERN = r"Tarifes ATM (Barcelona|Girona|Lleida|Camp de Tarragona) (20\d{2})(?:\s*-\s*(.+))?"
REGIONS = {"Barcelona": "barcelona", "Girona": "girona", "Lleida": "lleida", "Camp de Tarragona": "tarragona"}


def source_for(args):
    mode = args["mode"]
    area = args.get("ambit", "barcelona")
    if mode == "anuncis":
        return NOTICES
    return BARCELONA_ROUTES[mode] if area == "barcelona" else PORTALS[area] + REGIONAL_PATHS[mode]


def _html(url):
    source, _, body = _download(url, timeout=15)
    return source, BeautifulSoup(body, "html.parser")


def notices(area, year, offset, limit):
    source, soup = _html(NOTICES)
    records = {}
    for anchor in soup.select("a[href]"):
        label = anchor.get_text(" ", strip=True)
        if match := re.fullmatch(NOTICE_PATTERN, label, re.I):
            zone_area = REGIONS[next(name for name in REGIONS if name.casefold() == match[1].casefold())]
            url = urljoin(source, anchor["href"])
            if zone_area != area or (year and int(match[2]) != year) or not official_url(url):
                continue
            records[url] = {"titol": label, "any": int(match[2]), "url": url, "tipus": match[3] or "anunci"}
    results = sorted(records.values(), key=lambda row: row["any"], reverse=True)
    return {**_page(results, offset, limit), "font": source, "mode": "anuncis", "ambit": area,
            "estat": "anuncis_publicats" if results else "sense_coincidencies"}


def _rows(main):
    for section in main.select("section.elementor-inner-section"):
        cols = [cell.get_text(" ", strip=True) for cell in section.select(
            ":scope > .elementor-container > .elementor-column")]
        if len(cols) > 1 and cols[0]:
            heading = section.find_previous("h2")
            yield (heading.get_text(" ", strip=True) if heading else ""), cols


def fares(mode, area, title, zones, profile, year, offset, limit):
    source, soup = _html(source_for({"mode": mode, "ambit": area}))
    main = soup.select_one("main")
    if not main or not (published := re.search(r"\b(20\d{2})\b", main.get_text(" ", strip=True))):
        raise ValueError("No s’ha pogut identificar l’any de la tarifa regional.")
    period = int(published[1])
    base = {"mode": mode, "ambit": area, "any_publicat": period, "font": source,
            "font_anuncis": NOTICES, "elegibilitat": "no_verificada"}
    if year and year != period:
        return {**base, **_page([], offset, limit), "estat": "any_no_publicat"}
    records = []
    previous = None
    headers = []
    for section, (name, *cells) in _rows(main):
        if section != previous:
            headers = []
            previous = section
        if _key(name) in {"titol", "titol de transport", "titols de transport"}:
            headers = cells
            continue
        name = re.sub(r"(?i)^T\s*-\s*", "T-", name)
        discount = None
        if "families" in _key(section):
            if re.search(r"\b(?:general|G)$", name, re.I):
                discount = "general"
            elif re.search(r"\b(?:especial|E)$", name, re.I):
                discount = "especial"
        jobseeker = "atur" in _key(section).split()
        if jobseeker and _key(name) == "t mes":
            name = "T-MES aturat"
        support = bool(re.search(r"\b(?:targetes|emissio)\b", _key(section + " " + name))
                       or _key(name).startswith(("anonima", "personalitzada", "perzonalitzada")))
        if not headers and not support:
            continue
        rows = []
        for label, cell in zip([section] if support or not headers else headers, cells):
            cost = re.fullmatch(r"\s*(\d+(?:[,.]\d{1,2})?)\s*€\s*", cell)
            free = _key(cell) in {"gratuit", "gratuita"}
            if not cost and not free:
                continue
            covered = [int(n) for n in re.findall(r"\b[1-4]\b", label)] if not support else []
            if zones is not None and (support or covered and zones not in covered or not covered and zones != 1):
                continue
            if profile is not None and profile != discount:
                continue
            price = format(Decimal(cost[1].replace(",", ".")) if cost else Decimal(0), ".2f")
            rows.append({"etiqueta": f"{label}: {cell}", "zones": covered[0] if len(covered) == 1 else None,
                         "zones_aplicables": covered, "perfil": discount, "preu_eur": price})
        if rows:
            records.append({"titol": name, "imports": rows, "categoria": "suport" if support else "titol",
                            "seccio_publicada": section, "url": source})
    if not records and not (zones or profile):
        raise ValueError("No s’han trobat imports llegibles al catàleg regional.")
    if title:
        key = _key(title)
        exact = [item for item in records if _key(item["titol"]) == key]
        records = exact if exact and not profile else [item for item in records if key in _key(item["titol"])]
    return {**base, **_page(records, offset, limit), "estat": "tarifes_publicades" if records else "sense_coincidencies"}


def _js_data(text):
    matrix = json.loads(re.search(r"\bmz\s*=\s*(\[[\d\s,\[\]]+\])", text)[1])
    symbols = {key: int(index) for key, index in re.findall(r"\b(Z[\d_]+)\s*=\s*(\d+)", text)}
    table = {left: {right: matrix[i][j] for right, j in symbols.items()} for left, i in symbols.items()}
    pairs = ast.literal_eval(re.search(r"\blimitrofs\s*=\s*(\[.*?\])\s*(?:[,;])\s*(?:var\s+)?parades\s*=", text, re.S)[1])
    block = re.search(r"\bparades\s*=\s*\{(.*)\}\s*;", text, re.S)[1]
    records = {}
    for match in re.finditer(r'(?:"([^"]+)"|(\w+))\s*:\s*\{\s*z\s*:\s*(Z[\d_]+)\s*,\s*nom\s*:\s*("(?:[^"\\]|\\.)*")\s*\}', block):
        key = match[1] or match[2]
        label = re.sub(r"\s*/\s*zona\s*\d+$", "", json.loads(match[4]), flags=re.I)
        records[key] = {"nom": label, "zona": match[3]}
    return records, table, pairs


def _counter(area):
    source, soup = _html(source_for({"mode": "municipis", "ambit": area}))
    if area == "lleida":
        script = soup.select_one("script#ic-atm-fares-counter-js-extra")
        raw = script.get_text() if script else soup.get_text()
        match = re.search(r"\bvar icAtmFaresCounter\s*=\s*(\{[^\n]+\});", raw)
        if match is None:
            match = next((m for node in soup.select("script") if (m := re.search(
                r"\bvar icAtmFaresCounter\s*=\s*(\{[^\n]+\});", node.get_text()))), None)
        data = json.loads(match[1])["data"]
        return source, source, data["parades"], data["salts"], data["limitrofs"]
    node = soup.select_one('script[id^="atm-zone-counter-"][id$="-zones-js"][src]')
    if node is None:
        raise ValueError("No s’ha trobat l’arxiu del comptador regional.")
    asset = urljoin(source, node["src"])
    data_source, _, raw = _download(asset, timeout=15)
    return source, data_source, *_js_data(raw.decode("utf-8-sig"))


def _lookup(records, name):
    return [(key, row) for key, row in records.items() if _key(name) in _names(row["nom"])]


def _public_stop(row):
    return {"municipi": row["nom"], "sector_tarifari": row["zona"]}


def zoning(mode, area, municipality, destination, pair, offset, limit):
    source, data_source, records, table, neighbours = _counter(area)
    if not records or not table:
        raise ValueError("El comptador regional no ha retornat les dades.")
    base = {"font": source, "font_dades": data_source, "mode": mode, "ambit": area}
    if mode == "municipis":
        entries = [_public_stop(row) for _, row in _lookup(records, municipality)] if municipality else [
            _public_stop(row) for row in records.values()]
        return {**base, **_page(entries, offset, limit), "estat": "municipis_publicats" if entries else "sense_coincidencies"}
    if pair:
        candidates = [(pair[:match.start()].strip(), pair[match.end():].strip())
                      for match in re.finditer(r"\s+(?:fins a|hasta|i|y)\s+", pair, re.I)]
        matches = [(left, right) for left, right in candidates if _lookup(records, left) and _lookup(records, right)]
        if len(matches) != 1:
            return {**base, "estat": "municipi_no_identificat", "text_consultat": pair}
        municipality, destination = matches[0]
    origins, targets = _lookup(records, municipality), _lookup(records, destination)
    if len(origins) != 1 or len(targets) != 1:
        return {**base, "estat": "municipi_no_identificat", "opcions_origen": [_public_stop(row) for _, row in origins],
                "opcions_desti": [_public_stop(row) for _, row in targets]}
    (origin_key, origin), (target_key, target) = origins[0], targets[0]
    adjacent = any({left, right} == {origin_key, target_key} for left, right in neighbours)
    value = 1 if adjacent else table.get(origin["zona"], {}).get(target["zona"])
    return {**base, "estat": "zones_publicades" if value else "combinacio_no_publicada",
            "origen": _public_stop(origin), "desti": _public_stop(target), "zones": value,
            "excepcio_limitrof": adjacent, "abast": "comptador_public_regional", "validesa_itinerari_concret": "no_verificada"}


def points(mode, area, municipality, service, offset, limit):
    source, soup = _html(source_for({"mode": mode, "ambit": area}))
    base = {"font": source, "mode": mode, "ambit": area, "obertura_en_temps_real": "no_verificada"}
    if mode == "serveis" or service:
        return {**base, **_page([], offset, limit), "estat": "codis_de_servei_no_publicats"}
    group, title, addresses = (".ic-atm-tn-town", ".ic-atm-tn-town-name", ".ic-atm-tn-addr") if area == "lleida" else (
        ".location-group", ".location-name", ".location-address")
    listing = soup.select(group)
    if not listing:
        raise ValueError("No s’ha pogut llegir el directori regional de recàrrega.")
    records = []
    for town in listing:
        name = town.select_one(title).get_text(" ", strip=True)
        if not municipality or _key(municipality) in _names(name):
            records.extend({"municipi": name, "adreca": " ".join(address.get_text(" ", strip=True).split())}
                           for address in town.select(addresses) if address.get_text(strip=True))
    return {**base, **_page(records, offset, limit), "estat": "punts_publicats" if records else "sense_coincidencies"}


def chat_args(question):
    key = _key(question)
    match = re.search(r"\batm (?:d |de |area de )?(?:camp de )?(girona|lleida|tarragona|barcelona)\b", key)
    area = match[1] if match else None
    if re.search(r"\b(?:dogc|anuncis|anuncios)\b", key) and area and re.search(r"\b(?:tarifes|tarifas)\b", key):
        year = re.search(r"\b20\d{2}\b", key)
        return {"mode": "anuncis", "ambit": area, **({"any": int(year[0])} if year else {})}
    if area and area != "barcelona":
        name = re.search(r"\b(t[\s-]*(?:mes|jove|16|10(?:/30)?|50/30|70/90))(?!\w)", question, re.I)
        if name and re.search(r"\b(?:precio|preu|cost\w*|tarif\w*|val|cuesta)\b", key):
            args = {"mode": "tarifes", "ambit": area, "titol": name[0]}
            if zone := re.search(r"\b([1-4]) zon[ae]s?\b", key):
                args["zones"] = int(zone[1])
            if re.search(r"\b(?:atur|aturat|desempleo)\b", key) and _key(name[0]) == "t mes":
                args["titol"] = "T-MES aturat"
            if family := re.search(r"\b(?:general|especial)\b", key):
                args["perfil"] = family[0]
            if year := re.search(r"\b20\d{2}\b", key):
                args["any"] = int(year[0])
            return args
        if re.search(r"\b(?:tarifes|tarifas|preus|precios)\b", key):
            return {"mode": "tarifes", "ambit": area}
        if re.search(r"\b(?:punts de (?:venda|recarrega)|puntos de (?:venta|recarga))\b", key):
            place = re.search(r"\b(?:a|en)\s+([^?.!]+)\s*[?.!]*$", question, re.I)
            return {"mode": "punts", "ambit": area, **({"municipi": place[1].strip()} if place else {})}
    if area:
        question = re.sub(
            r"\s+(?:a|en|amb|con)\s+(?:l['’]|la )?atm\s+(?:de |d['’])?(?:camp de )?"
            r"(?:girona|lleida|tarragona|barcelona)\s*[?.!]*$", "", question, flags=re.I,
        )
    if args := barcelona_args(question):
        return {**args, **({"ambit": area} if area else {})}
    return None
