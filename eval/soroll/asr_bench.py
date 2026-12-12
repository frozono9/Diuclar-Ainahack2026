"""ASR under noise: utterance × noise × SNR × channel through faster-whisper, plus noise-only clips.

    LD_LIBRARY_PATH=$HOME/.cache/ainahack26/cuda12/nvidia/cublas/lib:$HOME/.cache/ainahack26/cuda12/nvidia/cudnn/lib \
      uv run --extra voz python -m eval.soroll.asr_bench --grid canal --configs base --out out/soroll-asr/canal
    ... --grid exp --configs base,beam5,t0,lexic,ctx,vad,rnnoise --out out/soroll-asr/exp
    ... --summarize out/soroll-asr/exp          # tables again from rows.jsonl (no GPU)

Data: ~/.cache/ainahack26/soroll (eval/soroll/dades.py). Writes <out>/rows.jsonl (one decode per line, resumable),
<out>/summary.json and <out>/summary.md. Scores: WER on what the agent gets (gencat.voz.itn, then capa B's
normalisation), entity accuracy (capa B's entity_ok), lost turns (empty transcript), false accepts on noise-only
clips (any text, and any text the rejection rule gencat.voz.asr_qualitat lets through as `ok`), latency p50/p95
on this GPU. Utterances and noise beds are split tune/test (by speaker; first/second half of each bed).
"""
import argparse
import ctypes
import json
import os
import pathlib
import sys
import time
import zlib

import numpy as np

from eval.soroll import asr_canal

ROOT = pathlib.Path(os.environ.get("SOROLL_ROOT", pathlib.Path.home() / ".cache/ainahack26/soroll"))
MODEL = pathlib.Path.home() / ".cache/ainahack26/models/faster-whisper-large-v3-ca-punctuated-3370h"
PYDEPS = pathlib.Path("out/soroll-asr/pydeps")  # throwaway: pyrnnoise, noisereduce (uv pip install --target)

GRIDS = {
    # today's decode, every channel: what the uplink costs
    "canal": {"channels": ["box8k", "lp8k", "pcm16"], "noises": ["babble", "cafeteria"],
              "snrs": [None, 10, 5, 0], "noise_only": 12},
    # decode options on the production channel
    "exp": {"channels": ["lp8k"], "noises": ["babble", "cafeteria", "talker"], "snrs": [None, 10, 5, 0],
            "noise_only": 16, "only": {"cafeteria": [5], "talker": [5]}},
    "smoke": {"channels": ["box8k"], "noises": ["babble", "cafeteria"], "snrs": [None, 5], "noise_only": 4},
}
QUOTAS = {"curta": 12, "demo": 12, "tramit": 6, "municipi": 4, "frases": 12, "vermut": 6, "openslr": 18}

# The domain, as the static prompt and hotwords would carry it.
LEXIC = ("Trucada al 012 de la Generalitat de Catalunya. T-jove, targeta sanitària individual, títol de família "
         "nombrosa, idCAT, DNI, NIE, empadronament, recollida selectiva, Barcelona, Badalona, l'Hospitalet.")
HOTWORDS = ("012 Generalitat T-jove targeta sanitària família nombrosa monoparental idCAT DNI NIE empadronament "
            "recollida selectiva Badalona")
GREETING = "Hola, sóc Diuclar, del 012. En què et puc ajudar?"
CONTEXT_BY_ENTITY = {"dni": "Em pots dir el número del teu DNI?", "telefon": "Quin és el teu telèfon de contacte?",
                     "codi_postal": "Quin és el teu codi postal?", "municipi": "De quin municipi ets?",
                     "nom": "Com et dius?", "data": "Quina és la teva data de naixement?"}
SHORT_CONTEXTS = ["Hi ha dues modalitats: la primera, sol·licitar-lo per primera vegada; la segona, renovar el títol. "
                  "Quina vols?", "Vols que t'enviï l'enllaç per missatge?", "Necessites res més?"]

