"""Verify housing offices, protected-housing notices, deadlines and municipal zones."""
import asyncio
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.discovery import _download
from gencat.housing import AGENCY, BARCELONA, PROCEEDINGS, SIGNUP, ZONES
from gencat.mcp_chat import answer


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()

        async def call(name="consultar_habitatge", **args):
            response = await client.call_tool(name, args)
            assert not response.isError, response.content
            return response.structuredContent

        office, borough, territorial, advice, zones, opened = await asyncio.gather(
            call(municipi="Moià"),
            call(tipus_oficina="borses", municipi="Barcelona"),
            call(tipus_oficina="territorials"),
            call(tipus_oficina="ofideute", municipi="Barcelona"),
            call(mode="zones_tensades", limit=100),
            call(mode="adjudicacions"),
        )
        [branch] = office["files"]
        assert branch["nom"] == "Consorci del Moianès" and branch["codi_postal"] == "08180"
        assert branch["telefon"] and office["font"] == AGENCY
        assert borough["total"] >= 1 and all(x["municipi"] == "Barcelona" for x in borough["files"])
        assert territorial["total"] >= 1 and any(x.get("horari") for x in territorial["files"])
        assert advice["total"] >= 1 and any(x["adreca"] for x in advice["files"])
        assert zones["total"] == 271 and zones["font"] == ZONES
        unique = {row["municipi"] for row in zones["files"]}
        offset = zones["seguent"]
        while offset is not None:
            page = await call(mode="zones_tensades", inici=offset, limit=100)
            unique |= {row["municipi"] for row in page["files"]}
            offset = page["seguent"]
        assert len(unique) == zones["total"]
        extra = await call(mode="zones_tensades", municipi="l’Hospitalet de Llobregat")
        assert extra["files"][0]["resolucio"] == "TER/800/2024" and extra["aplicacio_al_contracte"] == "no_verificada"
        no_match = await call(mode="zones_tensades", municipi="Abella de la Conca")
        assert no_match["estat"] == "municipi_no_figura_al_llistat"
        assert opened["total"] >= 1 and opened["font"] == PROCEEDINGS

        case = await call(mode="adjudicacions", municipi="Sant Boi de Llobregat", incloure_tancats=True)
        item = next(row for row in case["files"] if "BALDIRI NET" in row["titol"])
        assert item["limit_inscripcio"] == "2025-10-13" and item["limit_inscripcio_superat"]
        assert item["bases"] and case["disponibilitat"] == "no_verificada"
        notice = await call(mode="anunci", id_anunci="11003")
        assert notice["data_publicacio"] == "2026-11-18" and "66 habitatges" in notice["titol"]
        _, _, body = await asyncio.to_thread(_download, notice["files"][0]["url"], max_bytes=5_000_000)
        assert body.startswith(b"%PDF")
        news, older = await asyncio.gather(call(mode="anuncis"), call(mode="anuncis", pagina=2))
        assert news["pagina_seguent"] == 2
        assert set(r["id"] for r in news["files"]).isdisjoint(r["id"] for r in older["files"])
        for municipality, status, target in (
            ("Barcelona", "registre_barcelona", BARCELONA),
            ("Mataró", "registre_local_publicat", AGENCY),
            ("Moià", "registre_generalitat", SIGNUP),
        ):
            portal = await call(mode="registre", municipi=municipality)
            assert portal["estat"] == status and target in portal["destinacions"]
            assert portal["execucio"] == "no_verificada"

        response, links, state = await answer(client, None, {}, "Oficina local d’habitatge de Moià", [])
        assert "Consorci del Moianès" in response and AGENCY in links and state["eina"] == "consultar_habitatge"
        response, links, state = await answer(client, None, {}, "Barcelona és zona tensada?", [])
        assert "TER/800/2024" in response and ZONES in links and state["arguments"]["mode"] == "zones_tensades"
        response, links, state = await answer(client, None, {}, "Com m’inscric al registre HPO a Barcelona?", [])
        assert "Consorci" in response and BARCELONA in links
        for question, operation in (
            ("Com puc renovar la inscripció al registre HPO?", "habitatge-hpo-renovacio"),
            ("Vull consultar l’estat de la fiança", "habitatge-fianca-consulta"),
            ("On és el cercador de cèdules?", "habitatge-cedula-consulta"),
        ):
            route = await call("cercar_gencat", q=question, web=False)
            assert route["fonts"][0]["operacio_digital"] == operation
        private = await client.call_tool("consultar_habitatge", {"municipi": "user@example.com"})
        assert private.isError
    print(f'Verified {zones["total"]} listed municipalities, {opened["total"]} HPO municipality links, offices, notices and application routes.')


if __name__ == "__main__":
    asyncio.run(main())
