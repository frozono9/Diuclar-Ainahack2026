"""Search published legislative records and read versioned Portal Jurídic provisions."""
import json
import re
import subprocess
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from bs4 import BeautifulSoup

from .discovery import MADRID, _download, keywords, official_url
from .sports import BASE, rows
from .text import clip, fold

DOGC = "https://dogc.gencat.cat/ca/inici/"
PORTAL = "https://portaljuridic.gencat.cat/"
DATASET = "https://analisi.transparenciacatalunya.cat/d/n6hn-rmy7"
SOURCE = BASE + "n6hn-rmy7.json"
API = "https://portaldogc.gencat.cat/eadop-rest/api/"
ELI = r"/eli/(?:es-ct|es)/[a-z]{1,8}/[0-9]{4}/[0-9]{2}/[0-9]{2}/[a-z0-9().-]+"
BASE_URI = re.compile(re.escape(PORTAL.rstrip("/")) + ELI)
RANKS = {
    "llei": "Llei", "ley": "Llei", "lei": "Llei",
    "decret": "Decret", "decreto": "Decret",
    "decret llei": "Decret llei", "decreto ley": "Decret llei",
    "decret legislatiu": "Decret legislatiu", "decreto legislativo": "Decret legislatiu",
    "ordre": "Ordre", "orden": "Ordre",
}
RANK_PATTERN = "|".join(re.escape(kind).replace(r"\ ", "[- ]") for kind in RANKS)
REFERENCE = re.compile(rf"\b({RANK_PATTERN})\s+([0-9]{{1,5}})/([0-9]{{4}})\b", re.I)
ARTICLE_NUMBER = r"[0-9]{1,5}(?:[.-][0-9]{1,4})?(?:\s+(?:bis|ter|quater|quinquies))?"
ARTICLE = re.compile(rf"\b(?:article|articulo|art\.)\s*({ARTICLE_NUMBER})\b", re.I)


def chat_args(question):
    text = fold(question)
    if re.search(r"\b(?:subscrip\w*|suscrip\w*|avisos?|alertes?|notificacions?|notificaciones?)\b", text):
        return None
    if match := REFERENCE.search(question):
        args = {"referencia": match[0]}
        if article := ARTICLE.search(text):
            args["article"] = article[1]
        if re.search(r"\b(?:consolidat[oa]?|vigent|vigente)\b", text):
            args["consolidat"] = True
        return args
    if re.search(r"\b(?:dogc|diari oficial de la generalitat|portal juridic)\b", text):
        if number := re.search(r"\bdogc\s+(?:num(?:ero)?\.?\s*)?([0-9]{2,8})\b(?![-/])", text):
            return {"mode": "sumari", "numero_dogc": number[1]}
        if (re.search(r"\b(?:sumari|sumario|numero|edicions?|edicion|avui|hoy|ahir|ayer)\b", text)
                or re.search(r"\b\d{4}-\d{2}-\d{2}\b", text)):
            args = {"mode": "sumari"}
            if day := re.search(r"\b\d{4}-\d{2}-\d{2}\b", text):
                args["dia"] = day[0]
            elif re.search(r"\b(?:avui|hoy|ahir|ayer)\b", text):
                today = datetime.now(MADRID).date()
                args["dia"] = (today - timedelta(days=bool(re.search(r"\b(?:ahir|ayer)\b", text)))).isoformat()
            return args
        if re.search(r"\b(?:anuncis?|edictes?|resolucions?)\b", text):
            return None
        query = re.sub(r"(?i)\b(?:dogc|diari oficial de la generalitat|portal jur[ií]dic|"
                       r"cerca|busca|buscar|consulta|troba|publica(?:t|ts|da|des)|sobre|normativa|"
                       r"lleis|leyes|decrets|decretos|a|al|en|del|de|el|la|les)\b", " ", question)
        query = " ".join(query.strip(" ?¿!.,").split())
        return {"q": query} if len(query) > 2 else None
    return None


def _publisher_json(path, fields, *, json_body=False):
    form = ["--header", "Content-Type: application/json", "--data", json.dumps(fields)] if json_body else [
        "--data", urlencode(fields),
    ]
    return _publisher_payload(API + path, form)


def _publisher_payload(url, form):
    response = subprocess.run(
        ["curl", "--disable", "--silent", "--fail", "--max-time", "12", "--max-filesize", "8000000",
         *form, url], check=True, capture_output=True, timeout=14,
    )
    payload = json.loads(response.stdout)
    if not isinstance(payload, dict):
        raise ValueError("Format inesperat de la resposta del DOGC.")
    return payload


