#!/usr/bin/env bash
set -euo pipefail
REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
BONSAI_ROOT="${BONSAI_ROOT:-$REPO_ROOT}"
export RUNS_ROOT="${RUNS_ROOT:-$REPO_ROOT/outputs}"

OUT="${RUNS_ROOT}/stage2-grpo-v1"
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

echo "=== [1/3] Stage-2 GRPO RLVR Training (80 steps, G=4) ==="
"$PY" -u -m bonsai_office.posttrain.grpo \
  --steps 80 \
  --group-size 4 \
  --lr 2e-5 \
  --kl-beta 0.04 \
  --grad-accum 4 \
  --save-every 20 \
  --out-dir "$OUT"

echo "=== [2/3] Holdout 40 Evaluation (GRPO-v1 MiniCPM5-2B) ==="
"$PY" -u ${REPO_ROOT}/scripts/locus_eval_holdout.py \
  --lora-dir "$OUT/adapter" \
  --out-json "$OUT/eval_grpo_v1.json"

echo "=== [3/3] Generate Comparison vs Raw 2B (After P1) ==="
"$PY" - << 'PYCMP'
import os
import json
from pathlib import Path

base = json.loads(Path(os.environ["RUNS_ROOT"]) / "probe-sft-v1/eval_base_after_p1.json".read_text(encoding="utf-8"))
grpo = json.loads(Path(os.environ["RUNS_ROOT"]) / "stage2-grpo-v1/eval_grpo_v1.json".read_text(encoding="utf-8"))

lines = [
    "# Locus Stage-2 GRPO-v1 Holdout Comparison (n=40)",
    "",
    "| Model | Format OK | Exec OK | All Gates Pass | Avg Gate | Avg Reward | Router | General QA |",
    "|---|---:|---:|---:|---:|---:|---:|---:|",
]
for label, d in [("Raw 2B (Phase-1)", base), ("**GRPO-v1 2B**", grpo)]:
    ov = d["overall"]
    lines.append(f"| {label} | {ov['format_ok_rate']:.1%} | {ov['exec_ok_rate']:.1%} | {ov['all_gates_rate']:.1%} ({ov['all_gates_ok']}/40) | {ov['avg_gate']:.3f} | {ov['avg_reward']:.3f} | {ov['router_acc']:.1%} ({ov['router_ok']}/14) | {ov['general_qa_ok']}/6 |")

lines += [
    "",
    "## By Kind",
    "| Kind (n) | Raw 2B All-Gates (Reward) | GRPO-v1 2B All-Gates (Reward) | Delta |",
    "|---|---:|---:|---:|",
]
for k in ("chart", "docx", "pptx", "xlsx"):
    b, g = base["by_kind"][k], grpo["by_kind"][k]
    dpp = (g["all_gates_rate"] - b["all_gates_rate"]) * 100.0
    lines.append(f"| {k} ({g['n']}) | {b['all_gates_rate']:.1%} ({b['avg_reward']:.3f}) | **{g['all_gates_rate']:.1%} ({g['avg_reward']:.3f})** | {dpp:+.1f} pp |")

md = "\n".join(lines) + "\n"
Path(os.environ["RUNS_ROOT"]) / "stage2-grpo-v1/comparison_grpo_v1.md".write_text(md, encoding="utf-8")
print(md)
PYCMP
