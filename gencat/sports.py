"""Look up facilities by their census spaces' published primary activity."""
import json
import re
from functools import lru_cache
from pathlib import Path

from .discovery import _download, _municipalities
from .text import fold, words

SPORTS = "https://equipaments.esport.gencat.cat/ceeree/"
BASE = "https://analisi.transparenciacatalunya.cat/resource/"
FACILITIES = BASE + "5zd6-bk6r.json"
SPACES = BASE + "edxn-ww2s.json"
ALIASES = {"futsal": "Futbol sala", "baloncesto": "Bàsquet", "basketball": "Bàsquet",
           "basket": "Bàsquet", "padel": "Tennis de pala (pàdel)", "tenis": "Tennis",
           "swimming": "Natació", "natacion": "Natació", "nadar": "Natació", "nedar": "Natació",
           "hiking": "Senderisme", "senderismo": "Senderisme", "voley": "Voleibol",
           "futbol de sala": "Futbol sala"}
FACILITY_FIELDS = "ref_ins,instal_laci,municipi,latitud,longitud,titularitat,url_ceec"
BROWSE = re.compile(r"\b(?:installacions esportives|equipaments esportius|instalaciones deportivas|sports facilities)\b")
LOCATOR = re.compile(r"\b(?:on|donde|where)\b.{0,45}\b(?:jugar|practicar|play|swim|nedar|nadar|fer esport)\b"
                     r"|\b(?:installacions esportives|equipaments esportius|instalaciones deportivas|sports facilities)\b")


def rows(source, **params):
    url, _, data = _download(source, params=params)
    records = json.loads(data)
    if not isinstance(records, list):
        raise ValueError("Format inesperat del cens.")
    return url, records


def named_options(text, options):
    phrase = " " + " ".join(words(text)) + " "
    found = [(key, values) for key, values in options.items() if f" {key} " in phrase]
    # Ignore embedded names, e.g. "Futbol" inside "Futbol sala", but retain separate choices.
    return sorted({v for key, values in found for v in values
                   if not any(key != other and f" {key} " in f" {other} " for other, _ in found)})


def activity_names(labels):
    names = {}
    for label in labels:
        names.setdefault(" ".join(words(label)), set()).add(label)
    for alias, label in ALIASES.items():
        if label in labels:
            names.setdefault(alias, set()).add(label)
    return names


@lru_cache(maxsize=1)
def published_names():
    path = Path(__file__).resolve().parents[1] / "data/sports-activities.json"
    return activity_names(set(json.loads(path.read_text())["activitats"]))


def sport_location_request(question):
    text = fold(question)
    if BROWSE.search(text):
        return True
    if not (LOCATOR.search(text) or re.search(r"\b(?:camp|pista|pavello|cancha|piscina)s?\b", text)):
        return False
    return bool(named_options(question, published_names()))


def facilities(q, offset, limit):
    places = named_options(q, _municipalities())
    result = {"font": SPORTS, "fonts_dades": [], "installacions": [], "seguent": None}
    if len(places) != 1:
        return {**result, "estat": "cal_municipi", "opcions": [name for name, _ in places]}
    town, code = places[0]
    result["municipi"] = town
    source, activities = rows(SPACES, **{"$select": "distinct activitat_principal",
                                         "$where": "activitat_principal is not null", "$limit": 5000})
    labels = {r["activitat_principal"] for r in activities}
    selected = named_options(q, activity_names(labels))
    result["fonts_dades"].append(source)
    if not selected and BROWSE.search(fold(q)):
        source, records = rows(FACILITIES, ine=code, **{"$select": FACILITY_FIELDS, "$order": "ref_ins",
                               "$limit": limit + 1, "$offset": offset})
        return {**result, "estat": "installacions_censades" if records else "sense_resultats",
                "fonts_dades": [source], "installacions": records[:limit],
                "seguent": offset + limit if len(records) > limit else None}
    if len(selected) != 1:
        return {**result, "estat": "cal_activitat", "opcions": selected or sorted(labels)}
    activity = result["activitat"] = selected[0]
    source, refs = rows(SPACES, ine=code, activitat_principal=activity,
                        **{"$select": "distinct ref_ins", "$where": "ref_ins is not null", "$order": "ref_ins",
                           "$offset": offset, "$limit": limit + 1})
    result["fonts_dades"].append(source)
    if not refs:
        return {**result, "estat": "sense_resultats"}
    ids = [r["ref_ins"] for r in refs[:limit]]
    if not all(re.fullmatch(r"[0-9]+", identifier) for identifier in ids):
        raise ValueError("Referència d'instal·lació inesperada.")
    values = ",".join("'" + identifier + "'" for identifier in ids)
    source, records = rows(FACILITIES, ine=code, **{"$where": f"ref_ins in ({values})",
                           "$select": FACILITY_FIELDS,
                           "$order": "ref_ins", "$limit": limit})
    result["fonts_dades"].append(source)
    linked = {r["ref_ins"] for r in records}
    return {**result, "estat": "installacions_censades" if records else "sense_fitxa",
            "referencies_sense_fitxa": [identifier for identifier in ids if identifier not in linked],
            "installacions": records, "seguent": offset + limit if len(refs) > limit else None}
