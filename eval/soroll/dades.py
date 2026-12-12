"""Shared assets for the noise studies: clean caller utterances and noise beds, outside git.

    uv run --extra voz python -m eval.soroll.dades [--root ~/.cache/ainahack26/soroll] [--skip-download]

Writes (16 kHz mono PCM16):
  veu/<id>.wav + veu/manifest.jsonl   {"id","text","speaker","source","lang","entities"?,"split"}
      - Matxa-TTS v2 (16 Catalan voices): the demo scripts, eval/asr/frases.jsonl (DNI, phone, postal code…),
        procedure requests, municipalities and short answers ("sí", "la segona"…). `text` is what was said
        (numbers in words, as the caller says them).
      - Vermut (the MN5 TTS server, if TTS_URL answers): a few Spanish lines.
      - OpenSLR 69 (Google, CC BY-SA 4.0): real human Catalan read speech, fetched member by member with HTTP
        range requests (the zips are 1 GB; only ~200 files are read).
  soroll/<kind>/<name>.wav + soroll/manifest.jsonl   {"path","kind","source","licence","dur_s"}
      - babble: 8 OpenSLR talkers summed (two beds, disjoint talkers); talker: one OpenSLR voice;
      - cafeteria/restaurant/meeting/square/traffic: DEMAND channel 1 (Zenodo 1227121, CC BY 4.0).
  The speakers in veu/ never appear in soroll/ (no leakage between the voice and the noise).
  `split` ("tune"/"test") alternates by speaker inside each source, so a threshold tuned on one half can be
  checked on the other.
  READY when a first usable set exists.
"""
import argparse
import io
import json
import os
import pathlib
import random
import re
import threading
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor

import numpy as np

ROOT = pathlib.Path(os.environ.get("SOROLL_ROOT", pathlib.Path.home() / ".cache/ainahack26/soroll"))
SR = 16000
OPENSLR = {"f": "https://www.openslr.org/resources/69/ca_es_female.zip",
           "m": "https://www.openslr.org/resources/69/ca_es_male.zip"}
DEMAND = {"cafeteria": "PCAFETER", "restaurant": "PRESTO", "meeting": "OMEETING", "square": "SPSQUARE",
          "traffic": "STRAFFIC"}
DEMAND_URL = "https://zenodo.org/api/records/1227121/files/{}_16k.zip/content"

# What a 012 caller says, in words as they would say it (Matxa reads digits poorly; the ITN turns them back).
DEMO = [
    ("Quin percentatge de recollida selectiva va fer Barcelona el dos mil vint-i-quatre?", ["Barcelona"]),
    ("I el percentatge de recollida selectiva a la ciutat de Badalona?", ["Badalona"]),
    ("I a Badalona?", ["Badalona"]),
    ("Quants punts percentuals de diferència hi ha entre Barcelona i Badalona?", ["Barcelona", "Badalona"]),
    ("Quin percentatge de recollida selectiva va fer Badalona el dos mil vint-i-quatre?", ["Badalona"]),
    ("Vull parlar amb una persona, si us plau.", []),
    ("Vull parlar amb una persona.", []),
    ("Envia'm els resultats i l'enllaç oficial per missatge.", []),
    ("Quins passos he de seguir si he perdut la targeta sanitària individual?", ["targeta sanitària"]),
    ("Envia'm els passos per missatge.", []),
    ("Sí, si us plau.", []),
    ("Era això, gràcies.", []),
    ("Vull renovar el títol de família nombrosa. Em pots dir quins passos he de seguir?", ["família nombrosa"]),
    ("La segona, renovar el títol.", []),
    ("Necessito demanar-lo per primera vegada.", []),
    ("Em pots enviar el link?", []),
    ("Envia'm l'enllaç.", []),
    ("Vull demanar el títol de família nombrosa.", ["família nombrosa"]),
    ("En quin tràmit em pots ajudar?", []),
    ("He perdut la targeta sanitària.", ["targeta sanitària"]),
]
SHORT = ["Sí.", "No.", "La segona.", "La primera.", "La tercera.", "D'acord.", "Gràcies.", "Adéu.", "Pots repetir?",
         "Sí, això mateix.", "No, gràcies.", "Perfecte, moltes gràcies.", "Com dius?", "Exacte.", "Molt bé.",
         "Sí, envia-me'l.", "No, ja està."]
