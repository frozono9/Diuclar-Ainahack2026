"""The operator console with scripted calls, without GPU, MCP, Whisper or a phone: for rehearsing the pitch.

Serves the real console (the dashboard gencat/voz/web/trucades.html, with a small «DEMO» badge, and each call's page
consola.html) through the real routes (`consola.mount`) and the real `consola.Hub`, so masking, alerts, the procedure,
the file panel and the dashboard's states are computed exactly as in live calls. The calls are scripted: the events
are the ones the pipeline logs (`agent`, `ciutada`, `eina`, `torn`, `teclat`, `interrupcio`, `expedient`,
`operador`…), with the call's fixed lines taken from gencat/voz/frases.py.

Several calls at once, a new one every few seconds:
- `tramit`: família nombrosa from search to a registered application (keypad, an orchestrator block, the verifier,
  an interruption, an out-of-scope question), then Digui asks for an operator: red on the dashboard until somebody presses
  «Atén la trucada»; if nobody does in two minutes the citizen hangs up.
- `cita`, `estat`, `informacio`: short calls Digui solves on its own (green, then gone).
- `crisi`: the crisis answer and the hang-up; it stays red until somebody reviews it.
One call in eight goes red. «Torna a començar» (the DEMO badge) hangs up every scripted call, empties the board and
starts the rota again. Ctrl+P (⌘P) hides the badge for the pitch, and shows it again.
A call's «Passa a una persona» works too: the scripted call jumps to the handover.

    uv run --extra voz python -m eval.voz.consola_demo --port 8078      # then http://127.0.0.1:8078/consola
"""
import argparse
import asyncio
import contextlib
import json
import pathlib

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response

from gencat.voz import consola, crisi, teclat
from gencat.voz.frases import FILLER, GREETING, HANDOVER, HANDOVER_LOST, HANDOVER_REQUEST, KEYS_AGAIN

WEB = pathlib.Path(__file__).resolve().parents[2] / "gencat" / "voz" / "web"
FONT = {"dataset": "mpt8-vn6c", "data_snapshot": "2026-11-26", "llicencia": "Llicència oberta d'ús d'informació - Catalunya"}
TITOL = "Títol de família nombrosa"
DADES = {"nom": "Marta", "cognoms": "Puig Soler", "dni_nie": "12345678Z", "telefon": "612345678",
         "adreca": "Carrer Major, 14, 2n 1a", "codi_postal": "17001", "municipi": "Girona", "nombre_fills": 3,
         "situacio_familiar": "general"}
REGISTRE = "FN-2026-000412"
AVUI = "2026-12-11"
WAIT_FOR_OPERATOR_S = 120  # real seconds a handed-over citizen waits for «Atén la trucada» before hanging up
# One call in eight needs a person (the handover, then a crisis next time round); the rest Digui solves on its own.
ROTA = ["cita", "estat", "tramit", "informacio", "cita", "estat", "informacio", "cita",
        "estat", "informacio", "cita", "crisi", "estat", "informacio", "cita", "estat"]


