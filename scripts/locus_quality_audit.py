#!/usr/bin/env python3
"""Head-to-head real content & visual quality audit: Raw MiniCPM5-2B vs GRPO-v2 MiniCPM5-2B."""

from __future__ import annotations

import argparse
import gc
import json
import os
import random
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import openpyxl
import torch
from docx import Document
from peft import PeftModel
from pptx import Presentation
from transformers import AutoModelForCausalLM, AutoTokenizer

import locus_eval_holdout as ev
import locus_stage1_distill as s1
from bonsai_office.agent import deck, llm, planner_chart, planner_doc, planner_flow, planner_gen, planner_xlsx, router
from bonsai_office.gates.report import check_artifact

AUDIT_IDS = [
    "valv2::地方政府的金字招牌_丧失吸引力_72441bdf81__chart",
    "valv2::GDP增长5_2_2023年国民经济和社会发展统计公报发布_热点_经济频道_fef6940927__chart",
    "valv2::呼和浩特市公安局赛罕区分局向人民报告_通报工作举措与成效__呼和浩特市公安局_673da76cc8__docx",
    "valv2::中国餐饮数据_行业发展关键指标与市场趋势分析_99091e04e9__docx",
    "valv2::国研网-党政版_556a1d88c5__pptx",
    "valv2::合水镇2026年政府工作报告_257a368df5__pptx",
    "valv2::2026年三季度全国规模以上工业产能利用率为73_1_-_国家统计局_5cbb6e7b6a__xlsx",
    "valv2::世界技能大赛里的创新力量_--教育--人民网_b916fd7aa3__xlsx",
]

READ_MATERIAL = (
    "[[第1段]] 2026年第三季度华东区累计实现营业收入1840万元，同比增长14.5%，回款率达到88.2%；"
    "华南区实现营收1120万元，同比仅增长2.1%，受大客户预算收紧影响，回款周期由上季度的38天拉长至61天。\n"
    "[[第2段]] 供应商交付方面，核心模组厂A因产线搬迁导致9月交货延迟12天，直接造成华东区3笔总额约265万元的订单顺延至10月确认收入。\n"
    "[[第3段]] 费用与合规方面，第三季度渠道推广费用同比上升28.4%至310万元，但新增签约线索转化率较上半年下降3.8个百分点；"
    "此外，审计抽查发现华南区有2份总金额92万元的补充协议未走法务终审即先行盖章执行。"
)

READ_QUESTIONS = [
    "通读材料，找出最核心的 3 个风险点，并标出对应的原文依据。",
    "材料中提到的具体金额、比例和时间节点有哪些？逐条核对列出，不要编造。",
]


def _inspect_pptx(path: Path) -> dict[str, Any]:
    prs = Presentation(str(path))
    slides = []
    tbl_dims = []
    for idx, sl in enumerate(prs.slides, 1):
        texts, tables = [], []
        for sh in sl.shapes:
            if sh.has_text_frame:
                t = sh.text_frame.text.strip()
                if t:
                    texts.append(t)
            if sh.has_table:
                rows = [[c.text.strip() for c in r.cells] for r in sh.table.rows]
                tables.append(rows)
                tbl_dims.append(f"{len(rows)}x{len(rows[0]) if rows else 0}")
        slides.append({"slide": idx, "texts": texts, "tables": tables, "chars": sum(len(x) for x in texts)})
    return {"pages": len(prs.slides), "tables": len(tbl_dims), "table_dims": tbl_dims,
            "total_text_chars": sum(s["chars"] for s in slides), "slides": slides}


def _inspect_docx(path: Path) -> dict[str, Any]:
    doc = Document(str(path))
    paras = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
    tables = [[[c.text.strip() for c in r.cells] for r in t.rows] for t in doc.tables]
    return {"paragraphs": len(paras), "tables": len(tables),
            "table_dims": [f"{len(t)}x{len(t[0]) if t else 0}" for t in tables],
            "total_chars": sum(len(x) for x in paras), "sample_paras": paras[:18], "sample_tables": tables[:1]}


def _inspect_xlsx(path: Path) -> dict[str, Any]:
    wb = openpyxl.load_workbook(str(path), data_only=True)
    sheets = []
    for name in wb.sheetnames:
        ws = wb[name]
        rows = [[("" if v is None else str(v)) for v in row] for row in ws.iter_rows(values_only=True)]
        rows = [r for r in rows if any(c.strip() for c in r)]
        sheets.append({"name": name, "rows": len(rows), "cols": max((len(r) for r in rows), default=0), "preview": rows[:8]})
    return {"sheets": len(sheets), "sheet_details": sheets}


def _inspect_svg(path: Path) -> dict[str, Any]:
    svg = path.read_text(encoding="utf-8", errors="ignore")
    texts = re.findall(r"<text[^>]*>(.*?)</text>", svg, flags=re.S)
    rects = len(re.findall(r"<rect\b", svg))
    paths = len(re.findall(r"<path\b", svg))
    return {"bytes": len(svg.encode("utf-8")), "rects": rects, "paths": paths, "labels": [re.sub(r"<[^>]+>", "", t).strip() for t in texts][:25]}


