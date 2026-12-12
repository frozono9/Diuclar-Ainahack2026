"""Verify ARC household guidance, recycling centres, waste codes and public registers over MCP."""
import asyncio
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.mcp_chat import answer
from gencat.waste import CRC, POINTS, SOURCES


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(mode, **args):
            response = await client.call_tool("consultar_residus", {"mode": mode, **args})
            assert not response.isError, response.content
            data = response.structuredContent
            print(mode, data["estat"], data.get("total"), flush=True)
            return data

        oil = await call("on_va", q="oli", limit=1)
        next_oil = await call("on_va", q="oli", limit=1, inici=oil["seguent"])
        assert {oil["resultats"][0]["nom"], next_oil["resultats"][0]["nom"]} == {"Oli de cuina", "Oli de cotxe"}
        assert next_oil["resultats"][0]["fraccio_font"] == "Deixalleria / Punt verd"
        assert (await call("on_va", q="pilas", llengua="es"))["resultats"][0]["fraccio_font"] == "Pilas y Acumuladores"
        assert (await call("on_va", q="xxxyyyzzzxyzzy"))["total"] == 0

        all_points = await call("deixalleries", limit=1)
        assert all_points["total"] > 300 and all_points["font"] == POINTS
        points = await call("deixalleries", codi_postal="08035", q="piles")
        assert points["resultats"] and all(row["codi_postal"] == "08035" and row["municipi_font"] == "BARCELONA"
                                         and row["horari_font"] for row in points["resultats"])
        code = await call("cataleg", codi="20 01 21*")
        assert code["fitxer_oficial"] == CRC
        assert code["resultats"][0]["codi_ler"] == "200121" and code["resultats"][0]["classe_font"] == "P"
        extended = (await call("cataleg", codi="16-01-04-10"))["resultats"][0]
        assert extended["codi_ler"] == "160104-10"

        initial = await call("plantes_municipals", municipi="Barcelona", limit=12)
        following = await call("plantes_municipals", municipi="Barcelona", inici=initial["seguent"], limit=12)
        assert initial["total"] == following["total"] and initial["total"] > 12
        assert {row["codi"] for row in initial["resultats"]}.isdisjoint(row["codi"] for row in following["resultats"])
        assert all(row["municipi_font"] == "BARCELONA" for row in [*initial["resultats"], *following["resultats"]])
        mobile = await call("plantes_municipals", tipus_planta="DXMB", estat_planta="servei")
        assert mobile["resultats"] and all("MÒBIL" in row["nom"].upper() for row in mobile["resultats"])
        runes = await call("plantes_runes", comarca="Montsià")
        assert runes["resultats"] and any(row["codi"] == "1784" for row in runes["resultats"])
        facility = (await call("plantes_runes", codi="1784"))["resultats"][0]
        assert facility["estat_font"] == "En servei" and "AMPOSTA" in facility["adreca_font"]
        assert (await call("plantes_municipals", codi="1784"))["total"] == 0
        assert (await call("plantes_municipals", tipus_planta="ZZZZ"))["estat"] == "cal_tipus_planta"

        scenario = {"tipus_productor": "industrial", "tractament": "valoritzacio",
                    "quantitat": 1, "unitat": "tones", "transport": "individual"}
        guidance = await call("documents_trasllat", codi="200121", **scenario)
        doc = guidance["resultats"][0]
        assert guidance["tramitacio"] == "no_executada" and (doc["document_previ_font"], doc["document_trasllat_font"]) == ("NP", "FS")
        assert doc["criteris"]["quantitat"] == "1" and doc["classe_sdr"] == "ES"
        units = await call("documents_trasllat", codi="150110", **scenario)
        assert units["estat"] == "cal_unitat_trasllat" and units["unitat_esperada"] == "unitats"
        origins = await call("documents_trasllat", codi="170107", **scenario)
        assert origins["camps_pendents"] == ["origen_construccio"]
        building = await call("documents_trasllat", codi="170107", origen_construccio="obres", **scenario)
        assert building["resultats"][0]["document_trasllat_font"] == "DSRC"
        local = await call("documents_trasllat", tipus_productor="ens_local")
        assert local["estat"] == "guia_ens_locals" and local["url_consulta"].endswith(".pdf")
        assert (await call("documents_trasllat", codi="999998", **scenario))["estat"] == "codi_no_trobat_sdr"

        managers = await call("gestors", comarca="Barcelonès", limit=12)
        page_two = await call("gestors", comarca="Barcelonès", limit=12, inici=managers["seguent"])
        assert managers["total"] > 12 and page_two["total"] == managers["total"]
        assert {row["codi"] for row in managers["resultats"]}.isdisjoint(row["codi"] for row in page_two["resultats"])
        detail = await call("gestors", codi="E-179.96")
        assert detail["resultats"][0]["codi"] == "E-179.96" and detail["resultats"][0]["operacions_font"]
        transport = await call("transportistes", q="FCC")
        assert transport["resultats"] and all(row["codi"].startswith("T-") and "FCC" in row["nom"] for row in transport["resultats"])
        assert (await call("gestors"))["estat"] == "cal_criteri"
        assert (await call("gestors", comarca="xyzzy"))["estat"] == "cal_comarca"

        agent = await call("agents", codi="A-10695", municipi="Sils")
        assert agent["resultats"][0]["codi"] == "A-10695" and agent["resultats"][0]["municipi_font"] == "SILS"
        dealer = await call("negociants", codi="N-10552", codi_postal="25123")
        assert dealer["resultats"][0]["codi"] == "N-10552" and dealer["resultats"][0]["serie_codi_font"] == "negociant"
        operator = await call("operadors", codi="OPE-00003", codi_postal="08930")
        assert operator["resultats"][0]["codi_postal"] == "08930" and "operadorid=" in operator["resultats"][0]["url"]
        waste_agents = await call("agents", codi_residu="15 01 01")
        assert waste_agents["resultats"]
        for row in waste_agents["resultats"]:
            assert row.get("serie_diferent_del_registre", False) == (row["serie_codi_font"] != "agent")

        srap = await call("srap", flux_srap="RAEE", limit=12)
        next_srap = await call("srap", flux_srap="RAEE", inici=srap["seguent"], limit=12)
        assert srap["total"] == next_srap["total"] and srap["total"] > 12
        assert {row["url"] for row in srap["resultats"]}.isdisjoint(row["url"] for row in next_srap["resultats"])
        assert all(row["flux_font"] == "RAEE" and set(row) <= {"codi", "nom", "tipus_font", "flux_font", "abast_font", "url"}
                   for row in [*srap["resultats"], *next_srap["resultats"]])
        assert (await call("srap", flux_srap="unknown"))["estat"] == "cal_flux_srap"
        vmne = await call("destins_vmne", municipi="Barcelona", codi="VMNE-00006")
        assert len(vmne["resultats"]) > 1
        assert len({row["url"] for row in vmne["resultats"]}) == len(vmne["resultats"])
        assert all(row["codi"] == "VMNE-00006" and row["municipi_font"] == "BARCELONA"
                   and row["adreca_desti_font"] for row in vmne["resultats"])

        nima = await call("nima", codi="0800511016")
        assert nima["coincidencia_exacta"] is True
        assert nima["resultats"][0]["nima"] == "0800511016" and nima["resultats"][0]["coincidencia"] == "exacta"
        assert nima["resultats"][0]["municipi_font"] == "SANT ADRIÀ DE BESÒS"
        alternatives = await call("nima", codi="0800528446", limit=2)
        assert alternatives["coincidencia_exacta"] is False and alternatives["total"] > 2
        following_nima = await call("nima", codi="0800528446", limit=2, inici=alternatives["seguent"])
        assert all(row["coincidencia"] == "altre_registre_retornat"
                   for row in [*alternatives["resultats"], *following_nima["resultats"]])
        assert {row["nima"] for row in alternatives["resultats"]}.isdisjoint(
            row["nima"] for row in following_nima["resultats"])
        assert (await call("nima", codi="0000000000"))["estat"] == "sense_registres_publicats"

        labs = await call("laboratoris_residus", codi="039-LA-RES-R")
        lab = labs["resultats"][0]
        assert "LABAQUA" in lab["nom"] and lab["tipus"] == "LA-RES" and lab["annex_tecnic"].endswith("39laresr.pdf")
        assert lab["data_annex_font"] and labs["revisio_font"] and labs["font_pdf"].endswith("lares_CA.pdf")
        detail_la = await call("laboratoris_residus", codi="039-LA-RES-R", detall_annex_res=True)
        scope = detail_la["resultats"][0]
        assert scope["estat_annex"] == "verificat"
        annex = scope["abast_annex"]
        assert annex["font_annex"] in {lab["annex_tecnic"], "https://www.gencat.cat/mediamb/oaec/docs/res/annexa/039laresr.pdf"}
        assert annex["referencia_acreditacio"] == "109/LE285"
        assert annex["normes_preparacio_font"] == ["UNE-EN 12457-4"] and annex["determinacions"] == "annex_acreditador"
        assert "Reglament" not in annex["matrius_font"]
        methods = await call("laboratoris_residus", metode_res="UNE EN 12457-4", limit=20)
        assert methods["annexos_cercats"] >= 9 and len(methods["resultats"]) >= 8
        assert all(row["coincidencia_metode"] == "norma_preparacio" for row in methods["resultats"])
        al_west = next(row for row in methods["resultats"] if row["abast_annex"]["organisme_acreditador"] == "RvA")
        rva_result = await call("laboratoris_residus", codi=al_west["codi"], metode_res="mercuri")
        verified = rva_result["resultats"][0]
        assert verified["coincidencia_metode"] == "determinacio_acreditador"
        rva = verified["abast_annex"]["abast_acreditador"]
        assert rva["valid_des_de"] < rva["valid_fins"] and rva["pagines_abast_flexible"]
        assert all("eluate" in record["matriu_font"].lower() for record in rva["determinacions_eluats"])
        assert any("12846" in record["metodes_font"] for record in rva["determinacions_eluats"])
        matrix_mismatch = await call("laboratoris_residus", codi=al_west["codi"], metode_res="NEN-EN 13211")
        assert matrix_mismatch["total"] == 0 and matrix_mismatch["estat"] == "determinacions_pendents_de_verificacio"
        determination = await call("laboratoris_residus", codi="007-LA-RES-R", metode_res="mercuri")
        cecam = determination["resultats"][0]
        assert cecam["coincidencia_metode"] == "determinacio_acreditador"
        scope = cecam["abast_annex"]["abast_acreditador"]
        assert scope["estat"] == "abast_publicat" and scope["revisio_acreditador"] >= 49
        assert "validacion-electronica" in scope["font_validacio"]
        for item in scope["determinacions_eluats"]:
            assert "PNT AG64B" in item["metodes_font"] and "AG1550" not in item["metodes_font"]
            assert "12457-4" in item["preparacio_font"] and "Celrà" in item["instal_lacions_font"][0]
        tecno = await call("laboratoris_residus", codi="049-LA-RES-R", metode_res="mercuri")
        tecno_rows = tecno["resultats"][0]["abast_annex"]["abast_acreditador"]["determinacions_eluats"]
        assert any("Badalona" in row["instal_lacions_font"][0] and "LAB-07" in row["metodes_font"] for row in tecno_rows)
        labaqua_ph = await call("laboratoris_residus", codi="039-LA-RES-R", metode_res="PE-COR-001")
        labaqua_rows = labaqua_ph["resultats"][0]["abast_annex"]["abast_acreditador"]["determinacions_eluats"]
        assert any("Laboratorio Barcelona" in row["instal_lacions_font"][0] for row in labaqua_rows)
        labaqua_mercury = await call("laboratoris_residus", codi="039-LA-RES-R", metode_res="mercuri")
        mercury_rows = labaqua_mercury["resultats"][0]["abast_annex"]["abast_acreditador"]["determinacions_eluats"]
        assert any("Laboratorio Alicante" in row["instal_lacions_font"][0] and "PA-COR-011" in row["metodes_font"]
                   for row in mercury_rows)
        inspection = await call("entitats_control_residus", codi="009-EC-RES")
        controlled = inspection["resultats"][0]
        assert "MOS" in controlled["subcamps_publicats"] and inspection["font_pdf"].endswith("ecres_CA.pdf")
        if inspection["revisio_font"] == "2026-11-20":
            assert controlled["subcamps_suspesos"] == ["GRE"] and controlled["avisos_suspensio_font"]
            assert (await call("entitats_control_residus", codi="009-EC-RES", subcamp_res="GRE"))["total"] == 0
        mos = await call("entitats_control_residus", subcamp_res="MOS-DC")
        assert mos["resultats"] and all("MOS-DC" in row["subcamps_publicats"] for row in mos["resultats"])

        annual = await call("estadistiques", municipi="Barcelona", any=2024)
        row = annual["resultats"][0]
        assert row["any"] == "2024" and row["municipi"] == "Barcelona"
        assert float(row["generaci_residus_municipal"]) > 0 and 0 < float(row["r_s_r_m_total"]) < 100
        assert (await call("estadistiques", municipi="xyzzy"))["estat"] == "cal_municipi"

        for args in ({"mode": "cataleg", "codi": "not-a-code"}, {"mode": "on_va", "q": "private@example.com"},
                     {"mode": "gestors", "codi_postal": "08035"}, {"mode": "agents", "flux_srap": "RAEE"},
                     {"mode": "srap", "q": "private@example.com"}, {"mode": "nima", "codi": "12345678A"},
                     {"mode": "nima", "q": "0800511016"}, {"mode": "laboratoris_residus", "subcamp_res": "GRE"}):
            assert (await client.call_tool("consultar_residus", args)).isError

        for question, mode, fragment in [
            ("On puc llençar oli de cuina?", "on_va", "Punt verd"),
            ("¿Dónde tiro las pilas?", "on_va", "Pilas y Acumuladores"),
            ("Where can I recycle batteries?", "on_va", "Battery bins"),
            ("Deixalleries a Barcelona que accepten piles", "deixalleries", "BARCELONA"),
            ("Codi LER 20 01 21*", "cataleg", "fluorescents"),
            ("Estadístiques de residus a Barcelona el 2024", "estadistiques", "recollida selectiva"),
            ("Registre de transportistes de residus FCC", "transportistes", "FCC"),
            ("Instal·lacions de gestió de residus municipals a Barcelona en servei", "plantes_municipals", "BARCELONA"),
            ("Plantes de runes fitxa 1784", "plantes_runes", "AMPOSTA"),
            ("Documentació per al trasllat de residus d’un ajuntament", "documents_trasllat", "ens locals"),
            ("Registre d’agents de residus codi A-10695", "agents", "A-10695"),
            ("Registre de negociants de residus codi N-10552", "negociants", "N-10552"),
            ("Registre d’operadors de residus OPE-00003", "operadors", "OPE-00003"),
            ("Registre SRAP per a RAEE", "srap", "RAEE"),
            ("Destins VMNE a Barcelona", "destins_vmne", "BARCELONA"),
            ("Consultar NIMA 0800511016", "nima", "Coincidència exacta"),
            ("Consultar NIMA 0800528446", "nima", "cap coincidència exacta"),
            ("Laboratoris LA-RES 039-LA-RES-R", "laboratoris_residus", "LABAQUA"),
            ("Abast LA-RES 039-LA-RES-R", "laboratoris_residus", "109/LE285"),
            ("Laboratori LA-RES 007-LA-RES-R per analitzar mercuri", "laboratoris_residus", "Mercurio lixiviado"),
            ("Entitats de control EC-RES per MOS-DC", "entitats_control_residus", "MOS-DC"),
        ]:
            text, links, state = await answer(client, None, {}, question, [])
            assert state["arguments"]["mode"] == mode and fragment in text and links, (state, text)
        text, _, state = await answer(client, None, {}, "Quina documentació em cal per al trasllat de residus LER 200121?", [])
        assert state["estat"] == "cal_dades_trasllat" and "quantitat" in text
        text, _, state = await answer(client, None, {}, "Productor industrial, valorització, 1 tona i transport individual",
                                     [{"ultima_eina": state}])
        assert state["arguments"]["codi"] == "200121" and "NP" in text and "FS" in text
        text, links, _ = await answer(client, None, {}, f"Laboratori LA-RES {al_west['codi']} per analitzar mercuri", [])
        assert "Eluates" in text and "cold-vapour" in text and rva["font_acreditador"] in links
        for query, operation in [("Presentar la declaració DARI", "residus-dari"),
                                 ("Presentar la declaració DARIG", "residus-darig"),
                                 ("Inscripció com a agent de residus", "residus-alta-agent"),
                                 ("Alta destí VMNE", "residus-alta-vmne")]:
            response = await client.call_tool("cercar_gencat", {"q": query, "web": False})
            assert response.structuredContent["fonts"][0]["operacio_digital"] == operation
        _, _, state = await answer(client, None, {}, "Consultar NIMA", [])
        assert state["estat"] == "cal_codi_nima"
        text, _, _ = await answer(client, None, {}, "0800511016", [{"ultima_eina": state}])
        assert "Coincidència exacta" in text
        text, _, state = await answer(client, None, {}, "NIMA 0800511016 DNI 12345678A", [])
        assert not state and "dades personals" in text
    print("ARC household guidance, public registers, statistics and submission handoffs verified through MCP.")


if __name__ == "__main__":
    asyncio.run(main())
