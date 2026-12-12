"""Check the live environmental assessment bank through the stdio MCP server."""
import asyncio
import sys
from datetime import date

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from gencat.discovery import _download
from gencat.mcp_chat import answer


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"])
    async with stdio_client(config) as streams, ClientSession(*streams) as session:
        await session.initialize()

        async def tool(name="consultar_avaluacio_ambiental", **args):
            result = await session.call_tool(name, args)
            assert not result.isError, result.content
            return result.structuredContent

        projects = await tool(mode="projectes", q="Colladetes")
        expansion = next(row for row in projects["resultats"] if row["codi_expedient"] == "OTAATE20220200")
        detail = await tool(mode="documents", origen="projectes", id_expedient=expansion["id_expedient"])
        assert detail["resultats"][0]["tipus"] == "Document Aprovació DIA", detail
        _, _, content = _download(detail["resultats"][0]["url"], max_bytes=8_000_000)
        assert content.startswith(b"%PDF-"), detail
        denied = await tool(mode="documents", origen="projectes", id_expedient=999_999_999)
        assert denied["estat"] == "expedient_no_accessible", denied
        empty = await tool(mode="projectes", q="zzzinexistentzzz")
        assert empty["estat"] == "sense_resultats" and empty["total"] == 0, empty

        plans = await tool(mode="plans", municipi="Barcelona")
        next_plans = await tool(mode="plans", municipi="Barcelona", pagina=plans["pagina_seguent"])
        assert plans["total"] == next_plans["total"]
        assert "tipusMunicipi=08019" in next_plans["url_consulta"]
        assert set(r["id_expedient"] for r in plans["resultats"]).isdisjoint(
            r["id_expedient"] for r in next_plans["resultats"])
        beyond = await tool(mode="plans", municipi="Barcelona", pagina=1000)
        assert beyond["estat"] == "pagina_fora_abast", beyond

        active_counts = {}
        for mode in ("consultes_plans", "consultes_projectes"):
            publication = await tool(mode=mode)
            assert publication["estat"] in {"resultats_publicats", "sense_resultats"}, publication
            active_counts[mode] = publication["total"]
            if publication["resultats"]:
                record = publication["resultats"][0]
                assert date.fromisoformat(record["termini_publicat"])
                assert record["pregunta_publicada"]
                listed = await tool(mode=mode, q=record["codi_expedient"])
                assert record["codi_expedient"] in {r["codi_expedient"] for r in listed["resultats"]}
                documents = await tool(mode="documents", origen=mode, id_expedient=record["id_expedient"],
                                       termini_publicat=record["termini_publicat"], fase=record["fase"])
                assert documents["estat"] in {"resultats_publicats", "sense_resultats"}, documents

        historic = await tool(mode="arxiu", q="Sant Jordi", ambit="Barcelona")
        assert any(row["codi_expedient"] == "051/07" for row in historic["resultats"]), historic
        pending = await tool(mode="pendents_dogc")
        assert pending["resultats"] and all(
            row["classificacio_font"] == "pendent_publicacio_dogc" for row in pending["resultats"])

        question = 'Cerca els expedients d’avaluació ambiental del projecte "Colladetes"'
        text, _, state = await answer(session, None, {}, question, [])
        assert "OTAATE20220200" in text and state["eina"] == "consultar_avaluacio_ambiental", (text, state)
        text, links, state = await answer(session, None, {}, "Documents de l’expedient OTAATE20220200",
                                          [{"ultima_eina": state}])
        assert "Document Aprovació DIA" in text and any("idDoc=" in url for url in links), (text, links, state)
        text, links, state = await answer(session, None, {}, "Necessito el formulari per recollir flora protegida", [])
        assert "idCAT Mòbil" in text and any(url.endswith(".pdf") for url in links), (text, links, state)
        [eacat] = (await tool("consultar_serveis_digitals",
                              operacio="ambient-resposta-consulta-projectes-eacat"))["operacions"]
        assert eacat["acces"] == "compte" and eacat["execucio"] == "no_verificada", eacat
        [historical_map] = (await tool("consultar_serveis_digitals",
                                      operacio="ambient-avaluacio-shp-historic"))["operacions"]
        assert historical_map["auditoria"]["fitxer"] == "zip_shp_verificat", historical_map
        viewer = await tool("cercar_gencat", q="On és el visor d’avaluació ambiental de projectes?", web=False)
        assert viewer["fonts"][0]["operacio_digital"] == "ambient-avaluacio-hipermapa-projectes", viewer
        print("Official project PDF, plan pagination, archive, published response channels and chat verified.")
        print(active_counts, "pending DOGC index records", pending["total"])


if __name__ == "__main__":
    asyncio.run(main())
