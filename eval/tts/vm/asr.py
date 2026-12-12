"""Every synthesised sentence, clean (16 kHz) and through the phone channel, by Whisper 3370h (as in capa B).

Writes out/asr.jsonl: one row per (candidate, sentence) with the clean and phone transcripts.
"""
import json
import sys
import zlib

import numpy as np
import soundfile as sf

from comun import B

sys.path.insert(0, str(B / "repo"))
from eval.asr.capa_b import MODELS, Whisper, clean_16k, phone_channel  # noqa: E402

only = set(sys.argv[1:])
asr = Whisper(MODELS["3370h"])
done = set()
out_path = B / "out" / "asr.jsonl"
if out_path.exists():
    done = {(r["candidato"], r["wav"]) for r in map(json.loads, open(out_path))}
with open(out_path, "a") as out:
    for meta_path in sorted((B / "out").glob("*/meta.json")):
        meta = json.loads(meta_path.read_text())
        cand = meta["candidato"]
        if only and cand not in only:
            continue
        for r in meta["frases"]:
            if (cand, r["wav"]) in done:
                continue
            wav, sr = sf.read(meta_path.parent / r["wav"], dtype="float32")
            seed = zlib.crc32(r["wav"].encode())  # same noise for every candidate on the same sentence
            clean, _, _ = asr(clean_16k(wav, sr))
            phone, ms, _ = asr(phone_channel(wav, sr, seed=seed))
            out.write(json.dumps({"candidato": cand, "wav": r["wav"], "id": r["id"], "k": r["k"], "ref": r["text"],
                                  "limpio": clean, "telefon": phone, "asr_ms": round(ms)}, ensure_ascii=False) + "\n")
            out.flush()
            print(cand, r["wav"], "|", phone, flush=True)
