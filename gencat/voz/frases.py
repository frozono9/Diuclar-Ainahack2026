"""Every line the call says word for word, in one place, so the TTS can synthesise them once at start.

The pipeline says these as they are (after the normaliser), so their audio never changes: the greeting, the filler,
the safe line, "not understood", the handover to a person, the keypad offer, the silence prompts, the crisis
answers and the fallback. `spoken()` gives them as the TTS receives them. Light on purpose (no Pipecat, no httpx):
the TTS server on MN5 imports it too.
"""
from eval.bench.orchestrator import SAFE
from eval.bench.prompts import GREETING
from gencat.voz import crisi, politica, teclat

GREETING_DADES = "Bon dia, sóc Digui, l'assistent de veu de dades municipals. Què vols consultar?"
MUNICIPAL_CLARIFY = {
    "municipis": {"ca": "Quins municipis vols consultar?", "es": "¿Qué municipios quieres consultar?"},
    "municipis_i_any": {"ca": "Quins municipis vols consultar i de quin any vols les dades?",
                       "es": "¿Qué municipios quieres consultar y de qué año quieres los datos?"},
}
LISTENING = {"ca": "Sí, et sento. Què vols consultar?", "es": "Sí, te oigo. ¿Qué quieres consultar?"}
FILLER = {"ca": "Ho miro.", "es": "Lo miro."}
NOT_UNDERSTOOD = {"ca": "Perdona, no t'he sentit bé. M'ho pots repetir?",
                  "es": "Perdona, no te he oído bien. ¿Me lo puedes repetir?"}
# The second "not understood" in a row: a different, practical hint, never the same line twice (gencat.voz.dialogue)
NOISY = {"ca": "Hi ha soroll i no t'entenc bé. Parla a prop del telèfon, si us plau.",
         "es": "Hay ruido y no te entiendo bien. Habla cerca del teléfono, por favor."}
FALLBACK_SYSTEM = {"ca": "Ara mateix no puc atendre la consulta. Truca al 012, si us plau. Bon dia!",
                   "es": "Ahora mismo no puedo atender la consulta. Llama al 012, por favor. ¡Buenos días!"}
FALLBACK_DADES = {"ca": "Ara mateix no puc consultar les dades. Torna-ho a provar més tard.",
                  "es": "Ahora mismo no puedo consultar los datos. Vuelve a intentarlo más tarde."}
HANDOVER = {"ca": "Et passo amb una persona del 012, que ja té el que m'has explicat. Un moment, si us plau.",
            "es": "Te paso con una persona del 012, que ya tiene lo que me has explicado. Un momento, por favor."}
HANDOVER_DADES = {"ca": "Et passo amb una persona que ja té el que m'has explicat.",
                  "es": "Te paso con una persona que ya tiene lo que me has explicado."}
HANDOVER_REQUEST = {"ca": "He demanat que una persona agafi la trucada. Pots esperar a la línia.",
                    "es": "He pedido que una persona atienda la llamada. Puedes esperar en la línea."}
HANDOVER_LOST = {"ca": "S'ha tallat la connexió amb l'operador. Pots continuar parlant amb mi.",
                 "es": "Se ha cortado la conexión con el operador. Puedes seguir hablando conmigo."}
RETRY_FAILURE = {"ca": "Ara no he pogut atendre la consulta. Ho pots tornar a provar?",
                 "es": "Ahora no he podido atender la consulta. ¿Puedes volver a intentarlo?"}
