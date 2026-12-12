"""Search the official gazette across issues and locate the notification supplement."""
import re
from datetime import date, datetime
from typing import Annotated, Literal
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from bs4 import BeautifulSoup
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .discovery import official_url
from .legislation import API, _publisher_json, _publisher_payload, chat_args as law_args
from .text import fold

BASE = "https://dogc.gencat.cat/"
RESULTS = BASE + "ca/inici/resultats/"
SUPPLEMENT = BASE + "ca/sumari-del-suplement/"
SERVLET = "https://portaldogc.gencat.cat/utilsEADOP/AppJava/PortalJuridicAJAXServlet"
CATALOGS = {
    "rang": "getListRange", "seccio": "getListSection", "emissor": "getListIssuingAuthority",
    "territori": "getListGeographicDescriptor", "tema": "getListThematicDescriptor",
    "organisme": "getListOrganizationDescriptor",
}
CODES = {"rang": "range", "seccio": "sectionDOGC", "emissor": "issuingAuthority",
         "territori": "geographicDescriptor", "tema": "thematicDescriptor", "organisme": "organizationDescriptor"}
LEGACY_LISTS = {"rang": 105, "tema": 107, "emissor": 108}
KINDS = {"resolucio": "009", "resolucions": "009", "resolucion": "009", "resoluciones": "009",
         "edicte": "011", "edictes": "011", "edicto": "011", "edictos": "011",
         "anunci": "012", "anuncis": "012", "anuncio": "012", "anuncios": "012"}
ORDER = {"rang": "6", "recent": "3", "antic": "4"}
CODE = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9]{1,16}$")]
CODE_LIST = Annotated[list[CODE], Field(max_length=12)]
RESULT_CAP = 2000


class GazetteFilters(BaseModel):
    """Dates and codes published by the DOGC search filter catalogues."""
    model_config = ConfigDict(extra="forbid")
    des_de: date | None = None
    fins_a: date | None = None
    disposicio_des_de: date | None = None
    disposicio_fins_a: date | None = None
    rang: CODE_LIST = Field(default_factory=list)
    seccio: CODE_LIST = Field(default_factory=list)
    emissor: CODE_LIST = Field(default_factory=list)
    territori: CODE_LIST = Field(default_factory=list)
    tema: CODE_LIST = Field(default_factory=list)
    organisme: CODE_LIST = Field(default_factory=list)
    nomes_vigents: bool = False
    aranes: bool = False


def _plain(markup):
    return BeautifulSoup(markup or "", "html.parser").get_text(" ", strip=True)


def _iso(raw):
    return datetime.strptime(raw, "%d/%m/%Y").date().isoformat() if raw else None


def _page(source, language):
    return source.replace("/ca/", f"/{language}/", 1)


def _source_link(url):
    if not isinstance(url, str):
        return None
    url = quote(url, safe=":/?&=%+@;,#[]()!'")
    return url if official_url(url) else None


def _result(entry, language):
    identifier = str(entry.get("idDocument") or "")
    if not re.fullmatch(r"[0-9]{1,12}", identifier):
        raise ValueError("El DOGC ha retornat una referència de document inesperada.")
    original = f"{BASE}{language}/document-del-dogc/?documentId={identifier}"
    result = {"id": identifier, "titol": _plain(entry.get("title")), "publicacio": _iso(entry.get("date")),
              "url": original, "pdf": _source_link(entry.get("linkDownloadPDF"))}
    if link := entry.get("linkConsolidatedText"):
        related = parse_qs(urlsplit(link).query).get("documentId", [""])[0]
        if re.fullmatch(r"[0-9]{1,12}", related):
            result["portal_juridic"] = f"https://portaljuridic.gencat.cat/{language}/document-del-pjur/?documentId={related}"
    if isinstance(entry.get("current"), bool):
        result["vigent_al_cercador"] = entry["current"]
    return result


