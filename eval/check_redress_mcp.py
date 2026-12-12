"""Verify Catalan and European consumer dispute resolution through MCP."""
import asyncio
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.mcp_chat import answer
from gencat.redress import ADR, BOARDS


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()

        async def call(tool, **kwargs):
            response = await client.call_tool(tool, kwargs)
            assert not response.isError, response.content
            return response.structuredContent

        async def directory(mode, **kwargs):
            return await call("consultar_consum", mode=mode, **kwargs)

        all_boards, city, europe, spain = await asyncio.gather(
            directory("juntes", limit=20), directory("juntes", municipi="Barcelona"),
            directory("ral_ue", limit=3), directory("ral_ue", pagina=42, q="Granada"),
        )
        assert all_boards["total"] == 10 and all(x["adreca"] and x["telefon"] for x in all_boards["files"])
        assert {r["ambit"] for r in city["files"]} == {"municipal", "catalunya", "transport"}
        assert city["competencia"] == "no_verificada"
        assert europe["font"] == ADR and europe["seguent"] == 3 and europe["pagina_seguent"] == 2
        assert spain["files"][0]["pais_publicat"] == "Spain" and "Granada" in spain["files"][0]["nom"]
        detail = await call("llegir_pagina", url=spain["files"][0]["url"])
        assert detail["estat"] == "text_public"
        text, links, state = await answer(client, None, {}, "Junta Arbitral de Consum de Badalona", [])
        assert "Badalona" in text and BOARDS in links and state["arguments"]["mode"] == "juntes"
        text, links, state = await answer(client, None, {}, "Junta Arbitral de Consum de Catalunya", [])
        assert "jacc@gencat.cat" in text and "Badalona" not in text
        for question, suffix, auth in (
            ("Com puc demanar mediació de consum?", "mediacio", "segons_el_canal"),
            ("On puc sol·licitar arbitratge de consum?", "arbitratge-sollicitud", "segons_el_canal"),
            ("Com presento una reclamació transfronterera?", "cec-reclamacio", "segons_el_canal"),
            ("Obre el formulari alternatiu de reclamació CEC", "cec-reclamacio-eu-login", "compte"),
            ("Obre el formulari alternatiu de consulta CEC", "cec-consulta-eu-login", "compte"),
            ("Com consulto l’estat de la reclamació CEC?", "cec-estat", "segons_el_canal"),
            ("On és el procés europeu d’escassa quantia?", "escassa-quantia-ue", "segons_el_canal"),
        ):
            structure = await call("cercar_gencat", q=question, web=False)
            [route] = structure["fonts"]
            assert route["operacio_digital"] == "consum-" + suffix and route["acces_servei"] == auth, structure
            inventory = await call("consultar_serveis_digitals", operacio=route["operacio_digital"])
            [item] = inventory["operacions"]
            assert item["execucio"] == "no_verificada"
            if auth == "compte":
                assert item["auditoria"]["destinacio"] == "autenticacio_requerida", item
        text, links, _ = await answer(client, None, {}, "Puc reclamar mitjançant la plataforma ODR?", [])
        assert "tancar" in text and "https://consumer-redress.ec.europa.eu/dispute-resolution-bodies" in links
        [odr] = (await call("consultar_serveis_digitals", operacio="consum-odr-tancada"))["operacions"]
        assert odr["disponibilitat"] == "discontinuada" and odr["execucio"] == "no_disponible"
    print(f'Verified {all_boards["total"]} Catalan boards, EU directory navigation, '
          'cross-border handoffs, authentication responses and the ODR closure.')


if __name__ == "__main__":
    asyncio.run(main())
