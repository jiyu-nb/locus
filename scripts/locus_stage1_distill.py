#!/usr/bin/env python3
"""Locus Stage-1 offline distillation & RLVR rejection-sampling runner (teacher -> SFT + trajectories)."""

from __future__ import annotations

import argparse
import collections
import contextlib
import hashlib
import json
import os
import random
import re
import shutil
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from bonsai_office.agent import deck, llm, planner_chart, planner_doc, planner_flow, planner_gen, planner_xlsx, router
from bonsai_office.gates.report import check_artifact

DEFAULT_MODEL_FALLBACK = os.environ.get("LOCUS_TEACHER_MODEL", "")
VAL_V2_PATH = Path(os.environ.get("LOCUS_VAL_PATH", "data/val_v2.jsonl"))
RAW_MATERIALS_DIR = Path(os.environ.get("LOCUS_RAW_MATERIALS_DIR", "data/raw_materials"))


def resolve_model(api_base: str) -> str:
    url = f"{api_base.rstrip('/')}/models"
    try:
        with urllib.request.urlopen(url, timeout=5.0) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        data = body.get("data") or []
        if data and isinstance(data[0], dict) and data[0].get("id"):
            return str(data[0]["id"])
    except Exception:  # noqa: BLE001
        pass
    return DEFAULT_MODEL_FALLBACK


def _extract_material_text(row: dict[str, Any]) -> str:
    mats = row.get("materials")
    if isinstance(mats, list) and mats:
        parts = []
        for m in mats:
            if isinstance(m, dict) and m.get("text"):
                parts.append(str(m["text"]).strip())
            elif isinstance(m, str) and m.strip():
                parts.append(m.strip())
        if parts:
            return "\n\n".join(parts)
    elif isinstance(mats, dict) and mats.get("text"):
        return str(mats["text"]).strip()
    return str(row.get("material") or "").strip()


def _load_val_v2_split(rng: random.Random) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    by_type: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    with VAL_V2_PATH.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            k = str(r.get("artifact_type") or "")
            if k not in ("pptx", "docx", "xlsx", "chart"):
                continue
            mat = _extract_material_text(r)
            if not mat:
                continue
            by_type[k].append({
                "task_id": f"valv2::{r.get('id')}",
                "source": "val_v2",
                "mode": "artifact",
                "kind": k,
                "request": str(r.get("request") or ""),
                "material": mat[:12000],
                "generated_material": False,
                "pages": int((r.get("constraints") or {}).get("page_count", {}).get("value") or 0),
                "revise": False,
            })
    quotas = {"chart": 12, "docx": 12, "pptx": 12, "xlsx": 4}
    holdout: list[dict[str, Any]] = []
    train: list[dict[str, Any]] = []
    for k, items in sorted(by_type.items()):
        items_sorted = sorted(items, key=lambda x: x["task_id"])
        rng.shuffle(items_sorted)
        q = min(quotas.get(k, 0), len(items_sorted))
        for item in items_sorted[:q]:
            item["split"] = "holdout"
            holdout.append(item)
        for item in items_sorted[q:]:
            item["split"] = "train"
            train.append(item)
    return train, holdout


