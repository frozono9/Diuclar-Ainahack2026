"""Text the TTS can say: what the agent writes, as a person would read it aloud on the phone (Catalan or Spanish).

Matxa (and most TTS) need numbers in words and no markup. The order matters: identifiers that look like numbers
(DNI/NIE, phone, postal code, IBAN, registration numbers) are rewritten before plain numbers.

  >>> dir_en_veu("Truqui al 012 o al 612 34 56 78.", "ca")
  'Truqui al zero u dos o al sis u dos, tres quatre, cinc sis, set vuit.'
"""
import re

from num2words import num2words

DIGITS = {"ca": ["zero", "u", "dos", "tres", "quatre", "cinc", "sis", "set", "vuit", "nou"],
          "es": ["cero", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve"]}
LETTERS = {"ca": {"A": "a", "B": "be", "C": "ce", "D": "de", "E": "e", "F": "efa", "G": "ge", "H": "hac", "I": "i",
                  "J": "jota", "K": "ca", "L": "ela", "M": "ema", "N": "ena", "O": "o", "P": "pe", "Q": "cu",
                  "R": "erra", "S": "essa", "T": "te", "U": "u", "V": "ve", "W": "ve doble", "X": "ics",
                  "Y": "i grega", "Z": "zeta"},
           "es": {"A": "a", "B": "be", "C": "ce", "D": "de", "E": "e", "F": "efe", "G": "ge", "H": "hache", "I": "i",
                  "J": "jota", "K": "ka", "L": "ele", "M": "eme", "N": "ene", "O": "o", "P": "pe", "Q": "cu",
                  "R": "erre", "S": "ese", "T": "te", "U": "u", "V": "uve", "W": "uve doble", "X": "equis",
                  "Y": "i griega", "Z": "zeta"}}
MONTHS = {"ca": ["gener", "febrer", "març", "abril", "maig", "juny", "juliol", "agost", "setembre", "octubre",
                 "novembre", "desembre"],
          "es": ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
                 "noviembre", "diciembre"]}
WEEKDAYS = {"ca": ["dilluns", "dimarts", "dimecres", "dijous", "divendres", "dissabte", "diumenge"],
            "es": ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]}
WORDS = {"ca": {"euro": "euros", "cent": "cèntims", "and": "amb", "pct": "per cent", "hours": "hores", "of": "de"},
         "es": {"euro": "euros", "cent": "céntimos", "and": "con", "pct": "por ciento", "hours": "horas", "of": "de"}}
ABBREV = {"ca": {r"\bDNI\b": "de ena i", r"\bnúm\.": "número", r"\bc/": "carrer ", r"\bpl\.": "plaça", r"\bav\.": "avinguda", r"\betc\.": "etcètera",
                 r"\bSr\.": "senyor", r"\bSra\.": "senyora"},
          "es": {r"\bDNI\b": "de ene i", r"\bnúm\.": "número", r"\bc/": "calle ", r"\bpl\.": "plaza", r"\bav\.": "avenida", r"\betc\.": "etcétera",
                 r"\bSr\.": "señor", r"\bSra\.": "señora"}}


# acronyms as people say them; voices spell or mangle them otherwise ("IBAN" came out "Ivan" in every voice, 28/11)
ACRONYMS = {"ca": {"idCAT": "id cat", "NIE": "ena i e", "IBAN": "i ban", "SMS": "essa ema essa", "OAC": "o a ce",
                   "SOC": "soc", "RGC": "erra ge ce"},
            "es": {"idCAT": "id cat", "NIE": "nie", "IBAN": "i ban", "SMS": "ese eme ese", "OAC": "o a ce",
                   "SOC": "soc", "RGC": "erre ge ce"}}


def _lang(idioma):
    return "es" if idioma == "es" else "ca"


def num(n, idioma):
    # beyond 15 digits nobody reads a number as a quantity (and num2words raises above 10^27): digit by digit
    if len(str(int(n))) > 15:
        return digits(str(int(n)), idioma)
    return num2words(int(n), lang=_lang(idioma))


def digits(s, idioma):
    return " ".join(DIGITS[_lang(idioma)][int(c)] for c in s if c.isdigit())


def spell(s, idioma):
    """Digits one by one and letters by name: identifiers (DNI, NIE, codes)."""
    out = []
    for c in s:
        if c.isdigit():
            out.append(DIGITS[_lang(idioma)][int(c)])
        elif c.upper() in LETTERS[_lang(idioma)]:
            out.append(LETTERS[_lang(idioma)][c.upper()])
    return " ".join(out)


def _phone(m, idioma):
    p = re.sub(r"\D", "", m.group(0))
    groups = [p[:3], p[3:5], p[5:7], p[7:9]] if len(p) == 9 else [p[i:i + 3] for i in range(0, len(p), 3)]
    return ", ".join(digits(g, idioma) for g in groups)


def _euros(m, idioma):
    w = WORDS[_lang(idioma)]
    whole = re.sub(r"[.\s]", "", m.group(1))
    cents = (m.group(2) or "").ljust(2, "0")[:2]
    text = f"{num(whole, idioma)} {w['euro']}"
    if cents and int(cents):
        text += f" {w['and']} {num(cents, idioma)} {w['cent']}"
    return text


def _date(m, idioma):
    import datetime as dt
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        wd = WEEKDAYS[_lang(idioma)][dt.date(y, mo, d).weekday()]
    except ValueError:
        return m.group(0)
    month = MONTHS[_lang(idioma)][mo - 1]
    of = ("d'" if month[0] in "aeiou" else "de ") if _lang(idioma) == "ca" else "de "
    return f"{wd}, {num(d, idioma)} {of}{month}"


