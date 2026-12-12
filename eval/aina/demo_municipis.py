"""Measure phone latency over 24 distinct municipal lookups."""
import argparse
import asyncio
import json
from bisect import bisect_right
from pathlib import Path

import httpx

from eval.aina.components import phone_wav
from eval.aina.demo_load import summary
from eval.aina.demo_smoke import SOURCE, caller_audio, capture, spoken_quantities
from gencat.text import decimal_value, fold

CITIES = (
    "Girona", "Lleida", "Tarragona", "Reus", "Terrassa", "Sabadell",
    "Gavà", "Granollers", "Igualada", "Mataró", "Manresa", "Olot",
    "Vic", "Tortosa", "Balaguer", "Figueres", "Banyoles", "Mollet del Vallès",
    "Amposta", "Valls", "Berga", "Solsona", "Cervera", "Calella",
)


def make_clips(folder):
    from gencat.voz.matxa import MatxaVoice

    folder.mkdir(parents=True, exist_ok=True)
    voice = MatxaVoice(threads=2, temperature=0)
    for i, city in enumerate(CITIES):
        question = f"Quin percentatge de recollida selectiva va fer {city} el dos mil vint-i-quatre?"
        wav = phone_wav(voice.say(question, speaker="gina"), voice.sample_rate, seed=i)
        (folder / f"caller-{i}.wav").write_bytes(wav)


def correct_row(city, data):
    rows = (data or {}).get("resultats", [])
    if len(rows) != 1 or data.get("font") != SOURCE:
        return False
    row = rows[0]
    return fold(row["municipi"]) == fold(city) and row["any"] == 2024 and row.get("percentatge") is not None


def check(city, data, heard):
    if not correct_row(city, data):
        return False
    value = decimal_value(data["resultats"][0]["percentatge"])
    return spoken_quantities(heard) == {(value, "rate")} and fold(city) in fold(heard)


def grade_call(cities, trace):
    # A clarification has no console row. Keep its slot so subsequent cities
    # are graded against their own audio and the last console state of that turn.
    sources = [None] * len(cities)
    for event in trace["events"]:
        if "dades_municipals" in event:
            index = bisect_right(trace["caller_starts"], event["t"]) - 1
            if 0 <= index < len(cities):
                sources[index] = event["dades_municipals"]
    heard = trace["heard"]
    checks = [check(city, data, heard[i] if i < len(heard) else "")
              for i, (city, data) in enumerate(zip(cities, sources))]
    return {"cities": cities, "heard": heard, "source": sources, "checks": checks,
            "requested_rows": [correct_row(city, data) for city, data in zip(cities, sources)],
            "caller_asr": [e["ciutada"] for e in trace["events"] if "ciutada" in e],
            "passed": all(checks), "latencies": trace["audio_latency_s"]}


async def measure(args):
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{args.port}") as client:
        before = (await client.get("/health/tts")).raise_for_status().json()
        if before["engine"] != "vermut" or not before["fixed_ready"] or before["errors"]:
            raise RuntimeError("The Vermut phone pipeline must finish warming its fixed phrases")
        if before["municipal_cache"]["entries"]:
            raise RuntimeError("Start a fresh pipeline for the distinct-city run")
        args.out.mkdir(parents=True, exist_ok=False)

        async def one(first):
            cities = CITIES[first:first + 3]
            out = args.out / f"call-{first // 3:02}"
            inputs = [caller_audio(args.clips, i) for i in range(first, first + len(cities))]
            try:
                trace = await capture(args.port, inputs, args.asr_url, out)
            except Exception as exc:
                return {"cities": cities, "passed": False, "error": type(exc).__name__}
            (out / "trace.json").write_text(json.dumps(trace, ensure_ascii=False))
            return grade_call(cities, trace)

        calls = []
        for start in range(0, len(CITIES), 3 * args.concurrency):
            group = range(start, min(start + 3 * args.concurrency, len(CITIES)), 3)
            calls.extend(await asyncio.gather(*(one(i) for i in group)))
            report = summary(calls, args.concurrency)
            report.update(planned_turns=len(CITIES),
                          source_correct=sum(sum(c.get("requested_rows", [])) for c in calls),
                          sound_correct=sum(sum(c.get("checks", [])) for c in calls))
            after = (await client.get("/health/tts")).raise_for_status().json()
            report.update(cache_before=before["municipal_cache"], cache_after=after["municipal_cache"],
                          design="24 different city/year rows, without interruptions, eight calls")
            (args.out / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
            print(report["measures"], flush=True)
        return report["pass"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clips", required=True, type=Path)
    parser.add_argument("--prepare", action="store_true", help="Generate the 24 caller clips and exit")
    parser.add_argument("--port", type=int)
    parser.add_argument("--concurrency", type=int, default=2, choices=(1, 2))
    parser.add_argument("--asr-url")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.prepare:
        make_clips(args.clips)
    else:
        if not (args.out and args.asr_url and args.port):
            parser.error("measurement requires --out, --asr-url and --port")
        raise SystemExit(0 if asyncio.run(measure(args)) else 1)
