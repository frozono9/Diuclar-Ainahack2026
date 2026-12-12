"""Matxa on CUDA with onnxruntime's cuDNN algorithm search set to DEFAULT (timing only).

With the default EXHAUSTIVE search every new input length is tuned again, so each sentence costs ~1 s on CUDA.
"""
import sys

import onnxruntime as ort

from comun import B, Run, Vram

sys.path.insert(0, str(B / "repo"))
from gencat.voz.matxa import SAMPLE_RATE, MatxaVoice  # noqa: E402

if hasattr(ort, "preload_dlls"):
    ort.preload_dlls()
for search in ("DEFAULT", "HEURISTIC"):
    vram = Vram()
    v = MatxaVoice(use_cuda=False)
    v.sess = ort.InferenceSession(v.sess._model_path, providers=[
        ("CUDAExecutionProvider", {"cudnn_conv_algo_search": search}), "CPUExecutionProvider"])
    print(search, v.sess.get_providers(), flush=True)
    Run("matxa", lambda t: (v.say(t), SAMPLE_RATE), dispositivo=f"cuda, cudnn_conv_algo_search={search}").go(
        vram, save=False).write(f"_cuda_{search.lower()}")