def _build_raw_material_tasks(rng: random.Random) -> list[dict[str, Any]]:
    files = sorted(RAW_MATERIALS_DIR.rglob("*.txt"))
    rng.shuffle(files)
    pptx_prompts = [
        ("做一份 4 页精简汇报 PPT，突出核心结论与关键数据。", 4),
        ("把这份材料整理成 6 页汇报 PPT，事实和数字必须严格来自材料。", 6),
        ("基于这份材料制作一份 8 页深度汇报演示文稿，包含结论与建议页。", 8),
        ("帮我做成 5 页重点摘要 PPT，保留材料里的关键数字。", 5),
    ]
    docx_prompts = [
        ("把这份材料写成一份正式书面分析报告，4 节左右，关键数据不要改写。", 4),
        ("基于这份材料整理一份 5 节工作情况汇报文档，结构清晰、事实准确。", 5),
        ("帮我生成一份 6 节专业评估报告 Word 文档，重要指标与原文保持一致。", 6),
    ]
    xlsx_prompts = [
        "把材料中的关键指标、对比数值或清单整理成规范的 Excel 多列表格。",
        "提取这份材料里的核心统计数字和分项明细，做成一个结构清晰的 Excel 工作簿。",
        "将材料内涉及的各分项数据梳理成可核算的 Excel 表格，保留单位和口径。",
    ]
    chart_prompts = [
        "从材料中提取最有对比价值的一组数值，绘制成清晰的柱状图。",
        "把材料里体现变化趋势或分项对比的核心数据画成一张 SVG 折线图或柱状图。",
        "提取材料里的占比或结构分布数值，生成一张直观的饼图。",
    ]
    target_plan = [("pptx", 42), ("xlsx", 42), ("docx", 24), ("chart", 12)]
    tasks: list[dict[str, Any]] = []
    idx = 0
    for kind, count in target_plan:
        added = 0
        attempts = 0
        while added < count and attempts < len(files):
            p = files[idx % len(files)]
            idx += 1
            attempts += 1
            try:
                text = p.read_text(encoding="utf-8", errors="ignore").strip()
            except OSError:
                continue
            if len(text) < 700:
                continue
            has_nums = len(re.findall(r"\d+(?:\.\d+)?", text[:4000])) >= 4
            if kind in ("xlsx", "chart") and not has_nums:
                continue
            rel = str(p.relative_to(RAW_MATERIALS_DIR)).replace("\\", "/")
            hid = hashlib.sha1(f"{kind}:{rel}".encode()).hexdigest()[:10]
            pages = 0
            if kind == "pptx":
                req, pages = pptx_prompts[added % len(pptx_prompts)]
            elif kind == "docx":
                req, pages = docx_prompts[added % len(docx_prompts)]
            elif kind == "xlsx":
                req = xlsx_prompts[added % len(xlsx_prompts)]
            else:
                req = chart_prompts[added % len(chart_prompts)]
            tasks.append({
                "task_id": f"raw::{kind}::{hid}",
                "source": f"raw_materials/{rel}",
                "split": "train",
                "mode": "artifact",
                "kind": kind,
                "request": req,
                "material": text[:10000],
                "generated_material": False,
                "pages": pages,
                "revise": kind in ("xlsx", "chart") and (added % 2 == 0),
            })
            added += 1
    return tasks


def _build_topic_tasks() -> list[dict[str, Any]]:
    topics = [
        "企业 2026 Q3 经营业绩复盘与 Q4 增长策略",
        "制造业数字化车间 MES 上线项目立项评估",
        "B2B SaaS 客户续约率下滑原因诊断与挽留方案",
        "新能源汽车三电核心零部件供应链风险排查",
        "研发团队季度 OKR 与绩效考核落地实施办法",
        "年度营销预算分配与各渠道 ROI 追踪机制",
        "企业数据安全与个人信息合规自查整改方案",
        "AI 办公助手在财务与法务部门的试点推广规划",
        "华东与华南区域大客户渠道开拓协同方案",
        "电商大促仓储物流高峰弹性调度与降本计划",
        "工业软件新产品 2026 年度版本路线图评审",
        "员工入转调离全流程自动化 HR 服务体系升级",
        "企业差旅与日常行政费用精细化管控办法",
        "银行中小微企业信贷风控模型上线前合规评估",
        "医院门诊预约分诊流程数字化改造汇报",
        "校园智慧能耗监测与绿色低碳运营方案",
        "跨境电商海外仓备货周期与汇率波动对冲预案",
        "软件交付项目里程碑延期复盘与质量门禁强化",
        "零售连锁门店单店坪效提升与库存周转优化",
        "政企客户投标全流程知识库与合规审核清单",
    ]
    tasks: list[dict[str, Any]] = []
    for i, t in enumerate(topics):
        p_pages = [4, 6, 8, 6][i % 4]
        tasks.append({
            "task_id": f"topic::pptx::{i:02d}",
            "source": "topic_bank",
            "split": "train",
            "mode": "artifact",
            "kind": "pptx",
            "request": f"围绕「{t}」制作一份 {p_pages} 页主题汇报 PPT，结构完整、可直接用于管理层汇报。",
            "material": "",
            "generated_material": True,
            "pages": p_pages,
            "revise": False,
        })
        d_sec = [4, 5, 6, 4][i % 4]
        tasks.append({
            "task_id": f"topic::docx::{i:02d}",
            "source": "topic_bank",
            "split": "train",
            "mode": "artifact",
            "kind": "docx",
            "request": f"围绕「{t}」起草一份 {d_sec} 节正式专题工作方案与实施报告 Word 文档。",
            "material": "",
            "generated_material": True,
            "pages": d_sec,
            "revise": False,
        })
        tasks.append({
            "task_id": f"topic::xlsx::{i:02d}",
            "source": "topic_bank",
            "split": "train",
            "mode": "artifact",
            "kind": "xlsx",
            "request": f"围绕「{t}」设计一张用于日常推进跟踪与指标核算的结构化 Excel 模板工作簿。",
            "material": "",
            "generated_material": True,
            "pages": 0,
            "revise": i % 2 == 0,
        })
        ctype = ["柱状图", "折线图", "饼图"][i % 3]
        tasks.append({
            "task_id": f"topic::chart::{i:02d}",
            "source": "topic_bank",
            "split": "train",
            "mode": "artifact",
            "kind": "chart",
            "request": f"围绕「{t}」模拟一组合理参考对比指标，绘制一张清晰的{ctype}。",
            "material": "",
            "generated_material": True,
            "pages": 0,
            "revise": i % 2 == 1,
        })
    return tasks