def search(query, filters, language, full_text, order, offset, limit):
    dates = {
        "publicationDateInitial": filters.des_de, "publicationDateFinal": filters.fins_a,
        "dispositionDateInitial": filters.disposicio_des_de, "dispositionDateFinal": filters.disposicio_fins_a,
    }
    for first, last in ((filters.des_de, filters.fins_a), (filters.disposicio_des_de, filters.disposicio_fins_a)):
        if first and last and first > last:
            raise ValueError("La data inicial ha de precedir la data final.")
    if not (query or filters.aranes or filters.nomes_vigents or any(dates.values())
            or any(getattr(filters, key) for key in CODES)):
        raise ValueError("Indica un terme, una data o un filtre del DOGC.")
    fields = {"typeSearch": "1", "value": query or "", "title": not full_text,
              "expandSearchFullText": full_text, "current": filters.nomes_vigents,
              "noCurrent": False, "aranese": filters.aranes,
              "orderBy": ORDER[order], "numResultsByPage": "50", "advanced": True, "language": language,
              **{api: getattr(filters, key) for key, api in CODES.items()},
              **{key: value.strftime("%d/%m/%Y") if value else "" for key, value in dates.items()}}
    page, skip = divmod(offset, 50)

    def fetch(index):
        payload = _publisher_json("dogc/searchDOGC", {**fields, "page": str(index + 1)}, json_body=True)
        count = payload.get("numResultSearch")
        if isinstance(count, str) and re.fullmatch(r"-?[0-9]+", count):
            count = int(count)
        entries = payload.get("resultSearch")
        if not isinstance(count, int) or count < 0 and count != -RESULT_CAP:
            raise ValueError("El cercador no ha retornat un recompte vàlid.")
        if entries is None and count == 0:
            entries = []
        if not isinstance(entries, list):
            raise ValueError("El cercador no ha retornat una llista de resultats.")
        return payload, count, entries

    payload, count, first = fetch(page)
    end = min(offset + limit, RESULT_CAP) if count == -RESULT_CAP else offset + limit
    size = max(0, end - offset)
    window = first[skip:]
    if len(window) < size and len(first) == 50 and (count == -RESULT_CAP or count > (page + 1) * 50):
        _, next_count, following = fetch(page + 1)
        window += following
        count = next_count
    available = end < (RESULT_CAP if count == -RESULT_CAP else count) and (
        len(window) > size or len(window) == size and (count >= 0 or end % 50 == 0)
    )
    files = [_result(item, language) for item in window[:size]]
    return {"estat": "resultats_publicats" if files else "sense_resultats",
            "font": _page(RESULTS, language), "font_dades": API + "dogc/searchDOGC",
            "recompte": None if count == -RESULT_CAP else count, "recompte_limitat": count == -RESULT_CAP,
            "files": files, "seguent": end if available else None,
            "exportacio_csv": _source_link(payload.get("urlCSVDownloadSearch")),
            "exportacio_xls": _source_link(payload.get("urlDownloadSearch"))}


def filters_catalog(category, query, language, offset, limit):
    endpoint = "dogc/" + CATALOGS[category]
    if category in LEGACY_LISTS:
        params = {"language": f"{language}_ES", "mode": LEGACY_LISTS[category], "portalId": 2}
        source = SERVLET + "?" + urlencode(params)
        payload = _publisher_payload(source, [])
    else:
        source = API + endpoint
        payload = _publisher_json(endpoint, {"language": language})
    if not isinstance(payload.get("list"), list):
        raise ValueError("El DOGC no ha retornat el catàleg de filtres.")
    choices = {}

    def collect(node):
        if isinstance(node, list):
            for child in node:
                collect(child)
        if isinstance(node, dict):
            code = node.get("code") or node.get("codi")
            label = node.get("value") or node.get("descripcio")
            if code and isinstance(label, str):
                choices.setdefault(code, label)
            if category in {"territori", "tema"}:
                for key in ("ciutats", "nodesFills", "fills"):
                    collect(node.get(key))

    collect(payload["list"])
    matches = [{"codi": code, "nom": label} for code, label in choices.items()
               if not query or fold(query) in fold(label) or fold(query) == fold(code)]
    return {"estat": "filtres_publicats", "cataleg": category, "font": source,
            "total": len(matches), "files": matches[offset:offset + limit],
            "seguent": offset + limit if offset + limit < len(matches) else None}


