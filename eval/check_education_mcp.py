"""Verify centre and initial offer data, plus the official admissions calendar paths."""
import asyncio
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gencat.education import calendar


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def query(**args):
            response = await client.call_tool("consultar_educacio", args)
            assert not response.isError, response.content
            return response.structuredContent

        school = await query(centre="08045689")
        [record] = school["files"]
        assert record["denominaci_completa"] == "Institut Voltrera" and "ESO" in record["ensenyaments_autoritzats"]
        town = await query(municipi="Abrera", nivell="eso")
        assert [r["codi_centre"] for r in town["files"]] == ["08045689"]
        places = await query(mode="places_obligatoris", municipi="Abrera", nivell="eso", curs="2026/2027", limit=50)
        assert places["tipus_places"] == "oferta_inicial" and places["vacants_actuals"] == "no_verificades"
        assert next(r for r in places["files"] if r["nivell"] == "1")["places_ofertades_a_la"] == "145"
        post = await query(mode="places_postobligatoris", municipi="Manresa", q="Assistència al producte gràfic imprès", limit=10)
        assert any(r["codi_centre"] == "08042196" and r["torn"] == "Matí" for r in post["files"])
        stages = (await query(mode="calendari"))["ensenyaments"]
        eso = await query(mode="calendari", nivell="eso")
        assert eso["curs_publicat"] == "2026/2027"
        assert any("Del 6 al 18 de març de 2026" in r["termini"] for r in eso["files"])
        assert {r["operacio"] for r in eso["accions"]} == {"sollicitud", "seguiment"}
        apply = await query(mode="calendari", nivell="eso", fase="sollicitud")
        assert "amb_identificacio_digital" in apply["detall_accio"]["metodes_publicats"]
        assert "via_alternativa_publicada" in apply["detall_accio"]["metodes_publicats"]
        assert apply["detall_accio"]["execucio"] == "no_verificada"
        future = await query(mode="calendari", nivell="eso", curs="2098/2099")
        assert future["estat"] == "curs_no_publicat" and not future["files"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        details = list(pool.map(lambda stage: calendar(stage["id"], None), stages))
    assert all(r["estat"] in {"calendari_publicat", "calendari_en_text"} and r["files"] for r in details)
    assert all(a["execucio"] == "no_verificada" for r in details for a in r.get("accions", []))
    report = {"comprovada": datetime.now(timezone.utc).isoformat(), "calendars": details}
    path = ROOT / "eval/results/education.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(len(details), "published study calendars, directory and both initial offer sources verified")


if __name__ == "__main__":
    asyncio.run(main())