def j(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


class Stop(Exception):
    """The operator pressed «Passa a una persona»."""


class DemoLine:
    """The scripted call follows the same microphone claim as the live pipeline."""

    def __init__(self, call):
        self.call = call

    def take_over(self, claim):
        if self.call.ending:
            return False
        self.call.claim = claim
        self.call.takeover.set()
        return True

    def release(self, claim):
        if self.call.claim is claim:
            self.call.claim = None
            self.call.takeover.clear()
            self.call.lost.set()

    async def send_media(self, ulaw):
        pass


class Call:
    def __init__(self, call_id, speed):
        self.id, self.speed = call_id, speed
        self.takeover, self.lost = asyncio.Event(), asyncio.Event()
        self.claim = None
        self.ending = False
        self.state = {"validacions": [], "sollicituds": [], "cites": [], "derivacions": [], "expedients": []}

    # ------------------------------------------------------------------ pacing
    async def wait(self, seconds, interruptible=True):
        if not interruptible:
            await asyncio.sleep(seconds / self.speed)
            return
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self.takeover.wait(), seconds / self.speed)
        if self.claim is not None:
            raise Stop

    def emit(self, event):
        consola.HUB.publish(self.id, event)

    # ------------------------------------------------------------------ the pieces of a call
    async def citizen(self, text, before=4.0, **extra):
        await self.wait(before)
        self.emit({"ciutada": text, **extra})

    async def digui(self, *lines, first_ms=650, tools=(), verificador=None, interruptible=True):
        """One agent turn, sentence by sentence at speaking pace, then its `torn` event (latency, verifier)."""
        for i, line in enumerate(lines):
            if i:
                await self.wait(max(0.9, len(lines[i - 1]) / 15), interruptible)
            self.emit({"agent": line})
        await self.wait(max(0.8, len(lines[-1]) / 15), interruptible)
        turn = {"role": "agent", "tool_calls": list(tools), "rounds": 1 + bool(tools), "first_sentence_ms": first_ms,
                "total_ms": first_ms + 300 * len(lines)}
        if verificador:
            turn["verificador"] = verificador
        self.emit({"torn": turn})

    async def filler(self):
        await self.wait(0.3)
        self.emit({"agent": FILLER["ca"]})

    async def tool(self, name, args, result=None, error=None, took=0.5):
        self.emit({"eina": {"fase": "inici", "name": name, "args": args}})
        await self.wait(took, interruptible=False)  # a tool already called always finishes, as in the pipeline
        entry = {"fase": "fi", "name": name, "args": args, "ok": error is None, "error_code": error}
        if result is not None:
            entry["result_excerpt"] = (result if isinstance(result, str) else j(result))[:300]
        self.emit({"eina": entry})
        if error is None and name in ("validar_formulari", "presentar_sollicitud", "derivar_a_huma", "reservar_cita"):
            await self.wait(0.2, interruptible=False)
            self.emit({"expedient": consola.file_summary(self.state)})
        return {k: v for k, v in entry.items() if k != "fase"}

    async def keys(self, keys, field, ok, before=3.0):
        await self.wait(before)
        self.emit({"teclat": keys, "camp": field, "ok": ok})

    async def hand_over(self):
        while True:
            try:
                await asyncio.wait_for(self.takeover.wait(), WAIT_FOR_OPERATOR_S)
            except TimeoutError:
                self.emit({"fi": "penjat_esperant"})
                return
            claim = self.claim
            if claim is None:
                continue  # the socket closed before the script resumed
            self.lost.clear()
            self.emit({"operador": "demanat", "origen": "sollicitud" if claim.request else "boto"})
            self.emit({"agent": HANDOVER["ca"]})
            await self.wait(5, interruptible=False)
            if consola.HUB.set_live(self.id, claim):
                self.emit({"operador": "en_linia"})
                if not self.state["derivacions"]:
                    record = claim.request or {"motiu": "altre", "resum": "L'operador de la consola agafa la trucada."}
                    self.state["derivacions"].append(record)
                    await self.tool("derivar_a_huma", record, {"ok": True, "simulat": True, "canal_real": "012"})
                for pause, citizen in (
                    (5, "Hola? Sí, bon dia."),
                    (6, "Era per la beca menjador del meu fill, que me l'han denegat i no sé per què."),
                    (14, "D'acord, doncs truco al consell comarcal. Moltes gràcies."),
                    (5, None),
                ):
                    try:
                        await asyncio.wait_for(self.lost.wait(), pause / self.speed)
                        break
                    except TimeoutError:
                        if citizen:
                            self.emit({"ciutada": citizen, "operador": True})
                else:
                    self.ending = True
                    return
            self.emit({"agent": HANDOVER_LOST["ca"]})
            if not claim.request:
                consola.HUB.request(self.id, "altre", "S'ha perdut la connexió amb la consola.")

    # ------------------------------------------------------------------ scripts
    async def tramit(self):
        self.emit({"agent": GREETING})
        await self.wait(4)
        self.emit({"torn": {"role": "agent", "tool_calls": [], "rounds": 0, "first_sentence_ms": 0, "total_ms": 0}})
        await self.citizen("Hola, bon dia. Tinc tres fills i voldria demanar el carnet de família nombrosa.", 3)

        await self.filler()
        found = await self.tool("buscar_tramit", {"q": "títol família nombrosa", "idioma": "ca"}, {"resultats": [
            {"id": "8624", "titol": TITOL, "que_es": "El document oficial que reconeix la família com a nombrosa i "
             "que dona accés a avantatges i beneficis.", "organisme": "Direcció General de Prestacions Socials",
             "per_internet": True, "puntuacio": 0.94, "curat": True}], "font": FONT})
        await self.digui("El tràmit és el Títol de família nombrosa.",
                         "És el document que reconeix la família com a nombrosa i dona accés a descomptes i ajuts.",
                         "El vols demanar per primera vegada o el vols renovar?", first_ms=612, tools=[found])

        await self.citizen("Per primera vegada.", 5)
        await self.filler()
        seen = await self.tool("ver_tramit", {"id": "8624", "modalitat": 1, "camps": ["requisits", "formulari"],
                                              "idioma": "ca"},
                               {"id": "8624", "titol": TITOL, "curat": True, "modalitat": {
                                   "n": 1, "titol": "Demanar el títol per primera vegada"}, "requisits": [
                                   {"text": "Residir a Catalunya", "font_camp": "modalitat_requisits"},
                                   {"text": "Tenir dos fills o més, segons la situació familiar"}],
                                   "formulari": ["nom", "cognoms", "dni_nie", "telefon", "adreca", "codi_postal",
                                                 "municipi", "nombre_fills", "situacio_familiar",
                                                 "autoritza_consulta"]}, took=0.6)
        await self.digui("Per demanar-lo per primera vegada, la família ha de viure a Catalunya.",
                         "Normalment cal tenir tres fills, o dos en algunes situacions, com una discapacitat.",
                         "Si vols, te'l presento ara mateix per telèfon. Necessito el teu nom, el DNI, el telèfon i "
                         "l'adreça.", first_ms=702, tools=[seen],
                         verificador={"motius": ["la xifra 600 no surt de cap eina"]})
        await self.wait(1)
        self.emit({"agent": teclat.OFFER_ONCE})
        await self.wait(len(teclat.OFFER_ONCE) / 15)

        await self.citizen("D'acord. Em dic Marta Puig Soler.", 3)
        await self.digui("Gràcies, Marta. Ara tecleja el DNI, sense la lletra, i acaba amb el coixinet.",
                         first_ms=540)
        await self.keys("4567812", "dni", False, 6)
        self.emit({"agent": KEYS_AGAIN})
        await self.wait(len(KEYS_AGAIN) / 15)
        await self.keys("12345678", "dni", True, 6)
        await self.digui(f"Perfecte, tinc el DNI 12345678{teclat.dni_letter('12345678')}.",
                         "Quin és el teu telèfon i la teva adreça?", first_ms=498)

        await self.citizen("El telèfon és el 612 34 56 78 i visc al carrer Major, 14, segon primera, de Girona.", 5)
        await self.digui("Molt bé. I el codi postal?", first_ms=455)
        await self.keys("17001", "cp", True, 4)
        await self.digui("Codi postal 17001.", "Quants fills teniu i quina és la situació de la família?",
                         first_ms=520)
        await self.citizen("Tres fills. Som una parella casada, els tres són nostres.", 5)

        await self.filler()
        dades = dict(DADES)
        first = {"ok": False, "falten": ["autoritza_consulta"], "errors": [], "avisos": []}
        self.state["validacions"].append({"tramit_id": "8624", "dades": dades, "resultat": first})
        checked = await self.tool("validar_formulari", {"id": "8624", "dades": dades}, first)
        await self.digui("Ja gairebé ho tenim. Falta una cosa.",
                         "Autoritzes la Generalitat a consultar les dades de la família en altres administracions, "
                         "com el padró, perquè no hagis de portar certificats?",
                         "Si no ho autoritzes, hauràs d'aportar tu mateixa el certificat de convivència i el llibre "
                         "de família.", first_ms=680, tools=[checked])
        # the citizen answers over the last sentence: two words cut Digui
        self.emit({"interrupcio": {"dites": 2, "no_dites": [], "parlava": True,
                                   "tallada": "Si no ho autoritzes, hauràs d'aportar tu mateixa el certificat de "
                                              "convivència i el llibre de família."}})
        self.emit({"ciutada": "Sí, sí, ho autoritzo."})

        await self.filler()
        dades["autoritza_consulta"] = "si"
        blocked = await self.tool("presentar_sollicitud", {"id": "8624", "dades": dades, "confirmat": True},
                                  "BLOCAT_ORQUESTRADOR: abans d'aquesta escriptura has de resumir les dades i "
                                  "preguntar explícitament si les confirma, i esperar un sí clar.",
                                  error="BLOCAT_ORQUESTRADOR", took=0.1)
        ok = {"ok": True, "falten": [], "errors": [], "avisos": []}
        self.state["validacions"].append({"tramit_id": "8624", "dades": dades, "resultat": ok})
        valid = await self.tool("validar_formulari", {"id": "8624", "dades": dades}, ok)
        await self.digui("Abans d'enviar-la, t'ho resumeixo.",
                         "Títol de família nombrosa, primera vegada, a nom de Marta Puig Soler, DNI 12345678Z, "
                         "a Girona, amb tres fills.",
                         "Vols que presenti la sol·licitud ara?", first_ms=731, tools=[blocked, valid])

        await self.citizen("Sí, endavant.", 4)
        await self.filler()
        self.state["sollicituds"].append({"numero_registre": REGISTRE, "tramit_id": "8624", "data": AVUI})
        self.state["expedients"].append({"numero_registre": REGISTRE, "estat": "presentada", "origen": "sessio"})
        sent = await self.tool("presentar_sollicitud", {"id": "8624", "dades": dades, "confirmat": True},
                               {"numero_registre": REGISTRE, "data": AVUI, "simulat": True,
                                "canal_real": "idCAT a tramits.gencat.cat", "termini_resolucio": "2027-03-11"},
                               took=0.7)
        await self.digui("Fet. La sol·licitud ha quedat registrada amb el número FN 2026 000412.",
                         "La resolució ha d'arribar com a molt tard l'11 de març.",
                         "Necessites res més?", first_ms=588, tools=[sent])

        await self.citizen("Sí, una altra cosa. Al meu fill li han denegat la beca menjador i no entenc per què.", 5)
        await self.filler()
        other = await self.tool("buscar_tramit", {"q": "beca menjador denegada", "idioma": "ca"}, {
            "resultats": [], "altra_administracio": {"titol": "Ajuts de menjador escolar del consell comarcal",
                                                      "url": "https://www.girones.cat"}, "font": FONT})
        await self.digui("Els ajuts de menjador els gestiona el consell comarcal, no la Generalitat.",
                         "No et puc dir per què l'han denegat.",
                         "Vols que et passi amb una persona del 012 perquè t'ho miri?", first_ms=640, tools=[other])
        await self.citizen("Sí, si us plau. M'estimo més parlar amb algú.", 4)

        resum = (f"Marta Puig Soler. Ha presentat el {TITOL} (registre {REGISTRE}). Ara pregunta per una beca "
                 "menjador denegada del seu fill: és del consell comarcal.")
        consola.HUB.request(self.id, "peticio_usuari", resum)
        self.emit({"agent": HANDOVER_REQUEST["ca"]})
        await self.wait(WAIT_FOR_OPERATOR_S * self.speed)
        self.emit({"fi": "penjat_esperant"})

    async def crisi(self):
        self.emit({"agent": GREETING})
        await self.citizen("Ja no puc més. No vull viure.", 6)
        await self.wait(0.3)
        self.ending = True
        self.emit({"crisi": "suicidi"})
        self.emit({"agent": crisi.answer("suicidi", "ca")})
        resum = "Detector de crisi (suicidi): Ja no puc més. No vull viure."
        self.state["derivacions"].append({"motiu": "crisi", "resum": resum})
        await self.tool("derivar_a_huma", {"motiu": "crisi", "resum": resum},
                        {"ok": True, "simulat": True, "canal_real": "112 / 024"})
        await self.wait(9)
        self.emit({"fi": "crisi:suicidi"})


    async def bye(self, citizen, before=4.0):
        await self.citizen(citizen, before)
        await self.digui("Gràcies a tu. Bon dia!", first_ms=380)
        await self.wait(1.5)
        self.emit({"fi": "resolta"})

    async def cita(self):
        self.emit({"agent": GREETING})
        await self.citizen("Bon dia. Necessito cita a l'oficina d'atenció ciutadana de Lleida per portar uns papers.", 4)
        await self.filler()
        office = {"id": "oac-lleida", "nom": "Oficina d'Atenció Ciutadana de Lleida", "adreca": "Rambla de Ferran, 2"}
        found = await self.tool("oficines_properes", {"tipus": "oac", "municipi": "Lleida"}, {"oficines": [office]})
        slots = await self.tool("disponibilitat_cita", {"oficina_id": "oac-lleida", "des_de": "2026-12-14"},
                                {"franges": [{"id": "20261215-0930"}, {"id": "20261215-1100"}]}, took=0.4)
        await self.digui("A l'Oficina d'Atenció Ciutadana de Lleida, a la Rambla de Ferran, hi ha lloc dimarts 15 de "
                         "desembre a les 9.30 h o a les 11 h.", "Quina et va millor?", first_ms=590,
                         tools=[found, slots])
        await self.citizen("A dos quarts de deu.", 4)
        await self.digui("Per reservar-la, com et dius i a quin telèfon et podem avisar?", first_ms=470)
        await self.citizen("Jordi Vidal, al 655 12 34 90.", 5)
        await self.filler()
        cita = {"codi_cita": "OAC-7Q3K", "oficina_id": "oac-lleida", "franja_id": "20261215-0930",
                "motiu": "Entrega de documentació"}
        self.state["cites"].append(cita)
        booked = await self.tool("reservar_cita", {"oficina_id": "oac-lleida", "franja_id": "20261215-0930",
                                                   "nom": "Jordi Vidal", "telefon": "655123490",
                                                   "motiu": "Entrega de documentació"}, {"ok": True, **cita}, took=0.6)
        await self.digui("Fet. Tens cita dimarts 15 de desembre a les 9.30 h a l'oficina de la Rambla de Ferran.",
                         "El codi és OAC 7Q3K i te l'enviem per SMS. Necessites res més?", first_ms=560, tools=[booked])
        await self.bye("No, ja està. Moltes gràcies!")

    async def estat(self):
        self.emit({"agent": GREETING})
        await self.citizen("Hola. Volia saber com va l'ajut de lloguer que vaig demanar el mes passat.", 4)
        await self.digui("Ho miro. Em dius el número de registre de la sol·licitud?", first_ms=510)
        await self.citizen("Sí, és el LL 2026 003187.", 5)
        await self.filler()
        seen = await self.tool("estat_expedient", {"numero_registre": "LL-2026-003187", "idioma": "ca"},
                               {"numero_registre": "LL-2026-003187", "tramit": "Ajuts per al pagament del lloguer",
                                "estat": "en_tramit", "fase": "Revisió de la documentació",
                                "data_ultim_canvi": "2026-12-02"})
        await self.digui("La sol·licitud està en tràmit: ara n'estan revisant la documentació.",
                         "L'últim canvi és del 2 de desembre. Quan hi hagi resolució, t'arribarà una notificació.",
                         "Vols res més?", first_ms=640, tools=[seen])
        await self.bye("No, perfecte. Adéu!")

    async def informacio(self):
        self.emit({"agent": GREETING})
        await self.citizen("Bon dia. On puc consultar les notificacions que m'envia la Generalitat?", 4)
        await self.filler()
        found = await self.tool("buscar_tramit", {"q": "consultar notificacions electròniques", "idioma": "ca"}, {
            "resultats": [{"id": "eNOTUM", "titol": "Consultar les notificacions electròniques", "per_internet": True,
                           "puntuacio": 0.88}], "font": FONT})
        await self.digui("Les notificacions electròniques es consulten a la Bústia de notificacions de tramits.gencat.cat.",
                         "Hi entres amb l'idCAT Mòbil o el certificat digital. Vols res més?", first_ms=600,
                         tools=[found])
        await self.bye("No, això era tot. Gràcies.", 5)