TRAMITS = [
    ("Vull renovar la T-jove.", ["T-jove"]),
    ("Com puc demanar la T-jove?", ["T-jove"]),
    ("Necessito una cita prèvia per renovar el DNI.", ["DNI"]),
    ("Com em puc empadronar a Girona?", ["Girona"]),
    ("Vull demanar l'ajut per al lloguer.", ["lloguer"]),
    ("Com puc sol·licitar la renda garantida de ciutadania?", ["renda garantida"]),
    ("Vull demanar el carnet jove.", ["carnet jove"]),
    ("Com puc obtenir l'idCAT?", ["idCAT"]),
    ("Vull sol·licitar el bo social de l'aigua.", ["bo social"]),
    ("Quan surten les beques de menjador?", ["beques de menjador"]),
    ("Com demano el títol de família monoparental?", ["família monoparental"]),
    ("Vull saber com està la meva sol·licitud.", []),
    ("Necessito el certificat d'empadronament.", ["empadronament"]),
    ("On puc fer la preinscripció a la llar d'infants?", ["llar d'infants"]),
    ("Vull demanar l'ajut per als llibres de text del meu fill.", ["llibres de text"]),
    ("Com puc canviar de metge de capçalera?", ["metge de capçalera"]),
    ("Vull inscriure'm com a demandant d'ocupació.", ["demandant d'ocupació"]),
    ("Com es tramita la llicència de pesca?", ["llicència de pesca"]),
    ("Vull demanar hora per passar la ITV.", ["ITV"]),
    ("Em podeu dir on és l'oficina de Treball més propera?", ["oficina de Treball"]),
    ("Quins papers necessito per a la prestació per fill a càrrec?", ["fill a càrrec"]),
    ("Vull presentar una queixa a l'Agència Catalana del Consum.", ["Agència Catalana del Consum"]),
]
MUNICIPIS = [
    ("Visc a Sabadell.", ["Sabadell"]),
    ("Sóc de l'Hospitalet de Llobregat.", ["Hospitalet de Llobregat"]),
    ("I a Terrassa?", ["Terrassa"]),
    ("I a Mataró?", ["Mataró"]),
    ("Quin percentatge de recollida selectiva va fer Lleida el dos mil vint-i-tres?", ["Lleida"]),
    ("I a Tarragona?", ["Tarragona"]),
    ("Visc a Sant Cugat del Vallès.", ["Sant Cugat del Vallès"]),
    ("Sóc de Vilanova i la Geltrú.", ["Vilanova i la Geltrú"]),
    ("I a Reus?", ["Reus"]),
    ("Visc a Santa Coloma de Gramenet.", ["Santa Coloma de Gramenet"]),
    ("I a Cornellà?", ["Cornellà"]),
    ("Visc a Manresa.", ["Manresa"]),
]
SPANISH = [
    ("Quiero hablar con una persona, por favor.", []),
    ("He perdido la tarjeta sanitaria, ¿qué tengo que hacer?", ["tarjeta sanitaria"]),
    ("¿Qué porcentaje de recogida selectiva hizo Barcelona en dos mil veinticuatro?", ["Barcelona"]),
    ("Sí, por favor.", []),
    ("No, gracias.", []),
    ("La segunda.", []),
    ("Quiero renovar el título de familia numerosa.", ["familia numerosa"]),
    ("¿Me puedes enviar el enlace?", []),
    ("Vivo en Badalona.", ["Badalona"]),
    ("Necesito cita previa para renovar el DNI.", ["DNI"]),
]


# --------------------------------------------------------------------------- reading members of remote zips

class RangeFile(io.RawIOBase):
    """A read-only, seekable view of a URL served with byte ranges (enough for zipfile)."""

    def __init__(self, url, block=1 << 20):
        self.url, self.block, self.pos, self.cache = url, block, 0, {}
        req = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(req, timeout=60) as r:
            self.size = int(r.headers["Content-Length"])
            self.url = r.geturl()  # follow redirects once

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, off, whence=0):
        self.pos = {0: off, 1: self.pos + off, 2: self.size + off}[whence]
        return self.pos

    def _blockdata(self, i):
        if i not in self.cache:
            lo, hi = i * self.block, min(self.size, (i + 1) * self.block) - 1
            for attempt in range(4):
                try:
                    req = urllib.request.Request(self.url, headers={"Range": f"bytes={lo}-{hi}"})
                    with urllib.request.urlopen(req, timeout=120) as r:
                        self.cache[i] = r.read()
                    break
                except OSError:
                    if attempt == 3:
                        raise
            if len(self.cache) > 64:
                self.cache.pop(next(iter(self.cache)))
        return self.cache[i]

    def readinto(self, b):
        n = min(len(b), self.size - self.pos)
        if n <= 0:
            return 0
        out, got = memoryview(b), 0
        while got < n:
            i, off = divmod(self.pos, self.block)
            data = self._blockdata(i)[off:off + n - got]
            out[got:got + len(data)] = data
            got += len(data)
            self.pos += len(data)
        return got


