"""Exercise public hunting sources and transaction discovery through stdio MCP."""
import asyncio
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from gencat.hunting import CALENDAR, DRAW, MAP_GUIDE, NOTICE
from gencat.mcp_chat import answer

ROOT = Path(__file__).resolve().parents[1]


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def tool(name, **arguments):
            response = await client.call_tool(name, arguments)
            assert not response.isError, response.content
            return response.structuredContent

        async def hunt(**args):
            return await tool("consultar_caca", **args)

        area = await hunt(matricula="t-10026", q="Codony", comarca="Conca de Barberà")
        [parcel] = area["resultats"]
        assert parcel["propietats"]["nom"] == "El Codony" and "titular" not in parcel["propietats"]
        assert area["abast"] == "limits_cartografics_orientatius" and area["font"] == MAP_GUIDE
        point = await hunt(punt=[42.052, 3.130], figura="controlada")
        assert point["resultats"][0]["propietats"]["matricula"] == "ZCC0020"
        sector = await hunt(matricula="ZCC0020", tipus_terreny="sectors")
        assert sector["capa"] == "FAUNA_APC_CATAL_SECTORS" and sector["total"] >= 1
        args = {"figura": "controlada", "limit": 2}
        first = await hunt(**args)
        second = await hunt(**args, inici=first["seguent"])
        assert first["total"] >= 20 and {r["id"] for r in first["resultats"]}.isdisjoint(
            {r["id"] for r in second["resultats"]})
        history = await hunt(mode="batudes", dia="2022-08-26", matricula="L-10365")
        assert history["resultats"][0]["propietats"]["data_prevista_font"] == "26-AUG-22"
        assert history["vigencia"] == "vigencia_no_verificada" and history["font"] == NOTICE
        date_query = await hunt(mode="batudes", dia="2026-11-26")
        assert date_query["estat"] == "sense_resultats" and date_query["vigencia"] == history["vigencia"]
        ports = await hunt(mode="calendari_ports", dia="2026-11-28")
        assert ports["total"] == 1 and ports["resultats"][0]["lloc_font"] == "HORTA DE SANT JOAN"
        assert ports["pdf_calendari"].endswith("/calendari-batudes.pdf")
        assert (await hunt(mode="calendari_ports"))["total"] == 73
        assert (await hunt(mode="calendari_ports", dia="2099-08-26"))["estat"] == "dia_fora_interval"
        assert (await hunt(mode="calendari_ports", dia="2026-11-26"))["estat"] == "sense_previsio_al_calendari"
        season = await hunt(mode="temporada", any=2026)
        assert season["font"] == CALENDAR
        assert {r["tipus"] for r in season["resultats"]} == {"resolucio", "modificacio", "resum_orientatiu"}
        assert any(r.get("discrepancia_temporada") and r["temporada_titol"] == 2025 and r["temporada_fitxer"] == 2026
                   and r["temporada_contingut"] == 2026
                   for r in season["resultats"])
        assert (await hunt(mode="temporada", any=2099))["estat"] == "temporada_no_publicada"
        draws = await hunt(mode="sortejos", any=2026, q="Montgrí")
        assert draws["font"] == DRAW and all(r["any_font"] == 2026 for r in draws["resultats"])
        assert any("Anul·lació" in r["titol"] for r in draws["resultats"])
        assert any(r["documents"] for r in draws["resultats"] if "Convocatòria" in r["titol"])
        deadlines = await hunt(mode="terminis", q="isard")
        assert deadlines["total"] == 3 and all("isard" in r["especies_font"] for r in deadlines["resultats"])

        for question, tool_name, contains in (
            ("Zona de caça controlada a 42.0520, 3.1300", "consultar_caca", "El Montgrí"),
            ("Hi ha batudes avui?", "consultar_caca", "vigència"),
            ("Hi ha batudes als Ports a Horta de Sant Joan el 2026-11-28?", "consultar_caca", "HORTA DE SANT JOAN"),
            ("Hi ha batudes als Ports el 2026-11-26?", "consultar_caca", "calendari de la reserva"),
            ("Períodes hàbils de caça 2026", "consultar_caca", "Modificació"),
            ("Sortejos de caça del Montgrí de 2026", "consultar_caca", "Anul·lació"),
            ("Com reimprimir la llicència de caça?", "consultar_serveis_digitals", "Reimprimir"),
            ("Com sol·licitar autorització excepcional de caça per danys?", "consultar_serveis_digitals", "danys"),
        ):
            text, links, state = await answer(client, None, {}, question, [])
            assert state["eina"] == tool_name and contains in text and links, (question, text, state)
        for args in ({"mode": "temporada", "dia": "2026-11-26"}, {"matricula": "bad code"},
                     {"mode": "batudes", "dia": "2126-11-26"}, {"bbox": [0, 40, 2, 42]}):
            assert (await client.call_tool("consultar_caca", args)).isError
    print("Validated hunting maps, notice limits, season documents, draws, deadlines and transaction routing.")


if __name__ == "__main__":
    asyncio.run(main())
