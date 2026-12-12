"""Verify published emergency phases, plans and Pla Alfa layers through live stdio MCP."""
import asyncio
import json
import os
from datetime import datetime, timedelta
from pathlib import Path
import sys
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.civil_protection import ALFA, ALFA_MAP, DATA, DATASETS, _alfa
from gencat.discovery import MADRID, _download
from gencat.mcp_chat import answer


def check_stale_gate():
    now = datetime(2026, 11, 26, 12, tzinfo=MADRID)
    yesterday = (now - timedelta(days=1)).timestamp() * 1000
    with patch("gencat.civil_protection._json", return_value={"editingInfo": {"dataLastEditDate": yesterday}}) as api:
        result = _alfa({"mode": "alfa_municipi", "font": ALFA}, None, None, None, "avui", None, 0, 2, now)
    assert result["estat"] == "data_font_no_confirmada" and not result["resultats"]
    assert api.call_count == 1


async def main():
    check_stale_gate()
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(mode, **args):
            response = await client.call_tool("consultar_proteccio_civil", {"mode": mode, **args})
            assert not response.isError, response.content
            value = response.structuredContent
            print(mode, value["estat"], value.get("total"), flush=True)
            return value

        notices = await call("avisos", limit=50)
        direct = json.loads(_download(DATA + "resource/" + DATASETS["avisos"] + ".json")[2])
        assert {row["pla"] for row in notices["resultats"]} == {row["plaacronim"] for row in direct}
        for row in notices["resultats"]:
            matching = (await call("avisos", pla=row["pla"], fase="prealerta"
                                    if row["fase"] == "PREALERTA" else None))["resultats"]
            assert row in matching
            if row["fase"] == "PREALERTA":
                assert row["activat_font"] == "NO"
            if row["url"]:
                assert row["url"].startswith("https://")
        assert (await call("avisos", pla="PLAN-INEXISTENT"))["estat"] == "sense_registres_publicats"
        guides = await call("plans_especials", pla="PLASEQTA")
        [linked] = guides["resultats"]
        assert linked["url"].endswith("/plaseqcat/") and linked["nom"] == "PLASEQCAT i PLASEQTA"

        bcn = await call("plans_municipals", municipi="Barcelona", pla="INFOCAT")
        [plan] = bcn["resultats"]
        assert plan["ine5"] == "08019" and plan["pla_generalitat"] == "INFOCAT"
        assert plan["obligaci"] and plan["vig_ncia_pla"] and plan["criteris_afectaci"]
        first = await call("plans_municipals", pla="INUNCAT", limit=2)
        second = await call("plans_municipals", pla="INUNCAT", inici=first["seguent"], limit=2)
        assert {row["ine5"] for row in first["resultats"]}.isdisjoint(row["ine5"] for row in second["resultats"])
        register = await call("registre", municipi="Folgueroles", risc="Incendis Forestals")
        assert any("Folgueroles" in row["nom_del_pla"] for row in register["resultats"])
        risks = await call("riscos_municipals", municipi="Abrera", risc="inundacions")
        assert risks["abast"] == "inventari_de_riscos_municipals" and risks["resultats"][0]["ine5"] == "08001"
        history = await call("balanc_anual", any=2025, pla="INFOCAT")
        assert history["resultats"][0]["any"] == "2025" and history["resultats"][0]["pla"] == "INFOCAT"

        today = datetime.now(MADRID).date()
        municipal = await call("alfa_municipi", municipi="Barcelona")
        [level] = municipal["resultats"]
        assert municipal["dia_font"] == today.isoformat() and municipal["url_consulta"] == ALFA_MAP
        assert "alternatiu" in municipal["capa_font"] and level["codi_municipi"] == "080193"
        assert level["nivell"] in {0, 1, 2, 3, 4} and level["perill_publicat"]
        all_current = await call("alfa_municipi", limit=2)
        assert all_current["total"] >= 940 and all_current["seguent"] == 2
        tomorrow = await call("alfa_municipi", municipi="Barcelona", dia="dema")
        assert tomorrow["dia_font"] == (today + timedelta(days=1)).isoformat()
        if tomorrow["estat"] == "nivell_no_publicat":
            assert tomorrow["resultats"][0]["nivell"] is None
        county = await call("alfa_comarca", comarca="Barcelonès")
        assert county["resultats"][0]["comarca"] == "Barcelonès"
        assert (await call("alfa_tancaments"))["total"] >= 0

        for args in ({"mode": "avisos", "municipi": "Barcelona"}, {"mode": "alfa_municipi", "nivell": 5},
                     {"mode": "registre", "q": "private@example.com"}):
            assert (await client.call_tool("consultar_proteccio_civil", args)).isError
        text, links, state = await answer(client, None, {}, "Quin nivell del Pla Alfa hi ha a Barcelona avui?", [])
        assert state["arguments"]["mode"] == "alfa_municipi" and ALFA_MAP in links and "Barcelona" in text
        _, _, state = await answer(client, None, {}, "Balanç anual de l’INFOCAT el 2025", [])
        assert state["arguments"]["mode"] == "balanc_anual"
        text, links, state = await answer(client, None, {}, "Vull llegir el document del pla INFOCAT", [])
        assert state["arguments"]["mode"] == "plans_especials" and "INFOCAT" in text
        assert any(link.endswith("/infocat/") for link in links)
        for question, identifier in (
            ("Com homologar un DUPROCIM?", "civil-duprocim-homologar"),
            ("Com presentar un pla d’autoprotecció?", "civil-hermes-presentar"),
            ("Com comunicar una activitat amb risc d’incendi forestal?", "civil-incendis-comunicar"),
        ):
            answer_tool = await client.call_tool("cercar_gencat", {"q": question, "web": False})
            assert answer_tool.structuredContent["fonts"][0]["operacio_digital"] == identifier
    print("Live civil-protection and Pla Alfa routes verified.")


if __name__ == "__main__":
    asyncio.run(main())
