"""Verify the native VxL directories and environmental portal over live MCP."""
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

        async def call(mode, **args):
            response = await client.call_tool("consultar_voluntariat", {"mode": mode, **args})
            assert not response.isError, response.content
            value = response.structuredContent
            print(mode, value["estat"], value.get("total_font"), len(value["resultats"]), flush=True)
            return value

        entities = await call("vxl_entitats", municipi="Barcelona", limit=20)
        assert entities["estat"] == "resultats_publicats" and len(entities["resultats"]) == 20
        assert entities["filtres"]["municipi"] == 6460 and entities["seguent"] == 20
        crossings = await call("vxl_entitats", municipi="Barcelona", inici=19, limit=2)
        assert crossings["resultats"][0] == entities["resultats"][-1]
        assert "page=1" in crossings["resultats"][1]["url"] and crossings["seguent"] == 21

        businesses = await call("vxl_establiments", limit=2)
        assert businesses["resultats"] and businesses["seguent"] == 2
        further = await call("vxl_establiments", inici=20, limit=2)
        if further["estat"] == "font_no_disponible":
            assert further["pagina_font"] == 2 and further["http_font"] >= 500 and not further["resultats"]
        else:
            assert further["resultats"] and all("page=1" in row["url"] for row in further["resultats"])
        filtered_businesses = await call("vxl_establiments", municipi="Barcelona", limit=2)
        assert filtered_businesses["filtres"]["municipi"] == 6460 and filtered_businesses["resultats"]
        filters = await call("vxl_filtres", camp="cnl", q="CNL de Barcelona", limit=30)
        assert {"codi": 230, "nom": "CNL de Barcelona"} in filters["resultats"]
        assert (await call("vxl_entitats", municipi="qzxq inconegut"))["estat"] == "cal_filtre"

        event = (await call("ambient_fitxa", id=48811))["resultats"][0]
        assert event["lloc"] == "La Garriga" and event["inici_font"].startswith("2026-11-26")
        assert 111 in event["classificacio"]["comarca"]
        assert event["inscripcio"]["execucio"] == "no_verificada"
        assert (await call("ambient_fitxa", id=999999999999))["estat"] == "fitxa_no_publicada"

        facets = await call("ambient_filtres", camp="comarca", q="Vallès")
        assert any(row["nom"] == "Vallès Oriental" and row["codi"] == 111 for row in facets["resultats"])
        scheduled = await call("ambient_activitats", municipi="La Garriga", incloure_llarga_durada=False,
                               des_de="2026-11-26", fins_a="2026-11-28")
        assert scheduled["comarca_inferida"] == "Vallès Oriental"
        assert event["id"] in {row["id"] for row in scheduled["resultats"]}
        county = await call("ambient_activitats", comarca="111")
        assert county["resultats"] and all(111 in row["classificacio"]["comarca"] for row in county["resultats"])
        assert any(row["llarga_durada"] for row in county["resultats"])
        broad = await call("ambient_activitats", limit=2)
        assert broad["resultats"]
        if broad["abast"] == "activitats_destacades":
            assert broad["estat"] == "resultats_parcials" and broad["mostra_parcial"] and broad["total_font"] is None

        archive = await call("ambient_arxiu", q="xerrada", limit=2)
        archive_next = await call("ambient_arxiu", q="xerrada", inici=archive["seguent"], limit=2)
        assert archive["abast"] == "fitxes_publicades"
        assert {a["id"] for a in archive["resultats"]}.isdisjoint(a["id"] for a in archive_next["resultats"])

        for args in ({"mode": "ambient_filtres", "camp": "sector"},
                     {"mode": "vxl_entitats", "q": "public name"},
                     {"mode": "ambient_activitats", "organitzador": "private@example.com"},
                     {"mode": "ambient_arxiu", "des_de": "2026-11-26"}):
            result = await client.call_tool("consultar_voluntariat", args)
            assert result.isError

        text, _, state = await answer(client, None, {}, "Entitats del VxL a Barcelona?", [])
        assert "Barcelona" in text and state["arguments"]["mode"] == "vxl_entitats"
        text, links, state = await answer(client, None, {}, "Activitats de voluntariat ambiental a La Garriga?", [])
        assert "La Garriga" in text and event["url"] in links and state["arguments"]["mode"] == "ambient_activitats"
        registration = await client.call_tool("cercar_gencat", {"q": "Com inscriure’m a una activitat de voluntariat ambiental?"})
        [route] = registration.structuredContent["fonts"]
        assert route["url"] == "https://voluntariatambiental.cat/#!/llistat" and "operacio_digital" not in route
        write_route = await client.call_tool("cercar_gencat", {"q": "Publicar una activitat de voluntariat ambiental"})
        assert write_route.structuredContent["fonts"][0]["operacio_digital"] == "voluntariat-ambiental-publicar"
    print("Live specialised volunteering routes verified.")


if __name__ == "__main__":
    asyncio.run(main())
