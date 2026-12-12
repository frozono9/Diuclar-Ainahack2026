"""Audit advertised agriculture layers using only the publisher's numeric feature key."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from time import time
from xml.etree.ElementTree import ParseError

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.territori import _catalogue, _schema, _wfs

RESTRICTED_FIELDS = {"NIF", "NIF_XIFRAT", "DATA_NAIX"}


def check(layer, hour, service="AGRICULTURA"):
    evidence = {}
    try:
        _, fields = _schema(service, layer, hour)
        evidence["camps_sensibles_al_publicador"] = sorted(RESTRICTED_FIELDS.intersection(fields))
        key = next((name for name in ("OBJECTID", "ID") if fields.get(name) in
                    {"xsd:decimal", "xsd:integer", "xsd:long", "xsd:int"}), None)
        if not key:
            return {**evidence, "estat": "mostra_no_verificada", "motiu": "sense_clau_numerica_publicada"}
        _, _, raw = _wfs(service, "GetFeature", typeNames=f"{service}:{layer}",
                         count=1, outputFormat="application/json", propertyName=key, timeout=20)
        payload = json.loads(raw)
        if payload.get("type") != "FeatureCollection":
            raise ValueError("Resposta WFS inesperada.")
        count = len(payload["features"])
        return {**evidence, "estat": "mostra_publicada" if count else "sense_resultats",
                "total_font": payload.get("numberMatched"), "mostres_retornades": count}
    except httpx.HTTPStatusError as error:
        return {**evidence, "estat": "capa_no_disponible", "http_font": error.response.status_code}
    except (httpx.HTTPError, ValueError, TypeError, KeyError, ParseError) as error:
        return {**evidence, "estat": "mostra_no_verificada", "motiu": type(error).__name__}


def main():
    hour = int(time()) // 3600
    source, layers = _catalogue("AGRICULTURA", hour)
    with ThreadPoolExecutor(max_workers=5) as pool:
        entries = dict(zip(layers, pool.map(lambda layer: check(layer, hour), layers), strict=True))
    counts = dict(Counter(row["estat"] for row in entries.values()))
    result = {"comprovada": datetime.now(timezone.utc).isoformat(), "font": source,
              "total": len(entries), "resum": counts, "capes": entries}
    path = ROOT / "data/agriculture-wfs-audit.json"
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    temp.replace(path)
    print(result["total"], counts)


if __name__ == "__main__":
    main()
