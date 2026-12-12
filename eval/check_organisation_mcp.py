"""Verify the published organisational hierarchy and location-specific contact cards."""
import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from gencat.mcp_chat import answer
from gencat.organisation import BRANCHES


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"])
    async with stdio_client(config) as streams, ClientSession(*streams) as session:
        await session.initialize()

        async def call(name="consultar_organigrama", **args):
            response = await session.call_tool(name, args)
            assert not response.isError, response.content
            return response.structuredContent

        results = await call(q="Departament de Salut", limit=2)
        assert results["total_organismes_font"] > 8_000
        assert results["files_font"] > results["total_organismes_font"]
        assert results["resultats"][0]["codi"] == "2803"
        [centre] = (await call(mode="fitxa", codi="12844"))["resultats"]
        assert centre["estat_fitxa"] == "correcte"
        assert len({row["municipi"] for row in centre["seus"]}) == 5
        assert any(row.get("telefons") for row in centre["seus"])
        assert (await call(mode="fitxa", codi="87654321"))["estat"] == "codi_no_publicat"

        parents = await call(mode="superiors", codi="17058", limit=20)
        assert parents["estat_cadena"] == "completa"
        assert [row["codi"] for row in parents["resultats"][:2]] == ["17056", "12844"]
        missing_parent = await call(mode="superiors", codi="10038")
        assert missing_parent["estat_cadena"] == "superior_no_publicat"
        assert missing_parent["codi_superior_pendent"] == "19608"
        [nested] = (await call(mode="unitats", codi="12844", q="Centre de Mediació Social", descendents=True))["resultats"]
        assert nested["codi"] == "17058"
        assert (await call(mode="unitats", codi="12844", q="Centre de Mediació Social"))["total"] == 0

        branch_counts = {"sim": (40, 52), "oavd": (6, 8), "restaurativa": (5, 5)}
        for branch, (units, locations) in branch_counts.items():
            result = await call(mode="unitats", codi=BRANCHES[branch], contactes=True, limit=50)
            assert result["total"] == units
            assert sum(len(unit["seus"]) for unit in result["resultats"]) == locations
            assert all(unit["estat_fitxa"] == "correcte" for unit in result["resultats"])

        [victim] = (await call(mode="unitats", codi="17174", municipi="Manresa", contactes=True))["resultats"]
        assert [row["municipi"] for row in victim["seus"]] == ["Manresa"]
        assert victim["seus"][0]["telefons"] == ["93 693 04 30"]
        [cambrils] = (await call(mode="unitats", codi="17056", municipi="Cambrils", contactes=True))["resultats"]
        assert len(cambrils["seus"]) == 4 and all(row["telefons"] for row in cambrils["seus"])
        for operation in ("mediacio-sim-organigrama", "justicia-oavd-organigrama",
                          "justicia-equips-restaurativa", "generalitat-adreces-telefons"):
            [row] = (await call("consultar_serveis_digitals", operacio=operation))["operacions"]
            assert row["execucio"] == "consulta_publica" and row["auditoria"]["guia"] == "enllac_confirmat"

        for question, text_expected, url_expected in (
            ("Quin telèfon té l'oficina d'atenció a la víctima del delicte a Manresa?", "93 693 04 30", "objectID=21484"),
            ("On és el servei d'informació mediadora de Cambrils?", "977 368 190", "objectID=17068"),
            ("Equip de justícia restaurativa a Girona", "972 94 25 67", "objectID=17004"),
            ("Organigrama del Departament de Salut", "codi 2803", "objectID=2803"),
        ):
            text, links, state = await answer(session, None, {}, question, [])
            assert state["eina"] == "consultar_organigrama", (question, state, text)
            assert text_expected in text and any(url_expected in url for url in links), (question, text, links)
        _, _, first = await answer(session, None, {}, "Quina OAVD hi ha a Manresa?", [])
        text, _, following = await answer(session, None, {}, "I a Girona?", [{"ultima_eina": first}])
        assert following["arguments"]["municipi"] == "Girona" and "Manresa" not in text
        print(f'{results["total_organismes_font"]} organisations, hierarchy, and 51 justice office contact cards verified.')


if __name__ == "__main__":
    asyncio.run(main())
