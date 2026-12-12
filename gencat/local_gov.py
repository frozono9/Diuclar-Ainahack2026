"""Contact details for every Catalan local authority, from the Generalitat's Municat register.

Dataset 6nei-4b44 ("Dades generals dels ens locals de Catalunya") publishes each ajuntament,
consell comarcal, diputació, EMD and the AMB with address, phone, email, website and hours.
Population nuclei carry their municipality, so a village name resolves to the right ajuntament.
"""
import json
import re
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .text import fold, terms

DATASET = "https://analisi.transparenciacatalunya.cat/resource/6nei-4b44.json"
SOURCE = "https://analisi.transparenciacatalunya.cat/d/6nei-4b44"
PATH = Path(__file__).resolve().parents[1] / "data" / "local-authorities.json"
SERVICE_PATH = PATH.with_name("municipal-services.json")
TYPES = {"Municipis": "ajuntament", "Comarques": "consell_comarcal", "Províncies": "diputacio",
         "Entitats municipals descentralitzades": "emd", "Entitats metropolitanes": "entitat_metropolitana"}
FIELDS = ("nom_complert", "adre_a", "codipostal", "localitat_cp", "telefon", "e_mail", "web", "horari",
          "comarca", "provincia", "codi_ens", "municipi", "municat", "data_actualitzacio")


def _web(value):
    if not value:
        return None
    value = "https://" + re.sub(r"^(?:https?:?/*)+", "", value.strip(), flags=re.I)
    return value if "." in (urlsplit(value).hostname or "") else None


def refresh(path=PATH):
    rows, offset = [], 0
    while True:
        batch = httpx.get(DATASET, params={"$limit": 5000, "$offset": offset, "$order": ":id"}, timeout=60).json()
        rows += batch
        if len(batch) < 5000:
            break
        offset += 5000
    authorities, nuclei = [], {}
    for row in rows:
        kind = TYPES.get(row.get("nomtipus"))
        if kind and row.get("dissolt") != "S":
            record = {"tipus": kind, **{k: row[k] for k in FIELDS if row.get(k)}}
            record["web"] = _web(row.get("web"))
            record["municat"] = (row.get("municat") or {}).get("url")
            authorities.append({k: v for k, v in record.items() if v})
        elif row.get("nomtipus") in {"Nuclis", "Entitats de població"} and row.get("nom_complert") and row.get("municipi"):
            nuclei.setdefault(fold(row["nom_complert"]), set()).add(row["municipi"])
    data = {"font": SOURCE, "descarregat": datetime.now(timezone.utc).isoformat(), "ens": authorities,
            "nuclis": {name: sorted(m) for name, m in nuclei.items()}}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n")
    return data


_CACHE = None


def snapshot():
    global _CACHE
    if _CACHE is None:
        _CACHE = json.loads(PATH.read_text()) if PATH.exists() else refresh()
    return _CACHE


def web_hosts():
    """Hostnames of every local authority's published website (for the official-URL allowlist)."""
    hosts = set()
    for row in snapshot()["ens"]:
        host = urlsplit(row.get("web") or "").hostname
        if host and "." in host:
            hosts.add(host.removeprefix("www."))
    return hosts


def _uninvert(name):
    """"Tres Creus, les" -> "les tres creus"."""
    head, sep, article = name.rpartition(", ")
    if sep and article in {"el", "la", "els", "les", "l'", "l’", "es", "era", "eth", "es"}:
        return f"{article} {head}" if not article.endswith(("'", "’")) else article + head
    return name


def _names(name):
    """Fold a published name and its inverted index form ("Cogul, el" -> "el cogul")."""
    folded = _uninvert(fold(name).strip())
    out = {folded}
    for prefix in ("ajuntament de ", "ajuntament d'", "ajuntament d’", "consell comarcal del ",
                   "consell comarcal de la ", "consell comarcal de l'", "consell comarcal de ", "consell comarcal d'",
                   "conselh generau d'", "entitat municipal descentralitzada de ", "entitat municipal descentralitzada d'",
                   "diputacio de "):
        if folded.startswith(prefix):
            out.add(folded[len(prefix):])
    for article in ("el ", "la ", "els ", "les ", "l'", "l’"):
        for item in list(out):
            if item.startswith(article):
                out.add(item[len(article):])
    return out


def lookup(q, tipus=None, inici=0, limit=10):
    data = snapshot()
    target = fold(q).strip(" ?.!")
    target = {"vall d'aran": "aran", "val d'aran": "aran", "vall d’aran": "aran", "val d’aran": "aran"}.get(target, target)
    rows = [r for r in data["ens"] if not tipus or r["tipus"] == tipus]
    exact = [r for r in rows if target in _names(r.get("municipi", "")) and r["tipus"] == "ajuntament"
             or target in _names(r.get("nom_complert", "")) or target in _names(r.get("comarca", ""))
             and r["tipus"] == "consell_comarcal"]
    via_nucli = []
    if not exact:
        names = {name for key in data["nuclis"] for name in [key] if target in _names(key)}
        for municipality in sorted({m for name in names for m in data["nuclis"][name]}):
            via_nucli += [r for r in rows if r["tipus"] == "ajuntament" and r.get("municipi") == municipality]
    partial = [] if exact or via_nucli else [
        r for r in rows if target and any(target in n for n in _names(r.get("nom_complert", "")))]
    found = exact or via_nucli or partial
    end = inici + limit
    result = {"font": data["font"], "dades_actualitzades": data["descarregat"][:10], "total": len(found),
              "ens": found[inici:end], "seguent": end if end < len(found) else None}
    if via_nucli:
        result["avís"] = f"«{q}» és un nucli de població; es mostra l'ajuntament del municipi."
    if not found:
        result["estat"] = "sense_resultats"
    else:
        result["estat"] = "resultats_publicats"
    return result


