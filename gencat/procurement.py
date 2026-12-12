"""Read public procurement records and the publisher's linked notice data."""
import json
import re
from datetime import datetime
from urllib.parse import urlsplit

import httpx

from .discovery import MADRID, _download
from .text import fold, words

PORTAL = "https://contractaciopublica.cat/ca/"
BIDDERS = PORTAL + "empreses-licitadores"
BASE = "https://analisi.transparenciacatalunya.cat/resource/"
DATASETS = {"anuncis": "ybgg-dgi6", "execucio": "8idu-wkjv", "registre": "hb6v-jcbf", "programacio": "u9d7-egbx"}
PUBLICATIONS = ("futura", "cpm", "previ", "licitacio", "avaluacio", "adjudicacio",
                "formalitzacio", "anulacio", "agregada")
COLUMNS = {
    "anuncis": ("codi_expedient,nom_organ,denominacio,fase_publicacio,lloc_execucio,codi_cpv,numero_lot,"
               "termini_presentacio_ofertes,eina_presentacio_electronica,data_publicacio_anul,data_publicacio_anunci,"
               "data_publicacio_adjudicacio,data_publicacio_formalitzacio,enllac_publicacio,valor_estimat_contracte,"
               "denominacio_adjudicatari,import_adjudicacio_sense,"
               + ",".join("url_json_" + phase for phase in PUBLICATIONS)),
    "execucio": "codi_expedient,nom_organ,numero_lot,tipus_actuacio_execucio,denominacio_actuacio,data,data_fi,url_json",
    "registre": ("codi_expedient,organisme_contractant,descripcio_expedient,situaci_contractual,numero_lot,"
                 "codi_cpv,adjudicatari,import_adjudicacio,data_adjudicacio"),
    "programacio": ("any,mes_trimestre,departament_ens,descripci_del_contracte,tipus_de_contracte,"
                    "procediment_d_adjudicaci,import_estimat_vec,reserva_social"),
}


def link(value):
    return value.get("url") if isinstance(value, dict) else value


def _document(name, language, item):
    result = {"tipus": name, "idioma": language, "titol": item["titol"]}
    identifier, checksum = str(item.get("id", "")), str(item.get("hash", ""))
    if re.fullmatch(r"3[0-9]{8}", identifier) and re.fullmatch(r"[0-9a-fA-F]{32}", checksum):
        result["url"] = "https://contractaciopublica.cat/portal-api/descarrega-document/" + identifier + "/" + checksum
    return result


def _details(url, code):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != "contractaciopublica.cat" or not parsed.path.startswith(
        "/portal-api/documents-publicacio/"
    ):
        raise ValueError("Enllaç de publicació inesperat.")
    _, _, body = _download(url)
    data = json.loads(body)
    if data.get("codiExpedient") != code:
        raise ValueError("El document no correspon al codi de l’expedient.")
    public = data["publicacio"]
    fields = public.get("dadesPublicacio") or {}
    docs = []
    for name, values in fields.items():
        if not isinstance(values, dict):
            continue
        for language, items in values.items():
            if not isinstance(items, list):
                continue
            docs.extend(_document(name, language, item)
                        for item in items if isinstance(item, dict) and item.get("titol") and item.get("path"))
    deadline = fields.get("dataTerminiPresentacioOSolicitud")
    if deadline:
        instant = datetime.fromisoformat(deadline)
        if instant.tzinfo:
            deadline = instant.astimezone(MADRID).isoformat()
    return {"font": url, "fase": public.get("fase", {}).get("ca"),
            "termini": deadline,
            "titol": public.get("dadesBasiquesPublicacio", {}).get("denominacio"),
            "publicada": data.get("dataPublicacioReal"), "documents": docs}


