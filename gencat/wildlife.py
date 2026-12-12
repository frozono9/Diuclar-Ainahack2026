"""Public protected-species catalogue and wildlife recovery guidance."""
import json
import re
from collections import Counter
from functools import lru_cache
from io import BytesIO
from time import time
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .discovery import _download
from .text import fold, words

ROOT = ("https://mediambient.gencat.cat/ca/05_ambits_dactuacio/patrimoni_natural/"
        "fauna-autoctona-protegida/")
CATALOGUE = ROOT + "gestio-especies-protegides-amenacades/visor-especies-protegides-amenacades-catalunya/"
DATASET = "https://analisi.transparenciacatalunya.cat/d/i8eg-aynu"
API = "https://analisi.transparenciacatalunya.cat/resource/i8eg-aynu.json"
CENTRES = ROOT + "centres-fauna-salvatge-animals-ferits/"
COLLABORATORS = CENTRES + "centres-fauna-salvatge-collaboradors/"
AGENTS = "https://interior.gencat.cat/ca/arees_dactuacio/agents-rurals/"
SOURCES = {"cataleg": CATALOGUE, "centres": CENTRES, "cliniques": CENTRES, "animal_ferit": CENTRES}
SPECIES_FIELDS = {"esp_cies_nom_com": "nom_comu", "esp_cies_nom_cient_fic": "nom_cientific",
                  "categoria_cat_leg": "categoria", "classe": "classe", "ordre": "ordre"}
CATEGORIES = {
    "protegida": "Protegida", "vulnerable": "Vulnerable",
    "en_perill": "En perill d'extinció", "extinta_reproductora": "Extinta com a reproductora",
}
CLASSES = {"amfibis": "Amfibi", "invertebrats": "Invertebrat", "mamifers": "Mamífer",
           "ocells": "Ocell", "peixos": "Peix", "reptils": "Rèptil"}
CLINIC_PHONE = re.compile(r"\b\d{9}\b")


def _key(value):
    return " ".join(words(value or ""))


@lru_cache(maxsize=2)
def _species(hour):
    rows = []
    while True:
        _, _, body = _download(API, params={"$select": ",".join(SPECIES_FIELDS), "$order": ":id",
                                             "$limit": 1000, "$offset": len(rows)}, max_bytes=600_000)
        page = json.loads(body)
        if not isinstance(page, list):
            raise ValueError("El catàleg no retorna una llista d’espècies.")
        rows.extend({field: row.get(source) for source, field in SPECIES_FIELDS.items()} for row in page)
        if len(page) < 1000:
            break
        if len(rows) >= 10_000:
            raise ValueError("El catàleg supera el límit esperat.")
    if not rows:
        raise ValueError("El catàleg d’espècies no publica dades.")
    return sorted(rows, key=lambda row: (_key(row["classe"]), _key(row["nom_cientific"]), _key(row["nom_comu"])))


def _catalogue(query, category, animal_class, order, hour):
    all_rows = _species(hour)
    term = _key(query)
    rows = [row for row in all_rows if (not term or any(
        f" {term} " in f" {_key(row[key])} " for key in ("nom_cientific", "nom_comu")
    )) and (not category or row["categoria"] == CATEGORIES[category])
        and (not animal_class or row["classe"] == CLASSES[animal_class])
        and (not order or _key(row["ordre"]) == _key(order))]
    return rows, {"dades_obertes": DATASET, "abast": "cataleg_fauna_autoctona_decret_172_2022",
                  "total_cataleg": len(all_rows), "categories": dict(Counter(row["categoria"] for row in rows)),
                  "classes": dict(Counter(row["classe"] for row in rows))}


@lru_cache(maxsize=6)
def _document(url, hour):
    final, _, raw = _download(url, max_bytes=1_500_000)
    return final, BeautifulSoup(raw, "html.parser")


def _title(anchor):
    return " ".join(anchor.stripped_strings).replace("(Obre en una nova finestra)", "").replace(
        ". Obre en una nova finestra.", "").strip()