def remote_zip(url, block=1 << 20):
    return zipfile.ZipFile(io.BufferedReader(RangeFile(url, block), buffer_size=block))


# --------------------------------------------------------------------------- audio helpers

def to16k(wav, sr):
    from scipy.signal import resample_poly
    wav = np.asarray(wav, dtype=np.float64)
    if wav.ndim > 1:
        wav = wav[:, 0]
    if sr != SR:
        g = np.gcd(int(sr), SR)
        wav = resample_poly(wav, SR // g, int(sr) // g)
    return wav


def trim(wav, thr_db=-40):
    """Leading and trailing silence off, 20 ms frames below thr_db relative to the loudest frame."""
    n = len(wav) // 320
    if n < 2:
        return wav
    e = 10 * np.log10(np.mean(wav[:n * 320].reshape(n, 320) ** 2, axis=1) + 1e-12)
    on = np.flatnonzero(e > e.max() + thr_db)
    return wav[max(0, on[0] - 2) * 320:(on[-1] + 3) * 320] if len(on) else wav


def at_rms(wav, dbfs):
    r = np.sqrt(np.mean(wav ** 2)) or 1e-9
    out = wav * (10 ** (dbfs / 20) / r)
    peak = np.max(np.abs(out)) or 1
    return out * (0.98 / peak) if peak > 0.98 else out


def write(path, wav):
    import soundfile as sf
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, np.clip(wav, -1, 1).astype(np.float32), SR, subtype="PCM_16")


# --------------------------------------------------------------------------- voices

def tts_lines():
    """(id, text, entities, lang, group) for every scripted line."""
    lines = []
    for group, items in (("demo", DEMO), ("tramit", TRAMITS), ("municipi", MUNICIPIS)):
        for i, (t, ents) in enumerate(items):
            lines.append((f"{group}-{i:02d}", t, [{"type": "terme", "value": e} for e in ents], "ca"))
    for i, t in enumerate(SHORT):
        lines.append((f"curta-{i:02d}", t, [], "ca"))
    return lines


def make_matxa(root, rows):
    from gencat.voz.matxa import SAMPLE_RATE, SPEAKERS, MatxaVoice
    voice = MatxaVoice()
    names = list(SPEAKERS)
    frases = [json.loads(l) for l in open(pathlib.Path(__file__).parents[1] / "asr/frases.jsonl")]
    jobs = [(i, t, e, "ca", names[k % len(names)]) for k, (i, t, e, _) in enumerate(tts_lines())]
    # the short answers and the demo lines again in a second voice: they are the turns that matter most
    jobs += [(f"{i}-b", t, e, "ca", names[(k + 7) % len(names)]) for k, (i, t, e, _) in enumerate(tts_lines())
             if i.startswith(("curta", "demo"))]
    jobs += [(f"frases-{f['id']}", f["text"], f["entities"], "ca", names[f["voice"]]) for f in frases]
    for vid, text, ents, lang, spk in jobs:
        wav = trim(to16k(voice.say(text, spk), SAMPLE_RATE))
        if len(wav) < SR * 0.2:
            continue
        write(root / "veu" / f"matxa-{vid}.wav", at_rms(wav, -23))
        rows.append({"id": f"matxa-{vid}", "text": text, "speaker": f"matxa:{spk}", "source": "matxa-tts-v2",
                     "lang": lang, "entities": ents})
    print(f"matxa: {len(jobs)} lines", flush=True)