def _build_router_tasks() -> list[dict[str, Any]]:
    cases = [
        ("帮我做一份 6 页季度经营复盘 PPT", False, [], "generate", "pptx", 6),
        ("把这份合同整理成 Word 书面风险报告，分 5 节", True, [], "generate", "docx", 0),
        ("把材料里的各月营收数字做成一张 Excel 表格", True, [], "generate", "xlsx", 0),
        ("把三个季度的毛利率画成一张折线图", True, [], "generate", "chart", 0),
        ("通读这份招标文件，找出最核心的 3 个风险并给出原文依据", True, [], "read", "", 0),
        ("材料里的净利润和同比增速分别是多少？", True, [], "read", "", 0),
        ("只改第 3 页标题为「核心行动计划」，其余页不动", True, [{"name": "演示稿.pptx", "kind": "pptx", "version": 1}], "revise", "pptx", 0),
        ("把柱状图改成折线图，并加上数据标签", True, [{"name": "图表.svg", "kind": "chart", "version": 1}], "revise", "chart", 0),
        ("在 Excel 表里新增一列环比增长率", True, [{"name": "数据表.xlsx", "kind": "xlsx", "version": 1}], "revise", "xlsx", 0),
        ("把第 2 节措辞再精简一点", True, [{"name": "报告.docx", "kind": "docx", "version": 1}], "revise", "docx", 0),
        ("帮我做一份 PPT", False, [], "clarify", "pptx", 0),
        ("帮我画张图表", False, [], "clarify", "chart", 0),
        ("同比增长率怎么计算？给个公式说明", False, [], "chat", "", 0),
        ("周报和月报在结构上有什么区别？", False, [], "chat", "", 0),
    ]
    tasks: list[dict[str, Any]] = []
    for rep in range(5):
        for idx, (txt, has_f, arts, act, k, pg) in enumerate(cases):
            files = [{"name": "参考材料.txt", "kind": "txt", "status": "ok", "chars": 3200}] if has_f else []
            tasks.append({
                "task_id": f"router::{rep}_{idx:02d}",
                "source": "router_bank",
                "split": "train",
                "mode": "router",
                "text": txt if rep == 0 else (txt + ("。" if rep % 2 else "，谢谢")),
                "files": files,
                "artifacts": arts,
                "expected": {"action": act, "kind": k, "pages": pg},
            })
    return tasks


_ORIG_CHAT = llm.chat
_ACTIVE_TRACE: list[dict[str, Any]] | None = None
_TEMP_OVERRIDE: float | None = None


