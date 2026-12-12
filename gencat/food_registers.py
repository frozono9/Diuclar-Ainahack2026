"""Public RIAAC activity rows and ASPCAT's RSIPAC search and detail services."""
import json
import re
import ssl
from functools import lru_cache
from urllib.parse import urlencode
from xml.etree import ElementTree as ET

import httpx
import truststore

from .discovery import _download
from .text import fold, words

RIAAC = ("https://agricultura.gencat.cat/ca/serveis/registres-oficials/agroalimentacio/"
         "registre-industries-agraries-alimentaries-catalunya/")
RIAAC_DATA = "https://analisi.transparenciacatalunya.cat/resource/p28j-xe65.json"
RSIPAC_GUIDE = "https://salutpublica.gencat.cat/ca/ambits/proteccio/registres/rsipac/index.html"
RSIPAC_ROOT = RSIPAC_GUIDE.removesuffix("index.html") + "cercador-rsipac/"
RSIPAC_SEARCH = RSIPAC_ROOT + "index.html"
RSIPAC_SERVICE = "https://salut.gencat.cat/rsiws/AppJava/rsipacService"
SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
WS = "http://ws.canalsalut.rsi.salut.cat/"
SANITARY_CODE = re.compile(r"\d{7,8}[A-Z]{1,3}")
PUBLISHED_CODE = re.compile(r"(?<!\w)\d{2}\.\d{5,6}/[a-z]{1,3}(?!\w)", re.I)
RIAAC_ID = re.compile(r"\d{9}")
RIAAC_FIELDS = ("establiment,n_m_riaac,municipi_establiment,comarca_establiment,adre_a,codi_postal,"
                "titularitat,sector,ccae,descripci_activitats,ccae_activ_pral,descripci_activitat_principal")
SOURCES = {"riaac": RIAAC, "rsipac": RSIPAC_SEARCH, "detall_rsipac": RSIPAC_SEARCH, "opcions_rsipac": RSIPAC_SEARCH}
OPTIONS = {"provincia": ("getProvincies", "provincia"), "comarca": ("getComarques", "comarca"),
           "municipi": ("getMunicipisProvincia", "municipi"), "clau": ("getClaus", "clau"),
           "activitat": ("getActivitatsClau", "activitat")}
SORT = {"nom": ("ASC_RAO", "establiment"), "adreca": ("ASC_DOM", "adre_a"),
        "municipi": ("ASC_MUN", "municipi_establiment")}


def _normal(text):
    return " ".join(words(text or ""))


def sanitary_code(value):
    cleaned = re.sub(r"[./\s]", "", value or "").upper()
    return cleaned if SANITARY_CODE.fullmatch(cleaned) else None


def _xml(parent, fields):
    for name, value in fields.items():
        element = ET.SubElement(parent, name)
        if isinstance(value, dict):
            _xml(element, value)
        else:
            element.text = str(value)


def _soap(action, fields):
    envelope = ET.Element(f"{{{SOAP}}}Envelope")
    ET.SubElement(envelope, f"{{{SOAP}}}Header")
    body = ET.SubElement(envelope, f"{{{SOAP}}}Body")
    method = ET.SubElement(body, f"{{{WS}}}{action}")
    _xml(method, fields)
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    headers = {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
               "Origin": "https://salutpublica.gencat.cat"}
    data = bytearray()
    with httpx.Client(verify=context, timeout=15) as client:
        with client.stream("POST", RSIPAC_SERVICE, content=ET.tostring(envelope, encoding="utf-8"),
                           headers=headers) as response:
            response.raise_for_status()
            for part in response.iter_bytes():
                data.extend(part)
                if len(data) > 1_000_000:
                    raise ValueError("La resposta del RSIPAC supera el límit de lectura.")
    if re.search(rb"<!DOCTYPE|<!ENTITY", data, re.I):
        raise ValueError("La resposta XML conté una declaració inesperada.")
    root = ET.fromstring(data)
    result = root.find(f"{{{SOAP}}}Body/{{{WS}}}{action}Response")
    if result is None:
        raise ValueError("El RSIPAC no ha retornat la resposta esperada.")
    return result


def _choice(node):
    return {"codi": node.findtext("codi"), "nom": node.findtext("descripcio")}


@lru_cache(maxsize=48)
def _options(kind, parent, day):
    action, tag = OPTIONS[kind]
    fields = {"idioma": "CAT"}
    if kind == "activitat":
        fields = {"clau": {"codi": parent, "idioma": "CAT"}}
    result = _soap(action, fields)
    return [choice for node in result.findall(tag) if (choice := _choice(node))["codi"] and choice["nom"]]


