"""Verify the public Mou-te MCP modes and chat handoffs against the live publisher."""
import asyncio
from base64 import b64decode
from datetime import date, timedelta
import json
import os
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gencat.mcp_chat import answer
from gencat.discovery import _download
from gencat.transport import PLANNER


def check_share(route, row, tab):
    """Apply the published web client's query decoding and result selector."""
    share = urlsplit(route["enllac_cerca"])
    detail = urlsplit(row["enllac_resultat"])
    assert share.query == detail.query
    request = json.loads(b64decode(parse_qs(share.query)["info"][0], validate=True))
    assert request["data"] == date.fromisoformat(route["dia_consulta"]).strftime("%d/%m/%Y")
    assert f'{int(request["hora"]):02d}:{int(request["minut"]):02d}' == route["hora_consulta"]
    assert request["horaSA"] == ("A" if route["criteri_hora"] == "arribada" else "S")
    for field, key in (("origin", "origen"), ("destination", "desti")):
        point = route[key]
        assert request[field]["coordinates"] == [point["longitud"], point["latitud"]]
    group, pos, actual_tab = detail.path.split("/")[-3:]
    assert int(actual_tab) == tab and detail.path.rsplit("/", 3)[0] == share.path
    _, mime, page = _download(row["enllac_resultat"])
    assert "text/html" in mime and b"Mou-te amb transport" in page
    _, _, raw = _download(route["url_consulta"], max_bytes=4_000_000, timeout=12)
    trip = next(it for it in json.loads(raw)["llistaItineraris"]["itinerari"]
                if str(it["grup"]) == group and str(it["pos"]) == pos)
    assert trip["dataSortida"] == row["dia_sortida"]
    assert trip["horaSortida"].replace(".", ":") == row["hora_sortida"]