def supplement(number, language, query, offset, limit):
    page = _page(SUPPLEMENT, language)
    result = {"estat": "suplement_no_localitzat", "font": page, "files": [], "seguent": None}
    fields = {"language": language}
    if number:
        fields["numSuplement"] = number
    payload = _publisher_json("suplement/summarySuplement", fields)
    edition = payload.get("suplementData") or {}
    published = edition.get("numSuplement", "")
    if not re.fullmatch(r"[0-9]{1,8}SN", published) or number and published != number:
        return result
    groups = [group for section in edition.get("section") or [] for group in section.get("header") or []]
    records = []
    for group in groups:
        for node in (group, *(group.get("subheader") or [])):
            issuer = _plain(node.get("title") or group.get("title"))
            for item in node.get("document") or []:
                title = _plain(item.get("title"))
                if query and fold(query) not in fold(title + " " + issuer):
                    continue
                pdf = _source_link(item.get("linkDownloadDocumentPDF"))
                identifier = parse_qs(urlsplit(pdf or "").query).get("documentId", [""])[0]
                url = (f"{BASE}{language}/document-del-dogc/?documentId={identifier}"
                       if re.fullmatch(r"[0-9]{1,12}", identifier) else None)
                records.append({"titol": title, "emissor": issuer, "url": url, "pdf": pdf})
    end = offset + limit
    return {**result, "estat": "suplement_publicat", "numero": published, "data_publicada": edition.get("dateSuplement"),
            "font": page + "?" + urlencode({"numDOGC": published}),
            "accessible_al_portal": "consulta_publica_temporal",
            "total_entrades": len(records), "files": records[offset:end],
            "seguent": end if end < len(records) else None,
            "avis": "Obre el Suplement oficial per llegir els anuncis. Els avisos personals s’activen a l’Àrea privada amb certificat."}


def chat_args(question):
    text = fold(question)
    if re.search(r"\bsuplement\w*\b.*\b(?:notificaci\w*|dogc|[0-9]{1,8}sn)\b", text) and not re.search(
        r"\b(?:mev\w*|meus|mis|personal\w*|alert\w*|subscrip\w*)\b", text
    ):
        result = {"mode": "suplement"}
        if number := re.search(r"\b[0-9]{1,8}sn\b", text):
            result["numero_suplement"] = number[0].upper()
        return result
    if not re.search(r"\b(?:dogc|diari oficial de la generalitat)\b", text) or re.search(
        r"\b(?:subscrip\w*|suscrip\w*|alert\w*|notificaci\w*|publicar|publico|inserir)\b", text
    ):
        return None
    if (law := law_args(question)) and (law.get("mode") == "sumari" or "referencia" in law):
        return None
    if number := re.search(r"\b[A-Z][A-Z0-9]{1,9}/[0-9]{1,8}/[0-9]{4}\b", question, re.I):
        return {"q": number[0]}
    kind = next((word for word in KINDS if re.search(rf"\b{word}\b", text)), None)
    topic = re.search(r"\b(?:sobre|relatiu a|relativa a|referent a)\s+(.+?)\s*[?!.]*$", question, re.I)
    result = {}
    if kind:
        result["filtres"] = {"rang": [KINDS[kind]]}
    if topic:
        result["q"] = re.sub(r"\s+(?:al|del|en el)\s+DOGC\s*$", "", topic[1], flags=re.I).strip()
    elif law and law.get("q") and not kind:
        result["q"] = law["q"]
    if not result:
        return None
    if not result.get("q"):
        result["ordre"] = "recent"
    return result
