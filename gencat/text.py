"""Text helpers: accent folding, tokenising and repairing the catalogue's flattened text."""
import re
import unicodedata
from decimal import Decimal

STOPWORDS = set("""
a al als amb an ante als de del dels el els en entre era es és fa fer i la les li lo los
m me meu meva meus meves ma mes més mi mon no o on per pel pels perquè que què qui quin
quina quins quines s se seu seva si sí sobre son sóc sou som són també te teu teva tinc
tens té tenim teniu tenen tu un una uns unes va vaig vam vas vull vols vol volem jo nosaltres
vosaltres ells elles ell ella aquest aquesta aquests aquestes això allò ho hi ja encara com
quan molt poc fins des d l n s t m ha he han has hem heu pot puc pots podem cal
el la los las de del y en que un una por para con se lo como mi me es al
""".split())

_PROTECT = {"idCAT": "idcat§", "esocial": "esocial§"}


def fold(text):
    """Lowercase and strip accents (keeps l·l as ll)."""
    text = unicodedata.normalize("NFKD", text.lower().replace("·", ""))
    return "".join(c for c in text if not unicodedata.combining(c))


def decimal_value(text):
    """Parse a numeric token with comma or dot as decimal mark."""
    value = text.replace("−", "-")
    if "," in value and "." in value:
        decimal_mark = "," if value.rfind(",") > value.rfind(".") else "."
        value = value.replace("." if decimal_mark == "," else ",", "")
    elif value.count(".") > 1 or value.count(",") > 1:
        value = value.replace(".", "").replace(",", "")
    return Decimal(value.replace(",", "."))


def words(text):
    return re.findall(r"[a-z0-9]+", fold(text))


def stem(word):
    """Very light Catalan/Spanish suffix stripping, enough for BM25 recall."""
    for suffix in ("acions", "acio", "cions", "cio", "ments", "ment", "itats", "itat",
                   "ades", "ada", "ats", "at", "ions", "ion", "es", "s"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def terms(text):
    return [stem(w) for w in words(text) if w not in STOPWORDS and len(w) > 1]


def repair(text):
    """The open-data export glues list items together («sol·licitantDNI», «situacions:Tenir»)."""
    if not text:
        return ""
    for word, token in _PROTECT.items():
        text = text.replace(word, token)
    text = re.sub(r"(?<=[a-zà-ÿ0-9\)\.;:?!])(?=[A-ZÀ-Ý¿])", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    for word, token in _PROTECT.items():
        text = text.replace(token, word)
    return text


def clip(text, limit):
    text = text or ""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("; "))
    return (cut[: end + 1] if end > limit * 0.5 else cut.rsplit(" ", 1)[0] + "…").strip()
