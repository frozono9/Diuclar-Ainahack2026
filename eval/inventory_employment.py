"""Refresh the on-disk fallback for public examination calls."""
import json
from pathlib import Path

from gencat.employment import collect_inventory


def main():
    result = collect_inventory()
    path = Path(__file__).resolve().parents[1] / "data/employment-calls.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(path)
    for lang, entries in result["convocatories"].items():
        print(lang, len(entries), "pages,", sum("error" in e for e in entries), "errors")


if __name__ == "__main__":
    main()
