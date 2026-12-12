"""Capa B on a Colab GPU: Catalan ASR on phone audio (G.711 μ-law 8 kHz) against clean 16 kHz.

Question: which ASR to put behind Twilio, and how much do 8 kHz phone audio and noise hurt the entities the agent
needs (DNI, phone, postal code, date, names, town)? Decision: the model with the best entity accuracy on phone
audio whose p50 latency per utterance stays under 300 ms; if no Whisper handles mixed ca/es (CAESAR), the
conformer for Spanish turns.

  python capa_b.py --frases frases.jsonl --out out/ [--smoke] [--models 3370h,3catparla,conformer] [--caesar 150]

Data:
  - frases.jsonl (eval/asr/frases.py): synthetic with Matxa-TTS v2 (8 LaFresCat voices); no contamination.
  - CAESAR-TV3 test (ca/es code-switching): reported as an optimistic bound (the Whispers saw 3Cat audio).
Writes out/results.json (per utterance) and out/summary.json, plus a few sample wavs.
"""
import argparse
import json
import pathlib
import re
import subprocess
import sys
import time
import unicodedata

import os

import numpy as np

# On Colab, every Hub call otherwise asks the notebook vault for HF_TOKEN and waits for that to time out.
os.environ.setdefault("HF_HUB_DISABLE_IMPLICIT_TOKEN", "1")

SR_TTS = 22050
MODELS = {"3370h": "BSC-LT/faster-whisper-large-v3-ca-punctuated-3370h",
          "3catparla": "projecte-aina/faster-whisper-large-v3-ca-3catparla",
          "conformer": "projecte-aina/stt_ca-es_conformer_transducer_large"}
DIGIT_WORDS = {"zero": "0", "u": "1", "un": "1", "una": "1", "dos": "2", "dues": "2", "tres": "3", "quatre": "4",
               "cinc": "5", "sis": "6", "set": "7", "vuit": "8", "nou": "9",
               "cero": "0", "uno": "1", "cuatro": "4", "cinco": "5", "seis": "6", "siete": "7", "ocho": "8", "nueve": "9"}
LETTER_WORDS = {"a": "A", "be": "B", "ce": "C", "de": "D", "e": "E", "efa": "F", "ge": "G", "hac": "H", "i": "I",
                "jota": "J", "ca": "K", "ela": "L", "ema": "M", "ena": "N", "o": "O", "pe": "P", "cu": "Q",
                "erra": "R", "essa": "S", "te": "T", "ve": "V", "ics": "X", "zeta": "Z", "grega": "Y"}
MESOS = ["gener", "febrer", "marc", "abril", "maig", "juny", "juliol", "agost", "setembre", "octubre", "novembre",
         "desembre"]


# --------------------------------------------------------------------------- text normalisation and scoring

