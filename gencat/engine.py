"""Conversation engine: retrieve → one constrained Salamandra call → verified, speakable answer + card.

Each conversational turn plans a search, then answers from the retrieved sources.
Links and application details come from application evidence.
"""
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date
from xml.etree.ElementTree import ParseError

import httpx

from .discovery import public_query, search_web
from .llm import LLM
from .local_gov import _names as _local_names
from .local_gov import find_municipal_procedure, find_municipal_service, snapshot as _local_snapshot
from .municipal_index import named_municipality, search_municipal_index
from .retrieve import Retriever
from .deeplinks import direct, entry
from .text import clip, fold, terms, words

_MUNI_INDEX = None


def _find_local_authority(text):
    """Find a Catalan municipality mentioned in text using the Municat register."""
    global _MUNI_INDEX
    if _MUNI_INDEX is None:
        pairs = []
        for row in _local_snapshot().get("ens", []):
            if row.get("tipus") != "ajuntament":
                continue
            for name in _local_names(row.get("municipi") or row.get("nom_complert", "")):
                if len(name) >= 4:
                    pairs.append((name, row))
        pairs.sort(key=lambda pair: -len(pair[0]))
        _MUNI_INDEX = pairs
    folded = f" {fold(text)} "
    for name, row in _MUNI_INDEX:
        if re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", folded):
            return row
    return None

STEPS = ["sollicitar", "estat", "documentacio", "requisits", "terminis", "pagament", "aportar",
         "recurs", "resposta", "informacio"]
ACTIONS = ["respondre", "preguntar", "derivar"]
CLARIFY = "Per orientar-te bé, em pots concretar una mica més què necessites?"
SEARCH_NOISE = set(terms(
    "tramits tramit procediment general sol·licitar demanar presentar consultar trobar informació "
    "ajut ajuts ajuda ajudes subvenció subvencions econòmic econòmics convocatòria convocatòries "
    "declarar accedir obtenir saber municipi servei administració públic ciutadania"
))

SYSTEM = """Ets l'assistent d'atenció ciutadana de la Generalitat de Catalunya, com el 012. Ajudes la persona a trobar el tràmit que necessita i el pas següent que ha de fer.

Normes:
- Parla en català planer (o en castellà si la persona escriu en castellà). Frases curtes que es puguin llegir en veu alta: sense enllaços, sense llistes, sense markdown.
- Fes servir només la informació de les FITXES. No inventis xifres, terminis ni documents.
- No diguis mai si la persona té dret o no a una ajuda: com a molt, explica-li quins requisits demana.
- La darrera petició té prioritat. Si la persona rectifica una interpretació, descarta la interpretació anterior.
- Si la persona diu el nom del tràmit, dona prioritat a la fitxa exacta del catàleg. Tria només fonts que encaixin amb el destinatari i l'acció que demana.
- Una pàgina informativa pot orientar. Una fitxa o pàgina sense termini publicat no permet confirmar que es pugui presentar ara.
- Respecta l'apartat «A qui va dirigit». Mai assumeixis que la persona pertany a un col·lectiu o compleix els requisits.
- Si tots els tràmits són tancats, estan dirigits a un col·lectiu desconegut o no encaixen, tria una guia oficial rellevant o fes una pregunta concreta. No facis triar un any si la persona no ho ha demanat.
- Quan falten dades que canvien la via, marca preguntar. Demana només les dades necessàries.

Tria una acció:
- respondre: una fitxa respon clarament la consulta. Indica la fitxa, la modalitat i el pas que la persona necessita ara: sollicitar (demanar-lo), estat (saber com va), documentacio (papers que calen), requisits, terminis, pagament, aportar (enviar documents que falten), recurs (no hi està d'acord), resposta (quan contestaran), informacio (què és). Escriu 1 o 2 frases amb el pas concret.
- preguntar: falta una dada per identificar el tràmit adequat, o hi ha diverses vies plausibles. Fes UNA pregunta curta per decidir.
- derivar: és una gestió d'una altra administració (fitxes marcades «altra administració»), no hi ha cap fitxa adequada, o la persona vol parlar amb algú. Digues breument on ha d'anar.

Respon només amb el JSON demanat."""

