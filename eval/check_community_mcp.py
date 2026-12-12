"""Compare civic and community MCP results with the official public dataset."""
import asyncio
import json
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.community import API, MAP
from gencat.discovery import _download
from gencat.mcp_chat import answer


async def main():
    server = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(server) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(name="consultar_accio_comunitaria", **args):
            result = await client.call_tool(name, args)
            assert not result.isError, result.content
            value = result.structuredContent
            print(name, args.get("mode"), value["estat"], value.get("total", ""))
            return value

        _, _, payload = _download(API, params={"$select": "servei,count(*) as total", "$group": "servei"})
        truth = {row["servei"]: int(row["total"]) for row in json.loads(payload)}
        types = await call(mode="tipus", limit=50)
        assert {row["servei"]: row["total"] for row in types["resultats"]} == truth
        assert types["dades_actualitzades"]
        programs = await call(mode="programes", limit=50)
        assert {"Programa Òmnia", "Joves", "Jugar i descobrir", "Impuls Comunitari"} <= {
            row["programa"] for row in programs["resultats"]
        }

        bcn = await call(mode="recursos", municipi="Barcelona", programa="Programa Omnia", limit=3)
        assert bcn["resultats"] and all(row["codi_municipal"] == "080193" for row in bcn["resultats"])
        assert all(row["url_horari"] and not row["horari_font"] and row["latitud"] for row in bcn["resultats"])
        bcn2 = await call(mode="recursos", municipi="Barcelona", programa="Programa Òmnia", limit=3, inici=bcn["seguent"])
        assert {row["nom"] for row in bcn["resultats"]}.isdisjoint(row["nom"] for row in bcn2["resultats"])
        centres = await call(mode="recursos", comarca="Vallès Occidental", servei="Casal Cívic")
        assert centres["resultats"] and all(row["comarca"] == "Vallès Occidental"
                                          and row["servei"] == "Casal Cívic i Comunitari" for row in centres["resultats"])
        volunteers = await call(mode="recursos", municipi="Sabadell", servei="Punt de voluntariat")
        assert volunteers["resultats"] and all(row["servei"] == "Punt de voluntariat" for row in volunteers["resultats"])
        for mode in ("ludoteques", "casals_gent_gran"):
            civic = await call(mode=mode, limit=2)
            assert civic["abast"] == "directori_parcial" and civic["resultats"]
            assert all(len(row["codi_postal"]) == 5 and row["adreca"] for row in civic["resultats"])

        sheet = await call(mode="cobertura", limit=50)
        audit = await call("consultar_cartografia", mode="auditoria", servei="EQUIPAMENTS", limit=50)
        unavailable = {row["capa"] for row in audit["resultats"] if row["estat"] == "capa_no_disponible"}
        coverage = {row["capa"]: row for row in sheet["resultats"]}
        assert unavailable <= coverage.keys()
        assert sheet["auditoria_wfs"] == audit["comprovada"]
        assert all(row["alternativa"]["arguments"] == coverage[row["capa"]]["arguments"]
                   for row in audit["resultats"] if row["capa"] in unavailable)
        assert coverage["PG_DIAG_PART_EV"]["abast"] == "sense_equivalent_verificat"
        for record in coverage.values():
            if args := record["arguments"]:
                candidate = await call(**args, limit=1)
                assert candidate["resultats"], record

        offices = await call("consultar_cartografia", mode="elements", servei="EQUIPAMENTS",
                             capa="EQUIPAMENTS_OASF", limit=1)
        if offices["estat"] == "capa_no_disponible":
            replacement = offices["alternativa"]
            assert replacement["arguments"] == coverage["EQUIPAMENTS_OASF"]["arguments"]
            alternative_rows = await call(**replacement["arguments"], municipi="Vic")
            assert alternative_rows["resultats"] and any(row["adreca"] for row in alternative_rows["resultats"])

        bad = await client.call_tool("consultar_accio_comunitaria", {"q": "private@example.com"})
        assert bad.isError
        text, refs, state = await answer(client, None, {}, "On hi ha un Punt Òmnia a Barcelona?", [])
        assert state["eina"] == "consultar_accio_comunitaria" and "Barcelona" in text and MAP in refs
        text, _, state = await answer(client, None, {}, "Punt de voluntariat a Sabadell", [])
        assert state["eina"] == "consultar_accio_comunitaria" and "Sabadell" in text
        text, _, state = await answer(client, None, {}, "Tipus de recursos d’acció comunitària", [])
        assert state["arguments"]["mode"] == "tipus" and "recursos" in text
        text, _, state = await answer(client, None, {}, "Oficines d’Afers Socials i Famílies a Vic", [])
        assert state["eina"] == "consultar_accio_comunitaria" and "Vic" in text
        print("Official counts, civic directories, WFS alternative queries and chat passed")


if __name__ == "__main__":
    asyncio.run(main())
