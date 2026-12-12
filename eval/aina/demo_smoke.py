"""Rehearse the three-turn demo with 8 kHz callers and a running Digui voice server."""
import argparse
import asyncio
import audioop
import json
import re
import time
import uuid
import wave
from bisect import bisect_right
from pathlib import Path

import httpx
import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

from eval.aina.suite import QUANTITY, SOURCE
from eval.voz.e2e_local import call
from gencat.text import decimal_value, fold
from gencat.voz.frases import FILLER
from gencat.voz.itn import UNITS, to_digits

CASES = ("lookup", "long-followup", "compare")
EXPECTED_ROWS = [
    {("Barcelona", 2024, "42.14")},
    {("Badalona", 2024, "33.2")},
    {("Barcelona", 2024, "42.14"), ("Badalona", 2024, "33.2")},
]
EXPECTED_AUDIO = [("42.14", "rate"), ("33.2", "rate"), ("8.94", "points")]


def caller_audio(clips, case, *, snr_db=None):
    samples, rate = sf.read(clips / f"caller-{case}.wav", dtype="int16")
    if rate != 8000 or samples.ndim != 1:
        raise ValueError(f"{case} must be 8 kHz mono")
    # Matxa phone fixtures include about half a second of noise after speech. End
    # at the last voiced 20 ms frame so that tail cannot make latency look shorter.
    frames = samples[: len(samples) // 160 * 160].astype(float).reshape(-1, 160)
    rms = np.sqrt(np.mean(frames ** 2, axis=1))
    voiced = np.flatnonzero(rms > max(150, np.percentile(rms, 10) * 1.8))
    if not len(voiced):
        raise ValueError(f"{case} contains no speech")
    samples = samples[: (voiced[-1] + 1) * 160]
    if snr_db is not None:
        # Randomize the phase of the caller spectrum to make stationary, speech-shaped noise.
        # Calibrate on voiced frames before mu-law encoding, keeping the clean timing reference.
        rng = np.random.default_rng(list(case.encode()))
        spectrum = np.abs(np.fft.rfft(samples))
        noise = np.fft.irfft(spectrum * np.exp(1j * rng.uniform(0, 2 * np.pi, len(spectrum))))
        noise_rms = np.sqrt(np.mean(noise.reshape(-1, 160)[voiced] ** 2))
        speech_rms = np.sqrt(np.mean(rms[voiced] ** 2))
        samples = samples + noise * (speech_rms / noise_rms) * 10 ** (-snr_db / 20)
        samples *= 32767 / max(32767, np.max(np.abs(samples)))
    return audioop.lin2ulaw(samples.astype("<i2").tobytes(), 2)


class PhonePlayback:
    """Schedule 8 kHz µ-law frames like /telefon's Web Audio player, including clear."""

    def __init__(self):
        self.chunks = []
        self.end = 0.0

    def push(self, at, chunk):
        start = at + 0.05 if self.end < at + 0.005 else self.end
        self.chunks.append((start, chunk))
        self.end = start + len(chunk) / 8000

    def clear(self, at):
        while self.chunks and self.chunks[-1][0] >= at:
            self.chunks.pop()
        if self.chunks:
            start, chunk = self.chunks[-1]
            self.chunks[-1] = (start, chunk[:round((at - start) * 8000)])
        self.end = 0.0


async def capture(port, inputs, asr_url, out, interrupt=False, demo_phone=False, interrupt_on_source=False,
                  record_line=False, operator=False, interrupt_after=1, interrupt_delay=0, interrupt_text=None):
    out.mkdir(parents=True, exist_ok=True)
    events, sent_at, audible = [], [], []

    player = PhonePlayback()
    legs = [[], player.chunks]
    def caller_media(chunk):
        legs[0].append((time.monotonic(), chunk))

    def received_media(chunk):
        received_at = time.monotonic()
        if record_line:
            player.push(received_at, chunk)
        pcm = audioop.ulaw2lin(chunk, 2)
        for start in range(0, len(pcm), 320):
            if audioop.rms(pcm[start:start + 320], 2) >= 150:
                audible.append(received_at + start / 16000)
    starts = {}
    input_starts = []
    server_turns = {}
    live_at = None
    call_id = ("CAprova" + uuid.uuid4().hex[:25]) if demo_phone else ("CA" + uuid.uuid4().hex)

    async def watch(response):
        nonlocal live_at
        last_citizen = 0.0
        async for line in response.aiter_lines():
            if line.startswith("data: "):
                event = json.loads(line.removeprefix("data: "))
                events.append(event)
                if "ciutada" in event:
                    last_citizen = event["t"]
                if event.get("operador") == "en_linia":
                    live_at = time.monotonic()
                if "audio_start" in event:
                    audio = event["audio_start"]
                    # VAD may split a caller clip into two server turns. Match the
                    # response to its caller clip before measuring or interrupting it.
                    stimulus = server_turns.setdefault(audio["turn"], bisect_right(input_starts, last_citizen))
                    if not stimulus or stimulus > len(sent_at) or event["t"] < sent_at[stimulus - 1]:
                        continue
                    turn = starts.setdefault(stimulus, {})
                    turn.setdefault("first", event["t"])
                    if audio["answer"] and audio["text"] not in FILLER.values():
                        turn.setdefault("answer", event["t"])
                    if audio["text"].startswith("La font és "):
                        turn["source"] = event["t"]
                    if interrupt_text and interrupt_text in fold(audio["text"]):
                        turn["target"] = event["t"]

    def time_to_interrupt():
        key = "target" if interrupt_text else ("source" if interrupt_on_source else "answer")
        target = starts.get(interrupt_after, {}).get(key)
        return target is not None and time.monotonic() >= target + interrupt_delay

    async with httpx.AsyncClient(timeout=20, base_url=f"http://127.0.0.1:{port}") as client:
        (await client.get("/health")).raise_for_status()
        async with client.stream("GET", f"/prova/events/{call_id}", timeout=None) as response:
            response.raise_for_status()
            watcher = asyncio.create_task(watch(response))
            try:
                received, timeline, marks = await call(
                    port, inputs, max_wait=30,
                    turn_answer_at=lambda i: starts.get(i + 1, {}).get("answer"),
                    on_utterance_start=input_starts.append, on_utterance_end=sent_at.append,
                    on_media=received_media, call_id=call_id,
                    on_caller_media=caller_media if record_line else None, on_clear=player.clear if record_line else None,
                    finish_last=(lambda: live_at is not None and time.monotonic() - live_at >= 10) if operator else None,
                    interrupt_now=time_to_interrupt if interrupt else None, interrupt_after=interrupt_after)
            finally:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)

        with wave.open(str(out / "call.wav"), "wb") as stream:
            stream.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            stream.writeframes(audioop.ulaw2lin(received, 2))
        if record_line:
            # Keep both sides on the same clock, including queued playback and interruptions.
            start = min(leg[0][0] for leg in legs)
            length = max(round((at - start) * 8000) + len(chunk) for leg in legs for at, chunk in leg)
            stereo = np.zeros((length, 2), dtype="<i2")
            for side, leg in enumerate(legs):
                for at, chunk in leg:
                    offset = round((at - start) * 8000)
                    samples = np.frombuffer(audioop.ulaw2lin(chunk, 2), dtype="<i2")
                    stereo[offset:offset + len(samples), side] = samples
            sf.write(out / "duplex.flac", stereo, 8000, subtype="PCM_16")
        # Exclude audio received while the caller was cutting in on the previous answer.
        begins = [entry[2] for entry in timeline if entry[0] == "utterance_end"]
        ends = [entry[2] for entry in timeline if entry[0] == "turn_end"]
        heard = []
        for start, end in zip(begins, ends):
            pcm = np.frombuffer(audioop.ulaw2lin(received[start:end], 2), dtype="<i2")
            if len(pcm):
                pcm16k = resample_poly(pcm.astype(float), 2, 1).clip(-32768, 32767).astype("<i2")
                reply = await client.post(f"{asr_url}/transcribe?language=ca", content=pcm16k.tobytes())
                reply.raise_for_status()
                heard.append(reply.json()["text"])
            else:
                heard.append("")

    # Client and server share the loopback host and monotonic clock. Measure the first
    # audible frame received on the phone for that sentence, excluding leading silence.
    latency = []
    for i, end in enumerate(sent_at, 1):
        turn = starts.get(i, {})
        times = {}
        for key in ("first", "answer"):
            first_voiced = next((t for t in audible if key in turn and t >= turn[key] - 0.02), None)
            times[key] = round(first_voiced - end, 3) if first_voiced is not None else None
        latency.append(times)
    return {"call_id": call_id, "heard": heard, "audio_latency_s": latency, "timeline": timeline,
            "events": events, "caller_starts": input_starts, "clear_count": marks.count("clear")}


