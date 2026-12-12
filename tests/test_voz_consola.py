"""Operator console: DNI masking, the live feed and alerts, the call audio channel and the operator taking the call."""
import asyncio
import base64
import json
import unittest

from gencat.voz import consola
from gencat.voz.consola import LEG_AGENT, LEG_CITIZEN, LEG_CLEAR, Hub, TapWebSocket, alerts, mask, mask_text


class MaskTests(unittest.TestCase):
    def test_dni_and_nie_in_free_text(self):
        self.assertEqual(mask_text("El meu DNI és 12345678Z."), "El meu DNI és ****5678Z.")
        self.assertEqual(mask_text("DNI 12 345 678 z"), "DNI ****5678Z")
        self.assertEqual(mask_text("dni 12.345.678-Z, gràcies"), "dni ****5678Z, gràcies")
        self.assertEqual(mask_text("NIE X1234567L"), "NIE ****4567L")
        self.assertEqual(mask_text("El meu NIE és Y-1234567-X (ho he teclejat)."),
                         "El meu NIE és ****4567X (ho he teclejat).")

    def test_keypad_digits_without_letter(self):
        self.assertEqual(mask_text("12345678"), "****5678")
        self.assertEqual(mask_text("*01234567"), "****4567")
        self.assertEqual(mask_text("He apuntat el document 12345678."), "He apuntat el document ****5678.")

    def test_other_numbers_are_left_alone(self):
        for text in ("Truca al 612345678.", "El 2026-12-03 a les 9:40.", "Són 664,20 €.", "RGC-2026-000123",
                     "Codi postal 08001.", "Truqui al 012 o al 612 34 56 78.", "1.200 habitants"):
            self.assertEqual(mask_text(text), text)

    def test_ids_are_not_personal_data(self):  # a slot id has eight digits in a row, like a DNI without its letter
        cita = {"codi_cita": "OAC-7Q3K", "franja_id": "20261215-0930", "oficina_id": "oac-lleida"}
        self.assertEqual(mask({"expedient": {"cites": [cita]}}), {"expedient": {"cites": [cita]}})
        self.assertEqual(mask({"args": {"franja_id": "20261215-0930"}}), {"args": {"franja_id": "20261215-0930"}})

    def test_iban(self):
        self.assertEqual(mask_text("IBAN ES9121000418450200051332"), "IBAN ES91 **** 1332")

    def test_events_keys_and_spoken_form(self):
        ev = mask({"agent": "El teu DNI és 12345678Z.", "tts": "u dos tres quatre", "teclat": "12345678",
                   "eina": {"name": "validar_formulari", "args": {"id": "x", "dades": {"dni": "12345678Z",
                                                                                         "iban": "ES9121000418450200051332"}}}})
        self.assertNotIn("tts", ev)
        self.assertEqual(ev["agent"], "El teu DNI és ****5678Z.")
        self.assertEqual(ev["teclat"], "****5678")
        self.assertEqual(ev["eina"]["args"]["dades"], {"dni": "****5678Z", "iban": "ES91 **** 1332"})
        self.assertNotIn("1234", json.dumps(ev))


