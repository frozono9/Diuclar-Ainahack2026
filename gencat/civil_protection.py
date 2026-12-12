"""Public civil-protection notices, planning registers, and the Pla Alfa map."""
import json
import re
from datetime import datetime, timedelta
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from .discovery import MADRID, _download, _municipalities, official_url
from .sports import named_options
from .text import words

INTERIOR = "https://interior.gencat.cat/ca/arees_dactuacio/proteccio_civil/"
PLANS = INTERIOR + "plans-proteccio-civil/plans-especials/"
RISK_MAP = INTERIOR + "mapa_de_proteccio_civil/index.html"
STATIC_RISKS = ("https://interior.gencat.cat/web/.content/home/030_arees_dactuacio/proteccio_civil/"
                "prevencio_del_risc/documents/Dades_obertes/RiscosMunicipis.json")
ALFA = "https://interior.gencat.cat/ca/serveis/informacio-geografica/visors-i-aplicacions/pla-alfa/"
ALFA_MAP = "https://experience.arcgis.com/experience/2cf7ebbe492f401db826cb21eae9bfae"
ARCGIS = "https://services7.arcgis.com/ZCqVt1fRXwwK6GF4/arcgis/rest/services/"
ALFA_LAYERS = {
    "alfa_municipi": ("Pla_Alfa_Municipal_Avui_FL_alternatiu_VW/FeatureServer/0",
                     "pla_alfa_municipal_dema_FL_VW/FeatureServer/5"),
    "alfa_comarca": ("Pla_Alfa_Comarcal_Avui_FL_VW/FeatureServer/1",
                    "Pla_Alfa_Comarcal_Dema_FL_VW/FeatureServer/4"),
    "alfa_tancaments": ("tancaments_pla_alfa_avui_VW/FeatureServer/2",
                       "tancaments_pla_alfa_dema_VW/FeatureServer/2"),
}
DATA = "https://analisi.transparenciacatalunya.cat/"
DATASETS = {"avisos": "wj9c-j6vf", "plans_municipals": "eqag-gzjs", "registre": "xqqe-tgav",
            "balanc_anual": "wfei-fjk5"}
SOURCES = {**{mode: DATA + "d/" + identifier for mode, identifier in DATASETS.items()},
           "plans_especials": PLANS, "riscos_municipals": RISK_MAP, **dict.fromkeys(ALFA_LAYERS, ALFA)}
LEVELS = {0: "baix", 1: "moderat", 2: "alt", 3: "molt alt", 4: "extrem"}
ACRONYM = re.compile(r"\b(?:AEROCAT|ALLAUCAT|CAMCAT|INFOCAT|INUNCAT|NEUCAT|PLASEQCAT|PLASEQTA|"
                     r"PROCICAT|RADCAT|SISMICAT|TRANSCAT|VENTCAT|PANDEMIES)\b", re.I)


def _json(url, params=None, max_bytes=2_000_000):
    _, mime, raw = _download(url, params=params, max_bytes=max_bytes, timeout=14)
    if "json" not in mime:
        raise ValueError("Format de dades inesperat.")
    return json.loads(raw)


def _key(value):
    return " ".join(words(value))


def _page(base, rows, offset, limit):
    end = offset + limit
    visible = rows[offset:end]
    return {**base, "total": len(rows), "resultats": visible,
            "estat": "resultats_publicats" if visible else "sense_registres_publicats",
            "seguent": end if end < len(rows) else None}


def _municipal(value):
    if not value:
        return None, []
    if re.fullmatch(r"\d{5,6}", value):
        choices = {(name, code) for options in _municipalities().values() for name, code in options
                   if value in (code, code[:5])}
    else:
        choices = named_options(value, _municipalities())
    if len(choices) == 1:
        return next(iter(choices)), []
    return None, [name for name, _ in sorted(choices)]


def _literal(value):
    return "'" + value.replace("'", "''") + "'"


