"""Verify RAPNA's current and historical public searches through MCP."""
import asyncio
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.discovery import _download
from gencat.mcp_chat import answer
from gencat.rapna import PORTAL, ROUTES


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()

        async def lookup(kind="rapna", **args):
            response = await client.call_tool("consultar_consum", {"mode": "avisos", "tipus": kind, **args})
            assert not response.isError, response.content
            return response.structuredContent

        current, historical, filters, detail, historic, document = await asyncio.gather(
            lookup(limit=2),
            lookup("rapna_arxiu", limit=2),
            lookup("rapna_filtres", limit=100),
            lookup(referencia="162/2026", risc="asfixia", **{"any": 2026}),
            lookup("rapna_arxiu", referencia="363/2021", des_de="2022-03-20", fins_a="2022-03-24"),
            lookup("rapna_document", referencia="363/2021"),
        )
        assert current["seguent"] == historical["seguent"] == 2
        assert current["camp_data"] == "publicacio_web" and historical["camp_data"] == "alta"
        [record] = detail["files"]
        assert record["url"].startswith(PORTAL + "notificacion/")
        assert record["tipus_risc"] == "Asfixia" and record["mesures_publicades"] == "Retirada del mercado"
        assert record["risc_publicat"] and "SQUISHY" in record["titol"]
        source, _, _ = await asyncio.to_thread(_download, record["url"])
        assert source == record["url"]
        assert historic["files"][0]["document_publicat"] == "363-2021.pdf"
        assert historic["files"][0]["data_alta"] == "2022-03-23"
        assert document["estat"] == "text_public" and "GASGAS" in document["text_pagina"]
        assert (await lookup("rapna_document", referencia="363/2021", pagina=100))["estat"] == "pagina_inexistent"
        category = next(r["codi"] for r in filters["files"] if r["classe"] == "categoria" and r["titol"] == "Juguetes")
        agency = next(r["codi"] for r in filters["files"] if r["classe"] == "organ" and r["titol"] == "Principado de Asturias")
        page = await lookup(categoria_id=category, organ_id=agency, limit=4)
        offset = await lookup(categoria_id=category, organ_id=agency, limit=2, inici=1)
        assert page["total"] == offset["total"] > 3
        assert all(r["categoria"] == "Juguetes" and r["organ_notificador"] == "Principado de Asturias" for r in page["files"])
        assert page["files"][1:3] == offset["files"]
        empty = await lookup(q="zzzzzmissingproduct")
        assert empty["estat"] == "sense_coincidencies" and empty["total"] == 0
        invalid = await client.call_tool("consultar_consum", {"mode": "avisos", "tipus": "rapna", "des_de": "2026-12-01",
                                                             "fins_a": "2026-01-01"})
        assert invalid.isError
        for question, kind, expected in (
            ("Cerca l’alerta RAPNA 162/2026", "rapna", "SQUISHY"),
            ("Busca en l’arxiu de RAPNA 363/2021", "rapna_arxiu", "GASGAS"),
            ("Llegeix el PDF de l’arxiu de RAPNA 363/2021", "rapna_document", "GASGAS"),
        ):
            text, links, state = await answer(client, None, {}, question, [])
            assert expected in text and ROUTES[kind] in links
            assert state["arguments"]["tipus"] == kind
    print(f'Verified {current["total"]} current and {historical["total"]} historical RAPNA notifications, '
          f'{filters["total"]} filter options, public PDF text, pagination and chat routing.')


if __name__ == "__main__":
    asyncio.run(main())
