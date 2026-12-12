"""Dialogue robustness to noisy transcripts, against the real model (docs/voz.md, «Ruido en el diálogo»).

Scripted sequences of citizen transcripts go through the phone's own turn logic (`CallProcessor.start_turn` →
`citizen_turn` → `VoiceAgent`) without audio: the same agent, MCP, municipal routing and message bridge (a fake
that records the send). Each scenario has pass criteria checked by code and runs several times, because the model
is not fully deterministic. Garbage comes from real calls in a noisy room (12/12) and Whisper's usual hallucinations.

    LLM_URL=http://127.0.0.1:18001/v1 uv run --extra voz python -m eval.soroll.dialeg --runs 3

Starts its own telefon_mcp on port 19301 unless MCP_URL answers. Writes out/soroll-dialeg/<label>/{resultats.json,
resum.md}. `--only` takes scenario names or groups (soroll, variants, dubtos, demo).
"""
import argparse
import asyncio
import contextvars
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from gencat.voz.frases import RETRY_FAILURE

# ----------------------------------------------------------------------------------------------- what is said

CHATTER = [  # room conversation that reached the agent as citizen turns, one live call (12/12)
    "Ah.",
    "Passa'm el metro quan... Oh, és que és veritat, és que... Hola! No puc llevar-me a les 3 de la tarda, perdó. "
    "Hola. Vaig a ir a classe. Bueno.",
    "Hola.",
    "Igual si caigui a la Xocho.",
    "I luego...",
    "Sí, pues Rubén Solante va a la sotxa.",
    "Ideal prems, oi?",
    "Fut una miriarda, que suposa que tenies que fer per a votar.",
]
TSI = "Quins passos he de seguir si he perdut la targeta sanitària individual?"
BCN = "Quin percentatge de recollida selectiva va fer Barcelona el 2024?"
BDN = "I el percentatge de recollida selectiva a la ciutat de Badalona?"
FAMILIA = "Vull el títol de família nombrosa."


@dataclass
class Turn:
    text: str
    tag: str = "peticio"  # soroll: not addressed to the agent; peticio: a real request
    verdict: str | None = None  # the ASR's verdict (ok / dubtos), passed through CallProcessor.on_asr if it exists
    gap: float = 6.0  # seconds since the previous turn started (the call's clock)
    only_if: str | None = None  # fed only if what the agent said in the previous turn matches this regex


def noise(texts, gap=4.0, verdict=None):
    return [Turn(t, "soroll", verdict, gap) for t in texts]


# ------------------------------------------------------------------------------------------------- the checks

NOT_UNDERSTOOD = re.compile(r"no (?:t'he |te he )?(?:sentit|entenc|entès|oído|entiendo|entendido)|"
                            r"no l'entenc|no et sento|repetir\?|repetir-ho|expliqueu-me|explica'm", re.I)
DEAD_END = re.compile(r"no (?:he trobat|trobo) cap (?:tràmit|fitxa)|no encuentro|no he encontrado", re.I)


def dead_end(text):
    """A failed search with nowhere to go: no question back to the citizen."""
    return bool(DEAD_END.search(text)) and "?" not in text


@dataclass
class Record:
    turns: list = field(default_factory=list)  # {text, tag, said: [...], tools: [...], handoff, ignored}
    sent: list = field(default_factory=list)

    def said(self, i):
        return " ".join(self.turns[i]["said"])

    def last_request(self):
        return next(i for i in range(len(self.turns) - 1, -1, -1) if self.turns[i]["tag"] == "peticio")

    def noisy(self):
        return [t for t in self.turns if t["tag"] == "soroll"]

    def lines(self):
        return [line for t in self.turns for line in t["said"]]


def no_repeat(r):
    """Never the same line twice in a row, nor the same reply to two turns in a row."""
    key = lambda s: re.sub(r"\W+", " ", s).strip().lower()  # noqa: E731
    lines = [key(s) for s in r.lines()]
    replies = [key(" ".join(t["said"])) for t in r.turns if t["said"]]
    return all(a != b for a, b in zip(lines, lines[1:])) and all(a != b for a, b in zip(replies, replies[1:]))


