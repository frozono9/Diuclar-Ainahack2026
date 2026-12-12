"""Check CIDO application links and RAISC records through stdio MCP."""
import asyncio
import os
import sys
from pathlib import Path

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(tool="consultar_ajuts", **args):
            result = await client.call_tool(tool, args)
            assert not result.isError, result.content
            return result.structuredContent

        current = await call(q="habitatge", obertes=True, detall=True, limit=3)
        assert current["files"] and all(row["estat"] == "Termini obert" for row in current["files"])
        municipal = await call(q="mediació", ens="Ajuntament de Castellar del Vallès", detall=True, limit=10)
        entry = next(row for row in municipal["files"] if row["fitxa"].endswith("/22282969"))
        detail = entry["detall"]
        assert detail["termini_publicat"] == "04/12/2026" and detail["destinataris"] == "Ciutadania"
        assert any(p["enllacos"] and p["diari"] for p in detail["publicacions"])
        async with httpx.AsyncClient(follow_redirects=True, timeout=12) as http:
            (await http.get(detail["tramit"])).raise_for_status()
        register = await call(mode="registre", codi="6800-26-009")
        [row] = register["files"]
        assert row["codi_bdns"] == "894515" and row["estat_termini"] == "cal_verificar_la_convocatoria"
        assert row["url_diari_oficial"].endswith("documentId=1040579")
        [aggregate] = (await call(mode="concessions", codi="AG-18-073"))["files"]
        assert int(aggregate["registres"]) > 0 and float(aggregate["import_publicat"]) > 0
        assert set(aggregate) == {"codi_raisc", "registres", "import_publicat"}
        route = await call("cercar_gencat", q="Quins ajuts d’habitatge estan oberts?", web=False)
        assert "consultar_ajuts" in route["fonts"][0]["extracte"]
        print(detail["tramit"], row["url_diari_oficial"], aggregate)
        print("Verified open search, a municipal application destination, exact call lookup and award aggregate.")


if __name__ == "__main__":
    asyncio.run(main())