def _recorded_chat(messages: list[dict[str, Any]], *, temperature: float = 0.4,
                   max_tokens: int = 1500, json_object: bool = False,
                   timeout: float = 180.0, cancel_event=None) -> str:
    temp = _TEMP_OVERRIDE if _TEMP_OVERRIDE is not None else temperature
    last_err: Exception | None = None
    for attempt in range(4):
        t0 = time.monotonic()
        try:
            raw = _ORIG_CHAT(messages, temperature=temp, max_tokens=max_tokens,
                             json_object=json_object, timeout=timeout, cancel_event=cancel_event)
            ms = int((time.monotonic() - t0) * 1000)
            json_ok = True
            if json_object:
                try:
                    llm.extract_json(raw)
                except Exception:  # noqa: BLE001
                    json_ok = False
            if _ACTIVE_TRACE is not None:
                _ACTIVE_TRACE.append({
                    "messages": messages,
                    "temperature": temp,
                    "max_tokens": max_tokens,
                    "json_object": json_object,
                    "raw_response": raw,
                    "json_ok": json_ok,
                    "latency_ms": ms,
                })
            time.sleep(0.2)
            return raw
        except llm.LLMCancelled:
            raise
        except Exception as err:  # noqa: BLE001
            last_err = err
            wait = min(30.0, 2.0 * (2 ** attempt))
            time.sleep(wait)
    if _ACTIVE_TRACE is not None:
        _ACTIVE_TRACE.append({
            "messages": messages,
            "temperature": temp,
            "max_tokens": max_tokens,
            "json_object": json_object,
            "raw_response": "",
            "json_ok": False,
            "error": str(last_err),
        })
    assert last_err is not None
    raise last_err


@contextlib.contextmanager
def _capture_calls(temp_override: float | None = None):
    global _ACTIVE_TRACE, _TEMP_OVERRIDE
    trace: list[dict[str, Any]] = []
    prev_trace, prev_temp = _ACTIVE_TRACE, _TEMP_OVERRIDE
    _ACTIVE_TRACE = trace
    _TEMP_OVERRIDE = temp_override
    try:
        yield trace
    finally:
        _ACTIVE_TRACE = prev_trace
        _TEMP_OVERRIDE = prev_temp


def _collect_plan_texts(kind: str, plan_obj: Any) -> list[str]:
    texts: list[str] = []
    if not isinstance(plan_obj, dict):
        return texts
    if kind == "pptx":
        for s in plan_obj.get("slides") or []:
            texts.append(str(s.get("heading") or ""))
            texts.extend(str(b) for b in (s.get("bullets") or []))
    elif kind == "docx":
        for s in plan_obj.get("sections") or []:
            texts.append(str(s.get("heading") or ""))
            if s.get("summary"):
                texts.append(str(s["summary"]))
            texts.extend(str(b) for b in (s.get("bullets") or []))
    elif kind == "xlsx":
        for sh in plan_obj.get("sheets") or []:
            texts.append(str(sh.get("name") or ""))
            for row in (sh.get("rows") or [])[:30]:
                texts.append(" ".join(str(c) for c in row))
    elif kind == "chart":
        texts.append(str(plan_obj.get("title") or ""))
        for sr in plan_obj.get("series") or []:
            texts.append(str(sr.get("name") or ""))
    return [t.strip() for t in texts if t and t.strip()]


def _repetition_penalty(texts: list[str]) -> float:
    if not texts:
        return 0.0
    joined = re.sub(r"\s+", "", "".join(texts))
    if len(joined) < 40:
        return 0.0
    grams = [joined[i:i + 6] for i in range(len(joined) - 5)]
    if not grams:
        return 0.0
    uniq_ratio = len(set(grams)) / len(grams)
    line_dup = 1.0 - (len(set(texts)) / max(len(texts), 1))
    pen = max(0.0, (0.55 - uniq_ratio) * 0.6) + max(0.0, (line_dup - 0.15) * 0.4)
    return round(min(0.3, pen), 4)


