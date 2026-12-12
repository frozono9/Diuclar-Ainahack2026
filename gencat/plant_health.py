"""Public plant-health notices, notice stations and professional registers."""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from io import BytesIO
from time import time
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .agriculture import BASE
from .discovery import _download, official_url
from .text import fold, words

PLANT = BASE + "ambits/agricultura/dar_sanitat_vegetal_nou/"
NOTICE = PLANT + "avisos-fitosanitaris/"
LOCAL = "https://ruralcat.gencat.cat/web/guest/avisos.fitosanitaris"
SUBSCRIPTIONS = "https://ruralcat.gencat.cat/web/guest/subscripcions"
REGISTER_GUIDE = BASE + "serveis/registres-oficials/agricultura-sanitat-vegetal-mon-agrari/"
ROPVEG = REGISTER_GUIDE + "registre-oficial-empreses-proveidores-material-vegetal/"
ROPCAT = REGISTER_GUIDE + "registre-oficial-productors-operadors-mitjans-defensa-fitosanitaria-catalunya/"
SOURCES = {"mesos": NOTICE, "avisos": NOTICE, "estacions": NOTICE, "avisos_locals": LOCAL, "ropveg": ROPVEG, "adv": ROPCAT}
MONTHS = "gener febrer marc abril maig juny juliol agost setembre octubre novembre desembre".split()
GROUPS = {"llenyosos": "cultius llenyosos", "horticoles": "horticoles", "extensius": "cultius extensius",
          "espais_verds": "espais verds"}
VEG_FIELDS = ("codi_prove_dor nom_empresa municipi comarca demarcaci_territorial productor comerciant autoconsum "
              "empresa_jardineria col_lecci_bot_nica maquila_de_llavors comerciant_fusta marcador_d_embalatges")
ADV_FIELDS = ("entitat municipi comarca fruiters c_trics vinya olivera fruits_secs horta ornamental extensius arr_s "
              "forestals producci_integrada producci_ecol_gica viveristes servei_territorial")
DATA = {"ropveg": ("jkpt-i8eh", VEG_FIELDS), "adv": ("2un9-r6w4", ADV_FIELDS)}
TITLE_SUFFIX = re.compile(r"\s*[.]?\s*[\(]?Obre en una nova finestra[\)]?[.]?$", re.I)


def clean_title(value):
    return TITLE_SUFFIX.sub("", value.strip()).strip()


def period_from_title(title):
    match = re.fullmatch(rf"({'|'.join(MONTHS)})\s+(20\d{{2}})", fold(clean_title(title)))
    return f"{match[2]}-{MONTHS.index(match[1])+1:02d}" if match else None


def _normal(value):
    return " ".join(words(value or ""))


def _location_key(value):
    articles = {"el", "la", "l", "els", "les"}
    tokens = words(value or "")
    if tokens and tokens[0] in articles:
        tokens = tokens[1:]
    if tokens and tokens[-1] in articles:
        tokens = tokens[:-1]
    return " ".join(tokens)


def _page(base, rows, offset, limit):
    end = offset + limit
    return {**base, "estat": "resultats_publicats" if rows else "sense_resultats", "total": len(rows),
            "resultats": rows[offset:end], "seguent": end if end < len(rows) else None}


@lru_cache(maxsize=16)
def _soup(url, hour):
    final, _, body = _download(url, timeout=12)
    return final, BeautifulSoup(body, "html.parser")


def _editions(hour):
    url, soup = _soup(NOTICE, hour)
    rows = {}
    for anchor in soup.select("main a[href]"):
        title = clean_title(anchor.get_text(" ", strip=True))
        target = urljoin(url, anchor["href"])
        if (period := period_from_title(title)) and target.startswith(NOTICE) and official_url(target):
            rows[period] = {"periode": period, "titol": title, "url": target}
    if not rows:
        raise ValueError("L'índex no publica cap edició recognoscible.")
    return [rows[key] for key in sorted(rows, reverse=True)]


def _documents(edition, group, hour):
    source, soup = _soup(edition["url"], hour)
    keys = {name: key for key, name in GROUPS.items()}
    rows = []
    for anchor in soup.select("main a[href]"):
        target = urljoin(source, anchor["href"])
        if not urlsplit(target).path.lower().endswith(".pdf") or not official_url(target):
            continue
        heading = anchor.find_previous("h2")
        title = heading.get_text(" ", strip=True) if heading else ""
        key = keys.get(fold(title))
        if key and (not group or key == group):
            rows.append({"grup": key, "titol": title, "url": target, "pagina_edicio": source})
    return rows


