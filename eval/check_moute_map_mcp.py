"""Exercise the live Mou-te map over stdio MCP, including publisher errors."""
import asyncio
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.mcp_chat import answer
from gencat.transport import PLANNER


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(mode, **args):
            reply = await client.call_tool("consultar_mapa_moute", {"mode": mode, **args})
            assert not reply.isError, reply.content
            data = reply.structuredContent
            assert data["font"] == PLANNER and data["url_consulta"].startswith(PLANNER), data
            print(mode, data.get("capa", ""), data["estat"], data.get("total", ""))
            return data

        catalogue = await call("capes", limit=50)
        layers = {row["capa"] for row in catalogue["resultats"]}
        assert layers >= {"TAD_Vista", "zbe", "Vies_Ciclables_BCN", "tmb", "rodalies"}, catalogue
        assert all(row["extensio_wgs84"] and row["crs_original"] for row in catalogue["resultats"])
        filtered = await call("capes", q="Vies_Ciclables_BCN")
        assert {row["capa"] for row in filtered["resultats"]} == {"Vies_Ciclables_BCN"}

        barcelona = [2.15, 41.37, 2.20, 41.42]
        page = await call("elements", capa="Vies_Ciclables_BCN", bbox=barcelona, limit=2)
        next_page = await call("elements", capa="Vies_Ciclables_BCN", bbox=barcelona,
                               inici=page["seguent"], limit=2)
        assert {row["id"] for row in page["resultats"]}.isdisjoint(row["id"] for row in next_page["resultats"])
        assert all("geometria" not in row and row["propietats"].get("TOOLTIP") for row in page["resultats"])
        metro = await call("elements", capa="tmb", bbox=barcelona, geometria=True, limit=2)
        assert metro["resultats"] and all(row["geometria"]["type"] == "MultiLineString" for row in metro["resultats"])
        route = await call("elements", capa="TAD_Vista", limit=1)
        assert route["resultats"] and route["resultats"][0]["propietats"].get("ROUTE")
        rail = await call("elements", capa="rodalies", limit=2)
        assert rail["resultats"] and rail["resultats"][0]["propietats"].get("SERVEIS")
        rail_box = await call("elements", capa="rodalies", bbox=barcelona, limit=2)
        assert rail_box["resultats"] and rail_box["resultats"][0]["propietats"].get("SERVEIS")
        assert (await call("elements", capa="zzNoPublicada"))["estat"] == "capa_no_publicada"

        inside = await call("zbe", punt=[41.3877, 2.1701])
        assert inside["dins_capa_moute"] and any(row["nom_font"] for row in inside["resultats"])
        outside = await call("zbe", punt=[41.9795, 2.8164])
        assert outside["dins_capa_moute"] is False and outside["resultats"] == []

        ca = await call("oficines", q="Barcelona FGC", servei="Factures")
        en = await call("oficines", q="Barcelona FGC", servei="Invoices", llengua="en")
        assert ca["resultats"] and en["resultats"]
        assert ca["resultats"][0]["serveis"]["factures"] == "Factures"
        assert en["resultats"][0]["serveis"]["factures"] == "Invoices"
        assert any(row["punts_wgs84"] and row["cita_font"] == "SI" and row["url_operador"]
                   for row in ca["resultats"])
        closed = await call("oficines", q="Mataró")
        assert any(row["obert_font"] == "NO" for row in closed["resultats"])
        for args in ({"mode": "oficines", "q": "user@example.com"},
                     {"mode": "zbe", "punt": [2.17, 41.39]},
                     {"mode": "elements", "capa": "tmb", "bbox": [2.15, 41.37, 2.20, 42.42]},
                     {"mode": "elements", "capa": "moute:tmb"},
                     {"mode": "elements", "capa": "tmb", "geometria": True, "limit": 6}):
            reply = await client.call_tool("consultar_mapa_moute", args)
            assert reply.isError, reply.content
        text, refs, state = await answer(client, None, {}, "Oficines de transport públic a Barcelona", [])
        assert state["eina"] == "consultar_mapa_moute" and "Barcelona" in text and PLANNER in refs
        text, _, state = await answer(client, None, {}, "ZBE de Mou-te al punt 41.3877, 2.1701", [])
        assert state["arguments"]["mode"] == "zbe" and "INTRARONDES" in text, (text, state)
        print("Catalogue, geometry, zone intersection, offices and natural-language routing passed")


if __name__ == "__main__":
    asyncio.run(main())
