"""Verify native DOGC search, catalogue filters and public/private routing."""
import asyncio
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.mcp_chat import answer


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()

        async def call(name="cercar_dogc", **args):
            response = await client.call_tool(name, args)
            assert not response.isError, response.content
            return response.structuredContent

        resolution, edict, categories, supplement = await asyncio.gather(
            call(q="IFE/2042/2025", idioma="es"),
            call(q="Sant Salvador de Guardiola", filtres={"rang": ["011"], "des_de": "2026-11-25",
                                                          "fins_a": "2026-11-26"}),
            call(mode="filtres", cataleg="rang", q="resolucio"),
            call(mode="suplement"),
        )
        assert resolution["recompte"] == 1 and "Resolución" in resolution["files"][0]["titol"]
        assert resolution["files"][0]["id"] == "1016152"
        publication = await call("llegir_pagina", url=resolution["files"][0]["url"], q="periodista")
        assert publication["estat"] == "text_public"
        assert any("periodista" in row for row in publication["extractes"])
        assert edict["recompte"] == 1 and edict["files"][0]["id"] == "1060184"
        assert edict["files"][0]["publicacio"] == "2026-11-26"
        assert categories["files"] == [{"codi": "009", "nom": "Resolució"}]
        assert supplement["estat"] == "suplement_publicat" and supplement["numero"].endswith("SN")
        assert len(supplement["files"]) <= supplement["total_entrades"]
        assert all("documentId=" in row["url"] for row in supplement["files"])
        other = await call(mode="suplement", numero_suplement=supplement["numero"])
        assert other["font"] == supplement["font"]
        names = await call(mode="filtres", cataleg="territori", q="Abrera")
        assert {"codi": "M080018", "nom": "Abrera"} in names["files"]
        section = await call(mode="filtres", cataleg="seccio")
        assert len(section["files"]) == 8
        args = {"q": "Abrera", "ordre": "recent"}
        first, second, combined = await asyncio.gather(call(**args, inici=48, limit=2),
                                                       call(**args, inici=50, limit=2),
                                                       call(**args, inici=48, limit=4))
        assert first["seguent"] == 50 and combined["files"] == first["files"] + second["files"]
        assert set(row["id"] for row in first["files"]).isdisjoint(row["id"] for row in second["files"])
        full = await call(**args, text_integre=True, inici=49, limit=2)
        assert full["recompte_limitat"] and full["recompte"] is None and len(full["files"]) == 2
        assert full["seguent"] == 51
        tail = await call(**args, text_integre=True, inici=1999, limit=5)
        assert tail["recompte_limitat"] and tail["seguent"] is None and len(tail["files"]) == 1
        empty = await call(q="gencatnoexisteixtestliteral")
        assert empty["recompte"] == 0 and not empty["files"] and empty["seguent"] is None
        privacy_error = await client.call_tool("cercar_dogc", {"q": "user@example.com"})
        assert privacy_error.isError

        text, links, state = await answer(client, None, {}, "Troba la resolució IFE/2042/2025 al DOGC", [])
        assert "IFE/2042/2025" in text and any("documentId=1016152" in link for link in links)
        assert state["eina"] == "cercar_dogc"
        text, links, state = await answer(client, None, {}, "Últim suplement de notificacions del DOGC", [])
        assert supplement["numero"] in text and links[0] == supplement["font"]
        assert state["arguments"]["mode"] == "suplement"
        for question, operation in (
            ("Com consulto les meves notificacions del DOGC?", "dogc-notificacions-personals"),
            ("Com puc publicar un anunci al DOGC?", "dogc-publicar-anunci"),
        ):
            route = await call("cercar_gencat", q=question, web=False)
            assert route["fonts"][0]["operacio_digital"] == operation
    print("Live DOGC search, capped full-text pagination, source records, Supplement and access routes verified.")


if __name__ == "__main__":
    asyncio.run(main())
