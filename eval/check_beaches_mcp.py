"""Check live and archived beach data, the annual ACA report and chat routing over MCP."""
import asyncio
import os
from datetime import date, datetime
from pathlib import Path
import sys
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.beaches import ACA, ARCHIVE_API, INTERIOR_API, PLATGESCAT, _json, _live
from gencat.discovery import MADRID
from gencat.mcp_chat import answer


def check_stale_rows():
    reports = [
        {"CodiPlatja": "080193-p0", "Data": "2026-09-14T08:30:00Z", "Bandera": "verda"},
        {"CodiPlatja": "080193-p2", "Data": "2026-09-15T08:30:00Z", "Bandera": "verda"},
        {"CodiPlatja": "080193-p2", "Data": "2026-09-15T09:30:00Z", "Bandera": "vermella"},
    ]
    with patch("gencat.beaches._json", return_value=reports):
        current = _live(date(2026, 9, 15))
    assert set(current) == {"080193-p2"}
    assert current["080193-p2"][1]["bandera_font"] == "vermella"


async def main():
    check_stale_rows()
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(**args):
            response = await client.call_tool("consultar_platges", args)
            assert not response.isError, response.content
            return response.structuredContent

        page = await call(mode="serveis", municipi="Barcelona", limit=2)
        second = await call(mode="serveis", municipi="Barcelona", limit=2, inici=page["seguent"])
        assert {x["codi_platja"] for x in page["resultats"]}.isdisjoint(x["codi_platja"] for x in second["resultats"])
        profile = (await call(mode="serveis", q="080193-p0"))["resultats"][0]
        raw = next(row for row in _json(INTERIOR_API + "platges") if row["CodiPlatja"] == profile["codi_platja"])
        assert profile["nom"] == raw["Platja"] and profile["serveis_font"]["DutxesAdaptades"] == raw["DutxesAdaptades"]
        assert profile["horaris_socorrisme_font"] == raw["Horaris"] and profile["horaris_socorrisme"]

        current_feed = _json(INTERIOR_API + "estats/today")
        now = await call(q="Barceloneta")
        assert now["tipus_dada"] == "observacions_avui" and now["dia"] == datetime.now(MADRID).date().isoformat()
        today = now["resultats"][0]
        if not current_feed:
            assert now["estat_feed"] == "sense_observacions_avui"
            assert today["estat_bandera"] == "sense_observacio_avui" and "bandera_font" not in today
        history = await call(q="Barceloneta", dia="2026-09-15")
        assert history["tipus_dada"] == "observacions_arxiu"
        row = history["resultats"][0]
        raw = _json(ARCHIVE_API, {"$where": "estat_data like '15/09/2026T%'", "codiplatja": "080193-p0"})[0]
        assert row["bandera_font"] == raw["estat_bandera"] and row["observada_utc"].startswith("2026-09-15")
        assert (await call(q="xyzzy-coast-unknown"))["estat"] == "sense_registres_publicats"

        annual = await call(mode="qualitat_anual", q="Platja de la Barceloneta")
        assert annual["font"] == ACA and annual["url_consulta"].endswith(".pdf")
        assert annual["resultats"][0]["tipus_zona"] == "costanera"
        if annual["any"] == 2026:
            assert annual["resultats"][0]["qualitat_font"] == "Excel·lent" and annual["resultats"][0]["pagina_pdf"] == 17
            assert (await call(mode="qualitat_anual", limit=1))["total"] == 269
            forum = await call(mode="qualitat_anual", municipi="Sant Adrià de Besòs", q="Fòrum")
            assert forum["resultats"][0]["nom"] == "del Fòrum"
        inland = await call(mode="qualitat_anual", municipi="Banyoles")
        assert inland["resultats"] and all(row["tipus_zona"] == "interior" for row in inland["resultats"])
        handoff = await call(mode="qualitat_actual", municipi="Barcelona")
        assert handoff["lectura_mostres"] == "no_verificada" and handoff["url_consulta"] == PLATGESCAT

        for args in ({"dia": "9999-12-31"}, {"mode": "serveis", "dia": "2026-09-15"},
                     {"q": "private@example.com"}):
            assert (await client.call_tool("consultar_platges", args)).isError

        for query, mode, phrase in [
            ("Bandera a la platja de la Barceloneta el 2026-09-15?", "estat", "Observacions de l’arxiu"),
            ("Hi ha socorristes a la platja de la Barceloneta?", "serveis", "Horari publicat"),
            ("Qualitat de les aigües de bany a Banyoles", "qualitat_anual", "Classificació anual"),
            ("Qualitat de l’aigua de bany avui a la platja de la Barceloneta?", "qualitat_actual", "PlatgesCat"),
        ]:
            text, urls, state = await answer(client, None, {}, query, [])
            assert state["arguments"]["mode"] == mode and phrase in text and urls, (state, text)
    print("Beach directory, schedule, live feed, dated flags, annual report and PlatgesCat handoff verified.")
    print("Live beach feed:", now["estat_feed"])


if __name__ == "__main__":
    asyncio.run(main())
