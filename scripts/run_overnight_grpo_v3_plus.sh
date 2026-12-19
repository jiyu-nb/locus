#!/usr/bin/env bash
set -euo pipefail
REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
BONSAI_ROOT="${BONSAI_ROOT:-$REPO_ROOT}"
export RUNS_ROOT="${RUNS_ROOT:-$REPO_ROOT/outputs}"

OUT="${RUNS_ROOT}/stage3-overnight-20261203"
V3_DIR="${RUNS_ROOT}/stage3-grpo-v3"
V2_DIR="${RUNS_ROOT}/stage2-grpo-v2"
PY="${PYTHON_BIN:-python3}"

mkdir -p "$OUT/evals"
exec 9>"$OUT/.lock"
if ! flock -n 9; then
  echo "[error] another overnight instance is already running." >&2
  exit 1
fi
echo $$ > "$OUT/overnight.pid"

export PYTHONPATH="${REPO_ROOT}/src:${REPO_ROOT}/scripts"
export BONSAI_ROOT="${BONSAI_ROOT}"
export BONSAI_ASSETS_ROOT="${BONSAI_ROOT}"

echo "=== [WAIT $(date '+%F %T')] Waiting behind Stage-3 GRPO-v3 (PID 2162874) ==="
waited=0
while kill -0 2162874 2>/dev/null || pgrep -f '[r]un_stage3_grpo_v3\.sh' >/dev/null 2>&1; do
  if [ $((waited % 600)) -eq 0 ]; then
    MEM_NOW=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | head -n 1 | tr -d ' ')
    echo "[wait $(date '+%F %T')] Stage-3 v3 still running (waited=${waited}s, gpu_mem=${MEM_NOW}MiB)"
  fi
  sleep 30
  waited=$((waited + 30))
done
echo "[wait $(date '+%F %T')] Stage-3 v3 finished after ${waited}s; waiting for GPU memory release..."

for i in $(seq 1 12); do
  MEM_USED=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | head -n 1 | tr -d ' ')
  if [ "${MEM_USED:-99999}" -lt 1000 ]; then
    break
  fi
  echo "[gpu wait $i/12] memory.used=${MEM_USED} MiB >= 1000, sleeping 10s..."
  sleep 10
done

MEM_USED=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | head -n 1 | tr -d ' ')
echo "[gpu check] memory.used=${MEM_USED} MiB"
if [ "${MEM_USED:-99999}" -ge 1000 ]; then
  echo "[error] GPU memory used >= 1000 MiB (${MEM_USED}), aborting." >&2
  exit 2
fi

echo "=== [B0 $(date '+%F %T')] Selecting best warm-start adapter ==="
INIT_LORA=$("$PY" - << 'PYINIT'
import os
import json
from pathlib import Path

v3_dir = Path(os.environ["RUNS_ROOT"]) / "stage3-grpo-v3"
v2_adapter = Path(os.environ["RUNS_ROOT"]) / "stage2-grpo-v2/adapter"
v3_adapter = v3_dir / "adapter"
ev2_p = v3_dir / "eval_v2_styled.json"
ev3_p = v3_dir / "eval_grpo_v3.json"

def score_of(p: Path):
    if not p.is_file():
        return None
    d = json.loads(p.read_text(encoding="utf-8"))
    ov = d["overall"]
    return (int(ov["all_gates_ok"]), float(ov["avg_reward"]), float(ov["avg_gate"]))

s2 = score_of(ev2_p)
s3 = score_of(ev3_p)
choice = v2_adapter
reason = "fallback_v2_styled"
if s3 is not None and v3_adapter.is_dir():
    if s2 is None or s3 >= s2:
        choice = v3_adapter
        reason = f"grpo_v3_better_or_tied ({s3} vs {s2})"
    else:
        reason = f"v2_styled_better ({s2} > {s3})"

meta = {"init_lora": str(choice), "reason": reason, "s2": s2, "s3": s3}
Path(os.environ["RUNS_ROOT"]) / "stage3-overnight-20261203/init_choice.json".write_text(
    json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
)
print(str(choice))
PYINIT
)
echo "[B0] Selected INIT_LORA=$INIT_LORA"

echo "=== [B1 $(date '+%F %T')] Stage-3B GRPO-v3b (360 steps, G=6, T=0.80, seed=108, artifact_target=120) ==="
"$PY" -u -m bonsai_office.posttrain.grpo \
  --init-lora "$INIT_LORA" \
  --out-dir "$OUT/grpo_v3b" \
  --steps 360 \
  --group-size 6 \
  --temperature 0.80 \
  --lr 1.0e-5 \
  --min-lr 2.5e-6 \
  --kl-beta 0.035 \
  --grad-accum 4 \
  --seed 108 \
  --artifact-target 120 \
  --save-every 90 \
  --save-checkpoints \
  --no-router \
  --include-quality