class AlertTests(unittest.TestCase):
    def kinds(self, ev):
        return [a["tipus"] for a in alerts(mask(ev))]

    def test_keypad_and_invalid_dni(self):
        self.assertEqual(self.kinds({"teclat": "12345678", "camp": "dni", "ok": True}), ["teclat"])
        self.assertEqual(self.kinds({"teclat": "1234", "camp": None, "ok": False}), ["teclat"])
        self.assertEqual(self.kinds({"teclat": "*91234567", "camp": "dni", "ok": False}), ["teclat", "dni"])
        self.assertNotIn("1234", json.dumps(alerts(mask({"teclat": "*91234567", "camp": "dni", "ok": False}))))
        self.assertEqual(mask({"teclat": "*91234567"})["teclat"], "****4567")  # malformed, still personal
        self.assertEqual(mask({"teclat": "08001"})["teclat"], "08001")  # a postal code is not
        bad = {"eina": {"fase": "fi", "name": "validar_formulari", "ok": True, "args": {"id": "x"},
                        "result_excerpt": '{"ok": false, "falten": [], "errors": [{"camp": "dni", "motiu": "lletra"}]}'}}
        self.assertEqual(self.kinds(bad), ["dni"])

    def test_verifier_crisis_merge_and_handover(self):
        torn = {"torn": {"verificador": {"motius": ["xifra sense font"],
                                         "retallat": [{"frase": "Són 300 €.", "motius": ["xifra"]}]}}}
        self.assertEqual(self.kinds(torn), ["verificador", "verificador"])
        self.assertEqual(self.kinds({"crisi": "suicidi"}), ["crisi"])
        self.assertEqual(self.kinds({"fusio": "Bon dia. Vull..."}), ["fusio"])
        derive = {"eina": {"fase": "fi", "name": "derivar_a_huma", "ok": True, "args": {"motiu": "fora_abast"}}}
        self.assertEqual(self.kinds(derive), ["derivacio", "fora_abast"])
        other = {"eina": {"fase": "fi", "name": "buscar_tramit", "ok": True, "args": {"q": "dni"},
                          "result_excerpt": '{"resultats": [], "altra_administracio": {"titol": "DNI", "url": "x"}}'}}
        self.assertEqual(self.kinds(other), ["fora_abast"])

    def test_procedure_follows_the_tools(self):
        found = {"fase": "fi", "name": "buscar_tramit", "ok": True, "args": {"q": "llibres"},
                 "result_excerpt": '{"resultats": [{"id": "ajut-llibres", "titol": "Ajut per a llibres"}]}'}
        cur = consola.procedure(found, None)
        self.assertEqual((cur["id"], cur["titol"], cur["candidat"]), ("ajut-llibres", "Ajut per a llibres", True))
        seen = {"fase": "fi", "name": "ver_tramit", "ok": True, "args": {"id": "ajut-llibres"},
                "result_excerpt": '{"titol": "Ajuts per a llibres de text"}'}
        self.assertEqual(consola.procedure(seen, cur), {"id": "ajut-llibres", "titol": "Ajuts per a llibres de text"})

    def test_file_summary_is_masked(self):
        state = {"validacions": [{"tramit_id": "t", "ok": False, "falten": ["nom"], "errors": [],
                                  "dades": {"dni": "12345678Z"}}],
                 "sollicituds": [{"numero_registre": "RGC-2026-000001", "tramit_id": "t", "dades": {"dni": "12345678Z"},
                                  "data": "2026-12-11"}],
                 "expedients": [{"numero_registre": "RGC-2026-000001", "estat": "presentada", "origen": "sessio"},
                                {"numero_registre": "FIX", "estat": "en_tramit", "origen": "fixture"}]}
        out = consola.file_summary(state)
        self.assertEqual(out["validacio"]["dades"], {"dni": "****5678Z"})
        self.assertEqual(mask(out), out)
        self.assertEqual(out["sollicituds"][0]["numero_registre"], "RGC-2026-000001")
        self.assertEqual([e["numero_registre"] for e in out["expedients"]], ["RGC-2026-000001"])
        self.assertNotIn("12345678", json.dumps(out))


class FakeLine:
    def __init__(self):
        self.sent, self.taken = [], 0

    def take_over(self, claim):
        self.taken += 1
        return True

    def release(self, claim):
        pass

    async def send_media(self, ulaw):
        self.sent.append(ulaw)


class FakeSocket:
    def __init__(self, incoming=()):
        self.incoming, self.sent = list(incoming), []
        self.client_state = "CONNECTED"

    async def receive(self):
        return self.incoming.pop(0)

    async def send_text(self, data):
        self.sent.append(data)


def media(payload, event="media"):
    return json.dumps({"event": event, "streamSid": "MZ1", "media": {"payload": base64.b64encode(payload).decode()}})


