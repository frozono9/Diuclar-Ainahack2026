"""Public community resources and cross-references for retired or unavailable map layers."""
import json
import re
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from time import time

from .discovery import _download, _municipalities
from .equipaments import DIRECTORY as FACILITIES, street_address
from .sports import named_options
from .text import fold, words

MAP = ("https://dretssocials.gencat.cat/ca/ambits_tematics/accio_comunitaria_i_voluntariat/"
       "accio_comunitaria/recursosinclusius/")
OPEN_DATA = "https://analisi.transparenciacatalunya.cat/"
DATASET = OPEN_DATA + "d/y2zw-msjf"
API = OPEN_DATA + "resource/y2zw-msjf.json"
VOLUNTEER = "https://voluntariat.gencat.cat/administracions-publiques/punts-de-voluntariat-local-catalunya/"
CIVIC = "https://dretssocials.gencat.cat/ca/serveis/equipaments_civics_i_activitats"
PROGRAMS = ("https://dretssocials.gencat.cat/ca/ambits_tematics/accio_comunitaria_i_voluntariat/"
            "accio_comunitaria/programes-comunitaris/")
OMNIA = "https://xarxaomnia.gencat.cat/"
CIVIC_LOOKUPS = {"ludoteques": "Ludoteques", "casals_gent_gran": "Casals de gent gran"}

# These cross-references record the scope of the published directory, not the old layer's geometry.
ALTERNATIVES = {
    "EC_SUP_PR_ENTTERRI_EV": ("abast_mes_ampli", {"servei": "Plans, programes i projectes d'acció comunitària"}, PROGRAMS),
    "EQUIPAMENTS_ACCCOINCL_V": ("directori_tematic_publicat", {}, MAP),
    "EQUIPAMENTS_OASF": ("tipus_publicat", {"servei": "Oficines d’atenció ciutadana de la DGACIS"}, MAP),
    "EQUIPAMENTS_OMNIA": ("programa_publicat", {"programa": "Programa Òmnia"}, OMNIA),
    "EQUIPAMENTS_SERVEISCOM": ("abast_mes_ampli", {"servei": "Plans, programes i projectes d'acció comunitària"}, PROGRAMS),
    "EQ_CIV_CASAL_GRA_EV": ("directori_parcial", {"mode": "casals_gent_gran"}, FACILITIES),
    "EQ_CIV_CASES_MAR_EV": ("tipus_publicat", {"servei": "Casa del Mar"}, CIVIC),
    "EQ_CIV_HOT_EV": ("sense_equivalent_verificat", None, CIVIC),
    "EQ_CIV_JOVES_EV": ("programa_publicat", {"programa": "Joves"}, CIVIC),
    "EQ_CIV_JUGAR_EV": ("programa_publicat", {"programa": "Jugar i descobrir"}, CIVIC),
    "EQ_CIV_LUDO_EV": ("directori_parcial", {"mode": "ludoteques"}, FACILITIES),
    "PG_CURS_MED_EV": ("programa_publicat", {"programa": "Curs d'especialització en mediació"}, MAP),
    "PG_DIAG_PART_EV": ("sense_equivalent_verificat", None, PROGRAMS),
    "PG_FORM_GESO_EV": ("programa_publicat", {"programa": "Formació per a l'obtenció del GESO"}, MAP),
    "PG_LLLEURE_ACTIU_EV": ("programa_publicat", {"programa": "Lleure actiu gitano"}, MAP),
    "PG_MED_SOCIOCUL_EV": ("programa_publicat", {"programa": "Mediació sociocultural"}, MAP),
    "PG_PLA_ACC_CO_INT": ("abast_mes_ampli", {"servei": "Plans, programes i projectes d'acció comunitària"}, PROGRAMS),
    "PG_PL_DES_CUMUN_EV": ("abast_mes_ampli", {"servei": "Plans, programes i projectes d'acció comunitària"}, PROGRAMS),
    "PG_SUP_PRJ_TERRI": ("abast_mes_ampli", {"servei": "Plans, programes i projectes d'acció comunitària"}, PROGRAMS),
    "PG_UNIV_EV": ("programa_publicat", {"programa": "Grup d'accés a la universitat"}, MAP),
    "PUNT_VOL_EV": ("tipus_publicat", {"servei": "Punt de voluntariat"}, VOLUNTEER),
    "SERV_COM_INCL_EV": ("abast_mes_ampli", {"servei": "Plans, programes i projectes d'acció comunitària"}, PROGRAMS),
    "SERV_COM_SUP_ENT_EV": ("sense_equivalent_verificat", None, PROGRAMS),
    "VOL_PRJ_TERRI": ("abast_mes_ampli", {"servei": "Punt de voluntariat"}, VOLUNTEER),
}
FIELDS = ("nom", "servei", "tel_fon", "correu_electr_nic", "horari", "adre_a", "municipi",
          "codi_municipal", "codi_postal", "com", "descripci", "tipologia", "programa", "latitud", "longitud")