def issue_summary(number, day, language, offset, limit):
    portal = f"https://dogc.gencat.cat/{language}/sumari-del-dogc/"
    result = {"estat": "sumari_no_localitzat", "font": portal, "files": [], "seguent": None}
    if day:
        calendar = _publisher_json("dogc/calendarDOGC", {"month": day.month, "year": day.year, "language": language})
        if not isinstance(calendar.get("calendar"), list):
            return {**result, "estat": "calendari_no_verificat"}
        same_day = [item for item in calendar["calendar"] if item.get("date") == day.strftime("%d/%m/%Y")]
        if not same_day or not same_day[0].get("hasDOGC"):
            return {**result, "estat": "sense_edicio_al_calendari", "dia": day.isoformat()}
        link = same_day[0].get("linkDOGC") or ""
        number = parse_qs(urlsplit(link).query).get("numDOGC", [""])[0]
    if not number and not day:
        latest = _publisher_json("dogc/summaryLastPublishedDOGC", {"language": language}).get("sumaris") or []
        number = latest[0].get("numDOGC", "") if latest else ""
    if not re.fullmatch(r"[0-9]{1,8}", str(number)):
        return result
    portal += "?" + urlencode({"numDOGC": number})
    result.update(font=portal, numero_dogc=number)
    summaries = _publisher_json("dogc/summaryDOGC", {"language": language, "numDOGC": number}).get("sumaris") or []
    selected = [item for item in summaries if str(item.get("numDOGC")) == number]
    if not selected:
        return result
    original = selected[0]
    issue_date = datetime.strptime(original["dateDOGC"], "%d/%m/%Y").date()
    if day and day != issue_date:
        return result
    records = []
    for edition in selected:
        for section in edition.get("section") or []:
            for group in section.get("header") or []:
                for item in group.get("document") or []:
                    pdf = item.get("linkDownloadDocumentPDF") or ""
                    title = BeautifulSoup(item.get("title") or "", "html.parser").get_text(" ", strip=True)
                    records.append({"titol": title, "seccio": section.get("title"), "emissor": group.get("title"),
                                    "pdf": pdf if official_url(pdf) else None})
    pdf = original.get("linkDownloadDOGCPDF") or ""
    return {**result, "estat": "sumari_publicat", "dia": issue_date.isoformat(),
            "pdf": pdf if official_url(pdf) else None, "total_entrades": len(records),
            "files": records[offset:offset + limit], "seguent": offset + limit if len(records) > offset + limit else None}


def search(query, reference, rank, validity, issue, start, end, offset, limit):
    where = []
    filters = {"$limit": limit + 1, "$offset": offset, "$order": "data_de_publicaci_del_diari DESC, :id"}
    if reference:
        match = REFERENCE.fullmatch(reference)
        if not match:
            raise ValueError("Indica una referència com ara Llei 19/2014.")
        kind, number, year = match.groups()
        kind = fold(kind).replace("-", " ")
        reference_rank = RANKS.get(kind)
        if not reference_rank or (rank and rank != reference_rank):
            raise ValueError("El rang i la referència han de correspondre al mateix tipus de norma.")
        rank = reference_rank
        variants = {alias for alias, label in RANKS.items() if label == rank}
        variants |= {alias.replace(" ", "-") for alias in variants if " " in alias}
        identifier = f"{int(number)}/{year}"
        tests = [f"lower({column}) LIKE '{alias} {identifier}{endmark}'"
                 for column in ("t_tol_de_la_norma", "t_tol_de_la_norma_es")
                 for alias in sorted(variants) for endmark in (",%", " %", ".%")]
        where.append("(" + " OR ".join(tests) + ")")
        # Original publication first when the catalogue lists later translations as separate rows.
        filters["$order"] = "data_de_publicaci_del_diari ASC, :id"
    if rank:
        filters["rang_de_norma"] = rank
    if validity:
        filters["vig_ncia_de_la_norma"] = validity
    if issue:
        filters["n_mero_de_diari"] = issue
    if query:
        filters["$q"] = query
    if start:
        where.append(f"data_de_publicaci_del_diari >= '{start.isoformat()}T00:00:00'")
    if end:
        where.append(f"data_de_publicaci_del_diari <= '{end.isoformat()}T23:59:59.999'")
    if where:
        filters["$where"] = " AND ".join(where)
    url, found = rows(SOURCE, **filters)
    records = []
    for item in found[:limit]:
        item = dict(item)
        links = {
            "publicacio_html": "format_html", "publicacio_pdf": "format_pdf",
            "publicacio_html_es": "url_es_formato_html", "publicacio_pdf_es": "url_es_formato_pdf",
            "portal_juridic": "url_ltima_versi_format_html",
        }
        record = {label: item.get(field, {}).get("url") for label, field in links.items()}
        record.update({field: item[field] for field in (
            "t_tol_de_la_norma", "t_tol_de_la_norma_es", "rang_de_norma", "data_del_document",
            "data_de_publicaci_del_diari", "diari_oficial", "n_mero_de_diari", "n_mero_de_control",
            "vig_ncia_de_la_norma") if field in item})
        records.append(record)
    return {"estat": "registres_publicats" if records else "sense_resultats", "abast": "normativa_indexada",
            "font": DATASET, "url_consulta": url, "portal": DOGC, "files": records,
            "seguent": offset + limit if len(found) > limit else None}


