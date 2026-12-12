"""Check that every published directory label retrieves its destination."""
import json
from pathlib import Path

from gencat.directories import search_directories

ROOT = Path(__file__).resolve().parents[1]


def main():
    snapshot = json.loads((ROOT / "data/service-directories.json").read_text())
    labels = {}
    for page in snapshot["directories"]:
        for url, label in page["links"].items():
            labels.setdefault(label, set()).add(url)
    cases = []
    for label, expected in labels.items():
        actual = [r["url"] for r in search_directories(label)]
        cases.append({"label": label, "expected": sorted(expected), "returned": actual,
                      "missing": sorted(expected.difference(actual))})
    missing = [c for c in cases if c["missing"]]
    output = ROOT / "eval/results/directory-search.json"
    output.write_text(json.dumps({"date": snapshot["date"], "cases": cases},
                                 ensure_ascii=False, indent=2) + "\n")
    print(len(labels), "labels,", len(missing), "with at least one missing URL")
    for case in missing:
        print(case["label"], len(case["missing"]))


if __name__ == "__main__":
    main()