def _search_pdf(row, query, period):
    try:
        _, mime, body = _download(row["url"], max_bytes=6_000_000, timeout=14)
        if "application/pdf" not in mime and not body.startswith(b"%PDF"):
            return {**row, "estat": "format_no_reconegut"}
        reader = PdfReader(BytesIO(body))
        if not 0 < len(reader.pages) <= 35:
            return {**row, "estat": "lectura_no_verificada"}
        pages = [page.extract_text() or "" for page in reader.pages]
        year, month = period.split("-")
        title = " ".join(fold(pages[0][:600]).split())
        if not re.search(rf"\b{MONTHS[int(month)-1]}\s+(?:de\s+)?{year}\b", title):
            return {**row, "estat": "data_document_no_verificada"}
        terms = set(words(query))
        matches = [i for i, page in enumerate(pages, 1) if terms <= set(words(page))]
        return {**row, "estat": "coincidencies" if matches else "sense_coincidencies", "pagines": matches}
    except httpx.HTTPStatusError as exc:
        return {**row, "estat": "font_no_disponible", "http_font": exc.response.status_code}
    except (httpx.HTTPError, PdfReadError, ValueError, TypeError):
        return {**row, "estat": "lectura_no_verificada"}


def _stations(hour):
    _, soup = _soup(NOTICE, hour)
    rows = []
    for table in soup.select("main table"):
        if "estacions i subestacions" not in fold(table.get_text(" ", strip=True)[:150]):
            continue
        for tr in table.select("tr"):
            cells = [c.get_text(" ", strip=True) for c in tr.select("td")]
            if len(cells) == 5:
                name, address, phone, email, crops = cells
                rows.append({"estacio": name, "adreca": address, "telefon_avisos": phone,
                             "correu_servei": email, "cultius_font": crops})
    if not rows:
        raise ValueError("La taula d'estacions ha canviat.")
    return rows


def _local(hour):
    url, soup = _soup(LOCAL, hour)
    rows = {}
    for anchor in soup.select("a[href]"):
        title = anchor.get_text(" ", strip=True)
        target = urljoin(url, anchor["href"])
        path = urlsplit(target).path
        if not title or not official_url(target) or not (
            re.search(r"/documents/[0-9]+/[0-9]+/[^/]+\.pdf/", path, re.I)
            or "/documents/d/guest/avis-del-" in path
        ):
            continue
        date = re.search(rf"avis-del-(?:dia-)?(\d{{1,2}})-de-({'|'.join(MONTHS)})-de-(20\d{{2}})", fold(path))
        rows.setdefault(target, {"estacio": title, "url": target, "data_enllac": (
            f"{date[3]}-{MONTHS.index(date[2])+1:02d}-{int(date[1]):02d}" if date else None)})
    if not rows:
        raise ValueError("El directori de RuralCat no mostra documents d'estacions.")
    return list(rows.values())


@lru_cache(maxsize=4)
def _registry(mode, hour):
    identifier, names = DATA[mode]
    fields = names.split()
    source = f"https://analisi.transparenciacatalunya.cat/resource/{identifier}.json"
    _, _, metadata = _download(f"https://analisi.transparenciacatalunya.cat/api/views/{identifier}.json", timeout=12)
    updated = json.loads(metadata).get("rowsUpdatedAt")
    rows = []
    for offset in range(0, 10_000, 500):
        _, _, raw = _download(source, params={"$select": ",".join(fields), "$limit": 500,
                                              "$offset": offset, "$order": ":id"}, timeout=12)
        page = json.loads(raw)
        if not isinstance(page, list) or any(not isinstance(item, dict) for item in page):
            raise ValueError("L'exportació del registre té un format desconegut.")
        rows.extend({name: item[name] for name in fields if item.get(name)} for item in page)
        if len(page) < 500:
            return source, updated, rows
    raise ValueError("El registre supera el límit de lectura.")


