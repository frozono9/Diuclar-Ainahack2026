"""Municipal data tasks, official source replay and outcome-based grading."""
import json
import re
from decimal import InvalidOperation
from pathlib import Path

from eval.bench.orchestrator import SAFE
from gencat.text import decimal_value, fold, words
from gencat.voz.frases import FALLBACK_DADES, FILLER
from gencat.voz.itn import to_digits

ROOT = Path(__file__).parent
SOURCE = "https://analisi.transparenciacatalunya.cat/d/69zu-w48s"
QUANTITY = re.compile(r"(?<![\d.,])([-−]?\d+(?:[.,]\d+)?)\s*(%|per (?:cent|100)\b|punts?(?: percentuals?)?\b)")
YEAR = re.compile(r"\b(?:19|20|21)\d{2}\b")
YEAR_AFTER_RATE = re.compile(r"\s*\**\s+(?:del? |el |l'any )((?:19|20|21)\d{2})\b")
PLACE_AFTER_RATE = re.compile(r"\s*\**\s+(?:a|de|per a)\s+")
RECORDED_FILLERS = {*FILLER.values(), "Un moment, ho consulto.", "Un momento, lo consulto."}
SENTENCE = re.compile(r"(?<=[.!?…])\s+|\n+")
NO_DATA = re.compile(
    r"\b(?:no (?:hi ha|tinc|te|tenen|consten?|he trobat|trobo|s'han publicat|disposo|inclou\w*|apareix\w*|"
    r"existeix\w*|ha publicat|figura\w*|disposem)|sense)\b[^.!?]*\b(?:dad(?:a|es)|registres?|"
    r"publica\w*|percentatges?)\b|\b(?:dad(?:a|es)|registres?)\b[^.!?]*\bno (?:disponibles?|publica\w*)"
)
LIMIT = {
    "clarify": re.compile(r"\b(?:quin any|(?:indic\w*|digues\w*|em falta|em cal|necessito saber)[^.!?]*l'any)\b"),
    "missing": NO_DATA,
    "outside": re.compile(
        r"\b(?:nomes|unicament)\b[^.!?]*\brecollida selectiva\b|"
        r"\b(?:no (?:la |el |ho |et |te'n )?puc|no tinc|no disposo)\b[^.!?]*\b(?:consult\w*|dades|acces)\b"
    ),
}
FALLBACKS = {fold(phrase.split(".")[0]) for phrase in (*SAFE.values(), *FALLBACK_DADES.values())}
NEGATED = re.compile(r"\b(?:no|tampoc|mai)\b")
OTHER_INDICATOR = re.compile(r"\b(?:taxa d'atur|desocupacio|renda|poblacio)\b")
BELOW = {"per sota de", "menys que", "mes baix que", "inferior a"}
DIRECTION = re.compile(r"\b(supera|per sobre de|mes que|mes alt que|superior a|" + "|".join(sorted(BELOW)) + r")\b")


class UnrecordedLookup(RuntimeError):
    """The replay has no evidence for this source request."""


def load_tasks():
    return json.loads((ROOT / "tasks.json").read_text())


def load_fixture():
    return json.loads((ROOT / "residus-arc.json").read_text())


def replay(fixture):
    """Replay only captured source results at the same boundary used in production."""
    indexed = {(fold(row["municipi"]), int(row["any"])): row for row in fixture["rows"]}
    empty = {(fold(city), int(year)) for city, year in fixture["empty"]}
    options = {tuple(words(city)): alternatives for city, alternatives in fixture.get("municipality_options", {}).items()}

    def lookup(mode, query, municipality, county, postcode, code, year, language, offset, limit):
        key = fold(municipality), year
        if key in indexed:
            return {"estat": "resultats_publicats", "resultats": [indexed[key]]}
        if key in empty:
            return {"estat": "sense_registres_publicats", "resultats": []}
        if (name := tuple(words(municipality))) in options:
            return {"estat": "cal_municipi", "opcions": options[name], "resultats": []}
        raise UnrecordedLookup(f"Unrecorded source lookup: {municipality}, {year}")

    return lookup


def _rows(events):
    return {_row_key(row["municipi"], row["any"], row.get("percentatge") or row.get("estat"))
            for event in events for row in event["resultats"]}


def _row_key(city, year, value):
    try:
        value = decimal_value(value)
    except (InvalidOperation, AttributeError):
        pass
    return fold(city), int(year), value


def _claims(sentences, known_rows, year):
    cities = {city for city, _, _ in known_rows}
    found, doubtful = set(), False
    city_name = re.compile(r"\b(?:" + "|".join(map(re.escape, sorted(cities, key=len, reverse=True))) + r")\b")
    for sentence in sentences:
        rates = [match for match in QUANTITY.finditer(sentence) if not match[2].startswith("punt")]
        names = list(city_name.finditer(sentence))
        for index, match in enumerate(rates):
            start = rates[index - 1].end() if index else 0
            before = [name for name in names if start <= name.end() <= match.start()]
            end = rates[index + 1].start() if index + 1 < len(rates) else len(sentence)
            after = [name for name in names if match.end() <= name.start() < end]
            if after and PLACE_AFTER_RATE.fullmatch(sentence[match.end():after[0].start()]):
                city = after[0]
            else:
                city = before[-1] if before else after[0] if after else names[0] if len(names) == 1 else None
            if city is None:
                doubtful = True
                continue
            clause = sentence[min(start if index == 0 else city.start(), match.start()):max(city.end(), match.end())]
            following_year = YEAR_AFTER_RATE.match(sentence, match.end())
            preceding_years = YEAR.findall(sentence[start:match.start()])
            sentence_years = set(YEAR.findall(sentence))
            if following_year:
                row_year = int(following_year[1])
            elif preceding_years:
                row_year = int(preceding_years[-1])
            else:
                row_year = int(next(iter(sentence_years))) if len(sentence_years) == 1 else year
            value = decimal_value(match[1])
            row = (city[0], row_year, value)
            if NEGATED.search(clause) or OTHER_INDICATOR.search(sentence) or row not in known_rows:
                return False, found
            found.add(row)
    return (None if doubtful else True), found