def run_model_audit(tag: str, lora_dir: str, out_root: Path, holdout_map: dict[str, dict[str, Any]]) -> dict[str, Any]:
    base_model = os.environ.get("LOCUS_BASE_MODEL", "openbmb/MiniCPM5-2B")
    tok = AutoTokenizer.from_pretrained(base_model)
    model = AutoModelForCausalLM.from_pretrained(base_model, torch_dtype=torch.float16, device_map={"": 0})
    if lora_dir:
        model = PeftModel.from_pretrained(model, lora_dir).merge_and_unload()
    model.eval()
    orig_chat = llm.chat
    llm.chat = ev.make_hf_chat(model, tok, 1400)

    mdir = out_root / tag
    shutil.rmtree(mdir, ignore_errors=True)
    mdir.mkdir(parents=True, exist_ok=True)
    rec: dict[str, Any] = {"tag": tag, "holdout": [], "topics": [], "reading_qa": []}

    try:
        for tid in AUDIT_IDS:
            task = holdout_map[tid]
            wd = mdir / tid.split("::")[-1][:28]
            res = s1._execute_artifact(task, wd, None)
            dest = res.get("dest")
            info: dict[str, Any] = {"task_id": tid, "kind": task["kind"], "request": task["request"],
                                    "score": res["score"], "plan_obj": res.get("plan_obj")}
            if dest and Path(dest).is_file():
                p = Path(dest)
                if task["kind"] == "pptx":
                    info["inspect"] = _inspect_pptx(p)
                elif task["kind"] == "docx":
                    info["inspect"] = _inspect_docx(p)
                elif task["kind"] == "xlsx":
                    info["inspect"] = _inspect_xlsx(p)
                elif task["kind"] == "chart":
                    info["inspect"] = _inspect_svg(p)
                info["file"] = str(p)
            rec["holdout"].append(info)

        # Topic-only PPTX (6 pages) & DOCX (4 sections)
        td = mdir / "topic_pptx"
        td.mkdir(parents=True, exist_ok=True)
        brief_p = "围绕「2026年Q3华东区销售业绩复盘与Q4冲刺计划」做一份6页管理层汇报PPT"
        dp = planner_gen.draft_deck_from_topic(brief_p, 6)
        p_out = td / "topic_6p.pptx"
        deck.build_deck(dp, p_out)
        chk_p = planner_flow._check(p_out, "pptx", brief_p, td, 6, use_materials=False)
        rec["topics"].append({"kind": "pptx", "request": brief_p, "file": str(p_out), "plan": dp,
                              "inspect": _inspect_pptx(p_out), "check": {k: chk_p.get(k) for k in ("ok", "passed", "failed", "not_checked")}})

        td2 = mdir / "topic_docx"
        td2.mkdir(parents=True, exist_ok=True)
        brief_d = "围绕「企业本地AI办公助手试点上线与安全合规方案」写一份4节正式立项报告"
        dd = planner_doc.draft_doc_from_topic(brief_d, 4)
        d_out = td2 / "topic_4s.docx"
        planner_doc.build_doc(dd, d_out)
        chk_d = planner_flow._check(d_out, "docx", brief_d, td2, 0, use_materials=False)
        rec["topics"].append({"kind": "docx", "request": brief_d, "file": str(d_out), "plan": dd,
                              "inspect": _inspect_docx(d_out), "check": {k: chk_d.get(k) for k in ("ok", "passed", "failed", "not_checked")}})

        # Material Reading QA
        for q in READ_QUESTIONS:
            ans = llm.chat([
                {"role": "system", "content": router.READ_SYSTEM},
                {"role": "user", "content": f"材料内容：\n{READ_MATERIAL}\n\n问题：{q}"},
            ], temperature=0.1, max_tokens=700)
            rec["reading_qa"].append({"question": q, "answer": ans})
    finally:
        llm.chat = orig_chat
        del model
        gc.collect()
        torch.cuda.empty_cache()
    return rec