class HubTests(unittest.TestCase):
    def test_request_waits_for_a_console_and_is_scoped_to_the_call(self):
        hub, first, second = Hub(), FakeLine(), FakeLine()
        hub.open_call("A", first)
        hub.request("A", "peticio_usuari", "Vull parlar amb algú. El meu DNI és 12345678Z.")
        q = hub.subscribe()
        self.assertEqual(q.get_nowait()["traspas"], {
            "motiu": "peticio_usuari", "resum": "Vull parlar amb algú. El meu DNI és ****5678Z.",
        })
        self.assertEqual(first.taken, 0)
        hub.open_call("B", second)
        audio = hub.listen()
        self.assertIsNone(hub.take_over("B", audio))
        self.assertEqual(second.taken, 0)
        hub.close_call("B")
        self.assertEqual(hub.call_id, "A")
        self.assertIsNotNone(hub.take_over("A", audio))
        self.assertEqual(first.taken, 1)

    def test_waiting_caller_gets_the_red_alert_even_when_a_newer_call_is_active(self):
        hub = Hub()
        hub.open_call("first", FakeLine())
        hub.open_call("second", FakeLine())
        hub.request("first", "peticio_usuari", "Vull una persona.")
        self.assertEqual(hub.call_id, "first")
        hub.request("second", "peticio_usuari", "Jo també.")
        self.assertEqual(hub.call_id, "first")
        hub.close_call("first")
        state = hub.subscribe().get_nowait()
        self.assertEqual((state["console_id"], state["traspas"]["resum"]), ("second", "Jo també."))

    def test_only_the_active_call_and_a_backlog_for_late_consoles(self):
        async def go():
            hub = Hub()
            hub.open_call("A", FakeLine())
            hub.publish("A", {"t": 1, "ciutada": "El meu DNI és 12345678Z."})
            hub.publish("B", {"ciutada": "una altra trucada"})
            q = hub.subscribe()  # opened mid-call
            hub.publish("A", {"teclat": "1234", "camp": None, "ok": False})
            return [q.get_nowait() for _ in range(q.qsize())]
        evs = asyncio.run(go())
        self.assertEqual(evs[0]["en_curs"], True)  # the console's clock and state first
        self.assertEqual(evs[1]["tipus"], "trucada")
        self.assertEqual(evs[2]["ciutada"], "El meu DNI és ****5678Z.")
        self.assertNotIn("t", evs[2])
        self.assertFalse(any(e.get("ciutada") == "una altra trucada" for e in evs))
        self.assertEqual(evs[-1]["avis"]["tipus"], "teclat")

    def test_audio_of_both_legs_and_the_operator_mode(self):
        async def go():
            hub, line = Hub(), FakeLine()
            hub.open_call("A", line)
            q = hub.listen()
            tap = TapWebSocket(FakeSocket([{"type": "websocket.receive", "text": media(b"\x01\x02")}]), hub)
            tap.call_id = "A"
            await tap.receive()                                   # citizen → room
            await tap.send_text(media(b"\x03"))                   # agent → citizen and room
            await tap.send_text(json.dumps({"event": "clear", "streamSid": "MZ1"}))
            before = [q.get_nowait() for _ in range(q.qsize())]
            other = hub.listen()
            claim = hub.take_over("A", q)
            self.assertIsNotNone(claim)
            self.assertIsNone(hub.take_over("A", other))
            await hub.operator_audio(q, b"\x05" * 160)             # handover line still playing
            self.assertTrue(hub.set_live("A", claim))
            hub.open_call("B", FakeLine())
            self.assertEqual(hub.call_id, "A")                     # a new call cannot steal the operator's audio
            await tap.send_text(media(b"\x04"))                   # no leftover Digui audio
            await tap.send_text(json.dumps({"event": "clear", "streamSid": "MZ1"}))  # not sent
            await hub.operator_audio(other, b"\x03" * 160)
            await hub.operator_audio(q, b"\x05" * 160)
            after = [q.get_nowait() for _ in range(q.qsize())]
            hub.unlisten(q)
            self.assertEqual(hub.call_id, "B")
            return before, after, tap._ws.sent, line
        before, after, sent, line = asyncio.run(go())
        self.assertEqual(before, [bytes([LEG_CITIZEN, 1, 2]), bytes([LEG_AGENT, 3]), bytes([LEG_CLEAR])])
        self.assertEqual(after, [])
        self.assertNotIn(media(b"\x04"), sent)
        self.assertEqual(sum('"clear"' in s for s in sent), 1)
        self.assertEqual(line.taken, 1)
        self.assertEqual(line.sent, [b"\x05" * 160])

    def test_no_call_no_take_over(self):
        hub = Hub()
        q = hub.listen()
        self.assertIsNone(hub.take_over("A", q))
        asyncio.run(hub.operator_audio(q, b"\x00" * 160))

    def test_disconnect_allows_a_retry_and_a_late_completion_cannot_accept_it(self):
        hub = Hub()
        hub.open_call("A", FakeLine())
        hub.request("A", "peticio_usuari", "Vull parlar amb una persona.")
        first = hub.listen()
        old_claim = hub.take_over("A", first)
        hub.unlisten(first)
        self.assertEqual(hub.subscribe().get_nowait()["traspas"]["motiu"], "peticio_usuari")
        second = hub.listen()
        new_claim = hub.take_over("A", second)
        self.assertIsNotNone(new_claim)
        self.assertFalse(hub.set_live("A", old_claim))
        self.assertTrue(hub.set_live("A", new_claim))

    def test_two_streams_of_the_same_phone_call_still_have_distinct_takeover_ids(self):
        hub = Hub()
        hub.open_call("first", FakeLine(), call_id="CATwilio")
        hub.open_call("second", FakeLine(), call_id="CATwilio")
        q = hub.subscribe()
        snapshot, incoming = q.get_nowait(), q.get_nowait()
        self.assertEqual(incoming["call_id"], "CATwilio")
        self.assertEqual(snapshot["console_id"], "second")
        audio = hub.listen()
        self.assertIsNone(hub.take_over("first", audio))
        self.assertIsNotNone(hub.take_over("second", audio))
        hub.close_call("first")
        self.assertEqual(hub.call_id, "second")

    def test_audio_websocket_acknowledges_the_claim_and_releases_on_disconnect(self):
        from fastapi.testclient import TestClient
        from threading import Event
        from unittest.mock import patch
        from gencat.voz.pipeline import app

        hub, line = Hub(), FakeLine()
        released = Event()
        line.release = lambda claim: released.set()
        hub.open_call("A", line)
        with patch.object(consola, "HUB", hub):
            client = TestClient(app())
            with client.websocket_connect("/consola/audio") as ws:
                ws.send_json({"agafa": "stale"})
                ws.send_bytes(b"\xff" * 160)
                self.assertEqual(ws.receive_json(), {"agafa": "stale", "ok": False})
                ws.send_json({"agafa": "A"})
                ws.send_bytes(b"\xff")
                self.assertEqual(ws.receive_json(), {"agafa": "A", "ok": False})
                ws.send_json({"agafa": "A"})
                ws.send_bytes(b"\xff" * 160)
                self.assertEqual(ws.receive_json(), {"agafa": "A", "ok": True})
                ws.send_json({"agafa": "A"})
                ws.send_bytes(b"\xff" * 160)
                self.assertEqual(ws.receive_json(), {"agafa": "A", "ok": False})
                ws.close()
                self.assertTrue(released.wait(1))
            self.assertIsNone(hub.subscribe().get_nowait()["estat_operador"])
        self.assertEqual(line.taken, 1)


