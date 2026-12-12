"""The town hall's own link for a municipal procedure (padró…), to send by message when the citizen asks for it.

Grounded in open data: the ajuntament from the Municat register (local_gov.lookup, dataset 6nei-4b44) and the
procedure from its AOC seu-e.cat catalogue (local_gov.find_municipal_procedure). Nothing here is the model's.
"""
import re

from gencat.text import fold

# «Em pots passar el link de l'ajuntament?», «necessito l'enllaç de l'Ajuntament de Sant Just»
LINK = re.compile(r"\b(?:link|enllac|enlace|web|pagina|missatge|sms|mensaje)\b")
TOWN_HALL = re.compile(r"\b(?:ajuntament|ayuntamiento|consistori)\b")
# A place name after «de», «a», «d'»… (capitalised as Whisper writes it): «de Sant Just», «a l'Hospitalet».
PLACE = re.compile(r"(?:\b(?:de|del|a|al|en)\s+|\bd['’]|\bl['’])(?!(?:Ajuntament|Ayuntamiento|Generalitat|Gencat)\b)((?:[A-ZÀ-Ý][\w·'’-]+)(?:\s+(?:de\s+|del\s+|d['’]|i\s+)?"
                   r"[A-ZÀ-Ý][\w·'’-]+){0,3})")
NOT_PLACES = {"gencat", "generalitat", "catalunya", "ajuntament", "ayuntamiento", "estat", "espanya"}


def asks_link(text):
    """A request for the town hall's link: a link or message word and the town hall, in this very turn."""
    said = fold(text or "").replace("’", "'")
    return bool(LINK.search(said) and TOWN_HALL.search(said))


def town(texts):
    """The ajuntament named in the citizen's words, newest first: the register's full name or an unambiguous
    shorter one («Sant Just» → Sant Just Desvern)."""
    from gencat.engine import _find_local_authority
    from gencat.local_gov import lookup

    for text in texts:
        if row := _find_local_authority(text or ""):
            return row
        for match in PLACE.finditer(text or ""):
            name = match.group(1)
            while name:
                if fold(name) not in NOT_PLACES:
                    found = lookup(name, tipus="ajuntament")
                    if found["total"] == 1:
                        return found["ens"][0]
                name = name.rsplit(" ", 1)[0] if " " in name else ""  # «Sant Just Ajuntament» → «Sant Just»
    return None


def resolve(texts):
    """{ajuntament, tramit, url, exact} for the newest turn that names a procedure of the town hall's seu-e.cat
    catalogue, else its catalogue or website; None if no town is named."""
    from gencat.local_gov import find_municipal_procedure

    auth = town(texts)
    if auth is None:
        return None
    fallback = None
    for text in texts:
        proc = find_municipal_procedure(auth, text or "")
        if proc and proc["exact"]:
            return {"ajuntament": auth, "tramit": proc["titol"], "url": proc["url"], "exact": True}
        fallback = fallback or proc
    url = (fallback or {}).get("url") or auth.get("web") or auth.get("municat")
    return url and {"ajuntament": auth, "tramit": None, "url": url, "exact": False}


def message(found):
    """The SMS: the town hall's contact details from the register, then the procedure's page last (the phone's
    «Obre l'enllaç» opens the last link: web/telefon.html)."""
    auth = found["ajuntament"]
    name = auth.get("nom_complert") or auth.get("municipi")
    lines = [f"{found['tramit']} · {name}" if found["tramit"] else name]
    contact = " · ".join(x for x in (auth.get("adre_a"), auth.get("telefon")) if x)
    if contact:
        lines.append(contact)
    if auth.get("horari"):
        lines.append(auth["horari"])
    if auth.get("web") and auth["web"] != found["url"]:
        lines.append(f"Web: {auth['web']}")
    lines.append(f"Tràmit: {found['url']}")
    return "\n".join(lines)


def question(found, idioma):
    name = found["ajuntament"].get("nom_complert") or found["ajuntament"].get("municipi")
    if idioma == "es":
        what = f"el enlace del trámite «{found['tramit']}» del {name}" if found["tramit"] else f"el enlace del {name}"
        return f"¿Quieres que te envíe por mensaje {what}?"
    what = f"l'enllaç del tràmit «{found['tramit']}» de l'{name}" if found["tramit"] else f"l'enllaç de l'{name}"
    return f"Vols que t'enviï per missatge {what}?"