def _provisions(entries):
    for entry in entries:
        title = BeautifulSoup(entry.get("title") or "", "html.parser").get_text(" ", strip=True)
        if markup := entry.get("text"):
            description = BeautifulSoup(entry.get("description") or "", "html.parser").get_text(" ", strip=True)
            text = BeautifulSoup(markup, "html.parser").get_text("\n", strip=True)
            yield {"precepte": title, "titol": description, "text": text}
        yield from _provisions(entry.get("children") or [])


def consolidated(eli, language, version, article, query, offset, limit):
    base = eli.rstrip("/")
    if not BASE_URI.fullmatch(base):
        raise ValueError("Indica l’identificador ELI base del Portal Jurídic.")
    code = {"ca": "cat", "es": "spa", "oc": "oci"}[language]
    date_path = "/" + version.strftime("%Y%m%d") if version else ""
    url = f"{base}/con{date_path}/{code}/html"
    result = {"url": url, "font": url, "eli": base, "estat": "versio_no_verificada",
              "abast": "text_consolidat_informatiu", "files": [], "seguent": None}
    try:
        _, _, body = _download(url)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (404, 410):
            return result
        raise
    soup = BeautifulSoup(body, "html.parser")
    fields = {}
    for param, field in (("documentId", "documentIdRequest"), ("validity", "validityRequest"),
                         ("traceabilityStandard", "traceabilityRequest")):
        tag = soup.find("input", id=field)
        if not tag or not re.fullmatch(r"[0-9]{1,12}", tag.get("value", "")):
            return result
        fields[param] = tag["value"]
    expressions = set()
    for meta in soup.select('meta[about][property$="#is_realized_by"][resource]'):
        link = meta["resource"]
        if re.fullmatch(re.escape(base) + rf"/con/[0-9]{{8}}/{code}", link):
            expressions.add(link)
    if len(expressions) != 1:
        return result
    expression = expressions.pop()
    published_date = expression.split("/")[-2]
    if version and version.strftime("%Y%m%d") != published_date:
        return result
    fields["language"] = language
    try:
        document = _publisher_json("pjc/documentPJC", fields)
    except (OSError, subprocess.SubprocessError, ValueError):
        return result
    if not isinstance(document, dict) or not document.get("textConsolidated"):
        return result
    returned = document.get("uriELI") or {}
    if any(str(returned.get(name)) != fields[name] for name in ("documentId", "validity", "traceabilityStandard")):
        return result
    result.update(titol=BeautifulSoup(document.get("titleDocument") or "", "html.parser").get_text(" ", strip=True),
                  data_versio=f"{published_date[:4]}-{published_date[4:6]}-{published_date[6:]}",
                  id_versio=fields["validity"], vigent_al_portal=document.get("current"), url=expression + "/html")
    provisions = list(_provisions(document.get("bodyDocument") or []))
    if not provisions and document.get("textDocument") and not article:
        provisions = list(_provisions([{"text": document["textDocument"]}]))
    if article:
        provisions = [entry for entry in provisions if (match := ARTICLE.fullmatch(fold(entry["precepte"])))
                      and match[1] == fold(article)]
        status = "precepte_no_extret"
    else:
        status = "text_no_extret"
    if query:
        tokens = keywords(query)
        provisions.sort(key=lambda entry: len(tokens & keywords(entry["titol"] + " " + entry["text"])), reverse=True)
    result.update(estat="text_public" if provisions else status,
                  files=[{**entry, "text": clip(entry["text"], 6000),
                          "text_truncat": len(entry["text"]) > 6000} for entry in provisions[offset:offset + limit]],
                  seguent=offset + limit if len(provisions) > offset + limit else None)
    return result
