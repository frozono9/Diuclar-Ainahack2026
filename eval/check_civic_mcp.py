"""Check the PGEC activity interface and digital handoffs over live stdio MCP."""
import asyncio
import json
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.civic import API, FORM, HOME, PORTAL, SPACE_FORM
from gencat.discovery import _download
from gencat.mcp_chat import answer


def public_only(value):
    if isinstance(value, dict):
        assert not set(value).intersection({"nif", "password", "administrador", "administradorDefaultNomComplet",
                                            "rols", "permisos", "participant"})
        for item in value.values():
            public_only(item)
    elif isinstance(value, list):
        for item in value:
            public_only(item)


async def main():
    server = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(server) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(**args):
            reply = await client.call_tool("consultar_activitats_civiques", args)
            assert not reply.isError, reply.content
            data = reply.structuredContent
            assert data["font"] == HOME, data
            assert data.get("url_consulta", HOME) == HOME, data
            public_only(data)
            print(args.get("mode", "activitats"), data["estat"], data.get("total", ""))
            return data

        sample = await call(q="Ioga", municipi="Barcelona", limit=3)
        following = await call(q="Ioga", municipi="Barcelona", limit=3, pagina=sample["pagina_seguent"])
        assert {x["codi"] for x in sample["resultats"]}.isdisjoint(x["codi"] for x in following["resultats"])
        _, _, raw = _download(API + "activitatsDestacades", params={
            "search": "paginaInici:::|true|,estat:::|APROVAT|,nomActivitat:|Ioga|,municipiId:::|8019|",
            "size": 3, "sort": "codi,asc",
        })
        payload = json.loads(raw)
        assert sample["total"] == payload["totalElements"]
        assert [x["codi"] for x in sample["resultats"]] == [x["codi"] for x in payload["content"]]
        assert all(row["equipament"]["municipi"] == "Barcelona" and row["tematiques"] for row in sample["resultats"])

        themes = await call(mode="tematiques", q="Salut")
        assert themes["resultats"] and all("Salut" in row["nom"] for row in themes["resultats"])
        centres = await call(mode="equipaments", municipi="Barcelona", q="Sants")
        [sants] = centres["resultats"]
        assert sants["adreca"] and sants["telefon"]
        dates = await call(q="Ioga", equipament=sants["id"], tematica=themes["resultats"][0]["id"],
                           des_de="2026-11-26", fins_a="2026-12-01")
        assert dates["resultats"] and all(x["equipament"]["id"] == sants["id"] for x in dates["resultats"])

        activity = await call(mode="activitat", codi="CE614/2026/12911")
        [detail] = activity["resultats"]
        assert detail["hora_inici"] == "09:15" and detail["inscripcio"]["estat"] == "presencial"
        assert detail["entitats_organitzadores"] and detail["inscripcio"]["url"] is None
        assert (await call(mode="activitat", codi="FA999/2199/99999"))["estat"] == "activitat_no_publicada"
        assert (await call(municipi="Sant Feliu"))["estat"] == "cal_municipi"

        current = await call(inscripcio_oberta=True, limit=4)
        assert all(row["inscripcio"]["estat"] == "oberta_segons_calendari" and row["inscripcio"]["url"].startswith(FORM)
                   for row in current["resultats"])
        if current["resultats"]:
            opening = current["resultats"][0]["inscripcio"]["url"]
            _, mime, raw = _download(opening)
            assert "text/html" in mime and b'<app-root' in raw
        for args in ({"q": "private@example.com"}, {"q": "ioga|"},
                     {"des_de": "2026-12-01", "fins_a": "2026-11-01"}, {"mode": "activitat", "codi": "incert"}):
            bad = await client.call_tool("consultar_activitats_civiques", args)
            assert bad.isError

        text, links, state = await answer(client, None, {}, "Tallers de ioga als casals cívics a Barcelona?", [])
        assert state["eina"] == "consultar_activitats_civiques" and "Ioga" in text and HOME in links
        text, links, state = await answer(client, None, {}, "Fitxa PGEC CE614/2026/12911", [])
        assert state["arguments"]["mode"] == "activitat" and "presencial" in text
        _, _, state = await answer(client, None, {}, "Activitats cíviques amb inscripció oberta al PGEC", [])
        assert state["arguments"]["inscripcio_oberta"]
        for question, identifier, link in (
            ("Demanar cessió d’un espai en un casal cívic", "pgec-cessio-espai", SPACE_FORM),
            ("Com inscriure’m a un casal cívic?", "pgec-preinscripcio", HOME),
            ("Recuperar la contrasenya del PGEC", "pgec-recupera", PORTAL + "recupera"),
            ("Accedir al compte PGEC", "pgec-acces", PORTAL + "accedeix"),
        ):
            _, _, raw = _download(link)
            assert b"<app-root" in raw
            reply = await client.call_tool("consultar_serveis_digitals", {"operacio": identifier})
            [operation] = reply.structuredContent["operacions"]
            assert operation["url"] == link and operation["execucio"] == "no_verificada"
            text, links, state = await answer(client, None, {}, question, [])
            assert state["arguments"]["operacio"] == identifier and link in links, (text, state)
        print("Public activities, date filters, enrollment links, data allowlist and digital handoffs passed")


if __name__ == "__main__":
    asyncio.run(main())
