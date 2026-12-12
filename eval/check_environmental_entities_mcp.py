"""Verify the environmental nonprofit register and RECMA over live MCP."""
import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from gencat.mcp_chat import answer


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"])
    async with stdio_client(config) as streams, ClientSession(*streams) as session:
        await session.initialize()

        async def call(name="consultar_entitats_ambientals", **args):
            result = await session.call_tool(name, args)
            assert not result.isError, result.content
            return result.structuredContent

        first = await call(limit=2)
        second = await call(inici=first["seguent"], limit=2)
        assert first["total"] >= 200 and second["total"] == first["total"]
        assert {r["nom"] for r in first["resultats"]}.isdisjoint(r["nom"] for r in second["resultats"])

        alcover = await call(municipi="Alcover", temes=["conservacio_biodiversitat"], estat_inscripcio="Activa")
        item = next(r for r in alcover["resultats"] if "Conservació Ecosistemes Naturals" in r["nom"])
        assert "conservacio_biodiversitat" in item["temes_declarats"]
        assert not {"nif_entitat", "contacte"} & item.keys()
        explicit = await call(municipi="Sant Joan Despí", territori="actuacio_declarada")
        assert any(r["nom"] == "Centre Mediambiental l'Arrel" for r in explicit["resultats"]), explicit
        assert (await call(municipi="el Prat de Llobregat"))["total"] >= 1
        options = await call(mode="opcions", limit=50)
        assert sum(row["camp"] == "tema" for row in options["resultats"]) == 13

        sectors = await call(mode="ambits_habilitacio", limit=30)
        assert sectors["total"] == 14
        recma = await call(mode="habilitacions", limit=50)
        assert recma["estat"] == "resultats_publicats", recma["fonts_consultades"]
        assert len(recma["fonts_consultades"]) == 14 and recma["total"] >= 200
        assert next(source for source in recma["fonts_consultades"] if source["sector"] == "ETIQUETATGE-I")[
            "estat_font"] == "sense_entitats_publicades"
        [entity] = (await call(mode="habilitacions", codi_recma="002-EC-PCAA", verificar_annex=True))["resultats"]
        assert "DEKRA" in entity["nom"] and entity["estat_annex"] == "codi_edicio_i_data_verificats", entity
        [notice] = (await call(mode="habilitacions", codi_recma="009-EC-A"))["resultats"]
        assert notice["estat_font"] == "amb_avis_publicat"
        assert all("suspensió parcial" in item["nota"] for item in notice["avisos_font"])
        [lab] = (await call(mode="habilitacions", codi_recma="152-LA-AIG-R"))["resultats"]
        assert lab["nom"] == "AGRUPA LABORATORIO, SLL", lab
        assert "LAE-A" in lab["camps_marcats_font"], lab
        [alternate] = (await call(mode="habilitacions", codi_recma="069-LA-AIG-R"))["resultats"]
        assert "AGROLAB" in alternate["nom"], alternate

        fields = await call(mode="camps_habilitacio", sector="EC-PCA")
        assert {row["codi_camp"] for row in fields["resultats"]} == {"NS", "NV", "QE", "QT"}, fields
        vibration = await call(mode="habilitacions", sector="EC-PCA", camp="NV")
        assert vibration["total"] and all(r["estat_camp"] == "marcat" for r in vibration["resultats"]), vibration
        assert "003-EC-PCA" not in {r["codi"] for r in vibration["resultats"]}
        losses = await call(mode="habilitacions", sector="EC-PCA", camp="NV", estat_camp="limitacio")
        assert any(r["codi"] == "003-EC-PCA" and r["estat_camp"] == "perdua" for r in losses["resultats"]), losses
        [air] = (await call(mode="habilitacions", codi_recma="009-EC-A", camp="F", estat_camp="tots"))["resultats"]
        assert air["estat_camp"] == "suspensio", air
        [industrial] = (await call(mode="habilitacions", codi_recma="009-EC-PCAA",
                                   camp="GRE-1", estat_camp="tots"))["resultats"]
        assert industrial["estat_camp"] == "suspensio", industrial
        water = await call(mode="habilitacions", sector="EC-AIG", camp="PMF-SUB", estat_camp="tots", limit=50)
        statuses = {r["codi"]: r["estat_camp"] for r in water["resultats"]}
        assert statuses["002-EC-AIG"] == "subcamp_no_desglossat", statuses
        assert statuses["003-EC-AIG"] == "perdua" and statuses["048-EC-AIG-R"] == "suspensio", statuses
        assert statuses["049-EC-AIG-R"] == "marcat", statuses
        greenhouse = await call(mode="habilitacions", sector="V-GEH", camp="8.3", limit=50)
        assert any(r["codi"] == "054-V-GEH-R" and r["estat_camp"] == "marcat" for r in greenhouse["resultats"]), greenhouse

        text, links, state = await answer(session, None, {}, "Entitats ambientals a Girona", [])
        assert "Girona" in text and state["eina"] == "consultar_entitats_ambientals", (text, state)
        text, links, state = await answer(session, None, {}, "Annex tècnic RECMA 002-EC-PCAA", [])
        assert "Annex verificat" in text and any(url.endswith("002ecpcaa.pdf") for url in links), (text, links)
        text, _, state = await answer(session, None, {}, "Quines entitats habilitades poden mesurar vibracions?", [])
        assert "marca positiva al registre" in text and state["arguments"]["camp"] == "NV", (text, state)
        for question, expected in (
            ("Vull inscriure una entitat ambiental", "ambient-entitats-registre-alta"),
            ("Com puc modificar l’abast de l’habilitació?", "ambient-recma-modificacio"),
            ("Formulari PQ-21-P per EC-PCAA", "ambient-recma-model-pq-21-p"),
        ):
            found = await call("cercar_gencat", q=question, web=False)
            assert found["fonts"][0].get("operacio_digital") == expected, found
        [application] = (await call("consultar_serveis_digitals", operacio="ambient-entitats-registre-alta"))["operacions"]
        assert application["execucio"] == "no_verificada" and application["acces"] == "identificacio_digital"
        [model] = (await call("consultar_serveis_digitals", operacio="ambient-recma-model-pq-21-p"))["operacions"]
        assert model["auditoria"]["fitxer"] == "docx_verificat", model
        print(first["total"], "nonprofit records and", recma["total"], "RECMA entries and notices")
        print("Verified official search, RECMA annex identity, notices, forms and chat routing.")


if __name__ == "__main__":
    asyncio.run(main())
