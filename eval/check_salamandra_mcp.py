"""Exercise the real interactive CLI, Ollama model, stdio transport and official publishers."""
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
QUESTIONS = [
    "Segons Optimot, com es diu «escoba» en català?",
    "Per al tràmit 11090, quina és la pàgina concreta per fer-lo a Abella de la Conca?",
    "I a Abrera?",
]


def main():
    response = httpx.get("https://analisi.transparenciacatalunya.cat/resource/re9t-u2qe.json",
                         params={"$select": "municipi,data,hora_inici_atencio,hora_fi_atencio",
                                 "$order": "data DESC,:id", "$limit": 1}, timeout=15)
    response.raise_for_status()
    visit = response.json()[0]
    day = visit["data"][:10]
    questions = [*QUESTIONS, f"A quina hora passa l’OAC mòbil per {visit['municipi']} el {day}?"]
    questions.append("Com em puc subscriure al butlletí INCAVI al dia?")
    run = subprocess.run([sys.executable, "-m", "gencat.cli", "--mcp", "--debug"],
                         input="\n".join(questions) + "\n\n", text=True, capture_output=True,
                         cwd=ROOT, timeout=600)
    turns = run.stdout.split("Tu> ")[1:6]
    checks = {
        "translation": len(turns) > 0 and all(s in turns[0] for s in ("escombra", "Enciclopèdia Catalana")),
        "municipal_procedure": len(turns) > 1 and "seu-e.cat/web/abelladelaconca/tramits" in turns[1],
        "municipal_followup": len(turns) > 2 and "ajuntamentabrera.cat" in turns[2],
        "published_office_visit": len(turns) > 3 and all(s in turns[3] for s in
            (day, visit["municipi"], visit["hora_inici_atencio"], visit["hora_fi_atencio"]))
            and "MCP consultar_oac_mobil" in run.stderr,
        "newsletter": len(turns) > 4 and "INCAVI al dia" in turns[4] and "invitationautoregister.do#check-but-" in turns[4]
                      and "MCP consultar_butlletins" in run.stderr,
        "used_mcp": "MCP consultar_optimot" in run.stderr and run.stderr.count("MCP consultar_tramit_municipal") >= 2,
    }
    evidence = {"model": os.environ.get("GENCAT_LLM", "ollama:ainahack-salamandra:2606-q5"),
                "questions": questions, "official_calendar_row": visit, "stdout": run.stdout, "stderr": run.stderr, "checks": checks}
    path = ROOT / "eval/results/salamandra-mcp-chat.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
    print(checks)
    if run.returncode or not all(checks.values()):
        sys.exit(1)


if __name__ == "__main__":
    main()
