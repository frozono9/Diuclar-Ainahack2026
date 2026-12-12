"""Read accreditation marks from the current published RECMA register tables."""
import re

COLUMN_RULES = {
    "EC-PCA": {"NS": "NS", "NV": "NV", "QE": "QE", "QT": "QT"},
    "EC-A": {code: code for code in "ABCDEF"},
    "EC-AIG": {code: code for code in ("PMR", "PMF", "PMM", "PMS", "MDC")},
    "LA-AIG": {code: code for code in ("LAR", "LAE-A", "LAE-L", "LAC-C", "LAC-M", "LAS-S", "LAS-B", "LAB")},
    "EC-SOL": {"I": r"Investigació \(I\)", "AQR": r"riscos \(AQR\)", "PD": r"\(PD\)"},
    "EC-PCAA": {"IND-1": "Nivell 1", "IND-2": "Nivell 2", "GRE-1": "Nivell 1", "GRE-2": "Nivell 2",
                "MIN": "MIN", "RAM": "RAM", "SER": "SER", "DEI": "DEI", "LLUM": "llum", "SANDACH": "sandach"},
}
NUMBERED_SECTORS = {"V-EMAS", "V-PCAA", "V-GEH"}
ANNEX_ONLY = {"LA-A", "LA-RES"}
WATER_SUBFIELDS = ("PMF-SUP", "PMF-SUB", "PMF-COS", "PMM-SUP", "PMM-SUB", "PMM-COS")
SCOPES = {**{key: tuple(rule) for key, rule in COLUMN_RULES.items()},
          "A-PCA": tuple(COLUMN_RULES["EC-PCA"]), "EC-RES": ("GRE", "DC", "MOS", "MOS-DC")}
SCOPES["EC-AIG"] += WATER_SUBFIELDS
ACOUSTIC_LABELS = {"NS": "Mesurament de nivells sonors", "NV": "Mesurament de nivells de vibracions",
                   "QE": "Mesurament de la qualitat acústica de l’edificació",
                   "QT": "Avaluació de la qualitat acústica del territori"}
LABELS = {"EC-PCA": ACOUSTIC_LABELS, "A-PCA": ACOUSTIC_LABELS,
          "LA-AIG": {"LAR": "Aigües residuals dels establiments", "LAE-A": "Aigües residuals de depuradora",
                     "LAE-L": "Llots de depuradora", "LAC-C": "Aigües continentals", "LAC-M": "Aigües marines",
                     "LAS-S": "Sediments", "LAS-B": "Biota", "LAB": "Paràmetres biològics aquàtics"},
          "EC-SOL": {"I": "Investigació", "AQR": "Anàlisi quantitativa de riscos", "PD": "Projectes de descontaminació"}}
NEGATIVE = {"SUSPENSIÓ": "suspensio", "SUSPE": "suspensio", "PÈRDUA": "perdua", "RENÚNCIA": "renuncia"}
MARK = re.compile(r"(?<!\S)(?:X|SUSPENSIÓ|SUSPE|PÈRDUA|RENÚNCIA)(?!\S)")
WATER_TOKEN = re.compile(r"\b(PM[FM]-(?:SUP|SUB|COS))\s*:|\b(HABILITADA|SUSPENSIÓ|PÈRDUA|RENÚNCIA)\b")
NUMERIC = re.compile(r"\d{1,2}(?:\.\d{1,2}|[ABC])?")
LETTERS = re.compile(r"\b[A-F]\b")


def available(sector, code):
    if sector in NUMBERED_SECTORS:
        return bool(NUMERIC.fullmatch(code))
    return code in SCOPES.get(sector, ())


def options(sector):
    if sector in NUMBERED_SECTORS:
        return {"format": "codi_numeric_del_registre"}
    if sector in ANNEX_ONLY:
        return {"format": "camps_a_l_annex"}
    return {"camps": list(SCOPES.get(sector, ()))}


def label(sector, code):
    return LABELS.get(sector, {}).get(code, code)


def _find_columns(sector, header):
    rules = COLUMN_RULES["EC-PCA" if sector == "A-PCA" else sector]
    if sector == "EC-A":
        letters = re.compile(r"\bA\s+B\s+C\s+D\s+E\s+F\s*$")
        return next(({match[0]: match.start() + 0.5 for match in LETTERS.finditer(line, pos.start())}
                     for line in header if (pos := letters.search(line))), {})
    centres = {}
    counts = {}
    for code, label in rules.items():
        matches = [(line, match) for line in header
                   for match in re.finditer(r"(?<!\w)" + label + r"(?!\w)", line)
                   if match.start() > 100]
        index = counts.get(label, 0)
        if index >= len(matches):
            return {}
        _, match = matches[index]
        counts[label] = index + 1
        if sector == "EC-SOL":
            related = re.search(r"Anàlisi" if code == "AQR" else r"Projectes de" if code == "PD" else r"Investigació",
                                "\n".join(header))
            if not related:
                return {}
        centres[code] = match.start() + len(match[0]) / 2
    return centres