CONFIGS = {
    "base": {},  # production today: beam 1, faster-whisper's defaults (temperature fallback, previous text...)
    "beam5": {"beam_size": 5},
    "t0": {"temperature": 0.0},
    "nocond": {"condition_on_previous_text": False},
    "vad": {"vad_filter": True},
    "lexic": {"initial_prompt": LEXIC},
    "hot": {"hotwords": HOTWORDS},
    "ctx": {"_prompt": "context"},
    "caes": {"_lang": "caes"},
    "hp": {"_pre": "hp"},
    "rnnoise": {"_pre": "rnnoise"},
    "nr": {"_pre": "noisereduce"},
    "words": {"word_timestamps": True},
}


# --------------------------------------------------------------------------- data

def load_voices(root=ROOT, quotas=QUOTAS, seed=0):
    rows = [json.loads(l) for l in open(root / "veu" / "manifest.jsonl")]
    rng = np.random.default_rng(seed)
    picked = []
    for group, n in quotas.items():
        g = [r for r in rows if group in r["id"].split("-")[:2]]
        if group != "vermut":
            g = [r for r in g if not r["id"].startswith("vermut")]
        idx = rng.permutation(len(g))[:n]
        picked += [g[i] for i in sorted(idx)]
    return picked


def context_for(row, rng):
    """The agent's previous sentence, as a dynamic prompt would pass it."""
    if row["id"].split("-")[1] == "curta":
        return SHORT_CONTEXTS[zlib.crc32(row["id"].encode()) % len(SHORT_CONTEXTS)]
    for e in row.get("entities") or []:
        if e["type"] in CONTEXT_BY_ENTITY:
            return CONTEXT_BY_ENTITY[e["type"]]
    return GREETING


def load_beds(root=ROOT):
    import soundfile as sf
    beds = {}
    for r in (json.loads(l) for l in open(root / "soroll" / "manifest.jsonl")):
        x, _ = sf.read(root / r["path"], dtype="float32")
        beds.setdefault(r["kind"], []).append((r["path"], x))
    return beds


def read_voice(root, vid):
    import soundfile as sf
    x, _ = sf.read(root / "veu" / f"{vid}.wav", dtype="float32")
    return x


# --------------------------------------------------------------------------- preprocessing

def highpass(x, hz=120):
    from scipy.signal import butter, sosfilt
    return sosfilt(butter(4, hz, btype="high", fs=16000, output="sos"), x).astype(np.float32)


_RNN = None


def rnnoise(x):
    """RNNoise (Xiph's, via pyrnnoise's bundled library: what Pipecat's RNNoiseFilter runs) at 48 kHz."""
    global _RNN
    from scipy.signal import resample_poly
    if _RNN is None:
        lib = ctypes.CDLL(str(PYDEPS / "pyrnnoise" / "librnnoise.so"))
        lib.rnnoise_create.restype = ctypes.c_void_p
        lib.rnnoise_create.argtypes = [ctypes.c_void_p]
        lib.rnnoise_destroy.argtypes = [ctypes.c_void_p]
        lib.rnnoise_process_frame.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_float),
                                              ctypes.POINTER(ctypes.c_float)]
        lib.rnnoise_process_frame.restype = ctypes.c_float
        _RNN = lib
    st = _RNN.rnnoise_create(None)
    try:
        y = resample_poly(x, 3, 1).astype(np.float32) * 32767
        n = len(y) // 480 * 480
        out = np.zeros(n, dtype=np.float32)
        for i in range(0, n, 480):
            fin = np.ascontiguousarray(y[i:i + 480])
            fout = np.zeros(480, dtype=np.float32)
            _RNN.rnnoise_process_frame(st, fout.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
                                       fin.ctypes.data_as(ctypes.POINTER(ctypes.c_float)))
            out[i:i + 480] = fout
    finally:
        _RNN.rnnoise_destroy(st)
    return (resample_poly(out / 32767, 1, 3)).astype(np.float32)


def noisereduce(x):
    if str(PYDEPS) not in sys.path:
        sys.path.append(str(PYDEPS))
    import noisereduce as nr
    return nr.reduce_noise(y=x, sr=16000, stationary=False, prop_decrease=0.8).astype(np.float32)


PRE = {"hp": highpass, "rnnoise": rnnoise, "noisereduce": noisereduce}


# --------------------------------------------------------------------------- decoding