def _resolve(kind, value, parent, day):
    normalized = _normal(value)
    return next((choice["codi"] for choice in _options(kind, parent, day)
                 if normalized in {_normal(choice["nom"]), _normal(choice["codi"])}
                 or (normalized.isdecimal() and choice["codi"].isdecimal()
                     and int(normalized) == int(choice["codi"]))), None)


def _rsipac_entry(entry):
    code, state = entry.findtext("codi", ""), (entry.findtext("rgseaa") or "").strip()
    code = code.strip()
    result = {}
    for source, target in (("raoSocial", "rao_social"), ("domiciliIndustrial/descripcio", "domicili_industrial"),
                           ("municipi/descripcio", "municipi"), ("comarca/descripcio", "comarca"),
                           ("provincia/descripcio", "provincia"), ("descripcio", "rsipac"),
                           ("dataRsipac", "data_rsipac"), ("dateRgseaa", "data_rgseaa"),
                           ("dataDarreraActualitzacio", "data_actualitzacio")):
        if value := entry.findtext(source):
            result[target] = value.strip()
    if code:
        result["codi_rsipac"] = code
    if state:
        result["rgseaa"] = state
    if code or state:
        result["url"] = RSIPAC_ROOT + "detall-rsipac?" + urlencode({"rsipac": code, "rgseaa": state})
    if entry.find("clau") is not None:
        result["clau"] = _choice(entry.find("clau"))
    result["activitats"] = [_choice(row) for row in entry.findall("activitats/activitat")]
    return result


def _rsipac(base, query, codes, geographic, key, activity, page, day, order):
    fields = {"idioma": "CAT", **codes}
    if query:
        fields["raoSocial"] = query
    if activity and not key:
        return {**base, "estat": "cal_clau"}
    for kind, value in geographic.items():
        if not value:
            continue
        if not (code := _resolve(kind, value, None, day)):
            return {**base, "estat": "filtre_no_trobat", "camp": kind}
        fields[kind] = {"codi": code, "idioma": "CAT"}
    if key:
        if not (key_code := _resolve("clau", key, None, day)):
            return {**base, "estat": "filtre_no_trobat", "camp": "clau"}
        fields["clau"] = {"codi": key_code}
        if activity:
            if not (activity_code := _resolve("activitat", activity, key_code, day)):
                return {**base, "estat": "filtre_no_trobat", "camp": "activitat"}
            fields["activitats"] = {"activitat": {"codi": activity_code}}
    if len(fields) == 1:
        return {**base, "estat": "cal_criteri"}
    result = _soap("getRsipacList", {"rsipac": fields, "idioma": "CAT", "pagina": page, "pageSize": 10,
                                    "ordre": SORT[order][0]})
    data = result.find("rsipac")
    if data is None or data.find("numElements") is None:
        raise ValueError("Resposta de cerca RSIPAC incompleta.")
    total = int(data.findtext("numElements"))
    pages = int(data.findtext("pagina", "0"))
    if (error := _normal(data.findtext("error"))) and error != "no s han trobat resultats":
        raise ValueError("El RSIPAC ha retornat un error en la consulta.")
    if total and page <= pages and int(data.findtext("actual", "-1")) != (page - 1) * 10:
        raise ValueError("El RSIPAC no ha retornat la pàgina sol·licitada.")
    records = ([_rsipac_entry(row) for row in data.findall("rsipac") if row.find("raoSocial") is not None]
               if page <= pages else [])
    if total and page <= pages and not records:
        raise ValueError("No s’han pogut llegir els registres publicats.")
    for field, code in codes.items():
        result_field = "codi_rsipac" if field == "rsipac" else "rgseaa"
        if any(row.get(result_field) != code for row in records):
            raise ValueError("El RSIPAC ha retornat un codi diferent del sol·licitat.")
    return {**base, "estat": "resultats_publicats" if records else "sense_resultats", "total": total, "pagina": page,
            "data_font": data.findtext("dataObtencioDades"), "resultats": records,
            "pagina_seguent": page + 1 if page < pages else None}


@lru_cache(maxsize=3)
def _riaac(day):
    seen = set()
    result = []
    for start in range(0, 100_000, 3000):
        _, _, content = _download(RIAAC_DATA, params={"$select": f":id as fila_font,{RIAAC_FIELDS}",
                                                     "$order": ":id", "$offset": start, "$limit": 3000}, timeout=15)
        records = json.loads(content)
        if not isinstance(records, list):
            raise ValueError("Format inesperat del RIAAC.")
        for row in records:
            identifier = row.pop("fila_font")
            if identifier in seen:
                raise ValueError("El RIAAC ha canviat durant la lectura.")
            seen.add(identifier)
            result.append(row)
        if len(records) < 3000:
            return result
    raise ValueError("El RIAAC supera el límit de lectura.")