def norm(text):
    t = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    t = t.replace("l.l", "ll").replace("'", " ").replace("-", " ")
    t = re.sub(r"[^a-z0-9 ]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def spoken_to_compact(text):
    """Digits and DNI letters the caller dictated, whether the ASR wrote digits or words."""
    from num2words import num2words  # noqa: F401  (only to fail early if missing)
    out = []
    for w in norm(text).split():
        if w.isdigit():
            out.append(w)
        elif w in DIGIT_WORDS:
            out.append(DIGIT_WORDS[w])
        elif w in LETTER_WORDS:
            out.append(LETTER_WORDS[w])
        elif re.fullmatch(r"\d+[a-z]", w):
            out.append(w.upper())
        elif len(w) == 1 and w.isalpha():  # the DNI letter said alone ("s", "n"); before, only by name ("essa")
            out.append(w.upper())
    return "".join(out).upper()


UNITS = {"zero": 0, "u": 1, "un": 1, "una": 1, "dos": 2, "dues": 2, "tres": 3, "quatre": 4, "cinc": 5, "sis": 6,
         "set": 7, "vuit": 8, "nou": 9, "deu": 10, "onze": 11, "dotze": 12, "tretze": 13, "catorze": 14,
         "quinze": 15, "setze": 16, "disset": 17, "divuit": 18, "dinou": 19}
TENS = {"vint": 20, "trenta": 30, "quaranta": 40, "cinquanta": 50, "seixanta": 60, "setanta": 70, "vuitanta": 80,
        "noranta": 90}


def numbers_in(text):
    """Numbers in the text, from digits or Catalan words. A spoken number ends where a new one must start
    (a unit after a unit, a ten after units or tens), so "sis-cents seixanta-dos quaranta-u" is [662, 41]
    with or without commas."""
    nums = []
    total = hundreds = tens = units = None

    def flush():
        nonlocal total, hundreds, tens, units
        if any(v is not None for v in (total, hundreds, tens, units)):
            nums.append((total or 0) + (hundreds or 0) + (tens or 0) + (units or 0))
        total = hundreds = tens = units = None

    for w in norm(text).split():
        if w.isdigit():
            flush()
            nums.append(int(w))
        elif w in UNITS:
            if units is not None or (UNITS[w] >= 10 and tens is not None):
                flush()
            units = UNITS[w]
        elif w in TENS:
            if tens is not None or units is not None:
                flush()
            tens = TENS[w]
        elif w in ("cent", "cents"):
            if hundreds is not None or tens is not None:
                flush()
            hundreds, units = (units or 1) * 100, None
        elif w == "mil":
            total = ((hundreds or 0) + (tens or 0) + (units or 0) or 1) * 1000
            hundreds = tens = units = None
        elif w == "i" and tens is not None and units is None:
            continue  # vint-i-dos
        else:
            flush()
    flush()
    return nums


def entity_ok(ent, hyp):
    kind, value = ent["type"], ent["value"]
    if kind in ("dni", "codi_postal"):
        return value.upper() in spoken_to_compact(hyp)
    if kind == "telefon":
        digits = re.sub(r"\D", "", hyp)
        if value in digits:
            return True
        return value in "".join(str(n) for n in numbers_in(hyp))  # groups said as numbers or digit by digit
    if kind == "data":
        y, m, d = value.split("-")
        h = norm(hyp)
        nums = numbers_in(hyp)
        return int(d) in nums and int(y) in nums and MESOS[int(m) - 1] in h
    return norm(value) in norm(hyp)  # nom, municipi


# --------------------------------------------------------------------------- audio

def phone_channel(wav, sr, snr_db=15.0, seed=0):
    """Band-pass 300–3400 Hz, 8 kHz, white noise at snr_db, G.711 μ-law round trip; back at 16 kHz for the ASR."""
    from scipy.signal import butter, resample_poly, sosfilt
    x = resample_poly(wav, 8000, sr).astype(np.float64)
    x = sosfilt(butter(6, [300, 3400], btype="band", fs=8000, output="sos"), x)
    rng = np.random.default_rng(seed)
    p = np.mean(x ** 2) or 1e-9
    x = x + rng.normal(0, np.sqrt(p / 10 ** (snr_db / 10)), x.shape)
    x = np.clip(x / (np.max(np.abs(x)) or 1) * 0.9, -1, 1)
    mu = 255.0
    y = np.sign(x) * np.log1p(mu * np.abs(x)) / np.log1p(mu)
    y = np.round((y + 1) / 2 * 255) / 255 * 2 - 1  # 8-bit quantisation of the companded signal
    x = np.sign(y) * ((1 + mu) ** np.abs(y) - 1) / mu
    return resample_poly(x, 16000, 8000).astype(np.float32)


def clean_16k(wav, sr):
    from scipy.signal import resample_poly
    return resample_poly(wav, 16000, sr).astype(np.float32)


# --------------------------------------------------------------------------- TTS (Matxa-TTS v2, graphemes, end-to-end ONNX)

class Matxa:
    REPO = "BSC-LT/matxa-tts-v2-ca-multiaccent-graphemes"
    ONNX = "matxa_v2_multiaccent_graphemes_20_steps_wavenext.onnx"

    def __init__(self):
        import onnxruntime as ort
        from huggingface_hub import hf_hub_download
        if not pathlib.Path("Matcha-TTS").exists():
            subprocess.run(["git", "clone", "-q", "-b", "v2-graphemes", "--single-branch",
                            "https://github.com/langtech-bsc/Matcha-TTS.git"], check=True)
        sys.path.insert(0, "Matcha-TTS")
        from matcha.text import text_to_sequence  # grapheme symbols of the v2 branch
        self.text_to_sequence = text_to_sequence
        path = hf_hub_download(self.REPO, self.ONNX)
        self.sess = ort.InferenceSession(path, providers=["CUDAExecutionProvider", "CPUExecutionProvider"])
        self.inputs = [i.name for i in self.sess.get_inputs()]
        print("matxa onnx inputs:", [(i.name, i.shape, i.type) for i in self.sess.get_inputs()], flush=True)

    def say(self, text, speaker, length_scale=1.0, temperature=0.667):
        # the v2-graphemes branch only has the basic cleaner (lowercase, spaces); like its cli.py, intersperse blank 0
        seq = self.text_to_sequence(text, ["basic_cleaners"])
        seq = seq[0] if isinstance(seq, tuple) else seq
        seq = [t for s in seq for t in (0, s)] + [0]
        x = np.array([seq], dtype=np.int64)
        feed = {"x": x, "x_lengths": np.array([x.shape[1]], dtype=np.int64),
                "scales": np.array([temperature, length_scale], dtype=np.float32),
                "spks": np.array([speaker], dtype=np.int64)}
        outs = self.sess.run(None, {k: v for k, v in feed.items() if k in self.inputs})
        names = [o.name for o in self.sess.get_outputs()]
        wav = outs[names.index("hfwaveform")] if "hfwaveform" in names else max(outs, key=lambda a: np.asarray(a).size)
        return np.asarray(wav, dtype=np.float32).reshape(-1)


# --------------------------------------------------------------------------- ASR

class Whisper:
    def __init__(self, repo):
        from faster_whisper import WhisperModel
        self.m = WhisperModel(repo, device="cuda", compute_type="float16")

    def __call__(self, audio16, language="ca"):
        t = time.perf_counter()
        segs, info = self.m.transcribe(audio16, language=language, beam_size=1, vad_filter=False)
        text = " ".join(s.text.strip() for s in segs)
        return text, 1000 * (time.perf_counter() - t), getattr(info, "language", None)


class Conformer:
    def __init__(self, repo):
        import nemo.collections.asr as nemo_asr
        from huggingface_hub import hf_hub_download, list_repo_files
        name = next(f for f in list_repo_files(repo) if f.endswith(".nemo"))
        self.m = nemo_asr.models.EncDecRNNTBPEModel.restore_from(hf_hub_download(repo, name)).cuda().eval()

    def __call__(self, audio16, language=None):
        import soundfile as sf
        sf.write("/tmp/utt.wav", audio16, 16000)
        t = time.perf_counter()
        out = self.m.transcribe(["/tmp/utt.wav"], batch_size=1, verbose=False)
        text = out[0].text if hasattr(out[0], "text") else (out[0][0] if isinstance(out[0], list) else out[0])
        return str(text), 1000 * (time.perf_counter() - t), None


def load_asr(name):
    return Conformer(MODELS[name]) if name == "conformer" else Whisper(MODELS[name])


# --------------------------------------------------------------------------- run

def wer_cer(ref, hyp):
    import jiwer
    r, h = norm(ref), norm(hyp)
    return jiwer.wer(r, h) if r else 0.0, jiwer.cer(r, h) if r else 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frases", default="frases.jsonl")
    ap.add_argument("--out", default="out")
    ap.add_argument("--models", default="3370h,3catparla,conformer")
    ap.add_argument("--caesar", type=int, default=150)
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--rescore", help="recompute entities and summary from a results.json (no GPU)")
    args = ap.parse_args()
    if args.rescore:
        rows = json.loads(pathlib.Path(args.rescore).read_text())
        for r in rows:
            r["entities"] = [{**e, "ok": entity_ok(e, r["hyp"])} for e in r["entities"]]
        out = pathlib.Path(args.rescore).parent
        (out / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=0))
        summarize(rows, out)
        return
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    frases = [json.loads(l) for l in open(args.frases)]
    if args.smoke:
        frases, args.caesar = frases[:4], 3

    # 1. audio for both conditions, made once
    import soundfile as sf
    tts = Matxa()
    utts = []
    for f in frases:
        wav = tts.say(f["text"], f["voice"])
        utts.append({"set": "frases", "id": f["id"], "ref": f["text"], "entities": f["entities"], "voice": f["voice"],
                     "clean": clean_16k(wav, SR_TTS), "phone": phone_channel(wav, SR_TTS, seed=len(utts))})
        if len(utts) <= 3:
            sf.write(out / f"{f['id']}-clean.wav", utts[-1]["clean"], 16000)
            sf.write(out / f"{f['id']}-phone.wav", utts[-1]["phone"], 16000)
    print(f"tts: {len(utts)} phrases", flush=True)
    if args.caesar:
        from datasets import Audio, load_dataset
        ds = load_dataset("BSC-LT/CAESAR-TV3", split="test").cast_column("audio", Audio(sampling_rate=16000))
        for i, r in enumerate(ds.select(range(min(args.caesar, len(ds))))):
            a = np.asarray(r["audio"]["array"], dtype=np.float32)
            utts.append({"set": "caesar", "id": f"caesar-{i}", "ref": r["transcription"], "entities": [],
                         "clean": a, "phone": phone_channel(a, 16000, seed=i)})
        print(f"caesar: {args.caesar} utterances", flush=True)

    # 2. every model on every utterance and condition
    rows = []
    for name in args.models.split(","):
        try:
            asr = load_asr(name)
        except Exception as e:  # e.g. NeMo not installable on this VM: report, keep the others
            print(f"SKIP {name}: {type(e).__name__}: {e}"[:400], flush=True)
            continue
        asr(utts[0]["clean"])  # warm-up
        for u in utts:
            for cond in ("clean", "phone"):
                lang = None if u["set"] == "caesar" else "ca"
                hyp, ms, det = asr(u[cond], language=lang) if name != "conformer" else asr(u[cond])
                w, c = wer_cer(u["ref"], hyp)
                rows.append({"model": name, "set": u["set"], "id": u["id"], "cond": cond, "ref": u["ref"], "hyp": hyp,
                             "wer": w, "cer": c, "ms": ms, "lang": det,
                             "entities": [{**e, "ok": entity_ok(e, hyp)} for e in u["entities"]]})
        print(f"{name}: done", flush=True)
        del asr
    (out / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=0))
    summarize(rows, out)