def _score_run(kind: str, trace: list[dict[str, Any]], check: dict[str, Any],
               exec_ok: bool, texts: list[str]) -> dict[str, Any]:
    format_ok = bool(trace) and all(bool(t.get("json_ok", True)) and bool(t.get("raw_response")) for t in trace)
    total = int(check.get("total") or 0)
    passed = int(check.get("passed") or 0)
    failed = list(check.get("failed") or [])
    denom = max(passed + len(failed), 1)
    gate_pass_rate = passed / denom if total > 0 else 0.0
    all_gates_ok = bool(check.get("ok") is True)
    rep_pen = _repetition_penalty(texts)
    reward = (
        0.15 * float(format_ok)
        + 0.15 * float(exec_ok)
        + 0.50 * gate_pass_rate
        + 0.20 * float(all_gates_ok)
        - rep_pen
    )
    return {
        "format_ok": format_ok,
        "exec_ok": exec_ok,
        "gate_pass_rate": round(gate_pass_rate, 4),
        "all_gates_ok": all_gates_ok,
        "repetition_penalty": rep_pen,
        "reward": round(reward, 4),
        "failed_gates": failed,
        "passed_gates": passed,
        "total_gates": total,
    }


def _execute_artifact(task: dict[str, Any], workdir: Path, temp_override: float | None) -> dict[str, Any]:
    kind = task["kind"]
    req = task["request"]
    mat = task["material"]
    gen_mat = bool(task["generated_material"])
    pages = int(task.get("pages") or 0)
    if not gen_mat and mat:
        (workdir / "materials").mkdir(parents=True, exist_ok=True)
        (workdir / "materials" / "材料.txt").write_text(mat, encoding="utf-8")
    else:
        workdir.mkdir(parents=True, exist_ok=True)

    exec_ok = False
    check: dict[str, Any] = {"ok": None, "passed": 0, "failed": [], "total": 0, "results": []}
    plan_obj: Any = {}
    content_obj: Any = None
    dest: Path | None = None
    texts: list[str] = []

    with _capture_calls(temp_override) as trace:
        try:
            if kind == "pptx":
                target_pages = pages or 6
                if gen_mat:
                    plan_obj = planner_gen.draft_deck_from_topic(req, target_pages, seed=mat)
                else:
                    supported = planner_gen.capacity(mat) + 1
                    body_pages = max(min(target_pages, supported) - 1, 1)
                    res = planner_gen.plan(mat, req, body_pages)
                    if res.get("pages"):
                        plan_obj = planner_gen.to_deck_plan(res)
                if plan_obj and plan_obj.get("slides"):
                    dest = workdir / f"演示稿-{len(plan_obj['slides']) + 1}页.pptx"
                    deck.build_deck(plan_obj, dest)
                    exec_ok = dest.is_file() and dest.stat().st_size > 0
                    texts = _collect_plan_texts("pptx", plan_obj)
            elif kind == "docx":
                sections = pages or (4 if gen_mat else max(2, min(6, planner_gen.content_chars(mat) // 140 or 2)))
                if gen_mat:
                    plan_obj = planner_doc.draft_doc_from_topic(req, sections, seed=mat)
                else:
                    plan_obj = planner_doc.plan_doc(mat, req, sections)
                if plan_obj and plan_obj.get("sections"):
                    dest = workdir / "报告.docx"
                    planner_doc.build_doc(plan_obj, dest)
                    exec_ok = dest.is_file() and dest.stat().st_size > 0
                    texts = _collect_plan_texts("docx", plan_obj)
            elif kind == "xlsx":
                plan_obj = planner_xlsx.plan_xlsx(mat, req, generated_material=gen_mat)
                if plan_obj and plan_obj.get("sheets"):
                    dest = workdir / "数据表.xlsx"
                    info = planner_xlsx.build_xlsx(plan_obj, dest)
                    content_obj = info.get("sheet_content")
                    exec_ok = dest.is_file() and dest.stat().st_size > 0
                    texts = _collect_plan_texts("xlsx", plan_obj)
            elif kind == "chart":
                plan_obj = planner_chart.plan_chart(mat, req, generated_material=gen_mat)
                if plan_obj and plan_obj.get("series"):
                    dest = workdir / "图表.svg"
                    info = planner_chart.build_chart(plan_obj, dest)
                    content_obj = info.get("chart_content")
                    exec_ok = dest.is_file() and dest.stat().st_size > 0
                    texts = _collect_plan_texts("chart", plan_obj)
        except Exception as err:  # noqa: BLE001
            trace.append({"error_stage": repr(err)})

    if exec_ok and dest is not None:
        check = planner_flow._check(dest, kind, req, workdir, pages if kind == "pptx" and not gen_mat else 0,
                                    content_obj=content_obj, use_materials=not gen_mat)
    score = _score_run(kind, trace, check, exec_ok, texts)
    return {"trace": trace, "check": check, "score": score, "plan_obj": plan_obj, "dest": dest}


def _should_accept(task: dict[str, Any], best: dict[str, Any]) -> bool:
    sc = best["score"]
    if not (sc["exec_ok"] and sc["format_ok"] and sc["repetition_penalty"] < 0.15):
        return False
    if sc["all_gates_ok"]:
        return True
    if task.get("generated_material"):
        bad = [f for f in sc["failed_gates"] if f != "generated_content_unverified"]
        return (not bad) or (sc["gate_pass_rate"] >= 0.85 and not any("placeholder" in b or "empty" in b for b in bad))
    return False


def _maybe_revise(task: dict[str, Any], best: dict[str, Any], workdir: Path) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    kind = task["kind"]
    if not task.get("revise") or not best["score"]["exec_ok"]:
        return None, []
    plan_obj = best.get("plan_obj") or {}
    rev_req = "新增一列「备注与重点说明」并按数值降序整理" if kind == "xlsx" else "改用更清晰的对比视角并在标题中补充关键结论"
    with _capture_calls(0.2) as trace:
        try:
            dest2 = workdir / ("数据表_v2.xlsx" if kind == "xlsx" else "图表_v2.svg")
            content_obj = None
            if kind == "xlsx":
                rev_plan = planner_xlsx.revise_xlsx_plan(plan_obj.get("sheets") or [], rev_req, task["material"], title=str(plan_obj.get("title") or "工作簿"))
                if rev_plan.get("sheets"):
                    info = planner_xlsx.build_xlsx(rev_plan, dest2)
                    content_obj = info.get("sheet_content")
            else:
                rev_plan = planner_chart.revise_chart_plan(plan_obj, rev_req, task["material"])
                if rev_plan.get("series"):
                    info = planner_chart.build_chart(rev_plan, dest2)
                    content_obj = info.get("chart_content")
            ok2 = dest2.is_file() and dest2.stat().st_size > 0
            chk2 = planner_flow._check(dest2, kind, rev_req, workdir, 0, content_obj=content_obj, use_materials=not task["generated_material"]) if ok2 else {"ok": False, "passed": 0, "failed": ["build_failed"], "total": 1}
            sc2 = _score_run(kind, trace, chk2, ok2, _collect_plan_texts(kind, rev_plan if ok2 else {}))
            accepted = sc2["exec_ok"] and sc2["format_ok"] and (sc2["all_gates_ok"] or (task["generated_material"] and sc2["gate_pass_rate"] >= 0.85))
            return {"request": rev_req, "score": sc2, "accepted": accepted}, trace if accepted else []
        except Exception as err:  # noqa: BLE001
            return {"request": rev_req, "error": str(err), "accepted": False}, []


def _write_summary(out_dir: Path, manifest: dict[str, Any], stats: dict[str, Any], start_ts: float) -> None:
    elapsed_m = round((time.time() - start_ts) / 60.0, 1)
    prog = {"updated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "elapsed_min": elapsed_m,
            "total_tasks": manifest["total_tasks"], **stats}
    (out_dir / "progress.json").write_text(json.dumps(prog, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        f"# Locus Stage 1 蒸馏报告 ({prog['updated_at']})",
        f"- 模型: `{manifest['model']}` (`{manifest['api_base']}`)",
        f"- 进度: {stats['done']}/{manifest['total_tasks']} (train={stats['train_done']}, holdout={stats['holdout_done']}) | 耗时 {elapsed_m} 分钟",
        f"- 接收 SFT 对话条数: **{stats['sft_turns']}** (任务接收率: {stats['train_accept_rate']:.1%})",
        "", "## 分类型表现",
    ]
    for k, d in sorted((stats.get("by_kind") or {}).items()):
        n = max(d["n"], 1)
        lines.append(f"- `{k}`: 完成 {d['n']}, accept {d['accepted']} ({d['accepted']/n:.1%}), avg_reward={d['reward_sum']/n:.3f}, avg_gate={d['gate_sum']/n:.3f}")
    (out_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api-base", default="http://127.0.0.1:8761/v1")
    ap.add_argument("--out-dir", default=os.environ.get("LOCUS_STAGE1_OUT", "outputs/stage1"))
    ap.add_argument("--max-attempts", type=int, default=3)
    ap.add_argument("--max-hours", type=float, default=9.5)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(42)
    val_train, val_holdout = _load_val_v2_split(rng)
    raw_train = _build_raw_material_tasks(rng)
    topic_train = _build_topic_tasks()
    router_train = _build_router_tasks()

    all_tasks = val_holdout + val_train + raw_train + topic_train + router_train
    by_split_kind = collections.Counter((t["split"], t["kind"] if t["mode"] == "artifact" else "router") for t in all_tasks)
    manifest = {
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "api_base": args.api_base,
        "model": DEFAULT_MODEL_FALLBACK if args.dry_run else resolve_model(args.api_base),
        "total_tasks": len(all_tasks),
        "counts": {f"{s}:{k}": v for (s, k), v in sorted(by_split_kind.items())},
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    with (out_dir / "eval_holdout_40.jsonl").open("w", encoding="utf-8") as hf:
        for h in val_holdout:
            hf.write(json.dumps({k: v for k, v in h.items() if k != "material"} | {"material_chars": len(h["material"])}, ensure_ascii=False) + "\n")

    print(f"[manifest] total={len(all_tasks)} breakdown={manifest['counts']}", flush=True)
    if args.dry_run:
        print("[dry-run] imports & manifest OK; 0 requests sent to LLM.", flush=True)
        return 0

    llm.configure(api_base=args.api_base, model=manifest["model"])
    llm.chat = _recorded_chat

    done_ids: set[str] = set()
    for p in (out_dir / "rollouts_all.jsonl", out_dir / "holdout_eval.jsonl"):
        if p.is_file():
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    with contextlib.suppress(Exception):
                        done_ids.add(json.loads(line)["task_id"])

    stats: dict[str, Any] = {
        "done": len(done_ids), "train_done": 0, "holdout_done": 0,
        "train_accepted": 0, "sft_turns": 0, "train_accept_rate": 0.0,
        "by_kind": {},
    }
    start_ts = time.time()
    temps = [None, 0.45, 0.65]
    tmp_root = Path(tempfile.mkdtemp(prefix="locus_s1_"))
    try:
        for task in all_tasks:
            if (time.time() - start_ts) / 3600.0 >= args.max_hours:
                print(f"[budget] reached max_hours={args.max_hours}, stopping gracefully.", flush=True)
                break
            tid = task["task_id"]
            if tid in done_ids:
                continue

            kind_key = task["kind"] if task["mode"] == "artifact" else "router"
            bucket = stats["by_kind"].setdefault(kind_key, {"n": 0, "accepted": 0, "reward_sum": 0.0, "gate_sum": 0.0})

            if task["mode"] == "router":
                with _capture_calls(None) as trace:
                    dec = router.route(task["text"], [], task["files"], task["artifacts"])
                exp = task["expected"]
                ok = dec.get("action") == exp["action"] and (not exp["kind"] or dec.get("kind") == exp["kind"]) and (not exp["pages"] or int(dec.get("pages") or 0) == exp["pages"])
                sc = {"format_ok": True, "exec_ok": True, "gate_pass_rate": 1.0 if ok else 0.0, "all_gates_ok": ok, "reward": 1.0 if ok else 0.0}
                rec = {"task_id": tid, "split": "train", "kind": "router", "decision": dec, "expected": exp, "score": sc, "accepted": ok}
                with (out_dir / "rollouts_all.jsonl").open("a", encoding="utf-8") as rf:
                    rf.write(json.dumps(rec, ensure_ascii=False) + "\n")
                if ok and trace:
                    with (out_dir / "sft_accepted.jsonl").open("a", encoding="utf-8") as sf:
                        for tr in trace:
                            if tr.get("raw_response"):
                                sf.write(json.dumps({"task_id": tid, "kind": "router", "split": "train", "reward": 1.0,
                                                     "messages": tr["messages"] + [{"role": "assistant", "content": tr["raw_response"]}]}, ensure_ascii=False) + "\n")
                                stats["sft_turns"] += 1
                stats["train_done"] += 1
                stats["train_accepted"] += int(ok)
                bucket["n"] += 1
                bucket["accepted"] += int(ok)
                bucket["reward_sum"] += sc["reward"]
                bucket["gate_sum"] += sc["gate_pass_rate"]
            else:
                attempts = []
                best = None
                workdir = tmp_root / hashlib.md5(tid.encode()).hexdigest()[:12]
                for att in range(args.max_attempts if task["split"] == "train" else 1):
                    att_dir = workdir / f"a{att}"
                    res = _execute_artifact(task, att_dir, temps[att % len(temps)])
                    attempts.append({"attempt": att, "score": res["score"], "check": res["check"], "n_calls": len(res["trace"])})
                    if best is None or res["score"]["reward"] > best["score"]["reward"]:
                        best = res
                    if res["score"]["all_gates_ok"] and res["score"]["repetition_penalty"] < 0.1:
                        break
                assert best is not None
                accepted = (task["split"] == "train") and _should_accept(task, best)
                rev_info, rev_trace = (None, [])
                if accepted:
                    rev_info, rev_trace = _maybe_revise(task, best, workdir / "rev")
                shutil.rmtree(workdir, ignore_errors=True)

                rec = {
                    "task_id": tid, "split": task["split"], "source": task["source"],
                    "kind": task["kind"], "generated_material": task["generated_material"],
                    "pages": task["pages"], "request": task["request"],
                    "score": best["score"], "check": best["check"],
                    "attempts": attempts, "accepted": accepted, "revise": rev_info,
                }
                out_file = out_dir / ("holdout_eval.jsonl" if task["split"] == "holdout" else "rollouts_all.jsonl")
                with out_file.open("a", encoding="utf-8") as rf:
                    rf.write(json.dumps(rec, ensure_ascii=False) + "\n")

                if accepted:
                    with (out_dir / "sft_accepted.jsonl").open("a", encoding="utf-8") as sf:
                        for tr in best["trace"] + rev_trace:
                            if tr.get("raw_response"):
                                sf.write(json.dumps({
                                    "task_id": tid, "kind": task["kind"], "split": "train",
                                    "reward": best["score"]["reward"],
                                    "messages": tr["messages"] + [{"role": "assistant", "content": tr["raw_response"]}],
                                }, ensure_ascii=False) + "\n")
                                stats["sft_turns"] += 1
                    stats["train_accepted"] += 1

                if task["split"] == "holdout":
                    stats["holdout_done"] += 1
                else:
                    stats["train_done"] += 1
                bucket["n"] += 1
                bucket["accepted"] += int(accepted)
                bucket["reward_sum"] += best["score"]["reward"]
                bucket["gate_sum"] += best["score"]["gate_pass_rate"]

            done_ids.add(tid)
            stats["done"] = len(done_ids)
            stats["train_accept_rate"] = stats["train_accepted"] / max(stats["train_done"], 1)
            print(f"[{stats['done']}/{len(all_tasks)}] {tid} ({task['split']}) reward={best['score']['reward'] if task['mode']=='artifact' else sc['reward']} accept={accepted if task['mode']=='artifact' else ok}", flush=True)
            if stats["done"] % 5 == 0:
                _write_summary(out_dir, manifest, stats, start_ts)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
        _write_summary(out_dir, manifest, stats, start_ts)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
