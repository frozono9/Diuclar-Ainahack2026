"""Public resources and greenhouse-gas transport factors from the Catalan Climate Office."""
import re
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from io import BytesIO
from time import time
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from .discovery import _download, official_url
from .environmental_assessment import _get
from .text import fold, words

BASE = "https://canviclimatic.gencat.cat/ca/"
PROGRAMME = BASE + "ambits/mitigacio/acords_voluntaris/"
PARTICIPANTS = PROGRAMME + "Organitzacions-adherides-i-informes-anuals/"
REPORTS = PROGRAMME + "principals-dades-i-resultats-del-programa/analisi-dades/"
MEASURES = PROGRAMME + "recursos_per_reduir_emissions/exemple-de-mesures/"
GUIDE = BASE + "actua/guia_de_calcul_demissions_de_co2"
CALCULATOR = BASE + "actua/calculadora_demissions"
SOURCES = {"adherits": PARTICIPANTS, "balancos": REPORTS, "mesures": MEASURES, "guies": GUIDE,
           "calculadores": CALCULATOR, "fulls_factors": GUIDE, "factors_transport": GUIDE}
SHEETS = ("A1", "A2", "A3", "B1", "B2", "C", "D")
OFFICE_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
ASSETS = {".pdf", ".docx", ".xls", ".xlsm", ".xlsx", ".jpg", ".png", ".zip"}
YEAR = re.compile(r"\b(20\d{2})\b")


def _text(node):
    return " ".join(node.get_text(" ", strip=True).split())


def _main(url):
    source, page = _get(url)
    main = page.select_one("main")
    if main is None:
        raise ValueError("La font no ha retornat el cos de la pàgina.")
    return source, main


def _links(source, main):
    for link in main.select("a[href]"):
        url = urljoin(source, link["href"])
        if official_url(url):
            name = re.split(r"\s*\.?\s*\(?(?:Obre en una nova finestra|Obre en pestanya nova)\)?$", _text(link))[0]
            if name:
                yield url, name


def _documents(mode):
    source, main = _main(SOURCES[mode])
    entries = []
    sections = {tag["href"][1:]: int(_text(tag)) for tag in main.select("a[href^='#bloc']")
                if YEAR.fullmatch(_text(tag))} if mode == "balancos" else {}
    document_years = {}
    for identifier, published_year in sections.items():
        if panel := main.find(id=identifier):
            document_years.update(dict.fromkeys((url for url, _ in _links(source, panel)), published_year))
    for url, name in _links(source, main):
        suffix = urlsplit(url).path.lower().rsplit(".", 1)[-1]
        if "." + suffix not in ASSETS:
            continue
        years = YEAR.findall(name)
        year = document_years.get(url)
        if year is None and years and mode in {"calculadores", "balancos"}:
            year = int(years[0])
        entry = {"nom": name, "url": url, "format": suffix}
        if year is not None:
            entry["any_font"] = year
        if mode == "calculadores" and len(years) > 1:
            entry["versio_font"] = int(years[1])
        entries.append(entry)
    if mode == "balancos":
        anchor = next((tag for tag in main.select("a[href^='#']") if _text(tag) == "2025"), None)
        section = main.find(id=anchor["href"][1:]) if anchor else None
        if section and not any(record.get("any_font") == 2025 for record in entries):
            text = _text(section)
            if re.search(r"correu|sol·licit", text, re.I):
                entry = {"nom": "Balanç 2025", "any_font": 2025, "estat_font": "resum_public_informe_per_correu",
                         "url": urljoin(source, anchor["href"])}
                totals = re.search(r"total de (\d+) organitzacions adherides al Programa l.any (\d{4}).*?"
                                   r"disposem a (\d{1,2} de [\wç]+ de \d{4}).*?"
                                   r"inventari de l.any (\d{4}) validat de (\d+) organitzacions", text, re.I)
                emissions = re.search(r"emissions inscrites i validades.*?són de ([\d.]+) tCO\s*2\s*e", text, re.I)
                if totals:
                    entry.update(adherits=int(totals[1]), any_adherits=int(totals[2]), data_tall_font=totals[3],
                                 any_inventari=int(totals[4]), inventaris_validats=int(totals[5]))
                if emissions and totals:
                    entry["emissions_validades_tco2e"] = int(emissions[1].replace(".", ""))
                entries.insert(0, entry)
    return source, entries


def _xml(archive, name):
    if archive.getinfo(name).file_size > 4_000_000:
        raise ValueError("El full supera el límit de lectura.")
    return ET.fromstring(archive.read(name))


