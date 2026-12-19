#!/usr/bin/env bash
set -euo pipefail
REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
BONSAI_ROOT="${BONSAI_ROOT:-$REPO_ROOT}"
export RUNS_ROOT="${RUNS_ROOT:-$REPO_ROOT/outputs}"

OUT="${RUNS_ROOT}/stage3-grpo-v3"
PY="${PYTHON_BIN:-python3}"
mkdir -p "$OUT"
echo $$ > "$OUT/run.pid"
export PYTHONPATH="${REPO_ROOT}/src:${REPO_ROOT}/scripts"
export BONSAI_ROOT="${BONSAI_ROOT}"
export BONSAI_ASSETS_ROOT="${BONSAI_ROOT}"

MEM_USED=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | head -n 1 | tr -d ' ')
echo "[gpu check] memory.used=${MEM_USED} MiB"
if [ "${MEM_USED:-99999}" -ge 1000 ]; then
  echo "[error] GPU memory used >= 1000 MiB (${MEM_USED}), aborting." >&2
  exit 2
fi

echo "=== [1/4] Baseline on Styled Engine: GRPO-v2 Adapter ==="
"$PY" -u ${REPO_ROOT}/scripts/locus_eval_holdout.py \
  --lora-dir ${RUNS_ROOT}/stage2-grpo-v2/adapter \
  --out-json "$OUT/eval_v2_styled.json"

echo "=== [2/4] Stage-3 GRPO-v3 Training (240 steps, G=6, T=0.85, --include-quality) ==="
"$PY" -u -m bonsai_office.posttrain.grpo \
  --init-lora ${RUNS_ROOT}/stage2-grpo-v2/adapter \
  --out-dir "$OUT" \
  --steps 240 \
  --group-size 6 \
  --temperature 0.85 \
  --lr 1.5e-5 \
  --min-lr 4e-6 \
  --kl-beta 0.03 \
  --grad-accum 4 \
  --save-every 60 \
  --save-checkpoints \
  --no-router \
  --include-quality

echo "=== [3/4] Post-v3 Evaluation (Holdout 40 + Router 14 + General QA 6) ==="
"$PY" -u ${REPO_ROOT}/scripts/locus_eval_holdout.py \
  --lora-dir "$OUT/adapter" \
  --out-json "$OUT/eval_grpo_v3.json"

echo "=== [4/4] Milestone Comparison + ReadQA/Topic Check ==="
"$PY" - << 'PYCMP'
import os
import json
from pathlib import Path

m0 = json.loads(Path(os.environ["RUNS_ROOT"]) / "probe-sft-v1/eval_base.json".read_text(encoding="utf-8"))
m1 = json.loads(Path(os.environ["RUNS_ROOT"]) / "probe-sft-v1/eval_base_after_p1.json".read_text(encoding="utf-8"))
m2 = json.loads(Path(os.environ["RUNS_ROOT"]) / "stage2-grpo-v1/eval_grpo_v1.json".read_text(encoding="utf-8"))
m3_pre = json.loads(Path(os.environ["RUNS_ROOT"]) / "stage2-grpo-v2/eval_grpo_v2.json".read_text(encoding="utf-8"))
m3_sty = json.loads(Path(os.environ["RUNS_ROOT"]) / "stage3-grpo-v3/eval_v2_styled.json".read_text(encoding="utf-8"))
m4 = json.loads(Path(os.environ["RUNS_ROOT"]) / "stage3-grpo-v3/eval_grpo_v3.json".read_text(encoding="utf-8"))

lines = [
    "# Locus MiniCPM5-2B Stage-3 GRPO-v3 Comparison (40 Holdout + 14 Router + 6 QA)",
    "",
    "| Milestone | Format OK | Exec OK | All Gates Pass | Avg Gate | Avg Reward | Router | General QA |",
    "|---|---:|---:|---:|---:|---:|---:|---:|",
]
for label, d in [
    ("Raw 2B (Initial)", m0),
    ("Raw 2B (Phase-1)", m1),
    ("GRPO-v1 2B", m2),
    ("GRPO-v2 2B (pre-design)", m3_pre),
    ("GRPO-v2 2B (styled baseline)", m3_sty),
    ("**GRPO-v3 2B (styled + quality)**", m4),
]:
    ov = d["overall"]
    lines.append(f"| {label} | {ov['format_ok_rate']:.1%} | {ov['exec_ok_rate']:.1%} | {ov['all_gates_rate']:.1%} ({ov['all_gates_ok']}/40) | {ov['avg_gate']:.3f} | {ov['avg_reward']:.3f} | {ov['router_acc']:.1%} ({ov['router_ok']}/14) | {ov['general_qa_ok']}/6 |")

lines += [
    "",
    "## By Artifact Type (All-Gates Pass Rate / Reward)",
    "| Kind (n) | GRPO-v2 (styled) | **GRPO-v3** | Delta |",
    "|---|---:|---:|---:|",
]
for k in ("chart", "docx", "pptx", "xlsx"):
    x0, x1 = m3_sty["by_kind"][k], m4["by_kind"][k]
    dpp = (x1["all_gates_rate"] - x0["all_gates_rate"]) * 100.0
    lines.append(f"| {k} ({x1['n']}) | {x0['all_gates_rate']:.1%} ({x0['avg_reward']:.3f}) | **{x1['all_gates_rate']:.1%} ({x1['avg_reward']:.3f})** | {dpp:+.1f} pp |")

md = "\n".join(lines) + "\n"
Path(os.environ["RUNS_ROOT"]) / "stage3-grpo-v3/comparison_grpo_v3.md".write_text(md, encoding="utf-8")
print(md)
PYCMP