def _table(base, municipality, county, plan, risk, validity, year, query_text, offset, limit):
    mode = base["mode"]
    identifiers = {
        "plans_municipals": ("ine5,municipi,comarca,risc,pla_generalitat,obligaci,criteris_afectaci,pla_a_elaborar,"
                            "vig_ncia_pla,data_d_homologaci_del_pla", "municipi,pla_generalitat,:id"),
        "registre": ("ine5,municipi,comarca,risc,tipus_pla,nom_del_pla,estat,n_mero_d_inscripci,data_d_homologaci,"
                     "_ltim_esdeveniment,data_de_l_ltim_esdeveniment,ambit,enllac", "nom_del_pla,:id"),
        "balanc_anual": ("any,pla,tipus_d_emerg_ncia,incident,prealerta,alerta,emerg_ncia", "any desc,pla,:id"),
    }
    fields, order = identifiers[mode]
    filters = {}
    if municipality:
        filters["ine5"] = municipality[1][:5]
    if county:
        filters["comarca"] = county
    if plan:
        filters["pla" if mode == "balanc_anual" else "pla_generalitat"] = plan
    if risk:
        filters["risc"] = risk
    if validity:
        filters["estat" if mode == "registre" else "vig_ncia_pla"] = validity
    if year is not None:
        filters["any"] = str(year)
    query = {"$select": fields, "$order": order, "$offset": offset, "$limit": limit + 1}
    if query_text:
        query["$q"] = query_text
    where = []
    for field, value in filters.items():
        if field == "any":
            query[field] = value
        else:
            where.append(f"lower({field})={_literal(value.lower())}")
    if where:
        query["$where"] = " and ".join(where)
    rows = _json(DATA + "resource/" + DATASETS[mode] + ".json", query)
    if not isinstance(rows, list):
        raise ValueError("La font no ha retornat una llista.")
    visible = rows[:limit]
    if mode == "registre":
        for row in visible:
            link = row.pop("enllac", None)
            link = link.get("url") if isinstance(link, dict) else link
            if isinstance(link, str) and official_url(link):
                row["url"] = link
    return {**base, "resultats": visible, "estat": "resultats_publicats" if visible else "sense_registres_publicats",
            "seguent": offset + limit if len(rows) > limit else None}


def _notice_stamp(value):
    if value:
        try:
            return datetime.strptime(value, "%d/%m/%Y %H:%M").replace(tzinfo=MADRID).isoformat()
        except ValueError:
            pass
    return None


def _notices(base, plan, phase, offset, limit):
    raw = _json(DATA + "resource/" + DATASETS["avisos"] + ".json", {"$limit": 101})
    if not isinstance(raw, list) or len(raw) > 100:
        raise ValueError("Llistat de fases inesperat.")
    rows = []
    for entry in raw:
        acronym = entry["plaacronim"]
        if plan and _key(plan) != _key(acronym):
            continue
        if phase and _key(phase) != _key(entry["plafase"]):
            continue
        link = (entry.get("comunicatpdf") or {}).get("url")
        rows.append({"pla": acronym, "nom": entry.get("planom"), "fase": entry["plafase"],
                     "activat_font": entry.get("plaactivat"), "data_fase_font": entry.get("fasedatahora"),
                     "data_fase": _notice_stamp(entry.get("fasedatahora")), "descripcio": entry.get("descripcio"),
                     "url": link if link and official_url(link) else None})
    rows.sort(key=lambda row: (row["data_fase"] or "", row["pla"]), reverse=True)
    return _page({**base, "abast": "fases_publicades_actualment"}, rows, offset, limit)


def _risk_map(base, municipality, county, risk, offset, limit):
    raw = _json(STATIC_RISKS)
    rows = []
    for item in raw["municipiRiscos"]:
        if municipality and str(item["ine5"]).zfill(5) != municipality[1][:5]:
            continue
        if county and _key(county) != _key(item["comarca"]):
            continue
        if risk and _key(risk) not in _key(item["risc"]):
            continue
        rows.append({"municipi": item["municipiNom"], "ine5": str(item["ine5"]).zfill(5),
                     "comarca": item["comarca"], "risc": item["risc"], "obligacio_font": item["nivell"]})
    return _page({**base, "url_consulta": STATIC_RISKS, "data_creacio_font": raw.get("dataCreacio"),
                  "abast": "inventari_de_riscos_municipals"}, rows, offset, limit)