def _sheet_cells(root, strings):
    data = {}
    for cell in root.findall(".//m:sheetData/m:row/m:c", NS):
        value = cell.find("m:v", NS)
        if value is not None and value.text is not None:
            data[cell.get("r")] = strings[int(value.text)] if cell.get("t") == "s" else value.text
        elif text := cell.find("m:is/m:t", NS):
            data[cell.get("r")] = text.text
    for merged in root.findall(".//m:mergeCell", NS):
        match = re.fullmatch(r"([A-Z])(\d+):[A-Z](\d+)", merged.get("ref", ""))
        if match:
            col, start, end = match.groups()
            if 0 <= int(end) - int(start) <= 500 and (value := data.get(col + start)):
                for row in range(int(start) + 1, int(end) + 1):
                    data.setdefault(f"{col}{row}", value)
    return data


@lru_cache(maxsize=3)
def _workbook(hour):
    source, main = _main(GUIDE)
    documents = [(url, label) for url, label in _links(source, main)
                 if "annex 3.2" in fold(label) and url.lower().endswith(".xlsx")]
    if len(documents) != 1:
        raise ValueError("La guia no identifica un únic annex de factors.")
    url, label = documents[0]
    target, _, body = _download(url, max_bytes=2_000_000)
    with ZipFile(BytesIO(body)) as archive:
        strings = ["".join(item.itertext()) for item in _xml(archive, "xl/sharedStrings.xml")]
        workbook = _xml(archive, "xl/workbook.xml")
        rels = {child.get("Id"): child.get("Target") for child in _xml(archive, "xl/_rels/workbook.xml.rels")}
        source_sheets = [sheet.attrib for sheet in workbook.findall(".//m:sheet", NS)]
        sheets = {}
        for code in SHEETS:
            item = next(each for each in source_sheets if re.search(rf"(?:_|\s){code}(?:\s|$)", each["name"]))
            path = rels[item[f"{{{OFFICE_NS}}}id"]]
            if not re.fullmatch(r"worksheets/sheet\d+\.xml", path):
                raise ValueError("L’annex ha canviat la referència d’un full.")
            sheets[code] = (item["name"], _sheet_cells(_xml(archive, "xl/" + path), strings))
    return target, label, sheets


def _number(raw):
    try:
        decimal = Decimal(raw) if raw is not None else None
        return str(decimal) if decimal is not None and decimal.is_finite() else None
    except InvalidOperation:
        return None


def _point(column, label, row, km, unit):
    value = _number(row.get(column))
    if value is None:
        return None
    item = {"columna": column, "nom": " ".join(label.split()), "valor_font": value, "unitat_font": unit}
    if km is not None:
        divisor = 100 if unit == "kWh/100 km" else 1000
        result_unit = {"g CO2/km": "kg CO2", "g CO2eq/km": "kg CO2eq", "kWh/100 km": "kWh"}[unit]
        item.update(quantitat=str((Decimal(value) * Decimal(str(km)) / divisor).normalize()), unitat_resultat=result_unit)
    return item


def _sheet_records(code, cells, km):
    # Resolve inherited labels from the workbook's actual merges. Values are cached numeric cells only.
    indices = sorted({int(match[0]) for coordinate in cells if (match := re.search(r"\d+$", coordinate))})
    group = None
    conventions = {}
    entries = []
    for index in indices:
        row = {col: cells.get(f"{col}{index}") for col in "BCDEFG"}
        heading = row.get("B") or ""
        if code.startswith("A"):
            if re.search(r": Factors d.emissió", heading, re.I):
                group = heading.split(":", 1)[0]
                conventions = {}
                continue
            if heading in {"TECNOLOGIA", "TIPUS VEHICLE"}:
                conventions = {key: row[key] for key in "EFG" if row.get(key)}
                continue
            if not group or not conventions:
                continue
            dimensions = {"grup": group, "tipus_o_tecnologia": row["B"], "variant": row["C"], "subcategoria": row["D"]}
            unit = "g CO2/km" if code == "A1" else "g CO2eq/km"
        elif code.startswith("B"):
            if index <= 8:
                continue
            dimensions = {"vehicle": row["B"], "cilindrada": row["C"], "tecnologia": row["D"]}
            conventions = {"E": "CO2"} if code == "B1" else {"E": "CH4", "F": "N2O"}
            unit = "g CO2/km" if code == "B1" else "g CO2eq/km"
        elif code in {"C", "D"}:
            if index <= 6:
                continue
            dimensions = {"vehicle": row["B"], "categoria": row["C"]}
            if code == "D":
                if all(row.get(col) for col in "BCDE"):
                    label = " · ".join(" ".join(row[col].split()) for col in "BCD")
                    entries.append({"nom": label, **dimensions, "tecnologia": row["D"],
                                    "any_aplicacio_font": row["E"], "fila_font": index})
                continue
            conventions = {"D": "Consum elèctric mitjà"}
            unit = "kWh/100 km"
        values = [item for col, label in conventions.items() if (item := _point(col, label, row, km, unit))]
        if values and row.get("B"):
            clean = {key: " ".join(value.split()) for key, value in dimensions.items() if value}
            entries.append({"nom": " · ".join(dict.fromkeys(clean.values())),
                            "fila_font": index, **clean, "factors": values})
    return entries


