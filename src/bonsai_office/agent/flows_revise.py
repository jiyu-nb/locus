"""改稿：PPT/Word 定点改页或整稿重做，Excel/图表支持原地增量修订，保留全部历史版本。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from bonsai_office.orchestration.planner import page_count_satisfied, parse_page_count

from . import llm, planner_chart, planner_xlsx, revision
from .runtime import new_id

PICK_SYSTEM = """你在改一页演示稿。只输出 JSON：
{"picks":[1,4,6],"title":"这一页的标题"}
规则：
1. 只能从给定编号里选句子，不许改写、不许新写内容。
2. 按用户要求挑选：要几条就选几条，多余的删掉，缺的从候选里补。
3. 数字一律保持原样。"""

SENT_SPLIT = re.compile(r"(?<=[。！？；\n])")
META_LINE = re.compile(r"(编制|拟稿|日期|密级|版本号|文件编号|签发|审核人|作者)[:：]")
JUNK_HINT = ("密级", "内部资料", "版权所有", "免责声明")
META_TITLE = ("这一页", "本页", "这一节", "本节", "标题", "页面", "章节", "内容")


def _cancel_evt(rt, sid: str):
    fn = getattr(rt, "cancel_event", None)
    return fn(sid) if callable(fn) else None


def _page_text(path, kind: str, target: str) -> tuple[str, int, str]:
    if kind == "pptx":
        from pptx import Presentation

        from .revision import pick_slide

        prs = Presentation(str(path))
        if not len(prs.slides):
            return "", 0, ""
        index = pick_slide(prs, target)
        slide = prs.slides[index]
        parts: list[str] = []
        for shape in slide.shapes:
            if shape.has_text_frame and shape.text_frame.text.strip():
                parts.extend(revision._merge_fragments(shape.text_frame.text.splitlines()))
        title = ""
        for shape in slide.shapes:
            if shape.has_text_frame and revision._is_title(shape) and shape.text_frame.text.strip():
                title = shape.text_frame.text.strip()
                break
        return "\n".join(parts), index + 1, title
    from docx import Document

    document = Document(str(path))
    section = revision.pick_section(document, target)
    return ("\n".join(p.text for p in document.paragraphs if p.text.strip()), 1,
            (section or {}).get("heading", ""))


def _pool(rt, sid: str, session: dict[str, Any], page_text: str) -> list[str]:
    """候选句 = 这一页现有的句子 + 材料里的原句（去重，保留出现顺序）。"""
    pool: list[str] = []
    for chunk in SENT_SPLIT.split(page_text):
        text = chunk.strip()
        if len(text) < 8 or text in pool:
            continue
        if META_LINE.search(text) or any(hint in text for hint in JUNK_HINT):
            continue
        pool.append(text)
    for record in session.get("files") or []:
        if record.get("status") != "ok":
            continue
        result = rt._extract_for(sid, record)
        for block in result.blocks:
            if not block.text or block.text.startswith("["):
                continue
            for chunk in SENT_SPLIT.split(block.text):
                text = chunk.strip()
                if len(text) < 12 or text in pool:
                    continue
                if META_LINE.search(text) or any(hint in text for hint in JUNK_HINT):
                    continue
                pool.append(text)
    return pool[:60]


def _clean_title(text: str, target: str = "", instruction: str = "") -> str:
    title = re.sub(r"^(结论|总结)[:：]\s*", "", (text or "").strip())
    title = title.strip("「」“”\"' ")
    if not title or len(title) > 30:
        return ""
    if any(word in title for word in META_TITLE):
        return ""
    if target and (title in target or target in title):
        return ""
    if instruction and (title in instruction or instruction in title):
        return ""
    return title


def _title_from_target(target: str) -> str:
    title = (target or "").strip()
    for word in ("只改", "改成", "这一页", "这一节", "这一页的", "页", "节"):
        title = title.replace(word, "")
    return title.strip(" 「」“”")[:20]


def _title_only(instruction: str) -> str | None:
    """Recognize a bounded literal title edit without asking the model to rewrite the body."""
    match = re.fullmatch(
        r"\s*(?:请)?只(?:改|修改|替换)[^，。；\n]{0,24}?，?\s*(?:把)?(?:标题)?\s*(?:改成|改为|换成|换为)"
        r"\s*[“「\"]([^”」\"\n]{1,120})[”」\"]"
        r"(?:[，,；;。\s]+(?:保留(?:其他页和上一版|上一版|原版|其他页)|(?:其它|其他)(?:页|内容)不变))*[。！\s]*",
        instruction,
    )
    return (match.group(1).strip() or None) if match else None


def _revision_requirements(session: dict[str, Any], base: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Inherit requirements from this artifact's lineage, including older records."""
    lookup = {item["id"]: item for item in session.get("artifacts", [])}
    ancestor = base
    inherited = None
    seen: set[str] = set()
    while ancestor["id"] not in seen:
        seen.add(ancestor["id"])
        if inherited is None and isinstance(ancestor.get("constraints"), dict):
            inherited = dict(ancestor["constraints"])
        parent = lookup.get(ancestor.get("parent"))
        if parent is None:
            break
        ancestor = parent

    request = ""
    recent_user = ""
    for message in session.get("messages", []):
        if message.get("role") == "user" and message.get("status") not in {"queued", "unsent"}:
            recent_user = str(message.get("text") or "")
        if any(block.get("artifact_id") == ancestor["id"] for block in message.get("blocks", [])):
            request = recent_user
            break
    constraints = inherited or {}
    if base["kind"] == "pptx" and request:
        page_count = parse_page_count(request)
        if page_count:
            constraints["page_count"] = page_count
    return request, constraints


