"""Data behind the phone MCP: snapshot, curated procedures, form validation, offices, silence and slots.

Everything is read from the frozen snapshot and `data/curat`, never from the web, so it runs on an
offline GPU node. Only the standard library and `gencat.catalog`/`gencat.text` are used here.
"""
import datetime as dt
import hashlib
import json
import logging
import math
import os
import pathlib
import re
from collections import defaultdict
from difflib import get_close_matches

from .catalog import BUILD, DATA, build_tramit
from .text import clip, fold, repair, terms, words

log = logging.getLogger(__name__)

CURAT = DATA / "curat"
FIXTURES = DATA / "fixtures" / "telefon"
LLICENCIA = "Llicència oberta d'ús d'informació - Catalunya"
DATASET_TRAMITS, DATASET_EQUIPAMENTS, DATASET_PROCEDIMENTS = "mpt8-vn6c", "8gmd-gz7i", "9p3b-4s2k"
CATALUNYA_CP = ("08", "17", "25", "43")
DNI_LLETRES = "TRWAGMYFPDXBNJZSQVHLCKE"
# Festius generals a Catalunya (calendari laboral 2026 i 2027); les cites no hi cauen.
FESTIUS = {
    "2026-01-01", "2026-01-06", "2026-04-03", "2026-04-06", "2026-05-01", "2026-06-24", "2026-08-15",
    "2026-09-11", "2026-10-12", "2026-11-01", "2026-12-06", "2026-12-08", "2026-12-25", "2026-12-26",
    "2027-01-01", "2027-01-06", "2027-03-26", "2027-03-29", "2027-05-01", "2027-06-24", "2027-08-15",
    "2027-09-11", "2027-10-12", "2027-11-01", "2027-12-06", "2027-12-08", "2027-12-25", "2027-12-26",
}
FRANJA_INICI, FRANJA_FI, FRANJA_MINUTS = 9 * 60, 14 * 60, 20
FRANJA_LLIURE = 0.3        # proportion of free 20-minute slots in a normal office
FRANGES_PER_DIA = 2        # spread the ≤5 offered slots over several days
DIES_CERCA = 30            # how far ahead disponibilitat_cita looks
TIPUS_OFICINA = {
    "treball": ("Treball|Oficines de treball",),
    "oac": ("Administració pública|Oficines d'atenció ciutadana", "Punts d'atenció ciutadana",
            "Oficines de Benestar Social i Família"),
    "registre": ("Registres|Oficines de la Generalitat",),
}
ARTICLES = {"el", "la", "els", "les", "l"}


# --------------------------------------------------------------------------- snapshot

def catalogue_snapshot_date():
    path = BUILD / "catalog.json"
    if not path.exists():
        return None
    with path.open("rb") as fh:  # the date is in the first bytes; avoid parsing 18 MB twice
        head = fh.read(200).decode("utf-8", "ignore")
    match = re.search(r'"snapshot":\s*"([0-9-]+)"', head)
    return match.group(1) if match else None


def snapshot_dir():
    """`MCP_SNAPSHOT` (a path, `snapshot-YYYY-MM-DD` or a date) or the snapshot the catalogue was built from."""
    chosen = os.environ.get("MCP_SNAPSHOT")
    if chosen:
        path = pathlib.Path(chosen)
        if not path.is_absolute() and not path.exists():
            name = chosen if chosen.startswith("snapshot-") else f"snapshot-{chosen}"
            path = DATA / name
        return path
    date = catalogue_snapshot_date()
    if date and (DATA / f"snapshot-{date}").exists():
        return DATA / f"snapshot-{date}"
    snaps = sorted(DATA.glob("snapshot-*/manifest.json"))
    if not snaps:
        raise SystemExit("No hi ha cap snapshot a data/: executa python -m gencat.snapshot.")
    return snaps[-1].parent


