#!/usr/bin/env python3
"""Stage-1 Cold-Start LoRA SFT Trainer for MiniCPM5-2B on Tesla V100 (FP16 + FP32 LoRA)."""

from __future__ import annotations

import argparse
import json
import os
import math
import random
import time
from pathlib import Path
from typing import Any

import torch
from peft import LoraConfig, get_peft_model
from transformers import AutoModelForCausalLM, AutoTokenizer


def _load_general(path: Path, count: int, rng: random.Random) -> list[dict[str, Any]]:
    pool = []
    sys_prompt = "你是 Locus，一个简洁专业、事实准确的中文办公助手。"
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            p = str(r.get("prompt") or "").strip()
            m = str(r.get("material") or "").strip()
            lbl = str(r.get("label") or "").strip()
            if len(p) < 6 or not (20 <= len(lbl) <= 1200):
                continue
            user_text = f"参考材料：\n{m[:3000]}\n\n问题：{p}" if m else p
            pool.append({
                "kind": "general",
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_text},
                    {"role": "assistant", "content": lbl},
                ],
            })
    rng.shuffle(pool)
    return pool[:count]


def _encode_examples(tok, rows: list[dict[str, Any]], max_len: int) -> tuple[list[dict[str, Any]], dict[str, int]]:
    encoded: list[dict[str, Any]] = []
    dropped_mismatch = 0
    dropped_too_long = 0
    truncated = 0
    for r in rows:
        msgs = list(r["messages"])
        last = dict(msgs[-1])
        last["content"] = str(last.get("content") or "").lstrip("\n")
        msgs[-1] = last
        p_ids = tok.apply_chat_template(msgs[:-1], tokenize=True, add_generation_prompt=True, enable_thinking=False)
        f_ids = tok.apply_chat_template(msgs, tokenize=True, add_generation_prompt=False)
        if len(f_ids) <= len(p_ids) or f_ids[:len(p_ids)] != p_ids:
            dropped_mismatch += 1
            continue
        if len(f_ids) > max_len:
            if max_len - len(p_ids) < 16:
                dropped_too_long += 1
                continue
            f_ids = f_ids[:max_len]
            truncated += 1
        labels = [-100] * len(p_ids) + f_ids[len(p_ids):]
        encoded.append({"input_ids": f_ids, "labels": labels, "kind": r.get("kind", "unknown")})
    stats = {
        "kept": len(encoded),
        "dropped_mismatch": dropped_mismatch,
        "dropped_too_long": dropped_too_long,
        "truncated": truncated,
        "avg_len": round(sum(len(x["input_ids"]) for x in encoded) / max(len(encoded), 1), 1),
    }
    return encoded, stats


