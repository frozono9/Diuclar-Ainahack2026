"""Check official court, municipal justice and appointment records over MCP."""
import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from gencat.justice import APPOINTMENTS
from gencat.mcp_chat import answer


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"])
    async with stdio_client(config) as streams, ClientSession(*streams) as session:
        await session.initialize()

        async def call(name="consultar_seus_judicials", **args):
            response = await session.call_tool(name, args)
            assert not response.isError, response.content
            return response.structuredContent

        courts = await call(limit=1)
        assert courts["estat"] == "correcte" and courts["total"] >= 970
        assert courts["linies_no_interpretades"] == 0 and courts["seguent"] == 1
        next_page = await call(inici=courts["seguent"], limit=1)
        assert next_page["resultats"] != courts["resultats"]
        [civil] = (await call(municipi="Vic", q="registre civil"))["resultats"]
        assert civil["correus"] == ["registre.civil.vic@xij.gencat.cat"] and civil["url"].endswith("#page=11"), civil
        [duty] = (await call(municipi="Badalona", q="guardia"))["resultats"]
        assert duty["telefons"] == ["938 293 983"], duty
        [tsjc] = (await call(municipi="Barcelona", q="servei comu execucio tsjc"))["resultats"]
        assert len(tsjc["correus"]) == 5 and tsjc["codi_postal_font"] == "08018", tsjc

        peace = await call(mode="pau", limit=1)
        assert peace["total"] >= 890 and peace["linies_no_interpretades"] == 0, peace
        [office] = (await call(mode="pau", municipi="Sant Celoni", partit_judicial="Granollers",
                               comarca="Vallès Oriental"))["resultats"]
        assert office["correus"] == ["jp.santceloni@xij.gencat.cat"] and office["fila_excel"] > 1
        assert office["adreca"] == "Torres i Bages 10 baixos" and "/8gmd-gz7i.json" in office["font_adreca"]
        [calders] = (await call(mode="pau", municipi="Calders"))["resultats"]
        assert calders["codi_postal_font"] == "08275" and "Casal Social" in calders["nota_adreca_font"]
        empty = await call(mode="pau", municipi="Sant Celoni", comarca="Barcelonès")
        assert empty["estat"] == "sense_resultats" and empty["total"] == 0

        for topic in APPOINTMENTS:
            page = await call(mode="cites", tipus_cita=topic, limit=1)
            assert page["total"] == 49 and page["linies_no_interpretades"] == 0, page
            assert page["execucio"] == "no_verificada"
        [state] = (await call(mode="cites", tipus_cita="certificats", municipi="Barcelona"))["resultats"]
        assert state["canal"] == "cita_estatal" and "número 3" in state["instruccions_font"]
        [badalona] = (await call(mode="cites", tipus_cita="fe_de_vida", municipi="Badalona"))["resultats"]
        assert badalona["canal"] == "cita_generalitat" and "idOficina=2441" in badalona["url"]
        [mataro] = (await call(mode="cites", tipus_cita="certificats", municipi="Mataró"))["resultats"]
        assert mataro["canal"] == "contacte_registre_civil" and mataro["telefons"] == ["937 417 329"]

        [private] = (await call("consultar_serveis_digitals", operacio="justicia-expedient"))["operacions"]
        assert private["acces"] == "identificacio_digital" and private["execucio"] == "no_verificada"
        assert private["auditoria"]["destinacio"] == "autenticacio_requerida", private
        [verify] = (await call("consultar_serveis_digitals", operacio="justicia-csv"))["operacions"]
        assert verify["acces"] == "codi_document" and verify["url"].endswith("consultaCSV.html")

        for question, fragment, expected_url in (
            ("On és el jutjat de pau de Sant Celoni?", "Torres i Bages 10 baixos", "/8gmd-gz7i.json"),
            ("Quin és el telèfon del Registre Civil de Vic?", "registre.civil.vic@", "#page=11"),
            ("Quin és el jutjat de guàrdia de Badalona avui?", "calendari oficial", "jutjats-de-guardia"),
            ("Vull cita per al certificat de naixement a Barcelona", "número 3", "icpplustiej"),
            ("Vull cita per a l'expedient matrimonial a Girona", "cita Generalitat", "citpre.do"),
            ("Com puc consultar el meu expedient judicial?", "idCAT Mòbil", "meva_carpeta"),
            ("Com puc comprovar el CSV judicial?", "Introdueix-hi el CSV", "consultaCSV.html"),
        ):
            text, urls, _ = await answer(session, None, {}, question, [])
            assert fragment in text and any(expected_url in url for url in urls), (question, text, urls)
        text, _, previous = await answer(session, None, {}, "Quins jutjats hi ha a Barcelona?", [])
        assert "pàgina següent" in text
        _, _, following = await answer(session, None, {}, "més", [{"ultima_eina": previous}])
        assert following["arguments"]["inici"] == previous["seguent"] and following["seguent"] > previous["seguent"]
        print(f"{courts['total']} court contacts, {peace['total']} municipal offices, {len(APPOINTMENTS)} appointment lists, and official handoffs verified.")


if __name__ == "__main__":
    asyncio.run(main())
