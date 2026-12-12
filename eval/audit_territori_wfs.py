"""Audit one bounded feature read per publicly advertised Territori WFS layer."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from time import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.territori import SERVICES, _catalogue, geography


def check(job):
    service, layer = job
    try:
        result = geography("elements", service, layer, None, None, None, False, 0, 1)
        status = {key: result[key] for key in ("estat", "total", "http_font", "url_consulta", "instant_font", "camps_publicats")
                  if key in result}
        status["mostres_retornades"] = len(result.get("resultats", []))
    except (httpx.HTTPError, ValueError, KeyError, SyntaxError, TypeError) as error:
        status = {"estat": "font_no_disponible", "error": type(error).__name__}
        if isinstance(error, httpx.HTTPStatusError):
            status["http_font"] = error.response.status_code
    return service, layer, status


def main():
    hour = int(time()) // 3600
    services = {}
    jobs = []
    for service in SERVICES:
        source, layers = _catalogue(service, hour)
        services[service] = {"font_cataleg": source, "capes": {}}
        jobs.extend((service, layer) for layer in layers)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for service, layer, status in pool.map(check, jobs):
            services[service]["capes"][layer] = status
            print(service, layer, status["estat"], status.get("http_font", ""), flush=True)
    totals = dict(Counter(status["estat"] for row in services.values() for status in row["capes"].values()))
    report = {"comprovada": datetime.now(timezone.utc).isoformat(), "total": len(jobs),
              "metode": "GetFeature en JSON, un element amb atributs i sense filtre geogràfic",
              "resum": totals, "serveis": services}
    target = ROOT / "data/territori-wfs-audit.json"
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    temporary.replace(target)
    print(report["total"], totals)


if __name__ == "__main__":
    main()
