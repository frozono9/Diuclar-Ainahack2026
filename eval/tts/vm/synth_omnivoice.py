"""OmniVoice (k2-fsa, weights CC BY-NC), fp16, cloning an OpenSLR 69 speaker (CC BY-SA 4.0) from 1 clip.

  python synth_omnivoice.py <name> <ref wav> <ref text> [num_step]
"""
import inspect
import sys

import torch

from comun import Run, Vram, cuda_sync

name, ref, ref_text = sys.argv[1:4]
steps = int(sys.argv[4]) if len(sys.argv) > 4 else None
REPO, REV = "k2-fsa/OmniVoice", "3fc979d1cd72492cd679c5ac2611e0d7ac047ba1"
vram = Vram()
from omnivoice import OmniVoice  # noqa: E402

m = OmniVoice.from_pretrained(REPO, revision=REV, device_map="cuda:0", dtype=torch.float16)
sig = str(inspect.signature(m.generate))
print("generate", sig, flush=True)
sr = int(getattr(m, "sampling_rate", 24000) or 24000)
kw = {}
if steps:  # default 32; the paper's RTF 0.032 is with 16
    from omnivoice.models.omnivoice import OmniVoiceGenerationConfig
    kw = {"generation_config": OmniVoiceGenerationConfig(num_step=steps)}
prompt = None
if hasattr(m, "create_voice_clone_prompt"):  # encode the reference once, as a fixed product voice would
    prompt = m.create_voice_clone_prompt(ref_audio=ref, ref_text=ref_text)


def say(text):
    torch.manual_seed(0)
    if prompt is not None:
        a = m.generate(text=text, voice_clone_prompt=prompt, language="ca", **kw)
    else:
        a = m.generate(text=text, ref_audio=ref, ref_text=ref_text, language="ca", **kw)
    a = a[0]
    return (a.float().cpu().numpy() if hasattr(a, "cpu") else a), sr


Run(name, say, sync=cuda_sync(), repo=REPO, revision=REV, ref=ref, ref_text=ref_text, num_step=steps,
    prompt_cacheado=prompt is not None, generate_sig=sig, licencia="CC BY-NC (pesos)").go(vram).write()
print("torch max allocated MB", round(torch.cuda.max_memory_allocated() / 2**20), flush=True)
