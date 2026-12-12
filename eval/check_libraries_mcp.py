"""Verify official directory groups, catalogue paging, holdings and library workflows."""
import asyncio
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.libraries import ALADI_ACCOUNT, ARGUS_ACCOUNT, ATENA, CARD, DIGITAL, LISTS
from gencat.mcp_chat import answer


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()

        async def call(name="consultar_biblioteques", **args):
            response = await client.call_tool(name, args)
            assert not response.isError, response.content
            return response.structuredContent

        counts = {}
        for group, index in LISTS.items():
            result = await call(grup=group, limit=1)
            assert result["files"][0]["nom"] and f"llistat={index}" in result["font_dades"]
            counts[group] = result["total"]
        assert counts["totes"] > counts["publiques"] > counts["slpc"] > counts["beg"] > 0
        abrera = await call(municipi="Abrera", detall=True)
        [branch] = abrera["files"]
        assert branch["nom"] == "Biblioteca Josep Roca i Bros" and branch["codi"] == "P0150"
        assert branch["fitxa"]["estat"] == "detalls_publicats"
        assert branch["fitxa"]["horari_hivern"] and branch["fitxa"]["horari_estiu"]
        assert branch["fitxa"]["horari_actual"] == "no_verificat"
        ambiguous = await call(municipi="Abrera o Moià")
        assert ambiguous["estat"] == "cal_municipi" and len(ambiguous["opcions"]) == 2

        search = await call(mode="cataleg", q="L'ombra del vent", limit=10)
        record = next(row for row in search["files"] if row["id"] == "b4264237")
        assert record["url"].startswith(ATENA) and "Ruiz Zafón" in record["autor"]
        copies = await call(mode="exemplars", id_atena=record["id"], municipi="Barcelona")
        assert copies["reserva"] == "requereix_carnet"
        assert any("Centelles" in row["biblioteca"] and row["estat_publicat"] for row in copies["files"])
        empty = await call(mode="cataleg", q="zzzzzlibgenctest")
        assert empty["estat"] == "sense_resultats" and not empty["files"]
        first, within, following = await asyncio.gather(
            call(mode="cataleg", q="historia", inici=23, limit=2),
            call(mode="cataleg", q="historia", inici=24, limit=1),
            call(mode="cataleg", q="historia", pagina=2, limit=2),
        )
        assert first["pagina_seguent"] == 2 and len(first["files"]) == 2
        assert first["files"][-1] == within["files"][0]
        assert following["files"] and first["files"][-1]["id"] != following["files"][0]["id"]

        for operation, target in (("carnet", CARD), ("digital", DIGITAL), ("compte", ALADI_ACCOUNT),
                                  ("prestec", ATENA), ("catalegs", ATENA)):
            result = await call(mode="serveis", operacio=operation)
            assert target in result["destinacions"]
            if operation == "compte":
                assert ARGUS_ACCOUNT in result["destinacions"] and result["execucio"] == "no_verificada"
        private = await client.call_tool("consultar_biblioteques", {"q": "user@example.com"})
        assert private.isError

        text, links, state = await answer(client, None, {}, 'Cerca "L\'ombra del vent" a Atena', [])
        assert "Ruiz Zafón" in text and links and state["arguments"]["mode"] == "cataleg"
        text, links, next_state = await answer(client, None, {}, "Més", [{"ultima_eina": state}])
        assert text and links and next_state["arguments"]["inici"] == 5
        text, links, state = await answer(client, None, {}, "Exemplars b4264237 a Barcelona", [])
        assert "Centelles" in text and links and state["arguments"]["mode"] == "exemplars"
        text, links, state = await answer(client, None, {}, "Quin horari té la biblioteca de Moià?", [])
        assert "Horari publicat" in text and any("P0302" in link for link in links)
        assert state["arguments"]["mode"] == "directori"
    print("Live directory totals:", counts)
    print("Verified Atena catalogue pages, a published copy status, seasonal hours and library service handoffs.")


if __name__ == "__main__":
    asyncio.run(main())