CRISIS = [
    (r"suicid|matar-?me|treure'?m la vida|no vull viure|acabar amb tot|quitarme la vida", "024",
     "Si estàs pensant en fer-te mal, no estàs sol. Truca ara al 024, la línia d'atenció a la conducta suïcida, gratuïta i les 24 hores. Si és una emergència, truca al 112."),
    (r"\bem pega\b|maltract|violencia masclista|violencia de genere|em vol matar|me pega|maltrato", "900900120",
     "Si estàs patint violència masclista, pots trucar al 900 900 120, gratuït, confidencial i les 24 hores. Si estàs en perill ara mateix, truca al 112."),
    (r"emergencia|no respira|infart|s'ha desmaiat|hi ha foc|incendi a casa", "112",
     "Si és una emergència, truca ara mateix al 112."),
]


CRISIS_CARDS = {
    "024": {"titol": "Línia 024 d'atenció a la conducta suïcida", "url_tramitar": "tel:024", "url_tramitar_titol": "Trucar al 024",
            "alternatives": [{"titol": "Emergències: trucar al 112", "url": "tel:112"}]},
    "900900120": {"titol": "Línia d'atenció contra la violència masclista (900 900 120)", "url_tramitar": "tel:900900120",
                  "url_tramitar_titol": "Trucar al 900 900 120 (gratuït, 24 h)",
                  "url": "https://dretssocials.gencat.cat/ca/ambits_tematics/violencia_masclista/",
                  "alternatives": [{"titol": "Emergències: trucar al 112", "url": "tel:112"},
                                   {"titol": "Comissaries dels Mossos", "url": "https://mossos.gencat.cat/ca/comissaries/"}]},
    "112": {"titol": "Emergències 112", "url_tramitar": "tel:112", "url_tramitar_titol": "Trucar al 112"},
}


def _crisis_card(code):
    c = CRISIS_CARDS.get(code)
    return {"id": f"CRISI-{code}", "kind": "crisi", **c} if c else None


def _pick_action(f, message):
    """Best intent-specific action of a curated card (e.g. DGT → 'consultar punts'), by keyword overlap."""
    actions = f.get("accions") or []
    if not actions or not message:
        return None
    words = set(fold(message).replace("'", " ").split())
    best, score = None, 0
    for a in actions:
        hits = sum(1 for k in a["paraules"] if all(w in words or any(x.startswith(w) for x in words) for w in fold(k).split()))
        if hits > score:
            best, score = a, hits
    return best


@dataclass
class Session:
    active: str | None = None
    modalitat: int | None = None
    history: list = field(default_factory=list)  # [(role, text)]
    pending_question: str = ""
    topic_query: str = ""


def _fitxa_line(f, label, detail, modalitat=None):
    if f["kind"] == "altra_admin":
        return f"[{label}] (altra administració: {f['administracio']}) {f['titol']}\nQuè és: {clip(f['que_es'], 260)}"
    if f["kind"] == "servei":
        return f"[{label}] (servei de la Generalitat) {f['titol']}\nQuè és: {clip(f['que_es'], 260)}"
    if f["kind"] == "pagina":
        return f"[{label}] (pàgina informativa oficial) {f['titol']}\nExtracte: {f['que_es']}"
    lines = [f"[{label}] (tràmit {f['id']}) {f['titol']}", f"Què és: {clip(f['que_es'], 220 if not detail else 320)}"]
    if f.get("a_qui"):
        lines.append(f"A qui va dirigit: {clip(f['a_qui'], 250)}")
    mods = f["modalitats"][:6]
    if len(mods) > 1 or (mods and mods[0]["titol"] != f["titol"]):
        lines.append("Modalitats: " + "; ".join(
            f"{m['n']}) {m['titol']} [passos: {', '.join(dict.fromkeys(p['tipus'] for p in m['passos']))}]" for m in mods))
    t = f["termini"]
    end = t.get("darrer_fi")
    if end and end < date.today().isoformat():
        lines.append(f"Darrer termini publicat: {end} (ja ha passat).")
    elif t.get("obert") is not None:
        lines.append("Termini: " + ("obert segons el catàleg" if t["obert"] else "tancat segons el catàleg"))
    if t.get("proper_inici"):
        lines.append(f"Proper inici publicat: {t['proper_inici']}.")
    if detail and mods:
        m = next((m for m in mods if m["n"] == modalitat), mods[0])
        lines.append(f"Detall de la modalitat {m['n']}:")
        for key, name, limit in (("requisits", "Requisits", 320), ("documentacio", "Documentació", 380),
                                 ("terminis", "Terminis", 140), ("taxes", "Taxes", 120)):
            if m.get(key):
                lines.append(f"  {name}: {clip(m[key], limit)}")
        for p in m["passos"]:
            text = p["descripcio"] or (p["canals"].get("internet", {}).get("text") if p["tipus"] == "sollicitar" else "")
            if text:
                lines.append(f"  Pas {p['tipus']}: {clip(text, 200)}")
    return "\n".join(lines)


