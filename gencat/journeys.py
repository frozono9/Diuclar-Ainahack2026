"""Life-event journeys: ordered, multi-administration plans built from sourced steps.

Each journey in data/fets-vitals.json lists the steps a person takes after a life event
(moving house, a birth, starting a business...) across the ajuntament, the Generalitat and the
State. Every step carries its official source and a quoted passage. When the user names a
municipality, municipal steps are filled with that ajuntament's published contact details.
"""
import json
import re
from functools import lru_cache
from pathlib import Path

from .local_gov import lookup as local_lookup
from .text import fold

PATH = Path(__file__).resolve().parents[1] / "data" / "fets-vitals.json"


@lru_cache(maxsize=1)
def catalogue():
    return json.loads(PATH.read_text())


def match(situation):
    text = fold(situation)
    scored = []
    for journey in catalogue()["fets"]:
        hits = sum(1 for p in journey["patrons"] if re.search(p, text))
        if hits:
            scored.append((hits, journey))
    scored.sort(key=lambda pair: -pair[0])
    return [journey for _, journey in scored]


def _authority(name):
    if not name:
        return None
    found = local_lookup(name, "ajuntament", 0, 1)
    if found["ens"]:
        row = found["ens"][0]
        return {k: row[k] for k in ("nom_complert", "adre_a", "codipostal", "telefon", "e_mail", "web", "horari", "municat")
                if k in row}
    return None


def summary(journey):
    return {"id": journey["id"], "titol": journey["titol"]}


def plan(situation=None, journey_id=None, municipi=None, municipi_origen=None):
    journeys = catalogue()["fets"]
    if journey_id:
        chosen = [j for j in journeys if j["id"] == journey_id]
    else:
        chosen = match(situation or "")
    if not chosen:
        return {"estat": "sense_fet_vital", "disponibles": [summary(j) for j in journeys],
                "avís": "Cap pla coincideix amb la situació. Tria un id de la llista o fes servir cercar_gencat."}
    journey = chosen[0]
    places = {"desti": _authority(municipi), "origen": _authority(municipi_origen)}
    steps = []
    for step in journey["passos"]:
        step = dict(step)
        role = step.pop("ajuntament", None)
        if role and places.get(role):
            step["contacte_ajuntament"] = places[role]
        elif role:
            step["falta"] = "municipi" if role == "desti" else "municipi_origen"
        steps.append(step)
    result = {"estat": "pla", "id": journey["id"], "titol": journey["titol"], "resum": journey["resum"],
              "passos": steps, "no_verificat": journey.get("no_verificat", []), "verificat": journey["verificat"],
              "avís": "Cada pas cita la font oficial. Les gestions personals es fan al servei oficial de cada administració."}
    if len(chosen) > 1:
        result["altres_plans"] = [summary(j) for j in chosen[1:]]
    return result