class DashboardTests(unittest.TestCase):
    """Every call on the board: grey while Digui handles it, red when it needs a person, green when it ends well."""

    def board(self, hub, q):
        out = {}
        while not q.empty():
            ev = q.get_nowait()
            for d in ev.get("trucades", []) + ([ev["trucada"]] if "trucada" in ev else []):
                out[d["id"]] = d
        return out

    def test_states_of_concurrent_calls(self):
        async def go():
            hub = Hub()
            hub.open_call("A", FakeLine())
            q = hub.watch()
            hub.open_call("B", FakeLine())
            hub.open_call("C", FakeLine())
            hub.publish("A", {"ciutada": "Necessito cita, el meu DNI és 12345678Z."})
            hub.publish("A", {"expedient": {"cites": [{"codi_cita": "OAC-7Q3K"}], "sollicituds": []}})
            hub.close_call("A")                                           # ended well: green
            hub.publish("B", {"eina": {"fase": "fi", "name": "derivar_a_huma", "ok": True,
                                       "args": {"motiu": "peticio_usuari"}}})
            hub.publish("B", {"operador": "demanat", "origen": "agent"})  # Digui hands it over: red
            hub.publish("C", {"crisi": "suicidi"})
            hub.close_call("C")                                           # crisis, hung up: red until reviewed
            return hub, self.board(hub, q)
        hub, board = asyncio.run(go())
        self.assertEqual({k: v["estat"] for k, v in board.items()}, {"A": "resolta", "B": "atencio", "C": "atencio"})
        self.assertEqual(board["A"]["resultat"], "Cita OAC-7Q3K")
        self.assertEqual(board["A"]["ultima"], {"qui": "Ciutadà", "text": "Necessito cita, el meu DNI és ****5678Z."})
        self.assertEqual(board["B"]["motiu"], "Derivada: ho demana el ciutadà")
        self.assertIsNotNone(board["B"]["espera"])                        # red: how long it has waited for a person
        self.assertIsNone(board["A"]["espera"])
        self.assertTrue(board["B"]["en_curs"])
        self.assertEqual(board["C"]["motiu"], "Crisi: risc de suïcidi")
        self.assertFalse(board["C"]["en_curs"])
        # a dashboard opened now gets what is on or needs a person, and at the end the calls that already ended
        self.assertEqual([d["id"] for d in hub.watch().get_nowait()["trucades"]], ["B", "C", "A"])

    def test_reset_starts_from_zero(self):
        async def go():
            hub = Hub()
            for call_id in "ABC":
                hub.open_call(call_id, FakeLine())
            hub.close_call("A")                                           # resolved
            hub.publish("B", {"crisi": "suicidi"})
            hub.close_call("B")                                           # red until reviewed
            q = hub.watch()
            q.get_nowait()
            hub.reset()                                                   # «Torna a començar»
            return hub, q.get_nowait()
        hub, snapshot = asyncio.run(go())
        self.assertEqual(([d["id"] for d in snapshot["trucades"]], snapshot["resoltes"]), (["C"], 0))
        self.assertEqual(list(hub.calls), ["C"])                          # the call still on the line stays
        self.assertEqual(hub.call_id, "C")

    def test_attend_and_review(self):
        async def go():
            hub, lb = Hub(), FakeLine()
            hub.open_call("B", lb)
            hub.publish("B", {"operador": "demanat", "origen": "agent"})
            q = hub.subscribe("B")
            owner = hub.listen("B")
            claim = hub.take_over("B", owner)
            self.assertIsNotNone(claim)
            self.assertTrue(hub.set_live("B", claim))
            hub.open_call("C", FakeLine())
            hub.publish("C", {"crisi": "suicidi"})
            hub.close_call("C")
            self.assertTrue(hub.attend("C"))                              # «Revisa la trucada»
            await hub.operator_audio(owner, b"\x07" * 160)                            # to the call the operator attends
            return hub, lb, [q.get_nowait() for _ in range(q.qsize())]
        hub, lb, evs = asyncio.run(go())
        self.assertEqual(lb.taken, 1)                                     # FakeLine has no attend: take_over
        self.assertEqual(lb.sent, [b"\x07" * 160])
        self.assertIn("en_linia", [e.get("estat_operador") for e in evs])
        self.assertEqual(hub.calls["B"].state, "operador")
        self.assertEqual(hub.calls["C"].summary()["revisada"], True)
        board = {d["id"]: d for d in hub.watch().get_nowait()["trucades"]}
        self.assertEqual((board["C"]["estat"], board["C"]["revisada"]), ("resolta", True))  # reviewed: down with the ended
        self.assertFalse(hub.attend("nobody"))

    def test_a_call_page_follows_its_own_call(self):
        async def go():
            hub = Hub()
            hub.open_call("A", FakeLine())
            qa, latest = hub.subscribe("A"), hub.subscribe()
            hub.open_call("B", FakeLine())
            hub.publish("A", {"ciutada": "de la A"})
            hub.publish("B", {"ciutada": "de la B"})
            return [e.get("ciutada") for e in [qa.get_nowait() for _ in range(qa.qsize())]], \
                [e.get("ciutada") for e in [latest.get_nowait() for _ in range(latest.qsize())]]
        a, latest = asyncio.run(go())
        self.assertIn("de la A", a)
        self.assertNotIn("de la B", a)
        self.assertIn("de la B", latest)  # without an id, the foreground follows new calls

    def test_contacts_are_masked_in_board_detail_and_handoff(self):
        hub = Hub()
        hub.open_call("A", FakeLine())
        board, detail = hub.watch(), hub.subscribe("A")
        original = "El meu número és +34 655 12 34 90 i el correu és test12345678@exemple.cat."
        masked = "El meu número és ****3490 i el correu és ****."
        hub.publish("A", {"ciutada": original})
        hub.request("A", "peticio_usuari", original)
        self.assertEqual(self.board(hub, board)["A"]["ultima"]["text"], masked)
        events = [detail.get_nowait() for _ in range(detail.qsize())]
        self.assertIn(masked, [event.get("ciutada") for event in events])
        self.assertEqual(hub.subscribe("A").get_nowait()["traspas"]["resum"], masked)

    def test_live_audio_only_flows_between_the_caller_and_the_accepting_socket(self):
        async def go():
            hub, first, second = Hub(), FakeLine(), FakeLine()
            hub.open_call("A", first)
            hub.open_call("B", second)
            owner, observer, other_call = hub.listen("A"), hub.listen("A"), hub.listen("B")
            self.assertIsNone(hub.take_over("B", owner))
            claim = hub.take_over("A", owner)
            self.assertIsNotNone(claim)
            self.assertIsNone(hub.take_over("A", observer))
            self.assertTrue(hub.set_live("A", claim))
            hub.audio("A", LEG_CITIZEN, b"\x01")
            hub.audio("B", LEG_CITIZEN, b"\x02")
            self.assertEqual(owner.get_nowait(), bytes([LEG_CITIZEN, 1]))
            self.assertEqual(observer.get_nowait(), bytes([consola.LEG_RESET]))
            self.assertTrue(observer.empty())
            self.assertEqual(other_call.get_nowait(), bytes([LEG_CITIZEN, 2]))
            await hub.operator_audio(observer, b"\x00" * 160)
            await hub.operator_audio(other_call, b"\x00" * 160)
            await hub.operator_audio(owner, b"\x01" * 160)
            self.assertEqual(first.sent, [b"\x01" * 160])
            self.assertEqual(second.sent, [])

        asyncio.run(go())

    def test_municipal_console_keeps_the_direct_demo_url(self):
        from fastapi.testclient import TestClient
        from gencat.voz.pipeline import Config, app

        municipal = TestClient(app(Config(repte="4")))
        direct = municipal.get("/consola").text
        self.assertIn('data-repte="4"', direct)
        self.assertIn('id="dades"', direct)
        self.assertIn('id="queue"', municipal.get("/trucades").text)
        self.assertIn('id="dades"', municipal.get("/consola?trucada=A").text)
        self.assertIn('id="queue"', TestClient(app(Config(repte="012"))).get("/consola").text)

    def test_explicit_audio_socket_can_only_claim_its_own_call(self):
        from fastapi.testclient import TestClient
        from threading import Event
        from unittest.mock import patch
        from gencat.voz.pipeline import app

        hub, first, second = Hub(), FakeLine(), FakeLine()
        hub.open_call("A", first)
        hub.request("A", "peticio_usuari", "Vull parlar amb algú.")
        hub.open_call("B", second)
        released = Event()
        second.release = lambda claim: released.set()

        def claim(socket, call_id):
            socket.send_json({"agafa": call_id})
            socket.send_bytes(b"\xff" * 160)
            return socket.receive_json()["ok"]

        with patch.object(consola, "HUB", hub):
            client = TestClient(app())
            self.assertIn('id="queue"', client.get("/trucades").text)
            self.assertIn('id="talk"', client.get("/consola?trucada=B").text)
            self.assertEqual(client.post("/consola/aten?trucada=B").status_code, 409)
            with client.websocket_connect("/consola/audio?trucada=B") as owner:
                self.assertFalse(claim(owner, "A"))
                self.assertTrue(claim(owner, "B"))
                self.assertFalse(claim(owner, "B"))
                owner.close()
                self.assertTrue(released.wait(1))
        self.assertEqual(first.taken, 0)
        self.assertEqual(second.taken, 1)
        self.assertEqual(second.sent, [])
        self.assertEqual(hub.calls["B"].state, "en_curs")


class OperatorModeTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        import gencat.voz.pipeline as p
        self.p = p
        self.hub = Hub()
        patcher = patch.object(consola, "HUB", self.hub)
        patcher.start()
        self.addCleanup(patcher.stop)
        from gencat.voz.normalitzador import dir_en_veu
        self.line = dir_en_veu(p.HANDOVER["ca"], "ca")  # what reaches the TTS

    def processor(self, *, repte="012"):
        from tests.test_voz_torns import processor
        proc, said = processor(self.p.Config(repte=repte))
        agent = proc.agent

        class Session:
            async def call_tool(self, name, args):
                agent.tools.append((name, args))
        agent.session, agent.tools = Session(), []

        proc.hang_ups = []

        async def hang_up(reason):
            proc.hang_ups.append(reason)
        proc.hang_up = hang_up
        proc.ready = True
        self.hub.open_call("test", consola.Line(FakeSocket(), "stream", proc.request_operator, proc.release_operator))
        return proc, said

    def test_citizen_request_waits_for_acceptance_even_with_a_console_watching(self):
        async def go():
            for repte, text in (("012", "Vull parlar amb una persona."), ("4", "¿Me puede pasar con un operador?")):
                proc, said = self.processor(repte=repte)
                self.hub.subscribe()
                await proc.start_turn(text)
                await proc.current
                self.assertEqual(self.hub.subscribe().get_nowait()["traspas"]["motiu"], "peticio_usuari")
                self.assertFalse(self.hub.live)
                self.assertIsNone(proc.operator)
                self.assertNotIn(self.line, said)
                self.assertEqual(proc.agent.calls, [])
                self.assertEqual(proc.agent.tools, [])
                self.assertEqual(proc.hang_ups, [])
                self.hub.close_call("test")
                await proc.http.aclose()
        asyncio.run(go())

    def test_only_consecutive_recoverable_failures_request_an_operator(self):
        async def go():
            proc, _ = self.processor(repte="4")
            for step in (False, True, False, False):
                async def turn(text, say, idioma="ca"):
                    if not step:
                        proc.on_data({"resultats": [{"municipi": "Sabadell", "estat": "font_no_disponible"}]})
                    result = "El resultat de Sabadell." if step else "La font no està disponible."
                    await say(result)
                    return {"text": result, "tool_calls": []}
                proc.agent.turn = turn
                await proc.start_turn("Consulta Sabadell.")
                await proc.current
                request = self.hub.subscribe().get_nowait()["traspas"]
                if step:
                    self.assertIsNone(request)
            self.assertEqual(request["motiu"], "font_no_disponible")
            self.assertFalse(self.hub.live)
            self.assertEqual(proc.hang_ups, [])
            await proc.http.aclose()
        asyncio.run(go())

    def test_crisis_takes_priority_over_a_waiting_handoff(self):
        async def go():
            proc, said = self.processor()
            await proc.start_turn("Vull parlar amb un humà.")
            await proc.current
            await proc.start_turn("No vull viure. Em vull matar.")
            await proc.current
            self.assertIsNone(self.hub.subscribe().get_nowait()["traspas"])
            self.assertIsNone(self.hub.take_over("test", self.hub.listen()))
            self.assertEqual(proc.hang_ups, ["crisi:suicidi"])
            self.assertEqual(proc.agent.tools[0][1]["motiu"], "crisi")
            await proc.http.aclose()
        asyncio.run(go())

    def test_human_requests_and_ordinary_questions(self):
        from gencat.voz.traspas import asks_for_operator

        for text in ("Vull que em passis amb una persona.", "Sí, si us plau. M'estimo més parlar amb algú.",
                     "¿Me puede pasar con un operador?", "Una persona, si us plau."):
            self.assertTrue(asks_for_operator(text), text)
        for text in ("No vull parlar amb un operador.", "Com puc trobar les dades de Barcelona?",
                     "Què fa un agent municipal?", "No, gràcies."):
            self.assertFalse(asks_for_operator(text), text)


if __name__ == "__main__":
    unittest.main()
