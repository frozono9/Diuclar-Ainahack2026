"""Stopgap audio for the call-level noise benchmark (eval.soroll.trucada) while the shared set is not ready.

Writes the same layout as ~/.cache/ainahack26/soroll (16 kHz mono):

  <out>/veu/<id>.wav + veu/manifest.jsonl   caller utterances ({"id", "text", "speaker", "source", "lang"})
  <out>/soroll/babble/*.wav                 six Matxa voices talking at once, far-field (reverb, low-pass)
  <out>/soroll/talker/*.wav                 one competing voice nearby (light reverb), with pauses
  <out>/READY

The caller voices are Matxa speakers the babble does not use. Synthetic far-field speech is a stand-in for a room:
it is what the benchmark can produce without recordings, not a measurement of the venue.

    uv run python -m eval.soroll.trucada_veus --out out/soroll-trucada/assets
"""
import argparse
import json
import pathlib

import numpy as np

SR = 16000

CALLER = {
    "familia": "Bon dia, voldria demanar el títol de família nombrosa.",
    "carnet": "Necessito renovar el carnet de conduir. Què he de fer?",
    "padro": "Quins documents necessito per empadronar-me a Girona?",
    "cita": "Com puc demanar cita prèvia al metge de capçalera?",
    "beca": "Vull saber si encara puc demanar la beca de menjador.",
    "persona": "Vull parlar amb una persona, si us plau.",
    "talla1": "Espera, espera, no és això el que t'he demanat.",
    "talla2": "Perdona, però jo volia una altra cosa diferent.",
    "si": "Sí, si us plau.",
}
CALLER_SPEAKERS = ["pere", "olga", "quim", "gina"]

ROOM = [
    "Passa'm el metro quan puguis, que no el trobo.", "Igual si caic a la Xocho després de dinar.",
    "I llavors què va dir el professor de l'examen?", "Ah, doncs jo ho tinc gairebé acabat.",
    "No sé si arribarem a temps per la presentació.", "On has deixat el carregador del portàtil?",
    "Has vist el missatge que han enviat al grup?", "Bueno, pues mañana lo miramos con calma.",
    "Y luego vamos a cenar todos juntos, ¿no?", "Això ja ho havíem provat ahir a la nit.",
    "Algú té un cable USB de tipus C?", "Jo crec que el model està sobreentrenat.",
    "Va, que ja gairebé ho tenim, no t'enfadis.", "Quina hora és? Em sembla que fa tard.",
    "La demo surt molt millor si ho fem en directe.", "Doncs a mi m'agrada més la primera versió.",
    "Tenim cafè o se n'ha acabat un altre cop?", "Mira, ho he posat a la pantalla gran.",
    "No funciona el wifi en aquesta sala.", "Quan acabem anem a fer una cervesa.",
]
ROOM_SPEAKERS = ["elia", "grau", "emma", "lluc", "arnau", "olga", "quim"]


def resample(wav, sr_in, sr_out=SR):
    from math import gcd

    from scipy.signal import resample_poly
    g = gcd(sr_in, sr_out)
    return resample_poly(wav, sr_out // g, sr_in // g).astype(np.float32)


def reverb(wav, rt60, rng, wet=0.5):
    """An exponentially decaying noise impulse response: enough to make speech sound distant."""
    n = int(rt60 * SR)
    ir = rng.standard_normal(n).astype(np.float32) * np.exp(-6.9 * np.arange(n) / n).astype(np.float32)
    ir /= np.sqrt(np.sum(ir ** 2))
    from scipy.signal import fftconvolve
    out = (1 - wet) * wav + wet * fftconvolve(wav, ir)[:len(wav)]
    return out.astype(np.float32)


def lowpass(wav, hz):
    from scipy.signal import butter, sosfilt
    return sosfilt(butter(4, hz, fs=SR, output="sos"), wav).astype(np.float32)


def rms(x):
    return float(np.sqrt(np.mean(x ** 2) + 1e-12))


def stream(voice, speaker, rng, seconds, pause=(0.2, 1.5)):
    out, n = [], 0
    while n < seconds * SR:
        text = ROOM[rng.integers(len(ROOM))]
        w = resample(voice.say(text, speaker), 22050)
        w /= rms(w) + 1e-9
        gap = np.zeros(int(rng.uniform(*pause) * SR), np.float32)
        out += [w, gap]
        n += len(w) + len(gap)
    return np.concatenate(out)[:int(seconds * SR)]


def main(argv=None):
    import soundfile as sf

    from gencat.voz.matxa import MatxaVoice
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="out/soroll-trucada/assets")
    ap.add_argument("--seconds", type=float, default=90)
    args = ap.parse_args(argv)
    out = pathlib.Path(args.out)
    (out / "veu").mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(7)
    voice = MatxaVoice(threads=4)
    rows = []
    for i, (key, text) in enumerate(CALLER.items()):
        for speaker in CALLER_SPEAKERS[:2] if key in ("familia", "talla1") else [CALLER_SPEAKERS[i % 4]]:
            w = resample(voice.say(text, speaker), 22050)
            w = 0.1 * w / rms(w)
            uid = f"{key}-{speaker}"
            sf.write(out / "veu" / f"{uid}.wav", w, SR)
            rows.append({"id": uid, "text": text, "speaker": speaker, "source": "matxa", "lang": "ca"})
    (out / "veu" / "manifest.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    for kind in ("babble", "talker"):
        (out / "soroll" / kind).mkdir(parents=True, exist_ok=True)
    for take in range(2):
        mix = sum(stream(voice, s, rng, args.seconds) for s in rng.permutation(ROOM_SPEAKERS)[:6])
        mix = lowpass(reverb(mix, 0.6, rng, wet=0.7), 3400)
        sf.write(out / "soroll" / "babble" / f"matxa6-{take}.wav", 0.1 * mix / rms(mix), SR)
        talk = lowpass(reverb(stream(voice, ROOM_SPEAKERS[take], rng, args.seconds, pause=(0.5, 2.5)), 0.4, rng,
                              wet=0.4), 3800)
        sf.write(out / "soroll" / "talker" / f"matxa1-{take}.wav", 0.1 * talk / rms(talk), SR)
    (out / "READY").write_text("stopgap: Matxa voices\n")
    print(f"{len(rows)} utterances and noise beds in {out}")


if __name__ == "__main__":
    main()
