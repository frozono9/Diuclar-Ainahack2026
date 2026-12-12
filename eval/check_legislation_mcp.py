"""Verify official DOGC issues, legislation records and dated excerpts via MCP."""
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

        async def call(**kwargs):
            response = await client.call_tool("consultar_normativa", kwargs)
            assert not response.isError, response.content
            return response.structuredContent

        publications, edition, edition_by_date, no_edition, latest = await asyncio.gather(
            call(referencia="Llei 19/2014"),
            call(mode="sumari", numero_dogc="6780", limit=1),
            call(mode="sumari", dia="2014-12-31", limit=1),
            call(mode="sumari", dia="2014-12-28"),
            call(mode="sumari", limit=1),
        )
        assert edition == edition_by_date and edition["total_entrades"] == 28
        assert "LLEI 19/2014" in edition["files"][0]["titol"]
        assert "dogcId=6780" in edition["pdf"]
        page = await call(mode="sumari", numero_dogc="6780", inici=edition["seguent"], limit=1)
        assert page["files"][0] != edition["files"][0]
        assert no_edition["estat"] == "sense_edicio_al_calendari"
        assert latest["estat"] == "sumari_publicat" and latest["files"] and latest["dia"] >= "2026-11-25"
        assert publications["files"][0]["n_mero_de_diari"] == "6780"
        record = publications["files"][0]
        assert "/dof/" in record["publicacio_html"]
        current = await call(mode="consolidat", eli=record["portal_juridic"], article="18")
        [article] = current["files"]
        assert article["precepte"] == "Article 18" and "informació pública" in article["text"]
        assert current["abast"] == "text_consolidat_informatiu"
        assert "/con/" + current["data_versio"].replace("-", "") in current["url"]
        historical_eli = "https://portaljuridic.gencat.cat/eli/es-ct/l/2010/08/03/26"
        historical = await call(mode="consolidat", eli=historical_eli, data_versio="2014-01-31", article="1")
        assert historical["data_versio"] == "2014-01-31" and historical["files"][0]["precepte"] == "Article 1"
        missing_version = await call(mode="consolidat", eli=historical_eli, data_versio="1901-01-01")
        assert missing_version["estat"] == "versio_no_verificada" and not missing_version["files"]
        unsafe = await client.call_tool("consultar_normativa", {"mode": "consolidat", "eli": "https://example.com"})
        assert unsafe.isError

        response, links, state = await answer(client, None, {}, "Què diu l’article 18 de la Llei 19/2014?", [])
        assert "Article 18" in response and links == [current["url"]]
        response, links, _ = await answer(client, None, {}, "Article 19?", [{"ultima_eina": state}])
        assert "Article 19" in response and links == [current["url"]]
        response, links, _ = await answer(client, None, {}, "Sumari DOGC 6780", [])
        assert "28 entrades" in response and links == [edition["font"]]
    print(f'Live DOGC {latest["numero_dogc"]} ({latest["total_entrades"]} entries), dated issues and consolidated text verified.')


if __name__ == "__main__":
    asyncio.run(main())