def _wanted_count(instruction: str) -> int:
    match = re.search(r"(\d+)\s*[条点项]", instruction or "")
    if match:
        return max(1, min(8, int(match.group(1))))
    chinese = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8}
    match = re.search(r"([一两二三四五六七八])\s*[条点项]", instruction or "")
    if match:
        return chinese[match.group(1)]
    return 0


def _session_material_text(rt, sid: str, session: dict[str, Any]) -> str:
    texts: list[str] = []
    for record in session.get("files") or []:
        if record.get("status") != "ok":
            continue
        result = rt._extract_for(sid, record)
        body = "\n".join(block.text for block in result.blocks if block.text)
        if body.strip():
            texts.append(body)
    return "\n\n".join(texts)


def _revise_xlsx(rt, sid: str, mid: str, text: str, base: dict[str, Any],
                 session: dict[str, Any], source: Path) -> None:
    cancel_evt = _cancel_evt(rt, sid)
    step = rt._add_block(sid, mid, {"type": "activity", "label": "修改 Excel 工作簿",
                                    "state": "running", "detail": f"{base['name']} v{base['version']}"})
    try:
        current = planner_xlsx.read_xlsx_spec(source)
        material_text = _session_material_text(rt, sid, session)
        updated = planner_xlsx.revise_xlsx_plan(
            current.get("sheets") or [], text, material_text,
            title=current.get("title") or base["name"], cancel_event=cancel_evt,
        )
        dest = rt.store.session_dir(sid) / "work" / new_id("rv") / base["name"]
        info = planner_xlsx.build_xlsx(updated, dest)
        materials = _materials_dir(rt, sid, session, dest)
        original_request, constraints = _revision_requirements(session, base)
        quality_request = f"{original_request}\n{text}" if original_request else text
        check = _check(dest, "xlsx", quality_request, constraints, materials_dir=materials,
                       content_obj=info["sheet_content"])
    except llm.LLMCancelled:
        rt._patch(sid, mid, step, state="failed", detail="已停止")
        raise
    except Exception as error:  # noqa: BLE001
        rt._patch(sid, mid, step, state="failed", detail=str(error)[:80])
        rt._add_block(sid, mid, {"type": "text",
                                 "text": f"改表失败：{type(error).__name__}: {error}\n原版未动，仍可使用。"})
        return

    is_draft = base.get("quality_mode") == "draft" and not materials
    fails = list(check.get("failed") or [])
    if is_draft:
        structural_ok = not fails
        if "generated_content_unverified" not in fails:
            fails.append("generated_content_unverified")
        deliverable = False
        q_mode, q_status = "draft", ("draft" if structural_ok else "failed")
    else:
        deliverable = bool(check.get("ok"))
        q_mode, q_status = "grounded", ("passed" if deliverable else "failed")

    quality = {"deliverable": deliverable, "mode": q_mode, "status": q_status, "items": [{
        "id": "xlsx-01", "kind": "xlsx", "status": "done" if deliverable else "rejected",
        "deliverable": deliverable, "gate_fails": fails,
        "gate_not_checked": check.get("not_checked") or [],
    }]}
    record = rt.store.add_artifact(
        sid, source_path=dest, name=base["name"], kind="xlsx",
        version=int(base.get("version", 1)) + 1, quality=quality,
        note=f"改表：{text.strip()[:40]}", parent=base["id"],
    )
    rt.store.update_artifact(
        sid, record["id"], constraints=constraints,
        gate_fails=fails, gate_not_checked=check.get("not_checked") or [],
        checks=check.get("results") or [], quality_mode=q_mode, quality_status=q_status,
        stats={"sheets": info["sheets"], "rows": info["rows"], "cols": info["cols"]},
        changes_summary=f"基于 v{base.get('version', 1)} 修改 Excel：{text.strip()[:50]}",
    )
    rt._patch(sid, mid, step, state="done", detail=f"v{record['version']} 已保存")
    rt._add_block(sid, mid, {"type": "artifact", "artifact_id": record["id"],
                             "name": record["name"], "kind": "xlsx", "version": record["version"]})
    rt._add_block(sid, mid, {
        "type": "text",
        "text": f"已生成 Excel v{record['version']}（{info['sheets']} 张表、{info['rows']} 行），原版 v{base.get('version', 1)} 已保留，可在右侧切换对比。",
    })


