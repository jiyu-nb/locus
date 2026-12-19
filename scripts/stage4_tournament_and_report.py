#!/usr/bin/env python3
"""Stage 4 three-way tournament, best_adapter selection, FINAL_REPORT.md & README.md updater."""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any


def _load_json(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _rank_entry(name: str, lora_path: str, eval_path: str) -> dict[str, Any]:
    ev = _load_json(eval_path)
    ov = ev["overall"]
    bk = ev["by_kind"]
    chart_ok = bk.get("chart", {}).get("all_gates_ok", 0)
    xlsx_ok = bk.get("xlsx", {}).get("all_gates_ok", 0)
    docx_ok = bk.get("docx", {}).get("all_gates_ok", 0)
    pptx_ok = bk.get("pptx", {}).get("all_gates_ok", 0)
    guard_ok = (
        ov.get("router_ok", 0) >= 13
        and ov.get("general_qa_ok", 0) == 6
        and chart_ok >= 11
        and xlsx_ok == 4
    )
    failures = [
        {
            "task_id": r["task_id"],
            "kind": r["kind"],
            "failed_gates": r.get("failed_gates") or r["score"].get("failed_gates") or [],
        }
        for r in ev.get("artifact_results", [])
        if not r["score"]["all_gates_ok"]
    ]
    return {
        "name": name,
        "lora_path": str(Path(lora_path).resolve()),
        "eval_path": str(Path(eval_path).resolve()),
        "guard_ok": guard_ok,
        "all_gates_ok": ov["all_gates_ok"],
        "all_gates_rate": ov["all_gates_rate"],
        "avg_reward": ov["avg_reward"],
        "router_ok": ov["router_ok"],
        "general_qa_ok": ov["general_qa_ok"],
        "chart_ok": chart_ok,
        "docx_ok": docx_ok,
        "pptx_ok": pptx_ok,
        "xlsx_ok": xlsx_ok,
        "by_kind": bk,
        "failures": failures,
        "sort_key": [int(guard_ok), ov["all_gates_ok"], pptx_ok, ov["avg_reward"]],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default=os.environ.get("LOCUS_STAGE4_OUT", "outputs/stage4-grpo-pptx"))
    ap.add_argument("--stage1-eval", default=os.environ.get("LOCUS_STAGE1_EVAL", "outputs/stage4-template-eval/eval_v3b_on_v2engine.json"))
    ap.add_argument("--stage1-diag", default=os.environ.get("LOCUS_STAGE1_DIAG", "outputs/stage4-template-eval/stage1_diagnosis.json"))
    ap.add_argument("--stage1-lora", default=os.environ.get("LOCUS_INIT_LORA", "outputs/stage3/best_adapter"))
    ap.add_argument("--step80-eval", required=True)
    ap.add_argument("--step80-lora", required=True)
    ap.add_argument("--step160-eval", required=True)
    ap.add_argument("--step160-lora", required=True)
    ap.add_argument("--best-diag", default="")
    ap.add_argument("--phase", choices=("select", "report"), required=True)
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    candidates = [
        _rank_entry("v3b_on_v2engine", args.stage1_lora, args.stage1_eval),
        _rank_entry("stage4_step_080", args.step80_lora, args.step80_eval),
        _rank_entry("stage4_step_160", args.step160_lora, args.step160_eval),
    ]
    ranked = sorted(candidates, key=lambda c: c["sort_key"], reverse=True)
    winner = ranked[0]

    if args.phase == "select":
        best_link = out_dir / "best_adapter"
        if best_link.is_symlink() or best_link.exists():
            best_link.unlink()
        os.symlink(winner["lora_path"], best_link)
        payload = {
            "selected_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "winner": winner,
            "ranking": ranked,
        }
        (out_dir / "best_checkpoint.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"[tournament] winner={winner['name']} ({winner['all_gates_ok']}/40, pptx={winner['pptx_ok']}/12, avg_reward={winner['avg_reward']:.4f}) -> {winner['lora_path']}")
        return 0

    # phase == "report"
    s1_diag = _load_json(args.stage1_diag)
    best_diag = _load_json(args.best_diag) if args.best_diag and Path(args.best_diag).is_file() else s1_diag

    lines = [
        f"# Locus Stage 4 PPTX-Focused GRPO Final Report ({time.strftime('%Y-%m-%d %H:%M:%S')})",
        "",
        "## 1. Three-Way Tournament Summary",
        "",
        "| Candidate | Guard OK | All Gates (/40) | Avg Reward | Chart (/12) | Docx (/12) | PPTX (/12) | XLSX (/4) | Router (/14) | QA (/6) |",
        "|---|:---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for c in ranked:
        mark = " **(Winner)**" if c["name"] == winner["name"] else ""
        lines.append(
            f"| `{c['name']}`{mark} | {'PASS' if c['guard_ok'] else 'FAIL'} | "
            f"{c['all_gates_ok']}/40 ({c['all_gates_rate']:.1%}) | {c['avg_reward']:.4f} | "
            f"{c['chart_ok']}/12 | {c['docx_ok']}/12 | {c['pptx_ok']}/12 | {c['xlsx_ok']}/4 | "
            f"{c['router_ok']}/14 | {c['general_qa_ok']}/6 |"
        )

    lines += [
        "",
        f"- **Champion Symlink**: `{out_dir / 'best_adapter'}` -> `{winner['lora_path']}`",
        "",
        "## 2. Model Diversity Comparison (Before vs After Stage 2)",
        "",
        f"- **Before (Stage 1 `v3b_on_v2engine`)**:",
        f"  - `theme_counts`: `{s1_diag['model_diversity']['theme_counts']}`",
        f"  - `template_id_counts`: `{s1_diag['model_diversity']['template_id_counts']}`",
        f"  - `layout_counts`: `{s1_diag['model_diversity']['layout_counts']}`",
        f"- **After (Champion `{winner['name']}`)**:",
        f"  - `theme_counts`: `{best_diag['model_diversity']['theme_counts']}`",
        f"  - `template_id_counts`: `{best_diag['model_diversity']['template_id_counts']}`",
        f"  - `layout_counts`: `{best_diag['model_diversity']['layout_counts']}`",
        "",
        "## 3. Render & Pixel Contrast Audit (Champion)",
        "",
        f"- `pptx_count`: `{best_diag['render_audit']['pptx_count']}`",
        f"- `lint_errors`: `{best_diag['render_audit']['lint_errors']}`",
        f"- `pptx_png_count`: `{best_diag['render_audit']['pptx_png_count']}`",
        f"- `pixel_contrast_failures`: `{best_diag['render_audit']['pixel_contrast_failures']}`",
        f"- Render PNG directory: `{out_dir / 'quality_audit' / 'renders'}`",
        "",
        "## 4. Remaining Failed Holdout Cases (Champion)",
        "",
    ]
    if winner["failures"]:
        for f in winner["failures"]:
            lines.append(f"- `{f['kind']}` `{f['task_id']}`: `{f['failed_gates']}`")
    else:
        lines.append("- None (40/40 passed!)")

    report_path = out_dir / "FINAL_REPORT.md"
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Update experiment summary README.md if configured
    readme = Path(os.environ.get("LOCUS_EXPERIMENTS_README", "outputs/README.md"))
    rtxt = readme.read_text(encoding="utf-8") if readme.is_file() else ""
    entry_header = "7. `stage4-template-eval/` & `stage4-grpo-pptx/`"
    block = (
        f"\n{entry_header}\n"
        f"   - Stage 1 zero-training eval on the upgraded 22-template PPTX engine: "
        f"`{s1_diag['overall']['all_gates_ok']}/40 ({s1_diag['overall']['all_gates_rate']:.1%})`, "
        f"`pptx={s1_diag['by_kind']['pptx']['all_gates_ok']}/12`, triggered Stage 2 PPTX-focused GRPO.\n"
        f"   - Stage 2 (`stage4-grpo-pptx`, 160 steps, `--pptx-focus --include-quality`, `G=6`, `lr=1.0e-5 -> 2.5e-6`): "
        f"champion `{winner['name']}` achieved **`{winner['all_gates_ok']}/40 ({winner['all_gates_rate']:.1%})`** "
        f"(`pptx={winner['pptx_ok']}/12`, `avg_reward={winner['avg_reward']:.4f}`, `router={winner['router_ok']}/14`, `qa={winner['general_qa_ok']}/6`).\n"
        f"   - Outputs: `best_adapter`, `best_checkpoint.json`, `quality_audit/`, `FINAL_REPORT.md`.\n"
    )
    if entry_header not in rtxt:
        readme.write_text(rtxt.rstrip() + "\n" + block, encoding="utf-8")
    print(f"[report] Wrote {report_path} and updated {readme}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