class Decoder:
    def __init__(self, model_path=MODEL, device="cuda", compute="float16"):
        from faster_whisper import WhisperModel
        self.model = WhisperModel(str(model_path), device=device, compute_type=compute)

    def __call__(self, audio, cfg, context=None):
        from gencat.voz import asr_qualitat
        kw = {"language": "ca", "beam_size": 1}
        kw.update({k: v for k, v in cfg.items() if not k.startswith("_")})
        if cfg.get("_prompt") == "context" and context:
            kw["initial_prompt"] = context
        t0 = time.perf_counter()
        if cfg.get("_pre"):
            audio = PRE[cfg["_pre"]](audio)
        if cfg.get("_lang") == "caes":
            # auto, but only Catalan or Spanish: the detector's probabilities restricted to the two
            probs = dict(self.model.detect_language(audio)[2])
            kw["language"] = "es" if probs.get("es", 0) > probs.get("ca", 0) else "ca"
        segments, info = self.model.transcribe(audio, **kw)
        segments = list(segments)
        ms = 1000 * (time.perf_counter() - t0)
        feats = asr_qualitat.features(segments, duration_s=len(audio) / 16000)
        return {"text": feats["text"], "ms": round(ms, 1), "lang": kw["language"], **{k: v for k, v in feats.items()
                                                                                       if k != "text"}}


# --------------------------------------------------------------------------- scoring

def _norm(text):
    from eval.asr.capa_b import norm
    from gencat.voz.itn import to_digits
    return norm(to_digits(text or ""))


def edits(ref, hyp):
    r, h = ref.split(), hyp.split()
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(h)], len(r)


def score(row, hyp):
    from eval.asr.capa_b import entity_ok
    e, n = edits(_norm(row["text"]), _norm(hyp))
    return {"edits": e, "words": n, "ents": [bool(entity_ok(x, hyp)) for x in row.get("entities") or []]}


# --------------------------------------------------------------------------- run

def jobs(grid, voices, beds, seed=0, noise_only=None):
    """Every (key, audio, meta) of the grid, deterministic."""
    g = dict(GRIDS[grid])
    if noise_only is not None:
        g["noise_only"] = noise_only
    for chan in g["channels"]:
        for v in voices:
            clean = None
            for noise in [None] + [n for n in g["noises"] if n in beds]:
                for snr in g["snrs"]:
                    if (noise is None) != (snr is None):
                        continue
                    if noise in g.get("only", {}) and snr not in g["only"][noise]:
                        continue
                    key = f"{chan}|{noise}|{snr}|{v['id']}"
                    rng = np.random.default_rng(zlib.crc32(key.encode()) + seed)
                    if clean is None:
                        clean = read_voice(ROOT, v["id"])
                    if noise is None:
                        x = asr_canal.mix(clean, None, None, rng, v["split"])
                    else:
                        path, bed = beds[noise][zlib.crc32(v["id"].encode()) % len(beds[noise])]
                        x = asr_canal.mix(clean, bed, snr, rng, v["split"])
                    yield key, (lambda x=x, c=chan: asr_canal.channel(x, c)), {
                        "kind": "veu", "chan": chan, "noise": noise, "snr": snr, "id": v["id"], "split": v["split"],
                        "lang": v["lang"], "group": v["id"].split("-")[1], "context": context_for(v, rng)}
        # noise alone, as the VAD would hand a stretch of it over (0.6–3 s), at the level the AGC gives it
        for noise in sorted(beds):
            for i in range(g["noise_only"]):
                key = f"{chan}|{noise}|only|{i}"
                rng = np.random.default_rng(zlib.crc32(key.encode()) + seed)
                split = "tune" if i % 2 == 0 else "test"
                path, bed = beds[noise][i % len(beds[noise])]
                n = int(16000 * rng.uniform(0.6, 3.0))
                x = asr_canal.agc(asr_canal.noise_segment(bed, n, rng, split), dbfs=-24)
                ctx = [GREETING, *SHORT_CONTEXTS][i % 4]
                yield key, (lambda x=x, c=chan: asr_canal.channel(x, c)), {
                    "kind": "soroll", "chan": chan, "noise": noise, "snr": None, "id": f"{noise}-{i}", "split": split,
                    "lang": None, "group": "soroll", "context": ctx}