def _revise_chart(rt, sid: str, mid: str, text: str, base: dict[str, Any],
                  session: dict[str, Any], source: Path) -> None:
    cancel_evt = _cancel_evt(rt, sid)
    step = rt._add_block(sid, mid, {"type": "activity", "label": "更新 SVG 图表",
                                    "state": "running", "detail": f"{base['name']} v{base['version']}"})
    try:
        current_spec = dict(base.get("chart_spec") or {})
        material_text = _session_material_text(rt, sid, session)
        if not current_spec:
            current_spec = planner_chart.plan_chart(material_text, text,
                                                    generated_material=not material_text,
                                                    cancel_event=cancel_evt)
        else:
            current_spec = planner_chart.revise_chart_plan(
                current_spec, text, material_text, cancel_event=cancel_evt,
            )
        dest = rt.store.session_dir(sid) / "work" / new_id("rv") / base["name"]
        info = planner_chart.build_chart(current_spec, dest)
        materials = _materials_dir(rt, sid, session, dest)
        original_request, constraints = _revision_requirements(session, base)
        quality_request = f"{original_request}\n{text}" if original_request else text
        check = _check(dest, "chart", quality_request, constraints, materials_dir=materials,
                       content_obj=info["chart_content"])
    except llm.LLMCancelled:
        rt._patch(sid, mid, step, state="failed", detail="已停止")
        raise
    except Exception as error:  # noqa: BLE001
        rt._patch(sid, mid, step, state="failed", detail=str(error)[:80])
        rt._add_block(sid, mid, {"type": "text",
                                 "text": f"改图失败：{type(error).__name__}: {error}\n原版未动，仍可使用。"})
        return

    is_draft = base.get("quality_mode") == "draft" and not materials
    fails = list(check.get("failed") or [])
    if is_draft:
        structural_ok = not fails
        if "generated_content_unverified" not in fails:
            fails.append("generated_content_unverified")
        deliverable = False
        q_mode, q_status = "draft", ("draft" if structural_ok else "failed")
    else:
        deliverable = bool(check.get("ok"))
        q_mode, q_status = "grounded", ("passed" if deliverable else "failed")

    quality = {"deliverable": deliverable, "mode": q_mode, "status": q_status, "items": [{
        "id": "chart-01", "kind": "chart", "status": "done" if deliverable else "rejected",
        "deliverable": deliverable, "gate_fails": fails,
        "gate_not_checked": check.get("not_checked") or [],
    }]}
    record = rt.store.add_artifact(
        sid, source_path=dest, name=base["name"], kind="chart",
        version=int(base.get("version", 1)) + 1, quality=quality,
        note=f"改图：{text.strip()[:40]}", parent=base["id"],
    )
    rt.store.update_artifact(
        sid, record["id"], constraints=constraints,
        gate_fails=fails, gate_not_checked=check.get("not_checked") or [],
        checks=check.get("results") or [], quality_mode=q_mode, quality_status=q_status,
        chart_spec=info["spec"],
        stats={"chart_type": info["chart_type"], "series": info["series_count"], "points": info["point_count"]},
        changes_summary=f"基于 v{base.get('version', 1)} 修改图表：{text.strip()[:50]}",
    )
    rt._patch(sid, mid, step, state="done", detail=f"v{record['version']} 已保存")
    rt._add_block(sid, mid, {"type": "artifact", "artifact_id": record["id"],
                             "name": record["name"], "kind": "chart", "version": record["version"]})
    rt._add_block(sid, mid, {
        "type": "text",
        "text": f"已更新图表 v{record['version']}（{info['chart_type']}，{info['point_count']} 个数据点），v{base.get('version', 1)} 已保留，可在右侧对比预览。",
    })


