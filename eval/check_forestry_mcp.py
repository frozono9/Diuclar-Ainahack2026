"""Verify public forestry sources and forest procedure handoffs via stdio MCP."""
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


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(tool, **args):
            reply = await client.call_tool(tool, args)
            assert not reply.isError, reply.content
            return reply.structuredContent

        async def forest(mode, **args):
            result = await call("consultar_boscos", mode=mode, **args)
            print(mode, args, result["estat"], result.get("total"), flush=True)
            return result

        public = await forest("forests", q="Poblet", cup="1", geometria=True, limit=1)
        [poblet] = public["resultats"]
        assert poblet["propietats"]["FO_CODI"] == 371 and poblet["geometria"]["type"] == "MultiPolygon"
        assert "TITULAR" not in poblet["propietats"]
        mapped = await forest("forests", punt=[41.3532, 1.0665])
        assert mapped["resultats"][0]["propietats"]["FOREST"] == "POBLET"
        aoi = await forest("forests", bbox=[1.06, 41.35, 1.07, 41.36], q="Poblet")
        assert set(row["propietats"]["FOREST"] for row in aoi["resultats"]) == {"POBLET"}
        individual = await forest("iof", codi="5243")
        assert individual["resultats"][0]["propietats"]["PLA_NUM"] == 382
        collective = await forest("iof_conjunts", q="Celrà")
        assert collective["resultats"][0]["propietats"]["TIPUS"] == "PTGMFc"
        adf = await forest("adf", codi="243")
        assert adf["resultats"][0]["propietats"]["NOM_ADF"] == "LLORET DE MAR"

        lots = await forest("lots", any=2025, comarca="Alt Urgell", limit=2)
        assert lots["seguent"] == 2 and lots["total"] == 18
        assert all("CONTACTE" not in r["propietats"] and r["propietats"]["APROFIT"].endswith("/2025")
                   for r in lots["resultats"])
        programme = await forest("programes", any=2026)
        [approval, non_timber, *other] = programme["resultats"]
        assert (approval["any_directori_document"], non_timber["any_directori_document"]) == (2026, 2026)
        assert all(record["url"].endswith(".pdf") for record in [approval, non_timber, *other])
        for record in (approval, non_timber):
            assert _download(record["url"], max_bytes=8_000_000, timeout=16)[2].startswith(b"%PDF")

        roads = await forest("camins_classificacio", municipi="Roses")
        assert roads["resultats"][0]["estat_font"] == "Aprobada" and roads["visor"]
        section = await forest("camins_trams", tipus_cami="classificat", punt=[42.316619, 3.281445], radi_m=20,
                               geometria=True)
        assert any(r["nom"] == "Carrerada de la costa del Torelló" and r["codi"] == "223"
                   and r["distancia_tram_m"] < 2 and r["geometria"]["type"] == "MultiLineString"
                   for r in section["resultats"])
        historic_line = await forest("camins_trams", tipus_cami="eix_documentat", punt=[42.348923, 2.598306], radi_m=20)
        assert historic_line["resultats"] and all(row["tipus"] == "eix_documentat" for row in historic_line["resultats"])
        assert (await forest("camins_trams", municipi="Port de la Selva"))["eixos_sense_municipi"]

        perimeters = await forest("perimetres", any=2024, limit=3)
        assert perimeters["total"] == 23 and perimeters["resultats"][0]["propietats"]["CODI_INCEN"] == "445_24"
        assert (await forest("perimetres", any=2022))["estat"] == "edicio_no_publicada"
        years = await forest("anys_perimetres", limit=50)
        assert years["resultats"][0]["any"] == 2024 and years["auditoria_comprovada"]
        assert len(years["resultats"]) == years["total"]
        assert all(row["auditoria"]["estat"] == "mostra_publicada" for row in years["resultats"])
        by_place = await forest("incendis", municipi="Riudoms", any=2011)
        assert any(row["data_incendi"].startswith("2011-01-11") and row["termemunic"] == "Riudoms"
                   for row in by_place["resultats"])
        annual = await forest("resum_incendis", any=2024, comarca="Baix Camp")
        [summary] = annual["resultats"]
        assert int(summary["incendis"]) == 14 and float(summary["hectareas_forestals"]) == 3.684
        partial = await forest("resum_incendis", des_de="2024-01-01", fins_a="2025-12-31")
        assert partial["estat"] == "resultat_parcial" and partial["interval_consultat"][-1] == "2024-12-31"
        assert (await forest("incendis", any=2025))["estat"] == "interval_fora_cobertura"
        assert (await client.call_tool("consultar_boscos", {"mode": "incendis", "punt": [41.3, 1.1]})).isError
        assert (await client.call_tool("consultar_boscos", {"mode": "forests", "q": "private@example.org"})).isError

        questions = [
            ("Quin bosc públic hi ha al punt 41.3532, 1.0665?", "POBLET"),
            ("Quin camí ramader passa pel punt 42.316619, 3.281445?", "Carrerada de la costa del Torelló"),
            ("Quants incendis forestals hi va haver a la comarca del Baix Camp el 2024?", "14 incendis registrats"),
        ]
        for question, expected in questions:
            text, _, state = await answer(client, None, {}, question, [])
            assert state["eina"] == "consultar_boscos" and expected in text, (question, text, state)

        for question, operation in (
            ("On puc comunicar l’inici d’actuacions forestals?", "iof-avis-inici"),
            ("Com puc modificar el PTGMF per aprofitament de suro?", "iof-modificacio-suro"),
            ("On puc descarregar el meu PTGMF?", "iof-descarregar"),
            ("Com puc sol·licitar la classificació d’un camí ramader?", "cami-ramader-classificacio"),
            ("On puc demanar el certificat d’una ADF?", "adf-certificat"),
        ):
            discovered = await call("cercar_gencat", q=question, web=False)
            assert discovered["fonts"][0].get("operacio_digital") == operation, discovered
            [row] = (await call("consultar_serveis_digitals", operacio=operation))["operacions"]
            assert row["auditoria"]["guia"] == "enllac_confirmat" and row["execucio"] == "no_verificada"

    print("Forestry maps, drove roads, fire history and published procedure handoffs verified.")


if __name__ == "__main__":
    asyncio.run(main())
