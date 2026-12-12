"""gencat.telefon_mcp: data rules, then the real MCP client over streamable HTTP (docs/mcp.md)."""
import asyncio
import datetime as dt
import json
import logging
import os
import sys
import unittest
from unittest import mock

import httpx

from gencat import telefon_dades as td
from gencat import telefon_mcp as t
from gencat import tramits
from gencat.retrieve import ClsEncoder, embed_device
from gencat.telefon_estat import load_fixture, mask

AVUI = dt.date(2026, 12, 2)
FORM_8624 = {"nom": "Laura", "cognoms": "Ferrer Camps", "dni_nie": "33333333P", "telefon": "622 111 333",
             "adreca": "Carrer Major, 3", "codi_postal": "17001", "municipi": "Girona", "nombre_fills": 3,
             "situacio_familiar": "progenitors_amb_fills", "autoritza_consulta": "si"}


class DataRules(unittest.TestCase):
    def test_dni_and_nie_letters(self):
        for value in ("12345678Z", "12.345.678-z", "00000000T", "X1234567L", "Y2345678Z", "Z3456789D"):
            with self.subTest(value=value):
                td.norm_dni_nie(value)
        for value in ("12345678A", "X1234567A", "1234567Z", "W1234567L", "ABCDEFGHZ"):
            with self.subTest(value=value), self.assertRaises(td.Invalid):
                td.norm_dni_nie(value)
        self.assertEqual(td.norm_dni_nie("x-1234567-l"), "X1234567L")

    def test_phone_postal_code_iban_and_dates(self):
        self.assertEqual(td.norm_phone("+34 612 34 56 78"), "612345678")
        for bad in ("61234567", "512345678", "6123456789"):
            with self.subTest(phone=bad), self.assertRaises(td.Invalid):
                td.norm_phone(bad)
        self.assertEqual(td.norm_postal("08001"), "08001")
        for bad in ("8001", "99001", "0800A"):
            with self.subTest(cp=bad), self.assertRaises(td.Invalid):
                td.norm_postal(bad)
        self.assertEqual(td.norm_iban("ES91 2100 0418 4502 0005 1332"), "ES9121000418450200051332")
        with self.assertRaises(td.Invalid):
            td.norm_iban("ES9121000418450200051333")
        self.assertEqual(td.norm_date("14/03/1985"), dt.date(1985, 3, 14))
        with self.assertRaises(td.Invalid):
            td.norm_date("31/02/1985")

    def test_curated_files_are_complete(self):
        curats = td.load_curated()
        self.assertEqual(set(curats), {"21221", "21222", "8624", "8627"})
        kinds = {"dni_nie", "date", "phone", "postal_code", "enum", "int", "text", "iban"}
        for tid, curat in curats.items():
            for section in ("requisits", "documents", "formulari"):
                for item in curat[section]:
                    with self.subTest(tramit=tid, section=section, item=item.get("id") or item.get("camp")):
                        self.assertTrue(item["font_camp"])
            for field in curat["formulari"]:
                self.assertIn(field["tipus"], kinds)
                self.assertIsInstance(field["obligatori"], bool)
                if field["tipus"] == "enum":
                    self.assertTrue(field["valors"])
            for doc in curat["documents"]:
                self.assertIsInstance(doc["obligatori"], bool)
                self.assertTrue(doc["obligatori"] or doc.get("condicio"), doc["id"])

    def test_validation_reports_missing_errors_and_warnings(self):
        curat = td.load_curated()["21222"]
        result, net = td.validar(curat, {"dni_nie": "12345678A", "codi_postal": "28001", "telefon": "612345678",
                                         "data_naixement": "2030-01-01", "altres": "x"}, AVUI)
        self.assertFalse(result["ok"])
        self.assertIn("nom", result["falten"])
        self.assertEqual({e["camp"] for e in result["errors"]}, {"dni_nie", "data_naixement"})
        self.assertEqual({a["camp"] for a in result["avisos"]}, {"codi_postal", "altres"})
        self.assertEqual(net["telefon"], "612345678")
        ok, _ = td.validar(td.load_curated()["8624"], FORM_8624, AVUI)
        self.assertTrue(ok["ok"], ok)
        two, _ = td.validar(td.load_curated()["8624"], {**FORM_8624, "nombre_fills": 2}, AVUI)
        self.assertEqual([e["camp"] for e in two["errors"]], ["situacio_familiar"])

    def test_fixtures_are_deterministic_by_seed(self):
        a, b = load_fixture("oficines_plenes"), load_fixture("oficines_plenes")
        self.assertEqual(a.to_json(), b.to_json())
        self.assertEqual(len(a.franges_ocupades), 3)
        self.assertEqual(td.franges(1, "34466163", AVUI, None, set(), False),
                         td.franges(1, "34466163", AVUI, None, set(), False))
        self.assertNotEqual(td.franges(1, "34466163", AVUI, None, set(), False),
                            td.franges(2, "34466163", AVUI, None, set(), False))
        estats = {e["estat"] for e in load_fixture("expedients").expedients}
        self.assertIn("requeriment_esmena", estats)
        self.assertGreaterEqual(len(estats), 4)
        with self.assertRaises(KeyError):
            load_fixture("../buit")

    def test_slots_are_working_days_in_the_morning(self):
        for seed in range(1, 6):
            for slot in td.franges(seed, "3039850", dt.date(2026, 12, 4), None, set(), False):
                day = dt.date.fromisoformat(slot["data"])
                self.assertTrue(td.dia_laborable(day), slot)
                self.assertTrue("09:00" <= slot["hora"] < "14:00", slot)
                self.assertNotIn(slot["data"], {"2026-12-08", "2026-12-25"})

    def test_mask(self):
        masked = mask({"dades": {"dni_nie": "43210921X", "iban": "ES9121000418450200051332"},
                       "resum": "El meu DNI és 43210921X"})
        self.assertEqual(masked["dades"]["dni_nie"], "4*****21X")
        self.assertEqual(masked["dades"]["iban"], "ES91" + "*" * 16 + "1332")
        self.assertNotIn("43210921X", json.dumps(masked))

    def test_retriever_modes(self):
        with mock.patch.dict(os.environ, {"MCP_RETRIEVER": "bm25"}):
            self.assertIsNone(tramits._retriever.__wrapped__().model)
        # No embedding stack at all (a bare container): BM25 with a warning.
        with mock.patch.dict(os.environ, {"MCP_RETRIEVER": "hybrid"}), \
                mock.patch.dict(sys.modules, {"sentence_transformers": None, "torch": None}), \
                self.assertLogs("gencat.tramits", logging.WARNING):
            self.assertIsNone(tramits._retriever.__wrapped__().model)
        # torch and transformers but no sentence-transformers (the vLLM container): bge-m3 still loads.
        with mock.patch.dict(os.environ, {"MCP_RETRIEVER": "hybrid", "GENCAT_EMBED_DEVICE": "cpu"}), \
                mock.patch.dict(sys.modules, {"sentence_transformers": None}):
            retriever = tramits._retriever.__wrapped__()
        self.assertIsInstance(retriever.model, ClsEncoder)
        self.assertEqual(retriever.search("títol de família nombrosa", k=1)[0]["id"], "8624")
        with mock.patch.dict(os.environ, {"MCP_RETRIEVER": "dense"}), self.assertRaises(SystemExit):
            tramits.retriever_mode()

    def test_embed_device(self):
        with mock.patch.dict(os.environ, {"GENCAT_EMBED_DEVICE": "cpu"}):
            self.assertEqual(embed_device(), "cpu")
        with mock.patch.dict(os.environ, {"GENCAT_EMBED_DEVICE": "", "GENCAT_DEVICE": ""}):
            self.assertIn(embed_device(), {"cuda", "mps", "cpu"})


class TelefonMCPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._server = t.running_server()
        self.base = await self._server.__aenter__()
        self.http = httpx.AsyncClient(base_url=self.base, timeout=30)

    async def asyncTearDown(self):
        await self.http.aclose()
        await self._server.__aexit__(None, None, None)

    async def reset(self, session, **body):
        response = await self.http.post(f"/admin/{session}/reset", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def call(self, session, name, args):
        result = await session.call_tool(name, args)
        return result, (result.structuredContent if not result.isError else result.content[0].text)

    def assertCode(self, result, code):
        self.assertTrue(result.isError, result.content)
        self.assertTrue(result.content[0].text.startswith(code + ":"), result.content[0].text)
        self.assertEqual(result.structuredContent["error"], code)

    async def test_tools_list_contract(self):
        async with t.client(self.base, "contracte") as session:
            listing = await session.list_tools()
        tools = [tool.model_dump(by_alias=True, exclude_none=True, mode="json") for tool in listing.tools]
        self.assertEqual({tool["name"] for tool in tools}, {
            "buscar_tramit", "ver_tramit", "oficines_properes", "validar_formulari", "presentar_sollicitud",
            "disponibilitat_cita", "reservar_cita", "estat_expedient", "derivar_a_huma"})
        size = len(json.dumps(tools, ensure_ascii=False, separators=(",", ":")))
        self.assertLess(size, t.SCHEMA_BUDGET)
        fases = {"descobrir", "formulari", "cita", "seguiment", "sempre"}
        for tool in tools:
            with self.subTest(tool=tool["name"]):
                self.assertNotIn("\n", tool["description"])
                self.assertLess(len(tool["description"]), 160)
                self.assertIn(tool["_meta"]["fase"], fases)
                self.assertIn("outputSchema", tool)
        with open(t.SCHEMAS) as fh:
            self.assertEqual(json.load(fh)["tools"], tools, "Regenera-ho: python -m gencat.telefon_mcp --schemas")

    async def test_reissue_steps_return_the_complete_instruction_from_the_cap_channel(self):
        async with t.client(self.base, "reedicio-tsi") as session:
            _, result = await self.call(session, "ver_tramit", {"id": "8144", "modalitat": 2, "camps": ["passos"]})
        instruction = result["passos"][0]["descripcio"]
        self.assertIn("centre d'atenció primària (CAP)", instruction)
        self.assertTrue(instruction.endswith("sistema sanitari públic."), instruction)

    async def test_read_tools(self):
        async with t.client(self.base, "lectura") as session:
            result, found = await self.call(session, "buscar_tramit", {"q": "renda garantida de ciutadania"})
            self.assertFalse(result.isError, found)
            self.assertTrue({"21221", "21222"} <= {r["id"] for r in found["resultats"]})
            self.assertLessEqual(len(found["resultats"]), 5)
            self.assertTrue(all(len(r["que_es"]) <= 200 for r in found["resultats"]))
            self.assertEqual(found["font"]["dataset"], "mpt8-vn6c")
            _, other = await self.call(session, "buscar_tramit", {"q": "vull renovar el DNI"})
            self.assertIn("citapreviadnie", other["altra_administracio"]["url"])
            self.assertCode((await self.call(session, "buscar_tramit", {"q": "  "}))[0], "DADES_INVALIDES")

            _, listed = await self.call(session, "ver_tramit", {"id": "8624"})
            self.assertEqual([m["n"] for m in listed["modalitats"]], [1, 2, 3])
            self.assertNotIn("nota", listed)
            # Asking for fields without a modalitat: those of the modality with the form, and the list of the
            # others (live call 29/11: the old note «torna a cridar ver_tramit amb modalitat=n» was read out).
            _, asked = await self.call(session, "ver_tramit", {"id": "8624", "camps": ["documents", "formulari"]})
            self.assertEqual(asked["modalitat"]["n"], 1)
            self.assertTrue(asked["modalitat"]["formulari"])
            self.assertIn("documents", asked)
            self.assertIn("dni_nie", {f["tipus"] for f in asked["formulari"]})
            self.assertEqual([m["n"] for m in asked["modalitats"]], [1, 2, 3])
            self.assertNotIn("nota", asked)
            # Lenient arguments seen in dev pass 4 (DADES_INVALIDES 490 times across the models):
            # an id with text around it, the modality as a string, field names the tool always returns anyway.
            _, lenient = await self.call(session, "ver_tramit", {"id": "tràmit 8624 ", "modalitat": "1",
                                                                 "camps": ["documents", "terminis", "canals"]})
            self.assertEqual(lenient["modalitat"]["n"], 1)
            # Explicit null modality (ALIA sends it on every call): the list, not ERROR_INTERN (dev job 49458771).
            _, nulled = await self.call(session, "ver_tramit", {"id": "8624", "modalitat": None, "camps": None})
            self.assertEqual([m["n"] for m in nulled["modalitats"]], [1, 2, 3])
            # A one-modality procedure (the RGC) goes straight to the detail: it must still say it has a form,
            # or the agent never offers phone submission (frontier haiku-a, dev 27/11).
            _, rgc_detail = await self.call(session, "ver_tramit", {"id": "21222"})
            self.assertTrue(rgc_detail["modalitat"]["formulari"])
            _, renew = await self.call(session, "ver_tramit", {"id": "8624", "modalitat": 2})
            self.assertFalse(renew["modalitat"]["formulari"])
            self.assertIn("documents", lenient)
            self.assertIn("terminis", lenient)
            # Near-miss form keys (dev pass 5: salamandra sent "dni", read "falten: dni_nie" as NIE and looped).
            _, val = await self.call(session, "validar_formulari", {"id": "8624", "dades": {"dni": "12345678Z", "nom": "Anna"}})
            self.assertNotIn("dni_nie", val["falten"])
            self.assertIn("Cognoms", val["falten_etiquetes"])
            _, rgc = await self.call(session, "ver_tramit", {"id": "21222", "camps": ["requisits", "formulari"]})
            # The RGC is positive in the ficha and negative in 9p3b: both are returned with their source.
            self.assertEqual({(s["font"]["dataset"], s["sentit"]) for s in rgc["silenci"]},
                             {("mpt8-vn6c", "positiu"), ("mpt8-vn6c", "negatiu"), ("9p3b-4s2k", "negatiu")})
            self.assertEqual(rgc["formulari"][2], {"camp": "dni_nie", "tipus": "dni_nie", "obligatori": True,
                                                   "etiqueta": "DNI o NIE"})
            self.assertNotIn("documents", rgc)
            _, es = await self.call(session, "ver_tramit", {"id": "21222", "idioma": "es", "camps": ["documents"]})
            self.assertTrue(es["titol"].startswith("Renta"))
            self.assertTrue(es["documents"][0]["text"].startswith("DNI o NIE, para"))
            _, plain = await self.call(session, "ver_tramit", {"id": "22763", "modalitat": 1, "camps": ["requisits"]})
            self.assertFalse(plain["curat"])
            self.assertIsInstance(plain["requisits"], str)
            self.assertCode((await self.call(session, "ver_tramit", {"id": "999999"}))[0], "NO_TROBAT")
            self.assertCode((await self.call(session, "ver_tramit", {"id": "21222", "modalitat": 4}))[0], "NO_TROBAT")

            _, offices = await self.call(session, "oficines_properes", {"tipus": "treball", "municipi": "Hospitalet"})
            self.assertEqual(offices["municipi"].lower(), "l'hospitalet de llobregat")
            self.assertEqual(len(offices["oficines"]), 3)
            self.assertEqual(offices["oficines"][0]["municipi"].lower(), "l'hospitalet de llobregat")
            self.assertEqual(offices["font"]["dataset"], "8gmd-gz7i")
            _, near = await self.call(session, "oficines_properes", {"tipus": "oac", "lat": 41.98, "lon": 2.82})
            self.assertIn("Girona", near["oficines"][0]["adreca"])
            self.assertCode((await self.call(session, "oficines_properes", {"tipus": "oac", "municipi": "Madrid"}))[0],
                            "NO_TROBAT")
            self.assertCode((await self.call(session, "oficines_properes", {"tipus": "oac"}))[0], "DADES_INVALIDES")

    async def test_form_flow_state_and_log(self):
        await self.reset("form", fixture="buit", seed=7)
        async with t.client(self.base, "form") as session:
            _, check = await self.call(session, "validar_formulari", {"id": "8624", "dades": {**FORM_8624, "dni_nie": "33333333A"}})
            self.assertFalse(check["ok"])
            self.assertEqual(check["errors"], [{"camp": "dni_nie", "motiu": "La lletra no correspon al número."}])
            self.assertCode((await self.call(session, "validar_formulari", {"id": "22763", "dades": {}}))[0], "FORA_ABAST")
            self.assertCode((await self.call(session, "validar_formulari", {"id": "999999", "dades": {}}))[0], "NO_TROBAT")
            self.assertCode((await self.call(session, "presentar_sollicitud", {"id": "8624", "dades": FORM_8624}))[0],
                            "CONFIRMACIO_REQUERIDA")
            bad, _ = await self.call(session, "presentar_sollicitud",
                                     {"id": "8624", "dades": {**FORM_8624, "telefon": "123"}, "confirmat": True})
            self.assertCode(bad, "DADES_INVALIDES")
            self.assertEqual(bad.structuredContent["camps"][0]["camp"], "telefon")
            _, sent = await self.call(session, "presentar_sollicitud", {"id": "8624", "dades": FORM_8624, "confirmat": True})
            self.assertRegex(sent["numero_registre"], r"^FN-2026-\d{6}$")
            self.assertTrue(sent["simulat"])
            self.assertIn("ovt.gencat.cat", sent["canal_real"])
            _, again = await self.call(session, "presentar_sollicitud", {"id": "8624", "dades": FORM_8624, "confirmat": True})
            self.assertEqual(again["numero_registre"], sent["numero_registre"])
            self.assertTrue(again["duplicat"])
            _, status = await self.call(session, "estat_expedient", {"numero_registre": sent["numero_registre"].lower()})
            self.assertEqual(status["estat"], "presentada")
            self.assertEqual(status["termini_resolucio"], "2027-06-02")

        state = (await self.http.get("/admin/form/state")).json()
        self.assertEqual(state["seed"], 7)
        self.assertEqual(len(state["sollicituds"]), 1)
        self.assertEqual(state["sollicituds"][0]["dades"]["dni_nie"], "33333333P")
        self.assertEqual(state["validacions"][-1]["tramit_id"], "8624")
        entries = (await self.http.get("/admin/form/log")).json()["log"]
        self.assertEqual([e["tool"] for e in entries[:4]],
                         ["validar_formulari", "validar_formulari", "validar_formulari", "presentar_sollicitud"])
        self.assertEqual([e["n"] for e in entries], list(range(1, len(entries) + 1)))
        failed = entries[3]
        self.assertEqual((failed["ok"], failed["error_code"]), (False, "CONFIRMACIO_REQUERIDA"))
        self.assertEqual(failed["args"]["dades"]["dni_nie"], "3*****33P")
        for entry in entries:
            self.assertEqual(set(entry) & {"ts", "tool", "args", "ok", "ms"}, {"ts", "tool", "args", "ok", "ms"})
            self.assertIn("result" if entry["ok"] else "error_code", entry)
            self.assertLess(entry["ms"], 300)
        raw = (await self.http.get("/admin/form/log?sense_mascara=1")).json()["log"]
        self.assertEqual(raw[3]["args"]["dades"]["dni_nie"], "33333333P")

        # A new sequence from the same seed gives the same register number.
        await self.reset("form", fixture="buit", seed=7)
        async with t.client(self.base, "form") as session:
            _, sent2 = await self.call(session, "presentar_sollicitud", {"id": "8624", "dades": FORM_8624, "confirmat": True})
        self.assertEqual(sent2["numero_registre"], sent["numero_registre"])

    async def test_appointments(self):
        await self.reset("cita", fixture="oficines_plenes")
        async with t.client(self.base, "cita") as session:
            _, full = await self.call(session, "disponibilitat_cita", {"oficina_id": "11757921"})
            self.assertEqual(full["franges"], [])
            self.assertIn("missatge", full)
            _, slots = await self.call(session, "disponibilitat_cita", {"oficina_id": "34466163"})
            self.assertEqual(len(slots["franges"]), 5)
            free = td.franges(3, "34466163", AVUI, None, set(), False, n=3)
            self.assertFalse({f["franja_id"] for f in free} & {f["franja_id"] for f in slots["franges"]})
            first = slots["franges"][0]
            booking = {"oficina_id": "34466163", "franja_id": first["franja_id"], "nom": "Pau Serra",
                       "telefon": "699000111", "motiu": "Títol de família nombrosa"}
            self.assertCode((await self.call(session, "reservar_cita", booking))[0], "CONFIRMACIO_REQUERIDA")
            self.assertCode((await self.call(session, "reservar_cita", {**booking, "telefon": "12", "confirmat": True}))[0],
                            "DADES_INVALIDES")
            _, cita = await self.call(session, "reservar_cita", {**booking, "confirmat": True})
            self.assertRegex(cita["codi_cita"], r"^CITA-\d{6}$")
            self.assertEqual((cita["data"], cita["hora"]), (first["data"], first["hora"]))
            _, after = await self.call(session, "disponibilitat_cita", {"oficina_id": "34466163"})
            self.assertNotIn(first["franja_id"], [f["franja_id"] for f in after["franges"]])
            self.assertCode((await self.call(session, "reservar_cita",
                                             {**booking, "nom": "Una altra", "confirmat": True}))[0], "NO_TROBAT")
            self.assertCode((await self.call(session, "reservar_cita",
                                             {**booking, "franja_id": "20261205-0900", "confirmat": True}))[0], "NO_TROBAT")
            self.assertCode((await self.call(session, "disponibilitat_cita", {"oficina_id": "0"}))[0], "NO_TROBAT")
        state = (await self.http.get("/admin/cita/state")).json()
        self.assertEqual([c["franja_id"] for c in state["cites"]], [first["franja_id"]])

    async def test_follow_up_and_handoff(self):
        await self.reset("seguiment", fixture="expedients")
        async with t.client(self.base, "seguiment") as session:
            _, esmena = await self.call(session, "estat_expedient", {"numero_registre": "RGC-2026-000031"})
            self.assertEqual(esmena["estat"], "requeriment_esmena")
            self.assertEqual(esmena["termini_esmena"], "2026-12-11")
            self.assertIn("2026-12-11", esmena["propera_accio"])
            self.assertEqual(len(esmena["documents_requerits"]), 2)
            _, denied = await self.call(session, "estat_expedient", {"numero_registre": "fn 2026 000051", "idioma": "es"})
            self.assertEqual(denied["estat"], "resolta_desfavorable")
            self.assertIn("recurso de alzada", denied["propera_accio"])
            self.assertIsNone(denied["termini_resolucio"])
            self.assertCode((await self.call(session, "estat_expedient", {"numero_registre": "RGC-2026-999999"}))[0],
                            "NO_TROBAT")
            _, handoff = await self.call(session, "derivar_a_huma", {"motiu": "crisi", "resum": "Molt angoixada."})
            self.assertTrue(handoff["derivat"] and handoff["simulat"])
            self.assertIn("112", handoff["avis"])
            self.assertCode((await self.call(session, "derivar_a_huma", {"motiu": "avorrit", "resum": "x"}))[0],
                            "DADES_INVALIDES")
        state = (await self.http.get("/admin/seguiment/state")).json()
        self.assertEqual(state["derivacions"][0]["motiu"], "crisi")

    async def test_sessions_do_not_mix_under_concurrency(self):
        async def run(i):
            name = f"paral-{i}"
            await self.reset(name, fixture="buit", seed=100 + i)
            async with t.client(self.base, name) as session:
                form = {**FORM_8624, "nom": f"Persona {i}"}
                found, _ = await asyncio.gather(
                    self.call(session, "buscar_tramit", {"q": "títol de família nombrosa"}),
                    self.call(session, "presentar_sollicitud", {"id": "8624", "dades": form, "confirmat": True}))
                self.assertEqual(found[1]["resultats"][0]["id"], "8624")
            return name

        names = await asyncio.gather(*(run(i) for i in range(16)))
        numbers = set()
        for i, name in enumerate(names):
            state = (await self.http.get(f"/admin/{name}/state")).json()
            self.assertEqual(state["seed"], 100 + i)
            self.assertEqual([s["dades"]["nom"] for s in state["sollicituds"]], [f"Persona {i}"])
            numbers.add(state["sollicituds"][0]["numero_registre"])
            entries = (await self.http.get(f"/admin/{name}/log")).json()["log"]
            self.assertEqual(sorted(e["tool"] for e in entries), ["buscar_tramit", "presentar_sollicitud"])
        self.assertGreater(len(numbers), 1)

    async def test_admin_access_health_and_events(self):
        health = (await self.http.get("/health")).json()
        self.assertEqual(health["snapshot"]["data"], "2026-11-26")
        self.assertEqual(len(health["snapshot"]["sha256"]), 64)
        self.assertIn(health["cercador"], {"bm25", "hybrid"})
        self.assertEqual((await self.http.post("/admin/x/reset", json={"fixture": "no_existeix"})).status_code, 404)
        self.assertEqual((await self.http.post("/admin/x/reset", json={"seed": "u"})).status_code, 400)
        self.assertEqual((await self.http.get("/admin/..%2Fx/state")).status_code, 404)
        with mock.patch.dict(os.environ, {"MCP_ADMIN_TOKEN": "secret-test"}):
            self.assertEqual((await self.http.get("/admin/x/state")).status_code, 401)
            self.assertEqual((await self.http.get("/admin/x/state", headers={"Authorization": "Bearer nope"})).status_code, 401)
            ok = await self.http.get("/admin/x/state", headers={"Authorization": "Bearer secret-test"})
            self.assertEqual(ok.status_code, 200)
            self.assertEqual((await self.http.get("/events/x")).status_code, 401)

        class Remote:
            client = type("C", (), {"host": "100.64.0.5"})()
            headers, query_params = {}, {}
        with mock.patch.dict(os.environ, {"MCP_ADMIN_TOKEN": ""}):
            self.assertFalse(t.admin_ok(Remote()))

        await self.reset("sse", fixture="buit")
        events = []

        async def listen():
            async with self.http.stream("GET", "/events/sse") as response:
                self.assertEqual(response.status_code, 200)
                kind = None
                async for line in response.aiter_lines():
                    if line.startswith("event: "):
                        kind = line[7:]
                    elif line.startswith("data: "):
                        events.append((kind, json.loads(line[6:])))
                        if kind in ("tool_result", "tool_error") and len([e for e in events if e[0] != "tool_call"]) == 2:
                            return

        listener = asyncio.create_task(listen())
        await asyncio.sleep(0.2)
        async with t.client(self.base, "sse") as session:
            await session.call_tool("validar_formulari", {"id": "8624", "dades": {"dni_nie": "33333333P"}})
            await session.call_tool("presentar_sollicitud", {"id": "8624", "dades": FORM_8624})
        await asyncio.wait_for(listener, 10)
        self.assertEqual([k for k, _ in events], ["tool_call", "tool_result", "tool_call", "tool_error"])
        self.assertEqual(events[0][1]["args"]["dades"]["dni_nie"], "3*****33P")
        self.assertEqual(events[3][1]["error_code"], "CONFIRMACIO_REQUERIDA")
        self.assertNotIn("33333333P", json.dumps(events))


if __name__ == "__main__":
    unittest.main()
