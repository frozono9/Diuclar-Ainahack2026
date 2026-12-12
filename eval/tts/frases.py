"""The 20 test sentences of the TTS comparison, taken from Digui's own words in the layer C dev traces.

Each item is text the agent said in a dev voice run (never test), checked against the traces so the set cannot drift
from what Digui really says. `spoken` is what the TTS receives, one sentence per entry: gencat.voz.normalitzador.dir_en_veu, as in the
pipeline. Items with `listen` are the five the owner compares by ear.

  uv run python -m eval.tts.frases --traces <T-2711-voz>/eval/results --out eval/tts/frases.jsonl
"""
import argparse
import glob
import json
import pathlib

from gencat.voz.matxa import SENTENCES
from gencat.voz.normalitzador import dir_en_veu

# (id, category, text, listen). A text with several lines is one agent turn: the TTS gets it sentence by sentence.
ITEMS = [
    ("01-salutacio", "salutació", "Generalitat de Catalunya, bon dia. Sóc l'assistent virtual. En què el puc ajudar?", True),
    ("02-modalitats", "llista de modalitats",
     "Per al títol de família nombrosa hi ha tres modalitats. Quina necessites?\n\n1. Demanar el títol per primera vegada.\n"
     "2. Renovar el títol (per caducitat o per canvis en la unitat familiar).\n"
     "3. Demanar un certificat del títol (de vigència, històric o transitori).", True),
    ("03-import", "imports",
     "La llicència de pesca recreativa de superfície té taxes que van des de 3,25 € per un dia fins a 75,40 € per quatre anys.",
     True),
    ("04-termini", "dates i terminis",
     "El termini per presentar al·legacions és del 19 al 30 d'octubre de 2026, tots dos inclosos.", True),
    ("05-dades", "DNI, telèfon, codi postal i pregunta",
     "- DNI: 30766038L\n- Telèfon: 691744289\n- Codi postal: 25004\n\nLes dades són correctes?", True),
    ("06-idcat", "sigles", "Per internet cal tenir certificat digital o l'idCAT Mòbil.", False),
    ("07-oac", "sigles", "No trobo cap tràmit que es pugui fer a l'OAC de Lleida.", False),
    ("08-soc", "sigles", "Per inscriure's com a demandant d'ocupació, cal fer-ho presencialment a una oficina del SOC.", False),
    ("09-rgc", "sigles i número de registre", "El número de registre és RGC-2026-000237.", False),
    ("10-dni-nie", "sigles", "Ara necessito el teu DNI o NIE.", False),
    ("11-taxa", "imports", "La taxa és de 55,60 euros.", False),
    ("12-resolucio", "dates", "El termini per resoldre la sol·licitud és el 2 de juny de 2027.", False),
    ("13-antelacio", "terminis",
     "Per al permís de viatge a l'estranger per a menors, cal presentar-lo amb una antelació màxima de 90 dies i mínima de 7 dies abans de l'inici del viatge.",
     False),
    ("14-avis", "terminis", "En 30 a 40 dies rebràs un avís per correu electrònic o SMS i podràs descarregar la resolució.",
     False),
    ("15-adreca", "adreça i codi postal", "- Adreça: Carrer del Sol, 24, 08227 Terrassa", False),
    ("16-telefon", "xifres", "El telèfon ha de tenir 9 xifres i començar per 6, 7, 8 o 9.", False),
    ("17-teclat", "instrucció del teclat",
     "Quan et demani el DNI, el telèfon, el codi postal o l'IBAN, els pots teclejar al teclat i acabar amb el coixinet.",
     False),
    ("18-confirmar", "pregunta", "Em pots confirmar que vols presentar la sol·licitud amb aquestes dades?", False),
    ("19-modalitat", "pregunta curta", "Quina modalitat necessites?", False),
    ("20-rgc-canal", "frase llarga",
     "La renda garantida de ciutadania es pot sol·licitar per internet o presencialment a l'Oficina de Treball del seu municipi.",
     False),
]


def agent_texts(traces):
    """(task_id, agent turn text) for every agent turn in the dev voice traces."""
    for f in sorted(glob.glob(str(pathlib.Path(traces) / "vozC-dev*" / "*.jsonl"))):
        if "scores" in pathlib.Path(f).name:
            continue
        for line in open(f):
            r = json.loads(line)
            assert r["task_id"].startswith("dev-"), (f, r["task_id"])
            for t in r["turns"]:
                if t["role"] == "agent":
                    yield r["task_id"], t["text"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--traces", required=True)
    ap.add_argument("--out", default="eval/tts/frases.jsonl")
    a = ap.parse_args()
    turns = list(agent_texts(a.traces))
    with open(a.out, "w") as out:
        for id_, cat, text, listen in ITEMS:
            lines = [ln for ln in text.split("\n") if ln.strip()]
            src = sorted({tid for tid, t in turns if all(ln in t for ln in lines)})
            assert src, f"{id_}: not in the dev traces"
            # one line at a time, as the agent's sentences reach the normaliser; then the TTS's own sentence split
            spoken = [p.strip() for ln in lines for p in SENTENCES.split(dir_en_veu(ln, "ca")) if p.strip()]
            out.write(json.dumps({"id": id_, "categoria": cat, "text": text, "spoken": spoken, "listen": listen,
                                  "font": src[:3]}, ensure_ascii=False) + "\n")
    print(f"{len(ITEMS)} items → {a.out}")


if __name__ == "__main__":
    main()