def _clinic_link(url, soup):
    for node in soup.select("#center_1R a[href]"):
        href = urljoin(url, node["href"])
        if "cliniques-autoritzades" in href and urlsplit(href).path.endswith(".pdf"):
            return href
    return None


def _centres(query, kind, hour):
    rows, links = [], {}
    if kind in {None, "propi"}:
        url, soup = _document(CENTRES, hour)
        own = [{"nom": _title(a), "url": urljoin(url, a["href"]), "tipus": "propi"}
               for a in soup.select("#center_3R a[href*='/centres-recuperacio-departament/']") if _title(a)]
        if not own:
            raise ValueError("El directori no ha publicat la llista de centres propis.")
        rows.extend(own)
        links["cliniques_recollida"] = _clinic_link(url, soup)
    if kind != "propi":
        url, soup = _document(COLLABORATORS, hour)
        partners = []
        for heading in soup.select("#center_1R a[href^='#collapse']"):
            section = soup.find(id=heading["href"][1:])
            if not section:
                continue
            role = _title(heading)
            for anchor in section.select("li a[href]"):
                href = urljoin(url, anchor["href"])
                if urlsplit(href).scheme in {"http", "https"} and not href.endswith(".pdf") and _title(anchor):
                    partners.append({"nom": _title(anchor), "url": href, "tipus": "collaborador", "funcio_font": role})
        if not partners:
            raise ValueError("El directori no ha publicat la llista de centres col·laboradors.")
        rows.extend(partners)
        links["directori_collaboradors"] = url
        if clinic := _clinic_link(url, soup):
            links["cliniques_recollida"] = clinic
    term = _key(query)
    return [row for row in rows if not term or term in _key(row["nom"])], links


@lru_cache(maxsize=2)
def _clinic_rows(pdf, hour):
    _, _, raw = _download(pdf, pdf_max_bytes=2_000_000)
    rows = []
    rejected = 0
    try:
        for number, page in enumerate(PdfReader(BytesIO(raw)).pages, 1):
            for line in page.extract_text(extraction_mode="layout").splitlines():
                phone = CLINIC_PHONE.search(line)
                if phone is None:
                    continue
                fields = re.split(r"\s{2,}", line[:phone.start()].strip(), maxsplit=2)
                if len(fields) != 3:
                    rejected += 1
                    continue
                town, name, address = (" ".join(cell.split()) for cell in fields)
                rows.append({"municipi_font": town, "nom": name, "adreca": address, "telefon": phone[0],
                             "pagina_pdf": number})
    except (PdfReadError, NotImplementedError) as error:
        raise ValueError("El directori de clíniques ha canviat de format.") from error
    if not rows:
        raise ValueError("El directori de clíniques no publica files llegibles.")
    return rows, rejected


def _clinics(query, hour):
    url, soup = _document(CENTRES, hour)
    pdf = _clinic_link(url, soup)
    if not pdf:
        raise ValueError("La pàgina no publica el directori de clíniques esperat.")
    rows, rejected = _clinic_rows(pdf, hour)
    term = _key(query)
    filtered = [row for row in rows if not term or any(
        f" {term} " in f" {_key(row[key])} " for key in ("municipi_font", "nom")
    )]
    return filtered, {"cliniques_recollida": pdf, "files_no_estructurades": rejected,
                      "abast": "punts_de_recollida_publicats"}


def _rescue(situation, hour):
    url, soup = _document(CENTRES, hour)
    result = {"situacio": situation, "estat": "orientacio_publicada", "resultats": [], "total": 0,
              "seguent": None, "cliniques_recollida": _clinic_link(url, soup)}
    if situation == "animal_urba":
        return {**result, "contacte": "Ajuntament del municipi", "orientacio":
                "Per a un animal de companyia o un colom, gavià o estornell en zona urbana, contacta amb l’ajuntament."}
    agent = next((a for a in soup.select("#center_1R a[href]")
                  if urljoin(url, a["href"]).rstrip("/") == AGENTS.rstrip("/") and re.search(r"\d", _title(a))), None)
    if agent is None:
        raise ValueError("La pàgina no publica el contacte esperat d’Agents Rurals.")
    digits = "".join(re.findall(r"\d", _title(agent)))
    if not re.fullmatch(r"\d{9}", digits):
        raise ValueError("El contacte publicat té un format desconegut.")
    return {**result, "contacte": "Agents Rurals", "telefon": digits, "url_contacte": AGENTS,
            "orientacio": "Contacta amb Agents Rurals perquè t’indiquin què fer amb l’animal salvatge."}


