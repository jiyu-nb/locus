#!/usr/bin/env bash
set -euo pipefail
REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
BONSAI_ROOT="${BONSAI_ROOT:-$REPO_ROOT}"
export RUNS_ROOT="${RUNS_ROOT:-$REPO_ROOT/outputs}"

OUT="${RUNS_ROOT}/stage2-grpo-v2"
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

echo "=== [1/3] Stage-2 GRPO-v2 RLVR Training (240 steps, G=6, T=0.85, warm-start v1) ==="
"$PY" -u -m bonsai_office.posttrain.grpo \
  --init-lora ${RUNS_ROOT}/stage2-grpo-v1/adapter \
  --out-dir "$OUT" \
  --steps 240 \
  --group-size 6 \
  --temperature 0.85 \
  --lr 2e-5 \
  --min-lr 5e-6 \
  --kl-beta 0.03 \
  --grad-accum 4 \
  --save-every 60 \
  --save-checkpoints \
  --no-router

echo "=== [2/3] Holdout 40 Evaluation (GRPO-v2 MiniCPM5-2B) ==="
"$PY" -u ${REPO_ROOT}/scripts/locus_eval_holdout.py \
  --lora-dir "$OUT/adapter" \
  --out-json "$OUT/eval_grpo_v2.json"

echo "=== [3/3] 4-Milestone Comparison ==="
"$PY" - << 'PYCMP'
import os
import json
from pathlib import Path

m0 = json.loads(Path(os.environ["RUNS_ROOT"]) / "probe-sft-v1/eval_base.json".read_text(encoding="utf-8"))
m1 = json.loads(Path(os.environ["RUNS_ROOT"]) / "probe-sft-v1/eval_base_after_p1.json".read_text(encoding="utf-8"))
m2 = json.loads(Path(os.environ["RUNS_ROOT"]) / "stage2-grpo-v1/eval_grpo_v1.json".read_text(encoding="utf-8"))
m3 = json.loads(Path(os.environ["RUNS_ROOT"]) / "stage2-grpo-v2/eval_grpo_v2.json".read_text(encoding="utf-8"))

lines = [
    "# Locus MiniCPM5-2B Milestone Comparison (40 Holdout + 14 Router + 6 QA)",
    "",
    "| Milestone | Format OK | Exec OK | All Gates Pass | Avg Gate | Avg Reward | Router | General QA |",
    "|---|---:|---:|---:|---:|---:|---:|---:|",
]
for label, d in [
    ("Raw 2B (Initial)", m0),
    ("Raw 2B (Phase-1)", m1),
    ("GRPO-v1 2B", m2),
    ("**GRPO-v2 2B**", m3),
]:
    ov = d["overall"]
    lines.append(f"| {label} | {ov['format_ok_rate']:.1%} | {ov['exec_ok_rate']:.1%} | {ov['all_gates_rate']:.1%} ({ov['all_gates_ok']}/40) | {ov['avg_gate']:.3f} | {ov['avg_reward']:.3f} | {ov['router_acc']:.1%} ({ov['router_ok']}/14) | {ov['general_qa_ok']}/6 |")

lines += [
    "",
    "## By Artifact Type (All-Gates Pass Rate / Reward)",
    "| Kind (n) | Raw Initial | Raw Phase-1 | GRPO-v1 | **GRPO-v2** |",
    "|---|---:|---:|---:|---:|",
]
for k in ("chart", "docx", "pptx", "xlsx"):
    x0, x1, x2, x3 = m0["by_kind"][k], m1["by_kind"][k], m2["by_kind"][k], m3["by_kind"][k]
    lines.append(
        f"| {k} ({x3['n']}) | {x0['all_gates_rate']:.1%} ({x0['avg_reward']:.3f}) "
        f"| {x1['all_gates_rate']:.1%} ({x1['avg_reward']:.3f}) "
        f"| {x2['all_gates_rate']:.1%} ({x2['avg_reward']:.3f}) "
        f"| **{x3['all_gates_rate']:.1%} ({x3['avg_reward']:.3f})** |"
    )

md = "\n".join(lines) + "\n"
Path(os.environ["RUNS_ROOT"]) / "stage2-grpo-v2/comparison_grpo_v2.md".write_text(md, encoding="utf-8")
print(md)
PYCMP
