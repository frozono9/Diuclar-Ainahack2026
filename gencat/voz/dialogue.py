"""Small, call-local repairs for recognition errors and dead ends in 012 conversations."""
import re
import time

from gencat.text import words
from gencat.voz.frases import LISTENING, NOISY, NOT_UNDERSTOOD, REPAIRS

HELP = re.compile(
    r"(?:(?:que|doncs|pero|i|y|entonces|a veure) )*"
    r"(?:(?:en |amb |con )?(?:quins?|que|cuales) (?:tipus de |tipo de )?tramit(?:s|es|e)? "
    r"(?:(?:em |me )?(?:pots|podeu|puedes) (?:ajudar|fer|gestionar|tramitar|ayudar|hacer)|"
    r"puc fer(?: per telefon)?|hi ha)|"
    r"(?:en |amb |con )?que (?:em |me )?(?:pots|podeu|puedes) (?:fer|hacer|ajudar|ayudar)|"
    r"que saps fer|com em pots ajudar|como me puedes ayudar)(?: tu| per mi| per telefon| aqui)?"
)
AUDIO_CHECK = re.compile(
    r"(?:hola )?(?:em sents|em sentiu|m escoltes|em pots sentir|em pots escoltar|me oyes|me escuchas|"
    r"com em sents|hi ha algu)(?: be| bien)?(?: o no)?"
)
# Only suggest a correction. The youth transport pass and Carnet Jove are different products.
PASS_NAME = re.compile(r"\b(?:t[ae]? ?[jx]o[bv][ae]|teva jove|teixuga)\b")
TRANSPORT = re.compile(r"\b(?:renov\w*|caduc\w*|abonament|transport|metro|recarreg\w*|targeta|tramit)\b")


def normalized(text):
    return " ".join(words(text))


# ------------------------------------------------------------------------------------------- noise in the room
# Words that carry no request on their own: a room's chatter reaches the call as these (live calls, 12/12). Never a
# yes, a no or a number, which can answer the agent's question.
FILLERS = {"a", "ah", "eh", "oh", "uh", "um", "uhm", "em", "ehm", "ehem", "ejem", "aham", "m", "mh", "mm", "hm", "mhm", "i", "y", "luego", "llavors", "doncs",
           "pues", "bueno", "oi", "home", "va", "vaja", "ostres", "uf", "ai", "ay", "buf", "bah", "apa", "au",
           "aviam", "este", "osea", "mira", "escolta", "oye"}
# What Whisper writes on noise or music: subtitle credits from its training data.
HALLUCINATION = re.compile(r"(?:gracies|gracias) (?:per|por) (?:veure|mirar|ver) (?:el|aquest|este) video|"
                           r"subtit\w* .*amara|amara org|subscriu te al canal|suscribete")
# Words of a request or a question to the 012. Chatter rarely has one; a request almost always does. Only used to
# tell a dead end from noise, never to refuse a turn.
REQUEST = re.compile(
    r"\b(?:vull|voldria|vols|necessit\w*|busc\w*|demana\w*|sol licit\w*|renov\w*|tramit\w*|ajut\w*|ajud\w*|cita|"
    r"targeta|titol|certificat|permis|carnet|beca|com|on|quan|quin\w*|puc|podria|pots|podeu|agradaria|perdut|tinc|"
    r"informacio|expedient|passos|requisits|document\w*|quiero|quisiera|necesit\w*|pedir|solicit\w*|tarjeta|titulo|"
    r"como|donde|cuando|cual\w*|puedo|puedes|tengo|perdido|pasos|requisitos|recollida|percentatge|reciclatge|"
    r"recogida|persona|operador\w*|missatge|mensaje|envia\w*)\b")
# Mishearings of the demo's key words, fixed before matching an intent (the T-jove one is confirmed instead: PASS_NAME).
MISHEARD = [(re.compile(r"\bbull\b", re.I), "vull"),
            (re.compile(r"\brecollid\w* s?electiv\w*", re.I), "recollida selectiva"),
            (re.compile(r"\brecogid\w* s?electiv\w*", re.I), "recogida selectiva"),
            (re.compile(r"\b(per|por) (missatg|mensaj)es\b", re.I), r"\1 \2e"),
            (re.compile(r"^(\s*s[ií])(?:[,.!]? s[ií]\b(?! us plau))+", re.I), r"\1")]  # «Sí, sí.» is one yes, not a cancel