async def main():
    server = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(server) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(mode, **arguments):
            response = await client.call_tool("consultar_moute", {"mode": mode, **arguments})
            assert not response.isError, response.content
            payload = response.structuredContent
            assert payload["font"] == PLANNER and payload["url_consulta"].startswith(PLANNER), payload
            print(mode, payload.get("mobilitat", ""), payload["estat"], payload.get("total", ""))
            return payload

        girona = "10010701"
        search = await call("parades", q="Girona")
        assert girona in {row["id"] for row in search["resultats"]}
        assert {row["municipi"] for row in search["resultats"]} >= {"Girona", "Barcelona"}
        close = await call("properes", latitud=41.979537, longitud=2.816437, limit=2)
        assert close["radi_m"] == 500 and close["resultats"][0]["id"] == girona
        assert close["seguent"] == 2
        page = await call("properes", latitud=41.979537, longitud=2.816437, inici=2, limit=2)
        assert {row["id"] for row in close["resultats"]}.isdisjoint(row["id"] for row in page["resultats"])
        lines = await call("linies", parada=girona, limit=50)
        assert any(row["operador"] and row["a_demanda"] and row["notes"] for row in lines["resultats"])
        departures = await call("sortides", parada=girona, limit=3)
        assert "Girona" in departures["parada"] and departures["resultats"]
        assert departures["zona_horaria"] == "Europe/Madrid"
        times = [row["hora_local"] for row in departures["resultats"]]
        assert times == sorted(times)
        assert all(row["tipus_hora"] in {"programada", "temps_real", "no_indicat"}
                   and row["desti"] for row in departures["resultats"])
        alerts = await call("avisos", q="FGC")
        assert all(row["titol"] and row["data_font"] for row in alerts["resultats"])
        for language in ("ca", "es", "en"):
            passenger_reports = await call("incidencies_usuaris", llengua=language)
            assert passenger_reports["estat"] in {"resultats_publicats", "sense_incidencies_publicades"}
        news = await call("novetats")
        assert all(row["titol"] and row["data_font"] for row in news["resultats"])
        parking = await call("aparcament", q="Vic")
        assert any(row["nom"] == "Vic - RENFE" and row["places_cotxe"] for row in parking["resultats"])
        occupancy = await call("aparcament_directe")
        assert occupancy["estat"] in {"resultats_publicats", "sense_dades_temps_real"}
        assert occupancy["url_consulta"].endswith("/parking/RT")
        if occupancy["estat"] == "sense_dades_temps_real":
            assert occupancy["resultats"] == []
        assert (await call("parades", q="zzzzzzxyz"))["estat"] == "sense_resultats"
        assert (await call("sortides", parada="99999999"))["estat"] == "sense_resultats"
        trip_options = {"origen": "Girona", "desti": "Barcelona Sants",
                        "dia": (date.today() + timedelta(days=1)).isoformat(), "hora": "08:00",
                        "limit": 2}
        choice = await client.call_tool("consultar_moute", {"mode": "itineraris", **trip_options})
        assert not choice.isError, choice.content
        assert choice.structuredContent["estat"] == "cal_parada"
        assert any(row["id"] == "10013978" for row in choice.structuredContent["opcions_origen"])
        assert any(row["id"] == "10011009" for row in choice.structuredContent["opcions_desti"])
        for time_mode in ("sortida", "arribada"):
            route = await call("itineraris", **trip_options, origen_id="10013978", desti_id="10011009",
                               criteri_hora=time_mode)
            assert route["resultats"] and route["criteri_hora"] == time_mode, route
            assert route["planificador"].startswith(PLANNER + "itinerary/")
            assert all(any(leg["linia"] and leg["operador"] for leg in row["etapes"])
                       for row in route["resultats"])
            check_share(route, route["resultats"][0], 0)
        sants = [41.379622, 2.139719]
        catalunya = [41.3857, 2.1701]
        for travel, origin, end, legs, extra in (
            ("a_peu", sants, catalunya, {"a_peu"}, {}),
            ("bicicleta", sants, catalunya, {"bicicleta"}, {"preferencia_bici": "rapida"}),
            ("bicicleta_i_transport", [41.50349, 2.08931], sants, {"bicicleta", "transport_public"}, {}),
            ("cotxe_i_transport", [41.2175, 1.7267], sants, {"cotxe", "transport_public"}, {}),
        ):
            route = await call("itineraris", origen_coordenades=origin, desti_coordenades=end,
                               dia=trip_options["dia"], hora="09:00", mobilitat=travel, limit=2, **extra)
            assert route["mobilitat"] == travel and route["resultats"], route
            assert all(legs <= {leg["mode"] for leg in row["etapes"]} for row in route["resultats"])
            if travel in {"a_peu", "bicicleta"}:
                assert any(leg["distancia_m"] and leg["maniobres"] for leg in route["resultats"][0]["etapes"])
            if travel == "bicicleta":
                assert route["preferencia_bici"] == "rapida"
            if travel == "a_peu":
                check_share(route, route["resultats"][0], 2)
            else:
                assert route["enllac_cerca"] and not route["resultats"][0]["enllac_resultat"]
        landmark = await call("itineraris", origen="Estació de Sants", desti="Plaça Catalunya Barcelona",
                              hora="10:00", mobilitat="a_peu", limit=1)
        assert landmark["desti"]["tipus"] == "via_publica" and landmark["resultats"], landmark
        widget = await call("enllac_desti", desti="Estació de Sants", llengua="en")
        for link in (widget["enllac_desti"], widget["url_incrustable"]):
            _, mime, _ = _download(link)
            assert "text/html" in mime
        assert "/10011009/" in widget["url_incrustable"] and widget["url_incrustable"].endswith("/to_STOP")
        point_link = await call("enllac_desti", desti_coordenades=catalunya)
        assert point_link["url_incrustable"].endswith("/to_ADDRESS")
        for arguments in ({"mode": "parades", "q": "user@example.com"},
                          {"mode": "linies"}, {"mode": "properes", "latitud": 41.9},
                          {"mode": "itineraris", "origen_coordenades": [45, 2], "desti_coordenades": sants},
                          {"mode": "itineraris", "origen_coordenades": sants, "origen_id": "10011009",
                           "desti_coordenades": catalunya},
                          {"mode": "sortides", "parada": "../../etc"}):
            response = await client.call_tool("consultar_moute", arguments)
            assert response.isError, response.content
        text, links, state = await answer(client, None, {}, "Properes sortides de Girona amb Mou-te", [])
        assert "10010701" in text and links == [PLANNER] and girona in state["opcions_parada"], (text, state)
        text, links, state = await answer(client, None, {}, girona, [{"ultima_eina": state}])
        assert "Girona - Estació d'autobusos" in text and state["arguments"]["mode"] == "sortides"
        _, links, route_state = await answer(client, None, {}, "Com arribar de Girona a Ripoll amb transport públic?", [])
        assert links == [PLANNER] and route_state["camp_itinerari"] == "origen"
        _, _, route_state = await answer(client, None, {}, "10013978", [{"ultima_eina": route_state}])
        assert route_state["camp_itinerari"] == "desti" and "10013892" in route_state["opcions_parada"]
        _, _, route_state = await answer(
            client, None, {}, "Com arribar de Girona a Estació de Sants demà a les 08:00 amb transport públic?", [],
        )
        assert route_state["arguments"]["dia"] == trip_options["dia"] and route_state["arguments"]["hora"] == "08:00"
        text, links, route_state = await answer(client, None, {}, "10013978", [{"ultima_eina": route_state}])
        assert "→" in text and links[0].startswith(PLANNER + "itinerary/") and "info=" in links[0]
        text, links, state = await answer(
            client, None, {}, "Ruta a peu de l’Estació de Sants a Plaça Catalunya Barcelona", [],
        )
        assert state.get("arguments", {}).get("mobilitat") == "a_peu" and "A peu" in text, (text, state)
        text, links, state = await answer(client, None, {}, "Enllaç de Mou-te per arribar a l’Estació de Sants?", [])
        assert state["arguments"]["mode"] == "enllac_desti" and "mini-moute.html" in links[1]
        for question, identifier, access in (
            ("Com reportar una incidència a una parada a Mou-te?", "moute-notificar-incidencia", "no_verificat"),
            ("Com sincronitzar els favorits de Mou-te?", "moute-favorits-sincronitzar", "compte"),
            ("Com contactar amb Mou-te?", "moute-contacte", "segons_el_canal"),
        ):
            reply = await client.call_tool("consultar_serveis_digitals", {"operacio": identifier})
            assert not reply.isError, reply.content
            [operation] = reply.structuredContent["operacions"]
            assert operation["acces"] == access and operation["execucio"] == "no_verificada"
            text, links, state = await answer(client, None, {}, question, [])
            assert state["arguments"]["operacio"] == identifier and operation["url"] in links, (text, state)
        print("Live journey results, share-link replay, passenger reports and official handoffs passed")


if __name__ == "__main__":
    asyncio.run(main())