def contracts(mode, query, code, agency, cpv, open_only, details, offset, limit, phase=None):
    source = BASE + DATASETS[mode] + ".json"
    params = {"$select": COLUMNS[mode], "$limit": limit + 1, "$offset": offset, "$order": ":id"}
    if query:
        params["$q"] = query
    if code:
        params["codi_expedient"] = code
    filters = []
    if cpv:
        pattern = cpv if "-" in cpv else cpv + "-_"
        filters.append(f"(codi_cpv = '{cpv}' OR codi_cpv LIKE '{pattern}' "
                       f"OR codi_cpv LIKE '{pattern}||%' OR codi_cpv LIKE '%||{pattern}||%' "
                       f"OR codi_cpv LIKE '%||{pattern}')")
    if agency:
        field = {"anuncis": "nom_organ", "execucio": "nom_organ", "registre": "organisme_contractant",
                 "programacio": "departament_ens"}[mode]
        params[field] = agency
    if phase:
        params["fase_publicacio"] = phase
    now = datetime.now(MADRID)
    if open_only:
        params["fase_publicacio"] = "Anunci de licitació"
        filters.append(f"termini_presentacio_ofertes > '{now.strftime('%Y-%m-%dT%H:%M:%S')}' "
                            "AND data_publicacio_anul IS NULL AND data_publicacio_adjudicacio IS NULL "
                            "AND data_publicacio_formalitzacio IS NULL")
        params["$order"] = "termini_presentacio_ofertes, :id"
    elif mode == "anuncis":
        params["$order"] = "data_publicacio_anunci DESC NULL LAST, :id"
    if filters:
        params["$where"] = " AND ".join(filters)
    url, _, body = _download(source, params=params)
    rows = json.loads(body)
    if not isinstance(rows, list):
        raise ValueError("Format de dades inesperat.")
    results = []
    for row in rows[:limit]:
        publications = {phase: link(row.get("url_json_" + phase)) for phase in PUBLICATIONS
                        if row.get("url_json_" + phase)}
        row = {k: v for k, v in row.items() if not k.startswith("url_json_")}
        row["publicacions"] = publications
        if mode == "anuncis":
            row["enllac_publicacio"] = link(row.get("enllac_publicacio"))
            tool = row.get("eina_presentacio_electronica")
            row["estat_presentacio"] = {
                "Sobre digital": "requereix_signatura_digital",
                "Telemàtica": "cal_confirmar_requisits_al_portal",
                "Altres": "canal_indicat_a_l_anunci",
            }.get(tool, "no_verificat")
        if details:
            detail_url = publications.get("licitacio")
            row["detall"] = {"estat": "font_no_publicada"}
            if detail_url:
                try:
                    row["detall"] = {"estat": "publicat", **_details(detail_url, row["codi_expedient"])}
                except (httpx.HTTPError, KeyError, ValueError, TypeError):
                    row["detall"] = {"estat": "font_no_disponible", "font": detail_url}
        results.append(row)
    return {"estat": "resultats_publicats" if results else "sense_resultats", "mode": mode,
            "font": source, "url_consulta": url, "consultada": now.isoformat(), "files": results,
            "seguent": offset + limit if len(rows) > limit else None, "portal": PORTAL,
            "presentacio_ofertes": "execucio_no_verificada", "espai_licitadores": BIDDERS,
            "filtre_termini": "termini_publicat_al_conjunt_de_dades" if open_only else None}


def chat_args(question):
    text = fold(question)
    mode = "anuncis"
    if re.search(r"\b(?:execucio|ejecucion|prorrogues|prorrogas)\b", text):
        mode = "execucio"
    elif re.search(r"\b(?:registre|registro)\b", text):
        mode = "registre"
    elif re.search(r"\b(?:programad\w*|planificad\w*|programacio|programacion)\b", text):
        mode = "programacio"
    args = {"mode": mode, "limit": 5}
    code = re.search(r"\b[\w-]*\d[\w-]*/\d{4}\b|\b(?:expedient|expediente)\s+(\d{3,8})\b", question, re.I)
    if code:
        args["codi"] = code[1] or code[0]
        if mode == "anuncis":
            args["detall"] = True
    else:
        ignored = set(words("quines quais quins què que hi ha hay cerca buscar vull veure mostra estan estan abiertas abierta ofertas licitació plecs té últimes "
                            "últims ltimas ultimas actual vigents vigentes obertes oberta abiertas abierta termini "
                            "plazo licitacions licitació licitaciones licitacion contractació contratación "
                            "publica pública contractes contratos de del pel pels dels l les el els la los las "
                            "un una per para a en amb i y com cómo puc puedo consultar sobre programada programació "
                            "execució ejecución planificada planificado registre registro ara avui hoy Generalitat Catalunya cataluna"
                            " informació información disponibles gencat"))
        query = " ".join(w for w in words(text) if w not in ignored)
        if query:
            args["q"] = query
    if mode == "anuncis":
        for concept, label in (("adjudic", "Adjudicació"), ("formalitz", "Formalització"), ("anul", "Anul·lació")):
            if re.search(r"\b" + concept, text):
                args["fase"] = label
                if "q" in args:
                    rest = " ".join(w for w in args["q"].split() if not w.startswith(concept))
                    if rest:
                        args["q"] = rest
                    else:
                        args.pop("q")
                break
    if mode == "anuncis" and not code and "fase" not in args:
        args["en_termini"] = bool(re.search(r"\b(?:obert\w*|abiert\w*|vigent\w*|en termini|en plazo)\b", text))
    return args
