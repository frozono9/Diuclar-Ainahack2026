"""Audit census joins and test actual paginated sports queries through stdio MCP."""
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gencat.discovery import _municipalities
from gencat.mcp_chat import answer
from gencat.sports import BASE, FACILITIES, SPACES, rows
from gencat.sports_register import EMPLOYER_FORM
from gencat.sports_tribunal import ARCHIVE


def inventory(source, fields, order):
    records = []
    while True:
        _, page = rows(source, **{"$select": fields, "$order": order, "$limit": 5000, "$offset": len(records)})
        records.extend(page)
        if len(page) < 5000:
            return records


async def main():
    venues = inventory(FACILITIES, "ref_ins,ine,instal_laci,url_ceec", "ref_ins")
    spaces = inventory(SPACES, "ref_ins,ine,activitat_principal", "ref_espai,:id")
    by_id = {(r["ine"], r["ref_ins"]): r for r in venues}
    missing = {r["ref_ins"] for r in spaces if (r["ine"], r["ref_ins"]) not in by_id}
    assert not missing and len(by_id) == len(venues)
    expected = {r["ref_ins"] for r in spaces if r["ine"] == "080018" and r.get("activitat_principal") == "Futbol sala"}
    seen = set()
    params = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"], cwd=ROOT, env=dict(os.environ))
    async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
        await client.initialize()
        async def call(q, offset=0):
            result = await client.call_tool("consultar_esport", {"q": q, "inici": offset, "limit": 2})
            assert not result.isError, result.content
            return result.structuredContent

        offset = 0
        while offset is not None:
            page = await call("On puc jugar a futbol sala a Abrera?", offset)
            for venue in page["installacions"]:
                identifier = venue["ref_ins"]
                assert identifier not in seen and venue["url_ceec"] == by_id["080018", identifier]["url_ceec"]
                seen.add(identifier)
            offset = page["seguent"]
        assert seen == expected and seen
        assert (await call("Abrera o Barcelona, futbol sala"))["estat"] == "cal_municipi"
        assert (await call("Quin esport a Abrera?"))["estat"] == "cal_activitat"
        assert (await call("Futbol sala a Abrera", 10000))["estat"] == "sense_resultats"
        assert (await call("Equipaments esportius a Abrera"))["installacions"]
        assert (await call("Pádel en Abrera"))["activitat"] == "Tennis de pala (pàdel)"
        civic_source = BASE + "8gmd-gz7i.json"
        _, counts = rows(civic_source, **{"$select": "codi_municipi,count(*) as n", "$group": "codi_municipi", "$limit": 2000})
        official_codes = {str(int(code)) for values in _municipalities().values() for _, code in values}
        assert {r["codi_municipi"] for r in counts if r.get("codi_municipi")} == official_codes
        by_code = {r["codi_municipi"]: int(r["n"]) for r in counts if r.get("codi_municipi")}
        civic_count = 0
        offset = 0
        while offset is not None:
            result = await client.call_tool("consultar_equipaments", {"municipi": "Abrera", "inici": offset, "limit": 50})
            assert not result.isError
            page = result.structuredContent
            civic_count += len(page["files"])
            offset = page["seguent"]
        assert civic_count == by_code["80018"]
        library = await client.call_tool("consultar_equipaments", {"municipi": "Abrera", "cerca": "Biblioteques"})
        assert "JOSEP ROCA I BROS" in library.structuredContent["files"][0]["nom"]
        recycling = await client.call_tool("consultar_equipaments", {"municipi": "Sitges", "cerca": "Deixalleries"})
        assert "Horari" in recycling.structuredContent["files"][0]["propietats"]

        async def registry(mode, **filters):
            result = await client.call_tool("consultar_registres_esportius", {"mode": mode, **filters})
            assert not result.isError, result.content
            return result.structuredContent

        clubs = await registry("entitats", q="FC Barcelona", limit=1)
        club = clubs["resultats"][0]
        assert club["nom_entitat"] == "FUTBOL CLUB BARCELONA" and club["n_m_registre"] == "02590"
        assert clubs["seguent"] == 1
        exact = await registry("entitats", registre="2590", municipi="Barcelona", modalitat="Futbol sala")
        assert exact["resultats"] == [club]
        assert (await registry("entitats", registre="2590", codi_postal="00000"))["total"] == 0
        titles = await registry("titulacions", professio="entrenador", codi="f)")
        assert titles["resultats"] and all(r["codi"] == "f)" and r["professi"].startswith("Entrenador")
                                          for r in titles["resultats"])
        stats = await registry("estadistiques_ropec", professio="monitor", comarca="Baix Llobregat")
        _, expected_stats = rows(BASE + "qybi-qijg.json", **{"$select": "count(*) as n",
                                  "$where": "professio='Monitors esportius' and comarca='Baix Llobregat' and data_baixa_reg is null"})
        assert stats["inscripcions"] == int(expected_stats[0]["n"]) > 0
        assert set(stats["resultats"][0]) == {"professio", "inscripcions"}
        assert (await registry("verificacio_ropec"))["url_consulta"] == EMPLOYER_FORM
        about, _, state = await answer(client, None, {}, "Què és el ROPEC?", [])
        assert "Monitors esportius" in about and state["arguments"]["mode"] == "informacio_ropec"
        assert (await registry("cens_medi_natural"))["estat"] == "consulta_publica_no_verificada"
        text, links, state = await answer(client, None, {}, "Quin és el número de registre del FC Barcelona?", [])
        assert "02590" in text and "FUTBOL CLUB BARCELONA" in text and links
        text, _, _ = await answer(client, None, {}, "més resultats", [{"ultima_eina": state}])
        assert text and "02590" not in text
        for question, operation in [
                ("Com puc modificar dades del ROPEC?", "esport-ropec-modificacio"),
                ("Vull un certificat del registre d’entitats esportives", "esport-ree-certificats"),
                ("Vull fer la baixa del cens d’organitzadors", "esport-cens-baixa"),
                ("Vull adscriure una secció esportiva", "esport-ree-seccio-alta"),
                ("Vull un certificat d’adscripció d’una secció esportiva", "esport-ree-seccio-certificats"),
                ("Com puc presentar un recurs al Tribunal Català de l'Esport?", "esport-tribunal-recurs")]:
            match = await client.call_tool("cercar_gencat", {"q": question, "web": False})
            assert match.structuredContent["fonts"][0]["operacio_digital"] == operation
            handoff = await client.call_tool("consultar_serveis_digitals", {"operacio": operation})
            item = handoff.structuredContent["operacions"][0]
            assert item["acces"] == "identificacio_digital" and item["execucio"] == "no_verificada"

        async def tribunal(**filters):
            outcome = await client.call_tool("consultar_tribunal_esport", filters)
            assert not outcome.isError, outcome.content
            return outcome.structuredContent

        years = await tribunal(mode="anys")
        assert years["estat"] == "anys_publicats" and {2017, 2025} <= set(years["anys_publicats"])
        assert all(row["url"] == f"{ARCHIVE}{row['any']}/" for row in years["anys"])
        case = await tribunal(expedient="4133 – 02/25")
        assert case["total"] == 1 and case["anys_consultats"] == [2025]
        assert case["resultats"][0]["referencia_tribunal"] == "4133"
        assert case["resultats"][0]["expedient"] == "02/25"
        assert case["resultats"][0]["url"].endswith("res_03_numexp_02_25.pdf")
        filtered = await tribunal(any=2025, esport="futbol", materia="competitiva", limit=1)
        assert filtered["total"] > 1 and filtered["pagines_font"] >= 5 and filtered["seguent"] == 1
        following = await tribunal(any=2025, esport="futbol", materia="competitiva", inici=1, limit=1)
        assert filtered["resultats"][0]["url"] != following["resultats"][0]["url"]
        historical = await tribunal(expedient="88/17", materia="disciplinaria")
        assert historical["total"] == 1 and historical["resultats"][0]["referencia_tribunal"] == "3636"
        assert (await tribunal(any=2001))["estat"] == "any_no_publicat"
        assert (await tribunal(any=2025, expedient="9999/25"))["estat"] == "sense_resultats"
        dash_case = await tribunal(expedient="4074, 07-24")
        assert dash_case["total"] == 1 and dash_case["resultats"][0]["referencia_tribunal"] == "4074"
        text, _, state = await answer(client, None, {}, "Resolucions del TCE sobre alineació indeguda", [])
        assert "Tria un any" in text
        text, links, _ = await answer(client, None, {}, "2025", [{"ultima_eina": state}])
        assert "10/25" in text and any(link.endswith(".pdf") for link in links)
        review = await client.call_tool("cercar_gencat", {"q": "Com puc recórrer una resolució del TCE?", "web": False})
        assert review.structuredContent["fonts"][0]["operacio_digital"] == "esport-tribunal-revisio-judicial"
    report = {"civic_municipalities": len(official_codes), "civic_listings": sum(int(r["n"]) for r in counts),
              "listings_without_municipal_code": sum(int(r["n"]) for r in counts if not r.get("codi_municipi")),
              "abrera_civic_listings_returned": civic_count, "checked": datetime.now(timezone.utc).isoformat(), "facilities": len(venues), "spaces": len(spaces),
              "municipalities": len({v["ine"] for v in venues}), "unmatched_facilities": sorted(missing),
              "activities": len({s["activitat_principal"] for s in spaces if s.get("activitat_principal")}),
              "spaces_without_activity": sum(not s.get("activitat_principal") for s in spaces),
              "abrera_futsal_facility_ids": sorted(seen)}
    path = ROOT / "eval/results/sports-census.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(report)


if __name__ == "__main__":
    asyncio.run(main())
