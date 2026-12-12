"""Verify passenger rights, published documents and private handoffs through MCP."""
import asyncio
from datetime import date
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.discovery import _download
from gencat.mcp_chat import answer
from gencat.passengers import AIR, AWARDS, CERTIFICATES, SEA, chat_args


async def main():
    config = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(config) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()

        async def call(tool="consultar_drets_passatgers", **args):
            response = await client.call_tool(tool, args)
            assert not response.isError, response.content
            return response.structuredContent

        air, bags, rail, road, sea, awards, certs = await asyncio.gather(
            call(mode="aeri", incidencia="vol"), call(mode="aeri", incidencia="equipatge"),
            call(mode="ferrocarril", operador="fgc"), call(mode="carretera", operador="tmb"),
            call(mode="maritim"), call(mode="laudes", limit=2), call(mode="justificants_rodalies", limit=2),
        )
        assert air["font"] == AIR and air["competencia"] == "no_verificada"
        assert [x["id"] for x in air["operacions"]] == ["passatgers-aeri-aerolinia", "passatgers-aesa-reclamacio"]
        assert [x["id"] for x in bags["operacions"]] == ["passatgers-equipatge"]
        assert rail["operacions"][0]["id"] == "passatgers-fgc-reclamacio"
        assert road["operacions"][0]["id"] == "passatgers-tmb-reclamacio"
        assert sea["font"] == SEA and sea["operacions"][0]["id"] == "passatgers-maritim-reclamacio"
        assert awards["font"] == AWARDS and awards["total"] >= 40 and awards["seguent"] == 2
        assert certs["font"] == CERTIFICATES and certs["files"][0]["dia"] == certs["fins_a"]
        assert date.fromisoformat(certs["des_de"]) <= date.fromisoformat(certs["fins_a"])
        specific = await call(mode="justificants_rodalies", dia=certs["fins_a"])
        assert specific["files"] == certs["files"][:1]
        empty = await call(mode="justificants_rodalies", dia="1900-01-01")
        assert empty["estat"] == "sense_coincidencies" and empty["des_de"] == certs["des_de"]
        for row in (awards["files"][0], certs["files"][0]):
            _, _, content = await asyncio.to_thread(_download, row["url"], max_bytes=10_000_000, timeout=15)
            assert content.startswith(b"%PDF")
        filtered = await call(mode="laudes", q="mercaderia")
        assert filtered["total"] and all("mercaderia" in x["titol"].lower() for x in filtered["files"])
        for question, kind, text in (
            ("M’han cancel·lat el vol", "aeri", "AESA"),
            ("He perdut la maleta a l’aeroport", "aeri", "PIR"),
            (f'Justificant de retard Rodalies {certs["fins_a"]}', "justificants_rodalies", "Justificant"),
            ("Laudes de la junta de transport", "laudes", "Reclamació"),
        ):
            reply, sources, state = await answer(client, None, {}, question, [])
            assert text in reply and sources and state["arguments"]["mode"] == kind, (question, reply, state)
        assert chat_args("Què vol dir drets de consum?") is None
        assert chat_args("Retard del tren FGC") is None
        for question, operation in (
            ("Vull consultar l’estat de la reclamació AESA", "passatgers-aesa-estat"),
            ("Vull saber l’estat del tràmit de la Junta Arbitral del Transport", "passatgers-junta-estat"),
            ("Com demano la Devolució Xpress?", "passatgers-rodalies-xpress"),
        ):
            found = await call("cercar_gencat", q=question, web=False)
            assert found["fonts"][0]["operacio_digital"] == operation
            inventory = await call("consultar_serveis_digitals", operacio=operation)
            row = inventory["operacions"][0]
            assert row["execucio"] == "no_verificada" and row["auditoria"]["guia"] == "enllac_confirmat"
    print(f'Verified {awards["total"]} published awards, {certs["total"]} Rodalies certificates, '
          'flight and baggage routing, operators and personal case handoffs.')


if __name__ == "__main__":
    asyncio.run(main())