def do_revise(rt, sid: str, mid: str, text: str, decision: dict[str, Any]) -> None:
    session = rt.store.get(sid)
    kind = decision.get("kind") or ""
    target = (decision.get("target") or "").strip()
    candidates = [item for item in session.get("artifacts") or [] if not kind or item["kind"] == kind]
    if not candidates:
        from .flows_gen import do_generate

        do_generate(rt, sid, mid, text, {"action": "generate", "kind": kind or "docx", "pages": 0,
                                         "brief": text, "target": "", "use_files": False}, [])
        return
    base = candidates[-1]
    source = rt.store.artifact_path(sid, base["id"])

    if base["kind"] == "xlsx":
        _revise_xlsx(rt, sid, mid, text, base, session, source)
        return
    if base["kind"] == "chart":
        _revise_chart(rt, sid, mid, text, base, session, source)
        return

    has_location = bool(re.search(r"第\s*[一二两三四五六七八九十\d]+\s*[页节]|最后一页|最后一节|结论页|封面|首页|标题", text))
    if not has_location:
        original_request, constraints = _revision_requirements(session, base)
        brief = (original_request + "\n用户要求修改：" + text).strip()
        if not original_request:
            rt._add_block(sid, mid, {"type": "text",
                                     "text": "我没有找到上一版的原始要求，请告诉我主题，我会保留现有版本并重做。"})
            return
        from .planner_flow import do_plan_generate

        req_pages = int((constraints.get("page_count") or {}).get("value") or 0) if base["kind"] == "pptx" else 0
        rt._add_block(sid, mid, {"type": "text",
                                 "text": "我会按你的要求重新组织整份内容，并保留上一版。"})
        do_plan_generate(rt, sid, mid, brief,
                         {"kind": base["kind"], "brief": brief, "pages": req_pages}, [])
        return

    original_request, constraints = _revision_requirements(session, base)
    quality_request = f"{original_request}\n{text}" if original_request else text
    literal_title = _title_only(text) if base["kind"] == "pptx" else None
    if literal_title:
        explicit_page = re.search(r"第\s*(\d+)\s*页|最后一页", text)
        if explicit_page:
            target = explicit_page.group(0)

    cancel_evt = _cancel_evt(rt, sid)
    step = rt._add_block(sid, mid, {"type": "activity", "label": "在这份文件上改",
                                    "state": "running", "detail": f"{base['name']} v{base['version']}"})
    pool: list[str] = []
    try:
        if literal_title:
            plan = {"title": literal_title, "title_only": True}
        else:
            page_text, page_no, info_old_title = _page_text(source, base["kind"], target)
            pool = _pool(rt, sid, session, page_text)
            listing = "\n".join(f"{index + 1}. {item}" for index, item in enumerate(pool))
            prompt = (
                f"这一页现在的文字：\n{page_text[:1200]}\n\n"
                f"候选句子（只能从这里选，编号有效）：\n{listing}\n\n"
                f"用户要求：{text}\n\n"
                f"这一页现在是「{decision.get('target') or '当前页'}」。"
            )
            raw = llm.chat([{"role": "system", "content": PICK_SYSTEM},
                            {"role": "user", "content": prompt}],
                           temperature=0.2, max_tokens=700, json_object=True, timeout=240,
                           cancel_event=cancel_evt)
            data = llm.extract_json(raw)
            picks = [int(item) for item in data.get("picks") or [] if str(item).isdigit()]
            bullets = [pool[index - 1] for index in picks if 1 <= index <= len(pool)][:6]
            if not bullets:
                rt._patch(sid, mid, step, state="failed", detail="没有选到可用句子")
                rt._add_block(sid, mid, {"type": "text",
                                         "text": "这一版没改成：模型没有选出可用句子。原文件没有被动过。"})
                return

            def weight(items: list[str]) -> int:
                try:
                    from bonsai_office.gates.content_amount import count_content_chars

                    return count_content_chars("".join(items))
                except Exception:  # noqa: BLE001
                    return sum(len(item) for item in items)

            def normalize(line: str) -> str:
                line = re.sub(r"^[·•\-]\s*", "", line).strip()
                line = re.sub(r"^(结论|总结)[:：]\s*", "", line)
                return line.strip()

            cleaned: list[str] = []
            for item in bullets:
                line = normalize(item)
                if line and line not in cleaned:
                    cleaned.append(line)

            wanted = _wanted_count(text)
            if wanted and len(cleaned) > wanted:
                cleaned = sorted(cleaned, key=weight, reverse=True)[:wanted]
            spare = [item for item in (normalize(entry) for entry in pool)
                     if item and item not in cleaned]
            if wanted:
                for index in range(len(cleaned)):
                    while weight(cleaned) < max(130, 150 - 20 * len(cleaned)) and spare:
                        cleaned[index] = cleaned[index].rstrip("。") + "。" + spare.pop(0)
                        if weight(cleaned) >= 130:
                            break
            else:
                for item in spare:
                    if weight(cleaned) >= 150 or len(cleaned) >= 6:
                        break
                    cleaned.append(item)

            title = _clean_title(str(data.get("title") or ""), target, text) or None
            if title is None:
                old_title = (info_old_title or "").strip()
                if not old_title or any(word in old_title for word in META_TITLE):
                    title = _title_from_target(target)
            plan = {"title": title or "", "bullets": cleaned}

        dest = rt.store.session_dir(sid) / "work" / new_id("rv") / base["name"]
        if base["kind"] == "pptx":
            info = revision.revise_pptx(source, dest, target, plan)
            where = f"第 {info['slide']} 页（共 {info['slides_total']} 页）"
            pages_total = info["slides_total"]
        else:
            info = revision.revise_docx(source, dest, target, plan)
            where = f"「{info.get('section') or target or '最后一节'}」这一节"
            pages_total = 0
        materials = _materials_dir(rt, sid, session, dest)
        check = _check(dest, base["kind"], quality_request, constraints, materials_dir=materials)
        for _attempt in range(0 if literal_title else 2):
            if "content_amount" not in (check.get("failed") or []):
                break
            for item in pool:
                if item in plan["bullets"]:
                    continue
                plan["bullets"].append(item)
                if sum(len(b) for b in plan["bullets"]) >= 320 or len(plan["bullets"]) >= 6:
                    break
            if base["kind"] == "pptx":
                info = revision.revise_pptx(source, dest, target, plan)
            else:
                info = revision.revise_docx(source, dest, target, plan)
            check = _check(dest, base["kind"], quality_request, constraints, materials_dir=materials)
    except llm.LLMCancelled:
        rt._patch(sid, mid, step, state="failed", detail="已停止")
        raise
    except Exception as error:  # noqa: BLE001
        rt._patch(sid, mid, step, state="failed", detail=str(error)[:80])
        rt._add_block(sid, mid, {"type": "text",
                                 "text": f"改稿失败：{type(error).__name__}: {error}\n这份文件没有改动，原版仍可用。"})
        return

    restored = [str(item) for item in (info.get("restored") or [])]
    is_draft = base.get("quality_mode") == "draft" and not materials
    fails = list(check.get("failed") or [])
    if is_draft:
        structural_ok = not fails
        if "generated_content_unverified" not in fails:
            fails.append("generated_content_unverified")
        deliverable = False
        q_mode, q_status = "draft", ("draft" if structural_ok else "failed")
    else:
        deliverable = bool(check.get("ok"))
        q_mode, q_status = "grounded", ("passed" if deliverable else "failed")

    quality = {"deliverable": deliverable, "mode": q_mode, "status": q_status, "items": [{
        "id": f"{base['kind']}-01", "kind": base["kind"],
        "status": "done" if deliverable else "rejected",
        "deliverable": deliverable, "gate_fails": fails,
        "gate_not_checked": check.get("not_checked") or [],
    }]}
    record = rt.store.add_artifact(sid, source_path=dest, name=base["name"], kind=base["kind"],
                                   version=int(base.get("version", 1)) + 1, quality=quality,
                                   note=f"改{where}：{text.strip()[:40]}", parent=base["id"])
    changed = f"已把{where}的标题改为「{literal_title}」" if literal_title else f"已改{where}"
    rt.store.update_artifact(
        sid, record["id"], constraints=constraints,
        actual_pages=pages_total if base["kind"] == "pptx" else None,
        gate_fails=fails,
        gate_not_checked=check.get("not_checked") or [],
        checks=check.get("results") or [],
        quality_mode=q_mode,
        quality_status=q_status,
        stats={"pages": pages_total} if base["kind"] == "pptx" else {},
        changes_summary=f"{changed}（基于 v{base.get('version', 1)}，其余部分未动）",
    )
    rt._patch(sid, mid, step, state="done", detail=f"已改{where}")
    rt._add_block(sid, mid, {"type": "artifact", "artifact_id": record["id"],
                             "name": record["name"], "kind": record["kind"],
                             "version": record["version"]})

    if is_draft and q_status == "draft":
        gate_note = "结构与格式检查通过（模型草稿）"
    elif deliverable:
        gate_note = "内容与格式检查通过"
    else:
        problems = (check.get("failed") or []) + (check.get("blocked") or [])
        gate_note = "暂不可交付：" + ("、".join(problems) or check.get("error", "无法确认质检结果"))
    untouched = "其他页未改动" if base["kind"] == "pptx" else "其他节未改动"
    keep_note = ""
    if restored:
        keep_note = f"为保留原有数字，这次保留了 {len(restored)} 句原文。"
    page_requirement = constraints.get("page_count")
    pages_note = ""
    if base["kind"] == "pptx" and page_requirement:
        satisfied, reason = page_count_satisfied(page_requirement, pages_total)
        if not satisfied:
            pages_note = f"页数仍不符合原要求：{reason}。"
    rt._add_block(sid, mid, {
        "type": "text",
        "text": (f"{changed}，{untouched}。{gate_note}。{keep_note}{pages_note}"
                 f"v{base.get('version', 1)} 和 v{record['version']} 都在，右侧可以对比和下载。"),
    })


