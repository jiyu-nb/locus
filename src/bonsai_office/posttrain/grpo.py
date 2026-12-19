#!/usr/bin/env python3
"""On-policy GRPO RLVR trainer for MiniCPM5-2B on Tesla V100 (FP16 + FP32 LoRA)."""

from __future__ import annotations

import argparse
import collections
import json
import math
import os
import time
from pathlib import Path
from typing import Any

import torch
import torch.nn.functional as F
from peft import LoraConfig, PeftModel, get_peft_model
from transformers import AutoModelForCausalLM, AutoTokenizer

from bonsai_office.posttrain.env import LocusEnv


def _enable_gc(model) -> None:
    model.config.use_cache = False
    model.enable_input_require_grads()
    try:
        model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    except TypeError:
        model.gradient_checkpointing_enable()


def _seq_token_logprobs(model, full_ids: torch.Tensor, prompt_len: int) -> torch.Tensor:
    logits = model(input_ids=full_ids).logits
    shift_logits = logits[:, prompt_len - 1 : -1, :].float()
    targets = full_ids[:, prompt_len:]
    lp = F.log_softmax(shift_logits, dim=-1).gather(-1, targets.unsqueeze(-1)).squeeze(-1)
    return lp


def _write_summary(out_dir: Path, history: list[dict[str, Any]], t0: float) -> None:
    if not history:
        return
    n = len(history)
    active = [h for h in history if not h.get("skipped_tied")]
    all_pass_total = sum(h.get("n_all_pass", 0) for h in history)
    tot_samples = sum(h.get("group_size", 0) for h in history)
    avg_rew = sum(h["mean_reward"] for h in history) / n
    first_half = history[: max(1, n // 2)]
    second_half = history[n // 2 :] or first_half
    r1 = sum(h["mean_reward"] for h in first_half) / len(first_half)
    r2 = sum(h["mean_reward"] for h in second_half) / len(second_half)
    by_kind: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for h in history:
        by_kind[h["kind"]].append(h)

    opt_cnt = sum(1 for h in history if h.get("opt_update"))
    lines = [
        f"# Locus Stage-2 GRPO Summary ({time.strftime('%Y-%m-%d %H:%M:%S')})",
        f"- Steps completed: **{n}** (policy-active={len(active)}, opt-updates={opt_cnt}, tied-skipped={n - len(active)}) | Elapsed: {round((time.time() - t0)/60, 1)} min",
        f"- Mean Reward: **{avg_rew:.3f}** (1st half `{r1:.3f}` -> 2nd half `{r2:.3f}`)",
        f"- Rollout All-Gates Pass Rate: **{all_pass_total}/{tot_samples} ({all_pass_total / max(tot_samples, 1):.1%})**",
        "", "## By Kind",
    ]
    for k, items in sorted(by_kind.items()):
        mr = sum(x["mean_reward"] for x in items) / len(items)
        ap = sum(x.get("n_all_pass", 0) for x in items)
        ts = sum(x.get("group_size", 0) for x in items)
        lines.append(f"- `{k}`: steps={len(items)}, mean_reward={mr:.3f}, all_gates={ap}/{ts} ({ap/max(ts,1):.1%})")
    (out_dir / "grpo_summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-model", default=os.environ.get("LOCUS_BASE_MODEL", "openbmb/MiniCPM5-2B"))
    ap.add_argument("--init-lora", default="")
    ap.add_argument("--out-dir", default=os.environ.get("LOCUS_OUT_DIR", "outputs/grpo-run"))
    ap.add_argument("--steps", type=int, default=60)
    ap.add_argument("--group-size", type=int, default=4)
    ap.add_argument("--lr", type=float, default=2e-5)
    ap.add_argument("--kl-beta", type=float, default=0.04)
    ap.add_argument("--clip-eps", type=float, default=0.2)
    ap.add_argument("--grad-accum", type=int, default=4)
    ap.add_argument("--max-prompt-tokens", type=int, default=2800)
    ap.add_argument("--max-new-tokens", type=int, default=768)
    ap.add_argument("--temperature", type=float, default=0.75)
    ap.add_argument("--lora-r", type=int, default=16)
    ap.add_argument("--lora-alpha", type=int, default=32)
    ap.add_argument("--save-every", type=int, default=20)
    ap.add_argument("--no-router", action="store_true")
    ap.add_argument("--min-lr", type=float, default=5e-6)
    ap.add_argument("--save-checkpoints", action="store_true")
    ap.add_argument("--include-quality", action="store_true")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--artifact-target", type=int, default=80)
    ap.add_argument("--pptx-focus", action="store_true")
    args = ap.parse_args()

    t0 = time.time()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    adapter_dir = out_dir / "adapter"

    env = LocusEnv()
    tasks = env.build_train_tasks(seed=args.seed, include_router=not args.no_router, artifact_target=args.artifact_target, include_quality=args.include_quality, pptx_focus=args.pptx_focus)
    print(f"[env] built {len(tasks)} non-holdout tasks (no_router={args.no_router}); running {args.steps} GRPO steps (G={args.group_size})", flush=True)

    tok = AutoTokenizer.from_pretrained(args.base_model)
    model = AutoModelForCausalLM.from_pretrained(args.base_model, torch_dtype=torch.float16, device_map={"": 0})
    if args.init_lora:
        model = PeftModel.from_pretrained(model, args.init_lora, is_trainable=True)
    else:
        cfg = LoraConfig(
            r=args.lora_r,
            lora_alpha=args.lora_alpha,
            lora_dropout=0.0,
            bias="none",
            task_type="CAUSAL_LM",
            target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        )
        model = get_peft_model(model, cfg)
    for p in model.parameters():
        if p.requires_grad:
            p.data = p.data.float()
    model.print_trainable_parameters()

    eos_ids = model.config.eos_token_id if isinstance(model.config.eos_token_id, list) else [1, 130073]
    eos_set = set(eos_ids)
    device = torch.device("cuda:0")
    trainable_params = [p for p in model.parameters() if p.requires_grad]
    optimizer = torch.optim.AdamW(trainable_params, lr=args.lr, weight_decay=0.01)
    scaler = torch.amp.GradScaler("cuda")
    optimizer.zero_grad(set_to_none=True)

    history: list[dict[str, Any]] = []
    solved_ids: set[str] = set()
    active_in_win = 0
    opt_updates = 0
    task_ptr = 0
    G = args.group_size
    expected_updates = max(10, args.steps // max(args.grad_accum, 1))

    for step in range(1, args.steps + 1):
        picked = None
        for _ in range(len(tasks)):
            cand = tasks[task_ptr % len(tasks)]
            task_ptr += 1
            if cand["task_id"] not in solved_ids:
                picked = cand
                break
        if picked is None:
            solved_ids.clear()
            picked = tasks[task_ptr % len(tasks)]
            task_ptr += 1
        task = picked
        msgs = env.build_prompt(task)
        prompt_text = tok.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True, enable_thinking=False)
        enc = tok(prompt_text, return_tensors="pt", truncation=True, max_length=args.max_prompt_tokens)
        prompt_ids = enc["input_ids"].to(device)
        prompt_len = int(prompt_ids.shape[1])

        # 1) Batched Rollout
        model.eval()
        model.gradient_checkpointing_disable()
        model.config.use_cache = True
        with torch.no_grad():
            seqs = model.generate(
                input_ids=prompt_ids.repeat(G, 1),
                attention_mask=enc["attention_mask"].to(device).repeat(G, 1),
                max_new_tokens=args.max_new_tokens,
                do_sample=True,
                temperature=args.temperature,
                top_p=0.95,
                eos_token_id=eos_ids,
                pad_token_id=1,
            )

        full_seqs: list[torch.Tensor] = []
        rewards: list[float] = []
        infos: list[dict[str, Any]] = []
        for i in range(G):
            gen_list = seqs[i, prompt_len:].tolist()
            end_pos = len(gen_list)
            for idx, tid in enumerate(gen_list):
                if tid in eos_set:
                    end_pos = idx + 1
                    break
            comp_ids = gen_list[: max(end_pos, 1)]
            full_seqs.append(torch.cat([prompt_ids[0], torch.tensor(comp_ids, dtype=torch.long, device=device)]).unsqueeze(0))
            comp_text = tok.decode(comp_ids, skip_special_tokens=True)
            rew, info = env.score_completion(task, comp_text)
            rewards.append(rew)
            infos.append(info)
            if info.get("all_gates_ok") and task["kind"] != "router":
                with (out_dir / "bootstrapped_sft.jsonl").open("a", encoding="utf-8") as bf:
                    bf.write(json.dumps({
                        "task_id": task["task_id"], "kind": task["kind"], "split": "train", "reward": rew,
                        "messages": msgs + [{"role": "assistant", "content": comp_text.strip()}],
                    }, ensure_ascii=False) + "\n")

        mean_r = sum(rewards) / G
        std_r = math.sqrt(sum((r - mean_r) ** 2 for r in rewards) / G)
        n_all_pass = sum(1 for x in infos if x.get("all_gates_ok"))
        n_fmt = sum(1 for x in infos if x.get("format_ok"))
        step_rec: dict[str, Any] = {
            "step": step, "task_id": task["task_id"], "kind": task["kind"], "prompt_len": prompt_len,
            "group_size": G, "rewards": rewards, "mean_reward": round(mean_r, 4), "std_reward": round(std_r, 4),
            "n_all_pass": n_all_pass, "n_fmt": n_fmt, "skipped_tied": std_r < 1e-4,
        }

        if std_r >= 1e-4:
            advs = [(r - mean_r) / (std_r + 1e-6) for r in rewards]
            model.config.use_cache = False
            with torch.no_grad():
                old_lps = [_seq_token_logprobs(model, fs, prompt_len) for fs in full_seqs]
                with model.disable_adapter():
                    ref_lps = [_seq_token_logprobs(model, fs, prompt_len) for fs in full_seqs]

            model.train()
            _enable_gc(model)
            kl_vals: list[float] = []
            loss_vals: list[float] = []
            for i in range(G):
                if abs(advs[i]) < 1e-4 or full_seqs[i].shape[1] <= prompt_len:
                    continue
                with torch.amp.autocast("cuda", dtype=torch.float16):
                    cur_lp = _seq_token_logprobs(model, full_seqs[i], prompt_len)
                ratio = torch.exp((cur_lp - old_lps[i]).clamp(-10.0, 10.0))
                pg1 = ratio * advs[i]
                pg2 = ratio.clamp(1.0 - args.clip_eps, 1.0 + args.clip_eps) * advs[i]
                pg_loss = -torch.minimum(pg1, pg2).mean()
                kl_diff = (ref_lps[i] - cur_lp).clamp(-10.0, 10.0)
                kl = (torch.exp(kl_diff) - kl_diff - 1.0).mean()
                loss = (pg_loss + args.kl_beta * kl) / (G * args.grad_accum)
                if torch.isfinite(loss):
                    scaler.scale(loss).backward()
                    kl_vals.append(float(kl.item()))
                    loss_vals.append(float(loss.item() * G * args.grad_accum))

            active_in_win += 1
            step_rec["mean_kl"] = round(sum(kl_vals) / max(len(kl_vals), 1), 5)
            step_rec["pg_obj"] = round(sum(loss_vals) / max(len(loss_vals), 1), 5)

            if active_in_win >= args.grad_accum or step == args.steps:
                if active_in_win < args.grad_accum:
                    fix = float(args.grad_accum) / float(active_in_win)
                    for p in trainable_params:
                        if p.grad is not None:
                            p.grad.mul_(fix)
                prog = min(1.0, float(opt_updates) / float(expected_updates))
                cur_lr = args.min_lr + (args.lr - args.min_lr) * 0.5 * (1.0 + math.cos(math.pi * prog))
                for pg in optimizer.param_groups:
                    pg["lr"] = cur_lr
                scaler.unscale_(optimizer)
                gnorm = float(torch.nn.utils.clip_grad_norm_(trainable_params, 1.0))
                scaler.step(optimizer)
                scaler.update()
                optimizer.zero_grad(set_to_none=True)
                opt_updates += 1
                active_in_win = 0
                step_rec["opt_update"] = opt_updates
                step_rec["lr"] = round(cur_lr, 8)
                step_rec["gnorm"] = round(gnorm, 4)

        history.append(step_rec)
        with (out_dir / "grpo_metrics.jsonl").open("a", encoding="utf-8") as mf:
            mf.write(json.dumps(step_rec, ensure_ascii=False) + "\n")

        print(
            f"[grpo {step}/{args.steps}] {task['kind']:6s} P={prompt_len} mean_r={mean_r:.3f} std={std_r:.3f} "
            f"pass={n_all_pass}/{G} kl={step_rec.get('mean_kl', 0):.4f} opt={opt_updates}"
            + (" (tied)" if step_rec["skipped_tied"] else ""),
            flush=True,
        )
        if n_all_pass == G:
            solved_ids.add(task["task_id"])
        if step % 10 == 0:
            torch.cuda.empty_cache()
        if step % args.save_every == 0 or step == args.steps:
            model.save_pretrained(str(adapter_dir))
            if args.save_checkpoints:
                ckpt_dir = out_dir / "checkpoints" / f"step_{step:03d}"
                ckpt_dir.mkdir(parents=True, exist_ok=True)
                model.save_pretrained(str(ckpt_dir))
            _write_summary(out_dir, history, t0)

    print(f"[grpo done] opt_updates={opt_updates} elapsed_sec={round(time.time() - t0, 1)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
