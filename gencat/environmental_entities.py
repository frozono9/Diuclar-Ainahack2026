"""Public environmental nonprofit register and declared areas of activity."""
import re
from collections import Counter
from functools import lru_cache
from time import time

from .sports import rows
from .text import fold, words

GUIDE = ("https://mediambient.gencat.cat/ca/05_ambits_dactuacio/persones-i-natura/"
         "entitats-ambientals/registre-entitats-medi-ambient")
DATASET = "https://analisi.transparenciacatalunya.cat/Medi-Ambient/Registre-d-Entitats-de-Medi-Ambient/ygq5-mccp/about_data"
API = "https://analisi.transparenciacatalunya.cat/resource/ygq5-mccp.json"
PROCEDURE = "https://tramits.gencat.cat/ca/tramits/tramits-temes/Registre-dEntitats-de-Medi-Ambient"
TOPICS = {
    "agricultura": "Agricultura",
    "aigues_continentals": "Aigües continentals",
    "conservacio_biodiversitat": "Conservació de la biodiversitat",
    "boscos_incendis_reforestacio": "Boscos, incendis i reforestació",
    "contaminacio_aire_acustica": "Contaminació de l’aire, acústica o lumínica",
    "custodia_territori": "Custòdia del territori",
    "educacio_sensibilitzacio": "Educació i sensibilització ambiental",
    "energies_renovables": "Energies renovables",
    "medi_litoral_mari": "Medi litoral marí",
    "mobilitat_sostenible": "Mobilitat sostenible",
    "ordenacio_territori": "Ordenació del territori",
    "residus": "Residus",
    "altres_ambits": "Altres àmbits",
}
FIELDS = ("nom_entitat", "tipus_entitat", "municipi_seu_social", "comarca_seu_social", "provincia_seu_social",
          "delegacio_catalunya", "finalitat_ambiental", "ambits_actuacio_principals", "ambit_territorial_actuacio",
          "comarca_principal_actuacio", "municipi_principal_actuacio", "data_inscripcio", "estat_inscripcio")
OTHER_TOPICS = tuple(f"altres_ambits_{i}" for i in range(1, 6))
FACETS = {"tipus": "tipus_entitat", "estat_inscripcio": "estat_inscripcio", "finalitat": "finalitat_ambiental",
          "ambit_territorial": "ambit_territorial_actuacio"}


def _key(text):
    return " ".join(words(text))


def _terms(value):
    return [part.strip() for part in (value or "").split("|") if part.strip() and part.strip() != "N/A"]


def _place(value):
    name, _, article = value.partition(",")
    if article.strip().lower() in {"el", "la", "els", "les", "l'", "l’"}:
        return _key(article + " " + name)
    return _key(value)


@lru_cache(maxsize=4)
def _snapshot(hour):
    count = 1000
    # Public organisation details only. The source also has a tax ID and e-mail column.
    params = {"$select": ",".join((*FIELDS, *TOPICS, *OTHER_TOPICS)),
              "$order": "nom_entitat,:id", "$limit": count}
    source, records = rows(API, **params)
    page = records
    while len(page) == count:
        _, page = rows(API, **{**params, "$offset": len(records)})
        records.extend(page)
    if any(not row.get("nom_entitat") for row in records):
        raise ValueError("Hi ha entrades sense denominació al registre públic.")
    return source, records


def _normalise(record):
    public = {name: record[name] for name in FIELDS if record.get(name) not in (None, "", "N/A")}
    public["nom"] = public.pop("nom_entitat")
    if date := public.get("data_inscripcio"):
        public["data_inscripcio"] = date.split("T")[0]
    public["temes_declarats"] = [topic for topic in TOPICS if record.get(topic) == "Sí"]
    public["altres_temes_declarats"] = [record[field] for field in OTHER_TOPICS
                                       if record.get(field) not in (None, "", "N/A")]
    return public


def _matches(record, search, town, county, territory_kind, topics, facets):
    if search and not search <= set(words(record["nom_entitat"])):
        return False
    if any(record.get(topic) != "Sí" for topic in topics):
        return False
    for facet, value in facets.items():
        if _key(value) not in {_key(part) for part in _terms(record.get(FACETS[facet]))}:
            return False
    town_col, county_col = (("municipi_seu_social", "comarca_seu_social") if territory_kind == "seu_social"
                            else ("municipi_principal_actuacio", "comarca_principal_actuacio"))
    if town and _place(town) not in {_place(value) for value in _terms(record.get(town_col))}:
        return False
    return not county or _key(county) in {_key(value) for value in _terms(record.get(county_col))}


def nonprofits(mode, query, town, county, territory_kind, topics, facets, offset, limit):
    source, records = _snapshot(int(time()) // 3600)
    chosen = [record for record in records if _matches(
        record, set(words(query or "")), town, county, territory_kind, topics, facets)]
    if mode == "opcions":
        entries = [{"camp": "tema", "codi": name, "nom": label,
                    "total": sum(row.get(name) == "Sí" for row in chosen)} for name, label in TOPICS.items()]
        for field, column in FACETS.items():
            counts = Counter(value for row in chosen for value in _terms(row.get(column)))
            entries.extend({"camp": field, "nom": value, "total": count} for value, count in sorted(counts.items()))
    else:
        entries = [_normalise(row) for row in chosen]
    kept = entries[offset:offset + limit]
    return {"mode": mode, "font": GUIDE, "dades_obertes": DATASET, "url_consulta": source,
            "estat": "resultats_publicats" if entries else "sense_resultats",
            "criteri_territorial": territory_kind, "tramits": PROCEDURE, "total": len(entries),
            "seguent": offset + limit if offset + limit < len(entries) else None, "resultats": kept}


def arguments(question):
    text = fold(question)
    if re.search(r"\b(?:inscriure|inscribir|inscriurem|inscripcio|inscripcion|alta|modificar|modificacio|canviar|actualitzar|baixa|baja|descarregar|descargar)\b", text):
        return None
    explicit = re.search(r"\b(?:registre d.entitats de medi ambient|registro de entidades de medio ambiente)\b", text)
    generic = re.search(r"\b(?:entitats ambientals|entidades ambientales|associacions ambientals|asociaciones ambientales)\b", text)
    if not (explicit or generic) or re.search(r"\b(?:col.laboradores|colaboradoras|habilitades|habilitadas|voluntariat|voluntariado|respondre|responder|avaluacio|evaluacion)\b", text):
        return None
    result = {"mode": "registre"}
    if title := re.search(r'["«]([^"»]{2,180})["»]', question):
        result["q"] = title[1]
    if county := re.search(r"\bcomarca (?:de|del) ([\w ’'·-]{2,80})[?.!]*\s*$", question, re.I):
        result["comarca"] = county[1].strip()
    elif place := re.search(r"\b(?:municipi|municipio) (?:de|del) ([\w ’'·-]{2,80})[?.!]*\s*$|"
                            r"\b(?:a|en) ([A-ZÀ-Ü][\w’'·-]*(?: [\w’'·-]+){0,4})[?.!]*\s*$", question):
        town = (place[1] or place[2]).strip()
        if _key(town) in {"catalunya", "espanya"}:
            result["ambit_territorial"] = town
        else:
            result["municipi"] = town
    if re.search(r"\b(?:treballen|actuen|actuan|trabajan)\s+(?:a|en)\b", text):
        result["territori"] = "actuacio_declarada"
    topics = [code for code, label in TOPICS.items()
              if f" {_key(label)} " in f" {_key(question)} "]
    if topics:
        result["temes"] = topics
    return result
