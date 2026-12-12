"""OmniVoice (k2-fsa, weights CC BY-NC) as Digui's voice, cloned from one OpenSLR 69 clip (CC BY-SA 4.0).

The TTS comparison (docs/tts.md) chose it: a third of Matxa's CER over the phone, no digit lost, 3.6 GB of GPU.
It is not autoregressive and does not stream, so it goes sentence by sentence (gencat.voz.tts). Loaded once in fp16
at the pinned revision; the voice clone prompt is computed once at start, not per sentence; a fixed seed per
call to generate() makes the same sentence sound the same. One generate() at a time per GPU (a lock); several
sentences can share one call (`say_pcm16_batch`), which is how the TTS server batches concurrent calls.

Configuration (environment, read by `from_env`):
  OMNIVOICE_MODEL   local directory or Hugging Face repo (default k2-fsa/OmniVoice at REVISION)
  OMNIVOICE_STEPS   decoding steps, 32 (the paper's 16 is faster and a little less clean: docs/tts.md)
  OMNIVOICE_VOICE   M (default, chosen by ear on 28/11) or F, the two clips in gencat/voz/veus/
  OMNIVOICE_DEVICE  cuda:0
"""
import os
import pathlib
import threading

import numpy as np

from gencat.voz.tts import to_pcm16

REPO, REVISION = "k2-fsa/OmniVoice", "3fc979d1cd72492cd679c5ac2611e0d7ac047ba1"
SAMPLE_RATE = 24000
VOICE_DIR = pathlib.Path(__file__).parent / "veus"
VOICES = {  # OpenSLR 69 (docs/tts.md): the reference clip and what is said in it
    "F": ("caf_09901_02143620428.wav", "Al mar Mort resulta molt fàcil fer-hi el mort"),
    "M": ("cam_08967_01421517524.wav", "Encara recordo la cançoneta de l'anunci de Freixenet de quan érem petits."),
}
DEFAULT_STEPS = 32
DEFAULT_VOICE = "M"


def load_model(model=None, device="cuda:0"):
    import torch
    from omnivoice import OmniVoice
    model = model or REPO
    kw = {} if os.path.isdir(model) else {"revision": REVISION}
    return OmniVoice.from_pretrained(model, device_map=device, dtype=torch.float16, **kw)


def generation_config(steps):
    try:
        from omnivoice.models.omnivoice import OmniVoiceGenerationConfig
    except ImportError:  # a fake model in tests
        return {"num_step": steps}
    return {"generation_config": OmniVoiceGenerationConfig(num_step=steps)}


def _seed(seed):
    try:
        import torch
    except ImportError:
        return
    torch.manual_seed(seed)


class OmniVoiceVoice:
    """`say_pcm16(text, language)` → 16-bit PCM at 24 kHz, blocking. `model` can be any object with OmniVoice's
    `generate` and `create_voice_clone_prompt` (tests pass a fake); by default the real one is loaded."""

    def __init__(self, model=None, voice=DEFAULT_VOICE, steps=DEFAULT_STEPS, device="cuda:0", ref_dir=None, seed=0,
                 model_path=None):
        voice = (voice or DEFAULT_VOICE).upper()
        if voice not in VOICES:
            raise ValueError(f"OMNIVOICE_VOICE must be one of {sorted(VOICES)}, not {voice!r}")
        self.model = model if model is not None else load_model(model_path, device)
        self.voice, self.steps, self.seed, self.device = voice, int(steps), seed, device
        self.name = f"omnivoice-{voice}-{self.steps}"
        self.sample_rate = int(getattr(self.model, "sampling_rate", None) or SAMPLE_RATE)
        ref, self.ref_text = VOICES[voice]
        self.ref_audio = str(pathlib.Path(ref_dir or VOICE_DIR) / ref)
        self.prompt = self.model.create_voice_clone_prompt(ref_audio=self.ref_audio, ref_text=self.ref_text)
        self._gen = generation_config(self.steps)
        self.lock = threading.Lock()

    @classmethod
    def from_env(cls, **kw):
        return cls(voice=os.environ.get("OMNIVOICE_VOICE", DEFAULT_VOICE),
                   steps=int(os.environ.get("OMNIVOICE_STEPS", DEFAULT_STEPS)),
                   device=os.environ.get("OMNIVOICE_DEVICE", "cuda:0"),
                   model_path=os.environ.get("OMNIVOICE_MODEL") or None, **kw)

    def say_batch(self, texts, languages=None):
        """Float waveforms at sample_rate, one per text, from one generate() call."""
        texts = list(texts)
        langs = [lang or "ca" for lang in (languages or [None] * len(texts))]
        speak = [i for i, t in enumerate(texts) if any(c.isalnum() for c in t)]  # "…" alone: silence, not noise
        out = [np.zeros(0, dtype=np.float32) for _ in texts]
        if not speak:
            return out
        ts, ls = [texts[i] for i in speak], [langs[i] for i in speak]
        with self.lock:
            _seed(self.seed)
            audio = self.model.generate(text=ts if len(ts) > 1 else ts[0], voice_clone_prompt=self.prompt,
                                        language=ls if len(set(ls)) > 1 else ls[0], **self._gen)
        for i, a in zip(speak, audio):
            out[i] = np.asarray(a.float().cpu().numpy() if hasattr(a, "cpu") else a, dtype=np.float32).reshape(-1)
        return out

    def say_pcm16_batch(self, texts, languages=None):
        return [to_pcm16(w) for w in self.say_batch(texts, languages)]

    def say_pcm16(self, text, language=None):
        return self.say_pcm16_batch([text], [language])[0]
