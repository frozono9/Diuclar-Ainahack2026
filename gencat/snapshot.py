"""Download a frozen snapshot of Gencat open data (SODA API, no key).

Writes data/snapshot-YYYY-MM-DD/<dataset>.json plus manifest.json (date, rows, sha256, fetched),
following the snapshot convention in docs/mcp.md so the MCP and this engine share data.

`--dataset 8gmd-gz7i --dataset 9p3b-4s2k` adds datasets to an existing snapshot and keeps the
files already listed in its manifest.
"""
import argparse
import datetime as dt
import hashlib
import json
import pathlib
import urllib.parse
import urllib.request

BASE = "https://analisi.transparenciacatalunya.cat/resource/{}.json"
DATASETS = {
    "mpt8-vn6c": "Tràmits de la Generalitat de Catalunya",
    "8gmd-gz7i": "Equipaments de Catalunya",
    "9p3b-4s2k": "Catàleg de procediments administratius de la Generalitat de Catalunya",
}
PAGE = 10000
ROOT = pathlib.Path(__file__).resolve().parent.parent / "data"


def fetch(dataset):
    rows, offset = [], 0
    while True:
        query = urllib.parse.urlencode({"$limit": PAGE, "$offset": offset, "$order": ":id"})
        with urllib.request.urlopen(f"{BASE.format(dataset)}?{query}", timeout=120) as r:
            page = json.load(r)
        rows += page
        print(f"{dataset}: {len(rows)} rows", flush=True)
        if len(page) < PAGE:
            return rows
        offset += PAGE


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", default=dt.date.today().isoformat())
    parser.add_argument("--dataset", action="append", choices=sorted(DATASETS),
                        help="Dataset to (re)download. Repeatable. Default: all.")
    args = parser.parse_args()
    out = ROOT / f"snapshot-{args.date}"
    out.mkdir(parents=True, exist_ok=True)
    path = out / "manifest.json"
    manifest = json.loads(path.read_text()) if path.exists() else {
        "date": args.date, "source": "analisi.transparenciacatalunya.cat",
        "license": "Llicència oberta d'ús d'informació - Catalunya", "files": {}}
    today = dt.date.today().isoformat()
    for dataset in args.dataset or DATASETS:
        data = json.dumps(fetch(dataset), ensure_ascii=False).encode()
        (out / f"{dataset}.json").write_bytes(data)
        manifest["files"][f"{dataset}.json"] = {
            "title": DATASETS[dataset], "rows": len(json.loads(data)),
            "sha256": hashlib.sha256(data).hexdigest(), "url": BASE.format(dataset), "fetched": today}
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
