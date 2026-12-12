"""Pack reproducible Digui benchmark evidence without server logs or credentials."""
import argparse
import io
import json
import tarfile
from pathlib import Path

from eval.aina.report import read_trials


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("api", type=Path)
    parser.add_argument("local", type=Path)
    parser.add_argument("report", type=Path, help="Combined output of eval.aina.report")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--chat-only", action="store_true", help="Archive a repeat of only the chat matrix")
    args = parser.parse_args()
    report = json.loads(args.report.read_text())
    manifests = [json.loads((folder / "manifest.json").read_text()) for folder in (args.api, args.local)]
    if manifests[0]["fingerprint"] != manifests[1]["fingerprint"]:
        parser.error("API and local runs used different agent code, grader or fixtures")
    profiles = {profile["id"] for manifest in manifests for profile in manifest["profiles"]}
    if profiles != set(report["profiles"]):
        parser.error("Report profiles do not match the two manifests")
    counts = {}
    for folder in (args.api, args.local):
        for row in read_trials(folder):
            statuses = counts.setdefault(row["profile"], {})
            statuses[row["status"]] = statuses.get(row["status"], 0) + 1
    for name in profiles:
        result = report["profiles"][name]["all"]
        if result["missing_trials"] or result["status"] != counts.get(name):
            parser.error(f"Incomplete run or mismatched report for {name}")

    files = {"summary.json": args.report}
    for prefix, folder in (("api", args.api), ("local", args.local)):
        for name in ("manifest.json", "trials.jsonl"):
            files[f"{prefix}/{name}"] = folder / name
    if args.chat_only:
        if report["components"]:
            parser.error("Use a chat-only report or include its component evidence")
    else:
        for name in ("admission.json", "components.jsonl", "voice-flow.json"):
            files[f"api/{name}"] = args.api / name
    payloads = {name: path.read_bytes() for name, path in files.items()}
    with tarfile.open(args.out, mode="x:gz") as archive:
        for name, payload in payloads.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(payload)
            archive.addfile(entry, io.BytesIO(payload))


if __name__ == "__main__":
    main()
