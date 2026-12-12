"""Verify the Generalitat's EMAS register and environmental label catalogues live."""
import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from gencat.discovery import _download
from gencat.mcp_chat import answer


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"])
    async with stdio_client(config) as streams, ClientSession(*streams) as client:
        await client.initialize()

        async def call(name="consultar_certificacions_ambientals", **args):
            response = await client.call_tool(name, args)
            assert not response.isError, response.content
            return response.structuredContent

        directory = await call(mode="emas", limit=2)
        assert directory["total"] > 200 and directory["estat"] == "resultats_publicats", directory
        page = await call(mode="emas", limit=2, inici=directory["seguent"])
        assert {r["codi"] for r in directory["resultats"]}.isdisjoint(r["codi"] for r in page["resultats"])
        [organisation] = (await call(mode="emas", codi="ES-CAT-000041"))["resultats"]
        assert "LEITAT" in organisation["nom"] and "Terrassa" in organisation["adreca_font"], organisation
        _, _, raw = _download(organisation["declaracio"], pdf_max_bytes=20_000_000, timeout=25)
        assert raw.startswith(b"%PDF-")

        licences = await call(mode="ecolabel", limit=2)
        assert licences["edicio_font"] and licences["total"] == licences["total_resum_editor"], licences
        assert (await call(mode="ecolabel", codi="ES-CAT/015/003"))["total"] == 1
        references = await call(mode="referencies_ecolabel", codi="ES-CAT/004/002", q="Z010.403")
        assert any("Z010.403" in row["nom"] for row in references["resultats"]), references
        assert all(row["url"].endswith(f'#page={row["pagina"]}') for row in references["resultats"])
        first = await call(mode="referencies_ecolabel", codi="ES-CAT/004/002", limit=2)
        second = await call(mode="referencies_ecolabel", codi="ES-CAT/004/002", limit=2, inici=first["seguent"])
        assert [row["linia"] for row in second["resultats"]] == [3, 4]
        camping = await call(mode="ecolabel", codi="ES-CAT/051/002")
        assert camping["resultats"][0]["categoria"] == "051"
        assert "BERGUEDÀ" in camping["resultats"][0]["nom"]
        products = await call(mode="ecolabel", q="MAS CORBELLA", categoria="051")
        assert any(row["codi"] == "ES-CAT/051/003" for row in products["resultats"]), products

        distintiu = await call(mode="distintiu", categoria="090")
        assert distintiu["edicio_font"] >= "2026-09" and distintiu["total"] >= 6, distintiu
        assert all(row["categoria"] == "090" and row["localitat_font"] for row in distintiu["resultats"])
        if distintiu.get("total_resum_editor") != distintiu["entrades_llegides"]:
            assert distintiu["estat"] == "lectura_parcial", distintiu
        categories = await call(mode="categories", esquema="distintiu", q="Càmpings")
        [category] = categories["resultats"]
        criteria = await call(mode="documents_categoria", esquema="distintiu", categoria=category["id_categoria"])
        assert any("TER/1826/2025" in row["nom"] for row in criteria["resultats"]), criteria
        assert any("/tramits/" in row["url"] for row in criteria["resultats"]), criteria
        european = await call(mode="categories", esquema="ecolabel", q="superfícies dures")
        assert any("020_" in row["id_categoria"] for row in european["resultats"]), european

        for question, content in (
            ("Declaració ambiental EMAS ES-CAT-000041", "LEITAT"),
            ("Cerca Ecolabel ES-CAT/051/002", "BERGUEDÀ"),
        ):
            text, urls, state = await answer(client, None, {}, question, [])
            assert content in text and urls and state["eina"] == "consultar_certificacions_ambientals", (text, state)
        text, urls, state = await answer(client, None, {}, "Com puc renovar l’etiqueta ecològica de la UE?", [])
        assert state["arguments"]["operacio"] == "certificacio-ecolabel-renovacio" and urls, (text, state)
        [route] = (await call("consultar_serveis_digitals", operacio="certificacio-ecolabel-renovacio"))["operacions"]
        assert route["acces"] == "identificacio_digital" and route["execucio"] == "no_verificada", route
        print(directory["total"], "EMAS records,", licences["total"], "Ecolabel licences,",
              distintiu["entrades_llegides"], "Distintiu entries")
        print("Live declaration PDF, category criteria, catalogue search, chat and handoffs verified.")


if __name__ == "__main__":
    asyncio.run(main())
