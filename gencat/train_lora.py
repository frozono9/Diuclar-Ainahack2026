"""LoRA SFT of Salamandra (runs on MN5 in the vLLM container: torch + transformers + peft).

Two data formats, both rendered with the model's own chat template (the one vLLM applies when serving):
  --format decision  (default) the engine's single-call JSON decision; loss on the assistant JSON.
  --format conv      multi-turn phone calls with tool calls ({"messages", "tools"} rows from
                     eval/bench/export_sft.py); loss on every assistant turn after the scripted greeting,
                     tool calls included, never on system, user or tool messages.

  python -m gencat.train_lora --model $WORK/models/salamandra-7b-instruct-2606 --out $WORK/out/ft-7b
  python -m gencat.train_lora --format conv --data data/build/sft-conv --model $WORK/models/salamandra-7b-fc-2607 --out $WORK/out/fc-lora
"""
import argparse
import json
import math
import pathlib
import random
import shutil
import time

import torch
import torch.nn.functional as F
from peft import LoraConfig, get_peft_model
from transformers import AutoModelForCausalLM, AutoTokenizer


def encode(tok, row, max_len):
    msgs = row["messages"]
    prompt = tok.apply_chat_template(msgs[:-1], tokenize=False, add_generation_prompt=True)
    p_ids = tok(prompt, add_special_tokens=False)["input_ids"]
    content = msgs[-1]["content"]
    # Tokenise prompt+target together so the target's first token is the one seen at inference
    # (separately, SentencePiece would add a spurious "▁" before "{").
    ids = tok(prompt + content + "<|im_end|>", add_special_tokens=False)["input_ids"]
    if ids[: len(p_ids)] != p_ids or len(ids) > max_len:
        return None
    dec_end = len(p_ids)
    if '"resposta":' in content:
        dec_prefix = content.split('"resposta":', 1)[0] + '"resposta":'
        d_ids = tok(prompt + dec_prefix, add_special_tokens=False)["input_ids"]
        if ids[: len(d_ids)] == d_ids:
            dec_end = len(d_ids)
    return ids, [-100] * len(p_ids) + ids[len(p_ids):], dec_end


def _render(tok, msgs, tools, **kw):
    # enable_thinking=False: the benchmark serves every model with thinking off, so train on that rendering
    return tok.apply_chat_template(msgs, tools=tools or None, tokenize=False, enable_thinking=False, **kw)


def _dict_args(msgs):
    """Some templates (Qwen3.5) iterate tool-call arguments as a mapping; vLLM passes them parsed."""
    out = []
    for m in msgs:
        if m.get("tool_calls"):
            m = {**m, "tool_calls": [{**c, "function": {**c["function"], "arguments": json.loads(c["function"]["arguments"] or "{}")
                                                         if isinstance(c["function"]["arguments"], str) else c["function"]["arguments"]}}
                                     for c in m["tool_calls"]]}
        out.append(m)
    return out


def encode_conv(tok, row, max_len):
    """Token ids and labels for a whole call: labels only on assistant turns (index > 1: the first assistant
    message is the scripted greeting). Returns None if too long or if the template is not prefix-stable."""
    msgs, tools = row["messages"], row.get("tools")
    try:
        full = _render(tok, msgs, tools)
    except TypeError:
        msgs = _dict_args(msgs)
        full = _render(tok, msgs, tools)
    ids = tok(full, add_special_tokens=False)["input_ids"]
    if len(ids) > max_len:
        return None
    labels = [-100] * len(ids)
    for i, m in enumerate(msgs):
        if m["role"] != "assistant" or i <= 1:
            continue
        pre = _render(tok, msgs[:i], tools, add_generation_prompt=True)
        upto = _render(tok, msgs[: i + 1], tools)
        if not (full.startswith(upto) and upto.startswith(pre)):
            return None
        a = len(tok(pre, add_special_tokens=False)["input_ids"])
        b = len(tok(upto, add_special_tokens=False)["input_ids"])
        if ids[:a] != tok(pre, add_special_tokens=False)["input_ids"]:
            return None
        labels[a:b] = ids[a:b]
    if all(x == -100 for x in labels):
        return None
    return ids, labels, 0


