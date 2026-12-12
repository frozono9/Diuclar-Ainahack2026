"""Validate SCT incidents, geographic enrichment, cameras and restriction handoffs."""
import asyncio
import os
from pathlib import Path
import re
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.discovery import _download
from gencat.mcp_chat import answer
from gencat.roads import ADR, CIT, GML, MAP, RSS, _bulletin, road_code


async def main():
    _, timestamp, items = await asyncio.to_thread(_bulletin)
    assert timestamp and items
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()

        async def call(name="consultar_transit_viari", **args):
            response = await client.call_tool(name, args)
            assert not response.isError, response.content
            return response.structuredContent

        live, cameras, restrictions = await asyncio.gather(
            call(limit=100),
            call(mode="cameres", carretera="C58", pk=1.8, limit=5),
            call(mode="restriccions", carretera="AP-7", dia="2026-12-03", vehicle="perilloses"),
        )
        assert live["publicada"] and live["font"] == RSS and live["portal"] == CIT
        assert live["estat_feed"] in {"recent", "endarrerida"} and live["total"] > 0
        assert live["font_geografica"] == GML and any(row.get("latitud") for row in live["files"])
        assert set(row["id"] for row in live["files"]) & {row.findtext("guid") for row in items}
        route = next(road_code(row["carretera"]) for row in live["files"] if road_code(row["carretera"]))
        targeted = await call(carretera=route, limit=100)
        assert targeted["files"] and all(road_code(row["carretera"]) == route for row in targeted["files"])
        empty = await call(carretera="XYZ-99999")
        assert empty["estat"] == "sense_coincidencies" and empty["total"] == 0

        assert cameras["portal"] == MAP and cameras["total"] > 0
        nearest = cameras["files"][0]
        assert nearest["pk"] == "1.82" and nearest["distancia_pk"] == 0.02
        _, mime, image = await asyncio.to_thread(_download, nearest["imatge"], max_bytes=5_000_000)
        assert mime.startswith("image/") and image.startswith((b"GIF", b"\x89PNG", b"\xff\xd8"))
        assert restrictions["aplicacio_al_trajecte"] == "no_verificada"
        [pdf] = restrictions["files"]
        assert re.search(r"12-Desembre-2026_Mercaderies-perilloses", pdf["url"])
        assert any("ISP/300/2026" in doc["titol"] for doc in restrictions["resolucions"])
        _, _, body = await asyncio.to_thread(_download, pdf["url"], max_bytes=5_000_000)
        assert body.startswith(b"%PDF")
        old = await call(mode="restriccions", dia="1900-01-04")
        assert old["estat"] == "mes_no_localitzat" and not old["files"]
        invalid = await client.call_tool("consultar_transit_viari", {"pk": 5})
        assert invalid.isError

        text, links, state = await answer(client, None, {}, "Càmeres de trànsit de la C-58", [])
        assert "MONTCADA I REIXAC" in text and MAP in links and state["arguments"]["mode"] == "cameres"
        text, links, state = await answer(client, None, {}, "Restriccions de camions ADR", [])
        assert "calculador oficial" in text and links == [ADR]
        for question, operation in (
            ("On puc pagar una multa de trànsit?", "sct-pagament"),
            ("Vull consultar els expedients de trànsit", "sct-expedients"),
            ("Com em dono d’alta al DEV?", "sct-dev"),
        ):
            route = await call("cercar_gencat", q=question, web=False)
            assert route["fonts"][0]["operacio_digital"] == operation
    print(f'Verified {live["total"]} published SCT incidents, {cameras["total"]} C-58 cameras, a live image and monthly restriction sources.')


if __name__ == "__main__":
    asyncio.run(main())
