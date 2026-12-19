#!/usr/bin/env bash
set -euo pipefail
REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
BONSAI_ROOT="${BONSAI_ROOT:-$REPO_ROOT}"
export RUNS_ROOT="${RUNS_ROOT:-$REPO_ROOT/outputs}"

OUT_DIR="${RUNS_ROOT}/stage4-grpo-pptx"
mkdir -p "$OUT_DIR"

LOCK="$OUT_DIR/.lock"
exec 9>"$LOCK"
flock -n 9 || { echo "[stage4] Another run holds $LOCK; aborting."; exit 1; }

MEM=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | head -n1 | tr -d ' ')
if [ "${MEM:-99999}" -ge 1000 ]; then
  echo "[stage4] GPU memory used ${MEM} MiB >= 1000 MiB; aborting."
  exit 1
fi

export PYTHONPATH="${REPO_ROOT}:${REPO_ROOT}/src:${REPO_ROOT}/scripts"
export BONSAI_ROOT="${BONSAI_ROOT}"
export BONSAI_ASSETS_ROOT="${BONSAI_ROOT}"
PY="${PYTHON_BIN:-python3}"

echo "=== [Stage 2.1] Running PPTX-Focused GRPO (160 steps) ==="
"$PY" -u -m bonsai_office.posttrain.grpo \
  --init-lora ${RUNS_ROOT}/stage3-overnight-20261203/best_adapter \
  --out-dir "$OUT_DIR" \
  --steps 160 \
  --group-size 6 \
  --temperature 0.80 \
  --lr 1.0e-5 \
  --min-lr 2.5e-6 \
  --kl-beta 0.04 \
  --grad-accum 4 \
  --seed 2026 \
  --artifact-target 140 \
  --save-every 80 \
  --save-checkpoints \
  --no-router \
  --include-quality \
  --pptx-focus

echo "=== [Stage 2.2] Evaluating checkpoints/step_080 and checkpoints/step_160 ==="
mkdir -p "$OUT_DIR/evals"
"$PY" -u ${REPO_ROOT}/scripts/locus_eval_holdout.py \
  --lora-dir "$OUT_DIR/checkpoints/step_080" \
  --out-json "$OUT_DIR/evals/eval_step_080.json"

"$PY" -u ${REPO_ROOT}/scripts/locus_eval_holdout.py \
  --lora-dir "$OUT_DIR/checkpoints/step_160" \
  --out-json "$OUT_DIR/evals/eval_step_160.json"

echo "=== [Stage 2.3] Three-Way Tournament & Champion Symlink ==="
"$PY" -u ${REPO_ROOT}/scripts/stage4_tournament_and_report.py \
  --phase select \
  --out-dir "$OUT_DIR" \
  --step80-eval "$OUT_DIR/evals/eval_step_080.json" \
  --step80-lora "$OUT_DIR/checkpoints/step_080" \
  --step160-eval "$OUT_DIR/evals/eval_step_160.json" \
  --step160-lora "$OUT_DIR/checkpoints/step_160"

echo "=== [Stage 2.4] Champion Quality Audit + pptx_lint + PIL Contrast ==="
"$PY" -u ${REPO_ROOT}/scripts/locus_quality_audit.py \
  --lora-dir "$OUT_DIR/best_adapter" \
  --tag stage4_best \
  --out-root "$OUT_DIR/quality_audit" \
  --skip-raw

WINNER_EVAL=$("$PY" -c "import json; print(json.load(open('$OUT_DIR/best_checkpoint.json'))['winner']['eval_path'])")
"$PY" -u ${RUNS_ROOT}/stage4-template-eval/diagnose_stage1.py \
  --eval-json "$WINNER_EVAL" \
  --audit-root "$OUT_DIR/quality_audit" \
  --lora-dir "$OUT_DIR/best_adapter" \
  --out-json "$OUT_DIR/best_diagnosis.json"

echo "=== [Stage 2.5] Generating FINAL_REPORT.md & Updating README.md ==="
"$PY" -u ${REPO_ROOT}/scripts/stage4_tournament_and_report.py \
  --phase report \
  --out-dir "$OUT_DIR" \
  --step80-eval "$OUT_DIR/evals/eval_step_080.json" \
  --step80-lora "$OUT_DIR/checkpoints/step_080" \
  --step160-eval "$OUT_DIR/evals/eval_step_160.json" \
  --step160-lora "$OUT_DIR/checkpoints/step_160" \
  --best-diag "$OUT_DIR/best_diagnosis.json"

echo "=== STAGE 2 COMPLETE ==="
