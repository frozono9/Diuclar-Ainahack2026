"""vermut-tts (CC BY-NC-SA 4.0) with its own wrapper, default voice, tempo normal, seed 0. Run from the model folder."""
import os
import sys

sys.path.insert(0, os.getcwd())
from comun import Run, Vram, cuda_sync  # noqa: E402

vram = Vram()
from synthesize import Vermut  # noqa: E402

tts = Vermut(".")
Run("vermut", lambda t: tts.say(t, seed=0), sync=cuda_sync(), repo="fabriciocarraro/vermut-tts",
    revision="3e039bec5cee8e88d850ec0dd6e8b6626ad9e5df", voz="voices/default.wav", tempo="normal", semilla=0,
    licencia="CC BY-NC-SA 4.0").go(vram).write()
