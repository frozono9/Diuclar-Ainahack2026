"""Offline index of published AOC procedures and municipal sitemap pages."""
import argparse
import csv
import gzip
import io
import json
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit
from xml.etree import ElementTree

import httpx

from .local_gov import _names, snapshot
from .text import terms, words

AOC_CSV = "https://dadesobertes.seu-e.cat/csv/etram2-llistat-tramits-do.csv"
INDEX = Path(__file__).resolve().parents[1] / "data" / "municipal-index.json.gz"
SITEMAPS = {
    "Esplugues de Llobregat": (
        "https://www.esplugues.cat/wp-sitemap-posts-servei-1.xml",
        "https://economiatreball.esplugues.cat/page-sitemap.xml",
    ),
    "Reus": ("https://www.reus.cat/sitemap.xml",),
    "Granollers": ("https://www.granollers.cat/sitemap.xml",),
}
SERVICE_PATHS = {
    "www.reus.cat": {"/serveis/", "/tramits/"},
    "www.granollers.cat": {"/adreces/", "/serveis/", "/tramits/"},
}
NOISE = set(terms(
    "tramits tramit oficines oficina demanar sollicitar trobar veure necessito opcions pagar apuntar "
    "voldria voldríem saber buscar ajuntament municipi municipal ciutat poble gestio fer "
    "puc poden obtenir adreçar presentar oficial pagina serveis servei serveix informacio"
))
LOCATION = {"a", "al", "als", "en", "de", "del", "d"}
REGIONAL = {"generalitat", "gencat", "catsalut", "seguretat social", "seguridad social"}


def _municipalities():
    return [row for row in snapshot()["ens"] if row["tipus"] == "ajuntament" and row.get("municipi")]


@lru_cache(maxsize=1)
def _aliases():
    names = defaultdict(set)
    for row in _municipalities():
        for name in _names(row["municipi"]):
            names[tuple(words(name))].add(row["codi_ens"])
            short = re.split(r" (?:de|del|d['’])", name, maxsplit=1)[0]
            if short != name and len(short) >= 4:
                names[tuple(words(short))].add(row["codi_ens"])
    return names


def _location(tokens):
    matches = []
    aliases = _aliases()
    for start, token in enumerate(tokens[:-1]):
        if token not in LOCATION:
            continue
        pos = start + 1
        if tokens[pos] in {"l", "el", "la", "els", "les"}:
            pos += 1
        for end in range(pos + 1, min(pos + 8, len(tokens)) + 1):
            codes = aliases.get(tuple(tokens[pos:end]))
            if codes:
                matches.append((pos, end, codes))
    # Ignore place names nested in a longer mention and respect ambiguous short names.
    outer = [(a, b, c) for a, b, c in matches if not any(
        x <= a and b <= y and y - x > b - a for x, y, _ in matches)]
    codes = set().union(*(codes for _, _, codes in outer))
    if len(codes) == 1:
        return next(iter(codes)), {i for a, b, _ in outer for i in range(a, b)}
    return None, set()


@lru_cache(maxsize=1)
def _municipal_names():
    return {row["codi_ens"]: row["municipi"] for row in _municipalities()}


def named_municipality(query):
    """Resolve an unambiguous municipal mention against the local register."""
    code, _ = _location(words(query))
    return _municipal_names().get(code)


def _official_text(value):
    return " ".join(value.split())


def _procedures(csv_text, codes):
    grouped = defaultdict(dict)
    for row in csv.DictReader(io.StringIO(csv_text)):
        code = row["CODIINE"]
        if code not in codes or row["ESVISIBLE"] != "1":
            continue
        title = _official_text(row["NOMTRAMIT"])
        url = row["URLFITXAFRIENDLY"] or row["URLFITXA"]
        parsed = urlsplit(url)
        if not title or parsed.scheme != "https" or parsed.netloc != "seu-e.cat":
            continue
        grouped[code][url] = [title, url, AOC_CSV]
    return grouped