_SEU_CACHE: dict[str, dict] = {}


def _seu_slug(municipi: str) -> str:
    base = _uninvert(fold(municipi).strip())
    return re.sub(r"[^a-z0-9]+", "", base)


def _load_seu_procedures(slug: str) -> dict:
    if slug in _SEU_CACHE:
        return _SEU_CACHE[slug]
    items: list[tuple[str, str]] = []
    seen_urls: set[str] = set()
    seu_root = None
    urls = [
        f"https://seu-e.cat/ca/web/{slug}/tramits-i-gestions/-/tramits/tots",
        f"https://seu-e.cat/ca/web/{slug}/govern-obert-i-transparencia/serveis-i-tramits",
    ]
    for page_url in urls:
        try:
            r = httpx.get(page_url, follow_redirects=True, timeout=12.0)
            if r.status_code != 200 or len(r.text) < 5000:
                continue
            if seu_root is None:
                seu_root = f"https://seu-e.cat/ca/web/{slug}/tramits-i-gestions"
            for href, raw_text in re.findall(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', r.text, re.S):
                if "/-/tramits/tramit/" not in href and "/serveis-i-tramits/tramits/" not in href:
                    continue
                clean_url = re.sub(r"[?&]p_auth=[^&]+", "", href)
                title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", raw_text)).strip()
                if len(title) < 4 or clean_url in seen_urls:
                    continue
                seen_urls.add(clean_url)
                items.append((title, clean_url))
        except Exception:
            continue
    data = {"seu_root": seu_root, "items": items}
    if seu_root:  # never cache a network failure: the next question retries the seu-e.cat catalogue
        _SEU_CACHE[slug] = data
    return data


_GENERIC_PROC_TERMS = {
    "llicencia", "llicencies", "sollicitud", "sollicitar", "certificat", "certificats",
    "permis", "comunicacio", "tramit", "tramits", "demanar", "demano", "pagar", "pago",
    "obtenir", "fer", "vull", "puc", "com", "on", "ajuntament", "municipi", "municipal",
    "alta", "baixa", "canvi", "renovar", "renovacio", "volant", "informe",
}


def find_municipal_procedure(auth: dict, query: str) -> dict | None:
    """Resolve a direct procedure link on the municipality's AOC seu-e.cat catalog."""
    municipi = auth.get("municipi") or auth.get("nom_complert") or ""
    if not municipi:
        return None
    slug = _seu_slug(municipi)
    data = _load_seu_procedures(slug)
    muni_terms = set(terms(municipi))
    raw_q = [t for t in terms(query) if t not in muni_terms]
    core_q = [t for t in raw_q if t not in _GENERIC_PROC_TERMS]
    if any(t.startswith("empadron") for t in raw_q):
        core_q.append("padro")
    if not core_q:
        core_q = raw_q
    best = None
    best_score = 0.0
    for title, url in data["items"]:
        t_terms = set(terms(title))
        if not t_terms or not core_q:
            continue
        core_hits = sum(
            1 for t in core_q
            if t in t_terms or any(t[:5] == x[:5] for x in t_terms if len(t) >= 5 and len(x) >= 5)
        )
        if core_hits == 0:
            continue
        precision = core_hits / len(t_terms)
        if precision < 0.14:
            continue
        bonus = sum(1 for t in raw_q if t in t_terms and t in _GENERIC_PROC_TERMS) * 0.25
        if any(t.startswith("empadron") for t in raw_q) and not ({"volant", "certificat"} & set(raw_q)):
            if "alta" in t_terms:
                bonus += 0.35
        score = (core_hits / len(core_q)) + 0.2 * core_hits + bonus + 0.5 * precision
        if score > best_score:
            best_score = score
            best = (title, url)
    if best and best_score >= 0.75:
        return {"titol": best[0], "url": best[1], "exact": True}
    if data["seu_root"]:
        return {"titol": f"Catàleg de tràmits · {auth.get('nom_complert', municipi)}", "url": data["seu_root"], "exact": False}
    return None


@lru_cache(maxsize=1)
def municipal_services():
    """Load official resources for municipal services outside the tràmits catalogue."""
    return json.loads(SERVICE_PATH.read_text(encoding="utf-8"))


def find_municipal_service(query):
    """Match a verified topic in a named place before falling back to general discovery."""
    text = fold(query).replace("’", "'")
    for service in municipal_services():
        names = [service["municipi"], *service.get("alies", [])]
        locations = "|".join(re.escape(fold(name)) for name in names)
        if not re.search(rf"\b(?:a|en|de|del)\s+(?:l')?(?:{locations})\b", text):
            continue
        if all(any(re.search(rf"\b{re.escape(keyword)}", text) for keyword in group)
               for group in service["temes"]):
            return service
    return None