class Snapshot:
    def __init__(self, path=None):
        self.path = pathlib.Path(path or snapshot_dir())
        raw = (self.path / "manifest.json").read_bytes()
        self.manifest = json.loads(raw)
        self.date = self.manifest["date"]
        self.sha256 = hashlib.sha256(raw).hexdigest()
        self.verificats = {}

    def load(self, dataset):
        name = f"{dataset}.json"
        raw = (self.path / name).read_bytes()
        expected = self.manifest.get("files", {}).get(name, {}).get("sha256")
        actual = hashlib.sha256(raw).hexdigest()
        self.verificats[name] = expected == actual
        if expected and expected != actual:
            log.warning("%s: sha256 %s no coincideix amb el manifest (%s)", name, actual[:12], expected[:12])
        return json.loads(raw)

    def health(self):
        return {"data": self.date, "sha256": self.sha256, "directori": self.path.name,
                "fitxers": {n: f.get("sha256") for n, f in self.manifest.get("files", {}).items()},
                "verificats": self.verificats}


def font(dataset, snapshot_date):
    return {"dataset": dataset, "data_snapshot": snapshot_date, "llicencia": LLICENCIA}


# --------------------------------------------------------------------------- curated procedures

def load_curated():
    out = {}
    for path in sorted(CURAT.glob("*.json")):
        record = json.loads(path.read_text())
        out[record["id"]] = record
    return out


def tr(value, idioma):
    """Pick a language from a {ca, es} dict; plain strings pass through."""
    if isinstance(value, dict):
        return value.get(idioma) or value.get("ca")
    return value


# --------------------------------------------------------------------------- Spanish catalogue

def load_spanish(snapshot, today):
    """Spanish fitxes (same shape as catalog.json), cached in data/build/catalog-es.json."""
    path = BUILD / "catalog-es.json"
    if path.exists():
        data = json.loads(path.read_text())
        if data.get("snapshot") == snapshot.date:
            return data["fitxes"]
    source = snapshot.path / f"{DATASET_TRAMITS}.json"
    if not source.exists():
        log.warning("Sense %s: les respostes en castellà faran servir el text en català.", source)
        return {}
    groups = defaultdict(list)
    for row in json.loads(source.read_bytes()):
        if row.get("idioma") == "es":
            groups[row["id"]].append(row)
    fitxes = {}
    for tid, rows in groups.items():
        f = build_tramit(rows, today)
        fitxes[tid] = {"titol": f["titol"], "que_es": f["que_es"], "modalitats": f["modalitats"]}
    BUILD.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"snapshot": snapshot.date, "fitxes": fitxes}, ensure_ascii=False))
    tmp.replace(path)
    return fitxes


# --------------------------------------------------------------------------- silence (9p3b + ficha)

POSITIU = re.compile(r"(aprovad|acceptat|estimad|favorable|aprobad|aceptad)")
NEGATIU = re.compile(r"(denegad|desestimad|rebutjad|desfavorable|rechazad)")
SILENCI_FRASE = re.compile(r"[^.]*\b(vol dir que|s'entén|s'entendrà|pots considerar|significa que|se entiende|"
                           r"puedes considerar|silenci|silencio)\b[^.]*\.", re.IGNORECASE)


class Procediments:
    """9p3b-4s2k: one row per procediment × modalitat × campaign year, keyed by codi_ovt (= tràmit id)."""

    def __init__(self, rows):
        latest = {}
        for row in rows:
            ovt = row.get("codi_ovt")
            if ovt:
                latest[ovt] = max(latest.get(ovt, ""), row.get("any", ""))
        self.by_id = defaultdict(list)
        for row in rows:
            ovt = row.get("codi_ovt")
            if ovt and row.get("any") == latest[ovt]:
                self.by_id[ovt].append(row)

    def match(self, tramit_id, modalitat_titol):
        rows = self.by_id.get(tramit_id, [])
        if not rows:
            return None
        wanted = set(terms(modalitat_titol or ""))
        def score(row):
            got = set(terms(row.get("tramit_a_realitzar", "")))
            return (len(wanted & got) / (len(wanted | got) or 1), row.get("codi_modalitat", "").endswith("M01"))
        return max(rows, key=score)


