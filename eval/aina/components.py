"""Probe the non-agent models with Digui speech, routing and retrieval cases."""
import argparse
import asyncio
import io
import json
import re
import time
from pathlib import Path

import httpx
import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

from eval.aina import api
from eval.asr.capa_b import phone_channel
from gencat.text import fold, words
from gencat.voz.itn import to_digits
from gencat.voz.matxa import MatxaVoice
from gencat.voz.normalitzador import dir_en_veu

ASR_CASES = (
    ("lookup", "Quin percentatge de recollida selectiva va fer Barcelona el 2024?", ("barcelona", "2024"), "pere"),
    ("short-followup", "I a Badalona?", ("badalona",), "pere"),
    ("compare", "Quants punts percentuals de diferència hi ha entre Barcelona i Badalona?",
     ("barcelona", "badalona"), "gina"),
)
RETRIEVAL_QUERY = "Quin percentatge de recollida selectiva va fer Barcelona el 2024?"
DOCUMENTS = [
    "Sèrie de dades obertes de l'ARC. Percentatge anual de recollida selectiva de residus municipals per municipi.",
    "Calendari municipal de recollida de mobles a Barcelona, consultable per carrer i data.",
    "Taxa d'atur registrat, per municipi i any.",
]


def phone_wav(waveform, sample_rate, seed):
    line = phone_channel(waveform, sample_rate, seed=seed)
    buffer = io.BytesIO()
    sf.write(buffer, resample_poly(line, 1, 2), 8000, format="WAV", subtype="PCM_16")
    return buffer.getvalue()


def word_errors(reference, hypothesis):
    expected, got = words(reference), words(hypothesis)
    previous = list(range(len(got) + 1))
    for i, word in enumerate(expected, 1):
        current = [i]
        for j, candidate in enumerate(got, 1):
            current.append(min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (word != candidate)))
        previous = current
    return previous[-1], len(expected)


async def chat(client, model, user, system=None):
    messages = [{"role": "system", "content": system}] if system is not None else []
    messages.append({"role": "user", "content": user})
    response = await client.post("chat/completions", json={"model": model, "messages": messages})
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"]


async def transcribe(client, model, wav, language="ca"):
    response = await client.post("audio/transcriptions", data={"model": model, "language": language},
                                 files={"file": ("phone.wav", wav, "audio/wav")})
    response.raise_for_status()
    return response.json()["text"].strip()


async def asr_probe(client, model, wav, reference, entities):
    raw = await transcribe(client, model, wav)
    normalized = to_digits(raw)
    errors, total = word_errors(reference, normalized)
    return {"reference": reference, "text": raw, "heard": normalized, "errors": errors, "words": total,
            "checks": {entity: entity in words(normalized) for entity in entities}}


async def speech_probe(client, model, voice, text, lang, out):
    start = time.perf_counter()
    response = await client.post("audio/speech", json={"model": model, "input": dir_en_veu(text, lang),
                                                     "voice": voice, "response_format": "wav"})
    response.raise_for_status()
    audio_ms = round((time.perf_counter() - start) * 1000)
    waveform, sample_rate = sf.read(io.BytesIO(response.content), dtype="float32")
    if waveform.ndim > 1:
        waveform = waveform.mean(axis=1)
    if waveform.size == 0 or not np.isfinite(waveform).all() or np.max(np.abs(waveform)) < 0.001:
        raise ValueError("Speech endpoint returned empty or silent audio")
    sample = out / f"{model}-{voice}.wav"
    sample.write_bytes(response.content)
    duration = waveform.size / sample_rate
    heard = await transcribe(client, "whisper-large-v3-ca" if lang == "ca" else "whisper",
                             phone_wav(waveform, sample_rate, seed=810), lang)
    normalized = to_digits(heard)
    readable = re.sub(r"(\d+)\s+(?:coma|punto|punt)\s+(\d+)", r"\1,\2", normalized).replace(".", ",")
    expected_rate = "42,14" if lang == "ca" else "33,2"
    expected_city = "barcelona" if lang == "ca" else "badalona"
    return {"voice": voice, "sample_rate": sample_rate, "audio_s": round(duration, 2),
            "tts_ms": audio_ms, "rtf": round(audio_ms / (duration * 1000), 3),
            "sample": str(sample), "heard": heard,
            "checks": {"audio_returned": True, "rate_survives_asr_round_trip": expected_rate in readable,
                       "city_survives_asr_round_trip": expected_city in words(heard)}}


async def translation(client, source_language, text):
    content = await chat(client, "salamandra-ta-7b",
                         f"Translate the following text from {source_language} into Catalan.\n"
                         f"{source_language}: {text} \nCatalan: ", system="")
    normalized = fold(to_digits(content))
    return {"text": content, "checks": {fact: fact in normalized.replace(".", ",")
                                         for fact in ("barcelona", "2024", "recollida selectiva", "42,14")}}


