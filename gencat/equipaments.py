"""Locate publicly listed services in the Generalitat's municipal facilities directory."""
import re

from .text import fold

DIRECTORY = "https://analisi.transparenciacatalunya.cat/d/8gmd-gz7i"
CATEGORIES = (
    (r"bibliote(?:ca|ques|cas)|librar(?:y|ies)", "Biblioteques"),
    (r"deixalleri(?:a|es)|puntos? limpi[oa]s?|recycling cent(?:re|er)s?", "Deixalleries"),
    (r"ajuntaments?|ayuntamientos?|town hall", "Ajuntaments"),
    (r"museus?|museos?|museums?", "Museus"),
    (r"comissari(?:a|es)|comisarias?|mossos", "Mossos"),
    (r"centres? civics?|centros? civicos?", "centres cívics"),
    (r"punts? tic", "Punt TIC"),
    (r"centres? d.atencio primaria|centros? de salud|cap", "(CAP)"),
)
LOCATION = re.compile(r"\b(?:on|donde|where|adre[çc]a|direccion|address|telefon|telefono|contacte|"
                      r"horari|horarios?|obert|abierto|opening hours|opening times|ubicacio|localitz\w*|buscar?|trobar|llista|listado)\b")


def category(question):
    text = fold(question)
    for pattern, term in CATEGORIES:
        if re.search(r"\b(?:" + pattern + r")\b", text):
            if term == "(CAP)" and re.search(r"\bcap\b", text) and not re.search(r"\bCAP\b", question):
                continue
            return term
    return None


def street_address(record):
    street = (record.get("via") or "").strip(" -")
    number = (record.get("num") or "").strip(" -")
    if street and number and not re.search(r"(?<!\w)" + re.escape(number) + r"(?!\w)", street):
        street += ", " + number
    return street


def location_line(record):
    return " · ".join(filter(None, [record["nom"], street_address(record) or "Adreça sense publicar",
                                    record.get("poblacio"), record.get("telefon1")]))
