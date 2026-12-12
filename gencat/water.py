"""Look up dated observations published by the Catalan Water Agency."""
import re
from datetime import date, datetime

from .discovery import MADRID, _municipalities
from .sports import BASE, named_options, rows
from .text import fold, words

ACA = "https://aca.gencat.cat/ca/laigua/portal-sequera/estat-actual/"
VIEWER = "https://sequera.aca.gencat.cat/visseq/"
INTERCOMMUNITY = ("https://www.miteco.gob.es/es/agua/temas/observatorio-nacional-de-la-sequia/"
                  "informes-mapas-seguimiento.html")
DROUGHT = BASE + "i5n8-43cw.json"
RESERVOIRS = BASE + "gn9e-3qhr.json"


def observations(mode, place, day):
    today = datetime.now(MADRID).date()
    if day and day > today:
        return {"estat": "data_futura", "font": ACA, "dia": day.isoformat()}
    if mode == "sequera":
        towns = named_options(place or "", _municipalities())
        if len(towns) != 1:
            return {"estat": "cal_municipi", "opcions": [t[0] for t in towns], "font": ACA}
        town, code = towns[0]
        target = (day or today).isoformat()
        source, data = rows(DROUGHT, codi_municipi=code, **{
            "$where": f"data_canvi_estat_sequera <= '{target}T23:59:59'",
            "$order": "data_canvi_estat_sequera DESC, :id", "$limit": 1})
        return {"estat": "canvi_publicat" if data else "sense_registre", "municipi": town,
                "dia_consulta": target, "dades": data,
                **({"altres_demarcacions": INTERCOMMUNITY} if not data else {}), "url_consulta": source, "font": VIEWER,
                "abast": "Conques internes. L’últim canvi publicat identifica l’estat registrat. "
                         "Consulta les mesures vigents de l’ACA i les ordenances municipals."}
    if not day:
        _, latest = rows(RESERVOIRS, **{"$select": "max(dia) as dia"})
        if not latest or not latest[0].get("dia"):
            return {"estat": "sense_registre", "font": ACA, "dades": []}
        day = date.fromisoformat(latest[0]["dia"][:10])
    source, data = rows(RESERVOIRS, dia=day.isoformat() + "T00:00:00.000",
                        **{"$order": "estaci", "$limit": 100})
    if place:
        terms = set(words(place))
        data = [r for r in data if terms <= set(words(r["estaci"]))]
    return {"estat": "mesures_publicades" if data else "sense_registre", "dia": day.isoformat(),
            "dades": data, "font": ACA, "url_consulta": source}


def water_mode(question):
    text = fold(question)
    if re.search(r"\b(?:embassaments?|embalses?|pantans?|panta)\b", text) and re.search(
        r"\b(?:nivell|nivel|reserv\w*|volum\w*|agua|aigua|plens?|porcentaj\w*|percentatg\w*|capacitat|estat)\b", text
    ):
        return "embassaments"
    if re.search(r"\b(?:sequera|sequia)\b", text) and not re.search(
        r"\b(?:subvenc|ajut|ayuda|indemniz|indemnitz|sollicit|solicit)\w*", text
    ):
        return "sequera"
    return None


def reservoir_query(question):
    phrase = re.search(r"\b(?:pant[aà]|pantano|embassament|embalse)\s+(?:de[l]?\s+|d[’'])?(.+?)(?=\s+(?:el|avui|hoy|ahir|ayer|actualment)\b|[?!.]|$)", question, re.I)
    if phrase:
        return phrase[1].strip()
    return None
