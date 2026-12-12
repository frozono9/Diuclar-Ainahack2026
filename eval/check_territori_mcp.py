"""Verify Territori's public spatial datasets and RPUC over stdio MCP."""
import asyncio
import json
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.discovery import _download, official_url
from gencat.mcp_chat import answer
from gencat.planning import REGISTER_BASE
from gencat.territori import BIODIVERSITY_GUIDE, GREEN_INFRASTRUCTURE_GUIDE, SERVICES

SAMPLES = {
    "COSTES": ("COSTES_CLASSIFICACIO_PLATGES", "NOM_PLATJA"),
    "EQUIPAMENTS": ("EQUIPAMENTS_PARCS_NATURALS", "NOM_EQ"),
    "HABITATGE": ("HABITATGE_COMPRA_MUNICIP_25", "NOM_MUNI"),
    "PAISATGE": ("PAISATGE_UNITATS", "NOM_UP"),
    "PLANEJAMENT": ("MUC_QUALIFICACIONS", "DESC_QUAL_MUC"),
    "XARXES_TRANSPORT": ("XT_FERRO_ESTACIONS", "TOPONIM"),
}


def file_signature(url, expected):
    assert official_url(url), url
    with httpx.Client(timeout=12, headers={"Range": "bytes=0-63", "Accept-Encoding": "identity"}) as client:
        with client.stream("GET", url) as response:
            response.raise_for_status()
            assert next(response.iter_bytes(chunk_size=64), b"").startswith(expected), url


