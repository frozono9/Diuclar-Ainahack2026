#!/bin/bash
# Colab VM setup for the load study (docs/carga.md): packages, public weights, and the LoRA v2 merge.
# Expects in /content: code.tar (git archive of the repo), adapter/ (LoRA v2 from MN5), and the Hugging Face token
# for the gated base model already in ~/.cache/huggingface/token (deleted at the end). Nothing is uploaded anywhere.
# The transformers Whisper (layer C on MN5) is not downloaded: 1–3.6 s per turn on an A100 (docs/carga.md).
# Writes /content/setup.done, or /content/setup.failed with the failing line in setup.log.
set -euo pipefail
trap 'echo "FAILED at line $LINENO" > /content/setup.failed' ERR
cd /content
t0=$(date +%s)
mkdir -p repo models && tar xf code.tar -C repo
pip install -q uv
uv pip install --system -q vllm peft onnxruntime mcp num2words fastapi uvicorn httpx scipy faster-whisper \
  nvidia-cublas-cu12 'nvidia-cudnn-cu12==9.*'
pip uninstall -y -q torchao  # Colab's torchao 0.10 breaks peft's import (transformers wants > 0.16)
# faster-whisper (CTranslate2) needs CUDA 12 libraries next to vLLM's CUDA 13 torch: servir.py --asr-ld-library-path
python -c 'import glob, os; print(":".join(sorted({os.path.dirname(p) for p in glob.glob("/usr/local/lib/python3*/dist-packages/nvidia/*/lib/libcublas.so.12") + glob.glob("/usr/local/lib/python3*/dist-packages/nvidia/cudnn/lib/libcudnn.so.9")})))' > /content/fw_libs.txt
python -c 'import vllm, torch, transformers, onnxruntime as o; print("vllm", vllm.__version__, "torch", torch.__version__, "cuda", torch.version.cuda, "transformers", transformers.__version__, "ort", o.__version__, o.get_available_providers())'
echo "packages $(( $(date +%s) - t0 )) s"
python - <<'EOF'
from huggingface_hub import hf_hub_download, snapshot_download
snapshot_download("BSC-LT/salamandra-7b-fc-2607", local_dir="/content/models/base",
                  allow_patterns=["*.safetensors", "*.json", "*.jinja", "tokenizer*"])
snapshot_download("BSC-LT/faster-whisper-large-v3-ca-punctuated-3370h", local_dir="/content/models/faster-whisper")
print(hf_hub_download("BSC-LT/matxa-tts-v2-ca-multiaccent-graphemes",
                      "matxa_v2_multiaccent_graphemes_20_steps_wavenext.onnx", local_dir="/content/models/matxa"))
EOF
rm -f ~/.cache/huggingface/token
echo "weights $(( $(date +%s) - t0 )) s"
cd repo && python -m gencat.merge_lora --model /content/models/base --adapter /content/adapter --out /content/merged
rm -rf /content/models/base
echo "merged $(( $(date +%s) - t0 )) s"
nvidia-smi --query-gpu=name,memory.total,compute_cap --format=csv
nproc; free -g | head -2
touch /content/setup.done