def silenci_procediment(procediments, tramit_id, modalitat_titol, snapshot_date):
    row = procediments.match(tramit_id, modalitat_titol)
    if not row or row.get("sentit_del_silenci") in (None, "", "NA"):
        return []
    return [{"sentit": fold(row["sentit_del_silenci"]), "aplica": repair(row.get("tramit_a_realitzar")),
             "font": {**font(DATASET_PROCEDIMENTS, snapshot_date), "camp": "sentit_del_silenci",
                      "codi_modalitat": row.get("codi_modalitat"), "any": row.get("any")}}]


def silenci_fitxa(modalitat, snapshot_date):
    """Silence stated in the ficha's own text (usually the 'Rep resposta' step)."""
    out = []
    for pas in modalitat["passos"]:
        for match in SILENCI_FRASE.finditer(pas.get("descripcio") or ""):
            sentence = match.group(0).strip()
            folded = fold(sentence)
            sentit = "positiu" if POSITIU.search(folded) else "negatiu" if NEGATIU.search(folded) else None
            if sentit:
                out.append({"sentit": sentit, "text": clip(sentence, 220),
                            "font": {**font(DATASET_TRAMITS, snapshot_date), "camp": f"pas_descripcio[{pas['n']}]"}})
    return out[:3]


# --------------------------------------------------------------------------- offices (8gmd)

def municipi_display(name):
    """'Pont de Suert, el' → 'el Pont de Suert'; "Hospitalet de Llobregat, l'" → "l'Hospitalet de Llobregat"."""
    name = (name or "").strip()
    m = re.fullmatch(r"(.+),\s*(el|la|els|les|l')", name, flags=re.IGNORECASE)
    if not m:
        return name
    article = m.group(2).lower()
    return f"{article}{m.group(1)}" if article.endswith("'") else f"{article} {m.group(1)}"


def municipi_keys(name):
    w = words(municipi_display(name))
    keys = {" ".join(w)}
    if w and w[0] in ARTICLES:
        keys.add(" ".join(w[1:]))
    return keys


def haversine(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(a))


def _horari(propietats):
    for part in (propietats or "").split("| "):
        key, _, value = part.partition("|")
        if key.strip() == "Horari":
            text = re.sub(r"<[^>]+>", " ", value)
            text = re.sub(r"\s+", " ", text).strip(" |")
            return clip(text, 120) or None
    return None


def _coords(row):
    try:
        lat, lon = float(row["latitud"]), float(row["longitud"])
    except (KeyError, TypeError, ValueError):
        return None
    return (lat, lon) if 40 < lat < 43.5 and 0 < lon < 3.5 else None


class Oficines:
    def __init__(self, rows):
        self.by_id, centroids = {}, defaultdict(list)
        self.names = {}
        for row in rows:
            coords = _coords(row)
            display = municipi_display(row.get("poblacio"))
            if coords and display:
                for key in municipi_keys(display):
                    centroids[key].append(coords)
                    self.names.setdefault(key, display)
            tipus = self._tipus(row)
            if not tipus or not coords:
                continue
            cp = (row.get("cpostal") or "").strip()
            cp = cp.zfill(5) if cp.isdigit() else cp
            street = " ".join(filter(None, [(row.get("via") or "").strip(" -")]))
            num = (row.get("num") or "").strip(" -")
            if num and not re.search(r"(?<!\w)" + re.escape(num) + r"(?!\w)", street):
                street += ", " + num
            self.by_id[row["idequipament"]] = {
                "id": row["idequipament"], "nom": repair(row.get("nom")), "tipus": tipus,
                "adreca": ", ".join(filter(None, [street, " ".join(filter(None, [cp, display]))])),
                "municipi": display, "municipi_keys": municipi_keys(display),
                "telefon": (row.get("telefon1") or "").strip() or None,
                "horari": _horari(row.get("propietats")), "lat": coords[0], "lon": coords[1],
            }
        self.centroids = {k: (sum(c[0] for c in v) / len(v), sum(c[1] for c in v) / len(v))
                          for k, v in centroids.items()}
        self.sizes = {k: len(v) for k, v in centroids.items()}

    @staticmethod
    def _tipus(row):
        cat, nom = row.get("categoria") or "", fold(row.get("nom") or "")
        out = set()
        for tipus, patterns in TIPUS_OFICINA.items():
            for pattern in patterns:
                if pattern in cat:
                    if pattern.startswith("Oficines de Benestar") and not nom.startswith("oficina d'atencio ciutadana"):
                        continue
                    out.add(tipus)
        return out

    def municipi(self, name):
        """(display name, centroid) for a spoken municipality name, tolerant to articles and small typos."""
        keys = municipi_keys(name)
        for key in keys:
            if key in self.centroids:
                return self.names[key], self.centroids[key]
        query = " ".join(words(name))
        # "Hospitalet" → the largest municipality whose name starts with it (l'Hospitalet de Llobregat).
        prefixed = [k for k in self.centroids if query and (k + " ").startswith(query + " ")]
        if prefixed:
            best = max(prefixed, key=lambda k: (self.sizes[k], k))
            return self.names[best], self.centroids[best]
        close = get_close_matches(query, list(self.centroids), n=1, cutoff=0.85)
        if close:
            return self.names[close[0]], self.centroids[close[0]]
        return None

    def properes(self, tipus, ref, municipi_keys_=frozenset(), n=3):
        pool = [o for o in self.by_id.values() if tipus in o["tipus"]]
        # Same municipality first; for 'registre', citizen offices (OAC) before other registers.
        ranked = sorted(pool, key=lambda o: (not (o["municipi_keys"] & municipi_keys_), "oac" not in o["tipus"],
                                             haversine(ref[0], ref[1], o["lat"], o["lon"]), o["id"]))
        return [{**self.public(o), "distancia_km": round(haversine(ref[0], ref[1], o["lat"], o["lon"]), 1)}
                for o in ranked[:n]]

    @staticmethod
    def public(o):
        return {k: o[k] for k in ("id", "nom", "adreca", "municipi", "telefon", "horari") if o.get(k) is not None}