def lookup(mode, query, category, animal_class, order, kind, situation, offset, limit):
    hour = int(time()) // 3600
    base = {"mode": mode, "font": SOURCES[mode]}
    if mode == "animal_ferit":
        return {**base, **_rescue(situation, hour)}
    if mode == "cataleg":
        rows, extra = _catalogue(query, category, animal_class, order, hour)
    elif mode == "cliniques":
        rows, extra = _clinics(query, hour)
    else:
        rows, extra = _centres(query, kind, hour)
    end = offset + limit
    return {**base, **extra, "estat": "resultats_publicats" if rows else "sense_resultats",
            "resultats": rows[offset:end], "total": len(rows), "seguent": end if end < len(rows) else None}


def arguments(question):
    text = _key(question)
    injured = re.search(r"\b(?:ferit[sa]?|ferida|herid[oa]s?|poll caigut)\b", text)
    if injured and re.search(r"\b(?:animal|au|ocell|poll|ratpenat|murcielago|colom|paloma|gavia|estornell)\b", text):
        situation = "general"
        if re.search(r"\b(?:ratpenat|murcielago)\b", text):
            situation = "ratpenat"
        elif re.search(r"\b(?:animal de companyia|mascota)\b", text) or (
            re.search(r"\b(?:colom|paloma|gavia|estornell)\b", text)
            and re.search(r"\b(?:urba(?:na)?|ciutat|ciudad|carrer|calle)\b", text)
        ):
            situation = "animal_urba"
        return {"mode": "animal_ferit", "situacio": situation}
    if match := re.search(r"\b(?:cliniques? (?:veterinaries? )?autoritzades?|punts? de recollida)"
                          r"(?: (?:de fauna(?: salvatge)?|per a la recollida(?: de fauna)?))?"
                          r"(?: a (.+))?$", text):
        return {"mode": "cliniques", **({"q": match[1]} if match[1] else {})}
    if re.search(r"\b(?:centres? (?:de fauna salvatge|de recuperacio de fauna)|centros? de recuperacion de fauna)\b", text):
        return {"mode": "centres"}
    if re.search(r"\b(?:wfs|mapa|autoritzacio|autorizacion|permis|permiso|permisos)\b", text):
        return None
    if match := re.fullmatch(r"(?:esta protegit|esta protegida|esta amenacat|esta amenacada|"
                             r"es una especie protegida|esta protegido) (?:el |l |la |un |una )?(.+?)"
                             r"(?: a catalunya| en cataluna)?", text):
        return {"mode": "cataleg", "q": match[1]}
    if not re.search(r"\b(?:especies? (?:de fauna |animals? )?(?:protegide?s?|amenacades|amenazadas)|"
                     r"fauna (?:autoctona )?(?:protegida|amenacada|amenazada)|"
                     r"(?:ocells|mamifers|reptils|amfibis|peixos|invertebrats) (?:estan |son )?"
                     r"(?:protegits|vulnerables|amenacats|en perill))\b", text):
        return None
    result = {"mode": "cataleg"}
    for key in CLASSES:
        if re.search(rf"\b{key}\b", text):
            result["classe"] = key
            break
    for phrase, category in (("en perill", "en_perill"), ("en peligro", "en_perill"),
                             ("vulnerables?", "vulnerable"), ("extint[es]+", "extinta_reproductora")):
        if re.search(rf"\b{phrase}\b", text):
            result["categoria"] = category
            break
    return result
