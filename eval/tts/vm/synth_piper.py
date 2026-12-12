"""Piper ca_ES-ona-high (Rviure, CC BY-SA 3.0), on the CPU: the fallback with a permissive licence."""
import os

import numpy as np
from huggingface_hub import hf_hub_download

from comun import Run

REPO, REV = "Rviure/ca_ES-ona-high", "6283b705116233403abf9860ff46e19feaabf616"
onnx = hf_hub_download(REPO, "ca_ES-ona-high.onnx", revision=REV)
cfg = hf_hub_download(REPO, "ca_ES-ona-high.onnx.json", revision=REV)
os.environ["CUDA_VISIBLE_DEVICES"] = ""
from piper import PiperVoice  # noqa: E402

v = PiperVoice.load(onnx, config_path=cfg, use_cuda=False)


def say(text):
    chunks = list(v.synthesize(text))
    wav = np.concatenate([c.audio_float_array for c in chunks]) if chunks else np.zeros(0, np.float32)
    return wav, v.config.sample_rate


Run("piper", say, repo=REPO, revision=REV, voz="ona", dispositivo="cpu", licencia="CC BY-SA 3.0").go().write()