def alternative(layer):
    if layer in ALTERNATIVES:
        scope, filters, source = ALTERNATIVES[layer]
        return {"capa": layer, "abast": scope, "font_alternativa": source,
                "eina": "consultar_accio_comunitaria" if filters is not None else None,
                "arguments": {"mode": "recursos", **filters} if filters is not None else None}


@lru_cache(maxsize=2)
def _resources(hour):
    _, _, raw = _download(OPEN_DATA + "api/views/y2zw-msjf.json")
    metadata = json.loads(raw)
    stamp = metadata.get("rowsUpdatedAt")
    rows = []
    while True:
        _, _, data = _download(API, params={"$select": ",".join(FIELDS), "$order": ":id",
                                             "$limit": 500, "$offset": len(rows)})
        records = json.loads(data)
        rows.extend(records)
        if len(records) < 500:
            return rows, datetime.fromtimestamp(stamp, timezone.utc).isoformat() if stamp else None


def _matching(value, text):
    return set(words(value)) <= set(words(text or ""))


def _entry(row):
    raw_hours = row.get("horari")
    is_link = (raw_hours or "").startswith(("https://", "http://"))
    return {"nom": row["nom"], "servei": row.get("servei"), "tipologia": row.get("tipologia"),
            "programes": [p.strip() for p in (row.get("programa") or "").split("|") if p.strip() and p.strip() != "N/A"],
            "adreca": row.get("adre_a"), "municipi": row.get("municipi"), "codi_municipal": row.get("codi_municipal"),
            "comarca": row.get("com"), "codi_postal": row.get("codi_postal"), "telefon": row.get("tel_fon"),
            "correu": row.get("correu_electr_nic"), "horari_font": None if is_link else raw_hours,
            "url_horari": raw_hours if is_link else None, "descripcio": row.get("descripci"),
            "latitud": float(row["latitud"]) if row.get("latitud") else None,
            "longitud": float(row["longitud"]) if row.get("longitud") else None}


def _civic(mode, code):
    kind = CIVIC_LOOKUPS[mode]
    params = {"$where": f"categoria like '%|{kind}|%'", "$limit": 500,
              "$select": "nom,via,num,poblacio,codi_municipi,cpostal,comarca,telefon1,email,web,latitud,longitud,data_modificacio",
              "$order": "nom,:id"}
    if code:
        params["$where"] += " and codi_municipi = '" + str(int(code)) + "'"
    source, _, raw = _download(OPEN_DATA + "resource/8gmd-gz7i.json", params=params)
    rows = []
    for row in json.loads(raw):
        postal = row.get("cpostal")
        rows.append({"nom": row["nom"], "servei": kind, "municipi": row.get("poblacio"), "comarca": row.get("comarca"),
                     "adreca": street_address(row),
                     "telefon": row.get("telefon1"), "correu": row.get("email"), "url": row.get("web"),
                     "codi_postal": postal.zfill(5) if postal and postal.isdigit() else postal,
                     "data_font": row.get("data_modificacio"),
                     "latitud": float(row["latitud"]) if row.get("latitud") else None,
                     "longitud": float(row["longitud"]) if row.get("longitud") else None})
    return source, rows


