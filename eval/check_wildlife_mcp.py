"""Verify public wildlife lookups and cartography through the MCP protocol."""
import asyncio
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from gencat.mcp_chat import answer
from gencat.wildlife import AGENTS, DATASET

ROOT = Path(__file__).resolve().parents[1]


async def main():
    server = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(server) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def tool(name, **arguments):
            result = await client.call_tool(name, arguments)
            assert not result.isError, result.content
            return result.structuredContent

        async def wildlife(**arguments):
            return await tool("consultar_fauna", **arguments)

        common = await wildlife(q="trencalos")
        [bird] = common["resultats"]
        assert common["dades_obertes"] == DATASET and common["total_cataleg"] >= 714
        assert bird["nom_cientific"] == "Gypaetus barbatus" and bird["categoria"] == "En perill d'extinció"
        scientific = await wildlife(q="Bufo bufo", classe="amfibis", categoria="protegida", ordre="anurs")
        assert scientific["resultats"][0]["nom_comu"] == "Gripau comú"
        assert (await wildlife(q="Lutra lutra", classe="ocells"))["estat"] == "sense_resultats"
        filtered = {"classe": "ocells", "categoria": "en_perill", "limit": 2}
        first = await wildlife(**filtered)
        second = await wildlife(**filtered, inici=first["seguent"])
        assert set(first["categories"]) == {"En perill d'extinció"} and set(first["classes"]) == {"Ocell"}
        assert {r["nom_cientific"] for r in first["resultats"]}.isdisjoint(
            {r["nom_cientific"] for r in second["resultats"]})
        own = await wildlife(mode="centres", tipus_centre="propi", q="Torreferrussa")
        assert own["resultats"][0]["url"].endswith("/centre-fauna-torreferrussa/")
        partner = await wildlife(mode="centres", tipus_centre="collaborador", q="CRAM")
        assert partner["resultats"][0]["funcio_font"] == "De recuperació i/o cria en captivitat"
        clinics = await wildlife(mode="cliniques", q="Odèn")
        assert clinics["files_no_estructurades"] == 0 and clinics["total"] == 1
        assert clinics["resultats"][0]["nom"] == "Zoo del Pirineu" and clinics["resultats"][0]["pagina_pdf"] == 1
        city = await wildlife(mode="animal_ferit", situacio="animal_urba")
        assert city["contacte"] == "Ajuntament del municipi" and "telefon" not in city
        bat = await wildlife(mode="animal_ferit", situacio="ratpenat")
        assert bat["telefon"] == "935617000" and bat["url_contacte"] == AGENTS
        audit = await tool("consultar_cartografia", mode="auditoria", servei="FAUNA", limit=1)
        live = await tool("consultar_cartografia", mode="capes", servei="FAUNA", limit=1)
        assert audit["total"] == live["total"] and audit["comprovada"]
        assert audit["total"] >= 458 and audit["resultats"][0]["mostres_retornades"] == 1
        modeled = await tool("consultar_cartografia", mode="elements", servei="FAUNA",
                             capa="FAUNA_MODDIST_AMF_ALYOBS", limit=1)
        assert modeled["interpretacio"] == "distribucio_modelitzada"
        assert modeled["resultats"][0]["propietats"]["NOM_EUNIS"] == "Alytes obstetricans"
        climb = await tool("consultar_cartografia", mode="elements", servei="FAUNA",
                           capa="FAUNA_REGULACIOZONESESCALADA", limit=1)
        assert climb["resultats"][0]["propietats"]["TIPUS_REGU"]
        fields = await tool("consultar_cartografia", mode="camps", servei="FAUNA", capa="FAUNA_AGESCIN_FORM", limit=50)
        assert {"TITULAR", "EMAIL_EN"}.isdisjoint({r["camp"] for r in fields["resultats"]})
        for question, expected in (("Està protegit el trencalòs a Catalunya?", "Gypaetus barbatus"),
                                   ("Quins ocells estan en perill?", "En perill"),
                                   ("Clíniques autoritzades de fauna a Solsona", "Setelsis"),
                                   ("He trobat un colom ferit al carrer", "ajuntament"),
                                   ("He trobat un ratpenat ferit", "935617000")):
            text, links, state = await answer(client, None, {}, question, [])
            assert state["eina"] == "consultar_fauna" and expected in text and links, (question, state, text)
    print("Wildlife catalogue, centres, clinics, recovery guidance and WFS verified.")


if __name__ == "__main__":
    asyncio.run(main())