echo "=== [B2 $(date '+%F %T')] Multi-Checkpoint Holdout Tournament ==="
for ckpt in step_090 step_180 step_270 step_360; do
  CKPT_DIR="$OUT/grpo_v3b/checkpoints/$ckpt"
  if [ -d "$CKPT_DIR" ]; then
    echo "--- Evaluating $ckpt ---"
    "$PY" -u ${REPO_ROOT}/scripts/locus_eval_holdout.py \
      --lora-dir "$CKPT_DIR" \
      --out-json "$OUT/evals/eval_${ckpt}.json"
  else
    echo "[warn] missing checkpoint directory: $CKPT_DIR"
  fi
done

WINNER_ADAPTER=$("$PY" - << 'PYRANK'
import os
import json
from pathlib import Path

out = Path(os.environ["RUNS_ROOT"]) / "stage3-overnight-20261203"
v3_dir = Path(os.environ["RUNS_ROOT"]) / "stage3-grpo-v3"
v2_adapter = str(Path(os.environ["RUNS_ROOT"]) / "stage2-grpo-v2/adapter")

candidates = [
    ("v2_styled", str(v3_dir / "eval_v2_styled.json"), v2_adapter),
    ("grpo_v3", str(v3_dir / "eval_grpo_v3.json"), str(v3_dir / "adapter")),
    ("v3b_step_090", str(out / "evals/eval_step_090.json"), str(out / "grpo_v3b/checkpoints/step_090")),
    ("v3b_step_180", str(out / "evals/eval_step_180.json"), str(out / "grpo_v3b/checkpoints/step_180")),
    ("v3b_step_270", str(out / "evals/eval_step_270.json"), str(out / "grpo_v3b/checkpoints/step_270")),
    ("v3b_step_360", str(out / "evals/eval_step_360.json"), str(out / "grpo_v3b/checkpoints/step_360")),
]

rows = []
for name, eval_path, adapter_path in candidates:
    ep = Path(eval_path)
    ap = Path(adapter_path)
    if not ep.is_file() or not ap.is_dir():
        continue
    data = json.loads(ep.read_text(encoding="utf-8"))
    ov = data["overall"]
    guard_ok = int(ov["router_ok"] >= 13 and ov["general_qa_ok"] == 6)
    rows.append({
        "name": name,
        "eval_path": eval_path,
        "adapter_path": adapter_path,
        "guard_ok": guard_ok,
        "all_gates_ok": ov["all_gates_ok"],
        "all_gates_rate": ov["all_gates_rate"],
        "avg_reward": ov["avg_reward"],
        "avg_gate": ov["avg_gate"],
        "format_ok_rate": ov["format_ok_rate"],
        "exec_ok_rate": ov["exec_ok_rate"],
        "router_ok": ov["router_ok"],
        "general_qa_ok": ov["general_qa_ok"],
        "by_kind": data["by_kind"],
    })

assert rows, "No candidate evals found!"
rows.sort(
    key=lambda r: (r["guard_ok"], r["all_gates_ok"], r["avg_reward"], r["avg_gate"]),
    reverse=True,
)
winner = rows[0]
(out / "best_checkpoint.json").write_text(
    json.dumps({"winner": winner, "leaderboard": rows}, ensure_ascii=False, indent=2),
    encoding="utf-8",
)
print(winner["adapter_path"])
PYRANK
)
ln -sfn "$WINNER_ADAPTER" "$OUT/best_adapter"
echo "[B2] Winner symlinked: $OUT/best_adapter -> $WINNER_ADAPTER"

echo "=== [B3 $(date '+%F %T')] Full Quality & Visual Audit on Winner ==="
"$PY" -u ${REPO_ROOT}/scripts/locus_quality_audit.py \
  --lora-dir "$OUT/best_adapter" \
  --tag best_overnight \
  --out-root "$OUT/quality_audit" \
  --skip-raw

echo "=== [B4 $(date '+%F %T')] Writing MORNING_REPORT.md ==="
"$PY" - << 'PYREP'
import os
import json
from datetime import datetime
from pathlib import Path

out = Path(os.environ["RUNS_ROOT"]) / "stage3-overnight-20261203"
best_info = json.loads((out / "best_checkpoint.json").read_text(encoding="utf-8"))
winner = best_info["winner"]
board = best_info["leaderboard"]
init_info = json.loads((out / "init_choice.json").read_text(encoding="utf-8"))

milestones = [
    ("Raw 2B (Initial)", Path(os.environ["RUNS_ROOT"]) / "probe-sft-v1/eval_base.json"),
    ("Raw 2B (Phase-1)", Path(os.environ["RUNS_ROOT"]) / "probe-sft-v1/eval_base_after_p1.json"),
    ("GRPO-v1 2B", Path(os.environ["RUNS_ROOT"]) / "stage2-grpo-v1/eval_grpo_v1.json"),
    ("GRPO-v2 2B (pre-design)", Path(os.environ["RUNS_ROOT"]) / "stage2-grpo-v2/eval_grpo_v2.json"),
    ("GRPO-v2 2B (styled engine)", Path(os.environ["RUNS_ROOT"]) / "stage3-grpo-v3/eval_v2_styled.json"),
    ("GRPO-v3 2B (styled+quality)", Path(os.environ["RUNS_ROOT"]) / "stage3-grpo-v3/eval_grpo_v3.json"),
    (f"**Overnight Winner ({winner['name']})**", Path(winner["eval_path"])),
]

