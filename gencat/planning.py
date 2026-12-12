"""Read public planning dossiers and document trees from the RPUC."""
import json
import re
from functools import lru_cache
from time import time
from urllib.parse import urlencode

import httpx

from .discovery import _download
from .muc_products import product_args
from .text import fold, words

REGISTER_GUIDE = ("https://territori.gencat.cat/ca/06_territori_i_urbanisme/urbanisme/"
                  "registre_de_planejament_urbanistic_de_catalunya_intern/")
REGISTER_BASE = "https://planejamenturbanisme.territori.gencat.cat/"
REGISTER = REGISTER_BASE + "rpucportal/#/inici"
API = REGISTER_BASE + "RPUC-portal/rest/consulta/"
REFERENCE = re.compile(r"\b(\d{4})\s*/\s*(\d{1,6})\s*/\s*([a-zA-Z]{1,4})\b")
FACETS = {"municipis", "comarques", "categories", "tipologies", "competencies"}


def _request(endpoint, language, **params):
    source, _, raw = _download(API + endpoint, params={"idioma": language, **params}, timeout=10)
    return source, json.loads(raw)


@lru_cache(maxsize=32)
def _facet(endpoint, language, county, hour):
    return _request(endpoint, language, **({"codiComarca": county} if county else {}))


def _place(value, endpoint, language, county=None):
    if not value:
        return None, []
    _, rows = _facet(endpoint, language, county, int(time()) // 3600)
    exact = [row for row in rows if value == row["value"] or words(value) == words(row["label"])]
    if len(exact) == 1:
        return exact[0]["value"], []
    terms = set(words(value))
    return None, [row for row in rows if terms <= set(words(row["label"]))][:20]


def _register_row(row, language):
    identifier = row.get("codintExp") or row.get("codi")
    return {"id": identifier, "referencia": row.get("numComplet") or row.get("nomComplet"),
            "tema": row.get("tema"), "municipi_font": row.get("municipi"),
            "instrument": row.get("instrumentes" if language == "es" else "instrumentca") or row.get("instrumentca"),
            "vigencia_font": row.get("vigencia"), "registrat_font": row.get("registrat"),
            "publicacio": row.get("dataPublicacio") or row.get("data"), "rang": row.get("rang"),
            "url": REGISTER_BASE + f"rpucportal/#/consulta/detallExpedient/{identifier}" if identifier else REGISTER}


def _documents(nodes, language, parents=()):
    for node in nodes:
        path = (*parents, node["label"]) if node.get("label") else parents
        for doc in node.get("data") or []:
            identifier = doc["idDocument"]
            params = {"documentId": identifier, "idioma": language}
            yield {"id": identifier, "titol": doc["nomDocument"], "carpetes": path,
                   "afectat_font": doc.get("afectat"), "baixa_font": doc.get("baixa"), "recurs_font": doc.get("recurs"),
                   "url": API + "documents?" + urlencode({**params, "downloadType": "inline"}),
                   "descarrega": API + "documents?" + urlencode({**params, "downloadType": "attachment"})}
        yield from _documents(node.get("children") or [], language, path)


def planning(mode, query, municipality, county, identifier, reference, category, year, language, page, limit,
             assentament=None):
    result = {"mode": mode, "font": REGISTER_GUIDE, "registre": REGISTER}
    if mode in FACETS or mode == "cercar":
        county_code, options = _place(county, "comarques", language)
        if county and not county_code:
            return {**result, "estat": "cal_comarca", "opcions": options, "resultats": []}
    if mode in FACETS:
        source, rows = _facet(mode, language, county_code, int(time()) // 3600)
        if query:
            terms = set(words(query))
            rows = [row for row in rows if row["value"] == query or terms <= set(words(row["label"]))]
    elif mode == "cercar":
        code, options = _place(municipality, "municipis", language, county_code)
        if municipality and not code:
            return {**result, "estat": "cal_municipi", "opcions": options, "resultats": []}
        endpoint = "avancada" if category or year else "basica"
        filters = {"municipi": code, "comarca": county_code, "tema": query,
                   "rangTipusExpSel": category, "anyExp": year}
        source, response = _request(endpoint, language, firstRecord=page, rpp=limit, sortColumn="tema",
                                    sortDirection="asc", **{key: value for key, value in filters.items() if value})
        total = response["totals"]
        return {**result, "url_consulta": source, "estat": "resultats_publicats" if response["llistat"] else "sense_resultats",
                "total": total, "resultats": [_register_row(row, language) for row in response["llistat"]],
                "pagina_seguent": page + 1 if page * limit < total else None}
    else:
        if reference:
            match = REFERENCE.fullmatch(reference)
            formatted = f"{match[1]} / {match[2].zfill(6)} / {match[3].upper()}"
            try:
                reference_source, translation = _request("codi", language, codiPublic=formatted)
            except httpx.HTTPStatusError as error:
                if error.response.status_code == 404:
                    return {**result, "estat": "expedient_no_trobat", "resultats": []}
                raise
            identifier = translation.get("codintExp")
            if not identifier:
                return {**result, "estat": "expedient_no_trobat", "url_consulta": reference_source, "resultats": []}
        params = {"codiExpedient": identifier}
        if assentament is not None:
            endpoint = "arbreFitxa"
            params["assentament"] = assentament
        else:
            endpoint = "arbre" if mode == "documents" else "detall"
            params["cercaPublic"] = "false"
        try:
            source, response = _request(endpoint, language, **params)
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 404:
                return {**result, "estat": "expedient_no_trobat", "resultats": []}
            raise
        if mode == "expedient":
            if not response.get("codintExp"):
                return {**result, "estat": "expedient_no_trobat", "url_consulta": source, "resultats": []}
            detail = {**_register_row(response, language), "aprovacio": response.get("dataAprovacio"),
                      "tipologia": response.get("tipologiaES" if language == "es" else "tipologiaCA"),
                      "competencia": response.get("competenciaES" if language == "es" else "competenciaCA"),
                      "assentaments": response.get("assentaments") or [],
                      "municipis_vigents_font": response.get("altresMunicipisVigents") or [],
                      "municipis_no_vigents_font": response.get("altresMunicipisNoVigents") or [],
                      "referencies_butlletins": response.get("referenciaButlletins") or [],
                      "relacionats": [{**_register_row(row, language), "relacio": row.get("tipusRelacio")}
                                     for row in response.get("expedientsRelacionats") or []],
                      "documents_anotats_font": len(response.get("documents") or [])}
            return {**result, "url_consulta": source, "estat": "resultats_publicats", "resultats": [detail]}
        result["id"] = identifier
        rows = list(_documents(response, language))
    offset = (page - 1) * limit
    return {**result, "url_consulta": source, "estat": "resultats_publicats" if rows else "sense_resultats",
            "total": len(rows), "resultats": rows[offset:offset + limit],
            "pagina_seguent": page + 1 if page * limit < len(rows) else None}


def planning_args(question):
    text = fold(question)
    if product := product_args(question):
        return product
    if not re.search(r"\b(?:rpuc|muc|planejament urbanistic|planeamiento urbanistico|mapa urbanistic|qualificacio urbanistica|classificacio del sol|convenis urbanistics)\b", text):
        return None
    if re.search(r"\b(?:sollicitar|emetre|tramitar|obtenir)\b.*\b(?:certificat|llicencia)\b", text):
        return None
    if location := re.search(r"(?<![\d.])(4[0-4]\.\d+)\s*[,;]\s*(-?\d\.\d+)", question):
        lat, lon = map(float, location.groups())
        if 40 <= lat <= 44 and -1 <= lon <= 4:
            return {"mode": "punt", "punt": [lat, lon]}
    wants_docs = bool(re.search(r"\b(?:documents?|documentacio|pdf|descarregar)\b", text))
    if reference := REFERENCE.search(question):
        return {"mode": "documents" if wants_docs else "expedient", "referencia": reference[0]}
    if identifier := re.search(r"\b(?:expedient|expediente|id)\s+(\d{1,10})\b", text):
        return {"mode": "documents" if wants_docs else "expedient", "id": int(identifier[1])}
    place = re.search(r"\b(?:a|en|de)\s+(.+?)(?=\s+(?:al|del|a)\s+(?:rpuc|muc)\b|[?;]|$)", question, re.I)
    args = {"mode": "cercar"}
    if place and fold(place[1]).strip() not in {"rpuc", "muc", "catalunya"}:
        args["municipi"] = place[1].strip()
    if "convenis urbanistics" in text:
        args["categoria"] = "CNV"
    return args if args.keys() - {"mode"} or "rpuc" in text else {"mode": "punt"}
