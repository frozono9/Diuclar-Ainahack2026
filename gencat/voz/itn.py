"""Inverse text normalisation: what the ASR writes, back to what the agent and the forms need.

Whisper 3370h writes numbers as words ("el meu telèfon és el sis tres cinc nou sis…"), and validar_formulari wants
digits. Layer C smoke (job 49473485): without this, a submission looped until max_torns. Rules, not a model:

- A run of single digits said one by one ("cinc set tres set zero") becomes one digit string (57370).
- Composed numbers ("mil nou-cents noranta", "cent vint-i-set", "treinta y cinco") become their value.
- A letter name right after a long digit run is the DNI/NIE letter ("… set cinc zero ics" → 5737050X); "ics" or
  "equis" right before one is the NIE prefix.
- Ambiguous words (ca "u", "un", "una", "set", "nou", "deu"; es "un", "uno", "una") count as numbers only next to
  other number words: "un moment" and "un cotxe nou" stay as they are.

  >>> to_digits("El meu telèfon és el sis tres cinc, nou sis, sis cinc, quatre vuit.")
  'El meu telèfon és el 635966548.'
"""
import re

UNITS = {
    # Catalan
    "zero": 0, "u": 1, "un": 1, "una": 1, "dos": 2, "dues": 2, "tres": 3, "quatre": 4, "cinc": 5, "sis": 6, "set": 7,
    "vuit": 8, "nou": 9, "deu": 10, "onze": 11, "dotze": 12, "tretze": 13, "catorze": 14, "quinze": 15, "setze": 16,
    "disset": 17, "divuit": 18, "dinou": 19, "vint": 20, "trenta": 30, "quaranta": 40, "cinquanta": 50,
    "seixanta": 60, "setanta": 70, "vuitanta": 80, "noranta": 90,
    # Spanish
    "cero": 0, "uno": 1, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10,
    "once": 11, "doce": 12, "trece": 13, "catorce": 14, "quince": 15, "dieciséis": 16, "diecisiete": 17,
    "dieciocho": 18, "diecinueve": 19, "veinte": 20, "veintiuno": 21, "veintiún": 21, "veintidós": 22,
    "veintitrés": 23, "veinticuatro": 24, "veinticinco": 25, "veintiséis": 26, "veintisiete": 27, "veintiocho": 28,
    "veintinueve": 29, "treinta": 30, "cuarenta": 40, "cincuenta": 50, "sesenta": 60, "setenta": 70, "ochenta": 80,
    "noventa": 90,
}
HUNDREDS = {"cent": 100, "cien": 100, "ciento": 100, "dos-cents": 200, "dues-centes": 200, "tres-cents": 300,
            "quatre-cents": 400, "cinc-cents": 500, "sis-cents": 600, "set-cents": 700, "vuit-cents": 800,
            "nou-cents": 900, "doscientos": 200, "doscientas": 200, "trescientos": 300, "cuatrocientos": 400,
            "quinientos": 500, "seiscientos": 600, "setecientos": 700, "ochocientos": 800, "novecientos": 900}
SCALES = {"mil": 1000, "milió": 10 ** 6, "milions": 10 ** 6, "millón": 10 ** 6, "millones": 10 ** 6}
AMBIGUOUS = {"u", "un", "una", "set", "nou", "deu", "uno"}
LETTERS = {"a": "A", "be": "B", "ce": "C", "de": "D", "e": "E", "efa": "F", "efe": "F", "ge": "G", "hac": "H",
           "hache": "H", "i": "I", "jota": "J", "ca": "K", "ka": "K", "ela": "L", "ele": "L", "ema": "M", "eme": "M",
           "ena": "N", "ene": "N", "o": "O", "pe": "P", "cu": "Q", "erra": "R", "erre": "R", "essa": "S", "ese": "S",
           "te": "T", "ve": "V", "uve": "V", "ics": "X", "equis": "X", "zeta": "Z", "ceta": "Z", "i grega": "Y",
           "i griega": "Y"}
NIE_PREFIX = {"ics": "X", "equis": "X", "i grega": "Y", "i griega": "Y", "zeta": "Z", "ceta": "Z"}
NIE_PREFIX.update({c: c.upper() for c in "xyz"})  # the ASR may write the letter itself ("Y-quatre-…")
LETTERS.update({c: c.upper() for c in "abcdefghijklmnopqrstuvwxyz" if c not in LETTERS})
TOKEN = re.compile(r"[\wÀ-ÿ·'-]+|[^\w\s]|\s+", re.U)


def _value(word):
    """Number value of one word, splitting Catalan compounds: vint-i-set, trenta-dos, dos-cents."""
    w = word.lower()
    if w in UNITS:
        return UNITS[w]
    if w in HUNDREDS:
        return HUNDREDS[w]
    m = re.fullmatch(r"(vint)-i-(\w+)|(\w+)-(\w+)", w)
    if m:
        tens, unit = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        if tens in UNITS and unit in UNITS and UNITS[tens] % 10 == 0 and 20 <= UNITS[tens] <= 90 and UNITS[unit] < 10:
            return UNITS[tens] + UNITS[unit]
    return None


