"""Verify public procurement search, notice and PDF access through stdio MCP."""
import asyncio
import os
import sys
from datetime import datetime
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(tool="consultar_contractacio", **args):
            response = await client.call_tool(tool, args)
            assert not response.isError, response.content
            return response.structuredContent

        open_notices = await call(en_termini=True, limit=3)
        assert open_notices["files"] and open_notices["seguent"]
        for notice in open_notices["files"]:
            assert notice["fase_publicacio"] == "Anunci de licitació"
            deadline = datetime.fromisoformat(notice["termini_presentacio_ofertes"])
            assert deadline > datetime.fromisoformat(open_notices["consultada"]).replace(tzinfo=None)
            assert notice["enllac_publicacio"].startswith("https://contractaciopublica.cat/")
        checked = await call(codi="1379-6028/2026", cpv="45431200", detall=True)
        [row] = checked["files"]
        assert row["estat_presentacio"] == "requereix_signatura_digital"
        detail = row["detall"]
        assert detail["estat"] == "publicat"
        assert datetime.fromisoformat(detail["termini"]).replace(tzinfo=None) == datetime.fromisoformat(
            row["termini_presentacio_ofertes"]
        )
        administrative = next(doc for doc in detail["documents"] if doc["tipus"] == "plecsDeClausulesAdministratives")
        page = await call("llegir_pagina", url=administrative["url"], pagina_pdf=1)
        assert page["estat"] == "text_public" and "CLÀUSULES ADMINISTRATIVES" in page["text_pagina"]
        for mode in ("execucio", "registre", "programacio"):
            assert (await call(mode=mode, limit=1))["files"]
        awards = await call(fase="Adjudicació", limit=2)
        assert len(awards["files"]) == 2 and all(r["fase_publicacio"] == "Adjudicació" for r in awards["files"])
        route = await call("cercar_gencat", q="Quins plecs té la licitació 1379-6028/2026?", web=False)
        assert "consultar_contractacio" in route["fonts"][0]["extracte"]
        print("Verified 3 live tender results, 3 other procurement datasets, and the contract notice and PDF.")
        print(row["codi_expedient"], detail["termini"], administrative["url"], page["total_pagines"])


if __name__ == "__main__":
    asyncio.run(main())