def community(mode, municipality, county, service, program, query, layer, offset, limit):
    result = {"mode": mode, "font": MAP, "conjunt": DATASET}
    if mode == "cobertura":
        path = Path(__file__).resolve().parents[1] / "data/territori-wfs-audit.json"
        try:
            audit = json.loads(path.read_text())
        except (OSError, ValueError):
            audit = {}
        spatial = audit.get("serveis", {}).get("EQUIPAMENTS", {}).get("capes", {})
        rows = [{**alternative(name), "estat_wfs": spatial.get(name, {}).get("estat", "no_verificat")}
                for name in ALTERNATIVES if not layer or name == layer]
        source = MAP
        result["auditoria_wfs"] = audit.get("comprovada")
    else:
        code = None
        if municipality:
            options = named_options(municipality, _municipalities())
            if len(options) != 1:
                return {**result, "estat": "cal_municipi", "opcions": [item[0] for item in options], "resultats": []}
            name, code = options[0]
            result["municipi"] = name
        if mode in CIVIC_LOOKUPS:
            source, rows = _civic(mode, code)
            result.update(font=FACILITIES, conjunt=FACILITIES, abast="directori_parcial")
        else:
            records, stamp = _resources(int(time()) // 3600)
            source = API
            result["dades_actualitzades"] = stamp
            rows = [_entry(row) for row in records if not code or row.get("codi_municipal") == code]
        if county:
            rows = [row for row in rows if words(row.get("comarca") or "") == words(county)]
        if service:
            exact = [row for row in rows if words(row.get("servei") or "") == words(service)]
            rows = exact or [row for row in rows if _matching(service, row["servei"])]
        if program:
            rows = [row for row in rows if any(_matching(program, p) for p in row["programes"])]
        if query:
            rows = [row for row in rows if _matching(query, " ".join(
                row.get(key) or "" for key in ("nom", "descripcio", "adreca", "municipi")
            ))]
        if mode == "tipus":
            rows = [{"servei": key, "total": count} for key, count in sorted(
                Counter(row["servei"] for row in rows if row["servei"]).items()
            )]
        elif mode == "programes":
            rows = [{"programa": key, "total": count} for key, count in sorted(
                Counter(program for row in rows for program in set(row["programes"])).items()
            )]
        else:
            rows.sort(key=lambda row: (fold(row["nom"]), fold(row["municipi"] or "")))
    return {**result, "url_consulta": source, "estat": "resultats_publicats" if rows else "sense_resultats",
            "total": len(rows), "resultats": rows[offset:offset + limit],
            "seguent": offset + limit if offset + limit < len(rows) else None}


def community_args(question):
    text = " ".join(words(question))
    if re.search(r"\b(?:sollicitar|tramitar|subvencions?|solicitar|formalitzar)\b", text):
        return None
    args = {"mode": "recursos"}
    for pattern, filters in (
        (r"\b(?:ludoteques?|ludotecas?)\b", {"mode": "ludoteques"}),
        (r"\bcasals?(?: de| per a)? gent gran\b", {"mode": "casals_gent_gran"}),
        (r"\b(?:oficines? d afers socials(?: i families)?|oasf|oficinas? de asuntos sociales)\b", {"servei": "Oficines d’atenció ciutadana de la DGACIS"}),
        (r"\b(?:punts? de voluntariat|puntos? de voluntariado|oficina de voluntariat)\b", {"servei": "Punt de voluntariat"}),
        (r"\b(?:omnia itinerant|omnia movil)\b", {"servei": "Òmnia Itinerant"}),
        (r"\b(?:punts? omnia|xarxa omnia|programa omnia)\b", {"programa": "Programa Òmnia"}),
        (r"\b(?:cases? del mar|casas? del mar)\b", {"servei": "Casa del Mar"}),
        (r"\bcasals? civics?\b", {"servei": "Casal Cívic i Comunitari"}),
        (r"\bjugar i descobrir\b", {"programa": "Jugar i descobrir"}),
        (r"\bprograma joves\b", {"programa": "Joves"}),
        (r"\b(?:recursos d accio comunitaria|accio comunitaria inclusiva)\b", {}),
    ):
        if re.search(pattern, text):
            args.update(filters)
            break
    else:
        return None
    if place := re.search(r"\b(?:a|en|in)\s+([^?;]+?)[?!.]*$", question, re.I):
        args["municipi"] = place[1].strip()
    if args["mode"] == "recursos" and not {"servei", "programa"}.intersection(args):
        if re.search(r"\b(?:tipus|tipos|categories)\b", text):
            args["mode"] = "tipus"
        elif re.search(r"\b(?:programes|programas|programs)\b", text):
            args["mode"] = "programes"
    return args
