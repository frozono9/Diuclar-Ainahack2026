"""Compare station timetable results over stdio MCP with the official FGC feed."""
import asyncio
import os
import sys
from pathlib import Path
from unittest.mock import patch

from google.transit import gtfs_realtime_pb2 as gtfs

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gencat.transport import RECORDS, _departures, realtime


async def main():
    params = {"where": "stop_name = 'Abrera'", "limit": 100,
              "order_by": "departure_time asc,route_short_name asc,trip_headsign asc,stop_id asc"}
    data = httpx.get(RECORDS, params=params, timeout=12).raise_for_status().json()["results"]
    day = data[0]["date"]
    keys = ("departure_time", "route_short_name", "trip_headsign")
    expected = [tuple(r[k] for k in keys) for r in data if r["departure_time"] >= "16:00:00"][:3]
    assert expected
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(**args):
            response = await client.call_tool("consultar_fgc", args)
            assert not response.isError, response.content
            return response.structuredContent

        got = await call(estacio="Abrera", dia=day, des_de="16:00:00", limit=3)
        assert expected == [tuple(r[k] for k in keys) for r in got["horaris"]]
        assert (await call(estacio="Abrera o Rubí", dia=day))["opcions"] == ["Abrera", "Rubí Centre"]
        assert (await call(estacio="Abrera", dia="2099-01-01"))["estat"] == "dia_no_publicat"
        for mode in ("avisos", "sortides", "posicions"):
            args = {"mode": mode, "limit": 3}
            if mode == "sortides":
                args["estacio"] = "Plaça Catalunya"
            response = await client.call_tool("consultar_fgc_temps_real", args)
            assert not response.isError, response.content
            feed = response.structuredContent
            assert feed["estat"] in {"resultats_publicats", "sense_resultats", "feed_desactualitzat"}, feed
            assert feed["publicada"] and feed["url_consulta"]
            for row in feed["resultats"]:
                if mode == "avisos":
                    assert row["id"] and "abast" in row
                elif mode == "sortides":
                    assert row["parada"].startswith("PC") and row.get("destinacio") != feed["estacio"]
                else:
                    assert -90 <= row["latitud"] <= 90 and -180 <= row["longitud"] <= 180
            print(mode, feed["estat"], len(feed["resultats"]), feed["publicada"])
    stale = gtfs.FeedMessage()
    stale.header.gtfs_realtime_version = "2.0"
    stale.header.timestamp = 1
    with patch("gencat.transport._stations", return_value=({}, {})), patch(
        "gencat.transport._feed", return_value=("https://dadesobertes.fgc.cat/", stale)
    ):
        assert realtime("avisos", None, "ca", 0, 3)["estat"] == "feed_desactualitzat"
    sample = gtfs.FeedMessage()
    for trip_id, destination in (("terminates", "Plaça Catalunya"), ("continues", "Sabadell")):
        entry = sample.entity.add(id=trip_id)
        entry.trip_update.trip.trip_id = trip_id
        stop = entry.trip_update.stop_time_update.add(stop_id="PC2")
        stop.departure.time = 160
        stop.departure.delay = 45
    trip_metadata = {"terminates": {"destinacio": "Plaça Catalunya"},
                     "continues": {"destinacio": "Sabadell", "ruta": "S2"}}
    [departure] = _departures(sample, {"PC2": "Plaça Catalunya"}, "Plaça Catalunya", 100, trip_metadata)
    assert departure["ruta"] == "S2" and departure["retard_segons"] == 45
    print(day, expected, "ambiguity, unavailable day, stale feed and departure filtering passed")


if __name__ == "__main__":
    asyncio.run(main())