def _materials_dir(rt, sid: str, session: dict[str, Any], near: Any) -> str | None:
    texts: list[str] = []
    for record in session.get("files") or []:
        if record.get("status") != "ok":
            continue
        result = rt._extract_for(sid, record)
        body = "\n".join(block.text for block in result.blocks if block.text)
        if body.strip():
            texts.append(body)
    if not texts:
        return None
    folder = Path(near).parent / "materials"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "材料.txt").write_text("\n".join(texts), encoding="utf-8")
    return str(folder)


def _check(path: Path, kind: str, request: str, constraints: dict[str, Any],
           materials_dir: str | None = None, content_obj: Any = None) -> dict[str, Any]:
    try:
        from bonsai_office.gates.report import check_artifact, is_deliverable, is_excluded_from_conjunction

        kwargs: dict[str, Any] = {"path": path, "kind": kind, "request": request,
                                  "constraints": constraints, "materials_dir": materials_dir}
        if content_obj is not None:
            kwargs["content"] = content_obj
        results = check_artifact(**kwargs)
    except Exception as error:  # noqa: BLE001
        return {"ok": False, "error": f"质检执行失败：{error}", "results": []}

    failed = [item["name"] for item in results if item.get("status") == "fail"]
    skipped = [item for item in results if item.get("status") == "not_checked"]
    compact = [
        {"name": str(item.get("name") or ""), "status": str(item.get("status") or ""),
         "detail": str(item.get("detail") or "")[:200]}
        for item in results
    ]
    return {
        "ok": is_deliverable(results, kind=kind),
        "failed": failed,
        "not_checked": [item["name"] for item in skipped],
        "blocked": [item["name"] for item in skipped if not is_excluded_from_conjunction(item, kind=kind)],
        "results": compact,
    }