def batches(data, tokens_per_batch, rng):
    """Length-bucketed batches under a padded-token budget."""
    order = sorted(range(len(data)), key=lambda i: len(data[i][0]))
    out, cur, longest = [], [], 0
    for i in order:
        longest_new = max(longest, len(data[i][0]))
        if cur and longest_new * (len(cur) + 1) > tokens_per_batch:
            out.append(cur)
            cur, longest_new = [], len(data[i][0])
        cur.append(i)
        longest = longest_new
    if cur:
        out.append(cur)
    rng.shuffle(out)
    return out


def collate(data, idx, pad_id, device, dec_weight=1.0):
    n = max(len(data[i][0]) for i in idx)
    ids = torch.full((len(idx), n), pad_id, dtype=torch.long)
    labels = torch.full((len(idx), n), -100, dtype=torch.long)
    weights = torch.zeros((len(idx), n), dtype=torch.float32)
    mask = torch.zeros((len(idx), n), dtype=torch.long)
    for r, i in enumerate(idx):
        x, y, dec_end = data[i]
        ids[r, : len(x)] = torch.tensor(x)
        labels[r, : len(y)] = torch.tensor(y)
        mask[r, : len(x)] = 1
        for pos, lab in enumerate(y):
            if lab != -100:
                weights[r, pos] = dec_weight if pos < dec_end else 1.0
    return ids.to(device), labels.to(device), mask.to(device), weights.to(device)


def weighted_loss(logits, labels, weights):
    shift_logits = logits[:, :-1, :].contiguous()
    shift_labels = labels[:, 1:].contiguous()
    shift_weights = weights[:, 1:].contiguous()
    per_tok = F.cross_entropy(shift_logits.view(-1, shift_logits.size(-1)),
                              shift_labels.view(-1), ignore_index=-100, reduction="none")
    w = shift_weights.view(-1)
    return (per_tok * w).sum() / w.sum().clamp_min(1.0)


