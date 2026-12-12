"""Verify the Generalitat's public voluntary offset records and purchase handoffs."""
import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from gencat.mcp_chat import answer


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"])
    async with stdio_client(config) as streams, ClientSession(*streams) as session:
        await session.initialize()

        async def call(name="consultar_compensacio_emissions", **args):
            result = await session.call_tool(name, args)
            assert not result.isError, result.content
            return result.structuredContent

        results = await call()
        pools = {row["bossa"]: row for row in results["resultats"]}
        assert all(pools[num]["estat_font"] == "exhaurida" for num in range(1, 5)), pools
        assert pools[5]["estat_font"] == "disponible" and pools[5]["quantitat_disponible"] is None, pools
        assert pools[5]["estat_fitxa_projectes"] == "sollicitud_per_correu", pools
        purchase = await call(mode="compra")
        operator = purchase["operador"]
        assert operator["preu_base_eur_font"] == "10" and operator["correu_operador_publicat"] == "compensacionscat@sendeco2.com"
        assert operator["preu_final"] == "pendent_pressupost_operador" and operator["estat_compra"] == "no_verificada"

        issues = await call(mode="credits_projectes", limit=2)
        assert issues["total"] == 50 and issues["estat"] == "lectura_parcial"
        audits = {row["bossa"]: row for row in issues["auditoria_bosses"]}
        assert audits[4]["credits_resum_font"] == audits[4]["credits_sumats_fitxes"] == 5359, audits
        assert audits[3]["credits_resum_font"] == 7720 and audits[3]["credits_sumats_fitxes"] == 7719, audits
        assert audits[5]["estat_font"] == "sollicitud_per_correu", audits
        second = await call(mode="credits_projectes", inici=issues["seguent"], limit=1)
        assert second["resultats"][0]["codi"] not in {row["codi"] for row in issues["resultats"]}
        [project] = (await call(mode="credits_projectes", codi="2016-CB-005-2022-B4"))["resultats"]
        assert project["credits_generats_font"] == 18 and project["url"].endswith("#page=2"), project
        assert "Ampans" in project["entitat_extracte"], project

        [purchase_row] = (await call(mode="compres_publicades", bossa=5, q="Ajuntament de Barcelona"))["resultats"]
        assert purchase_row["credits_compra_publicada"] == 30, purchase_row
        [older_call] = (await call(mode="convocatories", any=2025))["resultats"]
        assert older_call["projectes_aprovats_font"] == 4
        [published_call] = (await call(mode="convocatories", any=2026))["resultats"]
        assert published_call["termini_pin_fi_font"] == "2026-06-30", published_call
        assert any("TER/1281/2026" in doc["nom"] for doc in published_call["documents"]), published_call

        text, urls, state = await answer(session, None, {}, "Quin preu tenen els crèdits de GEH?", [])
        assert "10 €" in text and any("sendeco2" in url for url in urls), (text, urls, state)
        assert state["eina"] == "consultar_compensacio_emissions"
        text, urls, state = await answer(session, None, {}, "Fitxa del projecte 2016-CB-005-2022-B4", [])
        assert "18 crèdits generats" in text and any("page=2" in url for url in urls), (text, urls, state)
        [route] = (await call("consultar_serveis_digitals", operacio="clima-compensacio-canal-compra"))["operacions"]
        assert route["execucio"] == "no_verificada" and route["operador_extern"], route
        print("Five published pool statuses, 50 project records, purchase rows, tariff and official handoffs verified.")


if __name__ == "__main__":
    asyncio.run(main())
