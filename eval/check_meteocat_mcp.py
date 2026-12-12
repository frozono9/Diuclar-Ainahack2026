"""Verify public Meteocat warnings, forecasts, viewer observations, XEMA and climate over MCP."""
import asyncio
import json
import os
from datetime import datetime
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.discovery import MADRID, _download
from gencat.mcp_chat import answer
from gencat.meteocat import DATASETS, GENERAL, OPEN_DATA, _embedded, _warnings


def check_replaced_warning():
    def edition(issued, county):
        return {"dataEmisio": f"2026-11-26T0{issued}:00Z", "dataInici": "2026-11-26T00:00Z",
                "dataFi": "2026-11-26T06:00Z", "tipus": "Avís", "evolucions": [{"dia": "2026-11-26T00:00Z",
                    "periodes": [{"nom": "00-06", "afectacions": [{"idComarca": county, "perill": 1}]}]}]}

    episode = {"meteor": {"nom": "Vent"}, "estat": {"nom": "Obert"}, "avisos": [edition(2, 1), edition(3, 2)]}
    fixture = f"avisos: {json.dumps([[episode]])},\nepisodisPreavisos: []"
    now = datetime(2026, 11, 26, 5, tzinfo=MADRID)
    rows = _warnings({}, fixture, {1: "Alt Camp", 2: "Alt Empordà"}, None, None, None, False, 0, 10, now)
    assert [row["codi_comarca"] for row in rows["resultats"]] == [2]


