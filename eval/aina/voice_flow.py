"""Pass each API ASR's phone transcript to Digui, holding the language model fixed."""
import argparse
import asyncio
import json
from pathlib import Path
from unittest.mock import patch

from eval.aina import api
from eval.aina.components import phone_wav, speech_probe, transcribe
from eval.aina.run import trial
from eval.aina.suite import load_fixture, load_tasks, replay
from gencat.voz.itn import to_digits
from gencat.voz.matxa import MatxaVoice
from gencat.voz.normalitzador import dir_en_veu

LONG_FOLLOWUP = "I el percentatge de recollida selectiva a la ciutat de Badalona?"
PROFILE = {"id": "alia-40b", "model": "alia-40b", "thinking": False, "max_tokens": 512}


async def run(folder, rpm):
    task = next(item for item in load_tasks() if item["id"] == "badalona-repregunta-v1")
    component_rows = [json.loads(line) for line in (folder / "components.jsonl").read_text().splitlines()]
    asr = {(row["model"], row["case"]): row for row in component_rows if row["role"] == "asr"}
    models = sorted(model for model, case in asr if case == "lookup")
    generator = MatxaVoice(threads=2, temperature=0)
    long_audio = phone_wav(generator.say(dir_en_veu(LONG_FOLLOWUP), speaker="pere"), generator.sample_rate, seed=3)
    audio = folder / "audio"
    (audio / "caller-long-followup.wav").write_bytes(long_audio)
    results = []
    async with api.connection(rpm) as client:
        for model in models:
            if not all(asr[model, case]["status"] == "responded" for case in ("lookup", "short-followup")):
                results.append({"asr": model, "status": "infrastructure", "reason": "No recorded ASR output"})
                continue
            long_text = to_digits(await transcribe(client, model, long_audio))
            for case, followup in (("short", asr[model, "short-followup"]["heard"]), ("long", long_text)):
                variant = {**task, "turns": [asr[model, "lookup"]["heard"], followup]}
                with patch("gencat.waste.lookup", replay(load_fixture())):
                    result = await trial(client, PROFILE, variant, 1)
                results.append({"asr": model, "case": case, **result})
                print(model, case, result["status"], flush=True)
        first_answer = next((sentence for item in results for turn in item.get("turns", [])[:1]
                             for sentence in turn["spoken"] if "42,14" in sentence), None)
        if first_answer:
            # Use an actual response from Digui, then check the spoken rate after TTS and the phone channel.
            live_audio = audio / "agent"
            live_audio.mkdir(exist_ok=True)
            narration = await speech_probe(client, "matxa-tts-ca", "2", first_answer, "ca", live_audio)
            results.append({"tts": "matxa-tts-ca", "agent_response": first_answer, **narration})
    (folder / "voice-flow.json").write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--rpm", type=int, choices=range(1, 61), default=12, metavar="1..60")
    args = parser.parse_args()
    asyncio.run(run(args.run, args.rpm))


if __name__ == "__main__":
    main()