async def decision(client, text, expected):
    payload = {"state": text, "questions": {"route": {
        "type": "choice", "instructions": "Quina és l'acció que el ciutadà demana?",
        "criteria": {"lookup": "Consulta la recollida selectiva amb municipi i any",
                     "clarify": "Pregunta quin any de recollida selectiva vol",
                     "outside": "La consulta demana un indicador diferent de la recollida selectiva"},
    }}}
    out = json.loads(await chat(client, "catdecide-1", json.dumps(payload, ensure_ascii=False)))
    answer = out["answers"]["route"]
    return {"expected": expected, "answer": answer,
            "checks": {"decided": answer["decided"], "right_route": answer["choice"] == expected}}


async def embedding(client):
    response = await client.post("embeddings", json={"model": "qwen3-embedding",
                                                    "input": [RETRIEVAL_QUERY, *DOCUMENTS]})
    response.raise_for_status()
    vectors = np.array([item["embedding"] for item in sorted(response.json()["data"], key=lambda item: item["index"])])
    norm = vectors / np.linalg.norm(vectors, axis=1, keepdims=True)
    scores = (norm[1:] @ norm[0]).tolist()
    return {"dimension": vectors.shape[1], "cosine_scores": scores, "checks": {"official_dataset_first": int(np.argmax(scores)) == 0}}


async def rerank(client):
    response = await client.post("rerank", json={"model": "rerank", "query": RETRIEVAL_QUERY,
                                                "documents": DOCUMENTS, "top_n": len(DOCUMENTS)})
    response.raise_for_status()
    results = response.json()["results"]
    return {"results": results, "checks": {"official_dataset_first": results[0]["index"] == 0}}


async def run(out, rpm):
    out.mkdir(parents=True, exist_ok=True)
    sample_dir = out / "audio"
    sample_dir.mkdir(exist_ok=True)
    generator = MatxaVoice(threads=2, temperature=0)
    clips = {}
    for index, (case, text, _, speaker) in enumerate(ASR_CASES):
        clip = phone_wav(generator.say(dir_en_veu(text), speaker=speaker), generator.sample_rate, index)
        clips[case] = clip
        (sample_dir / f"caller-{case}.wav").write_bytes(clip)
    async with api.connection(rpm) as client, asyncio.TaskGroup() as group:
        models = await api.catalog(client)
        semaphore = asyncio.Semaphore(3)

        async def probe(model, role, case, operation, *args):
            result = {"model": model, "role": role, "case": case}
            async with semaphore:
                start = time.perf_counter()
                try:
                    result.update(await operation(client, *args))
                    result["status"] = "responded"
                except httpx.HTTPStatusError as exc:
                    result.update(status="http_error", http_status=exc.response.status_code,
                                  error=exc.response.text.replace(api.API_KEY, "[redacted]")[:350])
                except (httpx.TransportError, KeyError, ValueError, RuntimeError) as exc:
                    result.update(status="error", error=api.safe_error(exc))
                result["latency_ms"] = round((time.perf_counter() - start) * 1000)
                with (out / "components.jsonl").open("a") as stream:
                    stream.write(json.dumps(result, ensure_ascii=False) + "\n")
                print(f"{model} {role}/{case}: {result['status']}", flush=True)

        for model in models:
            role = api.ROLES.get(model)
            if role == "asr":
                for case, text, entities, _ in ASR_CASES:
                    group.create_task(probe(model, role, case, asr_probe, model, clips[case], text, entities))
            elif model == "matxa-tts-ca":
                for voice in map(str, range(8)):
                    text = "El 2024, Barcelona va fer un 42,14 % de recollida selectiva."
                    group.create_task(probe(model, role, voice, speech_probe, model, voice, text, "ca", sample_dir))
            elif model == "kokoro":
                text = "En 2024, Badalona registró un 33,2 % de recogida selectiva."
                group.create_task(probe(model, role, "spanish", speech_probe, model, "ef_dora", text, "es", sample_dir))
            elif role == "translation":
                group.create_task(probe(model, role, "es-ca", translation, "Spanish",
                                        "En 2024, Barcelona registró un 42,14 % de recogida selectiva."))
                group.create_task(probe(model, role, "en-ca", translation, "English",
                                        "In 2024, Barcelona recorded a 42.14% selective collection rate."))
            elif role == "decision":
                cases = {"lookup": RETRIEVAL_QUERY, "clarify": "I quina recollida selectiva fa Barcelona?",
                         "outside": "Quina és la taxa d'atur de Barcelona el 2024?"}
                for label, text in cases.items():
                    group.create_task(probe(model, role, label, decision, text, label))
            elif role == "embedding":
                group.create_task(probe(model, role, "official-source", embedding))
            elif role == "rerank":
                group.create_task(probe(model, role, "official-source", rerank))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--rpm", type=int, choices=range(1, 61), default=12, metavar="1..60")
    args = parser.parse_args()
    if (args.out / "components.jsonl").exists():
        parser.error("Use a new --out directory for a new component run")
    asyncio.run(run(args.out, args.rpm))


if __name__ == "__main__":
    main()
