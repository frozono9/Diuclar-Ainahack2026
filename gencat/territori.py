"""Official geographic datasets and point queries from Departament de Territori."""
import json
import re
from functools import lru_cache
from pathlib import Path
from time import time

import httpx

from .discovery import _download
from .text import fold, words
from .wfs import CRS84, layer_catalogue, layer_fields, question_point

GUIDE = "https://territori.gencat.cat/ca/serveis/visors-cartografia/serveis-web-geografics/"
SIG = "https://sig.gencat.cat/ows/"
NATURAL_GUIDE = "https://catalegs.ide.cat/geonetwork/hub-litoral/api/records/espais-naturals-wfs"
BIODIVERSITY_GUIDE = "https://agricultura.gencat.cat/ca/serveis/cartografia-sig/serveis-web-geografics/"
FOCUS_GUIDE = "https://agricultura.gencat.cat/ca/serveis/cartografia-sig/bases-cartografiques/focus-emissors/"
GREEN_INFRASTRUCTURE_GUIDE = ("https://mediambient.gencat.cat/ca/05_ambits_dactuacio/patrimoni_natural/"
                              "infraestructura-verda/planificacio-i-execucio/"
                              "cartografia-de-la-infraestructura-verda-estrategica-a-catalunya/")
SOURCES = {"ESPAIS_NATURALS": NATURAL_GUIDE, "FOCUS": FOCUS_GUIDE, **dict.fromkeys(
    ("FAUNA", "FLORA", "HABITATS", "INFRAESTRUCTURA_VERDA"), BIODIVERSITY_GUIDE)}
MUC_GUIDE = ("https://territori.gencat.cat/ca/06_territori_i_urbanisme/observatori_territori/"
             "mapa_urbanistic_de_catalunya")
MUC_VIEWER = "https://dtes.gencat.cat/muc-visor/AppJava/home.do"
SERVICES = {
    "COSTES": "Atermenament i pla d’usos de costes",
    "EQUIPAMENTS": "Equipaments i serveis",
    "ESPAIS_NATURALS": "Espais naturals",
    "FAUNA": "Fauna, pesca, caça i regulació d’escalada",
    "FLORA": "Flora i arbres monumentals",
    "FOCUS": "Focus d’emissions, inspeccions i activitats extractives",
    "HABITATS": "Hàbitats terrestres, marins i d’interès comunitari",
    "HABITATGE": "Lloguer i compravenda d’habitatge",
    "INFRAESTRUCTURA_VERDA": "Infraestructura verda i connectivitat ecològica",
    "PAISATGE": "Paisatge",
    "PLANEJAMENT": "Planejament urbanístic",
    "XARXES_TRANSPORT": "Xarxes i infraestructures de transport",
}
OMITTED_ATTRIBUTES = {
    ("HABITATS", "HABITATS_ENP_PNT"): {"AUTOR_MAPA"},
    ("HABITATS", "HABITATS_ENP_POL"): {"AUTOR_MAPA"},
    ("FLORA", "FLORA_OLIVERARS"): {"OBSERV"},
    ("INFRAESTRUCTURA_VERDA", "FAUNA_PASSOS_DE_FAUNA"): {"OBSERVACIONS"},
    ("FOCUS", "FOCUS_ESTABLIMENTS_PRTR"): {"TITULAR", "MARCA_OFICIAL_GRANGES"},
    ("FOCUS", "FOCUS_EXTRACTIVES"): {"PERS_NOM"},
    ("FOCUS", "FOCUS_EXTRACTIVES_DOMINI_PUB"): {"PERS_NOM"},
    ("FOCUS", "FOCUS_INSPECCIONS_AMBIENTALS"): {"TITULAR"},
}
FAUNA_OMITTED_ATTRIBUTES = {"TITULAR", "EMAIL_EN", "ID_USUARI", "OBSERVACIO"}
BIODIVERSITY_POINTS = (
    (r"\b(?:hic|habitats? d interes comunitari|habitats? de interes comunitario|chic50)\b", "HABITATS", "HABITATS_INTERES_COMUNITARI",
     ("COD_HIC", "HIC_CA", "HIC_PRIOR")),
    (r"\b(?:habitats? marins?|habitats? marinos?)\b", "HABITATS", "HABITATS_HABITATS_MARINS",
     ("CODI_LPRE4", "NOM_LPRE4", "CODI_HIC")),
    (r"\b(?:habitats? terrestres?|chc50|habitats?)\b", "HABITATS", "HABITATS_TERRESTPOL",
     ("COD_TIPUS", "TIPUS_CA", "COD_CORINE", "CORINE_CA", "PERCEN_POL")),
    (r"\b(?:connectors? (?:ecologics?|naturals?)|zones? connectores?)\b", "INFRAESTRUCTURA_VERDA",
     "INFRAVERD_ZONES_CONNECTORS", ("ID",)),
    (r"\b(?:are(?:a|es) nucli|areas? nucleo|infraestructura verda|infraestructura verde)\b", "INFRAESTRUCTURA_VERDA",
     "INFRAVERD_AREES_NUCLI", ("ID",)),
)
BIODIVERSITY_POINT_FIELDS = {layer: fields for _, _, layer, fields in BIODIVERSITY_POINTS}
VIEW_SORT = {
    ("HABITATGE", f"HABITATGE_COMPRA_{area}_{year}"): "ID"
    for area in ("COMARCA", "MUNICIP") for year in (16, 17)
}
PLANNING_LAYERS = {
    "classificacio": "MUC_CLASSIFICACIONS", "qualificacio": "MUC_QUALIFICACIONS",
    "planejament_general": "PLANEJAMENT_GENERAL_VIGENT", "planejament_derivat": "MUC_PDERIVAT_SECTOR",
    "sectors_desenvolupament": "MUC_SECTOR_DESENVOLUPAMENT",
}