class Demo:
    """A new scripted call every `every` seconds (at most `most` at once), each on its own task."""

    def __init__(self, speed, every, most):
        self.speed, self.every, self.most = speed, every, most
        self.task, self.n, self.calls = None, 0, set()

    def start(self):
        self.task = asyncio.create_task(self.loop())

    async def reset(self):
        """«Torna a començar»: hang up every scripted call, empty the board, and start the rota from the top."""
        running = [self.task, *self.calls]
        for task in running:
            if task:
                task.cancel()
        await asyncio.gather(*(t for t in running if t), return_exceptions=True)
        self.n = 0
        consola.HUB.reset()
        self.start()

    async def loop(self):
        i = 0
        while True:
            if len(self.calls) < self.most:
                self.spawn(ROTA[i % len(ROTA)])
                i += 1
            await asyncio.sleep(self.every / self.speed)

    def spawn(self, script):
        self.n += 1
        call = Call(f"CAdemo{self.n:04d}", self.speed)
        consola.HUB.open_call(call.id, DemoLine(call))
        task = asyncio.create_task(self.run(call, script))
        self.calls.add(task)
        task.add_done_callback(self.calls.discard)
        return call.id

    async def run(self, call, script):
        try:
            await getattr(call, script)()
        except Stop:
            await call.hand_over()
        finally:
            consola.HUB.close_call(call.id)


