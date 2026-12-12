"""Check published access routes and public page-read outcomes for digital operations."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gencat.digital import operations
from gencat.discovery import _download, official_url, read_page


def client_route(soup, guide, target, route):
    base, page = urlsplit(guide), urlsplit(target)
    if ((base.scheme, base.netloc) != (page.scheme, page.netloc) or page.path.strip("/") != route
            or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", route)):
        return None
    for tag in soup.select("script[src]"):
        source = urljoin(guide, tag["src"])
        asset = urlsplit(source)
        if (asset.scheme, asset.netloc) != (base.scheme, base.netloc) or not re.fullmatch(
            r"/main(?:-es2015)?\.[a-f0-9]+\.js", asset.path
        ):
            continue
        fetched, _, content = _download(source, max_bytes=4_000_000)
        if re.search(rb'\bpath\s*:\s*"' + re.escape(route.encode("ascii")) + rb'"', content):
            return fetched
    return None


def check(row):
    outcome = {"guia": "no_verificada", "destinacio": "no_verificada", "font": row["font"], "url": row["url"]}
    try:
        url, _, body = _download(row["font"])
        soup = BeautifulSoup(body, "html.parser")
        linked = {urljoin(url, a["href"].strip()).rstrip("/") for a in soup.select("a[href]")}
        secure_links = {"https" + link[4:] for link in linked if link.startswith("http://")}
        if row["font"] == row["url"] or row["url"].rstrip("/") in linked | secure_links:
            outcome["guia"] = "enllac_confirmat"
        elif row.get("ruta_client") and (asset := client_route(soup, url, row["url"], row["ruta_client"])):
            outcome.update(guia="ruta_client_confirmada", font_client=asset)
        else:
            outcome["guia"] = "enllac_no_trobat"
        outcome["font_final"] = url
    except (httpx.HTTPError, ValueError):
        outcome["guia"] = "font_no_disponible"
    if row.get("operador_extern"):
        if outcome["guia"] == "enllac_confirmat":
            outcome["destinacio"] = "enllac_extern_publicat"
        return row["id"], outcome
    try:
        page = read_page(row["url"])
        outcome.update(destinacio=page["estat"], url_final=page["url"])
    except httpx.HTTPStatusError as error:
        status = error.response.status_code
        outcome.update(http_destinacio=status,
                       destinacio="autenticacio_requerida" if status == 401 else "font_no_disponible")
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        outcome["destinacio"] = "font_no_disponible"
    if outcome["destinacio"] == "font_no_disponible" and row.get("redireccio_identificacio"):
        try:
            target = row["url"]
            with httpx.Client(timeout=7) as client:
                for _ in range(4):
                    response = client.head(target)
                    if not response.is_redirect or not (location := response.headers.get("location")):
                        break
                    target = urljoin(target, location)
                    if urlsplit(target).hostname == row["redireccio_identificacio"]:
                        outcome.update(destinacio="autenticacio_requerida", domini_identificacio=urlsplit(target).hostname)
                        break
                    if not official_url(target):
                        break
        except httpx.HTTPError:
            pass
    return row["id"], outcome


def main():
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = dict(pool.map(check, operations()))
    report = {"comprovada": datetime.now(timezone.utc).isoformat(), "operacions": results}
    path = ROOT / "data/digital-operation-audit.json"
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    temp.replace(path)
    for identifier, outcome in results.items():
        print(identifier, outcome["guia"], outcome["destinacio"])


if __name__ == "__main__":
    main()
