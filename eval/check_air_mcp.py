"""Compare XVPCA archive readings with MCP results and check viewer freshness."""
import asyncio
import os
import sys
from datetime import datetime
from pathlib import Path

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gencat.air import AUTO, FORECAST, MANUAL
from gencat.discovery import MADRID


async def main():
    settings = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                     cwd=ROOT, env=dict(os.environ))
    async with stdio_client(settings) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def measure(**args):
            response = await client.call_tool("consultar_aire", args)
            assert not response.isError, response.content
            return response.structuredContent

        conditions = {"data": "2026-11-24T00:00:00.000", "codi_eoi": "08015021", "contaminant": "NOX"}
        manual_conditions = {"ano": 2026, "mes": 7, "codi_eoi": "08019052", "nom_contaminant": "PM10"}
        async with httpx.AsyncClient(timeout=12) as http:
            auto = (await http.get(AUTO, params=conditions)).raise_for_status().json()[0]
            manual = (await http.get(MANUAL, params=manual_conditions)).raise_for_status().json()[0]
        result = await measure(mode="automatica", estacio="08015021", contaminant="NOX", dia="2026-11-24")
        as_chat = await measure(mode="automatica", municipi="Qualitat de l’aire a Badalona a les 03:00",
                                contaminant="NOX", dia="2026-11-24")
        assert as_chat["municipi"] == "Badalona"
        [entry] = result["files"]
        assert entry["unitats"] == auto["unitats"] and entry["valors"] == {k: auto[k] for k in auto if k.startswith("h")}
        assert entry["valors"]["h03"] == "43"
        manually = await measure(mode="manual", estacio="08019052", contaminant="PM10", dia="2026-07-01")
        assert manually["files"][0]["valors"] == {"d01": manual["d01"]}
        viewer = await measure(municipi="Barcelona", contaminant="NO2", limit=3)
        if viewer["estat"] == "index_desactualitzat":
            assert not viewer["files"]
            assert (datetime.now(MADRID) - datetime.fromisoformat(viewer["data_feed"])).total_seconds() > 10800
            if viewer["lectures_provisionals"]["estat"] == "mesures_provisionals":
                assert viewer["lectures_provisionals"]["files"]
                provisional = viewer["lectures_provisionals"]
                async with httpx.AsyncClient(follow_redirects=True, timeout=12) as http:
                    raw = (await http.get(provisional["font"])).raise_for_status().json()
                stations = {feature["id"]: feature["properties"] for feature in raw["features"]}
                for record in provisional["files"]:
                    assert record["contaminant"] == "NO2"
                    station = stations[record["codi"]]
                    pollutant = next(p for p in station["contaminants"] if p["abbr"] == "NO2")
                    hour = datetime.fromisoformat(record["observada"]).strftime("%H")
                    assert record["valor"] == next(r["valor"] for r in pollutant["dadesHoraries"] if r["hora"] == hour)
                print("Compared", len(provisional["files"]), "provisional NO2 readings with the official feed.")
            else:
                assert viewer["arxiu_automatic"]["files"]
        else:
            assert viewer["estat"] == "index_publicat", viewer
        routing = await client.call_tool("cercar_gencat", {"q": "Qualitat de l’aire demà a Barcelona", "web": False})
        assert routing.structuredContent["fonts"][0]["url"] == FORECAST
        no_data = await measure(mode="automatica", municipi="Barcelona", dia="2099-01-01")
        assert no_data["estat"] == "sense_mesures"
        ambiguous = await measure(municipi="Barcelona o Badalona")
        assert ambiguous["estat"] == "cal_municipi" and len(ambiguous["opcions"]) == 2
        print("Badalona NOX h03", entry["valors"]["h03"], entry["unitats"], "Barcelona manual PM10", manual["d01"])
        print("Viewer", viewer["estat"], viewer["data_feed"], "missing and ambiguous cases passed")


if __name__ == "__main__":
    asyncio.run(main())