YES_OPERATOR = re.compile(
    r"(?:(?:si|vale|val|d acord|ok|clar|claro|perfecte|perfecto|sisplau)(?: (?:si|clar|claro|gracies|gracias))?"
    r"(?: (?:si us plau|sisplau|por favor|gracies|gracias))?"
    r"(?: (?:passa ?m|passam|pasame|passi ?m|passeu ?me)(?: (?:amb|con) (?:una persona|un operador\w*|algu|alguien))?)?)"
    r"|(?:passa ?m|pasame|passi ?m)(?: (?:amb|con) (?:una persona|un operador\w*|algu|alguien))?(?: si us plau| por favor)?")
NO_OPERATOR = re.compile(r"no(?: no)?(?: (?:cal|gracies|gracias|hace falta|fa falta))*")
WORDS_GENERIC = set("""tramit tramits tramite tramites demanar demano sollicitar solicitar pedir permis permiso llicencia
licencia vull voldria quiero quisiera saber tenir tener fer hacer puc puedo necessito necesito informacio informacion
ajuda ayuda targeta tarjeta carnet titol titulo certificat certificado casa meva meus seva teva este esta aquest aquesta
aixo esto para pero sobre quin quina quines quan cuando donde como hola gracies gracias tambe tambien primer primera
vegada nou nova nuevo nueva obtenir obtener aconseguir conseguir""".split())
YES_NO = {"si", "no", "vale", "val", "d acord", "ok", "exacte", "correcte", "clar", "claro", "si si", "no no"}


def stray(text):
    """Why a transcript is not a turn for the agent, or None: nothing but filler words, or a Whisper hallucination."""
    phrase = normalized(text)
    if not phrase:
        return "buit"
    if all(re.sub(r"(.)\1+", r"\1", w) in FILLERS for w in phrase.split()):
        return "farciment"
    if HALLUCINATION.search(phrase):
        return "al_lucinacio"
    return None


def request_like(text):
    return bool(REQUEST.search(normalized(text)) or re.search(r"\bqu[èé]\b", (text or "").lower()))


def misheard(text):
    """The transcript with the demo's known mishearings fixed («Bull parlar…», «recollides electiva»)."""
    for pattern, fixed in MISHEARD:
        text = pattern.sub(fixed, text)
    return text


class Repairs:
    """What the call says when it did not catch a turn: «not understood», then a different hint about the noise, then
    nothing until a turn is understood or QUIET_S pass. A room full of people must not make the agent talk every few
    seconds, and the same line is never said twice in a row. `next` gives the line to say, or None for silence."""
    STREAK, QUIET_S, GAP_S = 2, 45, 3

    def __init__(self, clock=time.monotonic):
        self.clock, self.count, self.at, self.last = clock, 0, None, None

    def next(self, idioma, first=None):
        now = self.clock()
        if self.at is not None and now - self.at >= self.QUIET_S:
            self.count, self.last = 0, None
        if self.count >= self.STREAK or (self.at is not None and now - self.at < self.GAP_S):
            return None
        lines = (first or NOT_UNDERSTOOD) if self.count == 0 else NOISY
        line = lines if isinstance(lines, str) else lines.get(idioma, lines["ca"])
        if line == self.last:
            line = NOISY.get(idioma, NOISY["ca"])
            if line == self.last:
                return None
        self.count, self.at, self.last = self.count + 1, now, line
        return line

    def understood(self):
        self.count, self.last = 0, None


def asr_loop(text):
    # Repeated multi-word fragments in a noisy Whisper transcript, not a stutter or a spoken digit.
    return bool(re.search(r"\b([a-z]{2,}(?: [a-z]{2,}){1,4})(?: \1){3,}\b", text))