KEYS_AGAIN = "No ho he pogut llegir. Torna-ho a teclejar, si us plau, i acaba amb el coixinet."
APPLICATION_CHANNEL = {
    "presencial": {"ca": "Ho pots demanar presencialment.", "es": "Puedes solicitarlo presencialmente."},
    "internet": {"ca": "Ho pots demanar per internet.", "es": "Puedes solicitarlo por internet."},
    "telefon": {"ca": "Ho pots demanar per telèfon.", "es": "Puedes solicitarlo por teléfono."},
    "correu": {"ca": "Ho pots demanar per correu postal.", "es": "Puedes solicitarlo por correo postal."},
    "videoatencio": {"ca": "Ho pots demanar per videoatenció.", "es": "Puedes solicitarlo por videoatención."},
}
REPAIRS = {
    "ca": {
        "missing": "Perdona, no trobo aquest tràmit al catàleg. Vols que et passi amb una persona del 012?",
        "no_operator": "D'acord. En què més et puc ajudar?",
        "ok_operator": "D'acord.",
        "wait": "Un moment.",
        "sending": "Molt bé, t'ho envio.",
        "repeat_miss": "Continuo sense trobar-lo. Vols que et passi amb una persona del 012?",
        "pass_ask": "Et refereixes a la T-jove de transport?",
        "pass_check": "Si és la T-jove, la gestiona la T-mobilitat. És aquest l’abonament que tens?",
        "pass": "La T-jove es gestiona a la T-mobilitat. Des d’aquí no la puc renovar.",
        "recharge": "Si t’ha caducat l’abonament, pots comprar una altra T-jove des de l’aplicació T-mobilitat.",
        "renew": "Què vols renovar?",
        "document": "Entesos. Com es diu el document?",
        "help": "Puc buscar tràmits, explicar-te els passos, demanar cita o consultar un expedient. Què necessites?",
        "help_examples": "Per exemple, et puc explicar com demanar una altra targeta sanitària o renovar el títol de família nombrosa.",
        "help_short": "Busques un ajut, un document o una cita?",
        "offer": "Et puc enviar la fitxa oficial.",
        "online_or_in_person": "Ho pots demanar per internet o presencialment.",
        "clarify": "Quin tràmit vols fer?"
    },
    "es": {
        "missing": "Perdona, no encuentro este trámite en el catálogo. ¿Quieres que te pase con una persona del 012?",
        "no_operator": "De acuerdo. ¿En qué más te puedo ayudar?",
        "ok_operator": "De acuerdo.",
        "wait": "Un momento.",
        "sending": "Muy bien, te lo envío.",
        "repeat_miss": "Sigo sin encontrarlo. ¿Quieres que te pase con una persona del 012?",
        "pass_ask": "¿Te refieres a la T-jove de transporte?",
        "pass_check": "Si es la T-jove, la gestiona T-mobilitat. ¿Es ese el abono que tienes?",
        "pass": "La T-jove se gestiona en T-mobilitat. No puedo renovarla desde aquí.",
        "recharge": "Si ha caducado el abono, puedes comprar otra T-jove desde la app T-mobilitat.",
        "renew": "¿Qué quieres renovar?",
        "document": "Entendido. ¿Cómo se llama el documento?",
        "help": "Puedo buscar trámites, explicarte los pasos, pedir cita o consultar un expediente. ¿Qué necesitas?",
        "help_examples": "Por ejemplo, puedo explicarte cómo pedir otra tarjeta sanitaria o renovar el título de familia numerosa.",
        "help_short": "¿Buscas una ayuda, un documento o una cita?",
        "offer": "Puedo enviarte la ficha oficial.",
        "online_or_in_person": "Puedes solicitarlo por internet o presencialmente.",
        "clarify": "¿Qué trámite quieres hacer?"
    }
}
MISSATGES = {
    "ca": {
        "offer": "Vols que t'enviï per missatge la informació que acabo de consultar al número d'aquesta trucada?",
        "demo": "Vols que enviï per missatge la informació que acabo de consultar al número de prova?",
        "cancelled": "D'acord, he cancel·lat l'enviament.",
        "sent": "He enviat el missatge.",
        "unconfirmed": "No he pogut confirmar l'enviament del missatge.",
        "duplicate": "Ja he intentat aquest enviament durant la trucada.",
        "unavailable": "Ara mateix no puc enviar el missatge.",
        "empty": "Encara no tinc cap resultat d'aquesta consulta per enviar.",
        "modality": "De quina modalitat necessites els passos?",
        "modality_cancelled": "D'acord. Què més vols consultar?",
        "no_steps": "No tinc els passos d'aquesta modalitat. Em pots demanar la fitxa oficial.",
    },
    "es": {
        "offer": "¿Quieres que te envíe por mensaje la información que acabo de consultar al número de esta llamada?",
        "demo": "¿Quieres que envíe por mensaje la información que acabo de consultar al número de prueba?",
        "cancelled": "De acuerdo, he cancelado el envío.",
        "sent": "He enviado el mensaje.",
        "unconfirmed": "No he podido confirmar el envío del mensaje.",
        "duplicate": "Ya he intentado este envío durante la llamada.",
        "unavailable": "Ahora mismo no puedo enviar el mensaje.",
        "empty": "Aún no tengo ningún resultado de esta consulta para enviar.",
        "modality": "¿De qué modalidad necesitas los pasos?",
        "modality_cancelled": "De acuerdo. ¿Qué más quieres consultar?",
        "no_steps": "No tengo los pasos de esta modalidad. Puedes pedirme la ficha oficial.",
    },
}
LANGS = ("ca", "es")
# Cache hints only. The live catalogue still decides which words are spoken and in what order.
PUBLIC_MENU_AUDIO = (
    "Opció 1, Demanar el títol per primera vegada.",
    "Opció 2, Renovar el títol.",
    "Opció 3, Demanar un certificat del títol.",
    "Opció 1, Sol·licitar la targeta.",
    "Opció 2, Sol·licitar una reedició de la targeta.",
    "Quina opció necessites? Digues el número.",
)


def fixed():
    """[(text, language)]: what the pipeline may say verbatim. The keypad lines exist only in Catalan, but the call
    normalises them for its current language, so they are listed for both."""
    out = [(GREETING, "ca"), (GREETING_DADES, "ca")]
    for d in (FILLER, LISTENING, SAFE, NOT_UNDERSTOOD, NOISY, FALLBACK_SYSTEM, FALLBACK_DADES, HANDOVER, HANDOVER_DADES,
              HANDOVER_REQUEST, HANDOVER_LOST, RETRY_FAILURE, *APPLICATION_CHANNEL.values(), *MUNICIPAL_CLARIFY.values()):
        out += [(d[lang], lang) for lang in LANGS]
    out += [(teclat.OFFER_ONCE, lang) for lang in LANGS] + [(KEYS_AGAIN, lang) for lang in LANGS]
    out += [(texts[lang], lang) for _, texts, _ in politica.SILENCES for lang in LANGS]
    out += [(answers[lang], lang) for answers in crisi.ANSWERS.values() for lang in LANGS]
    out += [(text, lang) for lang in LANGS for text in MISSATGES[lang].values()]
    out += [(text, lang) for lang in LANGS for text in REPAIRS[lang].values()]
    out += [(text, "ca") for text in PUBLIC_MENU_AUDIO]
    return out


def spoken():
    """[(text the TTS receives, language)], without repeats: the fixed lines through the normaliser, as
    CallProcessor.say sends them."""
    from gencat.voz.normalitzador import dir_en_veu
    seen, out = set(), []
    for text, lang in fixed():
        s = dir_en_veu(text, lang)
        if (s, lang) not in seen:
            seen.add((s, lang))
            out.append((s, lang))
    return out
