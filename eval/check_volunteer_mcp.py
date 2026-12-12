"""Verify public volunteering lookups and account handoffs through live stdio MCP."""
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

from gencat.discovery import _download
from gencat.mcp_chat import answer
from gencat.volunteering import AGENDA, CENS_HOME, CIVIL, CONNECT, COURSE_RECORDS, EVENTS, SEARCH, SCHOOLS


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(name="consultar_voluntariat", **args):
            reply = await client.call_tool(name, args)
            assert not reply.isError, reply.content
            print(name, args.get("mode", ""), reply.structuredContent.get("estat", ""),
                  reply.structuredContent.get("total_font", ""), flush=True)
            return reply.structuredContent

        first = await call(limit=2)
        assert first["font"] == SEARCH and len(first["resultats"]) == 2
        assert first["mostra_parcial"] == (first["mostra_disponible"] < first["total_font"])
        following = await call(inici=first["seguent"], limit=2)
        assert {row["id"] for row in first["resultats"]}.isdisjoint(row["id"] for row in following["resultats"])
        if first["mostra_parcial"]:
            outside = await call(inici=first["mostra_disponible"])
            assert outside["estat"] == "fora_mostra_publicada" and outside["mostra_parcial"] and outside["seguent"] is None

        proposed = await call(municipi="Barcelona", ambit="Gent gran", limit=3)
        assert proposed["municipi"] == "Barcelona" and proposed["ambit"] == "Gent gran"
        assert proposed["resultats"] and all("Gent gran" in row["ambit"] for row in proposed["resultats"])
        keyword = await call(q="català")
        assert keyword["resultats"] and keyword["total_font"] < first["total_font"]
        detail = await call(mode="fitxa", id=1798182)
        [proposal] = detail["resultats"]
        assert proposal["termini_font"] and proposal["inici_font"]
        assert proposal["inscripcio"]["acces"] == "compte" and proposal["inscripcio"]["execucio"] == "no_verificada"
        assert proposal["inscripcio"]["url"] == CONNECT + "login"
        assert (await call(mode="fitxa", id=999999999999))["estat"] == "fitxa_no_publicada"

        groups = await call(mode="entitats", municipi="Barcelona", ambit="Gent gran")
        assert groups["resultats"] and all("Gent gran" in row["ambit"] for row in groups["resultats"])
        [entity] = (await call(mode="fitxa", id=269919))["resultats"]
        assert entity["numero_cens"] == "1719" and "Barcelona" in entity["adreca"]
        assert {a["accio"] for a in entity["accions"]} == {"seguir", "enviar_missatge"}
        assert all(a["acces"] == "compte" and a["execucio"] == "no_verificada" for a in entity["accions"])
        campaigns = await call(mode="campanyes")
        assert campaigns["estat"] in {"sense_resultats", "resultats_publicats"}
        assert (await call(municipi="Municipi inexistent qzxz"))["estat"] == "cal_municipi"
        assert (await call(ambit="Ambit inexistent qzxz"))["estat"] == "cal_ambit"

        census = await call(mode="cens", q="Càritas", municipi="Barcelona", comarca="Barcelonès")
        assert census["font"] == CENS_HOME and census["total_font"] >= 1
        assert all(row["municipi"] == "BARCELONA" and row["telefon"] for row in census["resultats"])
        inferred = await call(mode="cens", q="Càritas", municipi="Barcelona")
        assert inferred["resultats"] == census["resultats"]
        assert (await call(mode="cens", municipi="Municipi inexistent qzxz"))["estat"] == "cal_municipi"
        front = await call(mode="cens", limit=4)
        back = await call(mode="cens", inici=front["seguent"], limit=6)
        assert front["total_font"] == back["total_font"] > 10 and back["seguent"] == 10
        assert len(back["resultats"]) == 6
        assert {row["nom"] for row in front["resultats"]}.isdisjoint(row["nom"] for row in back["resultats"])
        tail = await call(mode="cens", inici=front["total_font"] - 2, limit=8)
        assert len(tail["resultats"]) == 2 and tail["seguent"] is None
        counties = await call(mode="comarques_cens", limit=50)
        assert any(row["codi"] == "13" for row in counties["resultats"])
        assert (await call(mode="ambits_cens"))["resultats"]
        assert (await call(mode="ambits"))["resultats"]
        assert (await call(mode="cens", comarca="Barcelonès", ambit="Serveis socials"))["resultats"]

        civil = await call(mode="proteccio_civil")
        assert civil["font"] == CIVIL and civil["total_font"] >= 100
        [registered] = (await call(mode="proteccio_civil", q="10", municipi="Sant Just Desvern",
                                   comarca="Baix Llobregat"))["resultats"]
        assert registered["numero_registre"] == "10" and registered["municipi"] == "Sant Just Desvern"

        calendar = await call(mode="cursos", limit=50)
        source = json.loads(_download(EVENTS)[2])
        assert calendar["font"] == AGENDA and calendar["total_font"] == len(source)
        assert {row["url"] for row in calendar["resultats"]} == {item["link"] for item in source}
        if scheduled := next((row for row in calendar["resultats"] if row.get("inici_font")), None):
            day = datetime.strptime(scheduled["inici_font"], "%d/%m/%Y").date().isoformat()
            overlap = await call(mode="cursos", des_de=day, fins_a=day, limit=50)
            assert scheduled["url"] in {row["url"] for row in overlap["resultats"]}
        catalogue = await call(mode="cataleg_cursos", limit=6)
        official = json.loads(_download(COURSE_RECORDS, params={"per_page": 6, "_fields": "id",
                                                               "orderby": "id", "order": "asc"})[2])
        assert [x["id"] for x in catalogue["resultats"]] == [x["id"] for x in official]
        assert (await call(mode="cataleg_cursos", q="mentoria"))["resultats"]
        assert (await call(mode="escoles"))["total_font"] >= 1
        schools = await call(mode="escoles", q="Creu Roja")
        assert schools["font"] == SCHOOLS and any("CREU ROJA" in row["nom"] for row in schools["resultats"])

        for args in ({"q": "private@example.com"}, {"mode": "fitxa"}, {"mode": "propostes", "des_de": "2026-01-01"},
                     {"mode": "cursos", "des_de": "2026-12-01", "fins_a": "2026-11-01"}):
            assert (await client.call_tool("consultar_voluntariat", args)).isError
        text, links, state = await answer(client, None, {}, "Propostes de voluntariat amb gent gran a Barcelona?", [])
        assert state["eina"] == "consultar_voluntariat" and state["arguments"]["ambit"] == "Gent gran"
        assert text and any(url.startswith(CONNECT + "l/") for url in links)
        _, _, state = await answer(client, None, {}, "Cens de voluntariat «Càritas» a Barcelona", [])
        assert state["arguments"]["mode"] == "cens" and state["arguments"]["municipi"] == "Barcelona"
        _, _, state = await answer(client, None, {}, "Catàleg de cursos de voluntariat", [])
        assert state["arguments"]["mode"] == "cataleg_cursos"
        _, _, state = await answer(client, None, {}, "Cursos de voluntariat en línia", [])
        assert state["arguments"]["q"] == "En línia" and "municipi" not in state["arguments"]
        _, _, state = await answer(client, None, {}, "Associacions de voluntaris de Protecció Civil a Sant Just Desvern", [])
        assert state["arguments"]["mode"] == "proteccio_civil"
        for operation, question in (("compte", "Com puc iniciar sessió a Connecta’t?"),
                                    ("publicar", "Vull publicar una proposta de voluntariat"),
                                    ("retirar", "Com puc retirar una inscripció a una proposta de voluntariat?")):
            identifier = "connectat-" + operation
            discovered = await call("cercar_gencat", q=question, web=False)
            assert discovered["fonts"][0]["operacio_digital"] == identifier, discovered
            [handoff] = (await call("consultar_serveis_digitals", operacio=identifier))["operacions"]
            assert handoff["acces"] == "compte" and handoff["execucio"] == "no_verificada"
        for identifier, question in (
            ("vxl-aprenent", "Com puc inscriure’m com a aprenent al VxL?"),
            ("voluntariat-ambiental-publicar", "Com puc publicar una activitat de voluntariat ambiental?"),
            ("voluntariat-pc-constituir", "Com puc constituir una AVPC?"),
            ("voluntariat-salut-conveni", "Com preparo un conveni de voluntariat amb un centre de salut?"),
        ):
            discovered = await call("cercar_gencat", q=question, web=False)
            assert discovered["fonts"][0]["operacio_digital"] == identifier, discovered
            [handoff] = (await call("consultar_serveis_digitals", operacio=identifier))["operacions"]
            assert handoff["execucio"] == "no_verificada" and handoff["auditoria"]["guia"] == "enllac_confirmat"
    print("Live volunteering routes verified.")


if __name__ == "__main__":
    asyncio.run(main())
