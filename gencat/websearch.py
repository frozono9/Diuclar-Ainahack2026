"""Site-restricted web search for official pages that are not in the tràmits catalogue.

Used when a citizen asks about a municipal service («opcions d'emprenedoria a Esplugues») or a public
topic with no Generalitat fitxa. Only keywords are sent (no names, numbers or full sentences), and
only results on the authority's own domains are kept.
"""
import html
import re
import time
import urllib.parse
from functools import lru_cache

import httpx

from .text import STOPWORDS, fold

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 (KHTML, like Gecko) Safari/605.1.15"
NOISE = STOPWORDS | {
    "vull", "veure", "quines", "quins", "opcions", "tenen", "hi", "ha", "puc", "on", "com", "que", "informacio",
    "ajuntament", "municipi", "poble", "ciutat", "saber", "necessito", "voldria", "busco", "mirar", "fer",
    "demano", "demanar", "tramit", "tramits", "gestio", "si", "us", "plau", "hola", "bon", "dia", "gracies",
    "apuntar", "apuntarme", "fill", "filla", "fills", "meva", "meus", "teniu", "tens", "ofereix", "ofereixen", "quina",
}


def keywords(text, drop=()):
    """Topic words only: no stopwords, digits, IDs or the municipality's own name."""
    drop = {fold(w) for d in drop for w in re.findall(r"\w+", d)}
    out = []
    for w in re.findall(r"[a-zà-ÿ·']+", (text or "").lower()):
        w = re.sub(r"^(d|l|s|m|t|n)'", "", w)
        f = fold(w).replace("'", "")
        if len(f) < 4 or f in NOISE or f in drop or any(f.startswith(x) for x in ("d", "l") if f[1:] in NOISE):
            continue
        out.append(w.strip("'"))
    return list(dict.fromkeys(out))[:6]


def domain_of(url):
    host = urllib.parse.urlparse(url if "://" in (url or "") else f"https://{url}").netloc.lower()
    host = host.removeprefix("www.")
    parts = host.split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


@lru_cache(maxsize=512)
def _ddg(query):
    r = httpx.get("https://html.duckduckgo.com/html/", params={"q": query, "kl": "es-es"},
                  headers={"User-Agent": UA}, timeout=10.0, follow_redirects=True)
    r.raise_for_status()
    results = []
    for href, title in re.findall(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', r.text, re.S):
        if "uddg=" in href:
            href = urllib.parse.unquote(re.search(r"uddg=([^&]+)", href).group(1))
        title = html.unescape(re.sub(r"<[^>]+>", "", title)).strip()
        results.append((title, href))
    return tuple(results)


def site_search(text, domains, drop=(), limit=3):
    """Top official pages for the topic of `text` on `domains` (list of registrable domains)."""
    words = keywords(text, drop)
    domains = [d for d in dict.fromkeys(domains) if d]
    if not words or not domains:
        return []
    query = " ".join(words) + " " + " OR ".join(f"site:{d}" for d in domains)
    try:
        found = _ddg(query)
    except (httpx.HTTPError, AttributeError):
        time.sleep(1)
        try:
            found = _ddg(query + " ")
        except (httpx.HTTPError, AttributeError):
            return []
    out = []
    for title, url in found:
        host = urllib.parse.urlparse(url).netloc.lower().removeprefix("www.")
        if not any(host == d or host.endswith("." + d) for d in domains):
            continue
        path = urllib.parse.urlparse(url).path
        if path.lower().endswith((".pdf", ".doc", ".docx")) and len(out) < 1:
            pass  # documents are fine, but a web page is preferred when both appear
        out.append({"titol": title, "url": url, "home": path.strip("/") == ""})
    stems = [fold(w)[:5] for w in words]

    def rank(r):
        hay = fold(r["titol"] + " " + urllib.parse.unquote(r["url"]))
        hits = sum(1 for st in stems if st in hay)
        spanish = "/es/" in r["url"]
        return (-hits, r["home"], spanish)

    out.sort(key=rank)
    return [r for r in out if not r["home"]][:limit] or out[:limit]