async def main():
    check_replaced_warning()
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(mode, **args):
            response = await client.call_tool("consultar_meteocat", {"mode": mode, **args})
            assert not response.isError, response.content
            result = response.structuredContent
            print(mode, result["estat"], result.get("total"), flush=True)
            return result

        now = datetime.now(MADRID)
        today = now.date().isoformat()
        source = _download(GENERAL)[2].decode("utf-8").split("Meteocat.avisosSMP({", 1)[1]
        raw = _embedded(source, r"^\s*avisos:\s*")
        latest = {(episode["meteor"]["nom"], max(row["dataEmisio"] for row in episode["avisos"]))
                  for group in raw for episode in group if episode["avisos"]}
        warnings = await call("avisos", limit=50)
        assert warnings["font"] == GENERAL
        assert warnings["estat"] in {"resultats_publicats", "sense_registres_publicats"}
        for item in warnings["resultats"]:
            start, finish = (datetime.fromisoformat(item[key]) for key in ("inici_utc", "fi_utc"))
            issued = datetime.fromisoformat(item["emisio_utc"])
            assert (item["meteor"], issued.isoformat(timespec="minutes").replace("+00:00", "Z")) in latest
            assert start < finish and item["comarca"] and 0 <= item["grau_perill_font"] <= 6
            assert item["actiu_ara"] == (start <= now < finish)
        local = await call("avisos", comarca="Baix Camp", q="vent", actius_ara=True)
        assert all(row["comarca"] == "Baix Camp" and row["actiu_ara"] for row in local["resultats"])
        assert (await call("avisos", comarca="qrzxxqz"))["estat"] == "cal_comarca"

        general = await call("prediccio_general", dia=today)
        assert general["resultats"][0]["variables"]["precipitacions"]
        comarcal = await call("prediccio_comarcal", municipi="Barcelona", dia=today)
        assert comarcal["resultats"][0]["comarca"] == "Barcelonès" and comarcal["resultats"][0]["franges"]
        uvi = await call("uvi", comarca="Barcelonès", dia=today)
        assert uvi["resultats"][0]["capital"] == "Barcelona"
        mountain = await call("pirineu", dia=today, q="Pirineu oriental")
        assert mountain["resultats"] and all(row["franja_font"] and row["publicacio_font"] for row in mountain["resultats"])
        assert (await call("esqui", dia=today))["abast"] == "zones_de_muntanya"
        assert (await call("estacions_esqui", q="Baqueira"))["resultats"][0]["nom"] == "Baqueira Beret"

        beaches = await call("platges", municipi="Barcelona", limit=50)
        assert any(row["slug"] == "barcelona-de-la-barceloneta" for row in beaches["resultats"])
        beach = await call("platges", q="Barceloneta", dia=today, limit=2)
        assert beach["tipus"] == "prediccio_horaria" and beach["seguent"] == 2
        source = _download(beach["url_consulta"])[2].decode("utf-8").split("function drawPlatja()", 1)[1]
        hourly = _embedded(source, r"(?m)^\s*dades:\s*")
        for row in beach["resultats"]:
            at = datetime.fromisoformat(row["hora_utc"])
            assert at.astimezone(MADRID).date().isoformat() == today
            exact = next(record for record in hourly if datetime.fromisoformat(record["data"]) == at)
            assert row["variables"]["altura_ona"] == next(v["valor"] for v in exact["variables"] if v["nom"] == "altura_ona")
        page_two = await call("platges", q="Barceloneta", dia=today, inici=2, limit=2)
        assert page_two["resultats"][0]["hora_utc"] > beach["resultats"][-1]["hora_utc"]
        assert (await call("platges", q="xyzzqplv"))["estat"] == "sense_registres_publicats"
        for county in ("Alt Empordà", "Barcelonès", "Tarragonès"):
            marine = await call("mar_obert", comarca=county, limit=50)
            assert marine["resultats"]
            assert all(row["comarca"] == county and row["hora_font"].endswith("TU")
                       for row in marine["resultats"])
            assert any((row["alcada_ona_font"] or "").endswith(" m") for row in marine["resultats"])
            if county == "Alt Empordà":
                assert {row["sector_font"] for row in marine["resultats"]} == {"Alt Empordà Nord", "Alt Empordà Sud"}
        radar = (await call("radar"))["resultats"][0]
        assert datetime.fromisoformat(radar["hora_utc"]).utcoffset().total_seconds() == 0
        if radar["estat_mostra"] == "verificada":
            _, mime, png = _download(radar["mostra_imatge"])
            assert mime.startswith("image/png") and png.startswith(b"\x89PNG\r\n\x1a\n")
        else:
            print("XRAD sample PNG unavailable during check.", flush=True)
        lightning = await call("llamps", limit=2)
        assert lightning["estat"] in {"resultats_publicats", "sense_registres_publicats"}
        for row in lightning["resultats"]:
            assert -90 <= row["latitud"] <= 90 and -180 <= row["longitud"] <= 180
            assert datetime.fromisoformat(row["hora_utc"]) <= datetime.fromisoformat(lightning["instant_visor_utc"])

        stations = await call("estacions", municipi="Barcelona", limit=10)
        assert any(row["codi_estacio"] == "X4" and row["nom_estat_ema"] == "Operativa" for row in stations["resultats"])
        var = await call("variables", variable="32")
        assert var["resultats"][0]["nom_variable"] == "Temperatura"
        readings = await call("mesures", estacio="X4", variable="32", limit=2)
        measured = json.loads(_download(OPEN_DATA + "resource/" + DATASETS["mesures"] + ".json", params={
            "codi_estacio": "X4", "codi_variable": "32", "$order": "data_lectura desc,id", "$limit": 2,
        })[2])
        assert [row["id"] for row in readings["resultats"]] == [row["id"] for row in measured]
        assert all(row["unitat"] == "°C" and row.get("qualitat_font") for row in readings["resultats"])
        daily = await call("diaries", estacio="X4", variable="1000", des_de="2026-11-20", fins_a="2026-11-25")
        assert daily["resultats"] and all("2026-11-20" <= row["data_lectura"][:10] <= "2026-11-25" for row in daily["resultats"])
        means = await call("atles_mitjanes", municipi="Barcelona")
        assert means["resultats"] and {row["codi_municipi"] for row in means["resultats"]} == {"080193"}
        extremes = await call("atles_extrems", municipi="Abrera")
        assert extremes["resultats"] and extremes["resultats"][0]["valor"]

        for args in ({"mode": "mesures", "estacio": "X4", "des_de": "2026-11-25", "fins_a": "2026-11-24"},
                     {"mode": "avisos", "q": "private@example.com"}, {"mode": "uvi", "variable": "32"},
                     {"mode": "llamps", "dia": today}, {"mode": "radar", "municipi": "Barcelona"}):
            assert (await client.call_tool("consultar_meteocat", args)).isError
        _, _, state = await answer(client, None, {}, "Mesures XEMA a Barcelona?", [])
        assert state["estat"] == "cal_estacio"
        text, _, state = await answer(client, None, {}, "X4", [{"ultima_eina": state}])
        assert state["arguments"]["estacio"] == "X4" and "X4" in text
        _, _, state = await answer(client, None, {}, "Avisos de vent al Baix Camp avui?", [])
        assert state["arguments"]["comarca"] == "Baix Camp" and state["arguments"]["mode"] == "avisos"
        for question, mode in (("Predicció per a mar obert", "mar_obert"), ("Radar de Meteocat", "radar"),
                               ("Mapa de llamps Meteocat", "llamps"), ("Previsió de la platja de la Barceloneta demà?", "platges"),
                               ("Predicció per a platges a Barcelona", "platges")):
            text, links, state = await answer(client, None, {}, question, [])
            assert state["arguments"]["mode"] == mode and links and text
            if "Barceloneta" in question:
                assert "Barceloneta" in text and any("/barcelona-de-la-barceloneta" in link for link in links)
            elif "a Barcelona" in question:
                assert state["arguments"]["municipi"] == "Barcelona"
        for question, expected in (("Com demanar una clau API de Meteocat?", "meteo-api"),
                                   ("Necessito un certificat de dades meteorològiques", "meteo-certificat")):
            response = await client.call_tool("cercar_gencat", {"q": question, "web": False})
            assert response.structuredContent["fonts"][0]["operacio_digital"] == expected
    print("Live Meteocat routes verified.")


if __name__ == "__main__":
    asyncio.run(main())