# --------------------------------------------------------------------------- slots (simulated)

def _unit(*parts):
    digest = hashlib.sha256("|".join(map(str, parts)).encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2 ** 64


def franja_id(day, minutes):
    return f"{day:%Y%m%d}-{minutes // 60:02d}{minutes % 60:02d}"


def parse_franja(value):
    m = re.fullmatch(r"(\d{8})-(\d{2})(\d{2})", (value or "").strip())
    if not m:
        return None
    try:
        day = dt.datetime.strptime(m.group(1), "%Y%m%d").date()
    except ValueError:
        return None
    return day, int(m.group(2)) * 60 + int(m.group(3))


def dia_laborable(day):
    return day.weekday() < 5 and day.isoformat() not in FESTIUS


def franja_lliure(seed, oficina_id, day, minutes, avui, ocupades, plena):
    """A slot is free when it is in the future, on a working day, 9:00–14:00, not taken and the hash says so."""
    if plena or day <= avui or not dia_laborable(day):
        return False
    if not (FRANJA_INICI <= minutes < FRANJA_FI) or (minutes - FRANJA_INICI) % FRANJA_MINUTS:
        return False
    if franja_id(day, minutes) in ocupades:
        return False
    return _unit(seed, oficina_id, day.isoformat(), minutes) < FRANJA_LLIURE


def franges(seed, oficina_id, avui, des_de, ocupades, plena, n=5):
    day = max(avui + dt.timedelta(days=1), des_de or avui)
    out = []
    for _ in range(DIES_CERCA):
        per_dia = 0
        for minutes in range(FRANJA_INICI, FRANJA_FI, FRANJA_MINUTS):
            if franja_lliure(seed, oficina_id, day, minutes, avui, ocupades, plena):
                out.append({"franja_id": franja_id(day, minutes), "data": day.isoformat(),
                            "hora": f"{minutes // 60:02d}:{minutes % 60:02d}"})
                per_dia += 1
                if len(out) == n:
                    return out
                if per_dia == FRANGES_PER_DIA:
                    break
        day += dt.timedelta(days=1)
    return out


def codi(seed, kind, n, digits=6):
    return str(int(_unit(seed, kind, n) * 10 ** digits)).zfill(digits)


# --------------------------------------------------------------------------- form validation

class Invalid(ValueError):
    pass


def norm_dni_nie(value):
    v = re.sub(r"[\s.\-]", "", str(value)).upper()
    m = re.fullmatch(r"(\d{8})([A-Z])", v)
    if m:
        number = int(m.group(1))
    else:
        m = re.fullmatch(r"([XYZ])(\d{7})([A-Z])", v)
        if not m:
            raise Invalid("Ha de tenir 8 xifres i una lletra (DNI) o X, Y o Z, 7 xifres i una lletra (NIE).")
        number = int(str("XYZ".index(m.group(1))) + m.group(2))
    if DNI_LLETRES[number % 23] != v[-1]:
        raise Invalid("La lletra no correspon al número.")
    return v


def norm_phone(value):
    v = re.sub(r"[\s.\-()]", "", str(value))
    v = re.sub(r"^(\+34|0034)", "", v)
    if not re.fullmatch(r"[6789]\d{8}", v):
        raise Invalid("Ha de tenir 9 xifres i començar per 6, 7, 8 o 9.")
    return v


def norm_postal(value):
    v = re.sub(r"\s", "", str(value))
    if not re.fullmatch(r"\d{5}", v) or not 1 <= int(v[:2]) <= 52:
        raise Invalid("Ha de tenir 5 xifres, per exemple 08001.")
    return v


def norm_iban(value):
    v = re.sub(r"[\s\-]", "", str(value)).upper()
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", v) or (v.startswith("ES") and len(v) != 24):
        raise Invalid("Format d'IBAN incorrecte (ES i 22 xifres).")
    digits = "".join(str(int(c, 36)) for c in v[4:] + v[:4])
    if int(digits) % 97 != 1:
        raise Invalid("Els dígits de control de l'IBAN no quadren.")
    return v


def norm_date(value):
    v = str(value).strip()
    for pattern in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return dt.datetime.strptime(v, pattern).date()
        except ValueError:
            pass
    raise Invalid("Data no vàlida; fes servir AAAA-MM-DD.")


def norm_int(value):
    if isinstance(value, bool):
        raise Invalid("Ha de ser un nombre enter.")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    v = re.sub(r"[\s.]", "", str(value)).replace(",", ".")
    try:
        number = float(v)
    except ValueError:
        raise Invalid("Ha de ser un nombre enter.") from None
    if not number.is_integer():
        raise Invalid("Ha de ser un nombre enter.")
    return int(number)


def norm_enum(value, values):
    v = re.sub(r"[\s\-]+", "_", fold(str(value)).strip())
    if v in ("si", "sí", "yes", "true"):
        v = "si"
    if v not in values:
        raise Invalid("Valors acceptats: " + ", ".join(values) + ".")
    return v


def edat(born, avui):
    return avui.year - born.year - ((avui.month, avui.day) < (born.month, born.day))


def _empty(value):
    return value is None or (isinstance(value, str) and not value.strip())


ALIASES = {  # keys models send instead of the form's own (dev pass 5: "dni" for dni_nie, then a loop asking for a NIE)
    "dni_nie": ("dni", "nie", "dni_o_nie", "document", "document_identitat", "documento", "nif", "identificacio"),
    "telefon": ("telefon_mobil", "mobil", "movil", "telefono", "phone", "tel"),
    "codi_postal": ("cp", "codigo_postal", "postal", "codi"),
    "data_naixement": ("data_de_naixement", "naixement", "fecha_nacimiento", "fecha_de_nacimiento", "birth_date"),
    "adreca": ("adreça", "direccio", "direccion", "domicili", "domicilio", "address"),
    "municipi": ("municipio", "poble", "ciutat", "ciudad", "localitat"),
    "cognoms": ("cognom", "apellidos", "apellido", "surname"),
    "nom": ("nombre", "name", "nom_pila"),
}


def _canonical_keys(dades, fields):
    """Map near-miss keys onto the form's field names; keys already right always win."""
    out, by_alias = {}, {}
    for camp, alts in ALIASES.items():
        if camp in fields:
            for a in alts:
                by_alias[a] = camp
    for key, value in dades.items():
        k = re.sub(r"[\s\-]+", "_", fold(str(key)).strip())
        camp = k if k in fields else by_alias.get(k)
        if camp and camp not in dades and camp not in out:
            out[camp] = value
        else:
            out[key] = value
    return out


def validar(curat, dades, avui, idioma="ca"):
    """Check `dades` against the curated form. Returns {ok, falten, falten_etiquetes, errors, avisos} plus
    normalised data. falten_etiquetes says in words what to ask the citizen for."""
    fields = {f["camp"]: f for f in curat["formulari"]}
    falten, errors, avisos, net = [], [], [], {}
    dades = _canonical_keys(dades or {}, fields)
    for name, field in fields.items():
        value = dades.get(name)
        if _empty(value):
            if field.get("obligatori"):
                falten.append(name)
            continue
        kind = field["tipus"]
        try:
            if kind == "dni_nie":
                net[name] = norm_dni_nie(value)
            elif kind == "phone":
                net[name] = norm_phone(value)
            elif kind == "postal_code":
                net[name] = norm_postal(value)
                if not net[name].startswith(CATALUNYA_CP):
                    avisos.append({"camp": name, "motiu": "El codi postal no és de Catalunya."})
            elif kind == "iban":
                net[name] = norm_iban(value)
            elif kind == "date":
                day = norm_date(value)
                if field.get("passat") and day > avui:
                    raise Invalid("No pot ser una data futura.")
                if field.get("edat_min") is not None and edat(day, avui) < field["edat_min"]:
                    raise Invalid(f"Cal tenir almenys {field['edat_min']} anys.")
                rule = field.get("avis_edat_menor")
                if rule and edat(day, avui) < rule["edat"]:
                    avisos.append({"camp": name, "motiu": tr(rule["text"], idioma)})
                net[name] = day.isoformat()
            elif kind == "int":
                number = norm_int(value)
                if field.get("min") is not None and number < field["min"]:
                    raise Invalid(f"Ha de ser com a mínim {field['min']}.")
                if field.get("max") is not None and number > field["max"]:
                    raise Invalid(f"Ha de ser com a màxim {field['max']}.")
                for rule_name, test in (("avis_menor", lambda r: number < r["valor"]),
                                        ("avis_igual", lambda r: number == r["valor"])):
                    rule = field.get(rule_name)
                    if rule and test(rule):
                        avisos.append({"camp": name, "motiu": tr(rule["text"], idioma)})
                net[name] = number
            elif kind == "enum":
                net[name] = norm_enum(value, field["valors"])
                rule = field.get("avis_valors")
                if rule and net[name] in rule["valors"]:
                    avisos.append({"camp": name, "motiu": tr(rule["text"], idioma)})
            else:
                text = re.sub(r"\s+", " ", str(value)).strip()
                if len(text) > 200:
                    raise Invalid("Massa llarg (màxim 200 caràcters).")
                net[name] = text
        except Invalid as exc:
            errors.append({"camp": name, "motiu": str(exc)})
    # Rules that relate two fields, checked once both are valid.
    for name, field in fields.items():
        if name not in net:
            continue
        rule = field.get("llindar_per_membres")
        if rule and rule["camp"] in net:
            limit = rule["imports"][min(net[rule["camp"]], len(rule["imports"])) - 1]
            if net[name] > limit:
                avisos.append({"camp": name, "motiu": tr(rule["text"], idioma) + f" Límit: {limit:.2f} EUR."})
        rule = field.get("requereix_minim")
        if rule and net[name] in rule["valors"] and rule["camp"] in net and net[rule["camp"]] < rule["minim"]:
            errors.append({"camp": name, "motiu": tr(rule["text"], idioma)})
        rule = field.get("edat_si_valor")
        if rule and net[name] == rule["valor"] and rule["camp"] in net:
            if edat(dt.date.fromisoformat(net[rule["camp"]]), avui) < rule["edat_min"]:
                errors.append({"camp": name, "motiu": tr(rule["text"], idioma)})
    for name in dades:
        if name not in fields:
            avisos.append({"camp": name, "motiu": "Aquest camp no és del formulari i no es desa."})
    etiquetes = [tr(fields[n]["etiqueta"], idioma) for n in falten if fields[n].get("etiqueta")]
    return {"ok": not falten and not errors, "falten": falten, "falten_etiquetes": etiquetes,
            "errors": errors, "avisos": avisos}, net
