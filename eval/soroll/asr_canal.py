"""The line between the caller's mouth and Whisper, simulated: mixing at an SNR, the browser's capture
(gencat/voz/web/linia.js), G.711 μ-law, and the server's resampling to 16 kHz.

Channels (input and output: float 16 kHz mono):
  box8k  what /telefon does today: the mic at 48 kHz, linia.js's box filter (mean of each output sample's 6 input
         samples) and decimation to 8 kHz, μ-law (linia.js's linToUlaw, bit-exact), the server decodes and
         Pipecat's SegmentedSTTService resamples 8 → 16 kHz for Whisper.
  lp8k   linia.js since fc1076e: its Downsampler (windowed-sinc low-pass at 3.7 kHz, Blackman, 48·step taps, then a
         one-pole high-pass at 80 Hz), same μ-law and server path.
  aa8k   the same with scipy's polyphase anti-aliasing filter (Kaiser) instead: a reference for "proper".
  pcm16  a wideband uplink: 16 kHz PCM16 straight to Whisper.
The 16 kHz sources carry nothing above 8 kHz, so the box filter's aliasing here is only the 4–8 kHz band
folding into 0–4 kHz; a real 48 kHz mic adds what lies above 8 kHz (not simulated).
"""
import numpy as np

CHANNELS = ("box8k", "lp8k", "aa8k", "pcm16")
_SEG_END = np.array([0x3F, 0x7F, 0xFF, 0x1FF, 0x3FF, 0x7FF, 0xFFF, 0x1FFF])


def lin_to_ulaw(pcm):
    """int16 array → μ-law bytes, as linia.js linToUlaw (Sun's G.711, as audioop and Twilio)."""
    pcm = np.asarray(pcm, dtype=np.int32) >> 2
    mask = np.where(pcm < 0, 0x7F, 0xFF)
    pcm = np.minimum(np.abs(pcm), 8159) + 0x21
    seg = np.searchsorted(_SEG_END, pcm, side="left")
    out = ((np.minimum(seg, 7) << 4) | ((pcm >> (np.minimum(seg, 7) + 1)) & 0xF)) ^ mask
    out = np.where(seg >= 8, 0x7F ^ mask, out)
    return out.astype(np.uint8)


def ulaw_to_lin(u):
    u = ~np.asarray(u, dtype=np.int32) & 0xFF
    sign, exp, mant = u & 0x80, (u >> 4) & 7, u & 0x0F
    s = (((mant << 3) + 0x84) << exp) - 0x84
    return np.where(sign != 0, -s, s).astype(np.int16)


def _to_int16(x):
    return np.clip(np.round(x * 32767), -32768, 32767).astype(np.int32)


def _box_decimate(x48):
    """linia.js capture() with ctx.sampleRate 48000: ratio 6, each output the mean of its 6 input samples."""
    n = len(x48) // 6
    return x48[:n * 6].reshape(n, 6).mean(axis=1)


def _linia_lp(x48, rate_in=48000, rate_out=8000, cutoff=3700):
    """linia.js Downsampler at an integer step (48 kHz): FIR at the output instants, then the 80 Hz high-pass."""
    from scipy.signal import lfilter
    step = rate_in // rate_out
    taps = max(31, round(48 * step) | 1)
    mid, fc = (taps - 1) / 2, cutoff / rate_in
    k = np.arange(taps)
    t = k - mid
    sinc = np.where(t == 0, 2 * fc, np.sin(2 * np.pi * fc * t) / (np.pi * np.where(t == 0, 1, t)))
    h = sinc * (0.42 - 0.5 * np.cos(2 * np.pi * k / (taps - 1)) + 0.08 * np.cos(4 * np.pi * k / (taps - 1)))
    h /= h.sum()
    y = np.convolve(x48, h)[taps - 1:len(x48)][::step]  # output i uses inputs up to its own instant (causal)
    a = np.exp(-2 * np.pi * 80 / rate_out)
    return lfilter([a, -a], [1, -a], y)  # y[n] = a (y[n-1] + s[n] - s[n-1])


def _up_8_to_16(pcm8):
    """Pipecat's segment resampler (SincAudioResampler), 8 → 16 kHz, as SegmentedSTTService does."""
    import asyncio

    from pipecat.audio.resamplers.sinc_resampler import SincAudioResampler
    data = pcm8.astype("<i2").tobytes()
    out = asyncio.run(SincAudioResampler().resample(data, 8000, 16000))
    return np.frombuffer(out, dtype="<i2").astype(np.float32) / 32768


def channel(x16, kind):
    from scipy.signal import resample_poly
    x16 = np.asarray(x16, dtype=np.float64)
    if kind == "pcm16":
        return (_to_int16(x16) / 32768).astype(np.float32)
    x48 = resample_poly(x16, 3, 1)  # the browser's 48 kHz capture of the same sound
    if kind not in ("box8k", "lp8k", "aa8k"):
        raise ValueError(kind)
    x8 = {"box8k": _box_decimate, "lp8k": _linia_lp, "aa8k": lambda v: resample_poly(v, 1, 6)}[kind](x48)
    pcm8 = ulaw_to_lin(lin_to_ulaw(_to_int16(x8)))
    return _up_8_to_16(pcm8)


# --------------------------------------------------------------------------- mixing

def frame_db(x, n=320):
    k = len(x) // n
    return 10 * np.log10(np.mean(x[:k * n].reshape(k, n) ** 2, axis=1) + 1e-12) if k else np.array([-120.0])


def speech_rms(x):
    """RMS over the active 20 ms frames (within 35 dB of the loudest), as an active speech level."""
    e = frame_db(x)
    act = e[e > e.max() - 35]
    return float(np.sqrt(np.mean(10 ** (act / 10))))


def agc(x, dbfs=-22.0):
    """The browser's automatic gain, crudely: the whole clip at one RMS, peaks limited."""
    r = np.sqrt(np.mean(x ** 2)) or 1e-9
    y = x * (10 ** (dbfs / 20) / r)
    peak = np.max(np.abs(y))
    return y * (0.95 / peak) if peak > 0.95 else y


def noise_segment(bed, n, rng, half):
    """n samples of the bed from its first ("tune") or second ("test") half, looped if short."""
    mid = len(bed) // 2
    part = bed[:mid] if half == "tune" else bed[mid:]
    if len(part) <= n:
        part = np.tile(part, n // len(part) + 2)
    start = int(rng.integers(0, len(part) - n))
    return part[start:start + n]


def mix(speech, bed, snr_db, rng, half, lead_s=0.3, tail_s=0.5, sr=16000):
    """What the VAD would hand over: lead_s of line before the speech, tail_s after, noise at snr_db under the
    speech's active level (None: clean, the speech with silent padding)."""
    lead, tail = int(lead_s * sr), int(tail_s * sr)
    x = np.concatenate([np.zeros(lead), speech, np.zeros(tail)])
    if snr_db is not None:
        nz = noise_segment(bed, len(x), rng, half)
        nr = np.sqrt(np.mean(nz ** 2)) or 1e-9
        x = x + nz * (speech_rms(speech) / nr) * 10 ** (-snr_db / 20)
    return agc(x)