def _plan_guides(base, plan, offset, limit):
    source, _, raw = _download(PLANS, timeout=12)
    soup = BeautifulSoup(raw, "html.parser")
    area = soup.select_one("main") or soup
    entries = {}
    for link in area.select('a[href*="/plans-especials/"]'):
        name = link.get_text(" ", strip=True)
        acronyms = [_key(value) for value in ACRONYM.findall(_key(name))]
        url = urljoin(source, link["href"])
        if acronyms and url.startswith(PLANS) and url != PLANS:
            entries[url] = {"nom": name, "sigles": acronyms, "url": url}
    if not entries:
        raise ValueError("No s’ha pogut llegir l’índex de plans especials.")
    rows = [row for row in entries.values() if not plan or _key(plan) in row["sigles"]]
    return _page(base, rows, offset, limit)


def _arc_time(value):
    return datetime.fromtimestamp(value / 1000, MADRID) if isinstance(value, (int, float)) and value > 0 else None


def _alfa(base, municipality, county, site, day, level, offset, limit, now):
    mode = base["mode"]
    future = day == "dema"
    forecast = now.date() + timedelta(days=int(future))
    layer = ARCGIS + ALFA_LAYERS[mode][future]
    metadata = _json(layer, {"f": "json"})
    modified = _arc_time((metadata.get("editingInfo") or {}).get("dataLastEditDate"))
    common = {**base, "url_consulta": ALFA_MAP, "capa_font": layer,
              "dia_font": forecast.isoformat(), "modificada_font": modified.isoformat() if modified else None}
    if not modified or modified.date() != now.date():
        return {**common, "estat": "data_font_no_confirmada", "resultats": []}
    if mode == "alfa_municipi":
        fields = "CODIMUNI,NOMMUNI,CODICOMAR,NOMCOMAR,PERIL_M"
    elif mode == "alfa_comarca":
        fields = "CODICOMAR,NOMCOMAR,PERILL,DATA,HORA"
    else:
        fields = "Espai_prot,Dema" if future else "Espai_prot,Avui"
    payload = _json(layer + "/query", {"f": "json", "where": "1=1", "outFields": fields,
                                       "returnGeometry": "false"})
    if payload.get("exceededTransferLimit") or not isinstance(payload.get("features"), list):
        raise ValueError("Capa del Pla Alfa incompleta o no disponible.")
    rows = []
    for feature in payload["features"]:
        raw = feature["attributes"]
        if mode == "alfa_tancaments":
            name = raw["Espai_prot"]
            if not site or _key(site) in _key(name):
                rows.append({"nom": name, "indicador_font": raw["Dema" if future else "Avui"]})
            continue
        raw_level = raw["PERIL_M" if mode == "alfa_municipi" else "PERILL"]
        if municipality and raw["CODIMUNI"] != municipality[1]:
            continue
        if county and _key(county) != _key(raw["NOMCOMAR"]):
            continue
        if level is not None and raw_level != level:
            continue
        valid_time = True
        if mode == "alfa_comarca":
            published = _arc_time(raw["DATA"])
            valid_time = bool(published and published.date() == forecast)
        row = {"comarca": raw["NOMCOMAR"], "codi_comarca": raw["CODICOMAR"], "valor_font": raw_level,
               "nivell": raw_level if valid_time and raw_level in LEVELS else None,
               "perill_publicat": LEVELS.get(raw_level) if valid_time else None}
        if mode == "alfa_municipi":
            row.update(municipi=raw["NOMMUNI"], codi_municipi=raw["CODIMUNI"])
        rows.append(row)
    rows.sort(key=lambda row: _key(row.get("municipi") or row.get("comarca") or row["nom"]))
    page = _page(common, rows, offset, limit)
    if mode != "alfa_tancaments" and rows and all(row["nivell"] is None for row in rows):
        page["estat"] = "nivell_no_publicat"
    return page