def lookup(mode, query, year, sheet, km, offset, limit):
    metadata = {}
    if mode == "adherits":
        source, main = _main(PARTICIPANTS)
        portal = next(url for url, _ in _links(source, main)
                      if "/organitzacions-programa-acords-voluntaris/" in url)
        return {"mode": mode, "font": source, "estat": "consulta_client_no_verificada", "url": portal,
                "resultats": []}
    if mode in {"fulls_factors", "factors_transport"}:
        source, label, sheets = _workbook(int(time()) // 3600)
        metadata.update(annex=source, titol_annex=label)
        if mode == "fulls_factors":
            entries = [{"nom": name, "full": code, "url": source} for code, (name, _) in sheets.items()]
        else:
            name, cells = sheets[sheet]
            entries = _sheet_records(sheet, cells, km)
            if not entries:
                raise ValueError("El full no ha retornat factors llegibles.")
            metadata.update(full=sheet, nom_full=name, distancia_km=km)
        source = GUIDE
    else:
        source, entries = _documents(mode)
    terms = set(words(query or ""))
    entries = [row for row in entries if (year is None or row.get("any_font") == year)
               and terms <= set(words(row["nom"]))]
    return {"mode": mode, "font": source, **metadata, "estat": "resultats_publicats" if entries else "sense_resultats",
            "total": len(entries), "resultats": entries[offset:offset + limit],
            "seguent": offset + limit if offset + limit < len(entries) else None}


def arguments(question):
    text = fold(question)
    if re.search(r"\b(?:adherir|adherirse|adhesio|tramitar|comunicar|presentar|enviar|sollicitar|compensar)\b", text):
        return None
    programme = bool(re.search(r"\b(?:acords voluntaris|acuerdos voluntarios)\b", text))
    year = YEAR.search(text)
    quoted = re.search(r'["«]([^"»]{2,180})["»]', question)
    if re.search(r"\bcalculadora\b.*\b(?:geh|emissions|emisiones|occc)\b", text):
        return {"mode": "calculadores", **({"any": int(year[0])} if year else {})}
    if re.search(r"\b(?:factors? d.emissio|factores? de emision|consum electric)\b", text):
        sheet = re.search(r"\bfull\s+(a[123]|b[12]|c|d)\b", text)
        electric = re.search(r"\b(?:bicicleta|patinet|motocicleta|quadricicle|turisme|furgoneta|camio)\b", text)
        if sheet or (electric and "consum electric" in text):
            values = {"mode": "factors_transport", "full": sheet[1].upper() if sheet else "C"}
            if quoted:
                values["q"] = quoted[1]
            elif electric and values["full"] == "C":
                values["q"] = electric[0]
            if distance := re.search(r"\b(\d+(?:[.,]\d+)?)\s*km\b", text):
                if values["full"] != "D":
                    values["km"] = float(distance[1].replace(",", "."))
            return values
        if re.search(r"\b(?:transport|vehicles?|vehiculos?)\b", text):
            return {"mode": "fulls_factors"}
    if re.search(r"\bguia de calcul d.emissions\b|\bguia de calculo de emisiones\b", text):
        return {"mode": "guies", **({"q": quoted[1]} if quoted else {})}
    if programme and re.search(r"\b(?:organitzacions|organizaciones|adherits|adheridas|adherides|mapa|participants)\b", text):
        return {"mode": "adherits"}
    if programme and re.search(r"\b(?:balanc|balancos|balance|informe anual|infografia)\b", text):
        if quoted and "informe anual" in text:
            return {"mode": "adherits"}
        return {"mode": "balancos", **({"any": int(year[0])} if year else {})}
    if programme and re.search(r"\b(?:mesures|medidas|fitxes|fichas)\b", text):
        return {"mode": "mesures", **({"q": quoted[1]} if quoted else {})}
    return None