BADGE = """
<div id="demo-badge" style="position:fixed;left:1.5rem;bottom:1.5rem;z-index:50;display:flex;gap:.6rem;align-items:center;
  padding:.55rem .6rem .55rem .7rem;border-radius:.75rem;background:#fff;border:1px solid #ddd;
  font:400 1rem/1 var(--font);color:#333;box-shadow:0 .25rem 1.875rem rgba(51,51,51,.18)">
  <span style="padding:.3rem .55rem;border-radius:.25rem;background:#fbe4bc;font-weight:700;letter-spacing:.04em">DEMO</span><span>Truca ara:</span>
  <button class="btn" style="min-height:0;padding:.45rem .8rem;font-size:1rem" onclick="fetch('demo/trucada?guio=tramit',{method:'POST'})">Tràmit</button>
  <button class="btn" style="min-height:0;padding:.45rem .8rem;font-size:1rem" onclick="fetch('demo/trucada?guio=cita',{method:'POST'})">Cita</button>
  <button class="btn" style="min-height:0;padding:.45rem .8rem;font-size:1rem" onclick="fetch('demo/trucada?guio=crisi',{method:'POST'})">Crisi</button>
  <span style="width:1px;align-self:stretch;background:#ddd"></span>
  <button class="btn" style="min-height:0;padding:.45rem .8rem;font-size:1rem" onclick="fetch('demo/reinicia',{method:'POST'})">Torna a començar</button>
  <span style="padding:0 .3rem;color:#6e6e6e;font-size:.9rem">Amaga-ho: <kbd style="font:600 .85rem/1 var(--mono);padding:.2rem .35rem;border:1px solid #ddd;border-radius:.25rem">Ctrl P</kbd></span>
</div>
<script>
  // Ctrl+P (⌘P) hides the badge for the pitch and shows it again; the browser remembers it. Printing is not needed here.
  (() => {
    const badge = document.getElementById("demo-badge"), KEY = "diuclar-demo-amagat";
    try { badge.hidden = localStorage.getItem(KEY) === "1"; } catch (e) { /* private mode */ }
    addEventListener("keydown", (e) => {
      if (!(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey || e.key.toLowerCase() !== "p") return;
      e.preventDefault();
      badge.hidden = !badge.hidden;
      try { localStorage.setItem(KEY, badge.hidden ? "1" : ""); } catch (err) { /* private mode */ }
    }, true);
  })();
</script>
</body>"""
SCRIPTS = ("tramit", "cita", "estat", "informacio", "crisi")


