"""Find public employment calls and keep their application periods separate from later phases."""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from time import time
from urllib.parse import urljoin
from xml.etree import ElementTree

import httpx

from bs4 import BeautifulSoup

from .discovery import MADRID, _download, read_page
from .text import fold, terms, words

PORTAL = "https://web.gencat.cat/ca/generalitat/treballar-generalitat/oposicions"
POOLS = PORTAL.rsplit("/", 1)[0] + "/borses-treball"
EXTRA = PORTAL + "/altres-convocatories"
DATASETS = {"historic": "szwh-xrga", "examens": "6p3u-9s8y", "temaris": "5cfm-pzaw",
            "temporal": "qwjc-9xp7", "resultats_temporals": "qjpp-rv5g", "merits": "w6xz-jst9",
            "canvi_destinacio": "sxiq-vd9j", "titulacions": "hmt8-6epk"}


def collect_inventory():
    calls = {}
    def fetch(url):
        try:
            page = read_page(url)
            return {"url": url, **page["convocatoria"], "seccions": page["seccions"]}
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            return {"url": url, "error": str(exc)}
    for lang in ("ca", "es", "en"):
        portal = PORTAL.replace("/ca/", f"/{lang}/", 1)
        sitemap = f"https://web.gencat.cat/{lang}/sitemap-oposicions.xml"
        locations = ElementTree.fromstring(_download(sitemap)[2]).findall(".//{*}loc")
        urls = {item.text for item in locations if item.text and item.text.startswith(portal + "/")}
        soup = BeautifulSoup(_download(portal)[2], "html.parser")
        heading = soup.find("h1")
        if heading is None:
            raise ValueError(f"Portal sense capçalera ({lang})")
        for link in heading.find_all_next("a", href=True):
            url = urljoin(portal, link["href"])
            if url.startswith(portal + "/") and "/convocatoria-" in url:
                urls.add(url)
        with ThreadPoolExecutor(max_workers=4) as pool:
            calls[lang] = list(pool.map(fetch, sorted(urls)))
        if not any("codi" in item for item in calls[lang]):
            raise ValueError(f"Portal sense convocatòries ({lang})")
    return {"consultada": datetime.now(timezone.utc).isoformat(), "convocatories": calls}


@lru_cache(maxsize=1)
def _inventory_for_hour(hour):
    path = Path(__file__).resolve().parents[1] / "data/employment-calls.json"
    saved = json.loads(path.read_text()) if path.exists() else None
    if saved and datetime.fromisoformat(saved["consultada"]).timestamp() >= (hour - 1) * 3600:
        return saved
    try:
        return collect_inventory()
    except (httpx.HTTPError, ValueError, ElementTree.ParseError):
        if saved:
            return {**saved, "avis": "No s’ha pogut actualitzar l’inventari. Consulta la data de la còpia."}
        raise


