"""生成与改稿：调用既有办公引擎，进度可见、中途可插话、产物按版本保存。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from . import router
from .jobs import GenerationJob
from .runtime import new_id

KIND_LABEL = {"pptx": "PPT", "docx": "Word 文档", "xlsx": "Excel 表格", "chart": "图表"}


def engine_key(rt) -> str:
    return str(rt.settings.get("engine_key") or os.environ.get("BONSAI_ENGINE_KEY") or "")


def assets_root(rt) -> str:
    return str(rt.settings.get("assets_root") or os.environ.get("BONSAI_ASSETS_ROOT") or "")


def build_brief(decision: dict[str, Any], text: str) -> str:
    kind = decision.get("kind") or "docx"
    pages = int(decision.get("pages") or 0)
    lines = [f"输出类型：{KIND_LABEL.get(kind, kind)}。"]
    if pages and kind in ("pptx", "docx"):
        lines.append(f"页数：{pages} 页。")
    lines.append("材料中出现的数字、比例、金额必须原样保留，不得改写、四舍五入或省略。")
    body = (decision.get("brief") or text).strip()
    lines.append(body)
    if text.strip() and text.strip() != body:
        lines.append(f"用户原话：{text.strip()}")
    return "\n".join(lines)


def collect_materials(rt, sid: str, session: dict[str, Any], file_ids: list[str]) -> list[tuple[str, Path]]:
    records = session.get("files") or []
    chosen = [item for item in records if not file_ids or item["id"] in file_ids]
    return [(item["name"], rt.store.file_path(sid, item["id"]))
            for item in chosen if item.get("status") == "ok"]


def summarize(report: dict[str, Any]) -> dict[str, Any]:
    items = []
    for item in report.get("items") or []:
        detail = item.get("detail")
        items.append({
            "id": item.get("id"), "kind": item.get("kind"), "status": item.get("status"),
            "deliverable": item.get("deliverable"),
            "gate_fails": [str(name) for name in (item.get("gate_fails") or [])],
            "detail": (detail if isinstance(detail, str) else "；".join(detail or []))[:600],
        })
    # 引擎 CLI 的实际报告 schema（version 1.1.0）是 artifacts[].checks[]，不是 items[]。
    # 只按 items 解析会把「门禁跑过且拒交」误读成「门禁没跑」（2026-11-21 实测抓到）。
    for art in report.get("artifacts") or []:
        checks = art.get("checks") or []
        fails = [str(c.get("name")) for c in checks if c.get("status") == "fail"]
        pending = [str(c.get("name")) for c in checks if c.get("status") == "not_checked"]
        hints = [f"{c.get('name')} {c.get('status')}：{c.get('detail')}"
                 for c in checks if c.get("status") in ("fail", "not_checked")]
        items.append({
            "id": art.get("checklist_item_id") or art.get("id"),
            "kind": art.get("kind"),
            "status": "done" if art.get("deliverable") and not fails else "rejected",
            "deliverable": bool(art.get("deliverable")),
            "gate_fails": fails,
            "gate_not_checked": pending,
            "detail": "；".join(hints)[:600],
        })
    return {"deliverable": bool(report.get("deliverable")), "items": items}


def do_generate(rt, sid: str, mid: str, text: str, decision: dict[str, Any],
                file_ids: list[str]) -> None:
    kind = decision.get("kind") or "docx"
    mode = str(rt.settings.get("generator") or "planner")
    if mode != "engine" and kind in ("pptx", "docx", "xlsx", "chart"):
        from . import planner_flow

        planner_flow.do_plan_generate(rt, sid, mid, text, decision, file_ids)
        return
    session = rt.store.get(sid)
    materials = collect_materials(rt, sid, session, file_ids)
    brief = build_brief(decision, text)

    rt._add_block(sid, mid, {"type": "text",
                            "text": f"好，我来做一份{KIND_LABEL.get(kind, kind)}。" +
                                    (f"用上 {len(materials)} 份材料。" if materials else "")})
    activity = rt._add_block(sid, mid, {"type": "activity", "label": "调用办公生成引擎",
                                        "state": "running", "detail": ""})
    prog = rt._add_block(sid, mid, {"type": "progress", "phase": "准备材料", "items_total": 0,
                                    "items_done": 0, "detail": "", "log": ""})

    entry = rt._jobs[sid]

    def emit(etype: str, **data: Any) -> None:
        if etype != "progress":
            return
        rt._patch(sid, mid, prog, **data)

    job = GenerationJob(
        job_id=new_id("j"), sid=sid, kind=kind, brief=brief,
        workdir=rt.store.session_dir(sid) / "work" / new_id("w"),
        repo_root=rt.repo_root, python=rt.python,
        engine_key=engine_key(rt), assets_root=assets_root(rt), materials=materials,
    )
    entry["job"] = job
    rt._publish(sid, "job", session_id=sid, job_id=job.job_id, state="running")
    result = job.run(emit)
    entry["job"] = None

    rt._publish(sid, "job", session_id=sid, job_id="", state="idle")
    rt._patch(sid, mid, activity, state="done" if result.get("exit_code") == 0 else "failed",
              detail=result.get("message", ""))
    rt._patch(sid, mid, prog, phase="已完成", log=result.get("log_tail", ""))

    if result.get("cancelled"):
        rt._add_block(sid, mid, {"type": "text", "text": "已停止。这一版没有登记为成品。"})
        return

    code = result.get("exit_code")
    raw_report = result.get("report") or {}
    all_checks = [c for art in (raw_report.get("artifacts") or [])
                  for c in (art.get("checks") or [])]
    passed_n = sum(1 for c in all_checks if str(c.get("status")) == "pass")
    pending_n = [str(c.get("name")) for c in all_checks if str(c.get("status")) == "not_checked"]
    if all_checks:
        verdict = (f"质检 {passed_n} 项通过" +
                   (f"、{len(pending_n)} 项未检查（{'、'.join(pending_n)}）" if pending_n else "")
                   + "。")
    else:
        verdict = "质检结果照实记录。"
    quality = summarize(raw_report)
    # 门禁是否真的跑过：没有 quality-report.json 时 items 为空。
    # 这时不能说「质量检查全部通过」，必须如实标「门禁未运行」并给一个可判的 gate 名。
    gates_not_run = not quality.get("items")
    if gates_not_run:
        quality = {"deliverable": False, "gates": "not_run", "items": [{
            "id": f"{kind}-01", "kind": kind, "status": "rejected",
            "deliverable": False, "gate_fails": ["gates_not_run"], "detail": ""}]}
    artifacts = result.get("artifacts") or []
    if not artifacts:
        rt._add_block(sid, mid, {
            "type": "text",
            "text": f"没能生成文件（{result.get('message')}）。\n\n日志最后几行：\n"
                    + (result.get("log_tail") or "（空）")
                    + "\n\n下一步：确认材料够读（正文 120 字以上或含数字），或换个更具体的说法再试。",
        })
        return

    session = rt.store.get(sid)
    base = 1 + max([item.get("version", 0) for item in session["artifacts"] if item.get("kind") == kind] or [0])
    names: list[str] = []
    records: list[dict[str, Any]] = []
    for offset, item in enumerate(artifacts):
        record = rt.store.add_artifact(
            sid, source_path=item["path"], name=item["name"], kind=item["kind"],
            version=base + offset, job_id=job.job_id, quality=quality,
            note=f"由「{text.strip()[:30]}」生成",
        )
        names.append(record["name"])
        records.append(record)
        rt._add_block(sid, mid, {"type": "artifact", "artifact_id": record["id"],
                                 "name": record["name"], "kind": record["kind"],
                                 "version": record["version"]})

    # 引擎路径的页数诚实性：CLI 只把页数写进文本，退出码 0 不等于「做到了 N 页」。
    # 产物落盘后按实际页数复核：约束与实测页数都写进产物记录（证据），对不上就降级交付状态。
    requested = int(decision.get("pages") or 0)
    actual_pages = None
    # 页数记录与退出码解耦：exit != 0 时也按产物实测页数记账，否则退出码一挂就没有页数证据。
    if requested and kind == "pptx" and artifacts:
        try:
            from pptx import Presentation

            actual_pages = len(Presentation(str(artifacts[0]["path"])).slides)
        except Exception:  # noqa: BLE001
            actual_pages = None

    constraint = {"page_count": {"mode": "exact", "value": requested}} if requested else None
    short = ""
    if actual_pages is not None:
        if actual_pages != requested:
            short = (f"你要 {requested} 页，实际只做出 {actual_pages} 页："
                     "引擎路径这次没把页数当硬约束，稿子按材料内容排的，我没有用空话凑页。")
        for record in records:
            fields = {"constraints": constraint, "actual_pages": actual_pages}
            if short:
                quality = dict(record.get("quality") or {})
                items = []
                for item in quality.get("items") or []:
                    item = dict(item)
                    item["deliverable"] = False
                    fails = [str(name) for name in item.get("gate_fails") or []]
                    # 报告里已有页数类 fail（count_semantics）时不重复记一遍。
                    if "page_count" not in fails and "count_semantics" not in fails:
                        fails.append("page_count")
                    item["gate_fails"] = fails
                    items.append(item)
                quality["items"] = items
                quality["deliverable"] = False
                fields["quality"] = quality
            rt.store.update_artifact(sid, record["id"], **fields)

    coverage_line = ""
    for item in quality.get("items") or []:
        detail_text = str(item.get("detail") or "")
        marker = "源材料数字覆盖："
        if marker in detail_text:
            coverage_line = detail_text.split(marker, 1)[1].split("；")[0].strip()
            break

    if gates_not_run:
        rt._add_block(sid, mid, {"type": "text",
                                 "text": "文件生成了，但没通过检查：这次门禁没有运行（gates_not_run）——"
                                         "没找到 quality-report.json，质量没有被独立检查过。"
                                         f"\n\n{('、'.join(names))} 在右侧，我按真实门禁状态登记，"
                                         "这一版没算作合格成品；你先看看，告诉我是改内容还是重做。"})
    elif code == 0 and short:
        rt._add_block(sid, mid, {"type": "text",
                                 "text": short + f"\n\n{('、'.join(names))} 在右侧，我按真实页数登记，"
                                         "这一版没算作达标；要满页数得补材料，或回我一句「就按现有材料做」。"
                                         "要改哪一页直接说。"
                                         + (f"\n（另外：源材料数字覆盖 {coverage_line}，"
                                            "门禁只核产物里出现的数字。）" if coverage_line else "")})
    elif code == 0:
        rt._add_block(sid, mid, {"type": "text",
                                 "text": f"做好了：{('、'.join(names))}。{verdict}右侧可以预览和下载。"
                                         "要改哪一页直接说，我在这份的基础上改。"
                                         + (f" 另外说明：源材料数字覆盖 {coverage_line}，"
                                            "门禁只核产物里出现的数字；缺的数字要不要补，你定。"
                                            if coverage_line else "")})
    elif code == 1:
        fails = sorted({name for item in quality.get("items") or [] for name in item.get("gate_fails") or []})
        rt._add_block(sid, mid, {
            "type": "text",
            "text": "文件生成了，但没通过质量检查" + (f"：{'、'.join(fails)}" if fails else "") +
                    "。我没有把它算作合格成品；你先看看，告诉我是改内容还是重做。",
        })
    else:
        rt._add_block(sid, mid, {"type": "text",
                                 "text": f"生成过程出错（{result.get('message')}）：\n"
                                         + (result.get("log_tail") or "（无日志）")})
