"""Check cultural catalogues and source-backed visit details through stdio MCP."""
import asyncio
import json
import os
from pathlib import Path
import sys
from datetime import datetime, timezone

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gencat.culture import DATA, DATASETS, TYPES, museum_index
from gencat.sports import rows


async def main():
    expected = {entry["url"] for entry in museum_index()}
    counts = {}
    for mode, dataset in DATASETS.items():
        _, totals = rows(DATA + dataset + ".json", **{"$select": "count(*) as n"})
        counts[mode] = int(totals[0]["n"])
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(name="consultar_cultura", **args):
            response = await client.call_tool(name, args)
            assert not response.isError, response.content
            return response.structuredContent

        visited = set()
        offset = 0
        while offset is not None:
            page = await call(mode="visitmuseum", inici=offset, limit=50)
            assert page["total"] == len(expected)
            for row in page["files"]:
                assert row["url"] not in visited
                visited.add(row["url"])
            offset = page["seguent"]
        assert visited == expected
        for category, label in TYPES.items():
            result = await call(tipus=category, limit=1)
            assert result["files"][0]["tipus"] == label
        museum = await call(mode="visitmuseum", q="Museu de Granollers", detall=True)
        [entry] = museum["files"]
        assert entry["municipi_publicat"] == "Granollers"
        visit = entry["visita"]
        assert "17.30 a 20.30 h" in visit["horaris"] and "gratuïta" in visit["tarifes"]
        assert visit["disponibilitat_i_reserva"] == "no_verificades"
        local = await call(mode="arxius", municipi="Granollers")
        assert local["files"] and all(r["municipi"] == "Granollers" for r in local["files"])
        assert any(r.get("acc_s") for r in local["files"])
        library = await call(mode="patrimoni_bibliografic", municipi="Moià")
        assert library["files"] and all(r["municipi"] == "Moià" for r in library["files"])
        ambiguity = await call(tipus="biblioteques", municipi="Granollers o Girona")
        assert len(ambiguity["opcions"]) == 2 and ambiguity["estat"] == "cal_municipi"
        agenda = await call(mode="agenda", municipi="Barcelona", q="Berto Romero", des_de="2026-11-26")
        assert any(r["denominaci"] == "Berto Romero" and r["espai"] == "Teatre Coliseum" for r in agenda["files"])
        assert agenda["assistencia"] == "disponibilitat_no_verificada"
        route = await call("cercar_gencat", q="Quin horari té el Museu de Granollers?", web=False)
        assert "consultar_cultura" in route["fonts"][0]["extracte"]
    report = {"comprovada": datetime.now(timezone.utc).isoformat(), "visitmuseum": len(visited), "recomptes": counts,
              "categories": list(TYPES.values()), "fitxa_verificada": visit["font"]}
    path = ROOT / "eval/results/culture.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(report)


if __name__ == "__main__":
    asyncio.run(main())