def spoken_quantities(text):
    normalized = fold(to_digits(text))

    def decimal_mark(match):
        fraction = match[2]
        if fraction.isdigit():
            return f"{match[1]},{fraction}"
        digit = UNITS.get(fraction)
        return f"{match[1]},{digit}" if digit is not None and digit < 10 else match[0]

    # Standalone Catalan "set" and "nou" are ambiguous for ITN. Between
    # "coma" and a measured unit they are unambiguously decimal digits.
    normalized = re.sub(r"(\d+)\s+coma\s+(\w+)(?=\s*(?:per (?:cent|100)|%|punts?))",
                        decimal_mark, normalized)
    return {(decimal_value(match[1]), "points" if match[2].startswith("punt") else "rate")
            for match in QUANTITY.finditer(normalized)}


async def run(port, clips, asr_url, out, interrupt=False):
    evidence = await capture(port, [caller_audio(clips, case) for case in CASES], asr_url, out, interrupt)
    events, heard = evidence["events"], evidence["heard"]
    municipal = [event["dades_municipals"] for event in events if "dades_municipals" in event]
    rows = [{(row["municipi"], row["any"], row.get("percentatge")) for row in result["resultats"]}
            for result in municipal]
    spoken = [spoken_quantities(text) for text in heard]
    expected = list(zip(EXPECTED_AUDIO, spoken))
    if interrupt:
        expected = expected[1:]  # the caller cuts off Barcelona to ask about Badalona
    offset = int(interrupt)
    cities = ("barcelona", "badalona")
    attribution = all(cities[i] in fold(heard[i]) and cities[1 - i] not in fold(heard[i])
                      for i in range(offset, 2) if i < len(heard))
    cuts = [e["interrupcio"] for e in events if "interrupcio" in e]
    cut = len(cuts) == 1 and cuts[0].get("parlava") and "barcelona" in fold(cuts[0].get("tallada") or "")
    passed = {
        "official_rows": rows == EXPECTED_ROWS and all(result["font"] == SOURCE for result in municipal),
        "spoken_municipality": len(heard) == len(CASES) and attribution,
        "official_difference": bool(municipal) and municipal[-1].get("diferencia_punts_percentuals") == "8.94",
        "all_values_heard": len(spoken) == len(EXPECTED_AUDIO) and all(
            (decimal_value(value), unit) in claims for (value, unit), claims in expected),
        "barge_in" if interrupt else "no_interruptions": (cut and evidence["clear_count"] > 0) if interrupt else not cuts,
    }
    evidence["passed"] = passed
    (out / "smoke.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"passed": passed, "heard": heard}, ensure_ascii=False))
    return all(passed.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--clips", type=Path, required=True)
    parser.add_argument("--asr-url", required=True, help="Whisper server used to check the captured output audio")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--interrupt", action="store_true", help="Ask about Badalona over the Barcelona answer")
    args = parser.parse_args()
    raise SystemExit(0 if asyncio.run(run(args.port, args.clips, args.asr_url, args.out, args.interrupt)) else 1)


if __name__ == "__main__":
    main()
