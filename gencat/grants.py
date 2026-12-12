"""Find public grant calls and distinguish registered calls from awarded funds."""
import json
import re
from datetime import datetime
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup

from .discovery import MADRID, _download
from .text import fold, words

CIDO = "https://cido.diba.cat/subvencions"
RAISC = "https://economia.gencat.cat/ca/ambits-actuacio/ajuts-subvencions/registre/"
BASE = "https://analisi.transparenciacatalunya.cat/resource/"
DATASETS = {"convocatories": "3gku-b36y", "registre": "khxn-nv6a", "concessions": "s9xt-n979"}
REGISTRY_FIELDS = (
    "codi_raisc,codi_bdns,entitat_oo_aa_o_departament_1,tipus_de_convocat_ria,any_de_la_convocat_ria,"
    "t_tol_convocat_ria_catal,t_tol_convocat_ria_castell,objecte_de_la_convocat_ria,"
    "url_diari_oficial,url_catala_bases_reg,url_castella_bases_reguladores,import_total_convocat_ria,"
    "data_inici_presentaci_sol,data_fi_presentaci_sol,data_fi_termini_presentaci_sol_licitud,"
    "hora_fi_presentaci_sol_licituds,seu_electr_nica,tipus_de_beneficiaris"
)


def _http_link(value, base=None):
    if not value or not value.strip():
        return None
    url = value.strip()
    if base:
        url = urljoin(base, url)
    parsed = urlsplit(url)
    if parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username and not parsed.password:
        if parsed.hostname == "seu-e.cat" and "p_auth=" in parsed.query:
            query = urlencode([(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k != "p_auth"])
            return urlunsplit(parsed._replace(query=query))
        return url
    return None


def _call_details(url):
    if not re.fullmatch(r"https://cido\.diba\.cat/subvencions/\d+", url):
        raise ValueError("Fitxa no reconeguda.")
    source, _, body = _download(url)
    soup = BeautifulSoup(body, "html.parser")
    if not (status := soup.select_one("p.estat")):
        raise ValueError("No s’ha trobat l’estat publicat.")
    detail = {"estat": "fitxa_publicada", "estat_convocatoria": status.get_text(" ", strip=True), "font": source}
    labels = {"identificador": "identificador", "expedient": "expedient",
              "qui ho pot sollicitar": "destinataris", "materies": "materies"}
    for label in soup.select("dt"):
        if not (value := label.find_next_sibling("dd")):
            continue
        key = fold(label.get_text(" ", strip=True)).strip(":")
        text = value.get_text(" ", strip=True)
        if key in labels:
            detail[labels[key]] = text
        elif "presentacio de sollicituds" in key:
            field = "inici_publicat" if "inici" in key else "termini_publicat"
            detail[field] = text
        elif key == "acces al tramit":
            anchor = value.select_one("a[href]")
            if anchor and (application := _http_link(anchor["href"], source)):
                detail["tramit"] = application
    publications = []
    for record in soup.select("table.adjunts tr"):
        cells = record.find_all("td", recursive=False)
        if len(cells) < 5 or not (stamp := cells[0].find("time", datetime=True)):
            continue
        links = {}
        for anchor in cells[4].select("a[href]"):
            target = _http_link(anchor["href"], source)
            if target:
                image = anchor.find("img", alt=True)
                links.setdefault(target, image["alt"] if image else anchor.get_text(" ", strip=True))
        publications.append({"data": stamp["datetime"], "fase": cells[3].get_text(" ", strip=True),
                             "diari": cells[1].get_text(" ", strip=True),
                             "enllacos": [{"url": link, "titol": title} for link, title in links.items()]})
    detail["publicacions"] = publications
    today = datetime.now(MADRID).date()
    detail["estat_termini"] = "segons_estat_publicat"
    if detail["estat_convocatoria"] == "Termini obert":
        for field, predicate in (("inici_publicat", lambda day: day > today),
                                 ("termini_publicat", lambda day: day < today)):
            match = re.search(r"\b\d{1,2}/\d{1,2}/\d{4}\b", detail.get(field, ""))
            if match:
                stamp = datetime.strptime(match[0], "%d/%m/%Y").date()
                if predicate(stamp):
                    detail["estat_termini"] = "dates_i_estat_en_conflicte"
                    break
    return detail


def grants(mode, q, code, agency, open_only, include_details, offset, limit):
    source = BASE + DATASETS[mode] + ".json"
    params = {"$limit": limit + 1, "$offset": offset, "$order": ":id"}
    if mode == "convocatories":
        params.update({"$select": "resum,data_pub,enlla,codi_ens,nom_ens,estat", "$order": "data_pub DESC,:id"})
        if open_only:
            params["estat"] = "Termini obert"
    elif mode == "registre":
        params.update({"$select": REGISTRY_FIELDS, "$order": "any_de_la_convocat_ria DESC,:id"})
    else:
        field = "codi_bdns" if code.isdecimal() else "codi_raisc"
        params = {"$select": "count(*) as registres,sum(import_subvenci_pr_stec_ajut) as import_publicat",
                  "$where": f"{field} = '{code.upper()}'", "$offset": offset}
    if q:
        params["$q"] = q
    if agency:
        params["nom_ens" if mode == "convocatories" else "entitat_oo_aa_o_departament_1"] = agency
    if code and mode != "concessions":
        params["codi_bdns" if code.isdecimal() else "codi_raisc"] = code.upper()
    url, _, body = _download(source, params=params, timeout=20 if mode == "concessions" else 7)
    found = json.loads(body)
    if not isinstance(found, list):
        raise ValueError("Format inesperat.")
    results = []
    for row in found[:limit]:
        if mode == "convocatories":
            external = row.pop("enlla", {})
            row["fitxa"] = external.get("url")
            if include_details:
                try:
                    row["detall"] = _call_details(row["fitxa"] or "")
                except (httpx.HTTPError, ValueError, KeyError):
                    row["detall"] = {"estat": "font_no_disponible"}
        elif mode == "registre":
            row["estat_termini"] = "cal_verificar_la_convocatoria"
            row["tramit"] = _http_link(row.get("seu_electr_nica"))
        elif mode == "concessions":
            if int(row["registres"]) == 0:
                continue
            row[field] = code.upper()
        results.append(row)
    return {"estat": "resultats_publicats" if results else "sense_resultats", "mode": mode,
            "font": source, "url_consulta": url, "portal": CIDO if mode == "convocatories" else RAISC,
            "files": results, "seguent": offset + limit if len(found) > limit else None,
            "consultada": datetime.now(MADRID).isoformat(), "presentacio": "execucio_no_verificada"}


def grant_route(question):
    text = fold(question)
    if re.search(r"\b(?:raisc|bdns)\b", text):
        return RAISC
    if re.search(r"\b(?:ajuts?|subvenci\w*|ayudas?)\b", text) and re.search(
        r"\b(?:convocatories?|convocatorias?|obert\w*|abiert\w*|vigent\w*|concessions?|concesiones?)\b", text
    ):
        return RAISC if re.search(r"\b(?:concessions?|concesiones?)\b", text) else CIDO
    return None


def chat_args(question):
    text = fold(question)
    portal = grant_route(question)
    if portal == RAISC:
        mode = "concessions" if re.search(r"\b(?:concessions?|concesiones?)\b", text) else "registre"
        result = {"mode": mode, "limit": 5}
        code = re.search(r"\b[A-Za-z0-9]{2,12}-\d{2}-\d{2,5}\b|\bBDNS\s+(\d{4,8})\b", question, re.I)
        if code:
            result["codi"] = code[1] or code[0]
        return result
    stop = set(words("quines quins que hi ha estan estar hay existen cerca buscar vull veure mostra puc consultar sobre"
                     " ajut ajuts subvencio subvencions ayuda ayudas subvencion subvenciones convocatoria convocatorias"
                     " convocatories obert obertes oberts abiert abiertas abiertos vigents vigentes termini termini"
                     " prazo plazo de del dels des en a per para con amb i y el els la les un una actualment ara avui hoy"
                     " d l gencat generalitat catalunya cataluna disponibles"))
    query = " ".join(word for word in words(text) if word not in stop)
    result = {"mode": "convocatories", "limit": 5, "detall": True,
              "obertes": bool(re.search(r"\b(?:obert\w*|abiert\w*|vigent\w*)\b", text))}
    if query:
        result["q"] = query
    return result
