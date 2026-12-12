#!/usr/bin/env bash
# TTS comparison on the Colab VM. Each candidate in its own process (and its own venv where its stack needs it), with
# a time cap; a failure is logged and the next one runs. Inputs in $B/in, the repo modules in $B/repo, outputs in
# $B/out/<candidate>/ and $B/logs. Nothing is published from here.
#   bash correr.sh "setup matxa piper omni_f omni_m asr vermut asr_vermut"
set -u
B=${TTS_B:-/content/tts}; V=$B/vm; S="${1:-setup matxa piper omni_f omni_m asr vermut asr_vermut}"
mkdir -p $B/out $B/logs
export B V TTS_B=$B PYTHONPATH=$V HF_HUB_DISABLE_IMPLICIT_TOKEN=1
F_REF=$B/in/ref/caf_09901_02143620428.wav; F_TXT="Al mar Mort resulta molt fàcil fer-hi el mort"
M_REF=$B/in/ref/cam_08967_01421517524.wav; M_TXT="Encara recordo la cançoneta de l'anunci de Freixenet de quan érem petits."
paso() {  # $1 step, $2 cap in s, rest = command
  local s=$1 t=$2; shift 2
  date -u +"%FT%TZ start $s" >> $B/logs/steps.tsv
  timeout "$t" bash -c "$*" > $B/logs/$s.log 2>&1; local rc=$?
  date -u +"%FT%TZ end $s rc=$rc" >> $B/logs/steps.tsv
}
venv() { [ -x "$B/v_$1/bin/python" ] || uv venv -q --system-site-packages "$B/v_$1" >&2; echo "$B/v_$1/bin/python"; }
cu12() {  # run with the CUDA 12 libraries of the cu12 venv first on the loader path
  local sp; sp=$(ls -d $B/v_cu12/lib/python3*/site-packages)
  LD_LIBRARY_PATH=$(ls -d $sp/nvidia/*/lib | tr '\n' ':')${LD_LIBRARY_PATH:-} "$@"
}
export -f venv cu12
for s in $S; do case $s in
setup)
  # Colab's torch is cu13; CTranslate2 (faster-whisper) and onnxruntime-gpu want the CUDA 12 libraries: a venv with them
  paso setup 900 "nvidia-smi; pip install -q uv && uv pip install -q --system pynvml soundfile 'huggingface_hub[cli]' num2words && PY=\$(venv cu12) && uv pip install -q -p \$PY faster-whisper nvidia-cublas-cu12 'nvidia-cudnn-cu12>=9,<10' nvidia-cuda-runtime-cu12 nvidia-cufft-cu12 nvidia-curand-cu12 && (uv pip uninstall -q -p \$PY onnxruntime || true) && uv pip install -q -p \$PY --reinstall onnxruntime-gpu && cu12 \$PY -c 'import onnxruntime as o; print(o.__version__, o.get_available_providers())'" ;;
matxa)
  paso matxa 900 "cd $V && cu12 $B/v_cu12/bin/python synth_matxa.py" ;;
matxa_cuda)
  paso matxa_cuda 900 "cd $V && cu12 $B/v_cu12/bin/python synth_matxa_cuda.py" ;;
piper)
  paso piper 900 "PY=\$(venv piper); uv pip install -q -p \$PY piper-tts && cd $V && \$PY synth_piper.py" ;;
omni_f)
  paso omni_f 1800 "PY=\$(venv omni); uv pip install -q -p \$PY omnivoice && cd $V && \$PY synth_omnivoice.py omnivoice_f $F_REF \"$F_TXT\"" ;;
omni_m)
  paso omni_m 1800 "PY=\$(venv omni); cd $V && \$PY synth_omnivoice.py omnivoice_m $M_REF \"$M_TXT\"" ;;
omni_f16)
  paso omni_f16 1800 "PY=\$(venv omni); cd $V && \$PY synth_omnivoice.py omnivoice_f16 $F_REF \"$F_TXT\" 16" ;;
asr)
  paso asr 2400 "cd $V && cu12 $B/v_cu12/bin/python asr.py" ;;
vermut)
  paso vermut 2700 "set -e; cd $B; PY=\$(venv vermut);
    uv pip install -q -p \$PY torch==2.14.1 torchaudio==2.11.0 --index-url https://download.pytorch.org/whl/cu130;
    \$PY -c \"import torch,torchaudio;print('torch=='+torch.__version__.split('+')[0]);print('torchaudio=='+torchaudio.__version__.split('+')[0])\" > $B/fija.txt;
    [ -d vermut-tts ] || hf download fabriciocarraro/vermut-tts --revision 3e039bec5cee8e88d850ec0dd6e8b6626ad9e5df --local-dir vermut-tts > /dev/null;
    cd vermut-tts; [ -d CosyVoice ] || git clone -q --recursive https://github.com/FunAudioLLM/CosyVoice;
    (cd CosyVoice && git checkout -q 074ca6dc9e80a2f424f1f74b48bdd7d3fea531cc && git submodule update -q --init --recursive);
    grep -v -E '^(torch|torchaudio)([=<> ]|$)' requirements.txt > req.txt; uv pip install -q -p \$PY -r req.txt onnx pynvml -c $B/fija.txt;
    PYTHONPATH=$V:\$PWD:\$PWD/CosyVoice:\$PWD/CosyVoice/third_party/Matcha-TTS \$PY $V/synth_vermut.py" ;;
higgs)
  paso higgs 2700 "set -e; cd $B; [ -x v_higgs/bin/python ] || uv venv -q -p 3.12 v_higgs; PY=$B/v_higgs/bin/python;
    [ -d sglang-omni ] || git clone -q https://github.com/sgl-project/sglang-omni.git; cd sglang-omni;
    export SGLO_COMMIT=\$(git rev-parse --short HEAD); uv pip install -q -p \$PY -e . pynvml soundfile requests ninja; export PATH=$B/v_higgs/bin:/usr/local/cuda/bin:\$PATH;
    hf download bosonai/higgs-tts-3-4b --revision 239f63fb7b02b1aa085f98d9efae5e35cc5523e8 > /dev/null;
    export VRAM_BASE_MB=\$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | head -1);
    ($B/v_higgs/bin/sgl-omni serve --model-path bosonai/higgs-tts-3-4b --port 18000 > $B/logs/higgs_server.log 2>&1 &);
    for i in \$(seq 1 360); do curl -sf -o /dev/null -X POST localhost:18000/v1/audio/speech -H 'Content-Type: application/json' -d '{\"input\": \"Hola.\"}' && break; sleep 5; done;
    \$PY $V/synth_higgs.py; pkill -f 'sgl-omni serve' || true" ;;
higgs_client)  # the server from the higgs step is still starting (CUDA graph capture took > 15 min on the L4)
  paso higgs_client 2400 "PY=$B/v_higgs/bin/python; export VRAM_BASE_MB=0;
    for i in \$(seq 1 360); do curl -sf -o /dev/null -X POST localhost:18000/v1/audio/speech -H 'Content-Type: application/json' -d '{\"input\": \"Hola.\"}' && break; sleep 5; done;
    cd $V && \$PY synth_higgs.py; pkill -f 'sgl-omni serve' || true" ;;
asr_higgs)
  paso asr_higgs 1200 "cd $V && cu12 $B/v_cu12/bin/python asr.py higgs" ;;
asr_vermut)
  paso asr_vermut 1200 "cd $V && cu12 $B/v_cu12/bin/python asr.py vermut" ;;
esac; done
cd $B && tar cf salida.tar out logs && echo done > $B/DONE_$(echo $S | tr ' ' _)
