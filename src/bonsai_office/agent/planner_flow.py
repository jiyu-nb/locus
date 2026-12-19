"""统一规划与生成：PPT / Word / Excel / SVG 图表四类产物全部收拢到常驻模型工作流。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import deck, llm, planner_chart, planner_xlsx
from .planner_doc import build_doc, draft_doc_from_topic, plan_doc
from .planner_gen import (PAGE_TARGET, capacity, content_chars, coverage,
                          draft_deck_from_topic, plan, strip_locators, to_deck_plan)
from .runtime import new_id

LABELS = {"pptx": "PPT", "docx": "Word 文档", "xlsx": "Excel 表格", "chart": "图表"}


def _cancel_evt(rt, sid: str):
    fn = getattr(rt, "cancel_event", None)
    return fn(sid) if callable(fn) else None


def _check_cancel(rt, sid: str) -> None:
    evt = _cancel_evt(rt, sid)
    if evt is not None and evt.is_set():
        raise llm.LLMCancelled("已停止生成")


def do_plan_generate(rt, sid: str, mid: str, text: str, decision: dict[str, Any],
                     file_ids: list[str]) -> None:
    session = rt.store.get(sid)
    kind = decision.get("kind") or "docx"
    raw_material, problems = rt._material_context(sid, session, text, file_ids, budget=12000)
    material = strip_locators(raw_material)
    requested = int(decision.get("pages") or 0)
    cancel_evt = _cancel_evt(rt, sid)

    generated_material = False
    if not material and problems:
        rt._add_block(sid, mid, {"type": "text",
                                 "text": "这些材料读取失败：\n" + "\n".join(f"- {item}" for item in problems)
                                         + "。请重新上传可读取的文件，我会按你的材料处理。"})
        return
    if not material:
        brief = str(decision.get("brief") or text).strip()
        rt._add_block(sid, mid, {"type": "text",
                                 "text": "我会先根据你给的主题起草内容，再制作文件。内容由本地模型生成，事实和表述需要你核对。"})
        if kind in ("pptx", "docx"):
            material = llm.chat([
                {"role": "system", "content": "你是中文办公内容撰稿人。围绕用户主题写一份结构清晰的内容要点草稿。"
                 "只写能作为正文的完整中文句子，分段组织，不要标题编号、不要伪造研究出处、实验数据或统计数字。"},
                {"role": "user", "content": brief},
            ], temperature=0.4, max_tokens=600, timeout=180, cancel_event=cancel_evt).strip()
            if not material:
                rt._add_block(sid, mid, {"type": "text", "text": "本地模型没有生成可用的草稿，请再试一次。"})
                return
        generated_material = True
        text = brief

    if problems:
        rt._add_block(sid, mid, {"type": "text",
                                 "text": "这些材料读不了，我只用读得到的那份：\n"
                                         + "\n".join(f"- {item}" for item in problems)})

    _check_cancel(rt, sid)
    if kind == "pptx":
        _pptx(rt, sid, mid, text, material, requested, generated_material=generated_material)
    elif kind == "docx":
        _docx(rt, sid, mid, text, material, requested, generated_material=generated_material)
    elif kind == "xlsx":
        _xlsx(rt, sid, mid, text, material, generated_material=generated_material)
    elif kind == "chart":
        _chart(rt, sid, mid, text, material, generated_material=generated_material)
    else:
        rt._add_block(sid, mid, {"type": "text",
                                 "text": f"暂不支持生成 {kind} 格式。目前支持 PPT、Word、Excel 与图表。"})


# --------------------------------------------------------------------------- pptx
def _pptx(rt, sid: str, mid: str, text: str, material: str, pages: int,
          *, generated_material: bool = False) -> None:
    specified_pages = pages
    target_pages = pages or 6
    cancel_evt = _cancel_evt(rt, sid)

    if generated_material:
        rt._add_block(sid, mid, {"type": "text",
                                 "text": f"好，我先按 {target_pages} 页主题大纲起草 PPT。"})
        step = rt._add_block(sid, mid, {"type": "activity", "label": "规划大纲与逐页起草",
                                        "state": "running", "detail": f"目标 {target_pages} 页"})
        prog = rt._add_block(sid, mid, {"type": "progress", "phase": "起草大纲", "items_total": target_pages,
                                        "items_done": 1, "detail": "", "log": ""})
        deck_plan = draft_deck_from_topic(text, target_pages, seed=material, cancel_event=cancel_evt)
        rt._patch(sid, mid, step, state="done", detail=f"已起草 {len(deck_plan['slides']) + 1} 页")
        short = ""
    else:
        supported = capacity(material) + 1
        body_pages = max(min(target_pages, supported) - 1, 1)
        if specified_pages and supported < target_pages:
            rt._add_block(sid, mid, {"type": "text",
                                     "text": f"这份材料按每页 {PAGE_TARGET} 字算撑不满 {target_pages} 页；我先按材料撑得住的页数排，做完按实际页数登记，不拿空话凑页。\n"
                                             f"要满 {target_pages} 页：补一份材料，或回我一句「加一页推断建议」，"
                                             f"我在结论页后面加一页、明确标注为推断。"})
        else:
            detail = f"按 {target_pages} 页编排" if specified_pages else "根据内容编排页数"
            rt._add_block(sid, mid, {"type": "text", "text": f"好，我来做 PPT，{detail}。"})

        step = rt._add_block(sid, mid, {"type": "activity", "label": "编排结构",
                                        "state": "running", "detail": ""})
        prog = rt._add_block(sid, mid, {"type": "progress", "phase": "编排结构", "items_total": target_pages,
                                        "items_done": 1, "detail": "", "log": ""})
        result = plan(material, text, body_pages)
        retried = False
        if result.get("pages") and len(result["pages"]) < body_pages and supported >= target_pages:
            retried = True
            again = plan(material, text + f"\n\n（硬要求：正文必须排满 {body_pages} 页，"
                                          f"材料里的整句够用，不要少排页。）", body_pages)
            if again.get("pages") and len(again["pages"]) > len(result["pages"]):
                result = again
        if not result.get("pages"):
            rt._patch(sid, mid, step, state="failed", detail="材料里没有可引用的整句")
            rt._add_block(sid, mid, {"type": "text",
                                     "text": "这份材料里没有可引用的整句（可能是纯表格或图片扫描件）。"
                                             "换一份有正文的文件，或直接把要点贴进对话。"})
            return
        used, total = coverage(result)
        rt._patch(sid, mid, step, state="done",
                  detail=f"用了 {used}/{total} 句材料原句" + ("（少排一页，重排过一次）" if retried else ""))
        deck_plan = to_deck_plan(result)
        short = ""

    _check_cancel(rt, sid)
    workdir = _workdir(rt, sid, material if not generated_material else "")
    dest = workdir / f"演示稿-{len(deck_plan['slides']) + 1}页.pptx"
    rt._patch(sid, mid, prog, phase="排版", items_total=len(deck_plan["slides"]) + 1, items_done=1)
    try:
        info = deck.build_deck(deck_plan, dest)
    except Exception as error:  # noqa: BLE001
        _fail(rt, sid, mid, step, "排版", error)
        return
    for index in range(1, info["pages"] + 1):
        rt._patch(sid, mid, prog, phase="排版", items_total=info["pages"],
                  items_done=index, detail=f"第 {index} 页")

    honored = not specified_pages or info["pages"] == specified_pages
    if not honored and not generated_material:
        short = (
            f"\n\n你要 {target_pages} 页，实际只做出 {info['pages']} 页："
            f"这份材料只够这么多有内容的页，我没有用空话凑数。"
            f"补材料我就能补齐；也可以回我一句「加一页推断建议」，我加一页并标注为推断。"
        )
    _finish(
        rt, sid, mid, step, prog, dest, "pptx", text, workdir, specified_pages,
        note=(f"模型起草：{text.strip()[:30]}" if generated_material else f"按材料写：{text.strip()[:30]}"),
        where=f"{info['pages']} 页", extra=short, actual_pages=info["pages"],
        generated_material=generated_material,
        stats={"pages": info["pages"]},
        changes_summary=f"新建 {info['pages']} 页 PPT" + ("（主题起草）" if generated_material else "（基于材料）"),
    )


# ---------------------------------------------------------------------------- docx
def _docx(rt, sid: str, mid: str, text: str, material: str, pages: int,
          *, generated_material: bool = False) -> None:
    cancel_evt = _cancel_evt(rt, sid)
    if generated_material:
        sections = 4
        rt._add_block(sid, mid, {"type": "text",
                                 "text": f"好，我按 {sections} 节结构为你起草 Word 文档。"})
        step = rt._add_block(sid, mid, {"type": "activity", "label": "规划目录与逐节起草",
                                        "state": "running", "detail": f"共 {sections} 节"})
        prog = rt._add_block(sid, mid, {"type": "progress", "phase": "起草正文", "items_total": sections,
                                        "items_done": 1, "detail": "", "log": ""})
        result = draft_doc_from_topic(text, sections, seed=material, cancel_event=cancel_evt)
    else:
        sections = max(2, min(6, content_chars(material) // 140 or 2))
        rt._add_block(sid, mid, {"type": "text",
                                 "text": f"好，我来写这份 Word（分 {sections} 节）：正文用材料原句，数字不改写。"})
        step = rt._add_block(sid, mid, {"type": "activity", "label": "编排章节",
                                        "state": "running", "detail": ""})
        prog = rt._add_block(sid, mid, {"type": "progress", "phase": "编排章节", "items_total": sections,
                                        "items_done": 1, "detail": "", "log": ""})
        result = plan_doc(material, text, sections)

    if not result.get("sections"):
        rt._patch(sid, mid, step, state="failed", detail="材料里没有可引用的整句")
        rt._add_block(sid, mid, {"type": "text",
                                 "text": "这份材料里没有可引用的整句（可能是纯表格或图片扫描件）。"
                                         "换一份有正文的文件，或直接把要点贴进对话。"})
        return
    rt._patch(sid, mid, step, state="done", detail=f"{len(result['sections'])} 节")

    _check_cancel(rt, sid)
    workdir = _workdir(rt, sid, material if not generated_material else "")
    dest = workdir / "报告.docx"
    try:
        info = build_doc(result, dest)
    except Exception as error:  # noqa: BLE001
        _fail(rt, sid, mid, step, "写作", error)
        return
    for index in range(1, info["sections"] + 1):
        rt._patch(sid, mid, prog, phase="写作", items_total=info["sections"],
                  items_done=index, detail=f"第 {index} 节")
    _finish(
        rt, sid, mid, step, prog, dest, "docx", text, workdir, 0,
        note=(f"模型起草：{text.strip()[:30]}" if generated_material else f"按材料写：{text.strip()[:30]}"),
        where=f"{info['sections']} 节", generated_material=generated_material,
        stats={"sections": info["sections"]},
        changes_summary=f"新建 {info['sections']} 节 Word 文档" + ("（主题起草）" if generated_material else "（基于材料）"),
    )


# ---------------------------------------------------------------------------- xlsx
def _xlsx(rt, sid: str, mid: str, text: str, material: str,
          *, generated_material: bool = False) -> None:
    cancel_evt = _cancel_evt(rt, sid)
    rt._add_block(sid, mid, {"type": "text",
                             "text": "好，我来整理成 Excel 工作簿。" + ("按材料数字原样填表。" if not generated_material else "")})
    step = rt._add_block(sid, mid, {"type": "activity", "label": "结构化整理表格",
                                    "state": "running", "detail": "提取表头与数值"})
    prog = rt._add_block(sid, mid, {"type": "progress", "phase": "整理数据", "items_total": 3,
                                    "items_done": 1, "detail": "", "log": ""})
    plan_data = planner_xlsx.plan_xlsx(material, text, generated_material=generated_material,
                                       cancel_event=cancel_evt)
    _check_cancel(rt, sid)
    if not plan_data.get("sheets"):
        rt._patch(sid, mid, step, state="failed", detail="未提取到可用表格数据")
        rt._add_block(sid, mid, {"type": "text",
                                 "text": "材料里没有找到能整理成表格的数据项。你可以直接贴几行数据，或明确说明要建什么表头。"})
        return

    workdir = _workdir(rt, sid, material if not generated_material else "")
    dest = workdir / "数据表.xlsx"
    rt._patch(sid, mid, prog, phase="写入工作簿", items_total=3, items_done=2, detail=dest.name)
    try:
        info = planner_xlsx.build_xlsx(plan_data, dest)
    except Exception as error:  # noqa: BLE001
        _fail(rt, sid, mid, step, "制表", error)
        return
    rt._patch(sid, mid, step, state="done", detail=f"{info['sheets']} 张表 · {info['rows']} 行")
    _finish(
        rt, sid, mid, step, prog, dest, "xlsx", text, workdir, 0,
        note=(f"模型起草：{text.strip()[:30]}" if generated_material else f"按材料制表：{text.strip()[:30]}"),
        where=f"{info['sheets']} 张表（共 {info['rows']} 行）",
        generated_material=generated_material,
        content_obj=info["sheet_content"],
        stats={"sheets": info["sheets"], "rows": info["rows"], "cols": info["cols"]},
        changes_summary=f"新建 Excel 工作簿（{info['sheets']} 张工作表，{info['rows']} 行数据）",
    )


# --------------------------------------------------------------------------- chart
def _chart(rt, sid: str, mid: str, text: str, material: str,
           *, generated_material: bool = False) -> None:
    cancel_evt = _cancel_evt(rt, sid)
    rt._add_block(sid, mid, {"type": "text",
                             "text": "好，我来提取数据并绘制 SVG 矢量图表。"})
    step = rt._add_block(sid, mid, {"type": "activity", "label": "提取绘图数据",
                                    "state": "running", "detail": ""})
    prog = rt._add_block(sid, mid, {"type": "progress", "phase": "绘制图表", "items_total": 3,
                                    "items_done": 1, "detail": "", "log": ""})
    plan_data = planner_chart.plan_chart(material, text, generated_material=generated_material,
                                         cancel_event=cancel_evt)
    _check_cancel(rt, sid)
    if not plan_data.get("series"):
        rt._patch(sid, mid, step, state="failed", detail="缺少可绘制的数值序列")
        rt._add_block(sid, mid, {"type": "text",
                                 "text": "没有从当前内容里提取出至少 2 个可绘图的数值点。请补充具体数字，或上传包含数据的文件。"})
        return

    workdir = _workdir(rt, sid, material if not generated_material else "")
    dest = workdir / "图表.svg"
    rt._patch(sid, mid, prog, phase="渲染 SVG", items_total=3, items_done=2, detail=dest.name)
    try:
        info = planner_chart.build_chart(plan_data, dest)
    except Exception as error:  # noqa: BLE001
        _fail(rt, sid, mid, step, "绘图", error)
        return
    kind_cn = {"bar": "柱状图", "line": "折线图", "pie": "饼图"}.get(info["chart_type"], info["chart_type"])
    rt._patch(sid, mid, step, state="done", detail=f"{kind_cn} · {info['point_count']} 个数据点")
    _finish(
        rt, sid, mid, step, prog, dest, "chart", text, workdir, 0,
        note=(f"模型起草：{text.strip()[:30]}" if generated_material else f"按材料绘图：{text.strip()[:30]}"),
        where=f"{kind_cn}（{info['point_count']} 个数据点）",
        generated_material=generated_material,
        content_obj=info["chart_content"],
        stats={"chart_type": info["chart_type"], "series": info["series_count"], "points": info["point_count"]},
        extra_record_fields={"chart_spec": info["spec"]},
        changes_summary=f"新建{kind_cn}「{info['title']}」（{info['point_count']} 个数据点）",
    )


# --------------------------------------------------------------------------- 公共
def _workdir(rt, sid: str, material: str) -> Path:
    workdir = rt.store.session_dir(sid) / "work" / new_id("p")
    if material:
        (workdir / "materials").mkdir(parents=True, exist_ok=True)
        (workdir / "materials" / "材料.txt").write_text(material, encoding="utf-8")
    else:
        workdir.mkdir(parents=True, exist_ok=True)
    return workdir


def _fail(rt, sid: str, mid: str, step: str, phase: str, error: Exception) -> None:
    rt._patch(sid, mid, step, state="failed", detail=str(error)[:80])
    rt._add_block(sid, mid, {"type": "text",
                             "text": f"{phase}失败：{type(error).__name__}: {error}\n材料没有被改动，可以换个说法再试。"})


def _finish(rt, sid: str, mid: str, step: str, prog: str, dest: Path, kind: str,
            request: str, workdir: Path, pages: int, *, note: str, where: str,
            extra: str = "", actual_pages: int = 0, generated_material: bool = False,
            content_obj: Any = None, stats: dict[str, Any] | None = None,
            changes_summary: str = "", extra_record_fields: dict[str, Any] | None = None) -> None:
    session = rt.store.get(sid)
    rt._patch(sid, mid, step, label="质检", state="running", detail="按门禁逐项检查")
    has_mat_dir = (workdir / "materials").is_dir() and not generated_material
    check = _check(dest, kind, request, workdir, pages, content_obj=content_obj,
                   use_materials=has_mat_dir)

    raw_fails = [str(name) for name in (check.get("failed") or [])]
    # 主题起草无外部材料：只要求结构/渲染/重复/占位等门禁不 fail；需要材料的门禁记为未核对
    if generated_material:
        fails = list(raw_fails)
        structural_ok = not raw_fails
        if "generated_content_unverified" not in fails:
            fails.append("generated_content_unverified")
        deliverable = False
        quality_mode = "draft"
        quality_status = "draft" if structural_ok else "failed"
    else:
        fails = list(raw_fails)
        deliverable = bool(check.get("ok"))
        quality_mode = "grounded"
        quality_status = "passed" if deliverable else ("not_run" if check.get("ok") is None else "failed")

    page_short = bool(extra) and bool(pages) and bool(actual_pages) and actual_pages != pages
    if page_short:
        deliverable = False
        quality_status = "failed"
        if "count_semantics" not in fails and "page_count" not in fails:
            fails.append("page_count")

    quality = {
        "deliverable": deliverable,
        "mode": quality_mode,
        "status": quality_status,
        "items": [{
            "id": f"{kind}-01", "kind": kind,
            "status": "done" if deliverable else "rejected",
            "deliverable": deliverable, "gate_fails": fails,
        }],
    }
    version = 1 + max([item.get("version", 0) for item in session.get("artifacts") or []
                       if item.get("kind") == kind] or [0])
    record = rt.store.add_artifact(sid, source_path=dest, name=dest.name, kind=kind,
                                   version=version, quality=quality, note=note)
    rt._add_block(sid, mid, {"type": "artifact", "artifact_id": record["id"],
                             "name": record["name"], "kind": kind, "version": record["version"]})
    updates: dict[str, Any] = {
        "gate_fails": fails,
        "gate_not_checked": [str(name) for name in (check.get("not_checked") or [])],
        "checks": check.get("results") or [],
        "quality_mode": quality_mode,
        "quality_status": quality_status,
        "stats": stats or {},
        "changes_summary": changes_summary or note,
    }
    if pages:
        updates["constraints"] = {"page_count": {"mode": "exact", "value": pages}}
        updates["actual_pages"] = actual_pages or None
    elif actual_pages:
        updates["actual_pages"] = actual_pages
    if extra_record_fields:
        updates.update(extra_record_fields)
    rt.store.update_artifact(sid, record["id"], **updates)

    if generated_material:
        other_failures = [name for name in fails if name != "generated_content_unverified"]
        detail = "模型起草，事实待核对" + ("；结构问题：" + "、".join(other_failures) if other_failures else "")
    else:
        detail = "通过" if deliverable else "未通过：" + "、".join(fails)
    rt._patch(sid, mid, step, label="质检", state="done", detail=detail)
    rt._patch(sid, mid, prog, phase="已完成", items_total=0, items_done=0, detail="")

    if generated_material:
        other_failures = [name for name in fails if name != "generated_content_unverified"]
        if other_failures:
            rt._add_block(sid, mid, {"type": "text",
                                     "text": f"文件已起草（{where}），但存在格式或结构问题：{'、'.join(other_failures)}。已在右侧保留，可以让我按你的要求继续改。"})
        else:
            rt._add_block(sid, mid, {"type": "text",
                                     "text": f"已起草完成（{where}），结构与格式检查通过。正文由本地模型生成，缺少原始材料核验，请在使用前核对事实与口径。"})
    elif deliverable or page_short:
        tail = ""
        if check.get("not_checked") and "需要额外输入才能判" not in extra:
            tail = ("（" + "、".join(check["not_checked"]) +
                    " 需要额外输入才能判，这次没判，我没有算作通过。）")
        if extra:
            text = (extra.strip() + tail +
                    f"\n\n{where}的成品在右侧，格式检查结果照实记录。"
                    "要改哪一页/哪一节直接说，这一版会留着。")
        else:
            passed = int(check.get("passed") or 0)
            skipped = check.get("not_checked") or []
            verdict = (f"{passed} 项通过" +
                       (f"、{len(skipped)} 项未检查（{'、'.join(skipped)}）" if skipped else ""))
            text = (f"做好了，{where}，质检 {verdict}。"
                    "要改哪里直接说，这一版会留着。")
        rt._add_block(sid, mid, {"type": "text", "text": text})
    else:
        detail_msg = "；".join(check.get("detail") or [])[:280]
        rt._add_block(sid, mid, {"type": "text",
                                 "text": "稿子写出来了，但没通过质检："
                                         + "、".join(check.get("failed") or ["（未知项）"])
                                         + (f"。原因：{detail_msg}" if detail_msg else "")
                                         + "。我先如实留着，等你说改哪里。"})


def _check(path: Path, kind: str, request: str, workdir: Path, pages: int,
           *, content_obj: Any = None, use_materials: bool = True) -> dict[str, Any]:
    try:
        from bonsai_office.gates.report import check_artifact
    except Exception as error:  # noqa: BLE001
        return {"ok": None, "error": f"门禁不可用：{error}", "results": []}
    kwargs: dict[str, Any] = {"path": str(path), "kind": kind, "request": request}
    if use_materials and (workdir / "materials").is_dir():
        kwargs["materials_dir"] = str(workdir / "materials")
    if content_obj is not None:
        kwargs["content"] = content_obj
    if pages:
        kwargs["constraints"] = {"page_count": {"mode": "exact", "value": pages,
                                                "source_span": f"{pages} 页"}}
    try:
        results = check_artifact(**kwargs)
    except TypeError:
        kwargs.pop("constraints", None)
        kwargs.pop("content", None)
        try:
            results = check_artifact(**kwargs)
        except Exception as error:  # noqa: BLE001
            return {"ok": None, "error": f"门禁执行失败：{error}", "results": []}
    except Exception as error:  # noqa: BLE001
        return {"ok": None, "error": f"门禁执行失败：{error}", "results": []}
    failed = [item for item in results if str(item.get("status")) == "fail"]
    skipped = [item for item in results if str(item.get("status")) == "not_checked"]
    total = len(results)
    compact = [
        {"name": str(item.get("name") or ""), "status": str(item.get("status") or ""),
         "detail": str(item.get("detail") or "")[:200]}
        for item in results
    ]
    return {"ok": not failed, "total": total,
            "passed": total - len(failed) - len(skipped),
            "failed": [str(item.get("name")) for item in failed],
            "not_checked": [str(item.get("name")) for item in skipped],
            "detail": [str(item.get("detail") or "")[:180] for item in failed],
            "results": compact}