def _schema(labels, max_mod):
    return {
        "type": "object",
        "properties": {
            "accio": {"type": "string", "enum": ACTIONS},
            "fitxa": {"type": "string", "enum": labels + ["cap"]},
            "modalitat": {"type": "string", "enum": [str(i) for i in range(1, max_mod + 1)] + ["cap"]},
            "pas": {"type": "string", "enum": STEPS},
            "resposta": {"type": "string"},
        },
        "required": ["accio", "fitxa", "modalitat", "pas", "resposta"],
    }


# The decision JSON ends with the free-text "resposta". Base (non-fine-tuned) models write long answers, and with
# the old 220-token cap every reply was cut mid-string: json.loads failed and the turn became "derivar"
# (Salamandra 7B base on vLLM: 45/45 derivar, generation pinned at ~2.2 s). Allow more tokens and salvage a
# truncated answer instead of discarding the whole decision.
DECISION_TOKENS = 400
_FALLBACK = {"accio": "derivar", "fitxa": "cap", "modalitat": "cap", "pas": "informacio", "resposta": ""}


def parse_decision(text):
    """Parse the decision JSON; if it was cut inside "resposta", close it and keep the full sentences."""
    try:
        return json.loads(text)
    except ValueError:
        pass
    m = re.search(r'"resposta"\s*:\s*"', text)
    if not m:
        return dict(_FALLBACK)
    head, answer = text[:m.start()], text[m.end():]
    answer = re.sub(r'\\[^"\\/bfnrtu]?$|\\u[0-9a-fA-F]{0,3}$', "", answer)  # drop a dangling escape
    cut = max(answer.rfind(". "), answer.rfind("? "), answer.rfind("! "))
    answer = answer[:cut + 1] if cut > 0 else answer
    try:
        decision = json.loads(head + '"resposta": "' + answer + '"}')  # answer is still JSON-escaped text
    except ValueError:
        return dict(_FALLBACK)
    decision["truncat"] = True
    return decision


def _answer_has_sentence(text):
    m = re.search(r'"resposta"\s*:\s*"', text)
    return bool(m and re.search(r"[.!?](\s|$)", text[m.end():]))


def _numbers(text):
    return {n.replace(".", "").replace(",", "") for n in re.findall(r"\d[\d.,]*\d|\d", text)}


