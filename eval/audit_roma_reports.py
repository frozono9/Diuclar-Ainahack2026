"""Check each file currently linked from the published ROMA statistics index."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from time import time

import httpx
from pypdf.errors import PdfReadError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gencat.farm_machinery import STATS, _report_pdf, _reports, read_numeric_report


def check(report):
    try:
        if report["tipus"] in {"mensual", "inspeccio"}:
            _, rows, unresolved = read_numeric_report(report)
            status = "format_no_reconegut" if not rows else "resultat_parcial" if unresolved else "dades_verificades"
            return {"estat": status, "files": len(rows), "files_no_verificades": unresolved}
        pdf = _report_pdf(report)
        return {"estat": "document_verificat", "pagines": len(pdf.pages)}
    except httpx.HTTPStatusError as error:
        return {"estat": "document_no_disponible", "http_font": error.response.status_code}
    except (httpx.HTTPError, ValueError, PdfReadError, KeyError, TypeError) as error:
        return {"estat": "lectura_no_verificada", "motiu": type(error).__name__}


def main():
    reports = _reports(int(time()) // 3600)
    with ThreadPoolExecutor(max_workers=5) as pool:
        evidence = {report["url"]: row for report, row in zip(reports, pool.map(check, reports), strict=True)}
    summary = dict(Counter(row["estat"] for row in evidence.values()))
    result = {"font": STATS, "comprovada": datetime.now(timezone.utc).isoformat(),
              "total": len(evidence), "resum": summary, "informes": evidence}
    path = ROOT / "data/roma-report-audit.json"
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    temp.replace(path)
    print(result["total"], summary)


if __name__ == "__main__":
    main()
