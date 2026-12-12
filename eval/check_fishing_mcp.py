"""Exercise fishing maps, protected-area layers and official handoffs over stdio MCP."""
import asyncio
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.fishing import MAP
from gencat.mcp_chat import answer


async def main():
    server = StdioServerParameters(command=sys.executable, args=["-m", "gencat.mcp_server"],
                                   cwd=ROOT, env=dict(os.environ))
    async with stdio_client(server) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(name, **args):
            reply = await client.call_tool(name, args)
            assert not reply.isError, reply.content
            return reply.structuredContent

        async def zones(**args):
            result = await call("consultar_pesca_continental", **args)
            print(args, result["estat"], result.get("total", len(result["resultats"])), flush=True)
            return result

        controlled = await zones(codi="SE-12b", tipus="controlada", conca="Segre")
        [ponts] = controlled["resultats"]
        assert ponts["nom"] == "Intensiu Ponts sense mort" and ponts["dia_descans_font"] == "dl"
        assert ponts["captures_font"] == "0" and ponts["limit_superior"] and ponts["arts_esquers_font"]
        release = await zones(codi="ZLLSM-LL-38", tipus="lliure_sense_mort")
        assert release["resultats"][0]["municipi_font"] == "Sant Martí de Tous"
        refuge = await zones(tipus="refugi", q="Estany d’en Túries")
        assert refuge["resultats"][0]["nom"] == "Estany d'en Túries"
        municipal = await zones(municipi="Alfarràs", limit=1)
        assert municipal["estat"] == "resultat_parcial" and municipal["capes_sense_municipi"] == ["refugi"]
        next_page = await zones(municipi="Alfarràs", inici=municipal["seguent"], limit=1)
        assert municipal["resultats"][0]["id_font"] != next_page["resultats"][0]["id_font"]

        nearby = await zones(punt=[41.8541, 0.5809], radi_m=20)
        assert not nearby["capes_no_disponibles"]
        assert any(row.get("codi") == "NR-12b" and 0 <= row["distancia_tram_m"] < 20
                   for row in nearby["resultats"])
        outside = await zones(punt=[41.3877, 2.1701], radi_m=20)
        assert outside["estat"] == "sense_resultats" and outside["total"] == 0
        regulations = await zones(mode="normativa")
        assert any("ARP/902/2026" in row["titol"] and "documentId=1040589" in row["url"]
                   for row in regulations["resultats"])
        assert any("Correcció d'errades" in row["titol"] and "ARP/902/2026" in row["titol"]
                   for row in regulations["resultats"])

        point = [41.7747, 2.4195]
        checks = {"PEIN": ("CODI_PEIN", "MSY"), "XARNAT_2000": ("CODI_XN2", "ES5110001"),
                  "ENPE": ("NOM_ESPAI", "Parc Natural del Montseny")}
        for layer, (field, value) in checks.items():
            result = await call("consultar_cartografia", mode="elements", servei="ESPAIS_NATURALS",
                                capa=f"ESPAISNATURALS_{layer}", punt=point)
            assert any(row["propietats"][field] == value for row in result["resultats"]), result
        audit = await call("consultar_cartografia", mode="auditoria", servei="ESPAIS_NATURALS", limit=50)
        assert audit["total"] >= len(checks) and audit["comprovada"], audit

        text, links, state = await answer(client, None, {}, "Pesca continental al punt 41.8541, 0.5809?", [])
        assert state["eina"] == "consultar_pesca_continental" and "NR-12b" in text and MAP in links
        text, _, state = await answer(client, None, {}, "Quin PEIN hi ha al punt 41.7747, 2.4195?", [])
        assert state["eina"] == "consultar_cartografia" and "Montseny" in text
        text, links, state = await answer(client, None, {}, "Com puc reservar aparcament a Fontalba?", [])
        assert state["eina"] == "consultar_serveis_digitals" and "Queralbs Natura" in text
        assert "https://www.queralbsnatura.com/" in links
        for operation, question in (("pesca-llicencia-superficie", "Com puc sol·licitar la llicència de pesca?"),
                                    ("pesca-permis-consulta", "On puc reimprimir el permís de pesca?")):
            reply = await call("cercar_gencat", q=question, web=False)
            assert reply["fonts"][0]["operacio_digital"] == operation, reply
            handoff = await call("consultar_serveis_digitals", operacio=operation)
            [row] = handoff["operacions"]
            assert row["auditoria"]["guia"] == "enllac_confirmat" and row["execucio"] == "no_verificada"
        for args in ({"q": "private@example.com"}, {"radi_m": 19}, {"mode": "normativa", "codi": "SE-12b"}):
            assert (await client.call_tool("consultar_pesca_continental", args)).isError

    print("Fishing, protected-area points and documented fishing handoffs verified.")


if __name__ == "__main__":
    asyncio.run(main())