@torch.no_grad()
def evaluate(model, data, pad_id, device, tokens_per_batch):
    model.eval()
    total, count, dec_total, dec_count = 0.0, 0, 0.0, 0
    for idx in batches(data, tokens_per_batch, random.Random(0)):
        ids, labels, mask, weights = collate(data, idx, pad_id, device, dec_weight=2.0)
        logits = model(input_ids=ids, attention_mask=mask).logits
        shift_logits = logits[:, :-1, :].contiguous()
        shift_labels = labels[:, 1:].contiguous()
        shift_w = weights[:, 1:].contiguous()
        per_tok = F.cross_entropy(shift_logits.view(-1, shift_logits.size(-1)),
                                  shift_labels.view(-1), ignore_index=-100, reduction="none")
        valid = shift_labels.view(-1) != -100
        dec_mask = shift_w.view(-1) > 1.5
        total += per_tok[valid].sum().item()
        count += valid.sum().item()
        dec_total += per_tok[dec_mask].sum().item()
        dec_count += dec_mask.sum().item()
    model.train()
    return total / max(1, count), dec_total / max(1, dec_count)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--data", default="data/build/sft")
    ap.add_argument("--format", choices=["decision", "conv"], default="decision")
    ap.add_argument("--out", required=True)
    ap.add_argument("--epochs", type=float, default=2)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--rank", type=int, default=32)
    ap.add_argument("--full", action="store_true", help="full-parameter SFT instead of LoRA")
    ap.add_argument("--decision-weight", type=float, default=1.0, help="loss weight on JSON decision tokens before resposta")
    ap.add_argument("--weight-decay", type=float, default=0.0)
    ap.add_argument("--tokens-per-batch", type=int, default=6144)
    ap.add_argument("--accum", type=int, default=5)
    ap.add_argument("--max-len", type=int, default=3072)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--max-minutes", type=float, default=0, help="stop early and save before the Slurm limit")
    args = ap.parse_args()
    torch.manual_seed(0)
    rng = random.Random(0)
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    device = "cuda"

    tok = AutoTokenizer.from_pretrained(args.model)
    pad_id = tok.pad_token_id if tok.pad_token_id is not None else tok.eos_token_id
    rows = {s: [json.loads(l) for l in open(f"{args.data}/{s}.jsonl")] for s in ("train", "dev")}
    if args.limit:
        rows = {s: r[: args.limit] for s, r in rows.items()}
    enc = encode_conv if args.format == "conv" else encode
    data = {s: [e for e in (enc(tok, r, args.max_len) for r in rs) if e] for s, rs in rows.items()}
    print({s: f"{len(data[s])}/{len(rs)} kept" for s, rs in rows.items()}, flush=True)
    print({s: len(d) for s, d in data.items()}, "examples; mean len",
          sum(len(x) for x, _, _ in data["train"]) / len(data["train"]), flush=True)

    model = AutoModelForCausalLM.from_pretrained(args.model, dtype=torch.bfloat16, attn_implementation="sdpa").to(device)
    model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    if args.full:
        n_params = sum(p.numel() for p in model.parameters())
        print(f"full SFT: {n_params:,} trainable params (100%)", flush=True)
    else:
        model.enable_input_require_grads()
        model = get_peft_model(model, LoraConfig(
            r=args.rank, lora_alpha=2 * args.rank, lora_dropout=0.05, task_type="CAUSAL_LM",
            target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]))
        model.print_trainable_parameters()
    opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=args.lr,
                            weight_decay=args.weight_decay, fused=True)

    per_epoch = len(batches(data["train"], args.tokens_per_batch, rng))
    total_steps = math.ceil(per_epoch * args.epochs / args.accum)
    warmup = max(1, int(0.05 * total_steps))
    sched = torch.optim.lr_scheduler.LambdaLR(opt, lambda s: min(1, (s + 1) / warmup) * 0.5 * (
        1 + math.cos(math.pi * min(1.0, s / total_steps))))
    dl0, decl0 = evaluate(model, data["dev"], pad_id, device, args.tokens_per_batch)
    print(f"dev loss before: {dl0:.4f} (decision: {decl0:.4f})", flush=True)

    step, micro, t0, log_loss = 0, 0, time.time(), []
    best_score = float("inf")
    model.train()
    epoch = 0
    while step < total_steps:
        for idx in batches(data["train"], args.tokens_per_batch, rng):
            ids, labels, mask, weights = collate(data["train"], idx, pad_id, device, dec_weight=args.decision_weight)
            logits = model(input_ids=ids, attention_mask=mask).logits
            loss = weighted_loss(logits, labels, weights) / args.accum
            loss.backward()
            log_loss.append(loss.item() * args.accum)
            micro += 1
            if micro % args.accum:
                continue
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            sched.step()
            opt.zero_grad(set_to_none=True)
            step += 1
            if step % 20 == 0:
                print(f"step {step}/{total_steps} loss {sum(log_loss) / len(log_loss):.4f} "
                      f"lr {sched.get_last_lr()[0]:.2e} {time.time() - t0:.0f}s", flush=True)
                log_loss = []
            if args.max_minutes and time.time() - t0 > args.max_minutes * 60:
                print(f"time budget reached at step {step}/{total_steps}", flush=True)
                total_steps = step
            if step >= total_steps:
                break
        epoch += 1
        dl, decl = evaluate(model, data["dev"], pad_id, device, args.tokens_per_batch)
        score = decl * 0.7 + dl * 0.3
        print(f"epoch {epoch} dev loss {dl:.4f} (decision: {decl:.4f}, score: {score:.4f})", flush=True)
        if score < best_score:
            best_score = score
            if args.full:
                model.save_pretrained(out / "merged", safe_serialization=True)
                tok.save_pretrained(out / "merged")
                src_tm = pathlib.Path(args.model) / "tokenizer.model"
                if src_tm.exists() and not (out / "merged" / "tokenizer.model").exists():
                    shutil.copy2(src_tm, out / "merged" / "tokenizer.model")
                print(f"  -> saved new best checkpoint to {out / 'merged'}", flush=True)
            else:
                model.save_pretrained(out / "adapter")
                print(f"  -> saved new best adapter to {out / 'adapter'}", flush=True)

    if not args.full:
        # merge the best adapter (saved above), not the weights of the last epoch
        from peft import PeftModel
        del model
        torch.cuda.empty_cache()
        base = AutoModelForCausalLM.from_pretrained(args.model, dtype=torch.bfloat16)
        merged = PeftModel.from_pretrained(base, out / "adapter").merge_and_unload()
        merged.save_pretrained(out / "merged", safe_serialization=True)
        tok.save_pretrained(out / "merged")
        src_tm = pathlib.Path(args.model) / "tokenizer.model"
        if src_tm.exists():
            shutil.copy2(src_tm, out / "merged" / "tokenizer.model")
    print(f"done in {time.time() - t0:.0f}s (best score {best_score:.4f})")


if __name__ == "__main__":
    main()