def lookup(mode, query, rsipac, rgseaa, riaac, town, county, province, key, activity, sector, page, day, order="nom"):
    base = {"mode": mode, "font": SOURCES[mode], "resultats": [], "pagina_seguent": None, "total": 0}
    codes = {name: value for name, value in (("rsipac", rsipac), ("rgseaa", rgseaa)) if value}
    if mode == "rsipac":
        return _rsipac(base, query, codes, {"municipi": town, "comarca": county, "provincia": province},
                       key, activity, page, day, order)
    if mode == "detall_rsipac":
        if not codes:
            return {**base, "estat": "cal_registre"}
        if not rsipac:
            # The public detail endpoint needs the Catalan key. The search service
            # resolves a state registration to its published establishment rows.
            return _rsipac(base, None, codes, {}, None, None, page, day, order)
        result = _soap("getRsipac", {"rsipac": {"rsipac": rsipac or "", "rgseaa": rgseaa or ""}, "idioma": "CAT"})
        records = [_rsipac_entry(row) for row in result.findall("rsipac") if row.find("raoSocial") is not None]
        records = [row for row in records if (not rsipac or row.get("codi_rsipac") == rsipac)
                   and (not rgseaa or row.get("rgseaa") == rgseaa)]
        return {**base, "estat": "resultats_publicats" if records else "sense_resultats",
                "total": len(records), "resultats": records}
    if mode == "opcions_rsipac":
        kind, parent = "clau", None
        if key:
            kind, parent = "activitat", _resolve("clau", key, None, day)
            if not parent:
                return {**base, "estat": "filtre_no_trobat", "camp": "clau"}
        records = _options(kind, parent, day)
        return {**base, "estat": "resultats_publicats" if records else "sense_resultats",
                "camp": kind, "total": len(records), "resultats": records}
    name = set(words(query or ""))
    sector_terms = set(words(sector or ""))
    activity_terms = set(words(activity or ""))
    found = [row for row in _riaac(day)
             if (not riaac or row.get("n_m_riaac") == riaac)
             and (not town or _normal(row.get("municipi_establiment")) == _normal(town))
             and (not county or _normal(row.get("comarca_establiment")) == _normal(county))
             and name <= set(words(row.get("establiment") or ""))
             and sector_terms <= set(words(row.get("sector") or ""))
             and activity_terms <= set(words(f'{row.get("ccae", "")} {row.get("descripci_activitats", "")}'))]
    found.sort(key=lambda row: (_normal(row.get(SORT[order][1])), _normal(row.get("establiment")),
                                row.get("n_m_riaac", ""), row.get("ccae", "")))
    first = (page - 1) * 10
    return {**base, "font_dades": RIAAC_DATA, "estat": "resultats_publicats" if found[first:first + 10] else "sense_resultats",
            "total": len(found), "establiments": len({r["n_m_riaac"] for r in found if r.get("n_m_riaac")}),
            "resultats": found[first:first + 10], "pagina": page, "pagina_seguent": page + 1 if first + 10 < len(found) else None}


def arguments(question):
    text = fold(question)
    marker = re.search(r"\b(?:rsipac|rgseaa|riaac)\b", question, re.I)
    if not marker or re.search(r"\b(?:inscriure|inscripcio|inscribir|alta|modificar|canviar|baixa|baja|cancellar|"
                              r"cancelar|certificat|certificado|incidencia|comunicar un error)\b", text):
        return None
    registry = marker[0].lower()
    mode = "riaac" if registry == "riaac" else "rsipac"
    if mode == "rsipac" and re.search(r"\bclaus\b", text):
        return {"mode": "opcions_rsipac"}
    if mode == "rsipac" and (code := PUBLISHED_CODE.search(text)):
        return {"mode": "detall_rsipac", registry: code[0]}
    if quoted := re.search(r'[«“"]([^»”"]+)[»”"]', question):
        return {"mode": mode, "q": quoted[1]}
    tail = question[marker.end():].strip(" ?!:.")
    if place := re.fullmatch(r"(?:a|en|al municipi de)\s+(.+)", tail, re.I):
        return {"mode": mode, "municipi": place[1]}
    tail = re.sub(r"^(?:de |del |d['’])", "", tail, flags=re.I)
    return {"mode": mode, **({"q": tail} if tail else {})}