async def main():
    server = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(server) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def tool(name, **arguments):
            response = await client.call_tool(name, arguments)
            assert not response.isError, response.content
            value = response.structuredContent
            print(name, arguments.get("mode"), arguments.get("servei", ""), value["estat"], value.get("total", ""))
            return value

        async def geo(**args):
            return await tool("consultar_cartografia", **args)

        async def planning(**args):
            return await tool("consultar_planejament", **args)

        service_list = await geo(mode="serveis", limit=50)
        assert {row["servei"] for row in service_list["resultats"]} == SERVICES.keys()
        audit = await geo(mode="auditoria")
        assert audit["total_cataleg"] == sum(audit["resum"].values()) and audit["comprovada"], audit
        local_audit = json.loads((ROOT / "data/territori-wfs-audit.json").read_text())
        details = await geo(mode="auditoria", servei="EQUIPAMENTS", capa="EQUIPAMENTS_OASF")
        [office_audit] = details["resultats"]
        assert office_audit["estat"] == local_audit["serveis"]["EQUIPAMENTS"]["capes"]["EQUIPAMENTS_OASF"]["estat"]
        for service, (layer, field) in SAMPLES.items():
            layers = await geo(mode="capes", servei=service, q=layer)
            assert any(row["capa"] == layer for row in layers["resultats"]), layers
            schema = await geo(mode="camps", servei=service, capa=layer, limit=50)
            assert any(row["camp"] == field for row in schema["resultats"]), schema
            sample = await geo(mode="elements", servei=service, capa=layer, limit=2)
            assert sample["resultats"] and all(field in row["propietats"] for row in sample["resultats"]), sample
        coast = await geo(mode="elements", servei="COSTES", capa="COSTES_CLASSIFICACIO_PLATGES",
                          bbox=[2.155, 41.38, 2.225, 41.43], filtres={"MUNICIPI": "Barcelona"}, geometria=True, limit=2)
        assert coast["resultats"] and all(row["propietats"]["MUNICIPI"] == "Barcelona" and row["geometria"]
                                           for row in coast["resultats"]), coast
        rents = await geo(mode="elements", servei="HABITATGE", capa="HABITATGE_LLOGUER_MUNICIP_25",
                          filtres={"MUNICIPI": "080193"}, limit=2)
        assert len(rents["resultats"]) == 1 and rents["resultats"][0]["propietats"]["NOM_MUNI"] == "Barcelona", rents
        assert (await geo(mode="elements", servei="PAISATGE", capa="PAISATGE_UNITATS",
                          filtres={"UNKNOWN": "valor"}))["estat"] == "camp_no_publicat"
        view_args = {"mode": "elements", "servei": "HABITATGE", "capa": "HABITATGE_COMPRA_COMARCA_16", "limit": 2}
        view1 = await geo(**view_args)
        view2 = await geo(**view_args, inici=view1["seguent"])
        assert {row["propietats"]["ID"] for row in view1["resultats"]}.isdisjoint(
            row["propietats"]["ID"] for row in view2["resultats"]
        )
        broken = await geo(mode="elements", servei="EQUIPAMENTS", capa="EQUIPAMENTS_OASF", limit=1)
        if office_audit["estat"] == "capa_no_disponible":
            assert broken["estat"] == "capa_no_disponible" and broken["http_font"] == office_audit["http_font"], broken

        for service in ("HABITATS", "FLORA", "INFRAESTRUCTURA_VERDA"):
            layers = await geo(mode="capes", servei=service, limit=50)
            checked = await geo(mode="auditoria", servei=service, limit=50)
            assert checked["font"] == BIODIVERSITY_GUIDE and checked["comprovada"]
            assert {row["capa"] for row in checked["resultats"]} == {row["capa"] for row in layers["resultats"]}
            assert all(row["mostres_retornades"] == 1 for row in checked["resultats"])

        montseny = [41.7747, 2.4195]
        habitat = await geo(mode="elements", servei="HABITATS", capa="HABITATS_TERRESTPOL", punt=montseny)
        assert habitat["resultats"][0]["propietats"]["COD_CORINE"] == "32.321+"
        marine = await geo(mode="elements", servei="HABITATS", capa="HABITATS_HABITATS_MARINS",
                           punt=[41.944, 3.231], geometria=True, limit=1)
        assert marine["resultats"][0]["geometria"]["type"] in {"Polygon", "MultiPolygon"}
        absent = await geo(mode="elements", servei="HABITATS", capa="HABITATS_HABITATS_MARINS", punt=montseny)
        assert absent["estat"] == "sense_resultats" and absent["total"] == 0
        tree = await geo(mode="elements", servei="FLORA", capa="FLORA_ARBRESMONUMENTALS",
                         bbox=[2.14, 41.35, 2.18, 41.38], filtres={"MUNICIPI": "Barcelona"}, geometria=True, limit=5)
        assert any(row["propietats"]["NOMDECL"] == "Freixe Americà de Montjuïc"
                   and row["geometria"]["type"] in {"Point", "MultiPoint"} for row in tree["resultats"])
        model = await geo(mode="elements", servei="FLORA", capa="FLORA_MODDIST_FAN_GENLUT", limit=1)
        assert model["interpretacio"] == "distribucio_modelitzada"
        assert model["resultats"][0]["propietats"]["NOM_EUNIS"] == "Gentiana lutea"
        withheld = await geo(mode="elements", servei="HABITATS", capa="HABITATS_ENP_PNT",
                             filtres={"AUTOR_MAPA": "prova"}, limit=1)
        assert withheld["estat"] == "camp_no_publicat"
        text, links, state = await answer(client, None, {}, "Quin hàbitat terrestre hi ha a 41.7747, 2.4195?", [])
        assert state["eina"] == "consultar_cartografia" and "32.321+" in text and BIODIVERSITY_GUIDE in links
        text, links, state = await answer(client, None, {}, "Àrea nucli de la infraestructura verda a 41.7747, 2.4195", [])
        assert state["eina"] == "consultar_cartografia" and "ID 455" in text and GREEN_INFRASTRUCTURE_GUIDE in links

        point = await planning(mode="punt", punt=[41.3877, 2.1701])
        assert point["estat"] == "resultat_cartografic", point
        parts = point["capes"]
        assert parts["classificacio"]["resultats"][0]["propietats"]["CODI_INE"] == "08019"
        assert parts["qualificacio"]["resultats"][0]["propietats"]["DESC_QUAL_MUC"]
        record_url = parts["planejament_general"]["resultats"][0]["propietats"]["URL_RPUC"]
        assert record_url.startswith(REGISTER_BASE) and record_url.endswith("/117079")

        registry_places = await planning(mode="municipis", comarca="Barcelonès")
        assert any(row["value"] == "08019" and row["label"] == "Barcelona" for row in registry_places["resultats"])
        catalogues = {"comarques": "Barcelonès", "categories": "Planejament general",
                      "tipologies": "Delimitació de sòl urbà", "competencies": "Generalitat de Catalunya"}
        for mode, label in catalogues.items():
            options = await planning(mode=mode, q=label)
            assert any(label in row["label"] for row in options["resultats"]), options
        first = await planning(mode="cercar", municipi="Barcelona", limit=3)
        second = await planning(mode="cercar", municipi="Barcelona", limit=3, pagina=first["pagina_seguent"])
        assert {row["id"] for row in first["resultats"]}.isdisjoint(row["id"] for row in second["resultats"])
        agreements = await planning(mode="cercar", municipi="Barcelona", categoria="CNV", limit=2)
        assert agreements["resultats"] and "Conveni" in agreements["resultats"][0]["instrument"]
        unknown = await planning(mode="cercar", municipi="Sant Feliu", limit=1)
        assert unknown["estat"] == "cal_municipi" and len(unknown["opcions"]) >= 2

        dossier = await planning(mode="expedient", referencia="1976 / 000477 / B")
        detail = dossier["resultats"][0]
        assert detail["url"] == record_url and detail["aprovacio"] == "1976-07-14"
        assert "Barcelona" in detail["municipis_vigents_font"] and detail["assentaments"]
        docs = await planning(mode="documents", id=detail["id"], limit=3)
        approval = docs["resultats"][0]
        assert approval["carpetes"] and "Aprovació definitiva" in approval["titol"]
        _, mime, raw = _download(approval["url"], pdf_max_bytes=5_000_000)
        assert "application/pdf" in mime and raw.startswith(b"%PDF-")
        historical = await planning(mode="documents", id=detail["id"], assentament=30946, limit=2)
        assert historical["resultats"] and historical["id"] == detail["id"]
        maps = await planning(mode="mapes", ambit="comarcal", q="Alt Empordà")
        assert maps["total"] >= 2 and all(row["format_fitxer"] == "PDF" for row in maps["resultats"])
        dossier_list = await planning(mode="dossiers", q="Barcelonès")
        assert dossier_list["resultats"][0]["fitxer"] == "barcelones.pdf"
        archives = await planning(mode="descarregues", format_dades="SHP", planejament="derivat")
        assert {row["tipus"] for row in archives["resultats"]} == {"paquet", "especificacions"}
        archive = next(row["url"] for row in archives["resultats"] if row["tipus"] == "paquet")
        for url, signature in ((archive, b"PK"), (maps["resultats"][0]["url"], b"%PDF-"),
                               (dossier_list["resultats"][0]["url"], b"%PDF-")):
            file_signature(url, signature)
        for name, args in (("consultar_cartografia", {"mode": "elements", "servei": "PAISATGE", "capa": "PAISATGE_UNITATS",
                                                      "bbox": [0, 41, 3, 42]}),
                           ("consultar_cartografia", {"mode": "elements", "servei": "PAISATGE", "capa": "PAISATGE_UNITATS",
                                                      "filtres": {"NOM_UP": "test@example.com"}}),
                           ("consultar_planejament", {"mode": "expedient", "referencia": "unknown"}),
                           ("consultar_planejament", {"mode": "punt", "punt": [2.17, 41.39]})):
            reply = await client.call_tool(name, args)
            assert reply.isError, reply.content
        text, links, state = await answer(client, None, {}, "Qualificació urbanística del punt 41.3877, 2.1701 al MUC", [])
        assert state["eina"] == "consultar_planejament" and record_url in links and "Sòl urbà" in text
        text, links, state = await answer(client, None, {}, "Documents de l’expedient 117079 al RPUC", [])
        assert state["arguments"]["mode"] == "documents" and any("documentId=" in url for url in links), (text, state)
        text, links, state = await answer(client, None, {}, "Dossier del Barcelonès del MUC", [])
        assert state["arguments"]["mode"] == "dossiers" and any(url.endswith("/barcelones.pdf") for url in links)
        print("WFS audit, layer access, planning records, MUC downloads and chat passed")


if __name__ == "__main__":
    asyncio.run(main())
