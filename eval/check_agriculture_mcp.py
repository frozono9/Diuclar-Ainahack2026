"""Check live agricultural map, livestock register and transaction routes over stdio."""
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
    async with stdio_client(config) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(tool, **kwargs):
            response = await client.call_tool(tool, kwargs)
            assert not response.isError, response.content
            return response.structuredContent

        async def farm(mode, **kwargs):
            result = await call("consultar_agricultura", mode=mode, **kwargs)
            print(mode, kwargs, result["estat"], result.get("total"), flush=True)
            return result

        editions = await farm("campanyes")
        assert {row["mode"] for row in editions["resultats"]} == {
            "parcelles", "recintes", "cultius", "explotacions_agricoles", "recintes_fertilitzables"
        }
        irrigation_edition = await farm("campanyes", inici=5)
        assert irrigation_edition["resultats"][0]["mode"] == "regadius"
        layers, offset = [], 0
        while offset is not None:
            page = await farm("capes", inici=offset, limit=50)
            assert page["auditoria_comprovada"], page
            layers.extend(page["resultats"])
            offset = page["seguent"]
        assert len(layers) == page["total"] == len({row["capa"] for row in layers})
        sensitive = next(row for row in layers if row["capa"] == "AGRICULTURA_AJUTSDANA_0")
        assert not sensitive["mode_consulta"]
        assert "NIF" in sensitive["auditoria"]["camps_sensibles_al_publicador"]

        point = [41.6203, 0.7603]
        enclosure = "25057:0:0:14:41:1"
        parcel = await farm("parcelles", any=2026, punt=point)
        assert parcel["resultats"][0]["propietats"]["ID_PAR"] == "25057:0:0:14:41"
        rec = await farm("recintes", any=2026, punt=point, geometria=True)
        [mapped] = rec["resultats"]
        assert mapped["propietats"]["ID_REC"] == enclosure and mapped["propietats"]["US"] == "TA"
        assert mapped["geometria"]["type"] in {"Polygon", "MultiPolygon"}
        crop = await farm("cultius", any=2026, codi=enclosure)
        [crop_row] = crop["resultats"]
        assert crop_row["propietats"]["NPROD"] == "BLAT TOU" and crop_row["propietats"]["NSIST_REG"]
        assert {"NIF", "NIF_XIFRAT", "ID_EXP"}.isdisjoint(crop_row["propietats"])
        historic = await farm("cultius", any=2022, punt=point)
        assert historic["resultats"][0]["propietats"]["CULTIU"] == "BLAT DE MORO"
        holdings = await farm("explotacions_agricoles", any=2026, punt=point)
        [holding] = holdings["resultats"]
        assert holding["propietats"]["N_MUN_INE"] == "Bell-lloc d'Urgell" and holding["propietats"]["OTE"]
        assert {"DATA_NAIX", "ID_EXP", "AJUTS"}.isdisjoint(holding["propietats"])
        fertilizer = await farm("recintes_fertilitzables", codi="08001:0:0:12:4:5")
        [abrera] = fertilizer["resultats"]
        assert abrera["propietats"]["MUNICIPI"] == "ABRERA" and abrera["propietats"]["ZV_NITRATS"] in {"S", "N"}
        irrigation = await farm("regadius", punt=point)
        assert irrigation["pla_font"] == "2008-2020"
        assert any(row["propietats"]["NOM_ACTUAC"] == "CANALS D'URGELL" for row in irrigation["resultats"])
        assert (await farm("recintes", any=2000, punt=point))["estat"] == "campanya_no_publicada"
        assert (await farm("cultius", any=2022, codi=enclosure))["estat"] == "cal_punt_o_area"

        register = await farm("registre_ramader", municipi="Campelles", especie="bovi", limit=1)
        assert register["data_edicio_font"] and register["seguent"] == 1
        [animal] = register["resultats"]
        assert animal["municipi"] == "Campelles" and animal["especie"] == "Boví"
        assert (await farm("registre_ramader", codi=animal["codi_rega"]))["resultats"]
        by_mark = await farm("registre_ramader", marca=animal["marca_oficial"].lower())
        assert by_mark["total_explotacions"] == 1 and by_mark["resultats"][0]["codi_rega"] == animal["codi_rega"]
        following = await farm("registre_ramader", municipi="Campelles", especie="Boví", inici=1, limit=1)
        assert following["resultats"] != register["resultats"]
        vineyards = await farm("vinyes", codi="aa001", any=1985)
        [vineyard] = vineyards["resultats"]
        assert vineyard["municipi"] == "Abrera" and "Xarel·lo" in vineyard["varietat"]
        wines = await farm("vinyes", municipi="Sant Sadurní d’Anoia", varietat="Macabeu", limit=1)
        assert wines["seguent"] == 1 and "Macabeu" in wines["resultats"][0]["varietat"]
        for params in ({"mode": "recintes", "codi": "12345678Z"}, {"mode": "registre_ramader", "punt": point},
                       {"mode": "registre_ramader", "especie": "somebody@example.org"}):
            assert (await client.call_tool("consultar_agricultura", params)).isError

        _, _, state = await answer(client, None, {}, "Quin cultiu declarat hi ha aquí?", [])
        assert state["estat"] == "cal_punt_o_area"
        text, _, state = await answer(client, None, {}, "41.6203, 0.7603", [{"ultima_eina": state}])
        assert state["eina"] == "consultar_agricultura" and "BLAT TOU" in text
        text, _, state = await answer(client, None, {}, "I el 2022?", [{"ultima_eina": state}])
        assert state["arguments"]["any"] == 2022 and "BLAT DE MORO" in text
        for question, expected in (("Com es presenta la declaració anual de nitrogen?", "ederan-dan"),
                                   ("Com puc consultar les resolucions a PUNIC?", "dun-punic"),
                                   ("Com notifico un moviment de bestiar?", "gtr-moviment"),
                                   ("On puc descarregar CROMOS?", "dun-cromos"),
                                   ("Com puc tramitar la cessió de dades del SIGPAC?", "sigpac-cessio"),
                                   ("On puc demanar l’autorització de plantació de vinya?", "ervc-plantacio")):
            reply = await call("cercar_gencat", q=question, web=False)
            assert reply["fonts"][0].get("operacio_digital") == expected, reply
            [record] = (await call("consultar_serveis_digitals", operacio=expected))["operacions"]
            assert record["execucio"] == "no_verificada" and record["auditoria"]["guia"] == "enllac_confirmat"
    print("Agricultural maps, RER rows and documented handoffs verified.")


if __name__ == "__main__":
    asyncio.run(main())