def inventory():
    return _inventory_for_hour(int(time() // 3600))


def code_matches(text, row):
    clean = " " + " ".join(words(text)) + " "
    key = " ".join(words(re.sub(r"^convocat[oò]ria\s+", "", row["codi"], flags=re.I)))
    return f" {key} " in clean


def within_window(row):
    try:
        start, end = (datetime.strptime(row[k], "%d/%m/%Y %H:%M").replace(tzinfo=MADRID)
                      for k in ("inscripcio_des_de", "inscripcio_fins"))
    except (KeyError, ValueError):
        return None
    labels = {"en termini d'inscripcio", "en el plazo de inscripcion", "within the registration period"}
    label = fold(row.get("estat_publicat", "")).replace("’", "'").strip(" :")
    return label in labels and start <= datetime.now(MADRID) <= end.replace(second=59, microsecond=999999)


def search_calls(q, open_only, lang, offset, limit, phase=None):
    snapshot = inventory()
    rows = snapshot["convocatories"]["ca"]
    translations = {r["url"].partition("/generalitat/")[2]: r for r in snapshot["convocatories"][lang]
                    if "codi" in r}
    tokens = set(terms(q or ""))
    candidates = [r for r in rows if "codi" in r]
    exact = [r for r in candidates if q and code_matches(q, r)]
    matches = []
    for row in exact or candidates:
        entry = translations.get(row["url"].partition("/generalitat/")[2], row)
        if q and not exact and not tokens <= set(terms(" ".join(
            str(r.get(k, "")) for r in (row, entry) for k in
            ("titol", "descripcio", "organisme", "personal", "cossos", "grup", "titulacions", "codi")
        ))):
            continue
        if open_only and within_window(row) is not True:
            continue
        matches.append(entry)
    result = []
    for match in matches[offset:offset + limit]:
        if exact or open_only:
            page = read_page(match["url"])
            row = {"url": page["url"], **page["convocatoria"], "seccions": page["seccions"],
                   "consultada": page["consultada"]}
            if open_only and within_window(row) is not True:
                continue
        else:
            row = {**match, "consultada": snapshot["consultada"]}
        if phase and len(matches) == 1:
            phase_terms = set(terms(phase))
            ranked = [(len(phase_terms & set(terms(s["titol"]))), s) for s in row["seccions"]]
            best = max((score for score, _ in ranked), default=0)
            choices = [section for score, section in ranked if score == best and score]
            row["fases_coincidents"] = choices
            if len(choices) == 1:
                page = read_page(choices[0]["url"], phase)
                row["detall_fase"] = {k: page[k] for k in ("url", "titol", "estat", "extractes", "enllacos", "consultada") if k in page}
        result.append(row)
    return {"font": PORTAL, "altres_convocatories": EXTRA, "data_inventari": snapshot["consultada"],
            "convocatories": result, "coincidencies_inventari": len(matches),
            "seguent": offset + limit if offset + limit < len(matches) else None,
            "fonts_complementaries": DATASETS,
            "pagines_no_verificades": [r["url"] for r in rows if "error" in r], "avis": snapshot.get("avis")}


def search_pools(q, offset, limit):
    url, _, body = _download(POOLS)
    soup = BeautifulSoup(body, "html.parser")
    entries = {}
    query = set(terms(q or ""))
    for card in soup.select(".gencat-card__manual-card"):
        title = card.select_one("h3")
        link = card.select_one("a[href]")
        department = card.find_previous("h2")
        if not (title and link and department):
            continue
        label, owner = title.get_text(" ", strip=True), department.get_text(" ", strip=True)
        if not query <= set(terms(label + " " + owner)):
            continue
        destination = urljoin(url, link["href"])
        entries[(label, owner, destination)] = {"titol": label, "organisme": owner, "url": destination}
    if not soup.select_one(".gencat-card__manual-card h3"):
        raise ValueError("Format desconegut del directori de borses.")
    end = offset + limit
    return {"font": url, "borses": list(entries.values())[offset:end], "total": len(entries),
            "seguent": end if end < len(entries) else None}


JOB_INTENT = re.compile(r"\b(?:oposici(?:o|ons|on|ones)|(?:bors(?:a|es)|bolsas?) (?:de )?(?:treball|trabajo)|ofert[ae]s? (?:de )?(?:treball|trabajo) temporals?|"
                        r"convocatoria (?:num(?:ero)?\.? )?(?:[a-z]{2,6}[/ -])?\d{3,4}\b|"
                        r"concurs(?:os?)? (?:de )?(?:merits|meritos|canvi de destinacio))\b")


def chat_arguments(question):
    text = fold(question)
    mode = "portal"
    for pattern, candidate in [(r"bors(?:a|es)|bolsas?", "borses"), (r"temari|temario", "temaris"), (r"examen|enunciat|enunciado", "examens"),
                               (r"equivalenc", "titulacions"), (r"merit", "merits"),
                               (r"canvi de destinacio", "canvi_destinacio"),
                               (r"temporal", "temporal"), (r"historic", "historic")]:
        if re.search(pattern, text):
            mode = candidate
            break
    if mode == "temporal" and re.search(r"resultat|resultado", text):
        mode = "resultats_temporals"
    phase = None
    if mode == "portal":
        for pattern, label in [(r"inscri|apuntar|sollicitud", "inscripció"), (r"calendari", "calendari"),
                               (r"tribunal", "tribunal"), (r"admes|admitid", "admeses"),
                               (r"renuncia", "renúncia"), (r"adaptaci", "adaptacions")]:
            if re.search(pattern, text):
                phase = label
                break
    code = re.search(r"\b(?:[a-z]{2,6}[/ -]l?\d{2,4}[/ -]\d{2,4}|[a-z]{2,6}\d{2,4}-\d{2}|\d{3})\b", text)
    args = {"mode": mode}
    if phase and code:
        args["fase"] = phase
    if code:
        args["q"] = code[0]
    else:
        stop = set(words("quines quins hi ha que hay puc veure vull consultar busca llista quins quines "
                         "convocatòries convocatorias oposicions oposiciones obertes oberts abiertas abiertos "
                         "ara avui hoy de del la les els a en per i amb inscripció inscripción ofertes ofertes "
                         "ofertas treball trabajo temporal temporals temporales de la generalitat actualment "
                         "están estan estan disponibles queden puc apuntar-me els examens exàmens examenes "
                         "temari temaris temarios de les dels los las quiero veure ver necesito voldria "
                         "borsa borses bolsa bolsas personal on trobar enunciats documents proves anteriors"))
        query = " ".join(w for w in words(text) if w not in stop)
        if query:
            args["q"] = query
    if mode in {"portal", "temporal"} and re.search(r"obert|abiert|vigent|open", text):
        args["vigents"] = True
    if re.search(r"\b(?:oposiciones|convocatorias|cual|plazo|inscripcion)\b", text):
        args["llengua"] = "es"
    return args
