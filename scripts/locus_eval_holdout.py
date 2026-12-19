#!/usr/bin/env python3
"""In-process HF GPU evaluator for Raw / LoRA MiniCPM5-2B on Locus holdout + router + general QA."""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import random
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

import torch
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer

import locus_stage1_distill as s1
from bonsai_office.agent import llm, router

GENERAL_QA_PROMPTS = [
    "周报和月报在汇报重点和结构上有什么区别？",
    "同比增长率和环比增长率分别怎么算？各适合什么场景？",
    "项目出现进度延期风险时，给管理层发汇报邮件应该先写什么？",
    "签商业合同前最常见的三个法务风险点是什么？",
    "预算执行率低于预期通常有哪些常见原因？",
    "开跨部门项目对齐会，议程一般怎么安排最高效？",
]


def _strip_think(text: str) -> str:
    if "</think>" in text:
        text = text.split("</think>", 1)[1]
    return re.sub(r"<\|im_end\|>.*$", "", text, flags=re.S).strip()


def make_hf_chat(model, tokenizer, max_new_tokens_cap: int):
    device = next(model.parameters()).device
    eos_ids = [1, 130073] if 130073 in (tokenizer.get_vocab().values() if hasattr(tokenizer, "get_vocab") else []) else tokenizer.eos_token_id
    if isinstance(model.config.eos_token_id, list):
        eos_ids = model.config.eos_token_id

    def hf_chat(messages: list[dict[str, Any]], *, temperature: float = 0.4,
                max_tokens: int = 1500, json_object: bool = False,
                timeout: float = 180.0, cancel_event=None) -> str:
        t0 = time.monotonic()
        prompt_text = tokenizer.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True, enable_thinking=False
        )
        inputs = tokenizer(prompt_text, return_tensors="pt", truncation=True, max_length=12288)
        input_ids = inputs["input_ids"].to(device)
        attention_mask = inputs["attention_mask"].to(device)
        max_new = min(int(max_tokens), max_new_tokens_cap)
        with torch.no_grad():
            out = model.generate(
                input_ids=input_ids,
                attention_mask=attention_mask,
                max_new_tokens=max_new,
                do_sample=False,
                eos_token_id=eos_ids,
                pad_token_id=1,
            )
        gen_ids = out[0][input_ids.shape[1]:]
        raw = _strip_think(tokenizer.decode(gen_ids, skip_special_tokens=True))
        ms = int((time.monotonic() - t0) * 1000)
        json_ok = True
        if json_object:
            try:
                llm.extract_json(raw)
            except Exception:  # noqa: BLE001
                json_ok = False
        if s1._ACTIVE_TRACE is not None:
            s1._ACTIVE_TRACE.append({
                "messages": messages,
                "temperature": 0.0,
                "max_tokens": max_new,
                "json_object": json_object,
                "raw_response": raw,
                "json_ok": json_ok,
                "latency_ms": ms,
            })
        return raw

    return hf_chat


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-model", default=os.environ.get("LOCUS_BASE_MODEL", "openbmb/MiniCPM5-2B"))
    ap.add_argument("--lora-dir", default="")
    ap.add_argument("--out-json", required=True)
    ap.add_argument("--max-new-tokens-cap", type=int, default=1400)
    args = ap.parse_args()

    t_start = time.time()
    print(f"[eval] Loading tokenizer & model: base={args.base_model} lora={args.lora_dir or '(none)'}", flush=True)
    tok = AutoTokenizer.from_pretrained(args.base_model)
    model = AutoModelForCausalLM.from_pretrained(args.base_model, torch_dtype=torch.float16, device_map={"": 0})
    if args.lora_dir:
        model = PeftModel.from_pretrained(model, args.lora_dir)
        model = model.merge_and_unload()
    model.eval()

    orig_llm_chat = llm.chat
    orig_s1_chat = s1._ORIG_CHAT
    hf_chat = make_hf_chat(model, tok, args.max_new_tokens_cap)
    llm.chat = hf_chat

    _, holdout_tasks = s1._load_val_v2_split(random.Random(42))
    router_tasks = s1._build_router_tasks()[:14]

    artifact_results = []
    by_kind: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    tmp_root = Path(tempfile.mkdtemp(prefix="locus_eval_"))
    try:
        for i, task in enumerate(holdout_tasks, 1):
            wd = tmp_root / hashlib.md5(task["task_id"].encode()).hexdigest()[:10]
            res = s1._execute_artifact(task, wd, None)
            shutil.rmtree(wd, ignore_errors=True)
            sc = res["score"]
            by_kind[task["kind"]].append(sc)
            artifact_results.append({
                "task_id": task["task_id"],
                "kind": task["kind"],
                "score": sc,
                "failed_gates": sc.get("failed_gates", []),
            })
            print(f"[holdout {i}/{len(holdout_tasks)}] {task['kind']} {task['task_id'][-24:]} reward={sc['reward']:.3f} gate={sc['gate_pass_rate']:.3f} all={sc['all_gates_ok']} fmt={sc['format_ok']} exec={sc['exec_ok']}", flush=True)

        router_results = []
        router_ok = 0
        for rt in router_tasks:
            with s1._capture_calls(None) as trace:
                dec = router.route(rt["text"], [], rt["files"], rt["artifacts"])
            exp = rt["expected"]
            ok = (
                dec.get("action") == exp["action"]
                and (not exp["kind"] or dec.get("kind") == exp["kind"])
                and (not exp["pages"] or int(dec.get("pages") or 0) == exp["pages"])
            )
            router_ok += int(ok)
            router_results.append({"task_id": rt["task_id"], "expected": exp, "decision": dec, "ok": ok, "raw": trace[0]["raw_response"][:200] if trace else ""})
        print(f"[router] {router_ok}/{len(router_tasks)} ({router_ok/len(router_tasks):.1%})", flush=True)

        qa_results = []
        qa_ok = 0
        sys_msg = "你是 Locus，一个简洁专业、事实准确的中文办公助手。"
        for q in GENERAL_QA_PROMPTS:
            ans = hf_chat([{"role": "system", "content": sys_msg}, {"role": "user", "content": q}], temperature=0.2, max_tokens=400)
            s = ans.strip()
            ok = len(s) >= 20 and not s.startswith("{") and not s.startswith("```json")
            qa_ok += int(ok)
            qa_results.append({"prompt": q, "ok": ok, "len": len(s), "preview": s[:120]})
        print(f"[general_qa] {qa_ok}/{len(GENERAL_QA_PROMPTS)}", flush=True)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
        llm.chat = orig_llm_chat
        s1._ORIG_CHAT = orig_s1_chat

    summary_by_kind = {}
    for k, scs in sorted(by_kind.items()):
        n = len(scs)
        summary_by_kind[k] = {
            "n": n,
            "format_ok_rate": round(sum(1 for s in scs if s["format_ok"]) / n, 4),
            "exec_ok_rate": round(sum(1 for s in scs if s["exec_ok"]) / n, 4),
            "all_gates_ok": sum(1 for s in scs if s["all_gates_ok"]),
            "all_gates_rate": round(sum(1 for s in scs if s["all_gates_ok"]) / n, 4),
            "avg_gate": round(sum(s["gate_pass_rate"] for s in scs) / n, 4),
            "avg_reward": round(sum(s["reward"] for s in scs) / n, 4),
        }
    all_scs = [r["score"] for r in artifact_results]
    n_tot = len(all_scs)
    overall = {
        "n": n_tot,
        "format_ok_rate": round(sum(1 for s in all_scs if s["format_ok"]) / n_tot, 4),
        "exec_ok_rate": round(sum(1 for s in all_scs if s["exec_ok"]) / n_tot, 4),
        "all_gates_ok": sum(1 for s in all_scs if s["all_gates_ok"]),
        "all_gates_rate": round(sum(1 for s in all_scs if s["all_gates_ok"]) / n_tot, 4),
        "avg_gate": round(sum(s["gate_pass_rate"] for s in all_scs) / n_tot, 4),
        "avg_reward": round(sum(s["reward"] for s in all_scs) / n_tot, 4),
        "router_ok": router_ok,
        "router_total": len(router_tasks),
        "router_acc": round(router_ok / len(router_tasks), 4),
        "general_qa_ok": qa_ok,
        "general_qa_total": len(GENERAL_QA_PROMPTS),
        "elapsed_sec": round(time.time() - t_start, 1),
    }

    payload = {
        "base_model": args.base_model,
        "lora_dir": args.lora_dir,
        "overall": overall,
        "by_kind": summary_by_kind,
        "artifact_results": artifact_results,
        "router_results": router_results,
        "qa_results": qa_results,
    }
    Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out_json).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[summary]", json.dumps({"overall": overall, "by_kind": summary_by_kind}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
