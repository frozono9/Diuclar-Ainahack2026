"""Measure a running TTS server (eval/voz/tts_server.py) as the pipeline uses it: one sentence per request.

- **Turns:** the 20 turns of eval/tts/frases.jsonl (29 sentences, already normalised), each sentence in order. The
  first audio of a turn is the time to the first byte of its first sentence, which is what the citizen waits for.
- **Fixed lines:** every sentence of gencat.voz.frases.spoken(), which the server answers from its cache.
- **Concurrency:** C different sentences at once, as C calls would ask; the server batches them.

    python -m eval.voz.tts_medir --url http://127.0.0.1:8003 --out medida.json [--label omnivoice-32] [--wav-dir d]
"""
import argparse
import asyncio
import json
import pathlib
import time

import httpx

from eval.carga.stats import describe

FRASES = pathlib.Path(__file__).resolve().parents[1] / "tts" / "frases.jsonl"


async def one(client, url, text):
    t0 = time.perf_counter()
    first, body = None, bytearray()
    async with client.stream("POST", f"{url}/synthesize", json={"text": text}) as r:
        r.raise_for_status()
        async for chunk in r.aiter_bytes():
            if chunk and first is None:
                first = time.perf_counter()
            body.extend(chunk)
        rate = int(r.headers["x-sample-rate"])
        return {"text": text, "first_ms": round(1000 * ((first or time.perf_counter()) - t0), 1),
                "total_ms": round(1000 * (time.perf_counter() - t0), 1), "synth_ms": int(r.headers["x-synth-ms"]),
                "cache": r.headers["x-cache"], "batch": int(r.headers.get("x-batch", 0)),
                "audio_s": round(len(body) / 2 / rate, 3), "rate": rate}, bytes(body)


def summary(rows):
    return {"first_ms": describe([r["first_ms"] for r in rows]), "synth_ms": describe([r["synth_ms"] for r in rows]),
            "rtf": describe([r["synth_ms"] / 1000 / r["audio_s"] for r in rows if r["audio_s"]]),
            "cache_hits": sum(r["cache"] == "hit" for r in rows), "n": len(rows)}


async def run(url, concurrency=(2, 4, 8), wav_dir=None, warmup=2):
    from gencat.voz.frases import spoken
    from gencat.voz.tts import sentences
    items = [json.loads(x) for x in FRASES.read_text().splitlines() if x.strip()]
    out = {"health_start": httpx.get(f"{url}/health", timeout=10).json()}
    async with httpx.AsyncClient(timeout=120) as c:
        for i in range(warmup):  # first CUDA kernels; not counted
            await one(c, url, f"Això és una prova d'escalfament número {i + 1}.")
        turns, all_rows = [], []
        for it in items:
            rows = []
            for k, s in enumerate(it["spoken"]):
                row, pcm = await one(c, url, s)
                rows.append(row)
                if wav_dir:
                    import numpy as np
                    import soundfile as sf
                    pathlib.Path(wav_dir).mkdir(parents=True, exist_ok=True)
                    sf.write(f"{wav_dir}/{it['id']}__{k}.wav", np.frombuffer(pcm, "<i2"), row["rate"])
            turns.append({"id": it["id"], "first_ms": rows[0]["first_ms"], "rows": rows})
            all_rows += rows
        out["turn_first_audio_ms"] = describe([t["first_ms"] for t in turns])
        out["sentences"] = summary(all_rows)
        out["turns"] = turns
        fixed = [(await one(c, url, s))[0] for text, _ in spoken() for s in sentences(text)]
        out["fixed"] = summary(fixed)
        out["fixed_rows"] = fixed
        conc = {}
        pool = [s for it in items for s in it["spoken"]]
        for n in concurrency:
            texts = [pool[(i * 7 + n) % len(pool)] for i in range(n)]
            t0 = time.perf_counter()
            rows = [r for r, _ in await asyncio.gather(*[one(c, url, t) for t in texts])]
            conc[str(n)] = {**summary(rows), "wall_ms": round(1000 * (time.perf_counter() - t0), 1),
                            "batches": sorted({r["batch"] for r in rows})}
        out["concurrency"] = conc
    out["health_end"] = httpx.get(f"{url}/health", timeout=10).json()
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--label", default="")
    ap.add_argument("--wav-dir", default=None)
    ap.add_argument("--concurrency", default="2,4,8")
    args = ap.parse_args(argv)
    res = asyncio.run(run(args.url.rstrip("/"), [int(x) for x in args.concurrency.split(",")], args.wav_dir))
    res["label"] = args.label
    pathlib.Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=1))
    s = res["turn_first_audio_ms"]
    print(f"{args.label}: first audio per turn p50 {s['p50']:.0f} ms, p95 {s['p95']:.0f} ms; fixed lines p95 "
          f"{res['fixed']['first_ms']['p95']:.1f} ms ({res['fixed']['cache_hits']}/{res['fixed']['n']} hits); "
          + "; ".join(f"C={n}: p95 {v['first_ms']['p95']:.0f} ms" for n, v in res["concurrency"].items()), flush=True)


if __name__ == "__main__":
    main()