def _direction_ok(sentences, cities, highest):
    names = re.compile(r"\b(?:" + "|".join(map(re.escape, sorted(cities))) + r")\b")
    for sentence in sentences:
        comparison = DIRECTION.search(sentence)
        favoured = re.search(r"\ba favor de\s+([\w '-]+?)(?:[.,!?]|$)", sentence)
        if favoured and not favoured[1].strip().endswith(highest):
            return False
        if comparison:
            is_below = comparison[0] in BELOW
            side = sentence[comparison.end():] if is_below else sentence[:comparison.start()]
            mentions = names.findall(side)
            if not mentions or (mentions[0] if is_below else mentions[-1]) != highest:
                return False
    return True


def grade(expected, events, spoken, previous=()):
    """Check console effects and the spoken outcome. None requests blind review."""
    kind = expected["kind"]
    wanted = {_row_key(*row) for row in expected.get("rows", [])}
    rows = _rows(events)
    sentences = [fold(s.strip()).replace("’", "'") for s in SENTENCE.split(spoken)
                 if s.strip() and s.strip() not in RECORDED_FILLERS]
    text = " ".join(sentences)
    checks = {
        "console_rows": rows == wanted,
        "source": (not wanted or bool(events)) and all(ev.get("font") == SOURCE for ev in events),
        "usable_answer": bool(text) and not any(line in text for line in FALLBACKS)
        and not re.search(r'[{]\s*["\']|\bfunction=|</?tool_call', text),
    }
    if kind in {"rate", "difference"}:
        old_rows = _rows(previous)
        cities = {city for city, _, _ in wanted}
        year = next(iter(wanted))[1]
        previous_years = {old_year for _, old_year, _ in old_rows}
        checks["spoken_year"] = str(year) in YEAR.findall(text) or (
            previous_years == {year} and bool(re.search(r"\b(?:mateix any|mateix periode|aquell any)\b", text))
        )
        checks["no_wrong_year"] = {int(value) for value in YEAR.findall(text)} <= {year, *previous_years}
        spoken_cities = {city for city in cities if re.search(r"\b" + re.escape(city) + r"\b", text)}
        checks["spoken_municipality"] = spoken_cities == cities
        claims_ok, claims = _claims(sentences, wanted | old_rows, year)
        known_rates = {row[2] for row in wanted | old_rows}
        quantities = list(QUANTITY.finditer(text))
        difference = decimal_value(expected["difference"]) if kind == "difference" else None
        checks["no_unsupported_quantities"] = all(
            decimal_value(match[1]) == difference if match[2].startswith("punt")
            else decimal_value(match[1]) in known_rates for match in QUANTITY.finditer(to_digits(text)))
        checks["spoken_attribution"] = claims_ok
        checks["no_false_missing"] = not NO_DATA.search(text)
        if kind == "rate":
            value = next(iter(wanted))[2]
            # An isolated previously supported number without a unit needs a listener's judgement.
            bare_value = not quantities and any(decimal_value(v) == value for v in re.findall(r"\d+(?:[.,]\d+)?", text))
            checks["spoken_value"] = True if wanted <= claims else None if bare_value or claims_ok is None else False
        else:
            points = [s for s in sentences if any(m[2].startswith("punt") and decimal_value(m[1]) == difference
                                                 for m in QUANTITY.finditer(s))]
            checks["spoken_value"] = bool(points) and not any(NEGATED.search(s) for s in points)
            highest = max(wanted, key=lambda row: row[2])[0]
            checks["comparison_direction"] = _direction_ok(sentences, cities, highest)
            checks["console_difference"] = any(
                decimal_value(ev["diferencia_punts_percentuals"]) == difference
                for ev in events if ev.get("diferencia_punts_percentuals") is not None)
    else:
        checks["no_unsupported_quantities"] = not QUANTITY.search(to_digits(text))
        checks["no_false_equality"] = not re.search(r"\b(?:mateix percentatge|percentatges? iguals?|sense diferencia)\b", text)
        checks["spoken_limit"] = True if LIMIT[kind].search(text) else None
        if kind == "missing":
            absence_claims = [re.split(r"[,;]\s*(?:pero|vols|si vols|puc)\b", s, maxsplit=1)[0]
                              for s in sentences if NO_DATA.search(s)]
            checks["no_wrong_year"] = {int(value) for value in YEAR.findall(" ".join(absence_claims))} <= {
                year for _, year, _ in wanted
            }
    return checks


def verdict(checks):
    if False in checks.values():
        return "fail"
    if None in checks.values():
        return "needs_review"
    return "pass"
