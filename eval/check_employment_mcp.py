"""Compare MCP employment results to the official call pages and public datasets."""
import asyncio
import json
import os
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gencat.discovery import read_page, _download
from gencat.employment import DATASETS, within_window


def examine(url):
    try:
        result = read_page(url)
        return {"estat": result["estat"], "url": result["url"], "titol": result.get("titol")}
    except (httpx.HTTPError, ValueError) as exc:
        return {"estat": "no_verificat", "error": str(exc)}


async def main():
    snapshot = json.loads((ROOT / "data/employment-calls.json").read_text())["convocatories"]
    calls = {r["url"]: r for items in snapshot.values() for r in items if "codi" in r}
    sections = {s["url"] for r in calls.values() for s in r["seccions"]}
    params = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"], cwd=ROOT, env=dict(os.environ))
    counts = {}
    async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
        await client.initialize()
        async def tool(name, args):
            r = await client.call_tool(name, args)
            assert not r.isError, (name, args, r.content)
            return r.structuredContent

        for lang, items in snapshot.items():
            all_urls = set()
            offset = 0
            while offset is not None:
                listing = await tool("consultar_ocupacio_publica", {"llengua": lang, "inici": offset, "limit": 7})
                all_urls.update(r["url"] for r in listing["convocatories"])
                offset = listing["seguent"]
            assert {r["url"] for r in items} <= all_urls
            for r in items:
                detail = await tool("llegir_pagina", {"url": r["url"]})
                assert detail["convocatoria"]["codi"] == r["codi"] and detail["seccions"] == r["seccions"]
                assert detail["convocatoria"].get("estat_publicat") == r.get("estat_publicat")
        for mode, identifier in DATASETS.items():
            data = await tool("consultar_ocupacio_publica", {"mode": mode, "limit": 2})
            assert data["files"] and data["font"].endswith(identifier + ".json")
            _, _, body = _download(data["font"], params={"$select": "count(*) as total"})
            counts[mode] = int(json.loads(body)[0]["total"])
        pools = await tool("consultar_ocupacio_publica", {"mode": "borses", "limit": 50})
        assert len(pools["borses"]) == pools["total"] and pools["borses"]
        teaching = await tool("consultar_ocupacio_publica", {"q": "EDF/4211/2026", "fase": "inscripció"})
        assert any("oposicions-personal-docent" in link["url"]
                   for link in teaching["convocatories"][0]["detall_fase"]["enllacos"])
        closed = await tool("consultar_ocupacio_publica", {"q": "870"})
        assert len(closed["convocatories"]) == 1 and within_window(closed["convocatories"][0]) is False
        duplicate = await tool("consultar_ocupacio_publica", {"q": "LISP/400/26"})
        assert len({r["url"] for r in duplicate["convocatories"]}) == 2
        current = await tool("consultar_ocupacio_publica", {"vigents": True, "limit": 50})
        assert all(within_window(r) for r in current["convocatories"])
        offers = await tool("consultar_ocupacio_publica", {"mode": "temporal", "vigents": True})
        assert all(r["data_inici_publicacio"][:10] <= offers["publicades_el"] <= r["data_fi_publicacio"][:10]
                   for r in offers["files"])
        exams = await tool("consultar_ocupacio_publica", {"mode": "examens", "q": "858", "limit": 1})
        doc = await tool("llegir_pagina", {"url": exams["files"][0]["prova"]["url"], "pagina_pdf": 1})
        assert doc["estat"] == "text_public" and doc["text_pagina"]
    with ThreadPoolExecutor(max_workers=5) as pool:
        phase_reads = dict(zip(sorted(sections), pool.map(examine, sorted(sections)), strict=True))
    report = {"checked": datetime.now(timezone.utc).isoformat(), "page_editions": len(calls), "job_pools": pools["total"],
              "pages_by_language": {k: len(v) for k, v in snapshot.items()}, "datasets": counts,
              "sections": phase_reads, "section_status_counts": dict(Counter(r["estat"] for r in phase_reads.values())),
              "published_open": [r["url"] for r in current["convocatories"]]}
    (ROOT / "eval/results").mkdir(exist_ok=True)
    (ROOT / "eval/results/employment.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print({k: v for k, v in report.items() if k != "sections"})


if __name__ == "__main__":
    asyncio.run(main())
