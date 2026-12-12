"""Public industrial environmental inspections, authorisations and map evidence."""
import re
from datetime import datetime
from functools import lru_cache
from time import time
from urllib.parse import urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup

from .discovery import SourceTooLarge, _download, official_url
from .prtr import PROVINCES, SOURCES as PRTR_SOURCES
from .sports import rows
from .territori import FOCUS_GUIDE, geography
from .text import words
from .wfs import question_point

ENV = ("https://mediambient.gencat.cat/ca/05_ambits_dactuacio/empresa_i_produccio_sostenible/"
       "prevencio_i_control_dactivitats/")
INSPECTION_GUIDE = (ENV + "la_llei_de_prevencio_i_control_ambiental_dactivitats/"
                    "control_ambiental_i_accio_inspectora/"
                    "inspeccio-ambiental-integrada-pla-i-programa-dinspeccio-ambiental-integrada-de-catalunya/"
                    "informes-dinspeccio-ambiental-integrada/")
INSPECTION_DATA = "https://analisi.transparenciacatalunya.cat/d/jsgs-5iiu"
INSPECTION_API = "https://analisi.transparenciacatalunya.cat/resource/jsgs-5iiu.json"
RESOLUTIONS = "https://dtes.gencat.cat/appdmah_Front/autoritzacionsAmbientalesAction.do"
RESOLUTION_FORM = RESOLUTIONS + "?method=initVars&set-locale=ca"
PRTR = ENV + "registre_de_contaminants_prtr/"
SOURCES = {"inspeccions": INSPECTION_GUIDE, "programes": INSPECTION_GUIDE, "arxiu_cartografic": FOCUS_GUIDE,
           "establiments_prtr": FOCUS_GUIDE, "resolucions": RESOLUTION_FORM, **PRTR_SOURCES}
INSPECTION_FIELDS = ("programa,idqa,codi_inspeccio,nom_establiment,municipi,epigraf_dei,grup_activitat,"
                     "demarcacio_territorial,ogau_oma_inspeccio,enllac")
INSPECTION_ORDER = INSPECTION_FIELDS.replace("programa,", "programa DESC,", 1)
RESOLUTION_STATUS = {"tots": "todos", "vigent": "vigente", "historic": "historico", "no_informat": "no informado"}
RESOLUTION_LINK = re.compile(r"javascript:getLinkResolution\((\d{1,12})\);?")
INSPECTION_CODE = re.compile(r"[A-Z]\dINS\d{6}", re.I)
FILE_CODE = re.compile(r"[A-Z][A-Z0-9]{3,18}\d", re.I)
PRTR_FIELDS = {"ID": "id_font", "ID_PRTR_CAT": "id_prtr_cartografia", "ESTAT": "estat_font",
               "NOM_ESTABLIMENT": "establiment", "NOM_MUNICIPI": "municipi", "CODI_MUNICIPI": "codi_municipi",
               "PROVINCIA": "provincia", "APARTAT_PRTR": "apartat_prtr", "CODI_APARTAT_PRTR": "codi_apartat_prtr",
               "CODI_ACTIVITAT_PRTR": "codi_activitat_prtr", "ACTIVITAT_DESCRIPCIO": "activitat"}
ARCHIVE_FIELDS = ("IDQA", "ESTABLIMENT", "GRUP_ACTIVITAT", "EPIGRAF_DEI", "EPIGRAF_PCAA",
                  *(f"INFORME_PROGRAMA_{year}" for year in range(2014, 2018)))


def _key(value):
    return " ".join(words(value or ""))


def _public_pdf(value):
    if not isinstance(value, str):
        return None
    url = urlsplit(value.strip())
    if url.scheme == "http":
        url = url._replace(scheme="https")
    link = urlunsplit(url)
    return link if official_url(link) and url.path.lower().endswith(".pdf") else None


@lru_cache(maxsize=40)
def _verify_pdf(link, hour):
    try:
        source, mime, body = _download(link, max_bytes=600_000, pdf_max_bytes=6_000_000, timeout=8)
    except httpx.HTTPStatusError as error:
        return {"estat_document": "document_no_disponible", "http_document": error.response.status_code}
    except SourceTooLarge:
        return {"estat_document": "document_massa_gran"}
    except (httpx.HTTPError, ValueError):
        return {"estat_document": "document_no_verificat"}
    if "application/pdf" in mime and body.startswith(b"%PDF-"):
        return {"estat_document": "pdf_disponible", "url_document": source}
    return {"estat_document": "resposta_sense_pdf"}


def _page(mode, source, entries, offset, limit, total=None, **metadata):
    count = len(entries) if total is None else total
    end = offset + limit
    return {"mode": mode, "font": SOURCES[mode], "url_consulta": source, **metadata,
            "estat": "resultats_publicats" if count else "sense_resultats", "resultats": entries[:limit],
            "total": count, "seguent": end if end < count else None}