class Dialogue:
    def __init__(self):
        self.empty_query = None
        self.operator_offer = None  # the query no procedure matched, while «Vols que et passi amb una persona?» waits
        self.confirm_pass = False
        self.help_count = 0
        self.transport = False

    def reply(self, text, idioma, turn):
        """Return a short grounded answer, or None for the model. Never performs a write."""
        phrase = normalized(text)
        lines = REPAIRS[idioma]
        pending, self.confirm_pass = self.confirm_pass, False
        transport, self.transport = self.transport, False
        offered, self.operator_offer = self.operator_offer, None
        if offered is not None:
            if YES_OPERATOR.fullmatch(phrase):
                turn["traspas"] = {"motiu": "fora_abast",
                                   "resum": f"Demana un tràmit que no és al catàleg: «{offered}». Accepta parlar amb una persona."}
                return lines["ok_operator"]  # then the call says HANDOVER_REQUEST (CallProcessor.request_handoff)
            if NO_OPERATOR.fullmatch(phrase):
                return lines["no_operator"]
        if AUDIO_CHECK.fullmatch(phrase):
            self.transport, self.confirm_pass = transport, pending
            return LISTENING[idioma]
        if asr_loop(phrase):
            turn["recovery"], turn["soroll"] = "errors_reconeixement", "bucle_asr"
            return NOT_UNDERSTOOD[idioma]
        if HELP.fullmatch(phrase):
            turn["capabilities"] = True
            self.help_count += 1
            if self.help_count >= 3:
                turn["recovery"] = "errors_reconeixement"
                return lines["help_short"]
            if self.help_count == 2:
                return lines["help_examples"]
            return lines["help"]
        self.help_count = 0
        if pending and phrase in {"no", "no no", "no es aixo", "no es eso"}:
            return lines["renew"]
        if (self.empty_query or pending) and re.fullmatch(
                r"(?:no )?(?:no|aixo no|eso no|no es (?:un )?tramit(?:e)? (?:de l estat|del estado))", phrase):
            return lines["document"]
        if transport and re.fullmatch(r"(?:i |y )?(?:com|on|como|donde) (?:la |el )?(?:puc |puedo )?"
                                      r"(?:renov\w*|renuev\w*|compr\w*|recarreg\w*|recarg\w*)", phrase):
            self.transport = True
            turn["transport"] = "T-jove"
            return lines["recharge"]
        if (pending and phrase in {"si", "si exacte", "exacte", "correcte", "aixo mateix", "si eso", "eso es"}
                or re.search(r"\bt jove\b", phrase) and not phrase.startswith("no ")):
            self.transport = True
            turn["transport"] = "T-jove"
            turn["offer_link"] = True
            return lines["pass"]
        if pending and (PASS_NAME.search(phrase) or re.fullmatch(r"(?:que )?(?:la tinc|la tengo|esta) caducada", phrase)):
            self.confirm_pass = True
            return lines["pass_check"]
        if PASS_NAME.search(phrase) and TRANSPORT.search(phrase):
            self.confirm_pass = True
            return lines["pass_ask"]
        return None

    def missing(self, query, idioma, turn):
        """No procedure matches what was asked: say so and offer a person (a yes hands the call over, in reply())."""
        repeated = self.empty_query == query
        self.empty_query = query
        self.operator_offer = query
        turn["fora_cataleg"] = query
        turn["recovery"] = "errors_reconeixement"
        return REPAIRS[idioma]["repeat_miss" if repeated else "missing"]


def distinctive(text):
    """The words of a request that name what it is about (not «vull demanar un permís»), as 5-letter stems."""
    return {w[:5] for w in normalized(text).split() if len(w) >= 4 and w not in WORDS_GENERIC}


def relevant(query, citizen_text, results):
    """False when the search only returned its nearest neighbours: none of the query's own words is in the top results.
    The search score is relative (the first hit is always 1), so it cannot tell «títol de família nombrosa» from
    «llicència per tenir un drac»."""
    asked = distinctive(query) | distinctive(citizen_text)
    if not asked:
        return True
    found = {w[:5] for r in results[:5] for w in normalized(f"{r.get('titol', '')} {r.get('que_es', '')}").split()}
    return bool(asked & found)
