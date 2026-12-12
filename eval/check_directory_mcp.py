"""Round-trip every directory entry through stdio MCP and check a live onward link."""
import asyncio
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


async def main():
    snapshot = json.loads((ROOT / "data/service-directories.json").read_text())
    params = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                  cwd=ROOT, env=dict(os.environ))
    async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def browse(**args):
            items = []
            while True:
                result = await client.call_tool("explorar_directori", args)
                assert not result.isError, result.content
                page = result.structuredContent
                items.extend(page["elements"])
                if page["seguent"] is None:
                    assert len(items) == page["total"]
                    return items
                args["inici"] = page["seguent"]

        directories = await browse()
        assert [p["font"] for p in directories] == [p["source"] for p in snapshot["directories"]]
        alternatives = json.loads((ROOT / "data/directory-alternatives.json").read_text())
        checked = set()
        count = 0
        for p in snapshot["directories"]:
            if "error" in p:
                unavailable = await client.call_tool("explorar_directori", {"font": p["source"]})
                assert unavailable.isError
                continue
            entries = await browse(font=p["source"])
            assert {e["url"]: e["titol"] for e in entries} == p["links"]
            for entry in entries:
                if entry["url"] in alternatives:
                    assert entry["alternatives"] == alternatives[entry["url"]]
                    checked.add(entry["url"])
            count += len(entries)
        assert checked == set(alternatives)
        old_calendar = next(url for url in checked if "/calendarilaboral/" in url)
        calendar = await client.call_tool("llegir_pagina", {"url": old_calendar})
        assert not calendar.isError and calendar.structuredContent["estat"] in {"text_public", "font_amb_alternatives"}
        for candidates in alternatives.values():
            for item in candidates:
                result = await client.call_tool("llegir_pagina", {"url": item["url"]})
                assert not result.isError and result.structuredContent["titol"] == item["titol"], item
        print(len(checked), "directory links with verified alternatives, including split procedure destinations")
        for town, status in [("Abella de la Conca", "fitxa_municipal"), ("Abrera", "web_ajuntament"),
                             ("zzqqnomdesconegut", "municipi_no_trobat")]:
            selected = await client.call_tool("consultar_tramit_municipal", {"id": "11090", "municipi": town})
            assert not selected.isError, selected.content
            assert selected.structuredContent["estat"] == status, selected.structuredContent
        print("Municipal selector returned a procedure link, a council handoff and an unknown-town result")
        pdf = ("https://esport.gencat.cat/web/.content/home/secretaria_general_de_lesport/"
               "Consell_Catala_Esport/normativa/acord_gov_23_protocol_proteccio_violencia.pdf")
        last_page = await client.call_tool("llegir_pagina", {"url": pdf, "pagina_pdf": 68})
        assert not last_page.isError, last_page.content
        page = last_page.structuredContent
        assert page["estat"] == "text_public" and page["total_pagines"] == 68 and page["text_pagina"]
        outside = await client.call_tool("llegir_pagina", {"url": pdf, "pagina_pdf": 69})
        assert outside.structuredContent["estat"] == "pagina_inexistent"
        print("Verified the last page and the page boundary of a 68-page official PDF")
        guide = json.loads((ROOT / "data/appointment-services.json").read_text())
        for entry in guide["serveis"]:
            prefix = "Quiero cita para " if entry["llengua"] == "es" else "Vull cita per "
            action = await client.call_tool("cercar_gencat", {"q": prefix + entry["titol"], "web": False})
            assert not action.isError and any(f["url"] == entry["url"] for f in action.structuredContent["fonts"])
        for entry in guide["cites_atc"]:
            prefix = "Quiero cita ATC para " if entry["llengua"] == "es" else "Vull cita ATC per "
            result = await client.call_tool("cercar_gencat", {"q": prefix + entry["titol"], "web": False})
            assert not result.isError and any(f["url"] == entry["url"] for f in result.structuredContent["fonts"]), entry
            if len(result.structuredContent["fonts"]) == 1:
                assert result.structuredContent["accions_cita"] == entry["accions"]
        medical = await client.call_tool("llegir_pagina", {"url": "https://citasalut.gencat.cat/PPM/Access/Login"})
        assert medical.structuredContent["estat"] == "cal_identificador", medical
        print(len(guide["cites_atc"]), "ATC guide entries checked, health identifier boundary verified")
        change = await client.call_tool("cercar_gencat", {"q": "Com puc canviar la meva cita a l’OAC?", "web": False})
        assert change.structuredContent["fonts"][0]["url"].endswith("#/consulta")
        soc = next(e["url"] for e in guide["serveis"] if e["titol"] == "Demana cita al SOC")
        workflow = await client.call_tool("llegir_pagina", {"url": soc})
        steps = workflow.structuredContent["passos_publicats"]
        assert len(steps) == 6 and "Validació" in steps[2] and "Data i hora" in steps[3]
        print(len(guide["serveis"]), "appointment entries, OAC change link and SOC validation step verified")
        news = await client.call_tool("consultar_butlletins", {"limit": 3})
        assert not news.isError, news.content
        total = news.structuredContent["total"]
        all_news = await client.call_tool("consultar_butlletins", {"limit": 100})
        assert len({n["id"] for n in all_news.structuredContent["butlletins"]}) == total
        second = await client.call_tool("consultar_butlletins", {"inici": 3, "limit": 3})
        assert second.structuredContent["butlletins"] == all_news.structuredContent["butlletins"][3:6]
        named = await client.call_tool("consultar_butlletins", {"q": "INCAVI"})
        assert named.structuredContent["butlletins"][0]["titol"] == "INCAVI al dia"
        assert named.structuredContent["formulari_subscripcio"].startswith("https://butlletins.gencat.cat/")
        empty = await client.call_tool("consultar_butlletins", {"q": "zzzqqxxyy"})
        assert empty.structuredContent["total"] == 0
        print(total, "newsletter choices verified through MCP, including pagination, INCAVI and no match")
        translations = await client.call_tool("consultar_optimot", {"q": "escoba", "mode": "castella_catala"})
        assert not translations.isError, translations.content
        translation = translations.structuredContent
        assert translation["seguent"] == 2 and any("escombra" in r["extracte"].lower()
                                                    for r in translation["resultats"])
        next_results = await client.call_tool("consultar_optimot", {"q": "escoba", "mode": "castella_catala", "pagina": 2})
        assert next_results.structuredContent["resultats"] != translation["resultats"]
        no_hits = await client.call_tool("consultar_optimot", {"q": "zzzqqxxyy"})
        assert no_hits.structuredContent["total"] == 0 and not no_hits.structuredContent["resultats"]
        print("Optimot translation, pagination and empty-result handling verified")
        form_sources = await client.call_tool("explorar_directori", {"amb_formulari": True, "limit": 1})
        assert not form_sources.isError, form_sources.content
        selected = form_sources.structuredContent["elements"][0]["font"]
        forms = await client.call_tool("explorar_directori", {"font": selected, "amb_formulari": True})
        assert all(f["controls_formulari"] for f in forms.structuredContent["elements"])
        recovered = json.loads((ROOT / "data/procedure-channel-links.json").read_text())
        gap_count = 0
        for identifier, expected in recovered["procedures"].items():
            detail = await client.call_tool("ver_tramit", {"id": identifier})
            assert not detail.isError, detail.content
            assert detail.structuredContent["canals_revisats"] == expected
            gap_count += len(expected)
        tsi = await client.call_tool("ver_tramit", {"id": "8144", "modalitat": 1})
        assert any(urlsplit(link["url"]).hostname == "salut.gencat.cat"
                   for step in tsi.structuredContent["canals_revisats"] for link in step.get("enllacos", []))
        print(gap_count, "missing-channel audit outcomes returned by MCP, including the first TSI application")
        verification = await client.call_tool("llegir_pagina", {
            "url": "https://web.gencat.cat/ca/seu-electronica/relacio-digital/verificacio-de-documents",
            "q": "Verificació de documents",
        })
        assert not verification.isError, verification.content
        assert urlsplit(verification.structuredContent["enllacos"][0]["url"]).hostname == "csv.gencat.cat"
        form = await client.call_tool("llegir_pagina", {"url": verification.structuredContent["enllacos"][0]["url"]})
        assert not form.isError, form.content
        controls = form.structuredContent["controls_formulari"]
        assert any(c["tipus"] == "text" and c.get("longitud_maxima") == "32" and
                   "CSV" in c["etiqueta"] for c in controls)
        assert any(c["tipus"] == "submit" and c["etiqueta"] == "Verifica" for c in controls)
        data = await client.call_tool("cercar_dades_obertes", {"q": "biblioteques", "limit": 1})
        assert not data.isError, data.content
        catalog = data.structuredContent
        assert catalog["elements"][0]["api"].startswith("https://analisi.transparenciacatalunya.cat/resource/")
        assert catalog["seguent"] == 1
        page2 = await client.call_tool("cercar_dades_obertes", {"q": "biblioteques", "limit": 1, "inici": 1})
        assert page2.structuredContent["elements"][0]["id"] != catalog["elements"][0]["id"]
        rows = await client.call_tool("consultar_dades_obertes", {
            "dataset": "v366-9743", "camps": ["nom", "municipi"], "filtres": {"municipi": "Moià"},
        })
        assert not rows.isError, rows.content
        values = rows.structuredContent["files"]
        assert values and all(set(r) == {"nom", "municipi"} and r["municipi"] == "Moià" for r in values)
        route = await client.call_tool("cercar_gencat", {"q": "Quan passa l’OAC mòbil per Artés?", "web": False})
        assert not route.isError and "re9t-u2qe" in route.structuredContent["fonts"][0]["extracte"]
        offices = await client.call_tool("cercar_dades_obertes", {"q": "oficines atenció ciutadana"})
        assert not offices.isError, offices.content
        calendar = next(d for d in offices.structuredContent["elements"] if d["id"] == "re9t-u2qe")
        first = await client.call_tool("consultar_dades_obertes", {
            "dataset": calendar["id"], "limit": 1, "ordenar_per": "data",
            "camps": ["municipi", "data", "hora_inici_atencio"],
        })
        example = first.structuredContent["files"][0]
        day = example["data"][:10]
        slots = await client.call_tool("consultar_dades_obertes", {
            "dataset": calendar["id"], "camp_data": "data", "data_des_de": day, "data_fins": day,
            "camps": ["municipi", "data", "hora_inici_atencio"], "filtres": {"municipi": example["municipi"]},
        })
        assert not slots.isError, slots.content
        visits = slots.structuredContent["files"]
        assert example in visits and all(v["data"][:10] == day and v["municipi"] == example["municipi"] for v in visits)
        office_map = await client.call_tool("llegir_pagina", {
            "url": "https://web.gencat.cat/ca/ciutadania/atenem/cercador-oficines",
        })
        assert any(urlsplit(f["url"]).hostname == "sig.gencat.cat"
                   for f in office_map.structuredContent["serveis_incrustats"])
        print("Mobile office calendar lookup, office locator map and document verification form fields verified")
        pivot = await client.call_tool("cercar_dades_obertes", {"q": "DOGC", "limit": 10})
        assert not pivot.isError, pivot.content
        dataset = next(d for d in pivot.structuredContent["elements"] if d["id"] == "n6hn-rmy7")
        args = {"dataset": dataset["id"], "q": "biblioteques", "limit": 2,
                "camps": ["t_tol_de_la_norma", "format_html", "data_de_publicaci_del_diari"],
                "ordenar_per": "data_de_publicaci_del_diari", "descendent": True}
        norms = await client.call_tool("consultar_dades_obertes", args)
        assert not norms.isError, norms.content
        publications = norms.structuredContent["files"]
        assert len(publications) == 2
        assert publications[0]["data_de_publicaci_del_diari"] >= publications[1]["data_de_publicaci_del_diari"]
        document = await client.call_tool("llegir_pagina", {
            "url": publications[0]["format_html"]["url"], "q": "biblioteques",
        })
        assert not document.isError, document.content
        detail = document.structuredContent
        assert detail["estat"] == "text_public" and "biblioteques" in " ".join(detail["extractes"]).lower()
        print("DOGC dataset discovery, sorted full-text search and official document passage verified")
        print(len(values), "library rows in Moià, field selection and filter verified")
        print(catalog["total"], "library datasets, verified consecutive pages")
        print(len(directories), "directories,", count, "entries, CSV service onward link verified")


if __name__ == "__main__":
    asyncio.run(main())