def inspections(mode, query, town, idqa, code, category, year, offset, limit):
    filters = {key: value for key, value in {"$q": query, "idqa": idqa,
                                            "codi_inspeccio": code, "grup_activitat": category,
                                            "programa": f"PROG. {year}" if year is not None else None}.items() if value is not None}
    if town:
        name = town.lower().replace("'", "''")
        filters["$where"] = f"lower(municipi) = '{name}'"
    if mode == "programes":
        source, found = rows(INSPECTION_API, **{"$select": "programa,count(distinct codi_inspeccio) as informes",
                                               "$group": "programa", "$order": "programa DESC", "$limit": 100})
        for row in found:
            row["informes"] = int(row["informes"])
        return _page(mode, source, found[offset:], offset, limit, len(found), dades_obertes=INSPECTION_DATA)
    source, found = rows(INSPECTION_API, **filters, **{"$select": "distinct " + INSPECTION_FIELDS,
                         "$order": INSPECTION_ORDER, "$offset": offset, "$limit": limit + 1})
    entries = []
    for entry in found[:limit]:
        link = _public_pdf((entry.get("enllac") or {}).get("url"))
        entries.append({**{k: v for k, v in entry.items() if k != "enllac"},
                        "informe": link, "estat_document": "enllac_publicat" if link else "sense_enllac_valid",
                        **(_verify_pdf(link, int(time()) // 3600) if code and link else {})})
    return {"mode": mode, "font": INSPECTION_GUIDE, "dades_obertes": INSPECTION_DATA,
            "url_consulta": source, "estat": "resultats_publicats" if entries else "sense_resultats",
            "resultats": entries, "seguent": offset + limit if len(found) > limit else None,
            "abast": "programes_des_de_2020"}


@lru_cache(maxsize=2)
def _resolution_towns(hour):
    _, _, raw = _download(RESOLUTION_FORM, max_bytes=1_500_000, timeout=10)
    tree = BeautifulSoup(raw, "html.parser")
    choices = tree.select("select[name='nombrePoblacion'] option[value]")
    if not choices:
        raise ValueError("El cercador no publica els municipis esperats.")
    return [node["value"] for node in choices if node["value"].strip()]


def resolutions(query, town, idqa, code, state, year, offset, limit):
    params = {"method": "listar", "idcqa": str(idqa) if idqa is not None else "",
              "estado": RESOLUTION_STATUS[state], "nombreEmpresa": query or "", "nomResolucion": code or "",
              "nombrePoblacion": ""}
    if town:
        candidates = [item for item in _resolution_towns(int(time()) // 3600) if _key(item) == _key(town)]
        if town in candidates:
            params["nombrePoblacion"] = town
        elif len(candidates) == 1:
            params["nombrePoblacion"] = candidates[0]
        else:
            return {"mode": "resolucions", "font": RESOLUTION_FORM,
                    "estat": "municipi_no_resolt", "opcions": candidates, "resultats": [], "seguent": None}
    source, _, raw = _download(RESOLUTIONS, params=params, max_bytes=2_500_000, timeout=10)
    doc = BeautifulSoup(raw, "html.parser")
    if not doc.select_one("form[action$='?method=listar'] select[name='estado']"):
        raise ValueError("El cercador públic ha retornat una resposta inesperada.")
    records = []
    for row in doc.select("table.enviaments tr"):
        cells = row.find_all("td", recursive=False)
        if len(cells) != 7:
            continue
        identifier, name, place, raw_date, kind, dossier, status = (c.get_text(" ", strip=True) for c in cells)
        issued = datetime.strptime(raw_date, "%d/%m/%Y").date() if raw_date else None
        if year and (not issued or issued.year != year):
            continue
        anchor = cells[5].find("a", href=True)
        target = RESOLUTION_LINK.fullmatch(anchor["href"]) if anchor else None
        item = {"idqa": identifier, "establiment": name, "municipi": place,
                "data_resolucio": issued.isoformat() if issued else None, "tipus": kind, "expedient": dossier,
                "estat_font": status}
        if target:
            item["document"] = f"{RESOLUTIONS}?method=downloadFile&id={target[1]}"
        records.append(item)
    records.sort(key=lambda item: (item["data_resolucio"] or "", item["expedient"], item["tipus"]), reverse=True)
    return _page("resolucions", source, records[offset:], offset, limit, len(records),
                 abast="resolucions_publicades_i_estat_del_cercador")


def mapped(mode, query, town, code, point, bbox, offset, limit):
    archive = mode == "arxiu_cartografic"
    layer = "FOCUS_INSPECCIONS_AMBIENTALS" if archive else "FOCUS_ESTABLIMENTS_PRTR"
    name_field = "ESTABLIMENT" if archive else "NOM_ESTABLIMENT"
    key_field = "IDQA" if archive else "ID_PRTR_CAT"
    text_filters = {name_field: query} if query else {}
    filters = {key_field: code} if code is not None else {}
    if town:
        filters["NOM_MUNICIPI"] = town
    data = geography("elements", "FOCUS", layer, None, bbox, point, False, offset, limit, filters,
                     public_fields=ARCHIVE_FIELDS if archive else PRTR_FIELDS,
                     order_by="IDQA" if archive else "ID", text_filters=text_filters,
                     timeout=20 if text_filters and town else 10)
    for row in data["resultats"]:
        props = row["propietats"]
        if archive:
            row["propietats"] = {"idqa": props.get("IDQA"), "establiment": props.get("ESTABLIMENT"),
                                 "grup_activitat": props.get("GRUP_ACTIVITAT"), "epigraf_dei": props.get("EPIGRAF_DEI"),
                                 "epigraf_pcaa": props.get("EPIGRAF_PCAA"), "documents": [
                {"camp_font": key, "informe": link}
                for key in ARCHIVE_FIELDS if key.startswith("INFORME") and (link := _public_pdf(props.get(key)))
            ]}
        else:
            row["propietats"] = {PRTR_FIELDS[key]: value for key, value in props.items() if key in PRTR_FIELDS}
    scope = "enllacos_historics_de_la_capa" if archive else "inventari_cartografic_prtr"
    return {**data, "mode": mode, "abast": scope}


def arguments(question):
    text = _key(question)
    if re.search(r"\b(?:sol ?licitar|tramitar|al legacions|allegacions|comunicar|comunicacio|declarar|"
                 r"declaracio|presentar|canvi de titularitat)\b", text):
        return None
    year = re.search(r"\b20\d{2}\b", text)
    idqa = re.search(r"\bidqa\s+(\d{1,8})\b", text)
    if re.search(r"\b(?:prtr|prtrcat)\b", text):
        if re.search(r"\b(?:substancies|sustancias|contaminants) (?:del |de )?prtr\b", text):
            return {"mode": "opcions_prtr"}
        if re.search(r"\b(?:emissions?|emisiones?|residus?|residuos?)\b", text):
            waste = bool(re.search(r"\b(?:residus?|residuos?)\b", text))
            result = {"mode": "residus_prtr" if waste else "emissions_prtr"}
            if year:
                result["any"] = int(year[0])
            for name in PROVINCES:
                if re.search(rf"\b{_key(name)}\b", text):
                    result["provincia"] = name
                    break
            if not waste:
                for pattern, code in (("ch4|meta|metano", 1), ("co2|dioxid de carboni", 3), ("nh3|amoniac|amoniaco", 6)):
                    if re.search(rf"\b(?:{pattern})\b", text):
                        result["substancia_prtr"] = code
                        break
            return result
    if re.search(r"\b(?:inspecci(?:o|ons) ambientals?|inspeccion ambiental)\b", text):
        if re.search(r"\b(?:programes|programas)\b", text):
            return {"mode": "programes"}
        args = {"mode": "arxiu_cartografic" if "arxiu cartografic" in text else "inspeccions"}
        if match := re.search(r"\b[A-Z]\dINS\d{6}\b", question, re.I):
            if args["mode"] == "inspeccions":
                args["codi"] = match[0].upper()
        if year and args["mode"] == "inspeccions":
            args["any"] = int(year[0])
    elif re.search(r"\b(?:resolucions? ambientals?|cercador d autoritzacions ambientals|autoritzacions ambientals publicades)\b", text):
        args = {"mode": "resolucions"}
        if match := re.search(r"\b(?:[A-Z]\d[A-Z]{2,5}\d{6}|[A-Z]{2}\d{8})\b", question, re.I):
            args["codi"] = match[0].upper()
        if year:
            args["any"] = int(year[0])
    elif re.search(r"\b(?:establiments? prtr|inventari (?:cartografic )?prtr|capes? prtr)\b", text):
        args = {"mode": "establiments_prtr"}
        if point := question_point(question):
            args["punt"] = point
    else:
        return None
    if idqa and args["mode"] != "establiments_prtr":
        args["idqa"] = int(idqa[1])
    if not ({"idqa", "codi", "punt"} & args.keys()):
        tail = re.search(r"\b(?:establiment|empresa|planta)\s+(.+?)(?:\s+(?:de l any|el) 20\d{2})?$", text)
        if tail:
            args["q"] = tail[1]
        elif args["mode"] in {"inspeccions", "resolucions", "establiments_prtr"}:
            place = re.search(r"\ba\s+([^\d?!,.]+?)(?:\s+(?:el|l’any|l'any)\s+20\d{2})?\s*[?!.,]*$",
                              question, re.I)
            if place:
                args["municipi"] = place[1].strip()
    return args