def make_vermut(root, rows, url):
    """Spanish lines (Matxa is Catalan only) and a few Catalan ones from the MN5 TTS server, if it answers."""
    jobs = [(f"es-{i:02d}", t, e, "es") for i, (t, e) in enumerate(SPANISH)]
    jobs += [(f"ca-{i:02d}", t, [{"type": "terme", "value": x} for x in e], "ca") for i, (t, e) in enumerate(DEMO[:8])]
    done = 0
    for vid, text, ents, lang in jobs:
        try:
            req = urllib.request.Request(f"{url}/synthesize", data=json.dumps({"text": text, "language": lang}).encode(),
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=60) as r:
                pcm = np.frombuffer(r.read(), dtype="<i2").astype(np.float32) / 32768
        except OSError as e:
            print(f"vermut: skipped ({e})", flush=True)
            return
        wav = trim(to16k(pcm, 24000))
        write(root / "veu" / f"vermut-{vid}.wav", at_rms(wav, -23))
        if lang == "es":
            ents = [{"type": "terme", "value": x} for x in ents]
        rows.append({"id": f"vermut-{vid}", "text": text, "speaker": "vermut:default", "source": "vermut-tts",
                     "lang": lang, "entities": ents})
        done += 1
    print(f"vermut: {done} lines", flush=True)


def openslr_index():
    """{gender: (zipfile, {utt_id: text}, {speaker: [member names]})}."""
    import csv
    out = {}
    for g, url in OPENSLR.items():
        z = remote_zip(url)
        names = [n for n in z.namelist() if n.endswith(".wav")]
        idx = next(n for n in z.namelist() if n.endswith("line_index.tsv"))
        text = {}
        for row in csv.reader(io.TextIOWrapper(z.open(idx), encoding="utf-8"), delimiter="\t"):
            if len(row) >= 2:
                text[row[0].strip()] = row[-1].strip()
        by = {}
        for n in sorted(names):
            spk = pathlib.Path(n).stem.rsplit("_", 1)[0]
            by.setdefault(spk, []).append(n)
        out[g] = (url, text, by)
        print(f"openslr {g}: {len(names)} files, {len(by)} speakers", flush=True)
    return out


def fetch_members(url, members, workers=4):
    """{member: (wav16k)} read with a few range-reading zip handles in parallel."""
    import soundfile as sf
    local = threading.local()
    out = {}

    def one(m):
        if not hasattr(local, "z"):
            local.z = remote_zip(url, block=1 << 19)
        data = local.z.read(m)
        wav, sr = sf.read(io.BytesIO(data))
        out[m] = to16k(wav, sr)

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(one, members))
    return out


def plan_openslr(index, seed=0):
    """Speakers split three ways: voices for veu/, talkers for babble, single talkers. Disjoint."""
    rng = random.Random(seed)
    plan = {"veu": [], "babble_a": [], "babble_b": [], "talker": []}
    for g, (_, _, by) in index.items():
        spk = sorted(by, key=lambda s: -len(by[s]))
        rng.shuffle(spk)
        plan["veu"] += [(g, s) for s in spk[:6]]
        plan["talker"] += [(g, s) for s in spk[6:7]]
        plan["babble_a"] += [(g, s) for s in spk[7:11]]
        plan["babble_b"] += [(g, s) for s in spk[11:15]]
    return plan


def make_openslr(root, rows, noise_rows, per_voice=12, stream_s=66, seed=0):
    rng = random.Random(seed)
    index = openslr_index()
    plan = plan_openslr(index)
    want = {g: [] for g in index}
    picks = {}
    for role, spks in plan.items():
        for g, s in spks:
            files = list(index[g][2][s])
            rng.shuffle(files)
            # ~6 s per utterance: a voice needs per_voice, a stream ~stream_s / 5 (some are shorter)
            n = per_voice if role == "veu" else int(stream_s / 4.5) + 2
            picks[(role, g, s)] = files[:n]
            want[g] += files[:n]
    audio = {}
    for g, members in want.items():
        print(f"openslr {g}: fetching {len(members)} files", flush=True)
        audio.update(fetch_members(index[g][0], members))
    # clean voices
    for (role, g, s), files in picks.items():
        if role != "veu":
            continue
        for m in files:
            uid = pathlib.Path(m).stem
            text = index[g][1].get(uid)
            if not text:
                continue
            wav = trim(audio[m])
            write(root / "veu" / f"openslr-{uid}.wav", at_rms(wav, -23))
            rows.append({"id": f"openslr-{uid}", "text": text, "speaker": f"openslr:{s}", "source": "openslr-69",
                         "lang": "ca", "entities": []})

    def stream(files):
        parts = []
        for m in files:
            parts += [at_rms(trim(audio[m]), -23), np.zeros(int(SR * rng.uniform(0.1, 0.5)))]
        x = np.concatenate(parts)
        return x[:int(stream_s * SR)]

    lic = "CC BY-SA 4.0"
    for role in ("babble_a", "babble_b"):
        streams = [stream(f) for (r, g, s), f in picks.items() if r == role]
        n = min(len(x) for x in streams)
        bed = sum(np.roll(x[:n], rng.randrange(n)) for x in streams)
        path = root / "soroll" / "babble" / f"openslr-{role[-1]}.wav"
        write(path, at_rms(bed, -26))
        noise_rows.append({"path": str(path.relative_to(root)), "kind": "babble", "source": "openslr-69",
                           "licence": lic, "talkers": len(streams), "dur_s": round(n / SR, 1)})
    for (r, g, s), f in picks.items():
        if r == "talker":
            path = root / "soroll" / "talker" / f"openslr-{g}.wav"
            x = stream(f)
            write(path, at_rms(x, -26))
            noise_rows.append({"path": str(path.relative_to(root)), "kind": "talker", "source": "openslr-69",
                               "licence": lic, "dur_s": round(len(x) / SR, 1)})


