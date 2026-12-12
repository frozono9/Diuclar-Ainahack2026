"""Verify regional ATM fares, official calculators and published card routes through MCP."""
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
from gencat.regional_atm import NOTICES, PORTALS


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()

        async def call(tool="consultar_tmobilitat", **args):
            response = await client.call_tool(tool, args)
            assert not response.isError, response.content
            return response.structuredContent

        regions = ("girona", "lleida", "tarragona")
        fare_tables = await asyncio.gather(*(call(ambit=region, titol="T-MES", zones=2, **{"any": 2026}) for region in regions))
        assert [r["files"][0]["imports"][0]["preu_eur"] for r in fare_tables] == ["40.00", "31.95", "40.15"]
        assert all(len(r["files"]) == len(r["files"][0]["imports"]) == 1 for r in fare_tables)
        points = await asyncio.gather(*(call(mode="punts", ambit=region, limit=2) for region in regions))
        cities = await asyncio.gather(*(call(mode="municipis", ambit=region, limit=2) for region in regions))
        assert all(r["total"] > 100 and len(r["files"]) == 2 and r["seguent"] == 2 for r in points + cities)
        assert all(row["adreca"] and row["municipi"] for r in points for row in r["files"])
        limits = await call(mode="punts", ambit="lleida", servei="duplicats_t16")
        assert limits["estat"] == "codis_de_servei_no_publicats"
        journeys = await asyncio.gather(*(
            call(mode="trajecte", ambit=region, municipi=origin, desti=destination)
            for region, origin, destination in (
                ("girona", "Girona", "Salt"), ("lleida", "Sunyer", "Torres de Segre"),
                ("tarragona", "la Nou de Gaià", "la Riera de Gaià"),
            )
        ))
        assert [r["zones"] for r in journeys] == [1, 1, 1]
        assert [r["excepcio_limitrof"] for r in journeys] == [False, True, True]
        assert all(r["validesa_itinerari_concret"] == "no_verificada" for r in journeys)
        editions = await call(mode="anuncis", ambit="girona", **{"any": 2026})
        assert editions["font"] == NOTICES and editions["total"] == 2
        correction = next(row for row in editions["files"] if "Correcció" in row["tipus"])
        _, _, pdf = await asyncio.to_thread(_download, correction["url"], timeout=15)
        assert pdf.startswith(b"%PDF")
        historical = await call(mode="anuncis", ambit="lleida", **{"any": 2025})
        assert any(row["any"] == 2025 for row in historical["files"])
        assert (await call(ambit="lleida", **{"any": 2000}))["estat"] == "any_no_publicat"
        text, links, state = await answer(client, None, {}, "Quantes zones entre Girona i Salt a l’ATM de Girona?", [])
        assert "1 zona" in text and PORTALS["girona"] + "comptador-de-zones/" in links
        assert state["arguments"]["ambit"] == "girona"
        text, links, state = await answer(client, None, {}, "Quant costa la T-MES de 2 zones a l’ATM de Girona?", [])
        assert "40,00" in text and PORTALS["girona"] + "tarifes/" in links
        assert state["arguments"]["ambit"] == "girona"
        for question, operation in (
            ("On veig la caducitat targeta ATM Lleida?", "atm-lleida-caducitat"),
            ("Com puc sol·licitar la T-16 ATM Camp de Tarragona?", "atm-tarragona-t16"),
        ):
            route = await call("cercar_gencat", q=question, web=False)
            assert route["fonts"][0]["operacio_digital"] == operation, route
            row = (await call("consultar_serveis_digitals", operacio=operation))["operacions"][0]
            assert row["execucio"] == "no_verificada" and row["auditoria"]["guia"] == "enllac_confirmat"
        guarded = await call("cercar_gencat", q="Caducitat ATM Lleida 00 1234 5678 90", web=False)
        assert guarded["estat"] == "consulta_privada"
    print("Verified three regional fare tables, tariff notices, zone calculations and recharge points.")
    print("Calculator entries:", [r["total"] for r in cities], "Recharge listings:", [r["total"] for r in points])


if __name__ == "__main__":
    asyncio.run(main())