def _wfs(service, request, *, timeout=10, **params):
    return _download(SIG + service + "/wfs",
                     params={"service": "WFS", "version": "2.0.0", "request": request, **params},
                     max_bytes=3_000_000, timeout=timeout)


@lru_cache(maxsize=12)
def _catalogue(service, hour):
    source, _, raw = _wfs(service, "GetCapabilities")
    return source, layer_catalogue(raw, service)


@lru_cache(maxsize=128)
def _schema(service, layer, hour):
    source, _, raw = _wfs(service, "DescribeFeatureType", typeNames=f"{service}:{layer}")
    return source, layer_fields(raw)


def _page(result, source, rows, offset, limit):
    return {**result, "url_consulta": source, "estat": "resultats_publicats" if rows else "sense_resultats",
            "resultats": rows[offset:offset + limit], "total": len(rows),
            "seguent": offset + limit if offset + limit < len(rows) else None}


def _audit(service, layer, query, offset, limit):
    path = Path(__file__).resolve().parents[1] / "data/territori-wfs-audit.json"
    try:
        report = json.loads(path.read_text())
    except (OSError, ValueError):
        return {"mode": "auditoria", "font": GUIDE, "estat": "auditoria_no_disponible", "resultats": []}
    groups = report["serveis"]
    rows = [{"servei": code, "capa": name, **evidence} for code, group in groups.items()
            if not service or code == service for name, evidence in group["capes"].items()
            if (not layer or name == layer) and (not query or fold(query) in fold(name))]
    group = groups.get(service, {})
    source = SOURCES.get(service, GUIDE)
    result = {"mode": "auditoria", "font": source, "comprovada": group.get("comprovada", report["comprovada"]),
              "metode": report["metode"], "resum": report["resum"], "total_cataleg": report["total"]}
    return _page(result, source, rows, offset, limit)