def make_demand(root, noise_rows):
    import soundfile as sf
    for kind, env in DEMAND.items():
        try:
            z = remote_zip(DEMAND_URL.format(env), block=1 << 20)
            member = next(n for n in z.namelist() if n.endswith("ch01.wav"))
            wav, sr = sf.read(io.BytesIO(z.read(member)))
        except Exception as e:  # noqa: BLE001 - one missing environment is not fatal
            print(f"demand {env}: skipped ({e})", flush=True)
            continue
        path = root / "soroll" / kind / f"demand-{env.lower()}.wav"
        x = to16k(wav, sr)
        write(path, at_rms(x, -26))
        noise_rows.append({"path": str(path.relative_to(root)), "kind": kind, "source": f"DEMAND {env} ch01",
                           "licence": "CC BY 4.0 (Zenodo 1227121)", "dur_s": round(len(x) / SR, 1)})
        print(f"demand {env}: {len(x) / SR:.0f} s", flush=True)


def finish(root, rows, noise_rows):
    # split by speaker, alternating inside each source, so tune and test share no voice
    spk = sorted({(r["source"], r["speaker"]) for r in rows})
    split = {}
    for src in sorted({s for s, _ in spk}):
        for k, (_, sp) in enumerate(x for x in spk if x[0] == src):
            split[(src, sp)] = "tune" if k % 2 == 0 else "test"
    for r in rows:
        r["split"] = split[(r["source"], r["speaker"])]
    (root / "veu").mkdir(parents=True, exist_ok=True)
    (root / "soroll").mkdir(parents=True, exist_ok=True)
    with open(root / "veu" / "manifest.jsonl", "w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    with open(root / "soroll" / "manifest.jsonl", "w") as f:
        for r in noise_rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    (root / "README.md").write_text(__doc__)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=pathlib.Path, default=ROOT)
    ap.add_argument("--tts-url", default=os.environ.get("TTS_URL", "http://127.0.0.1:18003"))
    ap.add_argument("--stage", default="all", choices=("all", "quick", "full"),
                    help="quick: Matxa + DEMAND (READY); full: adds Vermut and OpenSLR; all: both")
    args = ap.parse_args(argv)
    root = args.root
    rows, noise_rows = [], []
    existing = root / "veu" / "manifest.jsonl"
    if args.stage == "full" and existing.exists():
        rows = [json.loads(l) for l in open(existing) if not l.startswith('{"id": "openslr')]
        rows = [r for r in rows if r["source"] == "matxa-tts-v2"]
        noise_rows = [json.loads(l) for l in open(root / "soroll" / "manifest.jsonl")]
        noise_rows = [r for r in noise_rows if r["source"].startswith("DEMAND")]
    if args.stage in ("all", "quick"):
        make_matxa(root, rows)
        make_demand(root, noise_rows)
        finish(root, rows, noise_rows)
        (root / "READY").write_text("first set: Matxa voices + DEMAND ambient\n")
    if args.stage in ("all", "full"):
        make_vermut(root, rows, args.tts_url)
        make_openslr(root, rows, noise_rows)
        finish(root, rows, noise_rows)
        sources = sorted({r["source"] for r in rows})
        kinds = sorted({r["kind"] for r in noise_rows})
        (root / "READY").write_text(f"full set: voices {', '.join(sources)}; noise {', '.join(kinds)}\n")
    print(f"{len(rows)} utterances, {len(noise_rows)} noise beds in {root}", flush=True)


if __name__ == "__main__":
    main()
