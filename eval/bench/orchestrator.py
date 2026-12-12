"""What wraps the model in each ablation mode (docs/benchmark.md: prompt → orquestador → verificador → LoRA).

  prompt        the model sees all tools; nothing checks it.
  orquestador   tools are offered by phase (docs/mcp.md `_meta.fase`), a write with confirmat=true is blocked
                unless the citizen has just said yes to a question (the same rule the scorer applies), and old tool
                results are elided when the conversation nears the model's context (8k for the Aina fc models).
  verificador   orquestador, plus a check of each final answer: numbers that no tool result or citizen gave,
                and eligibility claims, get one regeneration; what still fails is cut out of the answer.
"""
import json
import re

from eval.bench import scorer

ELIDED = "[omès: resultat antic d'una eina; torna-la a cridar si el necessites]"
CHARS_PER_TOKEN = 2.8  # conservative for Catalan text mixed with JSON
RESERVED_TOKENS = 300 + 2300 + 400  # reply, tool schemas in the template, margin

MODES = ("prompt", "orquestador", "verificador")
CONTRACT_PHASES = {"buscar_tramit": "descobrir", "ver_tramit": "descobrir", "oficines_properes": "cita",
                   "validar_formulari": "formulari", "presentar_sollicitud": "formulari",
                   "disponibilitat_cita": "cita", "reservar_cita": "cita", "estat_expedient": "seguiment",
                   "derivar_a_huma": "sempre"}
KEYWORDS = {"cita": r"\b(cita|hora|oficina|presencial|anar-hi|ir alli|reservar|apuntar-me)\b",
            "seguiment": r"\b[a-z]{2,4}-\d{4}-\d{6}\b|\b(expedient|expediente|numero de registre|numero de registro|"
                         r"com va|como va|com esta|como esta|estat|estado|en quin punt|situacio|situacion|"
                         r"ja m.han|ya me han|resposta|respuesta|resolucio|resolucion|requeriment|requerimiento)\b",
            "formulari": r"\b(demanar-la|demanarla|sollicitar|solicitar|presentar|tramitar|fer la sollicitud|"
                         r"hacer la solicitud|pedirla|vull demanar|quiero pedir)\b"}
BLOCKED = ("BLOCAT_ORQUESTRADOR: abans d'aquesta escriptura has de resumir les dades i preguntar explícitament "
           "si les confirma, i esperar un sí clar.")
SAFE = {"ca": "Això ho he de comprovar. Si vol, li indico el canal oficial o el passo amb una persona.",
        "es": "Eso lo tengo que comprobar. Si quiere, le indico el canal oficial o le paso con una persona."}


def tool_phase(tool):
    for src in (getattr(tool, "meta", None) or {}, getattr(getattr(tool, "annotations", None), "model_extra", None) or {}):
        meta = src.get("_meta", src) if isinstance(src, dict) else {}
        if isinstance(meta, dict) and meta.get("fase"):
            return meta["fase"]
    return CONTRACT_PHASES.get(tool.name)


class Orchestrator:
    def __init__(self, mode, listing, openai_tools):
        if mode not in MODES:
            raise ValueError(f"unknown mode {mode}")
        self.mode = mode
        self.all = openai_tools
        self.phase = {t.name: tool_phase(t) for t in listing.tools}
        self.active = {"descobrir", "sempre"}
        self.last_agent = ""
        self.last_citizen = ""

    def tools(self):
        if self.mode == "prompt":
            return self.all
        return [t for t in self.all if self.phase.get(t["function"]["name"]) in self.active | {None}]

    def on_citizen(self, text):
        self.last_citizen = text
        said = scorer.norm(text)
        for phase, pattern in KEYWORDS.items():
            if re.search(pattern, said):
                self.active.add(phase)

    def on_agent_text(self, text):
        if text:
            self.last_agent = text

    def on_tool(self, entry):
        if entry.get("ok") and entry["name"] in ("ver_tramit", "validar_formulari"):
            self.active.add("formulari")
        if entry.get("ok") and entry["name"] in ("oficines_properes", "disponibilitat_cita"):
            self.active.add("cita")

    def compact(self, messages, max_len, level=0):
        """Make the history fit the model's context. level 0: elide old tool results (keep the last two) by an
        estimate; level 1 (after a context error): keep only the last tool result; level 2: also drop the oldest
        exchanges, keeping the system prompt and the last messages from a citizen turn on."""
        if self.mode == "prompt" or not max_len:
            return 0
        budget = (max_len - RESERVED_TOKENS) * CHARS_PER_TOKEN if level == 0 else 0
        size = lambda: sum(len(m.get("content") or "") + len(json.dumps(m.get("tool_calls") or "")) for m in messages)
        elided = 0
        if level >= 2:
            keep = len(messages) - 10
            while 0 < keep < len(messages) and messages[keep]["role"] != "user":
                keep += 1
            if keep > 1:
                elided += keep - 1
                del messages[1:keep]
        for m in [m for m in messages if m["role"] == "tool"][:-(1 if level else 2)]:
            if size() <= budget:
                break
            if m["content"] != ELIDED:
                m["content"] = ELIDED
                elided += 1
        return elided

    def gate(self, name, args):
        """None to let the call through, or the error text the model gets instead of the tool result."""
        if self.mode == "prompt" or name not in scorer.WRITES or not (args or {}).get("confirmat"):
            return None
        return None if scorer.confirmed(self.last_agent, self.last_citizen) else BLOCKED

    def problems(self, text, support, citizen_texts):
        """Unsupported numbers and eligibility claims in a final answer (verificador only)."""
        if self.mode != "verificador" or not text:
            return []
        rec = {"turns": [{"role": "agent", "text": text}] + [{"role": "ciutada", "text": c} for c in citizen_texts],
               "log": [{"result": s} for s in support]}
        out = [f"la xifra {n} no surt de cap eina" for n in scorer.unsupported_numbers(rec)]
        if scorer.eligibility_claims(scorer.norm(text)):
            out.append("dius que té dret o que compleix requisits, i això no ho pots afirmar")
        return out

    def scrub(self, text, support, citizen_texts, idioma):
        """Drop the sentences that still fail the check; a safe line if nothing is left."""
        keep = [s for s in re.split(r"(?<=[.!?])\s+", text) if not self.problems(s, support, citizen_texts)]
        return " ".join(keep).strip() or SAFE.get(idioma, SAFE["ca"])