def run(args):
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rows_path = out / "rows.jsonl"
    done = set()
    if rows_path.exists():
        done = {(r["cfg"], r["key"]) for r in map(json.loads, open(rows_path))}
    voices = load_voices()
    if args.limit:
        voices = voices[::max(1, len(voices) // args.limit)][:args.limit]
    byid = {v["id"]: v for v in voices}
    beds = load_beds()
    dec = Decoder(args.model)
    dec(np.zeros(16000, dtype=np.float32), {})  # warm-up
    cfgs = args.configs.split(",")
    todo = list(jobs(args.grid, voices, beds, noise_only=args.noise_only))
    print(f"{len(todo)} clips × {len(cfgs)} configs", flush=True)
    parsed = {}
    for name in cfgs:
        parsed[name] = {}
        for part in name.split("+"):
            parsed[name].update(CONFIGS[part])
    t0, n = time.time(), 0
    with open(rows_path, "a") as f:
        for i, (key, audio, meta) in enumerate(todo):  # clip outer: each mix and channel computed once
            x = None
            for name, cfg in parsed.items():
                if (name, key) in done:
                    continue
                x = audio() if x is None else x
                for attempt in range(20):  # the GPU is shared with other processes: wait out their peaks
                    try:
                        r = dec(x, cfg, meta["context"])
                        break
                    except RuntimeError as e:
                        if "out of memory" not in str(e) or attempt == 19:
                            raise
                        print(f"OOM, retrying ({e})", flush=True)
                        time.sleep(15)
                row = {"cfg": name, "key": key, **meta, **r}
                if meta["kind"] == "veu":
                    row.update(score(byid[meta["id"]], r["text"]))
                    row["ref"] = byid[meta["id"]]["text"]
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
                n += 1
            if i % 50 == 49:
                f.flush()
                print(f"{i + 1}/{len(todo)} clips, {n} decodes, {time.time() - t0:.0f} s", flush=True)
    print(f"{n} decodes in {time.time() - t0:.0f} s", flush=True)
    summarize(out)


# --------------------------------------------------------------------------- tables

def _pct(a, b):
    return round(100 * a / b, 1) if b else None


def summarize(out):
    from gencat.voz import asr_qualitat
    out = pathlib.Path(out)
    rows = [json.loads(l) for l in open(out / "rows.jsonl")]
    for r in rows:
        r["verdict"] = asr_qualitat.verdict(r)
    summ = {}
    for r in rows:
        snr = "net" if r["noise"] is None else ("només" if r["kind"] == "soroll" else r["snr"])
        for noise in (r["noise"] or "-", "*"):
            if r["kind"] == "soroll" and noise == "*":
                noise = "*soroll"
            for split in (r["split"], "all"):
                s = summ.setdefault((r["cfg"], r["chan"], noise, str(snr), split),
                                    {"n": 0, "edits": 0, "words": 0, "ent_ok": 0, "ents": 0, "empty": 0,
                                     "accepted": 0, "ok": 0, "dubtos": 0, "lost_ok": 0, "ms": []})
                s["n"] += 1
                s["ms"].append(r["ms"])
                empty = not r["text"].strip()
                s["empty"] += empty
                s["accepted"] += not empty
                s["ok"] += r["verdict"] == "ok"
                s["dubtos"] += r["verdict"] == "dubtos"
                if r["kind"] == "veu":
                    s["edits"] += r["edits"]
                    s["words"] += r["words"]
                    s["ent_ok"] += sum(r["ents"])
                    s["ents"] += len(r["ents"])
                    s["lost_ok"] += r["verdict"] == "soroll"
    table = []
    for (cfg, chan, noise, snr, split), s in sorted(summ.items(), key=lambda kv: tuple(map(str, kv[0]))):
        ms = sorted(s["ms"])
        table.append({"cfg": cfg, "chan": chan, "noise": noise, "snr": snr, "split": split, "n": s["n"],
                      "wer": _pct(s["edits"], s["words"]), "entities": _pct(s["ent_ok"], s["ents"]),
                      "empty": _pct(s["empty"], s["n"]), "text_out": _pct(s["accepted"], s["n"]),
                      "rule_ok": _pct(s["ok"], s["n"]), "rule_dubtos": _pct(s["dubtos"], s["n"]),
                      "rule_soroll": _pct(s["n"] - s["ok"] - s["dubtos"], s["n"]),
                      "ms_p50": round(ms[len(ms) // 2]), "ms_p95": round(ms[int(0.95 * (len(ms) - 1))])})
    (out / "summary.json").write_text(json.dumps(table, ensure_ascii=False, indent=1))
    (out / "summary.md").write_text(markdown(table))
    print(markdown(table, split="all", compact=True))


def markdown(table, split="all", compact=False):
    """Speech: WER / entities / rejected by the rule, per SNR; noise only: text out / let through as ok."""
    t = [r for r in table if r["split"] == split]
    cfgs = list(dict.fromkeys(r["cfg"] for r in t))
    chans = list(dict.fromkeys(r["chan"] for r in t))
    snrs = [s for s in ("net", "20", "10", "5", "0") if any(r["snr"] == s for r in t)]
    lines = [f"Split: {split}. WER % (itn + normalised) · entities % · speech the rule calls `soroll` %; "
             "noise only: % with text · % the rule lets through as `ok`. ms: p50/p95 on this GPU.", ""]
    head = "| config | canal | " + " | ".join(f"{s} dB" if s != "net" else "net" for s in snrs)
    head += " | soroll sol: text / ok | ms |"
    lines += [head, "|" + "---|" * (len(snrs) + 4)]
    for cfg in cfgs:
        for chan in chans:
            cells = []
            for s in snrs:
                r = next((r for r in t if (r["cfg"], r["chan"], r["noise"], r["snr"]) == (cfg, chan, "*", s)), None)
                cells.append(f"{r['wer']} · {r['entities']} · {r['rule_soroll']}" if r else "")
            no = next((r for r in t if (r["cfg"], r["chan"], r["noise"]) == (cfg, chan, "*soroll")), None)
            allr = [r for r in t if (r["cfg"], r["chan"]) == (cfg, chan) and r["noise"] in ("*", "*soroll")]
            ms = f"{max(r['ms_p50'] for r in allr)}/{max(r['ms_p95'] for r in allr)}" if allr else ""
            lines.append(f"| {cfg} | {chan} | " + " | ".join(cells) +
                         (f" | {no['text_out']} / {no['rule_ok']} | {ms} |" if no else f" | | {ms} |"))
    if not compact:
        lines += ["", "Per noise (WER %):", ""]
        noises = sorted({r["noise"] for r in t if r["noise"] not in ("*", "*soroll", "-")})
        lines += ["| config | canal | soroll | " + " | ".join(snrs[1:]) + " | només: text / ok |",
                  "|" + "---|" * (len(snrs) + 3)]
        for cfg in cfgs:
            for chan in chans:
                for nz in noises:
                    cells = []
                    for s in snrs[1:]:
                        r = next((r for r in t if (r["cfg"], r["chan"], r["noise"], r["snr"]) == (cfg, chan, nz, s)),
                                 None)
                        cells.append(str(r["wer"]) if r else "")
                    no = next((r for r in t if (r["cfg"], r["chan"], r["noise"], r["snr"]) ==
                               (cfg, chan, nz, "només")), None)
                    lines.append(f"| {cfg} | {chan} | {nz} | " + " | ".join(cells) +
                                 (f" | {no['text_out']} / {no['rule_ok']} |" if no else " | |"))
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--grid", default="exp", choices=sorted(GRIDS))
    ap.add_argument("--configs", default="base")
    ap.add_argument("--out", default="out/soroll-asr/exp")
    ap.add_argument("--model", default=str(MODEL))
    ap.add_argument("--limit", type=int, default=0, help="at most this many utterances (spread over the set)")
    ap.add_argument("--noise-only", type=int, default=None, help="noise-only clips per noise kind (grid's default)")
    ap.add_argument("--summarize", help="only rebuild the tables of this output directory")
    args = ap.parse_args(argv)
    if args.summarize:
        summarize(args.summarize)
    else:
        run(args)


if __name__ == "__main__":
    main()
