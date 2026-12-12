"""Check public health directories and handoffs via the real MCP server."""
import asyncio
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.health import APPOINTMENT, ASSIGNMENT, CUAP, PHARMACY
from gencat.mcp_chat import answer


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(name="consultar_centres_salut", **args):
            response = await client.call_tool(name, args)
            assert not response.isError, response.content
            return response.structuredContent

        cap, urgent, dental, pharmacy = await asyncio.gather(
            call(municipi="Abrera", tipus="cap"),
            call(municipi="Piera", tipus="atencio_continuada"),
            call(mode="dentals", municipi="Roses"),
            call(mode="establiments", municipi="Abrera", tipus="farmacia", limit=1),
        )
        assert any(row["nom"] == "CAP Abrera" and row.get("telefon1") for row in cap["files"])
        assert any("atenció continuada" in row["categoria"] for row in urgent["files"])
        assert dental["files"] and all(row["municipi_nom"] == "ROSES" for row in dental["files"])
        [first] = pharmacy["files"]
        assert first["tipus_establiment_nom"] == "Farmàcia" and first["municipi_nom"] == "ABRERA"
        second = await call(mode="establiments", municipi="Abrera", tipus="farmacia", inici=pharmacy["seguent"], limit=1)
        assert second["files"][0]["establiment_codi"] != first["establiment_codi"]
        assert all(result["horari_i_disponibilitat"] == "no_verificats"
                   for result in (cap, urgent, dental, pharmacy))
        for mode, status, url in (
            ("cap_assignat", "cerca_adreca_al_portal", ASSIGNMENT),
            ("cita", "cal_identificador", APPOINTMENT),
            ("cuap", "directori_cuap_no_verificat", CUAP),
            ("guardia", "torns_no_verificats", PHARMACY),
        ):
            handoff = await call(mode=mode)
            assert handoff["estat"] == status and handoff["url"] == url and not handoff["files"]

        for question, snippet, expected_mode in (
            ("On és el CAP d’Abrera?", "CAP Abrera", "centres"),
            ("Quin telèfon té el CAP Manso?", "Manso", "centres"),
            ("Quin CAP em correspon a domicili?", "Introdueix l’adreça", "cap_assignat"),
            ("Farmàcia de guàrdia a Roses", "tria la província", "guardia"),
            ("On hi ha un CUAP a Barcelona?", "llistat de CUAP", "cuap"),
            ("Com demano cita al CAP?", "CIP", "cita"),
        ):
            response, links, state = await answer(client, None, {}, question, [])
            assert snippet in response and links, (question, response)
            assert state["arguments"].get("mode") == expected_mode, (question, state)

        for args in ({"mode": "cap_assignat", "q": "Carrer Major 121"},
                     {"mode": "dentals", "tipus": "farmacia"}, {"q": "user@example.org"}):
            response = await client.call_tool("consultar_centres_salut", args)
            assert response.isError, (args, response.content)
    print("Verified three directory sources, pagination, four handoffs and six chat queries.")


if __name__ == "__main__":
    asyncio.run(main())
