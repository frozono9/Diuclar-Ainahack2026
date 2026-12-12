"""Keypad (DTMF) for what the ASR cannot carry: the DNI/NIE, the phone, the postal code and the IBAN.

Layer C (job 49474034): through the phone line the DNI reached the agent intact 11 times out of 106 and the postal
code 18 of 30, and the forms stalled in correction loops. The keypad loses nothing. Deterministic, not the LLM:

- After each agent turn, `offer()` looks at what the agent just asked. The first time it asks for (or lists) the
  DNI/NIE, the postal code or the IBAN, the call adds one line inviting the citizen to type them, ending each with
  the hash key. The keypad stays open for the rest of the call.
- The keys typed are turned into the citizen's turn by `compose()`. The DNI letter is not typed: it is the mod-23
  check of the number, so the 8 digits are enough. A NIE starts with `*` and 0, 1 or 2 for X, Y or Z.

  >>> compose("dni", "12345678")
  'El meu DNI és 12345678Z (ho he teclejat).'
"""
import re
import unicodedata

CHECK = "TRWAGMYFPDXBNJZSQVHLCKE"
FIELDS = {
    "dni": r"\b(dni|nie|document d.identitat|document nacional)\b",
    "cp": r"\bcodi postal\b",
    "iban": r"\b(iban|compte bancari|numero de compte)\b",
    "tel": r"\btelefon\b|(?<!idcat )\bmobil\b",  # not "l'idCAT Mòbil" (Nico's test call, 27/11)
}
ASKING = r"\?|\b(necessit\w*|digue\w*|diga\w*|em pots dir|em podeu dir|pots dir|indica\w*|quin es|quina es|demano)\b"
OFFER_ONCE = ("Quan et demani el DNI, el telèfon, el codi postal o l'IBAN, els pots teclejar al teclat i acabar amb "
              "el coixinet. El DNI, sense la lletra; si és un NIE, comença amb l'asterisc i el zero per a la X, l'u per "
              "a la Y o el dos per a la Z.")
OFFER = {
    "dni": ("Pots teclejar el número del DNI al teclat del telèfon, sense la lletra, i acabar amb el coixinet. "
            "Si és un NIE, comença amb l'asterisc i el zero per a la X, l'u per a la Y o el dos per a la Z."),
    "cp": "Pots teclejar el codi postal al teclat del telèfon i acabar amb el coixinet.",
    "iban": "Pots teclejar les vint-i-dues xifres de l'IBAN al teclat, sense les lletres E S, i acabar amb el coixinet.",
}


def _fold(text):
    return unicodedata.normalize("NFKD", (text or "").lower()).encode("ascii", "ignore").decode()


def offer(agent_text):
    """(field, line to say) the first time the agent asks for, or lists as needed, a keypad field; else None.

    Called after every agent turn; the caller says the line once per call and keeps the keypad open from then on.
    Dev layer C (job 49477795): the agent lists all the form's fields at once ("necessito: nom, DNI, ..., IBAN")
    and the citizen gives the DNI straight away, so waiting for a single-field request missed almost every form.
    A summary to confirm is not a request.
    """
    t = _fold(agent_text)
    if not t or re.search(r"\bconfirm|\bson correct|\bes correct", t):
        return None
    if re.search(r"\bno (et |te |le )?(necessit\w*|cal|caldra|fa falta|hace falta)\b", t):  # «No, no necessito el teu DNI»
        return None
    if not re.search(ASKING + r"|\b(dades|em caldra|caldra|comencem)\b", t):
        return None
    for field, pattern in FIELDS.items():
        if re.search(pattern, t):
            return field, OFFER_ONCE
    return None


def dni_letter(number8):
    return CHECK[int(number8) % 23]


def compose(field, keys):
    """The citizen's turn for the keys typed (without the final #), or None if they do not fit the field."""
    keys = (keys or "").strip().rstrip("#")
    if field == "dni":
        if re.fullmatch(r"\*[012]\d{7}", keys):  # NIE: X/Y/Z count as 0/1/2 for the check letter
            prefix, body = "XYZ"[int(keys[1])], keys[2:]
            return f"El meu NIE és {prefix}{body}{dni_letter(keys[1] + body)} (ho he teclejat)."
        if re.fullmatch(r"\d{8}", keys):
            return f"El meu DNI és {keys}{dni_letter(keys)} (ho he teclejat)."
        return None
    if field == "cp" and re.fullmatch(r"\d{5}", keys):
        return f"El meu codi postal és {keys} (ho he teclejat)."
    if field == "iban" and re.fullmatch(r"\d{22}", keys):
        return f"El meu IBAN és ES{keys} (ho he teclejat)."
    if field == "tel" and re.fullmatch(r"[6789]\d{8}", keys):
        return f"El meu telèfon és {keys} (ho he teclejat)."
    return None


def guess_field(keys):
    """Keys typed without an offer: the field by length (8 or *+8: DNI/NIE, 5: postal code, 22: IBAN)."""
    k = (keys or "").rstrip("#")
    return {8: "dni", 9: "dni" if k.startswith("*") else "tel", 5: "cp", 22: "iban"}.get(len(k))


def typed_in(citizen_text):
    """Every keypad value a citizen would type in this turn, once the keypad was offered: [(field, keys)], rest."""
    out, rest = [], citizen_text or ""
    for field in FIELDS:
        found = keys_for(field, rest)
        if found:
            out.append((field, found[0]))
            rest = found[1]
    return out, rest


def keys_for(field, citizen_text):
    """What a citizen who follows the instruction would type, from what they say (for the layer C harness).

    Returns (keys, the text with that value removed) or None if the turn does not contain the field.
    """
    t = citizen_text or ""
    if field == "dni":
        m = re.search(r"\b([XYZ])[\s-]?(\d{7})[\s-]?[A-Z]\b|\b(\d{8})[\s-]?[A-Z]\b", t, re.I)
        if not m:
            # "229 692 69C", or the 8 digits alone: with a keypad the letter is not typed anyway (dev-g-06)
            for m2 in re.finditer(r"\b(\d{2,3}[\s.]?\d{3}[\s.]?\d{2,3})(?:[\s-]?[A-Z]\b|\b)", t):
                digits = re.sub(r"\D", "", m2.group(1))
                if len(digits) == 8:
                    return digits + "#", (t[:m2.start()] + t[m2.end():]).strip()
            return None
        keys = f"*{'XYZ'.index(m.group(1).upper())}{m.group(2)}" if m.group(1) else m.group(3)
        return keys + "#", (t[:m.start()] + t[m.end():]).strip()
    if field == "iban":
        m = re.search(r"\bES\s?((?:\d\s?){22})", t, re.I)
        if not m:
            return None
        return re.sub(r"\s", "", m.group(1)) + "#", (t[:m.start()] + t[m.end():]).strip()
    if field == "tel":
        m = re.search(r"(?<!\d)(?:\+34\s?)?([6789]\d{2}(?:[\s.]?\d{2,3}){3}|[6789]\d{8})(?!\d)", t)
        digits = re.sub(r"\D", "", m.group(1)) if m else ""
        if len(digits) != 9:
            return None
        return digits + "#", (t[:m.start()] + t[m.end():]).strip()
    if field == "cp":
        m = re.search(r"\b(0[1-9]|[1-4]\d|5[0-2])\d{3}\b", t)
        if not m:
            return None
        return m.group(0) + "#", (t[:m.start()] + t[m.end():]).strip()
    return None