def lookup(mode, period, group, municipality, county, code, query, offset, limit):
    base = {"mode": mode, "font": SOURCES[mode]}
    hour = int(time()) // 3600
    if mode in DATA:
        source, updated, rows = _registry(mode, hour)
        filters = {"municipi": municipality, "comarca": county}
        terms = set(words(query or ""))
        rows = [r for r in rows if all(not val or _location_key(r.get(k)) == _location_key(val) for k, val in filters.items())
                and (not code or _normal(r.get("codi_prove_dor")) == _normal(code))
                and terms <= set(words(" ".join(str(v) for v in r.values())))]
        return _page({**base, "url_consulta": source, "actualitzacio_font_unix": updated}, rows, offset, limit)
    if mode in {"estacions", "avisos_locals"}:
        rows = _stations(hour) if mode == "estacions" else _local(hour)
        terms = set(words(query or ""))
        rows = [r for r in rows if terms <= set(words(" ".join(r.get(k, "") for k in ("estacio", "adreca", "cultius_font"))))]
        return _page({**base, "subscripcions": SUBSCRIPTIONS}, rows, offset, limit)
    editions = _editions(hour)
    if mode == "mesos":
        return _page(base, [row for row in editions if not period or row["periode"] == period], offset, limit)
    edition = next((row for row in editions if not period or row["periode"] == period), None)
    if edition is None:
        return {**base, "estat": "edicio_no_enllacada", "periodes_publicats": [row["periode"] for row in editions],
                "resultats": [], "total": 0, "seguent": None}
    rows = _documents(edition, group, hour)
    base.update(periode=edition["periode"], url_consulta=edition["url"])
    if query and rows:
        with ThreadPoolExecutor(max_workers=len(rows)) as executor:
            checked = list(executor.map(lambda row: _search_pdf(row, query, edition["periode"]), rows))
        failures = [row for row in checked if row["estat"] not in {"coincidencies", "sense_coincidencies"}]
        hits = [row for row in checked if row["estat"] == "coincidencies"]
        result = _page({**base, "documents_no_verificats": failures, "documents_comprovats": len(checked)}, hits,
                       offset, limit)
        return {**result, "estat": "resultat_parcial"} if failures else result
    return _page(base, rows, offset, limit)


def arguments(question):
    text = fold(question)
    if re.search(r"\b(?:alta|baixa|subscri\w*|inscri\w*|registrar|tramitar|reconeixement|renovar|carnet|pagament|"
                 r"modificar|modificacio|comunicar)\b", text):
        return None
    if re.search(r"\b(?:ropveg|roepmv|registre d.operadors professionals de vegetals)\b", text):
        args = {"mode": "ropveg"}
        if code := re.search(r"\bES\d{8,12}\b", question, re.I):
            args["codi"] = code[0].upper()
        elif place := re.search(r"\b(?:a|en)\s+(.+?)[?!.]*$", question, re.I):
            args["municipi"] = place[1]
        return args
    if re.search(r"\b(?:agrupacions? de defensa vegetal|adv registrades)\b", text):
        args = {"mode": "adv"}
        if place := re.search(r"\b(?:a|en)\s+(.+?)[?!.]*$", question, re.I):
            args["municipi"] = place[1]
        return args
    if not re.search(r"\b(?:avisos? fitosanitaris?|sanitat vegetal|xecac)\b", text):
        return None
    if re.search(r"\b(?:estacio(?:ns)?|contestadors?|telefon)\b", text):
        mode = "estacions"
    elif re.search(r"\b(?:locals?|ruralcat)\b", text):
        mode = "avisos_locals"
    elif re.search(r"\b(?:arxiu|edicions|mesos|anteriors)\b", text):
        mode = "mesos"
    else:
        mode = "avisos"
    result = {"mode": mode}
    if mode in {"avisos_locals", "estacions"}:
        if place := re.match(r".*\b(?:a|en|de)\s+(.+?)[?!.]*$", question, re.I):
            result["q"] = place[1]
        return result
    if period := re.search(r"\b20\d{2}-(?:0[1-9]|1[0-2])\b", text):
        result["periode"] = period[0]
    elif date := re.search(rf"\b({'|'.join(MONTHS)})\s+(?:de\s+)?(20\d{{2}})\b", text):
        result["periode"] = f"{date[2]}-{MONTHS.index(date[1])+1:02d}"
    if mode == "avisos":
        for key, label in GROUPS.items():
            if label in text:
                result["grup"] = key
                break
        if query := re.search(r"\b(?:sobre|per a)\s+(.+?)[?!.]*$", question, re.I):
            result["q"] = query[1]
    return result
