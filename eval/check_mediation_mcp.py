"""Exercise the official mediation and judicial guidance sources over MCP."""
import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from gencat.mcp_chat import answer


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"])
    async with stdio_client(config) as streams, ClientSession(*streams) as session:
        await session.initialize()

        async def call(name="consultar_serveis_mediacio", **args):
            response = await session.call_tool(name, args)
            assert not response.isError, response.content
            return response.structuredContent

        assert (await call(mode="soj"))["total"] == 38
        assert (await call(mode="som"))["total"] == 18
        [rubi] = (await call(mode="soj", municipi="Rubí"))["resultats"]
        assert rubi["telefon"] == "93 588 11 57" and "Àmbit laboral" in rubi["horari_font"]
        [prat] = (await call(mode="som", municipi="el Prat de Llobregat"))["resultats"]
        assert prat["adreca"] == "Plaça de l'Amistat, 1"
        [shared] = (await call(mode="som", municipi="Barcelona"))["resultats"]
        assert "Barcelona" in shared["municipis_indicats_nom"] and "Hospitalet" in shared["municipi"]

        civic = await call(mode="ciutadana", limit=20)
        assert civic["total"] == 8 and civic["data_font"] == "26.10.2015"
        assert {"Arenys de Munt", "Girona"} <= {r["municipi"] for r in civic["resultats"]}
        private = await call(mode="privats", limit=40)
        assert private["total"] == 32 and private["data_font"] == "14.04.2023"
        assert {"Dispute Management, SL", "Logos Media Más Que Mediar, SL", "Centre ADR ICAB (Il·lustre Col·legi de l'Advocacia de Barcelona)"} <= {
            entry["nom"] for entry in private["resultats"]
        }
        first = await call(mode="mediadors", limit=2)
        second = await call(mode="mediadors", inici=first["seguent"], limit=2)
        assert first["total"] == 891 and first["data_font"] == "21.03.2025"
        assert second["resultats"][0]["fila_excel"] > first["resultats"][-1]["fila_excel"]
        [mediator] = (await call(mode="mediadors", municipi="Alcanar", partit_judicial="Amposta",
                                 ambit="família", q="Gil Sancho"))["resultats"]
        assert mediator["fila_excel"] == 10 and "Dret privat" in mediator["ambits_font"]
        video = await call(mode="mediadors", espai_accessible=True, videoconferencia=True, limit=3)
        assert 3 <= video["total"] < first["total"]
        assert all(row["espai_accessible_font"] == row["videoconferencia_font"] == "SI" for row in video["resultats"])
        assert (await call(mode="mediadors", municipi="Alcanar", partit_judicial="Olot"))["estat"] == "sense_resultats"

        map_ = await call(mode="mapa")
        assert map_["estat"] == "consulta_client_no_verificada" and "app.powerbi.com" in map_["visor"]
        [siovd] = (await call(mode="siovd"))["resultats"]
        assert siovd["telefons"] == ["900 12 18 84"] and "8 a 22" in siovd["horari_font"]
        for operation in ("mediacio-civil-sollicitud", "mediacio-civil-acceptar-refusar", "mediacio-civil-acta"):
            [route] = (await call("consultar_serveis_digitals", operacio=operation))["operacions"]
            assert route["auditoria"]["guia"] == "enllac_confirmat" and route["execucio"] == "no_verificada"

        for question, expected, fragment in (
            ("On és el servei d'orientació jurídica de Rubí?", "93 588 11 57", "idequipament=3041781"),
            ("Hi ha mediadors familiars a Alcanar?", "21.03.2025", "mediadors-actius.xlsx"),
            ("Quin telèfon té el SIOVD?", "900 12 18 84", "telematica-a-la-victima"),
            ("Vull consultar el mapa MASC", "mapa oficial MASC", "mapa-de-serveis"),
            ("Vull signar l'acta final de la mediació", "Signar l’acta final", "moda=4"),
        ):
            text, urls, state = await answer(session, None, {}, question, [])
            assert expected in text and any(fragment in url for url in urls), (question, text, urls, state)
        print("38 SOJ, 18 SOM, 32 private services, eight civic services, 891 mediator records and official handoffs verified.")


if __name__ == "__main__":
    asyncio.run(main())
