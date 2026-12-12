#!/bin/sh
# Box side of the load study on Colab (docs/carga.md). The session must exist: colabx new -s <s> --gpu A100|L4|T4
#   sh eval/carga/colab.sh setup <s>                 send code, LoRA adapter, profiles, clips and the HF token;
#                                                    start eval/carga/colab_setup.sh in the background
#   sh eval/carga/colab.sh run <s> <servir args>     start eval/carga/servir.py in the background
#   sh eval/carga/colab.sh status <s>                setup/servir state and the last log lines
#   sh eval/carga/colab.sh fetch <s> <local dir>     results (metrics only, no weights)
# The token goes to ~/.cache/huggingface/token on the VM (gated base model) and colab_setup.sh deletes it.
set -eu
cmd=$1; S=$2; shift 2
IN=eval/results/carga/inputs
case $cmd in
setup)
  T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
  tar cf "$T/code.tar" --exclude=__pycache__ --exclude=eval/results gencat eval mn5 pyproject.toml
  (cd $IN && tar cf "$T/inputs.tar" fc-lora-v2-adapter profiles.jsonl.gz $(ls clips.npz 2>/dev/null))
  colabx upload -s "$S" "$T/code.tar" /content/code.tar
  # the Jupyter upload refuses ~300 MB in one request: 40 MB pieces, joined on the VM
  (cd "$T" && split -b 40M inputs.tar inputs.part.)
  for f in "$T"/inputs.part.*; do colabx upload -s "$S" "$f" "/content/$(basename "$f")"; done
  colabx upload -s "$S" "$HOME/.cache/huggingface/token" /content/hf-token
  colabx exec -s "$S" <<'EOF'
import os, shutil, subprocess
os.makedirs("/root/.cache/huggingface", exist_ok=True)
shutil.move("/content/hf-token", "/root/.cache/huggingface/token")
os.chmod("/root/.cache/huggingface/token", 0o600)
subprocess.run("cat /content/inputs.part.* > /content/inputs.tar && rm /content/inputs.part.*", shell=True, check=True)
subprocess.run(["tar", "xf", "/content/inputs.tar", "-C", "/content"], check=True)
if not os.path.exists("/content/adapter"):
    os.rename("/content/fc-lora-v2-adapter", "/content/adapter")
os.makedirs("/content/repo", exist_ok=True)
subprocess.run(["tar", "xf", "/content/code.tar", "-C", "/content/repo"], check=True)
subprocess.Popen(["bash", "/content/repo/eval/carga/colab_setup.sh"], stdout=open("/content/setup.log", "w"),
                 stderr=subprocess.STDOUT, start_new_session=True)
print("setup started")
EOF
  ;;
run)
  printf '%s\n' "$@" > /tmp/carga-args-$$
  colabx upload -s "$S" /tmp/carga-args-$$ /content/servir.args; rm -f /tmp/carga-args-$$
  colabx exec -s "$S" <<'EOF'
import subprocess, sys
args = [a for a in open("/content/servir.args").read().splitlines() if a]
subprocess.Popen([sys.executable, "-m", "eval.carga.servir"] + args, cwd="/content/repo",
                 stdout=open("/content/servir.log", "a"), stderr=subprocess.STDOUT, start_new_session=True)
print("servir started:", " ".join(args))
EOF
  ;;
status)
  colabx exec -s "$S" <<'EOF'
import glob, json, os, subprocess
for f in ("/content/setup.done", "/content/setup.failed"):
    if os.path.exists(f): print(os.path.basename(f), open(f).read().strip())
print("setup.log:", subprocess.run(["tail", "-4", "/content/setup.log"], capture_output=True, text=True).stdout)
for st in glob.glob("/content/carga-*/status.json"):
    s = json.load(open(st)); print(st, s.get("state"), s.get("error", ""), json.dumps(s.get("configs"))[:1500])
    d = os.path.dirname(st)
    for g in sorted(glob.glob(d + "/*.gen.log")):
        print(g, subprocess.run(["tail", "-3", g], capture_output=True, text=True).stdout)
print("servir.log:", subprocess.run(["tail", "-5", "/content/servir.log"], capture_output=True, text=True).stdout)
print(subprocess.run(["nvidia-smi", "--query-gpu=memory.used,utilization.gpu", "--format=csv,noheader"],
                     capture_output=True, text=True).stdout)
EOF
  ;;
fetch)
  D=$1; mkdir -p "$D"
  colabx exec -s "$S" <<'EOF'
import subprocess
subprocess.run("cd /content && tar czf carga-out.tgz carga-* setup.log servir.log", shell=True)
print("packed")
EOF
  colabx download -s "$S" /content/carga-out.tgz "$D/carga-out.tgz"
  tar xzf "$D/carga-out.tgz" -C "$D"
  ;;
esac
