"""Is a Whisper transcript the caller's speech, or noise and background voices made into text?

`features(segments)` reads what faster-whisper returns (avg_logprob, no_speech_prob, compression_ratio, the
temperature it settled on); `verdict(info)` gives
  ok      take it as a turn;
  dubtos  probably speech but unreliable: the dialogue may ask the caller to repeat instead of acting on it;
  soroll  noise, background speech or a Whisper hallucination: no turn at all.
Thresholds tuned on eval/soroll (docs/voz.md, «Ruido y ASR»). Pure: no model, no I/O.
"""
import contextvars
import re
import unicodedata

# Set while gencat.voz.interrupcions transcribes the caller's speech over Digui (a barge-in "look"): those
# decodes go greedy, without fallback or prompt, and never reach on_asr (gencat/voz/pipeline.py).
LOOKING = contextvars.ContextVar("asr_look", default=False)
KEYS = ("avg_logprob", "no_speech_prob", "compression_ratio", "ms")

# What Whisper writes on noise, music or silence (subtitle credits, sign-offs), folded (see _fold).
HALLUCINATIONS = (
    "subtitols", "subtitulos", "amara org", "gracies per veure", "gracias por ver", "suscribete", "subscriu te",
    "musica", "aplaudiments", "aplausos", "rialles", "risas", "silenci", "fins la propera", "fins aviat",
)
# Interjections and fillers that are never a request alone (the turn-taking side keeps its own NOISE list).
FILLERS = {"ah", "eh", "oh", "uh", "um", "mm", "mmm", "hm", "hmm", "mhm", "ehm", "em", "ai", "ui", "bueno", "pues",
           "i", "y", "o", "a", "que", "doncs", "luego", "i luego", "y luego", "vale"}
# a lone filler is soroll unless Whisper is sure of it; "vale" and "doncs" are kept when confident
CONFIDENT_FILLER = {"vale", "doncs", "bueno"}

AVG_LOGPROB_SOROLL = -1.0   # below: noise, whatever else (faster-whisper's own log_prob_threshold)
NO_SPEECH_SOROLL = 0.6      # above, with a weak avg_logprob (< AVG_LOGPROB_DUBTOS): noise
AVG_LOGPROB_DUBTOS = -0.6   # below: unreliable
COMPRESSION_SOROLL = 2.4    # above: Whisper is looping (faster-whisper's compression_ratio_threshold)
FALLBACK_DUBTOS = 0.5       # the decode needed temperature ≥ this: unreliable


def _get(seg, name, default=None):
    return seg.get(name, default) if isinstance(seg, dict) else getattr(seg, name, default)


def features(segments, duration_s=None):
    """{"text", "avg_logprob", "no_speech_prob", "compression_ratio", "temperature", "n_segments", "duration_s",
    "word_prob"} from faster-whisper Segments (or dicts with the same fields). avg_logprob is token-weighted
    over the segments; no_speech_prob, compression_ratio and temperature are the worst segment's."""
    segs = list(segments)
    text = " ".join((_get(s, "text") or "").strip() for s in segs).strip()
    out = {"text": text, "avg_logprob": None, "no_speech_prob": None, "compression_ratio": None,
           "temperature": None, "n_segments": len(segs), "duration_s": duration_s, "word_prob": None}
    if not segs:
        return out
    weights = [max(1, len(_get(s, "tokens") or [])) for s in segs]
    out["avg_logprob"] = round(sum(_get(s, "avg_logprob", 0.0) * w for s, w in zip(segs, weights)) / sum(weights), 4)
    out["no_speech_prob"] = round(max(_get(s, "no_speech_prob", 0.0) for s in segs), 4)
    out["compression_ratio"] = round(max(_get(s, "compression_ratio", 0.0) for s in segs), 3)
    out["temperature"] = max(_get(s, "temperature", 0.0) or 0.0 for s in segs)
    words = [w for s in segs for w in (_get(s, "words") or [])]
    if words:
        out["word_prob"] = round(sum(_get(w, "probability", 0.0) for w in words) / len(words), 4)
    return out


def _fold(text):
    t = unicodedata.normalize("NFKD", (text or "").lower()).encode("ascii", "ignore").decode()
    t = re.sub(r"[^a-z0-9 ]", " ", t.replace("l.l", "ll").replace("'", " ").replace("-", " "))
    return re.sub(r"\s+", " ", t).strip()


def reason(info):
    """(verdict, why): the rule, with the clause that decided it."""
    text = _fold(info.get("text"))
    if not text:
        return "soroll", "buit"
    lp, ns = info.get("avg_logprob"), info.get("no_speech_prob")
    cr, temp = info.get("compression_ratio"), info.get("temperature")
    if any(h in text for h in HALLUCINATIONS):
        return "soroll", "al·lucinacio"
    if cr is not None and cr > COMPRESSION_SOROLL:
        return "soroll", "repeticio"
    if text in FILLERS and not (text in CONFIDENT_FILLER and (lp is None or lp >= AVG_LOGPROB_DUBTOS / 2)):
        return "soroll", "farcit"
    if lp is None:  # no confidence (an older server): trust the text, as before
        return "ok", "sense_confianca"
    if lp < AVG_LOGPROB_SOROLL:
        return "soroll", "logprob"
    if ns is not None and ns > NO_SPEECH_SOROLL and lp < AVG_LOGPROB_DUBTOS:
        return "soroll", "no_speech"
    if lp < AVG_LOGPROB_DUBTOS:
        return "dubtos", "logprob"
    if temp is not None and temp >= FALLBACK_DUBTOS:
        return "dubtos", "temperatura"
    return "ok", "ok"


def verdict(info):
    return reason(info)[0]


def record(info):
    """What on_asr gets: {"text", "verdict", "why", "avg_logprob", "no_speech_prob", "compression_ratio", "ms"}."""
    v, why = reason(info)
    return {"text": (info.get("text") or "").strip(), "verdict": v, "why": why, **{k: info.get(k) for k in KEYS}}
