"""Verify industrial environmental records and public sources through stdio MCP."""
import asyncio
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from gencat.discovery import _download
from gencat.mcp_chat import answer
from gencat.prtr import PRTR_ES

ROOT = Path(__file__).resolve().parents[1]


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(name, **arguments):
            response = await client.call_tool(name, arguments)
            assert not response.isError, response.content
            return response.structuredContent

        async def industry(**arguments):
            return await call("consultar_activitat_ambiental", **arguments)

        args = {"municipi": "tarragona", "limit": 1}
        first = await industry(**args)
        second = await industry(**args, inici=first["seguent"])
        assert first["resultats"][0]["codi_inspeccio"] != second["resultats"][0]["codi_inspeccio"]
        programs = await industry(mode="programes")
        assert [row["programa"] for row in programs["resultats"]][-1] == "PROG. 2020"
        assert sum(row["informes"] for row in programs["resultats"]) >= 4100
        assert (await industry(any=2018))["estat"] == "any_fora_abast"
        report = (await industry(codi="g1ins250094"))["resultats"][0]
        assert report["estat_document"] == "pdf_disponible" and report["idqa"] == "1"
        obsolete = (await industry(codi="G1INS260046"))["resultats"][0]
        assert obsolete["estat_document"] in {"pdf_disponible", "document_no_disponible"}
        if obsolete["estat_document"] == "document_no_disponible":
            assert obsolete["http_document"] == 404

        assert (await industry(mode="resolucions"))["estat"] == "cal_criteri"
        decision = await industry(mode="resolucions", idqa=4, codi="B1CNS220364", any=2023)
        assert {row["tipus"] for row in decision["resultats"]} == {"Rectificació", "Modificació No Substancial"}
        assert len({row["document"] for row in decision["resultats"]}) == 2
        _, mime, raw = _download(decision["resultats"][0]["document"], pdf_max_bytes=1_500_000)
        assert "application/pdf" in mime and raw.startswith(b"%PDF-")
        historic = await industry(mode="resolucions", codi="BA20090115", estat_resolucio="historic")
        assert any(row["expedient"] == "BA20090115" for row in historic["resultats"])
        empty = await industry(mode="resolucions", idqa=99999999)
        assert empty["estat"] == "sense_resultats"

        archive = await industry(mode="arxiu_cartografic", idqa=4)
        docs = archive["resultats"][0]["propietats"]["documents"]
        assert any(item["camp_font"].endswith("2017") and "/Programa_2018/" in item["informe"] for item in docs)
        facility = await industry(mode="establiments_prtr", q="Gonvarri", municipi="Castellbisbal")
        assert facility["resultats"][0]["propietats"]["id_prtr_cartografia"] == 4
        audit = await call("consultar_cartografia", mode="auditoria", servei="FOCUS", limit=10)
        assert audit["total"] == 5 and all(row["mostres_retornades"] == 1 for row in audit["resultats"])
        fields = await call("consultar_cartografia", mode="camps", servei="FOCUS", capa="FOCUS_ESTABLIMENTS_PRTR", limit=20)
        assert {"TITULAR", "MARCA_OFICIAL_GRANGES"}.isdisjoint({row["camp"] for row in fields["resultats"]})

        options = await industry(mode="opcions_prtr", q="metano")
        assert any(row["codi"] == "1" for row in options["resultats"]) and 2019 in options["anys_al_selector"]
        atmos = await industry(mode="emissions_prtr", any=2018, provincia="Barcelona", substancia_prtr=1)
        assert atmos["unitat"] == "kg/any" and atmos["registre_estatal"] == PRTR_ES
        assert atmos["resultats"][0]["aire"] == "4800263.14"
        waste = await industry(mode="residus_prtr", any=2018, agrupacio="detall", q="Gonvarri",
                               municipi="Castellbisbal", provincia="Barcelona", limit=2)
        assert waste["resultats"][0]["id_prtr_arxiu"] == "4" and waste["unitat"] == "t/any"
        assert waste["seguent"] == 2
        assert (await industry(mode="emissions_prtr", any=2019, substancia_prtr=1))["estat"] == "sense_resultats"
        assert (await industry(mode="emissions_prtr", any=2025))["estat"] == "any_no_publicat"
        assert (await industry(mode="emissions_prtr", substancia_prtr=9999))["estat"] == "substancia_no_publicada"

        for question, tool_name, expected in (
            ("Inspecció ambiental G1INS250094", "consultar_activitat_ambiental", "CAL INDUSTRIAL"),
            ("Inspeccions ambientals a Tarragona", "consultar_activitat_ambiental", "Tarragona"),
            ("Resolucions ambientals de l’IDQA 4", "consultar_activitat_ambiental", "Gonvarri"),
            ("Emissions PRTR de metà a Barcelona el 2018", "consultar_activitat_ambiental", "4800263.14"),
            ("Com presentar la declaració PRTR?", "consultar_serveis_digitals", "certificat digital"),
        ):
            text, links, state = await answer(client, None, {}, question, [])
            assert state["eina"] == tool_name and expected in text and links, (question, text, state)
    print("Validated public inspection PDFs and link outcomes, environmental decisions, FOCUS and historical PRTR.")


if __name__ == "__main__":
    asyncio.run(main())
