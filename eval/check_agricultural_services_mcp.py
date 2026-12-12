"""Check agricultural machinery and plant health against live public sources."""
import asyncio
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.mcp_chat import answer


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(tool, **params):
            response = await client.call_tool(tool, params)
            assert not response.isError, response.content
            return response.structuredContent

        async def query(tool, mode, **params):
            result = await call(tool, mode=mode, **params)
            print(mode, params, result["estat"], result.get("total"), flush=True)
            return result

        machinery = "consultar_maquinaria_agricola"
        plants = "consultar_sanitat_vegetal"
        reports = await query(machinery, "informes", tipus="trimestral", any=2026)
        assert {row["trimestre"] for row in reports["resultats"]} >= {1, 2, 3}
        assert reports["auditoria_comprovada"] and reports["resultats"][0]["auditoria"]["estat"] == "document_verificat"
        census = await query(machinery, "informes", tipus="cens", any=2023)
        assert census["resultats"][0]["url"].endswith("cma-cens-maquinaria-automotriu-2023.pdf")
        tractors = await query(machinery, "tractors_mensuals", periode="2026-10")
        assert {r["demarcacio"]: r["tractors_nous"] for r in tractors["resultats"]} == {
            "Barcelona": 18, "Girona": 11, "Lleida": 47, "Tarragona": 19, "Catalunya": 95
        }
        assert tractors["resultats"][-1]["calculada"]
        inspection = await query(machinery, "equips_inspeccio", dia="2026-06-30", q="Alt Penedès")
        [penedes] = inspection["resultats"]
        assert penedes["inscrits"] == 1894 and penedes["pendents"] == 705
        iteaf = await query(machinery, "estacions_iteaf", tipus="actives", q="TIAF")
        assert iteaf["resultats"][0]["telefons_font"] and iteaf["resultats"][0]["tipus"] == "actives"
        approved = await query(machinery, "estacions_iteaf", tipus="autoritzades")
        assert approved["resultats"][0]["url"].endswith(".pdf")
        missing = await query(machinery, "tractors_mensuals", periode="2000-01")
        assert missing["estat"] == "edicio_no_enllacada" and missing["alternatives"]

        archive = await query(plants, "mesos", limit=1)
        assert archive["resultats"] and archive["seguent"] == 1
        bulletin = await query(plants, "avisos", periode="2026-11")
        assert {row["grup"] for row in bulletin["resultats"]} == {"llenyosos", "horticoles", "extensius", "espais_verds"}
        matches = await query(plants, "avisos", periode="2026-11", grup="llenyosos", q="olivera")
        assert matches["resultats"][0]["pagines"] == [3, 4] and matches["documents_comprovats"] == 1
        no_issue = await query(plants, "avisos", periode="2000-01")
        assert no_issue["estat"] == "edicio_no_enllacada" and no_issue["periodes_publicats"]
        station = await query(plants, "estacions", q="Lleida")
        assert station["resultats"][0]["telefon_avisos"] and station["subscripcions"]
        local = await query(plants, "avisos_locals", q="Barcelona")
        assert local["resultats"][0]["data_enllac"] == "2026-05-21"
        veg = await query(plants, "ropveg", codi="es09080004", municipi="el Pont de Vilomara")
        assert veg["resultats"][0]["codi_prove_dor"] == "ES09080004" and veg["actualitzacio_font_unix"]
        assert "tel_fon" not in veg["resultats"][0]
        adv = await query(plants, "adv", municipi="Vilafranca del Penedès")
        assert any("COVIDES" in row["entitat"] and row["vinya"] for row in adv["resultats"])
        assert all("nif" not in row for row in adv["resultats"])
        roesp = "consultar_roesp"
        options = await call(roesp, mode="opcions")
        assert "Barcelona" in options["opcions"]["demarcacio"] and "Planta de fabricació" in options["opcions"]["tipus_establiment"]
        page = await call(roesp, q="BASF")
        assert {"B-0490-E", "T-0281-E"} <= {row["registre"] for row in page["resultats"]}
        search_options = {"filtres": {"demarcacio": "Barcelona"}}
        first = await call(roesp, **search_options)
        second = await call(roesp, **search_options, pagina=first["pagina_seguent"])
        assert second["pagina"] == 2 and {r["registre"] for r in first["resultats"]}.isdisjoint(
            r["registre"] for r in second["resultats"])
        distant = await call(roesp, **search_options, pagina=12)
        assert distant["pagina"] == 12 and distant["resultats"]
        assert (await call(roesp, q="ZZZQXZNEVER"))["estat"] == "sense_resultats"
        for tool, params in ((plants, {"mode": "mesos", "q": "foo"}), (plants, {"mode": "adv", "q": "foo@example.org"}),
                             (machinery, {"mode": "estacions_iteaf", "tipus": "trimestral"})):
            assert (await client.call_tool(tool, params)).isError

        text, links, state = await answer(client, None, {}, "Quants tractors nous es van inscriure a Lleida l’octubre de 2026?", [])
        assert state["eina"] == machinery and "47 tractors nous" in text and any(link.endswith(".pdf") for link in links)
        text, _, state = await answer(client, None, {}, "Quin és el telèfon de l’estació d’avisos fitosanitaris de Lleida?", [])
        assert state["eina"] == plants and "973 24 81 82" in text
        text, _, state = await answer(client, None, {}, "Cerca BASF al ROESP", [])
        assert state["eina"] == roesp and "B-0490-E" in text
        for question, identifier in (
            ("Com puc sol·licitar un duplicat del certificat del ROMA?", "roma-duplicat"),
            ("Com puc consultar el ROMA?", "roma-consulta-dun"),
            ("Puc subscriure’m als avisos fitosanitaris?", "avisos-fitosanitaris-subscripcio"),
            ("On puc tramitar l’alta al ROPVEG?", "ropveg-alta"),
            ("Com puc presentar la memòria anual d’una ADV?", "adv-memoria"),
            ("Com puc anotar un reg al QIE?", "qie-reg"),
        ):
            search = await call("cercar_gencat", q=question, web=False)
            assert search["fonts"][0].get("operacio_digital") == identifier, search
            [row] = (await call("consultar_serveis_digitals", operacio=identifier))["operacions"]
            assert row["auditoria"]["guia"] == "enllac_confirmat" and row["execucio"] == "no_verificada"
    print("Machinery reports, plant-health notices, registers and transaction handoffs verified.")


if __name__ == "__main__":
    asyncio.run(main())
