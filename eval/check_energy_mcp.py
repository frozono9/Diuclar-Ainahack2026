"""Verify ICAEN datasets and citizen-facing questions through stdio MCP."""
import asyncio
import os
from datetime import datetime
from pathlib import Path
import sys
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.energy import CERT_VIEWER, CHARGING, CHARGING_FEED, _live_charging
from gencat.mcp_chat import answer


async def main():
    now = datetime.fromisoformat("2026-11-26T02:30:00Z")
    def feature(id, time, kind="dynamic"):
        return {"properties": {"id": id, "data": time, "tipus": kind, "estatccs": "0", "potenciaccs": "50"}}

    examples = [feature("old", "2023-12-18T11:37:13Z"), feature("static", "2026-11-26T02:28:00Z", "static"),
                feature("recent", "2026-11-26T02:29:00Z"), feature("future", "2026-11-26T02:31:00Z")]
    with patch("gencat.energy._charging_features", return_value=examples):
        checked = _live_charging({}, now, None, None, None, None, None, True, 0, 10)
    assert [row["id"] for row in checked["resultats"]] == ["recent"]
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(mode, **args):
            response = await client.call_tool("consultar_energia", {"mode": mode, **args})
            assert not response.isError, response.content
            return response.structuredContent

        cert = await call("certificats", codi="983KYQ8SW", municipi="Sant Pol de Mar", any=2021, qualificacio="A")
        assert cert["resultats"][0]["num_cas"] == "983KYQ8SW" and cert["cercador_etiquetes"] == CERT_VIEWER
        assert cert["resultats"][0]["qualificacio_d_emissions"] == "A"
        assert "porta" not in cert["resultats"][0] and "referencia_cadastral" not in cert["resultats"][0]
        charging = await call("recarrega", municipi="Barcelona", connector="ccs", potencia_minima_kw=50, limit=2)
        assert charging["disponibilitat"] == "no_inclosa_al_dataset" and charging["visor"] == CHARGING
        assert charging["resultats"] and all(row["municipi"] == "Barcelona" and float(row["kw"]) >= 50
                                            and "ccs" in row["tipus_connexi"].lower() for row in charging["resultats"])
        page_two = await call("recarrega", municipi="Barcelona", connector="ccs", potencia_minima_kw=50,
                              limit=2, inici=charging["seguent"])
        assert set(row["id"] for row in page_two["resultats"]).isdisjoint(row["id"] for row in charging["resultats"])
        live = await call("recarrega_directe", municipi="Barcelona", limit=8)
        assert live["font_dades"] == CHARGING_FEED and live["resultats"]
        assert all(row["municipi_font"] == "Barcelona" for row in live["resultats"])
        free = await call("recarrega_directe", municipi="Barcelona", nomes_lliures=True, connector="CCS")
        for free_station in free["resultats"]:
            assert 0 <= free_station["antiguitat_min"] <= free["llindar_min"]
            assert all(plug["connector"] == "CCS" and plug["estat"] == "lliure" for plug in free_station["connectors"])
            exact = await call("recarrega_directe", codi=free_station["id"])
            assert exact["resultats"][0]["id"] == free_station["id"]
        power = await call("electricitat", municipi="Barcelona", any=2024)
        assert len(power["resultats"]) >= 6 and all(row["any"] == "2024" for row in power["resultats"])
        gas = await call("gas", municipi="Barcelona", any=2024)
        assert any(row["sector"] == "CT RO" and "consum_kwh_pcs" not in row and
                   "secret estadístic" in row["observacions"] for row in gas["resultats"])
        auto = await call("autoconsum", municipi="Barcelona", any=2025, q="fotovoltaica")
        assert auto["resultats"] and all(row["tecnologia"] == "FOTOVOLTAICA" and row["data_d_inscripci"].startswith("2025")
                                        for row in auto["resultats"])
        assert (await call("gas", municipi="xyzzqplv"))["estat"] == "cal_municipi"
        for args in ({"mode": "gas", "connector": "ccs"}, {"mode": "recarrega", "any": 2024},
                     {"mode": "certificats", "q": "private@example.com"}):
            assert (await client.call_tool("consultar_energia", args)).isError
        for question, mode, expected in [
            ("Certificat energètic 983KYQ8SW", "certificats", "Sant Pol de Mar"),
            ("Punts de recàrrega a Barcelona amb CCS de 50 kW", "recarrega", "kW"),
            ("Punts de recàrrega disponibles ara a Barcelona", "recarrega_directe", "lliure"),
            ("Consum de gas natural a Barcelona el 2024", "gas", "kWh PCS"),
            ("Autoconsum a Barcelona el 2025", "autoconsum", "FOTOVOLTAICA"),
        ]:
            text, urls, state = await answer(client, None, {}, question, [])
            assert state["arguments"]["mode"] == mode and expected in text and urls, (state, text)
        for question, operation in [
            ("Com esmenar el registre d’un certificat energètic?", "energia-certificat-esmena"),
            ("Com sol·licitar el registre d’un certificat energètic?", "energia-certificat-registre"),
        ]:
            response = await client.call_tool("cercar_gencat", {"q": question, "web": False})
            assert response.structuredContent["fonts"][0]["operacio_digital"] == operation
    print("Five ICAEN datasets, chat queries, live connector status and certificate submission routes verified.")


if __name__ == "__main__":
    asyncio.run(main())
