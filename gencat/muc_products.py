"""Published planning datasets, print maps and area dossiers from the MUC."""
import re
from functools import lru_cache
from time import time
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import BeautifulSoup

from .discovery import _download, official_url
from .territori import MUC_GUIDE
from .text import fold, words

ROOT = MUC_GUIDE + "/serveis-web-dades-obertes/"
DOWNLOADS = {
    ("general", "DGN"): "descarrega-dades/format-dgn-estandard/",
    ("general", "SHP"): "descarrega-dades/format-shapefile-shp/",
    ("general", "GML"): "descarrega-dades/format-geographic-markup-language-gml/",
    ("derivat", "SHP"): "descarrega-dades-planejament-derivat/format-shapefile-shp/",
    ("derivat", "GML"): "descarrega-dades-planejament-derivat/format-geographic-markup-language-gml/",
}
MAPS = {
    "comarcal": "mapes/plots-comarcals/",
    "metropolita": "mapes/mapa-area-metropolitana-barcelona/",
    "territorial": "mapes/mapes-ambits-territorials/",
    "catalunya": "mapes/mapa-catalunya/",
}
DOSSIERS = "dades-basiques/dades-basiques-municipals-comarcals/"
PRODUCT_MODES = {"descarregues", "mapes", "dossiers"}


def product_args(question):
    text = fold(question)
    if not re.search(r"\b(?:muc|mapa urbanistic|mapa urbanistico)\b", text):
        return None
    if re.search(r"\b(?:dossiers?|dades basiques|datos basicos)\b", text):
        args = {"mode": "dossiers"}
    elif re.search(r"\b(?:shp|shapefile|gml|dgn|capes descarregables|descarreg\w*(?: les)? dades|descarg\w* datos)\b", text):
        args = {"mode": "descarregues"}
        if form := re.search(r"\b(?:shp|shapefile|gml|dgn)\b", text):
            args["format_dades"] = "SHP" if form[0] == "shapefile" else form[0].upper()
        if re.search(r"\b(?:derivat|derivado)\b", text):
            args["planejament"] = "derivat"
        elif "planejament general" in text or "planeamiento general" in text:
            args["planejament"] = "general"
        return args
    elif re.search(r"\b(?:pdf|mapes comarcals|mapas comarcales|mapes territorials)\b", text):
        args = {"mode": "mapes"}
    else:
        return None
    place = re.search(r"\b(?:de|del)\s+([^?;]+?)(?=\s+(?:del?\s+muc|en\s+pdf)\b|[?;]|$)", question, re.I)
    if place and fold(place[1]) not in {"muc", "dades basiques", "datos basicos"}:
        args["q"] = place[1].strip()
    return args


@lru_cache(maxsize=22)
def _links(path, hour):
    source, _, raw = _download(ROOT + path)
    soup = BeautifulSoup(raw, "html.parser")
    main = soup.select_one("main") or soup
    output = {}
    for link in main.select("a[href]"):
        url = urljoin(source, link["href"])
        filename = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
        extension = filename.rpartition(".")[2].lower()
        if extension not in {"pdf", "zip"} or not official_url(url):
            continue
        label = re.sub(r"\s*\.?\s*\(?(?:Obre|S.obre) en una nova (?:finestra|pestanya)\)?\.?$", "",
                       link.get_text(" ", strip=True), flags=re.I).strip() or filename
        if url not in output or output[url]["titol"].lower().startswith("descarrega"):
            output[url] = {"titol": label, "fitxer": filename, "format_fitxer": extension.upper(),
                           "url": url, "font": source}
    return list(output.values())


def products(mode, query, plan, file_format, scope, page, limit):
    rows = []
    hour = int(time()) // 3600
    if mode == "descarregues":
        for (kind, form), path in DOWNLOADS.items():
            if (plan and plan != kind) or (file_format and file_format != form):
                continue
            rows.extend({**row, "planejament": kind, "format_dades": form,
                         "tipus": "paquet" if row["format_fitxer"] == "ZIP" else "especificacions"}
                        for row in _links(path, hour))
    elif mode == "mapes":
        for area, path in MAPS.items():
            if not scope or scope == area:
                rows.extend({**row, "ambit": area, "tipus": "mapa"} for row in _links(path, hour)
                            if row["format_fitxer"] == "PDF")
    else:
        rows = [{**row, "tipus": "dossier"} for row in _links(DOSSIERS, hour)
                if row["format_fitxer"] == "PDF" and "mapes/" not in row["url"]]
    if query:
        terms = set(words(query))
        rows = [row for row in rows if terms <= set(words(
            (row["titol"] + " " + row["fitxer"]).replace("_", " ")
        ))]
    offset = (page - 1) * limit
    source = ROOT + (DOSSIERS if mode == "dossiers" else "mapes/" if mode == "mapes" else "serveis-web/")
    return {"mode": mode, "font": source, "url_consulta": source,
            "estat": "resultats_publicats" if rows else "sense_resultats",
            "total": len(rows), "resultats": rows[offset:offset + limit],
            "pagina_seguent": page + 1 if page * limit < len(rows) else None}
