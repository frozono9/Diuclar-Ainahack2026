"""Matxa v2 multiaccent, voice elia: the voice Digui uses today (gencat.voz.matxa, the pipeline's own class).

Audio from the CUDA session; the same sentences again on the VM CPU (4 threads) for the timing the pipeline has today.
"""
import sys

from comun import B, Run, Vram

sys.path.insert(0, str(B / "repo"))
from gencat.voz.matxa import ONNX, REPO, SAMPLE_RATE, MatxaVoice  # noqa: E402

import onnxruntime  # noqa: E402

if hasattr(onnxruntime, "preload_dlls"):  # the CUDA and cuDNN libraries that ship with torch's wheels
    onnxruntime.preload_dlls()
vram = Vram()
gpu = MatxaVoice(use_cuda=True)
print("providers:", gpu.sess.get_providers(), flush=True)
meta = {"repo": REPO, "fichero": ONNX, "voz": "elia", "licencia": "custom-ro-nc-openrail-m (NC)"}
Run("matxa", lambda t: (gpu.say(t), SAMPLE_RATE), providers=gpu.sess.get_providers(), **meta).go(vram).write()
cpu = MatxaVoice(use_cuda=False, threads=4)
Run("matxa", lambda t: (cpu.say(t), SAMPLE_RATE), dispositivo="cpu 4 hilos", **meta).go(save=False).write("_cpu")