def main() -> int:
    ap = argparse.ArgumentParser(description="Real content & visual quality audit vs Raw MiniCPM5-2B.")
    ap.add_argument("--lora-dir", default=os.environ.get("LOCUS_LORA_DIR", ""))
    ap.add_argument("--tag", default="grpo_v2")
    ap.add_argument("--out-root", default=os.environ.get("LOCUS_AUDIT_OUT", "outputs/quality_audit"))
    ap.add_argument("--skip-raw", action="store_true")
    args = ap.parse_args()

    out_root = Path(args.out_root)
    out_root.mkdir(parents=True, exist_ok=True)
    _, held = s1._load_val_v2_split(random.Random(42))
    holdout_map = {t["task_id"]: t for t in held}

    raw_cache = Path(os.environ.get("LOCUS_RAW_AUDIT_CACHE", "outputs/quality_audit/audit_metrics.json"))
    raw_rec = None
    if args.skip_raw and raw_cache.is_file():
        cached = json.loads(raw_cache.read_text(encoding="utf-8"))
        if isinstance(cached, dict) and "raw" in cached:
            raw_rec = cached["raw"]
    if raw_rec is None:
        raw_rec = run_model_audit("raw", "", out_root, holdout_map)

    target_rec = run_model_audit(args.tag, args.lora_dir, out_root, holdout_map)

    # Render target holdout PPTX & topic PPTX slides to PNG
    rdir = out_root / "renders"
    shutil.rmtree(rdir, ignore_errors=True)
    rdir.mkdir(parents=True, exist_ok=True)
    for item in target_rec["holdout"] + target_rec["topics"]:
        if item["kind"] == "pptx" and item.get("file"):
            p = Path(item["file"])
            sub = rdir / p.parent.name
            sub.mkdir(parents=True, exist_ok=True)
            subprocess.run(["soffice", "--headless", "--convert-to", "pdf", "--outdir", str(sub), str(p)], check=False)
            pdf = sub / (p.stem + ".pdf")
            if pdf.is_file():
                subprocess.run(["pdftoppm", "-png", "-r", "120", str(pdf), str(sub / "slide")], check=False)

    (out_root / "audit_metrics.json").write_text(
        json.dumps({"raw": raw_rec, args.tag: target_rec}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # Build readable Markdown report
    lines = [f"# Locus 真实内容与视觉质量对比审计报告（Raw 2B vs {args.tag} 2B）", ""]
    lines.append("## 一、8 条留出集产物逐一对比")
    for r0, r1 in zip(raw_rec["holdout"], target_rec["holdout"]):
        lines.append(f"### [{r0['kind']}] `{r0['task_id'][-28:]}`")
        lines.append(f"- 请求：{r0['request']}")
        lines.append(f"- **Raw 2B**：all_gates={r0['score']['all_gates_ok']} reward={r0['score']['reward']} fails={r0['score']['failed_gates']}")
        lines.append(f"- **{args.tag}**：all_gates={r1['score']['all_gates_ok']} reward={r1['score']['reward']} fails={r1['score']['failed_gates']}")
        for lbl, rr in [("Raw", r0), (args.tag, r1)]:
            ins = rr.get("inspect") or {}
            if rr["kind"] == "chart":
                po = rr.get("plan_obj") or {}
                lines.append(f"  - {lbl} SVG: type={po.get('chart_type')} title={po.get('title')!r} cats={po.get('categories')} series={po.get('series')} (rects={ins.get('rects')})")
            elif rr["kind"] == "xlsx":
                lines.append(f"  - {lbl} XLSX: sheets={ins.get('sheets')} details={[(d['name'], d['rows'], d['cols'], d['preview'][:3]) for d in ins.get('sheet_details', [])]}")
            elif rr["kind"] == "docx":
                lines.append(f"  - {lbl} DOCX: paras={ins.get('paragraphs')} chars={ins.get('total_chars')} tables={ins.get('table_dims')} headings_sample={ins.get('sample_paras', [])[:6]}")
            elif rr["kind"] == "pptx":
                lines.append(f"  - {lbl} PPTX: pages={ins.get('pages')} chars={ins.get('total_text_chars')} tables={ins.get('table_dims')} slides={[(s['slide'], s['texts'][0] if s['texts'] else '', s['chars'], len(s['tables'])) for s in ins.get('slides', [])]}")
        lines.append("")

    lines.append("## 二、无材料主题起草对比（未进 GRPO 训练分布）")
    for t0, t1 in zip(raw_rec["topics"], target_rec["topics"]):
        lines.append(f"### [{t0['kind']}] {t0['request']}")
        for lbl, tt in [("Raw", t0), (args.tag, t1)]:
            ins = tt["inspect"]
            lines.append(f"- **{lbl}**: check={tt['check']} | stats={{k: ins[k] for k in ins if k not in ('slides','sample_paras','sample_tables')}}")
            if tt["kind"] == "pptx":
                for s in ins["slides"][:4]:
                    lines.append(f"  - 页{s['slide']} ({s['chars']}字): {' / '.join(s['texts'][:2])}")
            else:
                for p in ins["sample_paras"][:6]:
                    lines.append(f"  - {p[:100]}")
        lines.append("")

    lines.append("## 三、读材料找风险与数值核对（READ_SYSTEM）")
    for q0, q1 in zip(raw_rec["reading_qa"], target_rec["reading_qa"]):
        lines.append(f"### 问题：{q0['question']}")
        lines.append(f"**Raw 2B 回答：**\n{q0['answer']}\n")
        lines.append(f"**{args.tag} 2B 回答：**\n{q1['answer']}\n")

    (out_root / "quality_audit.md").write_text("\n".join(lines), encoding="utf-8")
    print("AUDIT_DONE_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
