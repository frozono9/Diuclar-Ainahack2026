"""Exercise the live climate office annex, programme archive and official handoffs."""
import asyncio
import sys
from decimal import Decimal

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from gencat.discovery import _download
from gencat.mcp_chat import answer


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"])
    async with stdio_client(config) as streams, ClientSession(*streams) as session:
        await session.initialize()

        async def call(name="consultar_acords_climatics", **args):
            result = await session.call_tool(name, args)
            assert not result.isError, result.content
            return result.structuredContent

        sheets = await call(mode="fulls_factors")
        assert {row["full"] for row in sheets["resultats"]} == {"A1", "A2", "A3", "B1", "B2", "C", "D"}
        counts = {}
        for sheet in ("A1", "A2", "A3", "B1", "B2", "C", "D"):
            results = await call(mode="factors_transport", full=sheet, limit=2)
            assert results["estat"] == "resultats_publicats" and results["total"] > 10, results
            counts[sheet] = results["total"]
        [bike] = (await call(mode="factors_transport", full="C", q="bicicleta", km=100))["resultats"]
        [factor] = bike["factors"]
        assert factor["unitat_font"] == "kWh/100 km" and factor["unitat_resultat"] == "kWh"
        assert abs(Decimal(factor["quantitat"]) - Decimal(".606")) < Decimal(".00001")
        petrol = await call(mode="factors_transport", full="B1", q="turismes gasolina mini", km=100)
        assert petrol["resultats"][0]["factors"][0]["quantitat"] == "10.9613", petrol
        [technology] = (await call(mode="factors_transport", full="D", q="gasolina posteriors", limit=1))["resultats"]
        assert technology["any_aplicacio_font"] == "2005", technology

        [latest] = (await call(mode="balancos", any=2025))["resultats"]
        assert latest["inventaris_validats"] == 172 and latest["emissions_validades_tco2e"] == 3622546, latest
        assert latest["estat_font"] == "resum_public_informe_per_correu" and latest["any_inventari"] == 2024
        old = await call(mode="balancos", any=2020)
        assert len(old["resultats"]) == 2 and all(row["format"] == "pdf" for row in old["resultats"]), old
        _, _, content = _download(old["resultats"][0]["url"], pdf_max_bytes=9_000_000, timeout=18)
        assert content.startswith(b"%PDF-")
        calc = await call(mode="calculadores", any=2025)
        assert any(row["versio_font"] == 2026 and row["format"] == "xlsm" for row in calc["resultats"])
        measure = await call(mode="mesures", q="fotovoltaica autoconsum")
        assert measure["total"] and measure["resultats"][0]["format"] == "pdf"
        participants = await call(mode="adherits")
        assert participants["estat"] == "consulta_client_no_verificada" and participants["url"].endswith("/index.html")

        result, links, state = await answer(session, None, {}, "Consum elèctric d’una bicicleta en 100 km", [])
        assert "kWh" in result and state["arguments"]["full"] == "C" and links, (result, links, state)
        query = "Com puc adherir-me al programa d’acords voluntaris?"
        [handoff] = (await call("consultar_serveis_digitals", operacio="clima-pav-adhesio"))["operacions"]
        assert handoff["acces"] == "identificacio_digital" and handoff["execucio"] == "no_verificada", handoff
        found = await call("cercar_gencat", q=query, web=False)
        assert found["fonts"][0].get("operacio_digital") == "clima-pav-adhesio", found
        print(counts, sum(counts.values()), "factor, consumption and technology rows")
        print("Verified annual report PDF, 2025 figures, public directory handoff, calculations and discovery.")


if __name__ == "__main__":
    asyncio.run(main())