def _time(m, idioma):
    art, h, mi = m.group(1), int(m.group(2)), int(m.group(3))
    ca = _lang(idioma) == "ca"
    art = art or ("les" if ca else "las")  # keep the article if the agent wrote it ("a les 9:40")
    return f"{art} {num(h, idioma)}" + (f" {'i' if ca else 'y'} {num(mi, idioma)}" if mi else "")


def _percentage(m, idioma):
    whole, fraction, unit = m.groups()
    value = num(whole, idioma)
    if fraction:
        decimal = digits(fraction, idioma) if fraction.startswith("0") else num(fraction, idioma)
        value += f" coma {decimal}"
    return f"{value} {WORDS[idioma]['pct'] if unit == '%' else unit}"


def _site(host):
    """A markdown link said as its site: on the phone «aquest enllaç» points nowhere (live call 29/11)."""
    host = host.lower()
    return "gencat.cat" if host == "gencat.cat" or host.endswith(".gencat.cat") else host


def dir_en_veu(text, idioma="ca"):
    """Rewrite one sentence for the TTS. Deterministic and fast (< 1 ms per sentence)."""
    lang = _lang(idioma)
    t = text or ""
    t = re.sub(r"\[[^\]]*\]\((?:https?://)?(?:www\.)?([^/)\s]+)[^)]*\)", lambda m: _site(m.group(1)), t)  # «a [aquest enllaç](…)»
    t = re.sub(r"https?://\S+|www\.\S+", "", t)  # never read URLs; the agent says "al web gencat.cat" instead
    t = re.sub(r"\bgencat\.cat\b", "gencat punt cat", t)
    t = re.sub(r"[*_#`>]+", "", t)  # markdown
    t = re.sub(r"\s*\((?:[A-ZÀ-Ú][A-ZÀ-Ú0-9·.\- ]{1,20})\)", "", t)  # "(MANUALS)", "(RGC)": acronyms are not said
    t = re.sub(r"(?m)^\s*(?:[-•]|\d+[.)])\s+", "", t)
    for pat, rep in ABBREV[lang].items():
        t = re.sub(pat, rep, t)
    # identifiers first, before any number is turned into words
    t = re.sub(r"\b[A-Z]{2,4}-\d{4}-\d{6}\b", lambda m: spell(m.group(0), lang), t)  # registration numbers
    for word, said in ACRONYMS[lang].items():
        t = re.sub(rf"\b{word}\b", said, t)
    t = re.sub(r"\bES\d{2}(?:\s?\d{4}){5}\b", lambda m: spell(m.group(0), lang), t)  # IBAN
    t = re.sub(r"\b[XYZ]\s?\d{7}\s?[A-Z]\b|\b\d{8}\s?-?\s?[A-Z]\b", lambda m: spell(re.sub(r"[\s-]", "", m.group(0)), lang), t)
    t = re.sub(r"\b0\d{4}\b", lambda m: digits(m.group(0), lang), t)  # 08911: a postal code, never "vuit mil…"
    t = re.sub(r"\b0\d{2}\b|\b112\b(?![.,]\d|\s?(?:€|EUR\b|euros?\b|%))", lambda m: digits(m.group(0), lang), t)  # 012, 016, 024 and 112, digit by digit
    t = re.sub(r"\b[89]00\s\d{3}\s\d{3}\b", lambda m: ", ".join(digits(g, lang) for g in m.group(0).split()), t)  # 900 900 120
    t = re.sub(r"\b(?:\+34\s?)?[6789]\d{2}(?:[\s.]?\d{2}){3}\b|\b(?:\+34\s?)?[6789]\d{8}\b", lambda m: _phone(m, lang), t)
    t = re.sub(r"\b(?:0[1-9]|[1-4]\d|5[0-2])\d{3}\b(?=[^\d€%]|$)", lambda m: digits(m.group(0), lang) if re.search(
        r"(codi postal|código postal|CP)[\s:]*$", t[:m.start()], re.I) else m.group(0), t)
    t = re.sub(r"\b(\d{4})-(\d{2})-(\d{2})\b", lambda m: _date(m, lang), t)
    t = re.sub(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b",
               lambda m: _date(re.match(r"(\d+)-(\d+)-(\d+)", f"{m.group(3)}-{m.group(2)}-{m.group(1)}"), lang), t)
    t = re.sub(r"\b(?:(les|las)\s+)?(\d{1,2}):(\d{2})\b", lambda m: _time(m, lang), t)
    t = re.sub(r"(\d[\d.\s]*\d|\d)(?:,(\d{1,2}))?\s?(?:€|EUR\b|euros?\b)", lambda m: _euros(m, lang), t)
    t = re.sub(r"\b(\d+)(?:[,.](\d+))?\s*(%|(?:per cent|por ciento|punts? percentuals?|puntos? porcentuales?)\b)",
               lambda m: _percentage(m, lang), t)
    t = re.sub(r"\b\d{1,3}(?:\.\d{3})+\b", lambda m: num(m.group(0).replace(".", ""), lang), t)  # 1.200
    t = re.sub(r"\b\d+\b", lambda m: num(m.group(0), lang), t)
    t = re.sub(r"\s+([,.;:!?])", r"\1", t)
    return re.sub(r"\s+", " ", t).strip()
