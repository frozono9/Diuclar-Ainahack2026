"""Verify live INUNCAT points, flood map queries and river observations."""
import asyncio
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.floods import ACA_LAYERS, PCIVIL, PERIODS, VIEWER
from gencat.mcp_chat import answer


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(mode, **args):
            response = await client.call_tool("consultar_inundacions", {"mode": mode, **args})
            assert not response.isError, response.content
            result = response.structuredContent
            print(mode, result["estat"], result.get("total"), flush=True)
            return result

        all_points = await call("pap", limit=2)
        assert all_points["font"] == PCIVIL and all_points["total"] >= 2500
        points = await call("pap", municipi="Vielha e Mijaran", limit=2)
        assert points["resultats"] and points["seguent"] == 2
        next_points = await call("pap", municipi="Vielha e Mijaran", inici=2, limit=2)
        assert {v["id"] for v in points["resultats"]}.isdisjoint(v["id"] for v in next_points["resultats"])
        by_area = await call("pap", bbox=[0.78, 42.69, 0.81, 42.72], limit=20)
        assert by_area["resultats"]
        for row in by_area["resultats"]:
            y, x = row["punt_wgs84"]
            assert 0.78 <= x <= 0.81 and 42.69 <= y <= 42.72
            assert "USUARI" not in row and "validacio_font" in row

        point = [41.9851, 2.8242]
        mapped = await call("cartografia", punt=point)
        assert set(mapped["capes"]) == set(ACA_LAYERS)
        assert mapped["capes"]["flux_preferent"]["resultats"] and mapped["capes"]["domini_hidraulic"]["resultats"]
        rasters = await call("periodes_retorn", punt=point)
        assert set(rasters["capes"]) == set(PERIODS)
        assert all(rasters["capes"][key]["estat"] == "valor_raster_publicat" for key in ("fluvial_t10", "fluvial_t100", "fluvial_t500"))
        sea = rasters["capes"]["marina_t500"]
        assert sea["estat"] in {"sense_valor_raster", "codi_raster_no_interpretat"}
        if "valor_font" in sea:
            assert sea["valor_font"] < 0
        raw = await call("periodes_retorn", punt=[41.85, 2.6], capa="fluvial_t500")
        assert raw["capes"]["fluvial_t500"]["estat"] == "codi_raster_no_interpretat"
        assert raw["capes"]["fluvial_t500"]["valor_font"] == 999

        stations = await call("estacions", q="Llobregat", limit=3)
        assert stations["total"] > 3 and stations["seguent"] == 3
        live = await call("observacions", estacio="080060-001", variable="cabal")
        [station] = live["resultats"]
        assert station["municipi"] == "ARENYS DE MUNT" and live["url_consulta"] == VIEWER
        [sensor] = station["sensors"]
        assert sensor["estat_mesura"] == "mostra_publicada" and sensor["unitat"] == "m³/s"
        assert sensor["instant_epoch_utc"].endswith("+00:00") and sensor["data_text_font"]
        history = await call("historial", estacio="E01", variable="cabal",
                             des_de="2026-11-24", fins_a="2026-11-25", limit=2)
        assert history["resultats"] and history["seguent"] == 2
        assert all(row["codi_estacio"] == "E01" and row["nivell_qualitat"] for row in history["resultats"])

        for args in ({"mode": "pap", "q": "private@example.com"}, {"mode": "cartografia", "capa": "fluvial_t100"},
                     {"mode": "historial", "des_de": "2026-11-25", "fins_a": "2026-11-24"}):
            assert (await client.call_tool("consultar_inundacions", args)).isError
        _, _, state = await answer(client, None, {}, "Zona inundable T100", [])
        assert state["estat"] == "cal_punt_o_area"
        text, _, state = await answer(client, None, {}, "41.9851, 2.8242", [{"ultima_eina": state}])
        assert state["arguments"]["capa"] == "fluvial_t100" and "valor del raster" in text
        text, links, state = await answer(client, None, {}, "Cabal del Llobregat a Balsareny?", [])
        assert state["arguments"]["mode"] == "observacions" and "Balsareny" in text and VIEWER in links
        reply = await client.call_tool("cercar_gencat", {"q": "Com editar un punt d’actuació prioritària?", "web": False})
        assert reply.structuredContent["fonts"][0]["operacio_digital"] == "inuncat-editar-pap"
    print("Live flood routes verified.")


if __name__ == "__main__":
    asyncio.run(main())