def _is_num(word):
    w = word.lower()
    return _value(w) is not None or w in SCALES or w in ("y", "i")  # y/i: "treinta y cinco"; checked in context


def _compose(words):
    """Values of a run of number words.

    Mostly digits said one by one ("sis tres cinc sis sis set tres setze"): one digit string, each word adding its
    digits. Otherwise composed numbers, where "zero" opens a group of single digits ("zero dos" → 02), and three or
    more groups adding up to 9 digits or more are one phone number said in groups ("sis-cents sis, zero dos, …").
    """
    vals = [(_value(w), w.lower()) for w in words]
    singles = sum(1 for v, w in vals if v is not None and v < 10 and w not in HUNDREDS)
    if len(words) >= 2 and singles >= max(2, 0.6 * len(words)) and all(v is not None for v, _ in vals):
        return ["".join(str(v) for v, _ in vals)]
    out, total, cur, last, digits = [], 0, 0, None, None

    def flush():
        nonlocal total, cur, last, digits
        if digits is not None:
            out.append(digits)
        elif total or cur or last is not None:
            out.append(str(total + cur))
        total, cur, last, digits = 0, 0, None, None

    for v, w in vals:
        if w in SCALES:
            if digits is not None:
                flush()
            total += max(cur, 1) * SCALES[w]
            cur, last = 0, SCALES[w]
            continue
        if v is None:
            continue
        if v == 0 and digits is None:
            flush()
            digits = "0"
            continue
        if digits is not None:
            if v < 10:
                digits += str(v)
                continue
            flush()
        mag = 100 if v >= 100 else (10 if v >= 10 else 1)
        if last is not None and cur and (mag >= last or (mag == 1 and last == 1)):
            flush()  # a new number starts: "sis-cents trenta-cinc noranta-sis"
        cur += v
        last = mag
    flush()
    if len(out) >= 3 and sum(len(x) for x in out) >= 9 and all(x.isdigit() for x in out):
        return ["".join(out)]
    return out


def _unhyphen(m):
    """Whisper writes spelled identifiers hyphen-joined ("Y-quatre-tres-tres-u-…-N"): split them back into words."""
    parts = m.group(0).split("-")
    known = sum(1 for x in parts if _value(x) is not None or x.lower() in LETTERS or len(x) == 1)
    return " ".join(parts) if known == len(parts) and len(parts) >= 4 else m.group(0)


def to_digits(text):
    """Rewrite number words as digits. Deterministic, < 1 ms per turn."""
    text = re.sub(r"[\wÀ-ÿ·']+(?:-[\wÀ-ÿ·']+){3,}", _unhyphen, text or "")
    toks = TOKEN.findall(text)
    out, i = [], 0
    while i < len(toks):
        if not _is_num(toks[i]) or toks[i].lower() in ("y", "i"):
            out.append(toks[i])
            i += 1
            continue
        j, words, end = i, [], i
        while j < len(toks):  # a run: number words separated by spaces, commas or a connecting "i"/"y"
            t = toks[j]
            if _is_num(t):
                if t.lower() in ("y", "i"):
                    prev = _value(words[-1]) if words else None
                    nxt = _value(toks[j + 2]) if j + 2 < len(toks) else None
                    if not (prev in (20, 30, 40, 50, 60, 70, 80, 90) and nxt is not None and nxt < 10):
                        break
                if t.lower() not in ("y", "i"):
                    words.append(t)
                end = j + 1
            elif not (t.isspace() or t == ","):
                break
            j += 1
        if len(words) == 1 and words[0].lower() in AMBIGUOUS:
            out.append(toks[i])
            i += 1
            continue
        nums = _compose(words)
        piece = " ".join(nums)
        # NIE prefix: "ics" / "i grega" / "zeta" just before a 7-digit run
        back = [t for t in out[-3:] if not t.isspace()]
        prefix = (len(piece) == 7 and piece.isdigit() and bool(back) and back[-1].lower() in NIE_PREFIX
                  and (len(back[-1]) > 1 or back[-1].isupper()))
        # DNI/NIE letter: a letter name right after 8 digits (DNI) or after prefix + 7 digits (NIE); a phone has 9
        k = end
        while k < len(toks) and toks[k].isspace():
            k += 1
        if piece.isdigit() and len(piece) == (7 if prefix else 8) and k < len(toks):
            two = (toks[k] + " " + toks[k + 2]).lower() if k + 2 < len(toks) else ""
            if two in LETTERS:
                piece, end = piece + LETTERS[two], k + 3
            elif toks[k].lower() in LETTERS and (len(toks[k]) > 1 or toks[k].isupper()):  # "i", "y", "o": and/or
                piece, end = piece + LETTERS[toks[k].lower()], k + 1
        if prefix:
            while out and out[-1].isspace():
                out.pop()
            piece = NIE_PREFIX[out.pop().lower()] + piece
            if out and not out[-1].isspace():
                out.append(" ")
        out.append(piece)
        # keep what followed the run (comma or space before the next word)
        i = end
    return re.sub(r"\s+", " ", "".join(out)).strip()