def lookup(mode, municipality, county, plan, phase, risk, validity, year, day, site, level, query, offset, limit):
    now = datetime.now(MADRID)
    base = {"mode": mode, "font": SOURCES[mode], "consultada": now.isoformat()}
    place, choices = _municipal(municipality)
    if municipality and place is None:
        return {**base, "estat": "cal_municipi", "opcions": choices, "resultats": []}
    if mode in ALFA_LAYERS:
        return _alfa(base, place, county, site, day, level, offset, limit, now)
    if mode == "avisos":
        return _notices(base, plan, phase, offset, limit)
    if mode == "plans_especials":
        return _plan_guides(base, plan, offset, limit)
    if mode == "riscos_municipals":
        return _risk_map(base, place, county, risk, offset, limit)
    return _table(base, place, county, plan, risk, validity, year, query, offset, limit)


def chat_args(question):
    slug = _key(question)
    acronym = ACRONYM.search(slug)
    if acronym and acronym[0] == "pandemies" and not re.search(r"\b(?:pla|plans|cecat|proteccio civil)\b", slug):
        acronym = None
    special_plans = "plans especials de proteccio civil" in slug
    state_request = special_plans and bool(re.search(r"\b(?:activats?|actius?|prealerta|alerta|emergencia)\b", slug))
    args = {}
    if "pla alfa" in slug or "plan alfa" in slug:
        if re.search(r"\b(?:tancaments?|espais tancats|acces restringit|cierres?)\b", slug):
            args["mode"] = "alfa_tancaments"
        elif re.search(r"\b(?:comarca|comarcal)\b", slug):
            args["mode"] = "alfa_comarca"
        else:
            args["mode"] = "alfa_municipi"
        if re.search(r"\b(?:dema|manana|tomorrow)\b", slug):
            args["dia"] = "dema"
    elif re.search(r"\b(?:duprocim|plans? municipals? de proteccio civil|obligacions de proteccio civil)\b", slug):
        args["mode"] = "plans_municipals"
    elif re.search(r"\b(?:registre general de plans|registro general de planes)\b", slug):
        args["mode"] = "registre"
    elif re.search(r"\b(?:riscos de proteccio civil|mapa de proteccio civil|riscos municipals)\b", slug):
        args["mode"] = "riscos_municipals"
    elif re.search(r"\b(?:balanc anual|balance anual|historic d activacions)\b", slug) and (
            acronym or "proteccio civil" in slug):
        args["mode"] = "balanc_anual"
        if year := re.search(r"\b(?:19\d{2}|20\d{2}|2100)\b", slug):
            args["any"] = int(year[0])
    elif ((special_plans and not state_request)
          or acronym and re.search(r"\b(?:documentacio|documentos?|documents?|text del pla|text del plan|llegir)\b", slug)):
        args["mode"] = "plans_especials"
    elif acronym or state_request or re.search(r"\b(?:avisos? de proteccio civil|plans? d emergencia activats|alertes? del cecat)\b", slug):
        args["mode"] = "avisos"
    else:
        return None
    if acronym and args["mode"] in {"avisos", "plans_municipals", "balanc_anual", "plans_especials"}:
        args["pla"] = "PANDÈMIES" if acronym[0] == "pandemies" else acronym[0].upper()
    place_fields = {"alfa_municipi": "municipi", "alfa_comarca": "comarca", "alfa_tancaments": "espai",
                    "plans_municipals": "municipi", "registre": "municipi", "riscos_municipals": "municipi"}
    if field := place_fields.get(args["mode"]):
        if place := re.search(r"\b(?:a|en|in|comarca (?:de|del))\s+([^?!.]+)[?!.]*$", question, re.I):
            location = re.sub(r"\s+(?:avui|demà|dema|hoy|mañana|today|tomorrow)$", "", place[1].strip(), flags=re.I)
            if _key(location) not in {"catalunya", "cataluna", "catalonia"}:
                args[field] = location
    return args
