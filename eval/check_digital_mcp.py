"""Verify electronic-government operations and public handoffs through stdio MCP."""
import asyncio
import json
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


async def main():
    expected = json.loads((ROOT / "data/digital-operations.json").read_text())
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (read, write), ClientSession(read, write) as session:
        await session.initialize()

        async def tool(name="consultar_serveis_digitals", **args):
            response = await session.call_tool(name, args)
            assert not response.isError, response.content
            return response.structuredContent

        all_rows = []
        offset = 0
        while offset is not None:
            page = await tool(inici=offset, limit=4)
            offset = page["seguent"]
            all_rows.extend(page["operacions"])
        assert [r["id"] for r in all_rows] == [r["id"] for r in expected]
        assert all(r["auditoria"]["comprovada"] for r in all_rows)
        for configured, returned in zip(expected, all_rows):
            evidence = returned["auditoria"]
            if configured.get("ruta_client"):
                assert evidence["guia"] == "ruta_client_confirmada" and evidence["font_client"], evidence
            else:
                assert evidence["guia"] == "enllac_confirmat", evidence
            if configured.get("operador_extern"):
                assert evidence["destinacio"] == "enllac_extern_publicat", evidence
                assert returned["operador_extern"] == configured["operador_extern"]
        private = await tool(acces="identificacio_digital")
        assert private["total"] == sum(r["acces"] == "identificacio_digital" for r in expected)
        assert all(r["execucio"] == "no_verificada" for r in private["operacions"])
        accounts = []
        offset = 0
        while offset is not None:
            page = await tool(acces="compte", inici=offset, limit=50)
            accounts.extend(page["operacions"])
            offset = page["seguent"]
        assert {row["id"] for row in accounts} == {row["id"] for row in expected if row["acces"] == "compte"}
        for operation, question in [
            ("notificacions", "Com puc accedir a les notificacions electròniques?"),
            ("area-ciutadana", "On puc consultar l'estat de la meva sol·licitud a la Generalitat?"),
            ("representacio", "Com puc inscriure una representació?"),
            ("factura-estat", "Vull saber l’estat de pagament de la factura."),
            ("pagament", "On puc pagar una multa?"),
            ("dogc-alertes", "Com puc activar les alertes del DOGC?"),
            ("dogc-cerques-documents", "Com puc desar una cerca del DOGC?"),
            ("dogc-notificacions-personals", "Com consulto les meves notificacions del DOGC?"),
            ("parc-ter-freser-reserva-fontalba", "Com puc reservar aparcament a Fontalba?"),
            ("parc-ter-freser-acces-daio", "Puc reservar aparcament a Daió?"),
            ("parc-cap-creus-bus", "On puc comprar un bitllet de la llançadora de Cap de Creus?"),
            ("parc-alt-pirineu-reserva-areu", "On puc reservar aparcament a la Pica d'Estats?"),
            ("parc-delta-acces-trabucador", "Puc accedir en cotxe al Trabucador?"),
            ("parcs-autoritzacio-activitats", "On demano l’autorització d’activitats en espais naturals protegits?"),
            ("parcs-autoritzacio-eacat", "Autorització d’activitats en espais naturals protegits per EACAT"),
            ("flora-protegida-autoritzacio", "Necessito el permís per recollir flora protegida."),
            ("flora-protegida-formulari-paper", "Vull descarregar el formulari de recollida de flora protegida."),
            ("banc-dades-biodiversitat", "On és el Banc de Dades de Biodiversitat de Catalunya?"),
            ("fauna-observacio-aran", "Com demano permís per fotografiar fauna salvatge a l’Aran?"),
            ("fauna-observacio-pein", "Permís per fotografiar fauna salvatge dins del PEIN"),
            ("fauna-observacio-informe", "Com presento l’informe anual d’observació de fauna?"),
            ("fauna-invasores-eacat", "Control d’espècies exòtiques invasores per EACAT"),
            ("fauna-taxidermistes-baixa", "Baixa del registre de tallers de taxidermistes"),
            ("fauna-centres-voluntariat", "Vull fer voluntariat als centres de fauna."),
            ("fauna-centres-informe-alliberament", "On puc enviar l’informe d’alliberament de fauna?"),
            ("caca-llicencia", "On demano la llicència de caça?"),
            ("caca-llicencia-reimprimir", "Com reimprimir la llicència de caça?"),
            ("caca-permis-quota", "On puc pagar la quota complementària de caça?"),
            ("caca-area-titularitat", "Canvi de titularitat d’una àrea de caça"),
            ("caca-batuda-comunicacio", "Vull comunicar una batuda de caça"),
            ("caca-control-actuacions", "On puc comunicar actuacions de control poblacional?"),
            ("caca-boumort", "Puc reservar l’observatori de Boumort?"),
            ("ambient-titularitat", "Canvi de titularitat d’una autorització ambiental"),
            ("ambient-titularitat-eacat", "Canvi de titularitat d’una autorització ambiental per EACAT"),
            ("ambient-allegacions", "Com presentar al·legacions a l’autorització ambiental?"),
            ("ambient-prtr-alta", "On faig l’alta d’usuari PRTR?"),
            ("ambient-prtr-declaracio", "On puc comunicar les dades anuals PRTR?"),
            ("ambient-banc-projectes", "On és el cercador d’avaluació ambiental de projectes?"),
        ]:
            result = await tool("cercar_gencat", q=question, web=False)
            assert result["fonts"][0]["operacio_digital"] == operation, result
        for operation in ("parcs-autoritzacio-activitats", "flora-protegida-autoritzacio"):
            [permit] = (await tool(operacio=operation))["operacions"]
            assert permit["acces"] == "identificacio_digital" and permit["execucio"] == "no_verificada"
        [institutional] = (await tool(operacio="parcs-autoritzacio-eacat"))["operacions"]
        assert institutional["acces"] == "compte" and institutional["execucio"] == "no_verificada"
        unreadable = await tool("explorar_directori", estat_lectura="reader_unavailable")
        assert unreadable["elements"] and all(r["destinacions"] for r in unreadable["elements"])
        first = await tool("explorar_directori", font=unreadable["elements"][0]["font"], estat_lectura="reader_unavailable")
        assert first["elements"] and all(r["lectura_publica"]["resultat"] == "reader_unavailable" for r in first["elements"])
        private_directory = await tool("explorar_directori", font=private["font"], requereix_identificacio=True)
        assert private_directory["total"] == 5
        verification = next(r for r in all_rows if r["id"] == "verificacio-document")
        page = await tool("llegir_pagina", url=verification["url"])
        assert any("CSV" in field["etiqueta"] for field in page["controls_formulari"])
    print(len(all_rows), "official destination links and their reader outcomes verified.")
    print(private["total"], "identification-dependent operations surfaced with execution unverified.")


if __name__ == "__main__":
    asyncio.run(main())
