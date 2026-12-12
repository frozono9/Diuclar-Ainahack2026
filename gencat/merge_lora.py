"""Merge a saved LoRA adapter into its base model so vLLM can serve it as a plain checkpoint (MN5, vLLM container).

  python -m gencat.merge_lora --model $WORK/models/salamandra-7b-fc-2607 --adapter OUT/fc-lora/adapter --out OUT/fc-lora/merged
"""
import argparse
import pathlib
import shutil

import torch
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--adapter", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    base = AutoModelForCausalLM.from_pretrained(args.model, dtype=torch.bfloat16)
    merged = PeftModel.from_pretrained(base, args.adapter).merge_and_unload()
    merged.save_pretrained(out, safe_serialization=True)
    AutoTokenizer.from_pretrained(args.model).save_pretrained(out)
    for name in ("tokenizer.model", "chat_template.jinja", "generation_config.json"):
        src = pathlib.Path(args.model) / name
        if src.exists() and not (out / name).exists():
            shutil.copy2(src, out / name)
    print(f"merged into {out}")


if __name__ == "__main__":
    main()