def build(speed=1.0, every=18.0, most=5):
    demo = Demo(speed, every, most)

    @contextlib.asynccontextmanager
    async def lifespan(_):
        demo.start()
        try:
            yield
        finally:
            demo.task.cancel()
            await asyncio.gather(demo.task, return_exceptions=True)
            tasks = list(demo.calls)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    api = FastAPI(title="Digui · consola (demo)", lifespan=lifespan)

    def page(name):
        html = (WEB / name).read_text(encoding="utf-8")
        if name == "trucades.html":
            html = html.replace("</body>", BADGE, 1)
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    @api.get("/")
    async def root():
        return RedirectResponse("/consola")

    consola.mount(api, page)

    @api.get("/web/{name}")
    async def web_file(name: str):
        kinds = {".js": "text/javascript", ".png": "image/png", ".jpg": "image/jpeg", ".svg": "image/svg+xml", ".css": "text/css"}
        path = WEB / name
        if path.suffix not in kinds or "/" in name or not path.is_file():
            return PlainTextResponse("not found", status_code=404)
        return Response(path.read_bytes(), media_type=kinds[path.suffix], headers={"Cache-Control": "no-cache"})

    @api.post("/demo/trucada")
    async def trucada(guio: str = "tramit"):
        if guio not in SCRIPTS:
            return JSONResponse({"ok": False}, status_code=400)
        return {"ok": True, "guio": guio, "trucada": demo.spawn(guio)}

    @api.post("/demo/reinicia")
    async def reinicia():
        await demo.reset()
        return {"ok": True}

    return api


def main(argv=None):
    import uvicorn
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8078)
    ap.add_argument("--speed", type=float, default=1.0, help="2 = twice as fast")
    ap.add_argument("--every", type=float, default=18.0, help="seconds between new calls")
    ap.add_argument("--most", type=int, default=5, help="calls on the line at once")
    args = ap.parse_args(argv)
    uvicorn.run(build(args.speed, args.every, args.most), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