def _pages(sitemap, depth=0):
    from .discovery import _download

    _, _, body = _download(sitemap, max_bytes=8_000_000, timeout=7)
    root = ElementTree.fromstring(body)
    if root.tag.endswith("sitemapindex") and depth == 0:
        children = [node.text for node in root.findall("./{*}sitemap/{*}loc") if node.text]
        for child in children[:4]:
            parsed = urlsplit(child)
            if parsed.scheme in {"http", "https"} and parsed.netloc == urlsplit(sitemap).netloc:
                yield from _pages(urlunsplit(parsed._replace(scheme="https")), depth=1)
        return
    for node in root.findall("./{*}url/{*}loc"):
        url = node.text or ""
        parts = urlsplit(url)
        segments = unquote(parts.path).strip("/").split("/")
        prefixes = SERVICE_PATHS.get(parts.hostname)
        if prefixes and not any(parts.path.startswith(prefix) for prefix in prefixes):
            continue
        if (parts.scheme not in {"http", "https"} or parts.netloc != urlsplit(sitemap).netloc
                or parts.query or parts.fragment or segments[0] in {"es", "en", "fr"}
                or set(segments) & {"noticies", "agenda", "actualitat", "events", "wp-content", "author", "node"}
                or re.search(r"\.[a-z0-9]{1,5}$", segments[-1], re.I)):
            continue
        title = " ".join(re.split(r"[-_]+", segments[-1])).strip()
        if len(title) >= 5:
            yield [title.capitalize(), urlunsplit(parts._replace(scheme="https")), sitemap]


def refresh(output=INDEX, csv_path=None):
    from .discovery import _download

    codes = _municipal_names()
    csv_text = (csv_path.read_text(encoding="utf-8-sig") if csv_path else
                _download(AOC_CSV, max_bytes=16_000_000, timeout=30)[2].decode("utf-8-sig"))
    grouped = _procedures(csv_text, codes)
    if not grouped:
        raise ValueError("El CSV de l'AOC no conté tràmits municipals visibles.")

    def read_sitemap(task):
        name, url = task
        try:
            pages = list(_pages(url))
        except (httpx.HTTPError, ValueError, ElementTree.ParseError) as exc:
            print(f"{url}: {exc}")
            return name, []
        print(f"{url}: {len(pages)} pàgines")
        return name, pages

    by_name = {name: code for code, name in codes.items()}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for name, pages in pool.map(read_sitemap, [(name, url) for name, urls in SITEMAPS.items() for url in urls]):
            for page in pages:
                grouped[by_name[name]][page[1]] = page
    rows = {
        code: sorted(page for url, page in items.items()
                     if page[2] == AOC_CSV or re.sub(r"-\d+(/?)$", r"\1", url) not in items
                     or re.search(r"-\d+/?$", url) is None)
        for code, items in sorted(grouped.items())
    }
    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()
    temporary = output.with_suffix(".tmp")
    temporary.write_bytes(gzip.compress(payload, mtime=0))
    temporary.replace(output)
    print(f"{sum(map(len, rows.values()))} entrades · {len(rows)} municipis")


@lru_cache(maxsize=1)
def _index():
    if not INDEX.exists():
        return {}
    codes = _municipal_names()
    data = json.loads(gzip.decompress(INDEX.read_bytes()))
    return {code: (codes[code], rows) for code, rows in data.items() if code in codes}


def search_municipal_index(query):
    """Return a high-overlap official destination for a uniquely named municipality."""
    tokens = words(query)
    code, location = _location(tokens)
    if not code or code not in _index():
        return None
    if any(f" {term} " in f" {' '.join(tokens)} " for term in REGIONAL):
        return None
    name, rows = _index()[code]
    topic = set(terms(" ".join(word for i, word in enumerate(tokens) if i not in location))) - NOISE
    if not topic or topic <= {"ajut", "ajuts", "servei", "serv", "document", "estat", "requisit", "empresa"}:
        return None
    ranked = []
    for title, url, source in rows:
        title_terms = set(terms(title)) - NOISE
        common = {word for word in topic if word in title_terms
                  or (len(word) >= 6 and (f"l{word}" in title_terms or f"d{word}" in title_terms))}
        if len(common) < min(2, len(topic)) or len(common) / len(topic) < 0.65:
            continue
        score = (len(common), len(common) / len(title_terms))
        if score[1] < (0.16 if "/serveis/" in urlsplit(url).path else 0.25):
            continue
        ranked.append((score, title, url, source))
    ranked.sort(reverse=True)
    if not ranked:
        return None
    _, title, url, source = ranked[0]
    tied = [item for item in ranked if item[0] == ranked[0][0]]
    if len(tied) > 3:
        return None
    result = {"id": f"municipal-{code}", "municipi": name, "titol": f"{title} · {name}", "url": url,
              "resposta": f"He trobat «{title}» al portal oficial de {name}.",
              "font": source}
    if len(tied) > 1:
        result.update(titol=f"Pàgines oficials · {name}", url=None,
                      resposta=f"He trobat aquestes opcions a {name}: "
                               + " i ".join(title for _, title, _, _ in tied) + ".",
                      alternatives=[{"titol": title, "url": url} for _, title, url, _ in tied])
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, help="Use a previously downloaded official AOC CSV.")
    parser.add_argument("--output", type=Path, default=INDEX)
    args = parser.parse_args()
    refresh(args.output, args.csv)