lines = [
    "# Locus MiniCPM5-2B Overnight Report (2026-12-03 -> 2026-12-04)",
    "",
    f"- Generated at: `{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}`",
    f"- B0 Warm-start chosen: `{init_info['init_lora']}` ({init_info['reason']})",
    f"- Best checkpoint symlink: `{out / 'best_adapter'}` -> `{winner['adapter_path']}`",
    f"- Winner score: **{winner['all_gates_rate']:.1%} ({winner['all_gates_ok']}/40)**, `avg_reward={winner['avg_reward']:.3f}`, `router={winner['router_ok']}/14`, `general_qa={winner['general_qa_ok']}/6`",
    "",
    "## 1. Full Milestone Progression (40 Holdout + 14 Router + 6 General QA)",
    "",
    "| Milestone | Format OK | Exec OK | All Gates Pass | Avg Gate | Avg Reward | Router | General QA |",
    "|---|---:|---:|---:|---:|---:|---:|---:|",
]
for label, ep in milestones:
    if not ep.is_file():
        continue
    ov = json.loads(ep.read_text(encoding="utf-8"))["overall"]
    lines.append(
        f"| {label} | {ov['format_ok_rate']:.1%} | {ov['exec_ok_rate']:.1%} | {ov['all_gates_rate']:.1%} ({ov['all_gates_ok']}/40) | {ov['avg_gate']:.3f} | {ov['avg_reward']:.3f} | {ov['router_acc']:.1%} ({ov['router_ok']}/14) | {ov['general_qa_ok']}/6 |"
    )

lines += [
    "",
    "## 2. Winner By-Kind Breakdown vs Styled GRPO-v2 Baseline",
    "",
    "| Kind (n) | GRPO-v2 (styled) | Overnight Winner | Delta |",
    "|---|---:|---:|---:|",
]
v2_sty_p = Path(os.environ["RUNS_ROOT"]) / "stage3-grpo-v3/eval_v2_styled.json"
v2_sty = json.loads(v2_sty_p.read_text(encoding="utf-8"))["by_kind"] if v2_sty_p.is_file() else {}
for k in ("chart", "docx", "pptx", "xlsx"):
    w_k = winner["by_kind"][k]
    b_k = v2_sty.get(k)
    if b_k:
        dpp = (w_k["all_gates_rate"] - b_k["all_gates_rate"]) * 100.0
        lines.append(f"| {k} ({w_k['n']}) | {b_k['all_gates_rate']:.1%} ({b_k['avg_reward']:.3f}) | **{w_k['all_gates_rate']:.1%} ({w_k['avg_reward']:.3f})** | {dpp:+.1f} pp |")
    else:
        lines.append(f"| {k} ({w_k['n']}) | - | **{w_k['all_gates_rate']:.1%} ({w_k['avg_reward']:.3f})** | - |")

lines += [
    "",
    "## 3. Checkpoint Tournament Leaderboard",
    "",
    "| Rank | Candidate | Guard (Router>=13 & QA=6) | All Gates | Avg Reward | Avg Gate | Router | QA | Adapter Path |",
    "|---:|---|---:|---:|---:|---:|---:|---:|---|",
]
for idx, r in enumerate(board, 1):
    lines.append(
        f"| {idx} | `{r['name']}` | {'YES' if r['guard_ok'] else 'NO'} | {r['all_gates_rate']:.1%} ({r['all_gates_ok']}/40) | {r['avg_reward']:.3f} | {r['avg_gate']:.3f} | {r['router_ok']}/14 | {r['general_qa_ok']}/6 | `{r['adapter_path']}` |"
    )

audit_json = out / "quality_audit" / "audit_metrics.json"
if audit_json.is_file():
    am = json.loads(audit_json.read_text(encoding="utf-8"))
    rec = am.get("best_overnight", {})
    lines += [
        "",
        "## 4. Quality Audit Highlights (`best_overnight`)",
        f"- Full markdown audit: `{out / 'quality_audit' / 'quality_audit.md'}`",
        f"- Rendered slide PNGs: `{out / 'quality_audit' / 'renders'}`",
        "",
        "### Topic Prompt Checks",
    ]
    for tp in rec.get("topics", []):
        ins = tp.get("inspect", {})
        stats = {k: ins[k] for k in ins if k not in ("slides", "sample_paras", "sample_tables")}
        lines.append(f"- **[{tp.get('kind')}]** {tp.get('request')} -> `check={tp.get('check')}`, `stats={stats}`")
        if tp.get("kind") == "pptx":
            for s in ins.get("slides", [])[:5]:
                lines.append(f"  - Slide {s.get('slide')} ({s.get('chars')} chars): {' / '.join(s.get('texts', [])[:2])}")
    lines += ["", "### Reading QA Samples"]
    for qa in rec.get("reading_qa", []):
        lines.append(f"#### Q: {qa.get('question')}")
        lines.append(qa.get("answer", ""))
        lines.append("")

(out / "MORNING_REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
print("MORNING_REPORT_WRITTEN")
PYREP
echo "=== [DONE $(date '+%F %T')] Overnight pipeline finished cleanly ==="
