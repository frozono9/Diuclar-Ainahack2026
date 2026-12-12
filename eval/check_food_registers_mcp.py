"""Validate the public food registers and their transaction handoffs through stdio MCP."""
import asyncio
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gencat.mcp_chat import answer


async def main():
    args = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"], cwd=ROOT, env=dict(os.environ))
    async with stdio_client(args) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(name="consultar_registres_alimentaris", **fields):
            reply = await client.call_tool(name, fields)
            assert not reply.isError, reply.content
            return reply.structuredContent

        first = await call(q="Casa Tarradellas")
        assert first["total"] > 10 and first["data_font"] and first["pagina_seguent"] == 2
        second = await call(q="Casa Tarradellas", pagina=2)
        assert first["total"] == second["total"] and second["resultats"]
        assert {r["codi_rsipac"] for r in first["resultats"]}.isdisjoint(r["codi_rsipac"] for r in second["resultats"])
        assert all("TARRADELLAS" in row["rao_social"] for row in first["resultats"])
        ordered = await call(q="Casa Tarradellas", ordenar_per="municipi")
        assert [r["municipi"] for r in ordered["resultats"]] == sorted(r["municipi"] for r in ordered["resultats"])
        assert (await call(q="ZZZXYYY377"))["estat"] == "sense_resultats"
        local = await call(municipi="Sant Hilari Sacalm", clau="27")
        assert local["resultats"] and all(r["municipi"] == "SANT HILARI SACALM" and r["clau"]["codi"] == "27"
                                          for r in local["resultats"])
        assert (await call(municipi="example not a municipality"))["estat"] == "filtre_no_trobat"
        keys = await call(mode="opcions_rsipac")
        assert any(row["codi"] == "27" and "Aigües envasades" in row["nom"] for row in keys["resultats"])
        activities = await call(mode="opcions_rsipac", clau="27")
        assert activities["camp"] == "activitat" and activities["resultats"]
        bottled = await call(municipi="Sant Hilari Sacalm", clau="27", activitat="Envasament d'aigua mineral natural")
        assert 0 < bottled["total"] < local["total"]
        assert all(any(r["codi"] == "0202" for r in item["activitats"]) for item in bottled["resultats"])
        detail = await call(mode="detall_rsipac", rsipac="40.16856/CAT")
        row = detail["resultats"][0]
        assert row["rgseaa"] == "40081997GI" and row["data_actualitzacio"] and row["activitats"]
        state = await call(mode="detall_rsipac", rgseaa="40.081997/GI")
        assert state["resultats"][0]["codi_rsipac"] == "4016856CAT"
        industry = await call(mode="riaac", riaac="250041190", comarca="Garrigues")
        assert industry["establiments"] == 1 and industry["total"] == 2
        assert {r["ccae"] for r in industry["resultats"]} == {"10.841.01", "82.920.03"}
        assert all(r["ccae_activ_pral"] == "10.841.01" for r in industry["resultats"])
        text, links, last = await answer(client, None, {}, "Cerca al RSIPAC de Casa Tarradellas", [])
        assert "CASA TARRADELLAS" in text and links and last["pagina_seguent"] == 2
        text, links, last = await answer(client, None, {}, "més resultats", [{"ultima_eina": last}])
        assert "CASA TARRADELLAS" in text and last["arguments"]["pagina"] == 2
        text, links, _ = await answer(client, None, {}, "RSIPAC 40.16856/CAT", [])
        assert "AGUAS DANONE" in text and "40081997GI" in text and links
        for question, operation in [("Com puc modificar les dades del RSIPAC?", "rsipac-modificacio"),
                                    ("Com puc donar de baixa el RIAAC?", "riaac-baixa")]:
            discover = await call("cercar_gencat", q=question, web=False)
            assert discover["fonts"][0]["operacio_digital"] == operation, discover
            entry = (await call("consultar_serveis_digitals", operacio=operation))["operacions"][0]
            assert entry["acces"] == "identificacio_digital" and entry["execucio"] == "no_verificada"
        print("Verified RSIPAC pagination, location and activities, both sanitary identifiers, RIAAC activity rows and signed handoffs.")


if __name__ == "__main__":
    asyncio.run(main())
