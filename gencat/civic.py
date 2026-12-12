"""Public activities and civic centres from the PGEC portal."""
import json
import re
from datetime import date, datetime
from functools import lru_cache

import httpx

from .discovery import MADRID, _download, _municipalities, _plain
from .sports import named_options
from .text import fold, words

PORTAL = "https://pgec.gencat.cat/"
HOME = PORTAL + "inici"
API = PORTAL + "api/v1/"
FORM = PORTAL + "formulari-preinscripcio/"
SPACE_FORM = PORTAL + "formulari-solicitud"
ACTIVITY_CODE = re.compile(r"(?:FA|CE)[0-9]{1,8}[/_][0-9]{4}[/_][0-9]{1,10}", re.I)
PUBLIC_ACTIVITIES = ("paginaInici:::|true|", "estat:::|APROVAT|")
PUBLIC_CENTRES = "actiu:::|true|,publico:::|true|"


def _request(path, **params):
    source, _, raw = _download(API + path, params=params, max_bytes=3_000_000)
    return source, json.loads(raw)


def _date(raw):
    if not raw:
        return None
    try:
        return (datetime.strptime(raw[:10], "%d/%m/%Y").date() if "/" in raw[:10]
                else date.fromisoformat(raw[:10]))
    except ValueError:
        return None


def _centre(raw):
    addr = raw.get("adreca") or {}
    municipality = addr.get("municipi") or {}
    return {"id": raw["id"], "nom": raw["nom"].strip(), "municipi": municipality.get("nom"),
            "adreca": " ".join(str(x) for x in ((addr.get("tipusVia") or {}).get("nom"),
                addr.get("nomVia"), addr.get("numero")) if x),
            "codi_postal": addr.get("codiPostal"), "telefon": raw.get("telefon")}


def _activity(row, today):
    online = row.get("obertInLinea") is True
    opens = _date(row.get("dataInscripcioInici"))
    closes = _date(row.get("dataInscripcioFi"))
    if not online:
        status = "presencial"
    elif not (opens and closes):
        status = "dates_no_publicades"
    elif today < opens:
        status = "encara_no_oberta"
    elif today > closes:
        status = "tancada"
    else:
        status = "oberta_segons_calendari"
    code = row["codi"]
    return {"codi": code, "nom": row["nomActivitat"].strip(), "tipus_font": row.get("tipusActivitatDestacada"),
            "descripcio": _plain(row.get("objectiusDescripcio")),
            "inici_font": row.get("dataActivitatInici"), "final_font": row.get("dataActivitatFinal"),
            "hora_inici": row.get("horariInici"), "hora_fi": row.get("horariFi"),
            "tematiques": [{"id": item["id"], "nom": item["nom"]} for item in row.get("tematiques") or []],
            "equipament": _centre(row["equipamentCivic"]) if row.get("equipamentCivic") else None,
            "inscripcio": {"estat": status, "inici_font": row.get("dataInscripcioInici"),
                           "fi_font": row.get("dataInscripcioFi"),
                           "url": FORM + code.replace("/", "_") if status == "oberta_segons_calendari" else None}}


@lru_cache(maxsize=4)
def _options(path, day):
    _, payload = _request(path, size=1000)
    return [{"id": item["id"], "nom": item["nom"]} for item in payload["content"] if item["id"]]


def _municipality(query, today):
    options = _options("municipis", today)
    exact = [row for row in options if words(row["nom"]) == words(query)]
    if len(exact) == 1:
        return exact[0], []
    recognized = named_options(query, _municipalities())
    if len(recognized) == 1:
        _, code = recognized[0]
        canonical = next((row for row in options if row["id"] == int(code[:5])), None)
        if canonical:
            return canonical, []
    terms = set(words(query))
    return None, [row for row in options if terms <= set(words(row["nom"]))][:20]


