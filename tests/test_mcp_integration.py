"""Exercise the Gencat server using the official MCP client over real transports."""
import asyncio
import os
import socket
import sys
import unittest
from datetime import timedelta

import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from gencat.mcp_server import mcp


class GencatMCPTests(unittest.IsolatedAsyncioTestCase):
    async def check_tools(self, session):
        await session.initialize()
        listing = await session.list_tools()
        self.assertEqual({tool.name for tool in listing.tools},
                         {"buscar_tramit", "ver_tramit", "cercar_gencat", "llegir_pagina", "explorar_directori", "cercar_dades_obertes", "consultar_dades_obertes", "consultar_optimot", "consultar_tramit_municipal", "consultar_oac_mobil", "consultar_butlletins", "consultar_esport", "consultar_registres_esportius", "consultar_tribunal_esport", "consultar_registres_alimentaris", "consultar_equipaments", "consultar_ocupacio_publica", "consultar_aigua", "consultar_fgc", "consultar_fgc_temps_real", "consultar_contractacio", "consultar_ajuts", "consultar_aire", "consultar_serveis_digitals", "consultar_educacio", "consultar_universitats", "consultar_cultura", "consultar_centres_salut", "consultar_normativa", "cercar_dogc", "consultar_biblioteques", "consultar_transit_viari", "consultar_habitatge", "consultar_consum", "consultar_drets_passatgers", "consultar_tmobilitat", "consultar_moute", "consultar_mapa_moute", "consultar_cartografia", "consultar_fauna", "consultar_caca", "consultar_activitat_ambiental", "consultar_avaluacio_ambiental", "consultar_entitats_ambientals", "consultar_certificacions_ambientals", "consultar_acords_climatics", "consultar_compensacio_emissions", "consultar_seus_judicials", "consultar_serveis_mediacio", "consultar_organigrama", "consultar_planejament", "consultar_accio_comunitaria", "consultar_activitats_civiques", "consultar_voluntariat", "consultar_proteccio_civil", "consultar_inundacions", "consultar_agricultura", "consultar_maquinaria_agricola", "consultar_sanitat_vegetal", "consultar_roesp", "consultar_boscos", "consultar_pesca_continental", "consultar_meteocat", "consultar_platges", "consultar_energia", "consultar_residus", "consultar_ajuntament", "planificar_fet_vital"})
        self.assertTrue(all(tool.annotations.readOnlyHint for tool in listing.tools))

        search, detail = await asyncio.gather(
            session.call_tool("buscar_tramit", {"q": "renda garantida"}),
            session.call_tool("ver_tramit", {"id": "22763"}),
        )
        self.assertFalse(search.isError, search.content)
        self.assertFalse(detail.isError, detail.content)
        results = search.structuredContent["resultats"]
        self.assertLessEqual(len(results), 5)
        self.assertTrue({"21221", "21222"} <= {hit["id"] for hit in results})
        self.assertTrue(all(len(hit["que_es"]) <= 200 for hit in results))
        self.assertEqual(detail.structuredContent["font"], search.structuredContent["font"])
        self.assertTrue(detail.structuredContent["url_fitxa"].startswith("https://"))
        self.assertGreater(len(detail.structuredContent["modalitats"]), 1)

        variant = await session.call_tool("ver_tramit", {"id": "22763", "modalitat": 1})
        self.assertFalse(variant.isError, variant.content)
        self.assertEqual(len(variant.structuredContent["modalitats"]), 1)
        self.assertIn("canals", variant.structuredContent["modalitats"][0]["passos"][0])

        for name, args in (
            ("cercar_dades_obertes", {"q": "user@example.com"}),
            ("consultar_optimot", {"q": "user@example.com"}),
            ("consultar_tramit_municipal", {"id": "11090", "municipi": "user@example.com"}),
            ("consultar_dades_obertes", {"dataset": "re9t-u2qe", "data_des_de": "2026-01-01"}),
            ("consultar_dades_obertes", {"dataset": "re9t-u2qe", "ordenar_per": "data DESC"}),
            ("consultar_dades_obertes", {"dataset": "v366-9743", "filtres": {"$limit": "300"}}),
            ("buscar_tramit", {"q": "   "}),
            ("buscar_tramit", {"q": "a" * 501}),
            ("ver_tramit", {"id": "../catalog"}),
            ("ver_tramit", {"id": "9999999999999999"}),
            ("ver_tramit", {"id": "22763", "modalitat": 999}),
            ("llegir_pagina", {"url": "https://gencat.cat.example.com/"}),
            ("llegir_pagina", {"url": "https://gencat.cat@www.example.com/"}),
        ):
            with self.subTest(name=name, args=args):
                result = await session.call_tool(name, args)
                self.assertTrue(result.isError, result.content)
        empty = await session.call_tool("buscar_tramit", {"q": "???"})
        self.assertFalse(empty.isError, empty.content)
        self.assertEqual(empty.structuredContent["resultats"], [])

        health = await session.call_tool("buscar_tramit", {"q": "he perdut la targeta del metge"})
        self.assertFalse(health.isError, health.content)
        self.assertEqual(health.structuredContent["resultats"][0]["id"], "8144")

        service = await session.call_tool("cercar_gencat", {"q": "Com demano cita en una OAC?"})
        self.assertFalse(service.isError, service.content)
        self.assertEqual(service.structuredContent["estat"], "servei")
        self.assertIn("/demanar-cita", service.structuredContent["fonts"][0]["url"])

        directory = await session.call_tool("cercar_gencat", {"q": "Tauler electrònic", "web": False})
        self.assertFalse(directory.isError, directory.content)
        hit = directory.structuredContent["fonts"][0]
        self.assertEqual(hit["url"], "https://tauler.seu-e.cat/inici?idEns=1")
        self.assertEqual(hit["font"], "https://web.gencat.cat/ca/seu-electronica")

        listing = await session.call_tool("explorar_directori", {"font": hit["font"], "limit": 2})
        self.assertFalse(listing.isError, listing.content)
        self.assertEqual(listing.structuredContent["seguent"], 2)
        self.assertEqual(len(listing.structuredContent["elements"]), 2)

        followup = await session.call_tool("cercar_gencat", {"q": "I si em falta algun paper?"})
        self.assertFalse(followup.isError, followup.content)
        self.assertEqual(followup.structuredContent["estat"], "cal_context")
        self.assertEqual(followup.structuredContent["tramits"], [])

        contextual = await session.call_tool("cercar_gencat", {
            "q": "I si em falta algun paper?", "tramit_id": "21221",
        })
        self.assertFalse(contextual.isError, contextual.content)
        self.assertEqual(contextual.structuredContent["tramits"][0]["id"], "21221")

    async def test_stdio(self):
        parameters = StdioServerParameters(
            command=sys.executable, args=["-m", "gencat.mcp_server"], env=dict(os.environ)
        )
        async with stdio_client(parameters) as (read, write):
            async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=90)) as session:
                await self.check_tools(session)

    async def test_streamable_http(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(mcp.streamable_http_app(), log_level="error"))
            running = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(10):
                    while not server.started:
                        if running.done():
                            await running
                            self.fail("MCP HTTP server stopped before starting")
                        await asyncio.sleep(0.01)
                async with streamable_http_client(f"http://127.0.0.1:{port}/mcp") as (read, write, _):
                    async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=90)) as session:
                        await self.check_tools(session)
            finally:
                server.should_exit = True
                await running
