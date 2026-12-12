"""Resolve an implicit procedure modality in the voice conversation."""
import json
import re
from dataclasses import dataclass

from eval.bench.scorer import norm
from gencat.voz.dialogue import normalized
from gencat.voz.frases import APPLICATION_CHANNEL, REPAIRS


_ORDINALS = (
    "primer primera primero", "segon segona segundo segunda", "tercer tercera tercero",
    "quart quarta cuarto cuarta", "cinque cinquena quinto quinta",
    "sise sisena sexto sexta", "sete setena septimo septima",
    "vuite vuitena octavo octava", "nove novena noveno", "dese desena decimo decima",
)
_NUMBERS = ("u un una uno", "dos dues", "tres", "quatre cuatro", "cinc cinco", "sis seis", "set siete",
            "vuit ocho", "nou nueve", "deu diez")
_CHOICE = re.compile(r"(?:(?:el|la|l') ?)?(?:(?:opcio|opcion|numero) )?(\w+)(?:[,. ]+(.*))?")
_INTENTS = (
    r"primera (?:vegada|vez)|primer cop|primera (?:sollicitud|solicitud)",
    r"renovar|renovacio|renovacion", r"certificat|certificado", r"reedicio|reedicion", r"duplicat|duplicado",
)
_REQUEST_WORDS = set("necessito necesito vull quiero demanar sollicitar solicitar pedir per por de del el la l "
                     "un una lo em me se ho es fer hacer si us plau sisplau favor".split())


def exact_application(results, text):
    """Only take a shortcut when the caller names one full title, with no other request."""
    phrase = normalized(text)
    title = re.sub(r"^(?:(?:necessito|vull|quiero|necesito) )?(?:demanar|sollicitar|solicitar|pedir) (?:el |la |l )?",
                   "", phrase)
    if title == phrase or len(title.split()) < 2:
        return None
    hits = [row for row in results if row.get("id") and normalized(row.get("titol", "")) == title]
    return hits[0]["id"] if len(hits) == 1 else None


def asks_to_apply(text):
    phrase = normalized(text)
    if re.search(r"\b(?:requisit\w*|document\w*|formulari\w*|tax\w*|tasa\w*|termini\w*|plazo\w*|pasos|passos|"
                 r"papers|papeles|preu|precio|cost\w*|cuesta|pagar|quan|cuando|quant\w*|cuant\w*)\b", phrase):
        return False
    return bool(re.search(r"\b(?:demanar|pedir|sollicitar|solicitar|renovar|tramitar)\b", phrase))


def channel_answer(data, idioma):
    channels = {row.get("canal") for row in data.get("canals") or []}
    if channels == {"internet", "presencial"}:
        return REPAIRS[idioma]["online_or_in_person"]
    if len(channels) == 1:
        return APPLICATION_CHANNEL.get(channels.pop(), {}).get(idioma)
    return None


def asks_channel(text):
    # Scope a follow-up to the active procedure. A new named subject needs its own lookup.
    return bool(re.fullmatch(
        r"(?:(?:i|y|de|per|por|a) )*(?:on|donde)(?: (?:es |se |ho |el |lo |puc |puedo |he de |puc anar a )*"
        r"(?:gestiona\w*|tramita\w*|deman\w*|sollicita\w*|solicita\w*|fer|fa|hace\w*)"
        r"(?: (?:tot aixo|aixo|tot|esto|todo esto|el tramit|el tramite|ho|lo))?)?", normalized(text)))


def _titles(title):
    title = norm(title).strip(" .?!¿¡")
    return {title, re.split(r"\s*\(", title, maxsplit=1)[0]}


@dataclass
class ProcedureChoice:
    public_result: dict
    camps: list | str | None
    send_request: str | None = None
    retries: int = 0
    overview: bool = False

    @classmethod
    def from_result(cls, args, text):
        if args.get("modalitat") is not None:
            return None
        try:
            data = json.loads(text)
        except ValueError:
            return None
        if not isinstance(data, dict) or not data.get("id") or len(data.get("modalitats") or []) < 2:
            return None
        public = {key: data[key] for key in ("id", "titol", "url_fitxa") if key in data}
        public["modalitats"] = [{"n": row["n"], "titol": row["titol"]} for row in data["modalitats"]]
        return cls(public, args.get("camps"))

    def question(self, idioma):
        option, question = ("Opción", "¿Qué opción necesitas? Di el número.") if idioma == "es" else (
            "Opció", "Quina opció necessites? Digues el número.")
        rows = self.public_result["modalitats"]
        titles = [row["titol"].split(" (")[0].rstrip(". ") for row in rows]
        if len(set(titles)) != len(rows):
            titles = [row["titol"].rstrip(". ") for row in rows]
        options = [f"{option} {row['n']}, {title}." for row, title in zip(rows, titles)]
        return " ".join([*options, question])

    def retry(self, idioma):
        self.retries += 1
        if self.retries == 1:
            label = "Opción" if idioma == "es" else "Opció"
            numbers = ", ".join(f"{label} {row['n']}" for row in self.public_result["modalitats"])
            return (f"¿Cuál eliges? {numbers}." if idioma == "es" else f"Quina tries? {numbers}.")
        return ("Puedes decirme qué quieres hacer o cancelar." if idioma == "es" else
                "Em pots dir què vols fer o cancel·lar.")

    def select(self, text, *, explicit_only=False):
        said = norm(text.replace("’", "'")).strip(" .?!¿¡")
        said = re.sub(r"[, ]+(?:si us plau|sisplau|por favor)$", "", said)
        # A repeated selection is still one selection. Never take the first of conflicting numbers.
        phrase = normalized(said)
        if re.search(r"\b(?:no|ni|pero)\b", phrase):
            return None
        if repeated := re.fullmatch(r"(.+?)(?: \1)+", phrase):
            said = phrase = repeated[1]
        match = _CHOICE.fullmatch(said)
        selected = []
        rows = self.public_result["modalitats"]
        for row in rows:
            n, titles = row["n"], _titles(row["titol"])
            numbers = {str(n)}
            if 1 <= n <= len(_ORDINALS):
                numbers.update(_ORDINALS[n - 1].split() + _NUMBERS[n - 1].split())
            if said in titles or (match and match[1] in numbers and
                                  (not match[2] or match[2] in titles | {"opcio", "opcion"})):
                selected.append(n)
        if selected or explicit_only:
            return selected[0] if len(selected) == 1 else None
        # Match an action only when the official titles distinguish it unambiguously.
        actions = [rf"\b(?:{pattern})\b" for pattern in _INTENTS if re.search(rf"\b(?:{pattern})\b", phrase)]
        if len(actions) == 1:
            hits = [row for row in rows if re.search(actions[0], normalized(row["titol"]))]
            if len(hits) == 1:
                # Another named document or a conflicting number is not a paraphrase of this option.
                title = normalized(self.public_result.get("titol", "") + " " + hits[0]["titol"])
                rest = re.sub(actions[0], "", phrase)
                if set(rest.split()) <= _REQUEST_WORDS | set(title.split()):
                    return hits[0]["n"]
        return None

    def args(self, modality, idioma):
        camps = self.camps
        if self.send_request and re.search(r"\b(?:passos|pasos)\b", self.send_request.lower()):
            camps = ["passos"]
        return {"id": self.public_result["id"], "modalitat": modality, "camps": camps, "idioma": idioma}