def summarize(rows, out):
    summ = {}
    for r in rows:
        k = f"{r['model']}|{r['set']}|{r['cond']}"
        s = summ.setdefault(k, {"n": 0, "wer": 0.0, "cer": 0.0, "ms": [], "ents": {}})
        s["n"] += 1
        s["wer"] += r["wer"]
        s["cer"] += r["cer"]
        s["ms"].append(r["ms"])
        for e in r["entities"]:
            t = s["ents"].setdefault(e["type"], [0, 0])
            t[0] += e["ok"]
            t[1] += 1
    final = {}
    for k, s in summ.items():
        ms = sorted(s["ms"])
        final[k] = {"n": s["n"], "wer": round(100 * s["wer"] / s["n"], 1), "cer": round(100 * s["cer"] / s["n"], 1),
                    "ms_p50": round(ms[len(ms) // 2]), "ms_p95": round(ms[int(0.95 * (len(ms) - 1))]),
                    "entitats": {t: f"{a}/{b}" for t, (a, b) in sorted(s["ents"].items())},
                    "entitats_total": round(100 * sum(a for a, _ in s["ents"].values()) / max(1, sum(b for _, b in s["ents"].values())), 1)}
    (out / "summary.json").write_text(json.dumps(final, ensure_ascii=False, indent=1))
    for k, v in final.items():
        print(k, v, flush=True)


if __name__ == "__main__":
    main()
