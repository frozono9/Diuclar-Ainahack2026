"""Verify the official fare, zone and service-point data through MCP."""
import asyncio
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.mcp_chat import answer
from gencat.tmobilitat import CATALOGUE, FARES, MAP


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()

        async def call(tool="consultar_tmobilitat", **args):
            response = await client.call_tool(tool, args)
            assert not response.isError, response.content
            return response.structuredContent

        fares, city, metro, long_trip, points, services, special = await asyncio.gather(
            call(titol="T-usual", zones=2, **{"any": 2026}),
            call(mode="municipis", municipi="Berga"),
            call(mode="trajecte", municipi="Barcelona", desti="Sant Cugat del Vallès"),
            call(mode="trajecte", municipi="Barcelona", desti="Berga"),
            call(mode="punts", municipi="Barcelona", servei="duplicats_t16", limit=2),
            call(mode="serveis", limit=100),
            call(mode="titols", titol="T-16"),
        )
        assert fares["font"] == FARES and fares["any_publicat"] == 2026
        assert [r["preu_eur"] for r in fares["files"][0]["imports"]] == ["30.55"]
        assert city["files"][0]["sector_tarifari"] == "7F"
        assert metro["zones"] == 1 and metro["desti"]["sector_tarifari"] == "2C"
        assert long_trip["zones"] == 7 and long_trip["validesa_itinerari_concret"] == "no_verificada"
        assert points["files"] and all("duplicats_t16" in row["serveis_publicats"] for row in points["files"])
        assert points["obertura_en_temps_real"] == "no_verificada"
        assert any(r["codi"] == "duplicats_t16" for r in services["files"])
        [t16] = special["files"]
        assert special["font"] == CATALOGUE and "primera emissió" in t16["import_publicat"]
        youth, discount, past, all_cities, all_points = await asyncio.gather(
            call(titol="T-jove", zones=7),
            call(titol="T-usual FM/FN", zones=1, perfil="especial"),
            call(**{"any": 2000}),
            call(mode="municipis", limit=1),
            call(mode="punts", limit=1),
        )
        assert youth["files"][0]["imports"][0]["preu_eur"] == "45.50"
        assert [row["preu_eur"] for row in discount["files"][0]["imports"]] == ["11.40"]
        assert past["estat"] == "any_no_publicat" and not past["files"]
        assert all_cities["total"] > 300 and all_points["total"] > 1000
        unknown = await call(mode="trajecte", municipi="Barcelona", desti="zzzzunknown")
        assert unknown["estat"] == "municipi_no_identificat"
        for question, mode, source, expected in (
            ("Quant costa la T-usual de 2 zones?", "tarifes", FARES, "30,55"),
            ("Quantes zones entre Montcada i Reixac i Barcelona?", "trajecte", MAP, "1 zona"),
            ("Quant costa la T-16?", "titols", CATALOGUE, "primera emissió"),
        ):
            text, links, state = await answer(client, None, {}, question, [])
            assert expected in text and source in links and state["arguments"]["mode"] == mode, (text, state)
        for question, operation in (
            ("Vull bloquejar la targeta T-mobilitat", "tmobilitat-bloqueig"),
            ("On puc descarregar la factura de la T-mobilitat?", "tmobilitat-factures"),
        ):
            result = await call("cercar_gencat", q=question, web=False)
            assert result["fonts"][0]["operacio_digital"] == operation
            row = (await call("consultar_serveis_digitals", operacio=operation))["operacions"][0]
            assert row["acces"] == "compte" and row["execucio"] == "no_verificada"
            assert row["auditoria"]["guia"] == "enllac_confirmat"
    print(f'Verified ATM fares, {all_cities["total"]} named municipalities, {all_points["total"]} published points, '
          f'{services["total"]} service codes and account handoffs.')


if __name__ == "__main__":
    asyncio.run(main())