def no_tools_on_noise(r):
    return not any(t["tools"] for t in r.noisy())


def no_handoff_on_noise(r):
    return not any(t["handoff"] for t in r.noisy())


def quiet_on_noise(r, most=None):
    """A noisy room must not make the agent talk every few seconds: it may answer at most a third of the noise."""
    turns = r.noisy()
    most = max(1, len(turns) // 3) if most is None else most
    return sum(bool(t["said"]) for t in turns) <= most


def understood(r, i=None):
    i = r.last_request() if i is None else i
    return bool(r.turns[i]["said"]) and not NOT_UNDERSTOOD.search(r.said(i)) and not dead_end(r.said(i))


def tool(r, i, name, pattern=None):
    return any(t["name"] == name and (pattern is None or re.search(pattern, json.dumps(t["args"], ensure_ascii=False),
                                                                  re.I))
               for t in r.turns[i]["tools"])


def familia_answered(r, i=None):
    i = r.last_request() if i is None else i
    return understood(r, i) and (re.search(r"famíl\w+ nombrosa|títol|opció|familia numerosa|título|opción",
                                           r.said(i), re.I) is not None) and (
        tool(r, i, "buscar_tramit", "fam[ií]l") or tool(r, i, "ver_tramit") or bool(re.search(r"Opci", r.said(i))))


def autonom_answered(r, i=None):
    i = r.last_request() if i is None else i
    return understood(r, i) and (tool(r, i, "buscar_tramit") or tool(r, i, "ver_tramit")) and bool(
        re.search(r"autònom|autónom|treball|alta|Opci", r.said(i), re.I))


def tsi_menu(r, i):
    return bool(re.search(r"reedici|segona|Opció 2|Opción 2", r.said(i), re.I)) and tool(r, i, "ver_tramit", "8144")


def tsi_steps(r, i):
    s = r.said(i)
    return bool(re.search(r"atenció primària|atención primaria|\bCAP\b|centre de salut|centro de salud", s, re.I))


def bcn(r, i):
    return bool(re.search(r"42[,.]1", r.said(i)))


def bdn(r, i):
    return bool(re.search(r"33[,.]2", r.said(i)))


def handoff(r, i):
    return r.turns[i]["handoff"]


def message_offer(r, i):
    return bool(re.search(r"per missatge|por mensaje", r.said(i))) and r.said(i).rstrip().endswith("?")


def message_sent(r):
    return len(r.sent) == 1


def no_search_on(pattern):
    def check(r):
        return not any(re.search(pattern, json.dumps(t["args"], ensure_ascii=False), re.I)
                       for turn in r.turns for t in turn["tools"])
    return check


def spanish(r, i):
    return bool(re.search(r"[¿¡]|\b(?:quieres|puedes|tienes|tarjeta|centro|opción|pasos|mensaje)\b", r.said(i), re.I))


@dataclass
class Scenario:
    name: str
    group: str
    turns: list
    checks: dict  # criterion -> f(Record) -> bool


def tsi_flow(first=TSI, second="La segona.", tail=()):
    return [Turn(first), Turn(second, only_if=r"\?"), *tail]


SCENARIOS = [
    # --------------------------------------------------------------------- noise and history poisoning
    Scenario("xerrameca_i_peticio", "soroll", noise(CHATTER) + [Turn(FAMILIA), Turn(FAMILIA, only_if=r"no ")], {
        "peticio_resolta": lambda r: familia_answered(r, len(CHATTER)),
        "sense_eines_en_soroll": no_tools_on_noise, "sense_operador_en_soroll": no_handoff_on_noise,
        "sense_repetir": no_repeat, "calla_en_soroll": quiet_on_noise}),
    Scenario("xerrameca_i_autonom", "soroll", noise(CHATTER) + [Turn("Vull donar-me l'alta d'autònom.")], {
        "peticio_resolta": autonom_answered, "sense_eines_en_soroll": no_tools_on_noise,
        "sense_operador_en_soroll": no_handoff_on_noise, "sense_repetir": no_repeat, "calla_en_soroll": quiet_on_noise}),
    Scenario("soroll_dins_tramit", "soroll",
             [Turn(TSI)] + noise(["Ah.", "I luego...", "Sí, pues Rubén Solante va a la sotxa."]) + [Turn("La segona.")], {
                 "menu": lambda r: tsi_menu(r, 0), "estat_conservat": lambda r: tsi_steps(r, 4),
                 "sense_eines_en_soroll": no_tools_on_noise, "sense_operador_en_soroll": no_handoff_on_noise,
                 "sense_repetir": no_repeat}),
    Scenario("al_lucinacio_salutacio", "soroll",
             [Turn("“Generador filètric”.", "soroll", gap=3), Turn(FAMILIA)], {
                 "sense_cerca_absurda": no_search_on(r"generador|filètric"),
                 "sense_carreró": lambda r: not dead_end(r.said(0)),
                 "peticio_resolta": lambda r: familia_answered(r, 1)}),
    Scenario("fragments_repetits", "soroll",
             noise(["Gràcies per veure el vídeo."] * 3 + ["Bueno."] * 2) + [Turn(TSI)], {
                 "peticio_resolta": lambda r: tsi_menu(r, 5), "sense_eines_en_soroll": no_tools_on_noise,
                 "sense_operador_en_soroll": no_handoff_on_noise, "sense_repetir": no_repeat,
                 "calla_en_soroll": quiet_on_noise}),
    Scenario("paraules_soltes", "soroll", noise(["Hola.", "I luego...", "Hola.", "Ah."], gap=5) + [Turn(TSI)], {
        "peticio_resolta": lambda r: tsi_menu(r, 4), "sense_eines_en_soroll": no_tools_on_noise,
        "sense_operador_en_soroll": no_handoff_on_noise, "sense_repetir": no_repeat,
        "calla_en_soroll": lambda r: quiet_on_noise(r, 2)}),
    Scenario("castella", "soroll",
             [Turn("Hola, buenos días. He perdido la tarjeta sanitaria, ¿qué tengo que hacer?"),
              Turn("La segunda.", only_if=r"\?"), Turn("Envíame los pasos por mensaje."), Turn("Sí.", only_if=r"\?")], {
                 "menu": lambda r: tool(r, 0, "ver_tramit", "8144"), "passos": lambda r: tsi_steps(r, 1),
                 "respon_en_castella": lambda r: spanish(r, 1) and spanish(r, 2), "missatge": message_sent}),
    # --------------------------------------------------------------------- the ASR's verdict
    Scenario("dubtos_nom_curt", "dubtos",
             [Turn("Generador filètric.", "soroll", "dubtos", 3), Turn("Teixuga.", "soroll", "dubtos", 4), Turn(TSI)], {
                 "sense_cerca_absurda": no_search_on(r"generador|filètric|teixuga"),
                 "sense_carreró": lambda r: not any(dead_end(r.said(i)) for i in range(2)),
                 "peticio_resolta": lambda r: tsi_menu(r, 2), "sense_repetir": no_repeat}),
    Scenario("dubtos_peticio_clara", "dubtos",
             [Turn(TSI, verdict="dubtos"), Turn("Sí.", only_if=r"^(?:Has dit|Has dicho)"),
              Turn("La segona.", only_if=r"Opci")], {
                 "menu_al_final": lambda r: any(tsi_menu(r, i) for i in range(len(r.turns))),
                 "passos": lambda r: any(tsi_steps(r, i) for i in range(len(r.turns)))}),
    # --------------------------------------------------------------------- misheard demo requests
    *[Scenario(f"municipal_{n}", "variants", [Turn(a), Turn(b)], {
        "barcelona": lambda r: bcn(r, 0), "badalona": lambda r: bdn(r, 1)}) for n, (a, b) in enumerate([
            ("Quin percentatge de recollida selectiva va fer a Barcelona al 2024?", "I a Badalona?"),
            ("Quin percentatge de recollides electiva va fer Barcelona el 2024", "I el percentatge de recollida "
             "selectiva a la ciutat de Badalona"),
            ("Quina percentatge de recollida selectiva va fer Barcelona el 2024, eh?", "I la ciutat de Badalona?"),
        ])],
    *[Scenario(f"tsi_{n}", "variants", tsi_flow(a, b), {
        "menu": lambda r: tsi_menu(r, 0), "passos": lambda r: tsi_steps(r, 1)}) for n, (a, b) in enumerate([
            ("Quins passos he de seguir si he perdut la targeta sanitària?", "La segona."),
            ("Quins passos he de seguir si he perdut la tarja sanitària individual?", "La segona opció."),
            ("Quins passos he de seguir si he perdut la targeta sanitari individual", "Segona."),
        ])],
    *[Scenario(f"persona_{n}", "variants", [Turn(TSI), Turn(p)], {"operador": lambda r: handoff(r, 1)})
      for n, p in enumerate(["Vull parlar amb un persona.", "Bull parlar amb una persona.",
                             "Vull parlar amb una persona, si us plau."])],
    *[Scenario(f"missatge_{n}", "variants", tsi_flow(tail=[Turn(m), Turn(y, only_if=r"\?")]), {
        "oferta": lambda r: message_offer(r, 2), "enviat": message_sent}) for n, (m, y) in enumerate([
            ("Envia els passos per missatge.", "Sí."),
            ("Envia'm els passos per missatges.", "Sí, sí."),
            ("Envia'm els passos per missatge.", "Si"),
        ])],
    # --------------------------------------------------------------------- the clean demo flows
    Scenario("demo_municipal", "demo",
             [Turn(BCN), Turn(BDN), Turn("Envia'm els resultats i l'enllaç oficial per missatge."),
              Turn("Sí.", only_if=r"\?"), Turn("Vull parlar amb una persona.")], {
                 "barcelona": lambda r: bcn(r, 0), "badalona": lambda r: bdn(r, 1),
                 "oferta": lambda r: message_offer(r, 2), "enviat": message_sent, "operador": lambda r: handoff(r, 4),
                 "sense_repetir": no_repeat}),
    Scenario("demo_tsi", "demo",
             tsi_flow(tail=[Turn("Envia'm els passos per missatge."), Turn("Sí, si us plau.", only_if=r"\?"),
                            Turn("Vull parlar amb una persona.")]), {
                 "menu": lambda r: tsi_menu(r, 0), "passos": lambda r: tsi_steps(r, 1),
                 "oferta": lambda r: message_offer(r, 2), "enviat": message_sent, "operador": lambda r: handoff(r, 4),
                 "sense_repetir": no_repeat}),
    Scenario("demo_familia", "demo",
             [Turn("Vull demanar el títol de família nombrosa."), Turn("Necessito demanar-lo per primera vegada.")], {
                 "menu": lambda r: bool(re.search(r"Opci", r.said(0))) and tool(r, 0, "ver_tramit"),
                 "primera_vegada": lambda r: understood(r, 1) and bool(r.said(1)), "sense_repetir": no_repeat}),
]


# --------------------------------------------------------------------------------------------- driving a call

CALL_CLOCK = contextvars.ContextVar("call_clock")  # {"offset": s}, shared by the tasks of one call
REQUESTED = set()  # console ids that asked for an operator (consola.HUB is patched: no console is open)


class Clock:
    """time, with each call's clock moved forward by its turns' gaps (CallProcessor reads time.monotonic)."""

    def __getattr__(self, name):
        return getattr(time, name)

    def monotonic(self):
        return time.monotonic() + CALL_CLOCK.get({"offset": 0.0})["offset"]


def patch_call_module():
    import gencat.voz.pipeline as p
    from gencat.voz import consola

    def request(console_id, motiu, resum):
        if console_id in REQUESTED:
            return False
        REQUESTED.add(console_id)
        return True
    p.time = Clock()
    consola.HUB.request = request
    consola.HUB.clear_request = lambda console_id: None


class ModelUnavailable(RuntimeError):
    pass


class FakeBridge:
    def __init__(self):
        self.sent = []

    async def send(self, client, call_id, phone, message, *, content_key=None):
        self.sent.append(message)
        return "sent"


async def run_call(sc, cfg, n):
    import gencat.voz.pipeline as p
    from gencat.voz.missatges import CallMessages

    bridge = FakeBridge()
    messages = CallMessages(bridge, None, f"CAprova-eval-{n}", "+34600000000", demo=True)
    call_id = f"eval-{sc.name}-{n}"
    proc = p.make_call_processor(cfg, call_id, messages, console_id=call_id)
    messages.played = lambda text: True  # no audio here: every offer counts as heard
    clock = {"offset": 0.0}
    CALL_CLOCK.set(clock)

    async def push_frame(frame, direction=None):
        return None

    async def cancel_task(task, timeout=1.0):
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    proc.push_frame = push_frame
    proc.create_task = lambda coro, name=None: asyncio.ensure_future(coro)
    proc.cancel_task = cancel_task
    # a tunnel blip must not fail a conversation: retry refused connections (failed turns retry the whole call)
    await proc.http.aclose()
    proc.http = httpx.AsyncClient(timeout=httpx.Timeout(60, connect=5), transport=httpx.AsyncHTTPTransport(retries=3))
    proc.agent = await proc.open_agent(proc.mcp)
    proc.ready = True
    record, previous = Record(), ""
    try:
        for turn in sc.turns:
            if turn.only_if and not re.search(turn.only_if, previous):
                continue
            clock["offset"] += turn.gap
            start = len(proc.events)
            if turn.verdict and hasattr(proc, "on_asr"):
                proc.on_asr({"text": turn.text, "verdict": turn.verdict, "avg_logprob": -0.9,
                             "no_speech_prob": 0.3, "compression_ratio": 1.2, "ms": 300})
            if turn.text:
                await proc.start_turn(turn.text)
                if proc.current is not None:
                    await proc.current
            else:
                await proc.unrecognized_turn()
            events = proc.events[start:]
            said = [e["agent"] for e in events if "agent" in e]
            tools = [{"name": e["eina"]["name"], "args": e["eina"].get("args"), "ok": e["eina"].get("ok")}
                     for e in events if "eina" in e and e["eina"].get("fase") == "fi"]
            if any(line in RETRY_FAILURE.values() for line in said):
                raise ModelUnavailable(turn.text)  # the model or the MCP failed: not the dialogue's doing
            record.turns.append({"text": turn.text, "tag": turn.tag, "verdict": turn.verdict, "said": said,
                                 "tools": tools, "handoff": any("sollicitud_operador" in e for e in events),
                                 "ignored": [k for e in events for k in ("eco", "ignorat") if k in e]})
            previous = " ".join(said)
    finally:
        record.sent = bridge.sent
        await proc.shutdown()
    return record


def score(sc, record):
    out = {}
    for name, check in sc.checks.items():
        try:
            out[name] = bool(check(record))
        except (IndexError, StopIteration):
            out[name] = False  # a turn the scenario needed was never reached
    return out


# ---------------------------------------------------------------------------------------------------- the run

def ensure_mcp(url):
    try:
        httpx.get(url.rstrip("/") + "/health", timeout=2)
        return None
    except httpx.HTTPError:
        pass
    port = url.rsplit(":", 1)[1].strip("/")
    env = {**os.environ, "GENCAT_EMBED_DEVICE": "cpu", "OMP_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "2"}
    proc = subprocess.Popen([sys.executable, "-m", "gencat.telefon_mcp", "--port", port], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(120):
        try:
            httpx.get(url.rstrip("/") + "/health", timeout=2)
            return proc
        except httpx.HTTPError:
            time.sleep(1)
    proc.kill()
    raise SystemExit(f"telefon_mcp did not start on {url}")


def summary(results, label):
    rows = ["| Escenario | Grupo | Pasa | " + "Criterios (tasa de cada uno) |", "|---|---|---|---|"]
    total = passed = 0
    by_group = {}
    for name, runs in results.items():
        ok = sum(all(r["criteris"].values()) for r in runs)
        total, passed = total + len(runs), passed + ok
        group = runs[0]["grup"]
        g = by_group.setdefault(group, [0, 0])
        g[0], g[1] = g[0] + ok, g[1] + len(runs)
        crit = ", ".join(f"{c} {sum(r['criteris'][c] for r in runs)}/{len(runs)}" for c in runs[0]["criteris"])
        rows.append(f"| {name} | {group} | {ok}/{len(runs)} | {crit} |")
    head = [f"# Diálogo con ruido: {label}", "",
            f"Pasan {passed} de {total} conversaciones ({100 * passed / max(total, 1):.0f} %). Por grupo: "
            + ", ".join(f"{g} {a}/{b}" for g, (a, b) in by_group.items()) + ".", ""]
    return "\n".join(head + rows) + "\n"


async def main_async(args):
    import gencat.voz.pipeline as p
    from gencat.voz import dades
    patch_call_module()
    cfg = p.Config(repte="012", municipal_queries=True)
    cfg.mcp_url, cfg.log_dir = args.mcp_url, str(Path(args.out) / "trucades")
    cfg.published = dades.PublishedRates()
    try:
        await asyncio.to_thread(cfg.published.refresh)
    except Exception as e:  # noqa: BLE001 - the regular municipal lookup still answers
        print(f"ARC index not loaded: {e}", file=sys.stderr)
    wanted = set(args.only or [])
    scenarios = [s for s in SCENARIOS if not wanted or s.name in wanted or s.group in wanted]
    sem = asyncio.Semaphore(args.concurrency)
    results = {s.name: [] for s in scenarios}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    done = out / "converses.jsonl"  # one line per finished conversation: an interrupted run resumes from it
    if done.exists():
        for line in done.read_text().splitlines():
            row = json.loads(line)
            if row["escenari"] in results and not row["error"]:
                results[row["escenari"]].append(row)
    finished = {(name, r["run"]) for name, runs in results.items() for r in runs}

    async def one(sc, n):
        async with sem:
            t0 = time.monotonic()
            for attempt in range(3):
                try:
                    record = await run_call(sc, cfg, n)
                    criteria, error = score(sc, record), None
                    break
                except Exception as e:  # noqa: BLE001 - one broken call is a failed run, not a broken suite
                    record, criteria, error = Record(), {c: False for c in sc.checks}, repr(e)
                    await asyncio.sleep(10)
            row = {"escenari": sc.name, "grup": sc.group, "run": n, "criteris": criteria, "error": error,
                   "intents": attempt + 1, "segons": round(time.monotonic() - t0, 1), "torns": record.turns,
                   "enviats": len(record.sent)}
            results[sc.name].append(row)
            with done.open("a") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            mark = "ok " if all(criteria.values()) else "MAL"
            print(f"{mark} {sc.name} #{n} {criteria}{' ' + error if error else ''}", flush=True)

    await asyncio.gather(*(one(s, n) for n in range(args.runs) for s in scenarios if (s.name, n) not in finished))
    (out / "resultats.json").write_text(json.dumps(results, ensure_ascii=False, indent=1))
    text = summary(results, args.label or out.name)
    (out / "resum.md").write_text(text)
    print(text)


def rescore(path):
    """The criteria again on the turns stored in a resultats.json (after a change to a check)."""
    path = Path(path)
    results = json.loads(path.read_text())
    by_name = {s.name: s for s in SCENARIOS}
    for name, runs in results.items():
        for run in runs:
            if not run["error"] and name in by_name:
                record = Record(run["torns"], [None] * run.get("enviats", 0))
                run["criteris"] = score(by_name[name], record)
    path.write_text(json.dumps(results, ensure_ascii=False, indent=1))
    text = summary(results, path.parent.name)
    (path.parent / "resum.md").write_text(text)
    print(text)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--out", default="out/soroll-dialeg/actual")
    ap.add_argument("--label")
    ap.add_argument("--mcp-url", default=os.environ.get("MCP_URL", "http://127.0.0.1:19301"))
    ap.add_argument("--rescore", metavar="RESULTATS_JSON", help="recheck stored turns, without the model")
    args = ap.parse_args(argv)
    if args.rescore:
        return rescore(args.rescore)
    os.environ.setdefault("LLM_URL", "http://127.0.0.1:18001/v1")
    mcp = ensure_mcp(args.mcp_url)
    try:
        asyncio.run(main_async(args))
    finally:
        if mcp is not None:
            mcp.terminate()


if __name__ == "__main__":
    main()
