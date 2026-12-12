"""Offline sweep of the call's VAD (gencat.voz.soroll.make_vad) on the benchmark's mixtures, without a pipeline.

Seconds per config instead of the call benchmark's minutes, to choose what eval.soroll.trucada then measures:
  starts/min   VAD speech starts per minute of noise alone (each can open a citizen turn)
  hit          caller utterances with VAD speech during them; onset: from speech start; end: from speech end to the
               VAD's stop (how long the room keeps the turn open)
  extra        VAD starts in the 3 s of noise around each utterance

    uv run --extra voz python -m eval.soroll.trucada_vad --grid "VAD_GATE_DB=0,6,8,10"
"""
import argparse
import asyncio
import itertools
import json

import numpy as np

from eval.soroll import trucada as T


def run_vad(cfg, audio, agc=False):
    """VAD states for 8 kHz float audio, one per 32 ms window: list of (t_s, speaking)."""
    from pipecat.audio.vad.vad_analyzer import VADState

    from gencat.voz.soroll import make_vad
    vad = make_vad(cfg)
    vad.set_sample_rate(8000)
    if agc:
        a = T.Agc()
        audio = np.concatenate([a(audio[i:i + 160]) for i in range(0, len(audio) - 159, 160)])
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
    # through μ-law, as the line carries it
    pcm = np.frombuffer(T.audioop.ulaw2lin(T.audioop.lin2ulaw(pcm.tobytes(), 2), 2), dtype="<i2")
    out = []
    for i in range(0, len(pcm) - 255, 256):
        st = vad._run_analyzer(pcm[i:i + 256].tobytes())
        out.append((i / 8000, st in (VADState.SPEAKING, VADState.STOPPING)))
    return out


def segments(states):
    segs, on = [], None
    for t, s in states:
        if s and on is None:
            on = t
        elif not s and on is not None:
            segs.append((on, t))
            on = None
    if on is not None:
        segs.append((on, states[-1][0]))
    return segs


def evaluate(cfg, kinds, snrs, agc=False):
    utts = T.Utterances(T.STOPGAP / "veu")
    ids = [i for i in sorted(utts.rows) if not i.startswith("si-")]
    rows = []
    for kind in kinds:
        for snr in snrs:
            bed = T.noise_bed(kind, 0, 50, snr, seed=1)
            noise_starts = len(segments(run_vad(cfg, bed, agc)))
            hits, onsets, ends, extra = 0, [], [], 0
            for n, uid in enumerate(ids):
                speech = utts.audio(uid)
                a, b = T.voiced_span(speech)
                pre = 3.0
                bed = T.noise_bed(kind, n + 1, pre + len(speech) / 8000 + 6, snr, seed=n + 7)
                mix = bed.copy()
                k = int(pre * 8000)
                mix[k:k + len(speech)] += speech
                s0, s1 = pre + a / 8000, pre + b / 8000
                segs = segments(run_vad(cfg, mix, agc))
                inside = [sg for sg in segs if sg[1] >= s0 and sg[0] <= s1 + 0.2]
                extra += len(segs) - len(inside)
                if inside:
                    hits += 1
                    onsets.append(inside[0][0] - s0)
                    ends.append(min(inside[-1][1], s1 + 6) - s1)
            med = lambda xs: round(float(np.median(xs)), 2) if xs else None  # noqa: E731
            rows.append({"kind": kind, "snr": snr, "starts_min": round(noise_starts / (50 / 60), 1),
                         "hit": f"{hits}/{len(ids)}", "onset": med(onsets), "end": med(ends),
                         "end_max": round(max(ends), 2) if ends else None, "extra": extra})
    return rows


def main(argv=None):
    import os
    ap = argparse.ArgumentParser()
    ap.add_argument("--grid", action="append", default=[], help='ENV=v1,v2 (repeatable): the product is swept')
    ap.add_argument("--kinds", default="cafeteria,babble,talker")
    ap.add_argument("--snr", default="clean,20,10,5,0")
    ap.add_argument("--agc", action="store_true")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    from gencat.voz.pipeline import Config
    axes = [(g.split("=")[0], g.split("=", 1)[1].split(",")) for g in args.grid]
    snrs = [T.parse_snr(s) for s in args.snr.split(",")]
    results = []
    for combo in itertools.product(*[v for _, v in axes]) if axes else [()]:
        env = dict(zip([k for k, _ in axes], combo))
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        cfg = Config()
        for k, v in old.items():
            if v is None:
                os.environ.pop(k)
            else:
                os.environ[k] = v
        for r in evaluate(cfg, args.kinds.split(","), snrs, args.agc):
            results.append({**env, **r})
            print(json.dumps(results[-1]), flush=True)
    if args.out:
        with open(args.out, "w") as f:
            json.dump(results, f, indent=1)


if __name__ == "__main__":
    asyncio.run(asyncio.sleep(0)) or main()
