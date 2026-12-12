"""Verify the published forestry and vegetation layers using numeric keys only."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from time import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.audit_agriculture_wfs import check
from gencat.forestry import LOT_LAYERS, MAPS_CONFIG
from gencat.territori import _catalogue


def main():
    hour = int(time()) // 3600
    natural = {layer for service, layer, *_ in MAPS_CONFIG.values() if service == "ESPAIS_NATURALS"}
    jobs = []
    sources = {}
    for service in ("VEGETACIO", "ESPAIS_NATURALS"):
        sources[service], catalog = _catalogue(service, hour)
        selected = list(catalog) if service == "VEGETACIO" else sorted(
            set(catalog) & (natural | set(LOT_LAYERS.values())))
        jobs.extend((service, layer) for layer in selected)
    with ThreadPoolExecutor(max_workers=5) as pool:
        evidence = dict(zip((layer for _, layer in jobs),
                            pool.map(lambda job: check(job[1], hour, service=job[0]), jobs), strict=True))
    summary = dict(Counter(row["estat"] for row in evidence.values()))
    output = {"fonts": sources, "comprovada": datetime.now(timezone.utc).isoformat(), "total": len(evidence),
              "resum": summary, "capes": evidence}
    path = ROOT / "data/forestry-wfs-audit.json"
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n")
    temp.replace(path)
    print(output["total"], summary)


if __name__ == "__main__":
    main()
