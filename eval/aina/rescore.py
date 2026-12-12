"""Regrade saved trials offline, retaining their original status and execution provenance."""
import argparse
import hashlib
import json
import shutil
from pathlib import Path

from eval.aina.report import read_attempts
from eval.aina.run import score_trial
from eval.aina.suite import ROOT, load_tasks


def rescore(source, out):
    manifest_path = source / "manifest.json"
    original = json.loads(manifest_path.read_text())
    task_path = ROOT / "tasks.json"
    digest = hashlib.sha256(task_path.read_bytes()).hexdigest()
    if original["fingerprint"]["eval/aina/tasks.json"] != digest:
        raise ValueError("This run used different task inputs or expectations")
    tasks = {task["id"]: task for task in load_tasks()}
    attempts = read_attempts(source)
    if not attempts:
        raise ValueError("No complete trials to rescore")
    rescored = []
    for row in attempts:
        record = {**row, "original_status": row["status"]}
        if row.get("error") and not row.get("execution_error"):
            record["execution_error"] = (
                "replay_uncovered" if row["status"] == "ungraded" else row["status"])
        rescored.append(score_trial(record, tasks[row["task"]]))
    grader_files = (ROOT / "suite.py", ROOT / "run.py", ROOT / "rescore.py",
                    Path("gencat/text.py"), Path("gencat/voz/itn.py"), Path("gencat/voz/frases.py"),
                    Path("eval/bench/orchestrator.py"))
    manifest = {
        **original,
        "rescore": {
            "source": str(source),
            "source_manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
            "source_trials_sha256": hashlib.sha256((source / "trials.jsonl").read_bytes()).hexdigest(),
            "grader_sha256": {file.name: hashlib.sha256(file.read_bytes()).hexdigest() for file in grader_files},
        },
    }
    out.mkdir(parents=True, exist_ok=False)
    with (out / "trials.jsonl").open("x") as stream:
        for row in rescored:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    if (source / "components.jsonl").is_file():
        shutil.copyfile(source / "components.jsonl", out / "components.jsonl")
    print(f"{len(rescored)} attempts rescored")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    rescore(args.source, args.out)


if __name__ == "__main__":
    main()
