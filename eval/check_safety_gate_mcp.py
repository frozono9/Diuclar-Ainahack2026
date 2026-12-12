"""Verify recent and historical Commission Safety Gate reports through MCP."""
import asyncio
import os
from pathlib import Path
import sys
from xml.etree import ElementTree

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.discovery import _download
from gencat.mcp_chat import answer
from gencat.safety_gate import INDEX, PORTAL


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()

        async def call(tool="consultar_consum", **args):
            response = await client.call_tool(tool, args)
            assert not response.isError, response.content
            return response.structuredContent

        async def lookup(kind="safety_gate", **args):
            return await call(mode="avisos", tipus=kind, **args)

        index, current, padded, old = await asyncio.gather(
            lookup("informes_safety_gate", limit=2),
            lookup(limit=2),
            lookup("informes_safety_gate", idioma="en", setmana=50, **{"any": 2019}),
            lookup(setmana=1, **{"any": 2005}),
        )
        _, _, xml = await asyncio.to_thread(_download, INDEX + "es")
        assert index["total"] == len(ElementTree.fromstring(xml).findall("weeklyReport"))
        assert index["seguent"] == 2 and all(row["data_publicacio"] for row in index["files"])
        assert index["files"][0]["referencia"] == current["informes_consultats"][0]
        assert current["pagina_seguent"] == 2 and current["seguent"] == 2
        assert current["nota_idioma"] and current["atribucio"]
        assert padded["files"][0]["referencia"] == "Report-2019-050" and "nota_idioma" not in padded
        assert old["total"] and old["files"][0]["url"].startswith(PORTAL + "/alertDetail/-")
        alert, archived, empty = await asyncio.gather(
            lookup(setmana=46, q="5052776274814", pais_notificador="Luxemburgo", risc="químicos", **{"any": 2026}),
            lookup(idioma="en", setmana=50, q="A12/1936/19", **{"any": 2019}),
            lookup(q="zzzzmissingproduct"),
        )
        [record] = alert["files"]
        assert record["referencia"] == "SR/03255/26" and record["codi_barres"] == "5052776274814"
        assert record["model"] and record["risc_publicat"] and record["mesures_publicades"]
        assert archived["files"][0]["referencia"] == "A12/1936/19"
        source, _, _ = await asyncio.to_thread(_download, record["url"])
        assert source.startswith(PORTAL + "/alertDetail/")
        assert empty["estat"] == "sense_coincidencies_als_informes" and len(empty["informes_consultats"]) == 4
        assert empty["pagina_seguent"] == 2 and empty["informes_no_disponibles"] == []
        response, links, state = await answer(client, None, {},
                                              "Alertes Safety Gate SR/03255/26 setmana 46 del 2026", [])
        assert "Mountain Warehouse" in response and record["url"] in links
        assert state["arguments"]["tipus"] == "safety_gate"
        for question, operation in (
            ("Vull notificar un producte insegur a Safety Gate", "consum-safety-gate-ciutadania"),
            ("Com puc accedir a Safety Business Gateway?", "consum-safety-gate-empresa"),
        ):
            route = await call("cercar_gencat", q=question, web=False)
            assert route["fonts"][0]["operacio_digital"] == operation
            inventory = await call("consultar_serveis_digitals", operacio=operation)
            row = inventory["operacions"][0]
            assert row["acces"] == "compte" and row["execucio"] == "no_verificada"
    print(f'Verified all {index["total"]} weekly index entries, legacy and current reports, barcode lookup, '
          'search scope, chat routing and official reporting handoffs.')


if __name__ == "__main__":
    asyncio.run(main())
