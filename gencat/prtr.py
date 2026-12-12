"""Published readings from the legacy PRTR-CAT public consultation application."""
from functools import lru_cache
from time import time

from bs4 import BeautifulSoup, SoupStrainer

from .discovery import _download
from .text import words

ROOT = "https://dtes.gencat.cat/mediamb_prtr/AppJava/publicoConsultes"
EMISSIONS = ROOT + "PerSubstancia.do"
WASTE = ROOT + "PerResidus.do"
PRTR_ES = "https://prtr-es.miteco.gob.es/"
SOURCES = {"opcions_prtr": EMISSIONS + "?reqCode=init", "emissions_prtr": EMISSIONS + "?reqCode=init",
           "residus_prtr": WASTE + "?reqCode=init"}
PROVINCES = {"Barcelona": "08", "Girona": "17", "Lleida": "25", "Tarragona": "43"}
MEDIA = ("aire", "aigua_directa", "aigua_indirecta", "sol")
WASTE_TOTALS = ("perillosos", "no_perillosos", "transfronterers_perillosos")
TABLES = {
    "emissions_prtr": {
        "substancia": (2, ("codi_substancia", "substancia", *MEDIA)),
        "activitat": (1, ("apartat", "subapartat", *MEDIA)),
        "establiment": (0, ("id_prtr_arxiu", "establiment", "municipi", *MEDIA)),
    },
    "residus_prtr": {
        "activitat": (2, ("apartat", "subapartat", *WASTE_TOTALS)),
        "establiment": (1, ("id_prtr_arxiu", "establiment", "municipi", "subapartat", *WASTE_TOTALS)),
        "detall": (0, ("id_prtr_arxiu", "establiment", "municipi", "subapartat", "codi_residu",
                       "quantitat", "tipus_residu", "operacio", "metode")),
    },
}
FIRST_HEADERS = {"substancia": "codi", "activitat": "apartat", "establiment": "id prtr cat", "detall": "id prtr cat"}


def _key(value):
    return " ".join(words(value or ""))


@lru_cache(maxsize=4)
def _session_options(url, hour):
    source, _, body = _download(url, params={"reqCode": "init"}, max_bytes=500_000)
    soup = BeautifulSoup(body, "html.parser")
    years = [int(o["value"]) for o in soup.select("select[name='prtrPeriodoReporte.prtrPerRepId'] option[value]")
             if o["value"].isdecimal()]
    substances = [{"codi": o["value"], "nom": o.get_text(" ", strip=True)}
                  for o in soup.select("select[name='prtrSustancia.prtrSustanciaId'] option[value]") if o["value"].isdecimal()]
    if not years or url == EMISSIONS and not substances:
        raise ValueError("El cercador PRTR no publica les opcions esperades.")
    return source, years, substances


def _table_from_response(body, group, number, fields):
    soup = BeautifulSoup(body, "html.parser", parse_only=SoupStrainer("table", class_="classicLook"))
    tables = soup.find_all("table", recursive=False)
    if len(tables) != 3:
        raise ValueError("El cercador PRTR no publica les taules esperades.")
    lines = tables[number].find_all("tr", recursive=False)
    headers = lines[0].find_all("th", recursive=False) if lines else []
    if len(headers) != len(fields) or _key(headers[0].get_text(" ", strip=True)) != FIRST_HEADERS[group]:
        raise ValueError("La taula PRTR té columnes desconegudes.")
    records = []
    for row in lines[1:]:
        cells = row.find_all("td", recursive=False)
        if len(cells) != len(fields):
            raise ValueError("La taula PRTR conté una fila amb un format desconegut.")
        records.append({field: cell.get_text(" ", strip=True) for field, cell in zip(fields, cells)})
    return records


@lru_cache(maxsize=8)
def _reading(url, year, province, substance, group, hour):
    mode = "emissions_prtr" if url == EMISSIONS else "residus_prtr"
    args = {"reqCode": "list", "prtrPeriodoReporte.prtrPerRepId": year,
            "tabActivo1": "true", "tabActivo2": "false", "tabActivo3": "false"}
    if province:
        args["listadoprovincias"] = PROVINCES[province]
    if substance:
        args["listadosustancias"] = substance
    source, _, body = _download(url, params=args, max_bytes=9_000_000, timeout=15)
    return source, _table_from_response(body, group, *TABLES[mode][group])


def lookup(mode, query, year, province, substance, group, offset, limit, town=None):
    hour = int(time()) // 3600
    endpoint = WASTE if mode == "residus_prtr" else EMISSIONS
    options, published, substances = _session_options(endpoint, hour)
    base = {"mode": mode, "font": SOURCES[mode], "registre_estatal": PRTR_ES,
            "anys_al_selector": published, "abast": "consulta_publica_prtr_cat_historica"}
    if mode == "opcions_prtr":
        results = [item for item in substances if not query or _key(query) in _key(item["nom"]) or query == item["codi"]]
        base["url_consulta"] = options
    else:
        year = year if year is not None else 2018
        base.update(any=year, provincia=province, agrupacio=group,
                    unitat="kg/any" if mode == "emissions_prtr" else "t/any")
        if year not in published:
            return {**base, "estat": "any_no_publicat", "resultats": [], "total": 0, "seguent": None}
        if substance and substance not in {item["codi"] for item in substances}:
            return {**base, "estat": "substancia_no_publicada", "resultats": [], "total": 0, "seguent": None}
        source, data = _reading(endpoint, year, province, substance, group, hour)
        base["url_consulta"] = source
        term, city = _key(query), _key(town)
        results = [row for row in data if (not city or city == _key(row.get("municipi")))
                   and (not term or term in _key(row.get("establiment") or row.get("substancia") or row.get("apartat"))
                        or query == row.get("id_prtr_arxiu"))]
    end = offset + limit
    return {**base, "estat": "resultats_publicats" if results else "sense_resultats",
            "resultats": results[offset:end], "total": len(results), "seguent": end if end < len(results) else None}
