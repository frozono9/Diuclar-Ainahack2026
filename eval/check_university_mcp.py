"""Verify university marks, per-round documents and calendar routes through MCP."""
import asyncio
import os
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gencat.university import _documents, _transcribe


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (read, write), ClientSession(read, write) as session:
        await session.initialize()

        async def call(**args):
            response = await session.call_tool("consultar_universitats", args)
            assert not response.isError, response.content
            return response.structuredContent

        first = await call(codi="1456", universitat="UPC", municipi="Barcelona", any=2026)
        [degree] = first["files"]
        assert degree["nota_de_tall"] == "10.008" and degree["nombre_de_places"] == "360"
        second = await call(mode="assignacions", codi="31059", convocatoria="juny", assignacio=2, any=2026)
        [degree_pdf] = second["files"]
        assert degree_pdf["notes"]["pau_cfgs"] == "9.820" and degree_pdf["pagina"] == 5
        sept = await call(mode="assignacions", codi="71003", convocatoria="setembre", assignacio=1, any=2026)
        assert sept["files"][0]["notes"] == {"pau_cfgs_juny_o_anterior": "6.318", "majors_25": "5.000", "titulats": "5.000"}
        assert (await call(mode="assignacions", any=2026, assignacio=1))["estat"] == "cal_convocatoria"
        old = await call(mode="assignacions", any=2025, convocatoria="juny")
        assert any(item.get("tipus") == "comparatiu" for item in old["documents"])
        calendar = await call(mode="calendari", any=2026)
        assert [r["convocatoria"] for r in calendar["files"]] == ["juny", "setembre"]
        assert "Del 2 al 26 de juny" in calendar["files"][0]["fases"][0]["termini"]
        future = await call(mode="calendari", any=2099)
        assert future["estat"] == "calendari_no_publicat"
        access = await call(mode="acces")
        assert access["portal"] == "https://accesuniversitat.gencat.cat/" and access["access_personal"] == "execucio_no_verificada"

    documents = [d for d in _documents() if d["any"] == 2026 and d.get("assignacio")]
    with ThreadPoolExecutor(max_workers=4) as pool:
        parsed = list(pool.map(lambda d: _transcribe(d["url"], d["convocatoria"], 0), documents))
    counts = [len(entries) for entries, _ in parsed]
    skipped = sum(rejected for _, rejected in parsed)
    assert Counter(d["convocatoria"] for d in documents) == {"juny": 7, "setembre": 3, "master": 4}
    assert all(n >= 70 for n in counts)
    print(len(counts), "round PDFs parsed. Parsed rows by document:", counts, "unstructured rows:", skipped)
    print("Verified UPC marks and places, September missing cell alignment, 2025 comparisons, and calendar routing.")


if __name__ == "__main__":
    asyncio.run(main())