class Engine:
    def __init__(self, retriever=None, llm=None, k=5, planner=None):
        self.retriever = retriever or Retriever()
        self.llm = llm or LLM()
        planner_spec = os.environ.get("GENCAT_PLANNER_LLM") or os.environ.get("GENCAT_MCP_LLM")
        self.planner = planner or (LLM(planner_spec) if planner_spec else self.llm)
        self.k = k
        self.by_id = self.retriever.by_id

    def _plan(self, session, message):
        schema = {
            "type": "object",
            "properties": {"query": {"type": "string"},
                           "relacio": {"type": "string", "enum": ["nova", "continua", "corregeix"]}},
            "required": ["query", "relacio"],
            "additionalProperties": False,
        }
        instruction = (
            "Reformula l’última petició ciutadana com una cerca breu en català amb vocabulari administratiu. "
            "La clau query conté termes de cerca, mai només l’etiqueta de relació. "
            "La clau relacio indica si canvia de tema (nova), si parla de la mateixa gestió (continua), "
            "o si rectifica quin servei vol (corregeix). Preguntar per l’estat o pels papers de la mateixa gestió és continua. "
            "Conserva els noms de tràmits o serveis i els detalls concrets del darrer missatge. "
            "Inclou vocabulari oficial. No inventis dates, llocs ni dades personals. "
            'Exemple: persona «Vull canviar el nom del gos al registre» → '
            '{"query":"modificar dades registre identificació animals de companyia","relacio":"nova"}. '
            'Si després diu «i com sé si ja ho han fet?» → '
            '{"query":"consultar estat de la modificació al registre d’animals de companyia","relacio":"continua"}. '
            "Respon només amb el JSON."
        )
        history = "\n".join(f"Persona: {clip(text, 300)}"
                            for role, text in session.history[-8:] if role == "user")
        messages = [{"role": "system", "content": instruction}, {"role": "user", "content":
                     f"{history}\nPregunta prèvia, si escau: {session.pending_question}\nMISSATGE ACTUAL: {message}"}]
        try:
            result = json.loads("".join(self.planner.stream(messages, schema, max_tokens=105)))
            query, relation = result["query"].strip(), result["relacio"]
            if relation not in ("nova", "continua", "corregeix"):
                raise ValueError("Unknown conversation relation.")
            if (not 2 <= len(query.split()) <= 16 or re.search(r"\[|\]|\blocalitat x\b|\bmunicipi x\b", fold(query))
                    or (_numbers(query) - _numbers(history + " " + message))):
                previous = next((text for role, text in reversed(session.history) if role == "user"), "")
                query = f"{previous} {message}".strip() if relation == "continua" else message
            return query, relation if session.history else "nova"
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return message, "nova"

    def _check_scope(self, session, message, query, record):
        """Check an inferred match against the citizen’s stated intent before showing the action."""
        if not record.get("a_qui"):
            return True
        title_terms = set(terms(record["titol"]))
        request_terms = set(terms(message))
        overlap = len(request_terms & title_terms)
        if overlap >= 3 and (overlap >= 0.65 * len(request_terms) or record["id"] == session.active):
            return True
        schema = {
            "type": "object",
            "properties": {"encaixa": {"type": "boolean"}},
            "required": ["encaixa"],
            "additionalProperties": False,
        }
        instruction = (
            "Decideix si el tràmit proposat respon a l’objectiu de la persona. "
            "Si ha demanat el tràmit pel nom, confirma la rellevància sense decidir si té dret a l’ajut. "
            "Si el tràmit afegeix un àmbit o col·lectiu específic que la persona no ha indicat, marca encaixa false. "
            "Respon només amb el JSON."
        )
        history = "\n".join(text for role, text in session.history[-6:] if role == "user")
        context = (f"{history}\nDarrera petició: {message}\nCerca: {query}\n"
                   f"Tràmit proposat: {_fitxa_line(record, 'T', False)}")
        try:
            result = json.loads("".join(self.planner.stream(
                [{"role": "system", "content": instruction}, {"role": "user", "content": context}],
                schema, max_tokens=35,
            )))
            return result["encaixa"] is True
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return record["id"] == session.active

    @staticmethod
    def _topic(query):
        town = named_municipality(query)
        place_words = set(words(town)) if town else set()
        return " ".join(dict.fromkeys(
            word for word in words(query)
            if word not in place_words and not word.isdecimal() and set(terms(word)) - SEARCH_NOISE
        ))

    def _orient(self, session, message, query):
        """Broaden the public search and avoid repeating a question after a reply."""
        topic = self._topic(query)
        searches = dict.fromkeys([topic, session.topic_query])
        guide = None
        if public_query(message):
            for search in searches:
                if len(terms(search)) < 2:
                    continue
                candidates = self._official_pages(search)
                guide = next((row for row in candidates.values() if
                              len((set(terms(row["titol"])) - SEARCH_NOISE) & set(terms(search))) >= 2), None)
                if guide:
                    break
        card = self._card(guide, None, "informacio") if guide else None
        if session.pending_question:
            text = "Amb les dades que m’has donat, no he pogut confirmar quin tràmit correspon."
            if guide:
                text += " A la font oficial pots comprovar les opcions i les condicions."
            return "derivar", text, card

        schema = {"type": "object", "properties": {"pregunta": {"type": "string"}}, "required": ["pregunta"]}
        messages = [
            {"role": "system", "content":
             "Fes una sola pregunta en català per obtenir un fet concret sobre la situació de la persona que encara falti. "
             "Pregunta pel tipus de gestió o pel lloc, si això ajuda. La persona ja t’ha preguntat pel servei. "
             "No li preguntis com funciona l’Administració, quin és el tràmit ni qui el gestiona. "
             "No demanis imports, dades personals ni dades que ja hagi donat. "
             "Per exemple, davant d’una petició d’ajut per estudiar, la pregunta pot ser «Quins estudis faràs?». "
             "Adreça’t a la persona en segona persona: què vols fer, on o en quina situació et trobes."},
            {"role": "user", "content": f"Petició: {message}\nCerca reformulada: {query}"},
        ]
        try:
            question = json.loads("".join(self.planner.stream(messages, schema, max_tokens=85)))["pregunta"].strip()
            asks_for_procedure = re.search(r"\b(?:cal fer per|quin es el (?:procediment|tramit|organisme)|com es (?:fa|demana))\b",
                                           fold(question))
            if question.endswith("?") and question.count("?") == 1 and len(question) <= 180 and not asks_for_procedure:
                return "preguntar", question, card
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        return "preguntar", CLARIFY, card

    @staticmethod
    def _official_pages(query):
        # GENCAT_OFFLINE=1 (MN5 compute nodes have no internet): skip the web lookup instead of timing out each turn
        if os.environ.get("GENCAT_OFFLINE") or not public_query(query):
            return {}
        try:
            rows = search_web(query, timeout=2.5)
        except (httpx.HTTPError, ValueError, ParseError):
            return {}
        return {f"WEB{i}": {"id": f"WEB{i}", "kind": "pagina", "titol": row["titol"], "url": row["url"],
                            "que_es": row["extracte"], "modalitats": []}
                for i, row in enumerate(rows[:3], 1)}

    # ---- candidates -------------------------------------------------------------------
    def candidates(self, session, message):
        hits = self.retriever.search(message, self.k)
        ids = [h["id"] for h in hits]
        last_user = next((t for r, t in reversed(session.history) if r == "user"), None)
        if last_user and len(message.split()) < 12:
            # Short follow-ups («i si em falta un paper?») borrow context from the previous turn.
            for h in self.retriever.search(f"{last_user} {message}", self.k):
                if h["id"] not in ids:
                    ids.append(h["id"])
        if session.active:
            if session.active in ids or len(message.split()) < 7:
                ids = [session.active] + [i for i in ids if i != session.active]
            else:
                ids = ids[: self.k] + [session.active]
        return ids[: self.k + 1], hits

    def prompt(self, session, message, ids, *, pages=None, query=None):
        """Build model inputs from the catalogue and any official web evidence."""
        pages = pages or {}
        fitxes = {**self.by_id, **pages} if pages else self.by_id
        labels = [f"T{i + 1}" for i in range(len(ids))]
        blocks = []
        for i, (label, fid) in enumerate(zip(labels, ids)):
            detail = (fid == session.active) or (i == 0)
            blocks.append(_fitxa_line(fitxes[fid], label, detail,
                                      session.modalitat if fid == session.active else None))
        history = "\n".join(f"{'Persona' if r == 'user' else 'Assistent'}: {t}" for r, t in session.history[-4:])
        active = ""
        if session.active in ids:
            active = f"Tràmit actiu: T{ids.index(session.active) + 1} ({self.by_id[session.active]['titol']})" + (
                f", modalitat {session.modalitat}" if session.modalitat else "") + "\n"
        user = ("FITXES:\n" + "\n\n".join(blocks) + "\n\n"
                + (f"CONVERSA ANTERIOR:\n{history}\n\n" if history else "")
                + active + (f"CERCA REFORMULADA: {query}\n" if query else "")
                + f"MISSATGE ACTUAL: {message}")
        max_mod = max([len(fitxes[i]["modalitats"]) for i in ids] + [1])
        schema = _schema(labels, min(max_mod, 6))
        return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}], schema, labels

    # ---- one turn ---------------------------------------------------------------------
    def turn(self, session, message, on_text=None):
        t0 = time.perf_counter()
        for pattern, code, text in CRISIS:
            if re.search(pattern, fold(message)):
                if on_text:
                    on_text(text)
                result = {"accio": "derivar", "motiu": "crisi", "telefon": code, "text": text, "fitxa": None,
                          "modalitat": None, "pas": "informacio", "verified": True, "card": _crisis_card(code), "chips": [],
                          "timings": {"total_ms": round((time.perf_counter() - t0) * 1000), "first_sentence_ms": 0}}
                session.history += [("user", message), ("assistant", text)]
                return result
        service = find_municipal_service(message) or search_municipal_index(message)
        if service:
            text = service["resposta"]
            elapsed = round((time.perf_counter() - t0) * 1000)
            if on_text:
                on_text(text)
            session.active, session.modalitat, session.pending_question, session.topic_query = None, None, "", ""
            session.history += [("user", message), ("assistant", text)]
            return {
                "route": "municipal", "accio": "respondre", "fitxa": service["id"], "modalitat": None,
                "pas": "informacio", "text": text, "verified": True, "chips": [],
                "card": {"id": service["id"], "kind": "servei_municipal", "titol": service["titol"],
                         "administracio": f"Ajuntament · {service['municipi']}", "url": service["url"],
                         "font": service.get("font"), "alternatives": service.get("alternatives", [])},
                "timings": {"total_ms": elapsed, "first_sentence_ms": elapsed},
            }
        query, relation = self._plan(session, message)
        topic = self._topic(query)
        common_topic = set(terms(topic)) & set(terms(session.topic_query))
        if not session.topic_query:
            session.topic_query = topic
        elif relation == "nova" and not common_topic:
            session.topic_query = topic
            session.pending_question = ""
        t_plan = time.perf_counter()
        rejected = session.active if relation == "corregeix" else None
        if relation != "continua":
            session.active, session.modalitat = None, None
        catalogue_query = message if query == message else f"{message} {query}" if relation == "nova" else query
        with ThreadPoolExecutor(max_workers=1) as worker:
            pending = worker.submit(self._official_pages, query) if public_query(message) else None
            hits = self.retriever.search(catalogue_query, self.k)
            pages = pending.result() if pending else {}
        ids = [hit["id"] for hit in hits if hit["id"] != rejected]
        if session.active:
            ids = [session.active, *(fid for fid in ids if fid != session.active)]
        ids.extend(pages)
        t_ret = time.perf_counter()
        messages, schema, labels = self.prompt(session, message, ids, pages=pages, query=query)
        user = messages[1]["content"]

        chunks = []
        first_token = first_sentence = None
        for chunk in self.llm.stream(messages, schema, max_tokens=DECISION_TOKENS):
            if first_token is None:
                first_token = time.perf_counter()
            chunks.append(chunk)
            if first_sentence is None and _answer_has_sentence("".join(chunks)):
                first_sentence = time.perf_counter()
        t_llm = time.perf_counter()
        decision = parse_decision("".join(chunks))
        chosen = decision.get("fitxa")
        proposed = self.by_id.get(ids[labels.index(chosen)]) if chosen in labels else None
        if (decision.get("accio") == "respondre" and proposed and proposed["kind"] == "tramit"
                and proposed["id"] != session.active):
            if not self._check_scope(session, message, query, proposed):
                decision = {"accio": "preguntar", "fitxa": "cap", "pas": "informacio", "resposta": ""}
        result = self._resolve(session, message, decision, ids, labels, pages=pages)
        target = (result["card"] or {}).get("url")
        unresolved = result["accio"] == "derivar" and (not result["fitxa"] or not target)
        if (result["accio"] == "preguntar" and (result["text"] == CLARIFY or session.pending_question)) or unresolved:
            action, text, card = self._orient(session, message, query)
            result.update(accio=action, text=text, card=card, fitxa=None, modalitat=None, pas="informacio")
        if result["accio"] == "preguntar":
            session.pending_question = result["text"]
        elif result["accio"] == "respondre" or result["fitxa"]:
            session.pending_question = ""
        if on_text:
            on_text(result["text"])
        result["streamed"] = result["text"] if on_text else ""
        result["search_query"] = query
        result["relacio"] = relation
        result["candidates"] = ids
        result["candidate_pages"] = {key: {"titol": page["titol"], "url": page["url"], "kind": page["kind"]}
                                     for key, page in pages.items()}
        result["retrieval"] = [h["id"] for h in hits]
        result["prompt_chars"] = len(SYSTEM) + len(user)
        result["timings"] = {
            "planning_ms": round((t_plan - t0) * 1000),
            "retrieval_ms": round((t_ret - t_plan) * 1000),
            "answer_ms": round((t_llm - t_ret) * 1000),
            "validation_ms": round((time.perf_counter() - t_llm) * 1000),
            "first_token_ms": round(((first_token or t_llm) - t0) * 1000),
            # when the model's own answer has its first full sentence (what a voice pipeline could start speaking);
            # the final text may still be replaced by verification, so total_ms stays the honest end-to-end figure
            "first_sentence_ms": round(((first_sentence or time.perf_counter()) - t0) * 1000),
            "total_ms": round((time.perf_counter() - t0) * 1000),
        }
        session.history += [("user", message), ("assistant", result["text"])]
        return result

    # ---- decision → verified answer + card ---------------------------------------------
    def _resolve(self, session, message, d, ids, labels, *, pages=None):
        accio = d.get("accio") if d.get("accio") in ACTIONS else "derivar"
        fid = ids[labels.index(d["fitxa"])] if d.get("fitxa") in labels else None
        f = self.by_id.get(fid) or (pages or {}).get(fid)
        pas = d.get("pas") if d.get("pas") in STEPS else "informacio"
        mod_n = int(d["modalitat"]) if str(d.get("modalitat", "")).isdigit() else None
        mods = f["modalitats"] if f else []
        if mods and (mod_n is None or mod_n > len(mods)):
            mod_n = session.modalitat if fid == session.active and session.modalitat else 1
        if not mods:
            mod_n = None
        text = re.sub(r"https?://\S+|www\.\S+", "", d.get("resposta", "")).strip()

        if f and f["kind"] == "altra_admin":
            accio = "derivar"
        if accio == "derivar" and f and f["kind"] == "servei" and f["id"] != "S-012":
            accio = "respondre"
        if accio == "derivar" and f and f["kind"] == "tramit":
            fid, f, mod_n = None, None, None
        evidence = self._evidence(f) if f else ""
        verified = True
        if text and f:
            unsupported = _numbers(text) - _numbers(evidence) - {"012", "112", "1", "2"}
            if unsupported:
                verified = False
        if accio == "respondre" and not f:
            accio = "preguntar"
        if f and f["kind"] == "tramit" and accio == "respondre":
            end = f["termini"].get("darrer_fi")
            submission = pas == "sollicitar" or re.search(
                r"\b(?:pots?|podeu|pot|ha de|has de)\s+(?:presentar|sollicitar|demanar|emplenar)", fold(text)
            )
            if end and end < date.today().isoformat() and submission:
                text = CLARIFY
                fid, f, mod_n, accio = None, None, None, "preguntar"
        if accio == "derivar" and not f and pages:
            accio = "preguntar"
            text = CLARIFY
        if not text or not verified or (accio == "preguntar" and not text.endswith("?")):
            text = self._fallback(accio, f, mod_n, pas)

        card = self._card(f, mod_n, pas, message) if f and accio != "preguntar" else None
        if accio == "derivar" and not f:
            card = self._card(self.by_id["S-012"], None, "informacio")
        if f and accio == "respondre" and f["kind"] == "tramit":
            session.active, session.modalitat = fid, mod_n
        elif accio in {"preguntar", "derivar"}:
            session.active, session.modalitat = None, None
        return {"accio": accio, "fitxa": fid, "modalitat": mod_n, "pas": pas, "text": text,
                "verified": verified, "card": card, "chips": [], "raw": d}

    def _evidence(self, f):
        parts = [f.get("titol", ""), f.get("que_es", ""), f.get("a_qui", "")]
        for m in f.get("modalitats", []):
            parts += [m["titol"], m["requisits"], m["documentacio"], m["terminis"], m["taxes"]]
            for p in m["passos"]:
                parts += [p["descripcio"], p["avis"]] + [c.get("text", "") for c in p["canals"].values()]
        return " ".join(x for x in parts if x)

    def _fallback(self, accio, f, mod_n, pas):
        if accio == "preguntar":
            return CLARIFY
        if accio == "derivar" or not f:
            if f and f["kind"] == "altra_admin":
                return f"Aquesta gestió no és de la Generalitat: {clip(f['que_es'], 220)}"
            return "No he trobat cap tràmit de la Generalitat que hi encaixi. Si vols, et puc passar amb el 012, l'atenció ciutadana de la Generalitat."
        if f["kind"] != "tramit":
            return clip(f["que_es"], 260)
        m = next((m for m in f["modalitats"] if m["n"] == mod_n), None)
        step = next((p for p in (m["passos"] if m else []) if p["tipus"] == pas), None)
        if step and step["descripcio"]:
            return f"{f['titol']}. {clip(step['descripcio'], 240)}"
        if pas == "documentacio" and m and m["documentacio"]:
            return f"Per a {m['titol'].lower()} et demanaran: {clip(m['documentacio'], 240)}"
        if pas == "requisits" and m and m["requisits"]:
            return f"Els requisits són: {clip(m['requisits'], 240)}"
        return f"El tràmit que et correspon és «{f['titol']}». {clip(f['que_es'], 200)}"

    def _card(self, f, mod_n, pas, message=""):
        card = {"id": f["id"], "kind": f["kind"], "titol": f["titol"], "url": f.get("url"),
                "que_es": clip(f.get("que_es", ""), 300)}
        action = _pick_action(f, message)
        if action:
            card["url_tramitar"], card["url_tramitar_titol"] = action["url"], action["titol"]
        if f["kind"] == "altra_admin":
            card["administracio"] = f["administracio"]
            if f["id"] in ("A-PADRO", "A-AJUNT") and message:
                auth = _find_local_authority(message)
                if auth:
                    card["administracio"] = auth.get("nom_complert") or card["administracio"]
                    proc = find_municipal_procedure(auth, message)
                    if proc:
                        card["url"] = proc["url"]
                        if proc["exact"]:
                            card["titol"] = proc["titol"]
                    else:
                        card["url"] = auth.get("web") or auth.get("municat") or card.get("url")
                    details = [x for x in (auth.get("adre_a"), auth.get("telefon"), auth.get("horari")) if x]
                    if details:
                        card["que_es"] = f"{card['que_es']} ({' · '.join(details)})"
            return card
        if f["kind"] == "servei" or not f["modalitats"]:
            return card
        m = next((m for m in f["modalitats"] if m["n"] == mod_n), f["modalitats"][0])
        card.update({"modalitat": m["titol"], "pas": pas, "terminis": m["terminis"], "taxes": m["taxes"],
                     "termini": f["termini"], "organisme": f.get("organisme")})
        step = next((p for p in m["passos"] if p["tipus"] == pas), None)
        if pas in ("documentacio", "sollicitar", "aportar"):
            card["documentacio"] = m["documentacio"]
        if pas in ("requisits", "sollicitar", "informacio"):
            card["requisits"] = m["requisits"]
        target = step or (m["passos"][0] if pas == "sollicitar" and m["passos"] else None)
        if target:
            card["pas_detall"] = {"titol": target["titol"], "descripcio": target["descripcio"],
                                  "canals": target["canals"], "terminis": target["terminis"]}
        # Always offer the button that starts the procedure online, even when the citizen asked about
        # documents or requirements: the step's own link first, then the modalitat's first online step.
        web = (target or {}).get("canals", {}).get("internet", {}).get("url") if target else None
        if not web and pas in ("documentacio", "requisits", "informacio", "terminis", "sollicitar"):
            first = next((p for p in m["passos"] if p["canals"].get("internet", {}).get("url")), None)
            web = first["canals"]["internet"]["url"] if first else None
        if web:
            card["url_tramitar"] = direct(web)
            hit = entry(web)
            if hit:
                card["url_tramitar_titol"] = hit.get("titol")
                card["alternatives"] = hit.get("alternatives", [])
        if pas == "estat" and not (step and step["descripcio"]):
            card["url_estat"] = self.by_id["S-ESTAT"]["url"]
        return card
