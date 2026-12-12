"""Citizen audio for the load test: real citizen turns from the layer C traces, spoken as layer C spoke them.

Whisper's cost depends on the audio (the decoder runs once per output token), so the ASR gets speech, not noise.
The turns are picked evenly by rank of their speech length, so every length in the traces has a clip nearby; the load
generator sends the clip nearest to each turn's audio_s.

    citizen text → normalitzador → Matxa (the task's voice, as eval/bench/voz_channel.py) → phone channel
    (8 kHz, 300–3400 Hz, 15 dB, μ-law; eval/asr/capa_b.py) → 16 kHz PCM16, what the pipeline sends to the ASR

Also measures Matxa's speaking rate with the agent's voice (elia), for the call-length estimate in perfil.summary.

    uv run --extra voz python -m eval.carga.clips --out eval/results/carga/inputs/clips.npz [--n 96]

On a GPU machine without the traces: export the texts on the box, synthesise there.

    uv run python -m eval.carga.clips --export-texts texts.json          # box: the picked turns, no audio
    python -m eval.carga.clips --texts texts.json --out clips.npz        # GPU machine (Matxa on CPU or --cuda)
"""
import argparse
import json
import time

import numpy as np

from eval.carga import perfil


def citizen_turns(paths=None):
    out = []
    for p in paths or perfil.default_paths():
        with open(p) as f:
            for line in f:
                row = json.loads(line)
                for t in row["turns"]:
                    if t["role"] == "ciutada" and t.get("audio_s") and t.get("text", "").strip():
                        out.append({"task_id": row["task_id"], "text": t["text"], "audio_s": t["audio_s"]})
    return out


def agent_sentences(paths=None, n=40):
    out = []
    for p in paths or perfil.default_paths():
        with open(p) as f:
            for line in f:
                row = json.loads(line)
                out += [t["text"] for t in row["turns"] if t["role"] == "agent" and t.get("text")]
                if len(out) >= n:
                    return out[:n]
    return out


def pick(n):
    turns = sorted(citizen_turns(), key=lambda t: t["audio_s"])
    return [turns[round(i * (len(turns) - 1) / (n - 1))] for i in range(n)]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    ap.add_argument("--n", type=int, default=96)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--cuda", action="store_true")
    ap.add_argument("--model", default=None, help="Matxa ONNX file (default: Hugging Face)")
    ap.add_argument("--texts", default=None, help="texts.json from --export-texts instead of the traces")
    ap.add_argument("--export-texts", default=None)
    args = ap.parse_args(argv)
    if args.export_texts:
        with open(args.export_texts, "w") as f:
            json.dump({"citizen": pick(args.n), "agent": agent_sentences()}, f, ensure_ascii=False)
        return
    if args.texts:
        with open(args.texts) as f:
            texts = json.load(f)
    else:
        texts = {"citizen": pick(args.n), "agent": agent_sentences()}

    from eval.asr.capa_b import phone_channel
    from eval.bench.voz_channel import voice_for
    from gencat.voz.matxa import SAMPLE_RATE, MatxaVoice
    from gencat.voz.normalitzador import dir_en_veu
    from gencat.voz.politica import detect_lang

    picks = texts["citizen"]
    voice = MatxaVoice(args.model, threads=args.threads, use_cuda=args.cuda)
    arrays, meta = {}, []
    t0 = time.monotonic()
    for i, t in enumerate(picks):
        lang = detect_lang(t["text"]) or "ca"
        wav = voice.say(dir_en_veu(t["text"], lang), voice_for(t["task_id"]))
        line = phone_channel(wav, SAMPLE_RATE, seed=i)
        arrays[f"clip{i}"] = (np.clip(line, -1, 1) * 32767).astype("<i2")
        meta.append({"task_id": t["task_id"], "trace_audio_s": t["audio_s"], "clip_s": len(line) / 16000})
    synth_s = time.monotonic() - t0
    # the agent's speaking rate: characters of written text per second of Matxa audio, voice elia
    chars = secs = 0
    for s in texts["agent"]:
        wav = voice.say(dir_en_veu(s, "ca"))
        chars, secs = chars + len(s), secs + len(wav) / SAMPLE_RATE
    info = {"clips": meta, "agent_chars_per_s": chars / secs if secs else None, "synth_s": synth_s}
    np.savez(args.out, n=np.array(len(picks)), meta=np.array(json.dumps(info)), **arrays)
    durs = [m["clip_s"] for m in meta]
    print(json.dumps({"n": len(picks), "providers": voice.sess.get_providers(), "clip_s_min": min(durs), "clip_s_max": max(durs),
                      "clip_s_mean": sum(durs) / len(durs), "agent_chars_per_s": info["agent_chars_per_s"],
                      "synth_s": round(synth_s, 1)}))


if __name__ == "__main__":
    main()