def civic(mode, query, municipality, centre, theme, first_day, last_day, registration, code, page, limit):
    today = datetime.now(MADRID).date()
    result = {"mode": mode, "font": HOME}
    if mode == "activitat":
        key = code.upper().replace("_", "/")
        _, payload = _request("activitatsDestacades", search=",".join((*PUBLIC_ACTIVITIES, f"codi:::|{key}|")), size=2)
        row = next((item for item in payload["content"] if item.get("codi") == key
                    and item.get("paginaInici") is True and item.get("estat") == "APROVAT"), None)
        if row is None:
            return {**result, "estat": "activitat_no_publicada", "resultats": []}
        activity = _activity(row, today)
        if row.get("tipusActivitatDestacada") == "CE":
            try:
                _, organizers = _request("cessionsEspais/", search=f'codi:|{row["codi"]}|', size=2)
                match = next((item for item in organizers["content"] if item.get("codi") == row["codi"]), None)
                if match is not None:
                    activity["entitats_organitzadores"] = [entity["nom"] for entity in match.get("ceFormEntitats") or []]
                    activity["cost_per_persona_font"] = match.get("costTotalPerUsuari")
            except (httpx.HTTPError, KeyError, ValueError, TypeError):
                activity["estat_organitzador"] = "font_no_disponible"
        return {**result, "url_consulta": HOME, "estat": "resultats_publicats", "total": 1, "resultats": [activity]}

    if municipality:
        place, options = _municipality(municipality, today)
        if not place:
            return {**result, "estat": "cal_municipi", "opcions": options, "resultats": []}
        result["municipi_font"] = place
    else:
        place = None
    if mode == "activitats":
        conditions = list(PUBLIC_ACTIVITIES)
        if query:
            conditions.append(f"nomActivitat:|{query}|")
        if place:
            conditions.append(f'municipiId:::|{place["id"]}|')
        if centre:
            conditions.append(f"equipamentCivicId:::|{centre}|")
        if theme:
            conditions.append(f"tematicaId:::|{theme}|")
        if first_day:
            conditions.append(f"dataActivitatFinal>|{first_day.isoformat()}|")
        if last_day:
            conditions.append(f"dataActivitatInici<|{last_day.isoformat()}|")
        if registration:
            conditions += ["obertInLinea:::|true|", f"dataInscripcioInici<|{today.isoformat()}|",
                           f"dataInscripcioFi>|{today.isoformat()}|"]
        _, payload = _request("activitatsDestacades", search=",".join(conditions),
                              page=page - 1, size=limit, sort="codi,asc")
        rows = [_activity(row, today) for row in payload["content"]
                if row.get("paginaInici") is True and row.get("estat") == "APROVAT"]
        total = payload["totalElements"]
    else:
        endpoint = "equipamentsCivics" if mode == "equipaments" else "tematiques"
        params = {"search": PUBLIC_CENTRES} if mode == "equipaments" else {}
        _, payload = _request(endpoint, size=1000, **params)
        if mode == "equipaments":
            rows = [_centre(row) for row in payload["content"] if row.get("actiu") is True and row.get("publico") is True]
            if place:
                rows = [row for row in rows if row["municipi"] == place["nom"]]
        else:
            rows = [{"id": row["id"], "nom": row["nom"]} for row in payload["content"] if row.get("actiu") is True]
        if query:
            terms = set(words(query))
            rows = [row for row in rows if terms <= set(words(row["nom"]))]
        total = len(rows)
        rows = rows[(page - 1) * limit:page * limit]
    return {**result, "url_consulta": HOME, "estat": "resultats_publicats" if rows else "sense_resultats",
            "total": total, "resultats": rows, "pagina_seguent": page + 1 if page * limit < total else None}


def civic_args(question):
    slug = " ".join(words(question))
    if re.search(r"\b(?:subvencions?|demanar cessio|sollicitar espai|inscriure m|recuperar contrasenya)\b", slug):
        return None
    if not (re.search(r"\b(?:pgec|activitats civiques)\b", slug)
            or re.search(r"\b(?:casals? civics?|equipaments civics)\b", slug)
            and re.search(r"\b(?:activitats?|tallers?|tematiques|inscripci(?:o|ons))\b", slug)):
        return None
    if code := ACTIVITY_CODE.search(question):
        return {"mode": "activitat", "codi": code[0]}
    args = {"mode": "activitats"}
    if re.search(r"\b(?:tematiques|temas|themes)\b", slug):
        return {"mode": "tematiques"}
    if match := re.search(r"\b(?:activitats?|tallers?)\s+(?:de\s+)?(.+?)\s+(?:al|als|en|a)\s+(?:el\s+)?casals?\b",
                          question, re.I):
        query = re.sub(r"^(?:c[ií]viques?|disponibles|properes?)\s*", "", match[1], flags=re.I).strip()
        if query:
            args["q"] = query
    if city := re.search(r"\b(?:a|en)\s+(?!casals?\b|el\s+casal\b)([^?;]+?)[?!.]*$", question, re.I):
        args["municipi"] = city[1].strip()
    if re.search(r"\b(?:equipaments|centres|casals)\b", slug) and not re.search(
        r"\b(?:activitats?|tallers?|inscripci(?:o|ons))\b", slug
    ):
        return {**args, "mode": "equipaments"}
    if re.search(r"\b(?:properes?|proximas?|upcoming)\b", slug):
        args["des_de"] = datetime.now(MADRID).date().isoformat()
    if re.search(r"\b(?:inscripcio oberta|inscripcions obertes|inscripciones abiertas|open registration)\b", slug):
        args["inscripcio_oberta"] = True
    return args
