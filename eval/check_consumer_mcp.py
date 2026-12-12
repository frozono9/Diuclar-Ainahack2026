"""Verify the Consumer Agency's public data and official handoffs through MCP."""
import asyncio
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.consumer import CIMA_API, COMPANIES, FOOD_ALERTS, NOTICES, NOTICE_LISTS, OFFICES, PHARMA_ALERTS, SHORTAGES
from gencat.mcp_chat import answer


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()

        async def call(name="consultar_consum", **args):
            response = await client.call_tool(name, args)
            assert not response.isError, response.content
            return response.structuredContent

        municipal, county, listed, unsafe, unsafe_second, notices = await asyncio.gather(
            call(municipi="Barcelona"),
            call(municipi="Alp"),
            call(mode="empreses", q="Reus Serveis Municipals", municipi="Reus", sector="Aigua"),
            call(mode="avisos"),
            call(mode="avisos", pagina=2),
            call(mode="avisos", tipus="noticies_i_avisos"),
        )
        assert municipal["font"].startswith(OFFICES) and municipal["comarca"] == "Barcelonès"
        assert "Barcelona" in municipal["files"][0]["nom"] and municipal["files"][0]["formulari"]
        assert "Consell Comarcal" in county["files"][0]["nom"] and county["comarca"] == "Cerdanya"
        assert listed["font"] == COMPANIES and listed["total"] >= 1
        assert listed["files"][0]["nom"] == "REUS SERVEIS MUNICIPALS SA"
        assert "nif" not in listed["files"][0]
        assert unsafe["font"] == NOTICES and unsafe["pagina_seguent"] == 2
        for left, right in ((unsafe, unsafe_second), (unsafe, notices)):
            assert left["files"] and right["files"]
            assert {r["url"] for r in left["files"]}.isdisjoint(r["url"] for r in right["files"])
            assert all(r["data_publicacio"] for r in left["files"] + right["files"])
        out_of_range = await call(mode="avisos", pagina=9999)
        assert out_of_range["estat"] == "pagina_no_publicada" and out_of_range["pagina_seguent"] is None
        last = await call(mode="avisos", pagina=out_of_range["darrera_pagina"])
        assert last["files"] and last["pagina_seguent"] is None
        no_match = await call(mode="avisos", q="zzzz-absent")
        assert no_match["estat"] == "sense_coincidencies_en_aquesta_pagina" and no_match["pagina_seguent"] == 2

        response, _, state = await answer(client, None, {}, "Quina és la meva oficina de consum?", [])
        assert "Quin municipi" in response and state["eina"] == "consultar_consum"
        response, _, _ = await answer(client, None, {}, "Alp", [{"ultima_eina": state}])
        assert "Cerdanya" in response
        response, sources, state = await answer(client, None, {}, "Quins productes insegurs publica Consum?", [])
        assert state["eina"] == "consultar_consum" and NOTICES in sources
        _, _, state = await answer(client, None, {}, "Pàgina següent", [{"ultima_eina": state}])
        assert state["arguments"]["pagina"] == 2
        response, sources, _ = await answer(client, None, {}, 'Reus Serveis Municipals està adherida a l’arbitratge?', [])
        assert "REUS SERVEIS MUNICIPALS" in response and COMPANIES in sources
        for question, action in (
            ("Vull presentar una denúncia de consum", "consum-denuncia"),
            ("Com puc veure l’estat de la meva reclamació de consum?", "consum-estat"),
            ("Vull adherir la meva empresa al sistema arbitral", "consum-adhesio-alta"),
        ):
            route = await call("cercar_gencat", q=question, web=False)
            assert route["fonts"][0]["operacio_digital"] == action, route
            inventory = await call("consultar_serveis_digitals", operacio=action)
            assert inventory["operacions"][0]["execucio"] == "no_verificada"
        food, older_food, allergens, supplements, pharma, recalls, safety, devices, national, local = await asyncio.gather(
            call(mode="avisos", tipus="aliments"),
            call(mode="avisos", tipus="aliments", pagina=2),
            call(mode="avisos", tipus="allergens"),
            call(mode="avisos", tipus="complements_alimentaris"),
            call(mode="avisos", tipus="alertes_farmaceutiques"),
            call(mode="avisos", tipus="qualitat_medicaments", limit=2, **{"any": 2026}),
            call(mode="avisos", tipus="seguretat_medicaments", q="Semaglutida", **{"any": 2026}),
            call(mode="avisos", tipus="productes_sanitaris", q="Dexcom"),
            call(mode="avisos", tipus="desproveiments_aemps", limit=3),
            call(mode="avisos", tipus="desproveiments", q="644906"),
        )
        for listing in (food, older_food, allergens, supplements, pharma):
            assert listing["files"] and all(row["data_publicacio"] for row in listing["files"])
        assert all(x["font"].startswith(FOOD_ALERTS) for x in (food, older_food, allergens, supplements))
        assert {r["url"] for r in food["files"]}.isdisjoint(r["url"] for r in older_food["files"])
        assert pharma["font"] == PHARMA_ALERTS
        assert recalls["seguent"] == 2 and all(row["any_publicat"] == 2026 for row in recalls["files"])
        assert safety["files"][0]["titol"] == "Semaglutida"
        assert devices["files"] and len(devices["fonts_arxiu"]) == 2
        assert national["font"].startswith(CIMA_API) and national["seguent"] == 3
        assert national["files"][0]["inici_publicat"] and national["disponibilitat_local"] == "no_verificada"
        code = national["files"][0]["codi_nacional"]
        exact = await call(mode="avisos", tipus="desproveiments_aemps", q=code)
        assert exact["files"] and {x["codi_nacional"] for x in exact["files"]} == {code}
        assert local["font"] == SHORTAGES and local["files"][0]["codi_nacional"] == "644906"
        missing = await call(mode="avisos", tipus="seguretat_medicaments", **{"any": 1900})
        assert missing["estat"] == "any_no_publicat" and 2026 in missing["anys_publicats"]
        unexpected = await client.call_tool("consultar_consum", {"mode": "avisos", "tipus": "aliments", "any": 2026})
        assert unexpected.isError
        for question, kind, source in (
            ("Quines alertes alimentàries hi ha?", "aliments", NOTICE_LISTS["aliments"][0]),
            ("Alertas sobre alérgenos", "allergens", NOTICE_LISTS["allergens"][0]),
            ("Alertes d’al·lèrgens", "allergens", NOTICE_LISTS["allergens"][0]),
            ("Alertes de seguretat dels medicaments el 2026 sobre «Semaglutida»", "seguretat_medicaments",
             PHARMA_ALERTS + "seguretat/2026/"),
            ("Problemes de subministrament AEMPS", "desproveiments_aemps", CIMA_API),
        ):
            response, sources, state = await answer(client, None, {}, question, [])
            assert response and state["arguments"]["tipus"] == kind, (question, state)
            assert any(url.startswith(source) for url in sources), (question, sources)
        route = await call("cercar_gencat", q="Com puc accedir a SAFCat?", web=False)
        assert route["fonts"][0]["operacio_digital"] == "salut-safcat-acces"

        private = await client.call_tool("consultar_consum", {"mode": "empreses", "q": "user@example.com"})
        assert private.isError
        register = await call(mode="empreses", limit=1)
        assert register["seguent"] == 1
        print(f'Verified municipal and county offices, a live register with {register["total"]} entries, '
              f'{national["total"]} active CIMA shortage records, food and pharmaceutical archives, and official handoffs.')


if __name__ == "__main__":
    asyncio.run(main())
