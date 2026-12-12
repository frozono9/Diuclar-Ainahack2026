"""Municipal data available to one Digui call in the Aina Hack challenge."""
import asyncio
import json
import re
import time
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Annotated

import httpx
from mcp.types import CallToolResult, ListToolsResult, Tool, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from gencat import waste
from gencat.discovery import _download
from gencat.local_gov import _names, snapshot
from gencat.text import fold, words
from gencat.voz.frases import MUNICIPAL_CLARIFY

TOOL_NAME = "consultar_recollida_selectiva"
FONT = waste.SOURCES["estadistiques"]
PROMPT = """Ets Digui, un assistent de veu en català per analitzar dades obertes municipals.
El conjunt disponible és el percentatge de recollida selectiva dels residus municipals.
Per buscar un valor o comparar municipis, crida consultar_recollida_selectiva abans de respondre.
La primera consulta necessita municipi i any. Passa a l'eina els camps que la persona hagi donat.
Si l'eina retorna cal_aclarir, pregunta només pels camps que falten.
En un seguiment, conserva el municipi o l'any que el ciutadà no canviï. Per exemple, després de consultar
Barcelona el 2024, «I a Badalona?» demana només municipis=["Badalona"] i manté el 2024.
Per comparar dos municipis, demana'ls junts a l'eina. Si et demanen una diferència, usa els punts percentuals
que retorna l'eina. No calculis ni arrodoneixis percentatges. Digues el municipi, l'any i la xifra amb dígits
i coma decimal. Fes frases curtes que sonin bé al telèfon. Esmenta l'Agència de Residus de Catalunya
com a font de les dades, sense llegir l'URL en veu alta. Si falta una dada, explica què falta.
Si et demanen un altre indicador, explica quin indicador pots consultar. No demanis dades personals."""

def is_collection_question(text):
    question = fold(text)
    return any(term in question for term in ("recollida selectiva", "recogida selectiva", "reciclatge", "reciclaje"))


Municipi = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class Consulta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    municipis: list[Municipi] | None = Field(default=None, min_length=1, max_length=3,
                                            description="Municipis a consultar. Omet per repetir els del torn anterior.")
    any: int | None = Field(default=None, ge=1900, le=2200,
                           description="Any de les dades. Omet per repetir l'any del torn anterior.")


LISTING = ListToolsResult(tools=[Tool(
    name=TOOL_NAME,
    description=("Consulta el percentatge oficial de recollida selectiva de fins a tres municipis de Catalunya. "
                 "Amb dos resultats, retorna també la diferència en punts percentuals."),
    inputSchema=Consulta.model_json_schema(),
    annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
)])


_YEAR = r"(?:(?:el|en|any|l any|de l any|ano|el ano|del ano|de|del) )?\d{4}"
_YEAR_ONLY = re.compile(rf"(?:(?:i|y) )?{_YEAR}")
_YEAR_END = re.compile(rf" {_YEAR}$")
_PLACE_PREFIX = re.compile(
    r"^(?:(?:i|y) )?(?:"
    r".*?\b(?:entre|va fer|va tenir|va registrar|tuvo|registro) "
    r"|.*?\b(?:recollida selectiva|recogida selectiva)(?: de residus municipals| de residuos municipales)? "
    r"(?:a|al|en|de|d) "
    r"|(?:a|al|en|de|d) )?"
)
_PLACE_SEPARATOR = re.compile(r" (?:i|y|amb|con) ")


@lru_cache(maxsize=1)
def _official_names():
    names = {}
    for row in snapshot()["ens"]:
        if row["tipus"] == "ajuntament" and (name := row.get("municipi")):
            for alias in _names(name):
                names.setdefault(" ".join(words(alias)), set()).add(name)
    return names


def _place_lists(text, names, remaining=3):
    """Consume the whole place phrase, including names with a conjunction in them."""
    for name in names.get(text, ()):
        yield (name,)
    if remaining > 1:
        for separator in _PLACE_SEPARATOR.finditer(text):
            for name in names.get(text[:separator.start()], ()):
                for tail in _place_lists(text[separator.end():], names, remaining - 1):
                    yield (name, *tail)


def _municipalities_from_question(question):
    """Return None to inherit on a year-only turn, or an empty list to ask for the place."""
    text = re.sub(r" (?:si us plau|sisplau|por favor)$", "", " ".join(words(question)))
    if _YEAR_ONLY.fullmatch(text):
        return None
    places = _PLACE_PREFIX.sub("", _YEAR_END.sub("", text), count=1)
    matches = set(_place_lists(places, _official_names()))
    return list(matches.pop()) if len(matches) == 1 else []


def _read(municipi, year):
    try:
        published = waste.lookup("estadistiques", None, municipi, None, None, None, year, "ca", 0, 1)
    except (httpx.HTTPError, OSError, ValueError):
        return {"municipi": municipi, "any": year, "estat": "font_no_disponible"}, False
    rows = published["resultats"]
    if not rows:
        return {"municipi": municipi, "any": year, "estat": published["estat"],
                **({"opcions": published["opcions"]} if published.get("opcions") else {})}, False
    name = rows[0].get("municipi")
    row = _published_row(rows[0], municipi, year)
    return row, "percentatge" in row and isinstance(name, str) and bool(name.strip())


def _published_row(row, municipi, year):
    canonical_name = row.get("municipi") or municipi
    try:
        percentatge = Decimal(str(row["r_s_r_m_total"]))
        if str(row.get("any")) != str(year) or not percentatge.is_finite() or not 0 <= percentatge <= 100:
            raise InvalidOperation
    except (KeyError, TypeError, InvalidOperation):
        return {"municipi": canonical_name, "any": year, "estat": "sense_registres_publicats"}
    return {"municipi": canonical_name, "any": year, "percentatge": format(percentatge, "f")}


