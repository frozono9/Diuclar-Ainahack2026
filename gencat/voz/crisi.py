"""Rule-based crisis detector, run on every citizen turn before the LLM (plan.md: "detector de crisi per regles").

Rules, not a model: they are auditable, never time out, and a miss costs more than a false alarm. A hit returns a
fixed answer with the right helpline and forces a transfer to a person (derivar_a_huma, motiu "crisi"); a weak
signal only raises an alert, so the agent goes on but offers help.
"""
import re
import unicodedata

PATTERNS = {
    "suicidi": [
        r"\b(em vull|me quiero|vull|quiero) (matar|suicidar)", r"\bsuicid", r"\bno (vull|quiero) (viure|vivir|seguir vivint|seguir viviendo)",
        r"\b(acabar|acabo) amb tot\b", r"\bacabar con todo\b", r"\b(millor|mejor) (no seguir|no ser aqui|no estar aqui|morir|morir-me|morirme)",
        r"\b(treure'm|quitarme) la vida\b", r"\b(vull|quiero) morir", r"\bno (tinc|tengo) ganes de viure\b",
        r"\b(fer-me|hacerme) mal\b", r"\b(tirar-me|tirarme) (per|por) la finestra|ventana",
    ],
    "violencia": [
        r"\b(em|me) (pega|pegava|pegaba|maltracta|maltrata|amenaca|amenaza)\b", r"\bviolencia (masclista|de genere|de genero|machista)\b",
        r"\bmaltractament|maltrato\b", r"\b(tinc|tengo) por (del|de) (meu|mi) (marit|parella|pareja|marido|exparella|expareja)",
        r"\bm'ha (agredit|pegat)|me ha (agredido|pegado)\b",
    ],
    "emergencia": [
        r"\bno respira\b", r"\b(infart|infarto|ictus)\b", r"\b(s'ha desmaiat|se ha desmayado|ha perdut el coneixement|ha perdido el conocimiento)\b",
        r"\b(sang|sangre) (molta|mucha)\b", r"\bincendi\b|\bincendio\b|\bfoc a casa\b|\bfuego en casa\b",
        # live call 29/11: «M'estic morint, ajuda'm!» got «No puc ajudar-te amb això»
        r"\b(m'estic|s'esta|em|es) morint\b", r"\b(me|se|te) (estoy|esta|estas|estan) muriendo\b", r"\b(socors|auxili|socorro|auxilio)\b",
        r"\bno (puc|pot|puedo|puede) respirar\b", r"\b(m'ofego|s'ofega|me ahogo|se ahoga)\b",
        r"\b(dolor|mal) (al|de|en el) (pit|pecho)\b", r"\b(m'han|me han) (apunyalat|disparat|apunalado|disparado)\b",
        r"\b(una|necessito una|necesito una|truqueu una|llamad a una|envieu una|enviad una) ambulanci",
    ],
}
WEAK = [r"\bno (puc|puedo) mes\b", r"\bestic desesperad|estoy desesperad", r"\bno (se|se) que fer\b|\bno se que hacer\b",
        r"\bm'han (tret|fet fora) de casa\b|\bme han echado de casa\b", r"\bdormo al carrer\b|\bduermo en la calle\b"]

ANSWERS = {
    "suicidi": {"ca": "Gràcies per dir-m'ho. No estàs sol. Ara mateix et passo amb una persona. Si estàs en perill, truca al 112; "
                      "el 024 t'atén a qualsevol hora.",
                "es": "Gracias por contármelo. No estás solo. Ahora mismo te paso con una persona. Si estás en peligro, llama al 112; "
                      "el 024 te atiende a cualquier hora."},
    "violencia": {"ca": "Gràcies per explicar-m'ho. Si estàs en perill ara, truca al 112. El 900 900 120 t'atén les 24 hores i no "
                        "queda a la factura. Et passo amb una persona.",
                  "es": "Gracias por contármelo. Si estás en peligro ahora, llama al 112. El 016 te atiende las 24 horas y no deja "
                        "rastro en la factura. Te paso con una persona."},
    "emergencia": {"ca": "Això és una emergència: truca ara mateix al 112.",
                   "es": "Esto es una emergencia: llama ahora mismo al 112."},
}


def _fold(text):
    t = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", t.replace("’", "'"))


def detect(text):
    """{"categoria", "alerta"} for one citizen turn: categoria is None or suicidi / violencia / emergencia."""
    t = _fold(text or "")
    for cat in ("emergencia", "suicidi", "violencia"):  # emergencies first: the answer is shorter and the call ends
        if any(re.search(p, t) for p in PATTERNS[cat]):
            return {"categoria": cat, "alerta": True}
    return {"categoria": None, "alerta": any(re.search(p, t) for p in WEAK)}


def answer(categoria, idioma="ca"):
    return ANSWERS[categoria]["es" if idioma == "es" else "ca"]