@torch.no_grad()
def _eval_loss(model, val_items: list[dict[str, Any]], device: torch.device) -> float:
    model.eval()
    total_loss = 0.0
    total_tok = 0
    for item in val_items:
        ids = torch.tensor([item["input_ids"]], dtype=torch.long, device=device)
        lbl = torch.tensor([item["labels"]], dtype=torch.long, device=device)
        n_sup = int((lbl != -100).sum().item())
        if n_sup <= 0:
            continue
        with torch.amp.autocast("cuda", dtype=torch.float16):
            out = model(input_ids=ids, labels=lbl)
        total_loss += float(out.loss.item()) * n_sup
        total_tok += n_sup
    model.train()
    return round(total_loss / max(total_tok, 1), 4)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-model", default=os.environ.get("LOCUS_BASE_MODEL", "openbmb/MiniCPM5-2B"))
    ap.add_argument("--sft-jsonl", default=os.environ.get("LOCUS_SFT_JSONL", "outputs/stage1/sft_accepted.jsonl"))
    ap.add_argument("--general-jsonl", default=os.environ.get("LOCUS_GENERAL_JSONL", "data/train/sft_general.jsonl"))
    ap.add_argument("--general-count", type=int, default=180)
    ap.add_argument("--out-dir", default=os.environ.get("LOCUS_SFT_OUT", "outputs/sft-probe"))
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--lr", type=float, default=1.5e-4)
    ap.add_argument("--grad-accum", type=int, default=16)
    ap.add_argument("--max-len", type=int, default=7200)
    ap.add_argument("--lora-r", type=int, default=16)
    ap.add_argument("--lora-alpha", type=int, default=32)
    args = ap.parse_args()

    t0 = time.time()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(42)

    sft_rows = []
    for line in Path(args.sft_jsonl).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        assert r.get("split", "train") == "train", f"Holdout leakage detected: {r.get('task_id')}"
        sft_rows.append(r)

    gen_rows = _load_general(Path(args.general_jsonl), args.general_count, rng)
    combined = sft_rows + gen_rows
    rng.shuffle(combined)

    tok = AutoTokenizer.from_pretrained(args.base_model)
    encoded, enc_stats = _encode_examples(tok, combined, args.max_len)
    n_val = max(16, int(round(len(encoded) * 0.05)))
    val_items = encoded[:n_val]
    train_items = encoded[n_val:]
    print(f"[data] sft={len(sft_rows)} general={len(gen_rows)} enc_stats={enc_stats} train={len(train_items)} val={len(val_items)}", flush=True)

    model = AutoModelForCausalLM.from_pretrained(args.base_model, torch_dtype=torch.float16, device_map={"": 0})
    model.config.use_cache = False
    model.enable_input_require_grads()
    try:
        model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    except TypeError:
        model.gradient_checkpointing_enable()

    cfg = LoraConfig(
        r=args.lora_r,
        lora_alpha=args.lora_alpha,
        lora_dropout=0.05,
        bias="none",
        task_type="CAUSAL_LM",
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
    )
    model = get_peft_model(model, cfg)
    for p in model.parameters():
        if p.requires_grad:
            p.data = p.data.float()
    model.print_trainable_parameters()

    device = torch.device("cuda:0")
    optimizer = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=args.lr, weight_decay=0.01)
    scaler = torch.amp.GradScaler("cuda")

    steps_per_epoch = math.ceil(len(train_items) / args.grad_accum)
    total_opt_steps = max(1, steps_per_epoch * args.epochs)
    warmup_steps = max(1, int(total_opt_steps * 0.05))

    def get_lr_scale(step: int) -> float:
        if step < warmup_steps:
            return float(step + 1) / float(warmup_steps)
        prog = (step - warmup_steps) / max(1, total_opt_steps - warmup_steps)
        return 0.1 + 0.9 * 0.5 * (1.0 + math.cos(math.pi * min(1.0, prog)))

    init_val = _eval_loss(model, val_items, device)
    print(f"[eval epoch=0] val_loss={init_val:.4f}", flush=True)
    history = [{"epoch": 0, "val_loss": init_val}]

    opt_step = 0
    best_val = init_val
    adapter_dir = out_dir / "adapter"
    model.train()

    for ep in range(1, args.epochs + 1):
        rng.shuffle(train_items)
        ep_loss_sum = 0.0
        ep_count = 0
        acc_loss = 0.0
        acc_n = 0
        optimizer.zero_grad(set_to_none=True)

        for idx, item in enumerate(train_items, 1):
            ids = torch.tensor([item["input_ids"]], dtype=torch.long, device=device)
            lbl = torch.tensor([item["labels"]], dtype=torch.long, device=device)
            with torch.amp.autocast("cuda", dtype=torch.float16):
                out = model(input_ids=ids, labels=lbl)
                loss_val = out.loss
            if not torch.isfinite(loss_val):
                raise RuntimeError(f"Non-finite loss at epoch={ep} idx={idx}: {loss_val.item()}")
            scaled_loss = loss_val / args.grad_accum
            scaler.scale(scaled_loss).backward()

            lv = float(loss_val.item())
            ep_loss_sum += lv
            ep_count += 1
            acc_loss += lv
            acc_n += 1

            if idx % args.grad_accum == 0 or idx == len(train_items):
                if idx % args.grad_accum != 0:
                    # Rescale partial last window cleanly
                    fix = float(args.grad_accum) / float(acc_n)
                    for p in model.parameters():
                        if p.requires_grad and p.grad is not None:
                            p.grad.mul_(fix)
                scaler.unscale_(optimizer)
                gnorm = float(torch.nn.utils.clip_grad_norm_([p for p in model.parameters() if p.requires_grad], 1.0))
                scale = get_lr_scale(opt_step)
                cur_lr = args.lr * scale
                for pg in optimizer.param_groups:
                    pg["lr"] = cur_lr
                scaler.step(optimizer)
                scaler.update()
                optimizer.zero_grad(set_to_none=True)
                opt_step += 1
                if opt_step % 10 == 0 or opt_step == total_opt_steps:
                    print(f"[step {opt_step}/{total_opt_steps} ep={ep}] train_loss={acc_loss/max(acc_n,1):.4f} lr={cur_lr:.2e} gnorm={gnorm:.3f}", flush=True)
                acc_loss = 0.0
                acc_n = 0

        val_loss = _eval_loss(model, val_items, device)
        avg_ep_loss = round(ep_loss_sum / max(ep_count, 1), 4)
        print(f"[eval epoch={ep}] avg_train_loss={avg_ep_loss:.4f} val_loss={val_loss:.4f}", flush=True)
        history.append({"epoch": ep, "avg_train_loss": avg_ep_loss, "val_loss": val_loss})
        if val_loss <= best_val or ep == args.epochs:
            best_val = min(best_val, val_loss)
            model.save_pretrained(str(adapter_dir))

    metrics = {
        "base_model": args.base_model,
        "sft_count": len(sft_rows),
        "general_count": len(gen_rows),
        "enc_stats": enc_stats,
        "train_count": len(train_items),
        "val_count": len(val_items),
        "epochs": args.epochs,
        "lr": args.lr,
        "grad_accum": args.grad_accum,
        "max_len": args.max_len,
        "lora_r": args.lora_r,
        "best_val_loss": best_val,
        "history": history,
        "elapsed_sec": round(time.time() - t0, 1),
    }
    (out_dir / "train_metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[train done]", json.dumps({"best_val_loss": best_val, "elapsed_sec": metrics["elapsed_sec"]}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