def spoken_rows(entry, text, question, idioma):
    """Speak published rows and ask for an unresolved municipality directly."""
    if entry["name"] != TOOL_NAME or not entry["ok"]:
        return []
    data = json.loads(text)
    es = idioma == "es"
    if data.get("estat") == "cal_aclarir" and "municipis" in data["falta"]:
        lines = MUNICIPAL_CLARIFY["municipis_i_any" if "any" in data["falta"] else "municipis"]
        return [lines.get(idioma, lines["ca"])]
    rows = data.get("resultats", [])
    if not rows or not all("percentatge" in row for row in rows):
        return []
    lines = []
    difference = data.get("diferencia_punts_percentuals")
    if difference is not None:
        places = (" y " if es else " i ").join(r["municipi"] for r in rows)
        amount = difference.replace(".", ",")
        year = rows[0]["any"]
        lines.append(f"En {year}, la diferencia entre {places} es de {amount} puntos porcentuales." if es
                     else f"El {year}, la diferència entre {places} és de {amount} punts percentuals.")
    if difference is None or "difer" not in question.casefold():
        for row in rows:
            city, year, rate = row["municipi"], row["any"], row["percentatge"].replace(".", ",")
            lines.append(f"En {city}, en {year}, un {rate} %." if es else f"A {city}, el {year}, un {rate} %.")
    lines.append("La fuente es la Agència de Residus de Catalunya." if es else
                 "La font és l'Agència de Residus de Catalunya.")
    return lines


class PublishedRates:
    """Recent public ARC rows, shared by live calls. Every miss uses the regular municipal lookup."""

    def __init__(self):
        self.rows = {}
        self.updated = 0

    def refresh(self):
        _, _, raw = _download(waste.STATS_API, params={"$select": "municipi,any,r_s_r_m_total",
                              "$order": "any DESC,municipi,:id", "$limit": 2000}, timeout=5)
        rows = {}
        records = json.loads(raw)
        partial = records[-1]["any"] if len(records) == 2000 else None
        for record in records:
            if record["any"] == partial:
                continue
            city, year = record["municipi"], int(record["any"])
            key = (fold(city), year)
            row = _published_row(record, city, year)
            # Duplicate or accent-folded names need the full code-based lookup.
            rows[key] = row if "percentatge" in row and key not in rows else None
        if not any(rows.values()):
            raise ValueError("ARC returned no usable municipal rates")
        self.rows, self.updated = rows, time.monotonic()

    def fresh_rows(self):
        return self.rows if time.monotonic() - self.updated < 900 else {}

    def get(self, city, year):
        return self.fresh_rows().get((fold(city), year))


class MunicipalDataSession:
    """A read-only tool session. Omitted filters use the previous lookup in this call."""

    def __init__(self, on_data=None, published=None):
        self.municipis = []
        self.any = None
        self.on_data = on_data
        self.published = published
        self.recent_rows = {}
        self._verified_result = None
        self._question = None

    def start_turn(self, question):
        self._question = question

    def is_verified_result(self, text):
        # Compare with this session's latest tool result, outside the model/console payload.
        return self._verified_result is not None and json.loads(text) == self._verified_result

    async def _row(self, municipi, year):
        if self.published and (row := self.published.get(municipi, year)):
            return row.copy(), True
        now = time.monotonic()
        self.recent_rows = {k: v for k, v in self.recent_rows.items() if now - v[0] < 120}
        key = (municipi.casefold(), year)
        if key in self.recent_rows:
            _, row, verified = self.recent_rows[key]
            return row.copy(), verified
        row, verified = await asyncio.to_thread(_read, municipi, year)
        if "percentatge" in row:
            self.recent_rows[key] = (time.monotonic(), row.copy(), verified)
        return row, verified

    async def call_tool(self, name, args):
        self._verified_result = None
        if name != TOOL_NAME:
            return CallToolResult(content=[], isError=True, structuredContent={"error": "EINA_DESCONEGUDA"})
        try:
            consulta = Consulta.model_validate(args)
        except ValidationError:
            return CallToolResult(content=[], isError=True, structuredContent={
                "error": "ARGS_INVALIDS", "missatge": "Indica fins a tres municipis i un any."})
        municipis = consulta.municipis
        if municipis is None and self._question is not None:
            municipis = _municipalities_from_question(self._question)
        municipis = list(dict.fromkeys(self.municipis if municipis is None else municipis))
        year = consulta.any if consulta.any is not None else self.any
        self.municipis, self.any = municipis, year
        if not municipis or year is None:
            falta = [camp for camp, valor in (("municipis", municipis), ("any", year)) if not valor]
            return CallToolResult(content=[], structuredContent={"estat": "cal_aclarir", "falta": falta})

        results = await asyncio.gather(*(self._row(municipi, year) for municipi in municipis))
        rows = [row for row, _ in results]
        result = {"indicador": "Recollida selectiva de residus municipals", "font": FONT, "resultats": rows}
        if len(rows) == 2 and all("percentatge" in row for row in rows):
            first, second = rows
            difference = abs(Decimal(first["percentatge"]) - Decimal(second["percentatge"]))
            result["diferencia_punts_percentuals"] = format(difference, "f")
        if self.on_data is not None:
            self.on_data(result)
        if all(verified for _, verified in results):
            self._verified_result = result
        return CallToolResult(content=[], structuredContent=result)