def _nearest(centres, position):
    field = min(centres, key=lambda key: abs(centres[key] - position))
    if abs(centres[field] - position) <= 8:
        return field
    return None


def _positive_and_negative(fields):
    matched = sorted(code for code, state in fields.items() if state == "marcat")
    issues = {code: state for code, state in fields.items() if state != "marcat"}
    return {"estat_lectura_camps": "llegit", "camps_marcats_font": matched, "limitacions_camps_font": issues}


def _water_status(lines, centres, fields):
    # An EC-AIG cell can name several subfields on successive lines. Keep each column's running label.
    current = {}
    for line in lines:
        for token in WATER_TOKEN.finditer(line):
            field = _nearest(centres, token.start() + len(token[0]) / 2)
            if field not in {"PMF", "PMM"}:
                continue
            if (subfield := token[1]) and subfield.startswith(field + "-"):
                current[field] = subfield
                fields[field] = "subcamps_especificats"
            elif token[2] and field in current:
                fields[current.pop(field)] = NEGATIVE.get(token[2], "marcat")


def _marked(sector, header, lines):
    centres = _find_columns(sector, header)
    if not centres:
        return {"estat_lectura_camps": "columnes_no_verificades"}
    fields = {}
    for line in lines:
        for mark in MARK.finditer(line):
            centre = mark.start() + len(mark[0]) / 2
            if centre < min(centres.values()) - 8:
                continue
            if not (field := _nearest(centres, centre)):
                return {"estat_lectura_camps": "marca_no_atribuida"}
            state = NEGATIVE.get(mark[0], "marcat")
            if field in fields and fields[field] != state:
                fields[field] = "marques_en_conflicte"
            else:
                fields[field] = state
    if sector == "EC-AIG":
        _water_status(lines, centres, fields)
    return _positive_and_negative(fields)


def _numbered(header, lines, edition_end):
    start = next((match.start() for line in header if (match := re.search(r"CAMPS? D.ACTUACIÓ HABILITATS", line))), None)
    if start is None:
        return {"estat_lectura_camps": "columnes_no_verificades"}
    left = edition_end + 7
    value = " ".join(line[left:].strip() for line in lines if line[left:].strip())
    value = re.sub(r"(?<=\d)\.\s+(?=\d)", ".", value)
    if value == "SUSPENSIÓ":
        return {**_positive_and_negative({}), "limitacio_general_font": "suspensio_general"}
    tokens = [part.strip().rstrip(".").upper() for part in value.split(",") if part.strip()]
    if not tokens or not all(NUMERIC.fullmatch(token) for token in tokens):
        return {"estat_lectura_camps": "codis_no_verificats"}
    return _positive_and_negative(dict.fromkeys(tokens, "marcat"))


def read_fields(sector, header, lines, edition_end):
    if sector in COLUMN_RULES or sector == "A-PCA":
        return _marked(sector, header, lines)
    if sector in NUMBERED_SECTORS:
        return _numbered(header, lines, edition_end)
    return {"estat_lectura_camps": "a_l_annex_tecnic"}


def field_status(record, code):
    if record.get("estat_font") == "nomes_avis_publicat":
        return "nomes_avis_publicat"
    if value := record.get("limitacions_camps_font", {}).get(code):
        return value
    if value := record.get("limitacio_general_font"):
        return value
    if code in record.get("camps_marcats_font", []):
        return "marcat"
    if record.get("sector") == "EC-AIG" and code in WATER_SUBFIELDS:
        parent = code.split("-", 1)[0]
        restriction = record.get("limitacions_camps_font", {}).get(parent)
        if restriction in {"suspensio", "perdua", "renuncia"}:
            for item in record.get("avisos_font", []):
                notice = item["nota"].upper()
                if re.search(rf"(?<![\w-]){code}(?![\w-])", notice) and any(
                        NEGATIVE.get(mark[0]) == restriction for mark in MARK.finditer(notice)):
                    return restriction
            return "subcamp_no_desglossat"
        if (restriction == "subcamps_especificats" or parent in record.get("camps_marcats_font", [])):
            return "subcamp_no_desglossat"
    return "sense_marca" if record.get("estat_lectura_camps") == "llegit" else "no_verificat"
