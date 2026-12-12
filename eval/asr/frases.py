"""Capa B: Catalan phone-call phrases with the entities the agent must get right, for TTS → channel → ASR.

Built from the `train` personas (never dev or test), so nothing here leaks the benchmark. Each phrase is written
the way a caller says it (numbers in words, DNI letters by name) for the TTS, and carries the entities in their
canonical form for scoring.

  python -m eval.asr.frases --out eval/asr/frases.jsonl
"""
import argparse
import json
import pathlib
import random
import re

from num2words import num2words

DIGITS = ["zero", "u", "dos", "tres", "quatre", "cinc", "sis", "set", "vuit", "nou"]
LETTERS = {"A": "a", "B": "be", "C": "ce", "D": "de", "E": "e", "F": "efa", "G": "ge", "H": "hac", "I": "i",
           "J": "jota", "K": "ca", "L": "ela", "M": "ema", "N": "ena", "O": "o", "P": "pe", "Q": "cu", "R": "erra",
           "S": "essa", "T": "te", "U": "u", "V": "ve", "W": "ve doble", "X": "ics", "Y": "i grega", "Z": "zeta"}
MESOS = ["gener", "febrer", "març", "abril", "maig", "juny", "juliol", "agost", "setembre", "octubre", "novembre",
         "desembre"]
TRAMITS = ["la renda garantida de ciutadania", "el títol de família nombrosa", "el títol de família monoparental",
           "una cita a l'oficina de treball", "la targeta de discapacitat", "l'ajut al lloguer"]
VOICES = [0, 1, 2, 3, 4, 5, 6, 7]  # LaFresCat: balear, central, nord-occidental and valencià, two speakers each


def digits_words(s):
    return " ".join(DIGITS[int(c)] for c in s if c.isdigit())


def dni_words(dni):
    out = []
    for c in dni:
        out.append(DIGITS[int(c)] if c.isdigit() else LETTERS[c.upper()])
    return " ".join(out)


def phone_words(p):
    p = re.sub(r"\D", "", p)
    # callers group a mobile number as 3-2-2-2 and say the groups as numbers ("sis-cents seixanta-dos, quaranta-u...")
    groups = [p[:3], p[3:5], p[5:7], p[7:]]
    return ", ".join(num2words(int(g), lang="ca") if not g.startswith("0") else digits_words(g) for g in groups)


def date_words(text):
    m = re.match(r"(\d+) d(?:e |')(\w+) de (\d{4})", text)
    day, month, year = int(m.group(1)), m.group(2), int(m.group(3))
    de = "d'" if month[0] in "aeiou" else "de "
    return (f"{num2words(day, lang='ca')} {de}{month} de {num2words(year, lang='ca')}",
            f"{year:04d}-{MESOS.index(month) + 1:02d}-{day:02d}")


def phrases(train_path, seed=0):
    rng = random.Random(seed)
    tasks = [json.loads(l) for l in open(train_path)]
    people = [t["persona"]["fets_si_pregunta"] for t in tasks
              if t["tipus"] == "gestio" and t["idioma"] == "ca" and "DNI/NIE" in t["persona"]["fets_si_pregunta"]]
    out = []
    for i, f in enumerate(people[:24]):
        voice = VOICES[i % len(VOICES)]
        dni = re.sub(r"\s", "", f["DNI/NIE"])
        phone = re.sub(r"\D", "", f["telèfon"])
        cp = f["codi postal"]
        items = [
            (f"Em dic {f['nom']} {f['cognoms']}.", [("nom", f"{f['nom']} {f['cognoms']}")]),
            (f"El meu DNI és el {dni_words(dni)}.", [("dni", dni)]),
            (f"El meu telèfon és el {phone_words(phone)}.", [("telefon", phone)]),
            (f"Visc a {f['municipi']}, codi postal {digits_words(cp)}.", [("municipi", f["municipi"]), ("codi_postal", cp)]),
            (f"Voldria demanar {rng.choice(TRAMITS)}.", []),
        ]
        if "data de naixement" in f:
            words, iso = date_words(f["data de naixement"])
            items.append((f"Vaig néixer el {words}.", [("data", iso)]))
        for j, (text, ents) in enumerate(items):
            out.append({"id": f"f{i:02d}-{j}", "voice": voice, "text": text,
                        "entities": [{"type": k, "value": v} for k, v in ents]})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--train", default="eval/bench/tasks/train.jsonl")
    ap.add_argument("--out", default="eval/asr/frases.jsonl")
    args = ap.parse_args()
    rows = phrases(args.train)
    pathlib.Path(args.out).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    print(f"{len(rows)} phrases, {sum(len(r['entities']) for r in rows)} entities -> {args.out}")


if __name__ == "__main__":
    main()