def geography(mode, service, layer, query, bbox, point, geometry, offset, limit, filters=None,
              *, public_fields=None, order_by=None, timeout=10, text_filters=None):
    result = {"mode": mode, "font": SOURCES.get(service, GUIDE)}
    if mode == "auditoria":
        return _audit(service, layer, query, offset, limit)
    if mode == "serveis":
        rows = [{"servei": code, "titol": label, "font": SOURCES.get(code, GUIDE),
                 "url_wfs": SIG + code + "/wfs", "url_wms": SIG + code + "/wms"}
                for code, label in SERVICES.items()]
        return _page(result, GUIDE, rows, offset, limit)
    catalogue, layers = _catalogue(service, int(time()) // 3600)
    result["servei"] = service
    if mode == "capes":
        rows = list(layers.values())
        if query:
            terms = set(words(query))
            rows = [row for row in rows if terms <= set(words(" ".join(
                (row[key] or "").replace("_", " ") for key in ("capa", "titol_font", "descripcio_font")
            )))]
        return _page(result, catalogue, rows, offset, limit)
    result["capa"] = layer
    if layer not in layers:
        return {**result, "estat": "capa_no_publicada", "url_consulta": catalogue, "resultats": []}
    fields_source, fields = _schema(service, layer, int(time()) // 3600)
    omitted = FAUNA_OMITTED_ATTRIBUTES if service == "FAUNA" else OMITTED_ATTRIBUTES.get((service, layer))
    if omitted and omitted.intersection(fields):
        fields = {name: kind for name, kind in fields.items() if name not in omitted}
        public_fields = fields if public_fields is None else set(public_fields).intersection(fields)
    if mode == "camps":
        rows = [{"camp": name, "tipus_font": kind} for name, kind in fields.items()]
        response = _page(result, fields_source, rows, offset, limit)
        return response if fields else {**response, "estat": "sense_camps_publicats"}
    if service in {"FAUNA", "FLORA"} and layer.startswith(f"{service}_MODDIST"):
        result["interpretacio"] = "distribucio_modelitzada"
    if service == "INFRAESTRUCTURA_VERDA" and layer.startswith("INFRAVERD_"):
        result.update(interpretacio="cartografia_estrategica_orientativa", metodologia=GREEN_INFRASTRUCTURE_GUIDE)
    params = {"typeNames": f"{service}:{layer}", "count": limit, "outputFormat": "application/json",
              "srsName": CRS84, "startIndex": offset}
    if order := order_by or VIEW_SORT.get((service, layer)):
        params["sortBy"] = order
    attributes = [name for name, kind in fields.items() if kind.startswith(("xsd:", "xs:"))]
    geom = next((name for name, kind in fields.items() if kind.startswith("gml:")), None)
    if public_fields is not None:
        attributes = [name for name in attributes if name in public_fields]
        if not attributes or (geometry and not geom):
            raise ValueError("La capa no publica els camps esperats.")
        params["propertyName"] = ",".join([*attributes, geom] if geometry else attributes)
    elif attributes and not geometry:
        params["propertyName"] = ",".join(attributes)
    if bbox and not (filters or text_filters):
        params["bbox"] = ",".join(map(str, (*bbox, CRS84)))
    predicates = []
    if point or bbox and (filters or text_filters):
        if geom is None:
            return {**result, "estat": "sense_camp_geometric", "url_consulta": fields_source, "resultats": []}
        if point:
            lat, lon = point
            shape = f"POINT ({lon} {lat})"
        else:
            west, south, east, north = bbox
            ring = f"{west} {south},{east} {south},{east} {north},{west} {north},{west} {south}"
            shape = f"POLYGON (({ring}))"
        predicates.append(f"INTERSECTS({geom},SRID=4326;{shape})")
    for field, value in (filters or {}).items():
        if field not in attributes:
            return {**result, "estat": "camp_no_publicat", "camp": field, "url_consulta": fields_source, "resultats": []}
        literal = "'" + value.replace("'", "''") + "'" if isinstance(value, str) else json.dumps(value, allow_nan=False)
        predicates.append(f"{field} = {literal}")
    for field, value in (text_filters or {}).items():
        if field not in attributes:
            return {**result, "estat": "camp_no_publicat", "camp": field, "url_consulta": fields_source, "resultats": []}
        if any(wildcard in value for wildcard in ("%", "_", "\\")):
            raise ValueError("El filtre de text conté comodins.")
        escaped = value.replace("'", "''")
        predicates.append(f"{field} ILIKE '%{escaped}%'")
    if predicates:
        params["CQL_FILTER"] = " AND ".join(predicates)
    try:
        source, _, raw = _wfs(service, "GetFeature", timeout=timeout, **params)
    except httpx.HTTPStatusError as error:
        return {**result, "estat": "capa_no_disponible", "url_consulta": catalogue, "resultats": [],
                "http_font": error.response.status_code, "camps_publicats": bool(fields)}
    payload = json.loads(raw)
    rows = [{"id": row["id"], "propietats": row["properties"] if public_fields is None else
             {key: value for key, value in row["properties"].items() if key in public_fields},
             **({"geometria": row["geometry"]} if geometry else {})} for row in payload["features"]]
    total = payload.get("numberMatched")
    total = total if type(total) is int else None
    end = offset + len(rows)
    return {**result, "url_consulta": source, "estat": "resultats_publicats" if rows else "sense_resultats",
            "resultats": rows, "total": total, "seguent": end if len(rows) == limit and
            (total is None or end < total) else None, "instant_font": payload.get("timeStamp")}


def planning_point(point):
    sections = {}
    for kind, layer in PLANNING_LAYERS.items():
        try:
            sections[kind] = geography("elements", "PLANEJAMENT", layer, None, None, point, False, 0, 20)
        except (httpx.HTTPError, KeyError, ValueError, SyntaxError, TypeError):
            sections[kind] = {"capa": layer, "estat": "font_no_disponible", "resultats": []}
    successful = sum(section["estat"] in {"resultats_publicats", "sense_resultats"} for section in sections.values())
    return {"mode": "punt", "font": MUC_GUIDE, "visor": MUC_VIEWER, "punt_wgs84": point,
            "estat": "resultat_cartografic" if successful == len(sections)
            else "resultat_parcial" if successful else "font_no_disponible", "capes": sections}


def geography_args(question):
    text = fold(question)
    permit = re.search(r"\b(?:autoritzacio|autorizacion|permis|permiso|tramitar|sol licitar)\b", text)
    biodiversity = next(((service, layer) for pattern, service, layer, _ in BIODIVERSITY_POINTS
                         if re.search(pattern, text)), None) if not permit else None
    if point := question_point(question):
        if biodiversity:
            service, layer = biodiversity
            return {"mode": "elements", "servei": service, "capa": layer, "punt": point}
        for pattern, layer in ((r"\bpein\b", "PEIN"), (r"\bnatura\s*2000\b", "XARNAT_2000"),
                               (r"\b(?:enpe|parc natural|espai natural protegit)\b", "ENPE")):
            if re.search(pattern, text):
                return {"mode": "elements", "servei": "ESPAIS_NATURALS", "capa": "ESPAISNATURALS_" + layer, "punt": point}
    audit = re.search(r"\b(?:auditoria|auditar|audit|disponibilitat|accessibilitat)\b", text)
    if biodiversity and re.search(r"\b(?:mapa|visor|capes|capas|cartografia|wfs|auditoria|audit)\b", text):
        return {"mode": "auditoria" if audit else "capes", "servei": biodiversity[0]}
    if not re.search(r"\b(?:serveis web geografics|wfs|capes cartografiques|geoportal de territori)\b", text):
        return None
    for pattern, service in (("habitats?", "HABITATS"), ("flora|arbres monumentals", "FLORA"),
                             ("fauna|cartografia de caca", "FAUNA"),
                             ("focus d emissions|focus emissors|extractives", "FOCUS"),
                             ("infraestructura (?:verda|verde)|connectivitat ecologica", "INFRAESTRUCTURA_VERDA"),
                             ("costes", "COSTES"), ("equipaments", "EQUIPAMENTS"), ("espais naturals", "ESPAIS_NATURALS"), ("habitatge", "HABITATGE"),
                             ("paisatge", "PAISATGE"), ("planejament", "PLANEJAMENT"), ("transport", "XARXES_TRANSPORT")):
        if re.search(rf"\b(?:{pattern})\b", text):
            return {"mode": "auditoria" if audit else "capes", "servei": service}
    return {"mode": "auditoria" if audit else "serveis"}
