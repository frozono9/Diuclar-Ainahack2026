"""Compare drought history and reservoir readings with publisher records through MCP."""
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gencat.sports import rows
from gencat.water import DROUGHT, RESERVOIRS


async def main():
    _, totals = rows(DROUGHT, **{"$select": "count(*) as changes,count(distinct codi_municipi) as towns,"
                                 "count(distinct codi_unitat_explotaci) as units,max(data_canvi_estat_sequera) as last_change"})
    _, latest = rows(RESERVOIRS, **{"$select": "max(dia) as dia"})
    day = latest[0]["dia"]
    _, expected = rows(RESERVOIRS, dia=day, **{"$order": "estaci", "$limit": 100})
    params = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"], cwd=ROOT, env=dict(os.environ))
    async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
        await client.initialize()
        async def check(**payload):
            value = await client.call_tool("consultar_aigua", payload)
            assert not value.isError, value.content
            return value.structuredContent

        all_stations = await check(mode="embassaments", dia=day[:10])
        assert expected and all_stations["dades"] == expected
        for station in expected:
            record = await check(mode="embassaments", dia=day[:10], lloc=station["estaci"])
            assert record["dades"] == [station]
        assert (await check(mode="embassaments", lloc="zzzqqxyy"))["estat"] == "sense_registre"
        for stamp, level in [("2024-06-28", "ALERTA"), ("2025-04-11", "PREALERTA")]:
            result = await check(mode="sequera", lloc="Barcelona", dia=stamp)
            assert result["dades"][0]["estat_sequera_hidrol_gic"] == level
            assert result["dades"][0]["data_canvi_estat_sequera"][:10] == stamp
        lack = await check(mode="sequera", lloc="Lleida")
        assert lack["estat"] == "sense_registre" and lack["altres_demarcacions"]
        future = await check(mode="embassaments", dia="2099-01-01")
        assert future["estat"] == "data_futura"
    report = {"consultada": datetime.now(timezone.utc).isoformat(), "drought": totals[0],
              "reservoir_day": day[:10], "stations_verified": [r["estaci"] for r in expected]}
    path = ROOT / "eval/results/water.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(report)


if __name__ == "__main__":
    asyncio.run(main())
