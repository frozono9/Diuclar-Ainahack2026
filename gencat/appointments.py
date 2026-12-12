"""Match booking requests to channels named in the Generalitat's appointment guides."""
import json
import re
from functools import lru_cache
from pathlib import Path

from .text import fold, terms

ROOT = Path(__file__).resolve().parents[1]
GUIDE = "https://web.gencat.cat/ca/ciutadania/atenem/demana-cita-oficina-atencio-ciutadana"
GENERIC = set(terms("demana demanar demano pide pedir cita prèvia previa oficina oficines hora hores "
                    "servei serveis servicio servicios títol título família familia reconeixement reconocimiento "
                    "modificació modificación revisió revisión grau grado inscripció inscripción situació situación"))
INTENT = re.compile(r"\b(?:cit[ae]s?|appointment)\b|\b(?:deman\w*|reserv\w*|pedir|pido|agafar)\s+(?:una?\s+)?hora\b")
CHANGE = re.compile(r"\b(?:anul\w*|cancel\w*|canvi\w*|cambi\w*|reprogram\w*|modific\w*)\s+"
                    r"(?:(?:la|mi|meva|teva|una|meu|el|dia|de|d|l|hora|fecha|me)\W+){0,5}(?:cita|hora)\b")


@lru_cache(maxsize=1)
def inventory():
    try:
        return json.loads((ROOT / "data/appointment-services.json").read_text())
    except FileNotFoundError:
        return {"serveis": []}


def published_actions(url):
    return next((entry.get("accions", []) for entry in inventory().get("cites_atc", [])
                 if entry["url"] == url), [])


def matches(q):
    text = fold(q)
    if not INTENT.search(text):
        return []
    if re.search(r"\b(aeat|agencia (?:estatal de administracion tributaria|tributaria estatal))\b", text):
        url = "https://sede.agenciatributaria.gob.es/Sede/procedimientos/GC29.shtml"
        return [{"tipus": "altra_administracio", "titol": "Asistencia y Cita · AEAT", "url": url,
                 "font": url, "extracte": "Servicio de citas de la Agencia Estatal de Administración Tributaria."}]
    if re.search(r"\bsepe\b", text) and not re.search(r"\bsoc\b", text):
        url = "https://sepe.es/HomeSepe/mas-informacion-contacto/contacta-redireccion.html"
        return [{"tipus": "altra_administracio", "titol": "Cita previa · SEPE", "url": url,
                 "font": url, "extracte": "Servicio de cita previa de las oficinas de prestaciones del SEPE."}]
    if CHANGE.search(text) and re.search(r"\b(?:oac|atencio ciutadana|atencion ciudadana)\b", text):
        return [{"tipus": "servei", "titol": "Modificar o anul·lar una cita d’atenció ciutadana",
                 "url": "https://ovt.gencat.cat/carpetaciutadana360#/consulta", "font": GUIDE,
                 "extracte": "Obre la consulta de la cita amb el codi de confirmació i el document d’identificació."}]
    language = "es" if re.search(r"\b(?:quiero|necesito|pedir|pido|pide|para|medico|cancelar|cambiar)\b", text) else "ca"
    tokens = set(terms(q)) - GENERIC
    if re.search(r"\bsóc\b", q, re.I) and not re.search(r"\bsoc\b", q, re.I):
        tokens.discard("soc")
    if re.search(r"\batc\b", text):
        tokens.update(terms("Agència Tributària"))
    if re.search(r"\brgc\b", text):
        tokens.update(terms("Renda garantida de ciutadania"))
    if re.search(r"\b(?:metgessa|doctora|cap de salut|centro de salud)\b", text) or re.search(r"\bCAP\b", q):
        tokens.update(terms("metge"))
    is_atc = bool(re.search(r"\b(?:atc|agencia tributaria)\b", text))
    if is_atc:
        ignored = GENERIC | set(terms("ATC agència tributària model modelo tràmit tràmits trámite trámites"))
        fiscal_terms = tokens - ignored
        if CHANGE.search(text) and re.search(r"\b(?:cancel|anul)", text):
            fiscal_terms.update(terms("anul·lar anular"))
        candidates = []
        for option in inventory().get("cites_atc", []):
            label = set(terms(option["titol"])) - ignored
            overlap = fiscal_terms & label
            if overlap:
                candidates.append(((len(overlap), len(overlap) / len(label), option["llengua"] == language), option))
        if candidates:
            best = max(rank for rank, _ in candidates)
            return [{"tipus": "servei", "titol": e["titol"], "font": e["font"], "url": e["url"],
                     "extracte": "Canal de cita de l’Agència Tributària de Catalunya."}
                    for rank, e in candidates if rank == best]
    ranked = []
    for entry in inventory()["serveis"]:
        label = set(terms(entry["titol"])) - GENERIC
        overlap = tokens & label
        if not overlap:
            continue
        # A single common topic word can occur in multiple unrelated procedures.
        if overlap <= set(terms("estranger extranjero permís permiso registre registro ciutadania ciudadania")):
            continue
        rank = (len(overlap), len(overlap) / len(label), entry["llengua"] == language)
        ranked.append((rank, entry))
    if not ranked:
        return []
    best = max(rank for rank, _ in ranked)
    results = {}
    for rank, entry in ranked:
        if rank == best:
            results.setdefault(entry["url"], {"tipus": "servei", "titol": entry["titol"], "url": entry["url"],
                                              "font": entry["font"], "extracte": ("Consulta la disponibilidad y confirma la cita en el servicio oficial."
                                                           if entry["llengua"] == "es" else
                                                           "Consulta la disponibilitat i confirma la cita al servei oficial.")})
    if CHANGE.search(text):
        for item in results.values():
            if "idTemaN2=" in item["url"]:
                item.update(url="https://ovt.gencat.cat/carpetaciutadana360#/consulta",
                            titol="Consulta de la cita · " + item["titol"],
                            extracte="Per canviar una cita OAC existent, obre la consulta amb el codi de confirmació.")
            else:
                item["extracte"] = "Obre el servei responsable per consultar les opcions de la teva reserva."
    return list(results.values())
