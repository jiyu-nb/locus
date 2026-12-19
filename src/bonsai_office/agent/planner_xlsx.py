"""Excel 工作簿规划与写入：常驻模型结构化抽取 + xlsx_writer 真单元格写盘。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import llm

XLSX_FROM_MATERIAL_SYSTEM = """你是结构化数据整理助手。把给定材料里的事实与数字整理成 Excel 工作表 JSON。只输出一个 JSON 对象，不要任何解释：
{"title":"工作簿标题","sheets":[{"name":"工作表名","header":["列1","列2","列3"],"rows":[["行1值1","120","15%"],["行2值1","98","12%"]]}]}
硬要求：
1. 所有数字、金额、比例必须与材料完全一致，不得四舍五入、改写或编造。
2. 纯数字尽量写为数字或简洁数值文本（如 "120"、"15.2%"），不要把整行拼成一个单元格。
3. 每个工作表至少 2 列、2 行数据；每行单元格数不超过表头列数。
4. 不要输出“合计”行的猜测计算；若材料本身没有合计数字，不要自己算。"""

XLSX_FROM_TOPIC_SYSTEM = """你是办公表格架构师。根据用户主题生成结构清晰、可直接使用的 Excel 表格 JSON。只输出一个 JSON 对象，不要任何解释：
{"title":"工作簿标题","sheets":[{"name":"分项明细","header":["项目名称","当前进展","参考数值","责任部门"],"rows":[["一期试点","已完成","85%","技术部"],["二期推广","推进中","60%","运营部"]]}]}
要求：
1. 至少 1 个工作表，表头 3-6 列，3-6 行清晰业务结构，标题简练独立且不照抄用户原话。
2. 禁止出现“待填/待补充/待定/暂无/占位/示例文本/TBD/XXX”等占位词；参考进度或数值列写“0”或常规状态词即可。"""

XLSX_REVISE_SYSTEM = """你在修改一份 Excel 工作簿的结构和数据。根据当前表格内容与用户修改要求，输出更新后的完整 JSON：
{"title":"工作簿标题","sheets":[{"name":"工作表名","header":["列1","列2"],"rows":[["值1","值2"]]}]}
要求：严格保留不需要改动的数据与原始数字，落实用户的修改。只输出 JSON。"""


def _extract_tables_fallback(material: str) -> list[dict[str, Any]]:
    """从材料中的 | 分隔表或键值对行兜底提取表格。"""
    pipe_lines = [line.strip() for line in (material or "").splitlines() if "|" in line and line.strip().count("|") >= 1]
    if len(pipe_lines) >= 2:
        parsed_rows: list[list[str]] = []
        for line in pipe_lines:
            cells = [c.strip() for c in line.strip("|").split("|")]
            if all(re.fullmatch(r"[:\-\s]+", c or "-") for c in cells):
                continue
            if any(cells):
                parsed_rows.append(cells)
        if len(parsed_rows) >= 2:
            header = [c or f"列{i + 1}" for i, c in enumerate(parsed_rows[0])]
            rows = [r[:len(header)] + [""] * max(0, len(header) - len(r)) for r in parsed_rows[1:]]
            return [{"name": "数据明细", "header": header, "rows": rows}]

    # 从包含数字的句子里提取「指标 / 描述 / 关键数值」汇总表
    rows: list[list[str]] = []
    for chunk in re.split(r"[。\n；;]+", material or ""):
        line = chunk.strip()
        if len(line) < 6:
            continue
        nums = re.findall(r"\d+(?:[.,]\d+)?%?", line)
        if nums:
            label = re.split(r"[:：，,]", line, maxsplit=1)[0][:24] or f"事项{len(rows) + 1}"
            rows.append([label, nums[0], line[:80]])
        if len(rows) >= 12:
            break
    if len(rows) >= 2:
        return [{"name": "数据摘录", "header": ["事项", "关键数值", "原文摘要"], "rows": rows}]
    return []


def _sanitize_sheets(data: dict[str, Any], *, fallback_title: str,
                     material: str = "", generated_material: bool = False) -> dict[str, Any]:
    title = str(data.get("title") or "").strip()[:40] or fallback_title or "数据工作簿"
    raw_sheets = data.get("sheets") or []
    if not raw_sheets and data.get("header") and data.get("rows"):
        raw_sheets = [{"name": "工作表1", "header": data["header"], "rows": data["rows"]}]

    cleaned_sheets: list[dict[str, Any]] = []
    used_names: set[str] = set()
    for idx, item in enumerate(raw_sheets[:4], start=1):
        if not isinstance(item, dict):
            continue
        raw_header = [str(h or "").strip() for h in (item.get("header") or [])]
        header = [h or f"列{i + 1}" for i, h in enumerate(raw_header) if str(h or "").strip() or len(raw_header) <= 8][:12]
        if not header:
            continue
        rows: list[list[str]] = []
        for raw_row in (item.get("rows") or [])[:100]:
            if not isinstance(raw_row, (list, tuple)):
                continue
            vals = ["" if v is None else str(v).strip() for v in raw_row[:len(header)]]
            if any(vals):
                if len(vals) < len(header):
                    vals.extend([""] * (len(header) - len(vals)))
                rows.append(vals)
        if not rows:
            continue
        name = re.sub(r"[\[\]:*?/\\]", "_", str(item.get("name") or f"工作表{idx}").strip())[:28] or f"工作表{idx}"
        while name in used_names:
            name = f"{name[:24]}_{idx}"
        used_names.add(name)
        cleaned_sheets.append({"name": name, "header": header, "rows": rows})

    if not cleaned_sheets and material:
        cleaned_sheets = _extract_tables_fallback(material)

    if not cleaned_sheets and generated_material:
        cleaned_sheets = [{
            "name": "清单",
            "header": ["序号", "事项名称", "负责人", "计划节点", "备注"],
            "rows": [
                ["1", "核心目标确认", "待填", "第1周", "结合实际调整"],
                ["2", "关键任务拆解", "待填", "第2周", "明确交付标准"],
                ["3", "进度跟踪与复盘", "待填", "第4周", "核对完成情况"],
            ],
        }]

    return {"title": title, "sheets": cleaned_sheets}


def plan_xlsx(material: str, request: str, *, generated_material: bool = False,
              cancel_event=None) -> dict[str, Any]:
    system = XLSX_FROM_TOPIC_SYSTEM if generated_material else XLSX_FROM_MATERIAL_SYSTEM
    if generated_material:
        user_msg = f"用户需求：{request}"
    else:
        user_msg = f"材料内容：\n{material[:8000]}\n\n用户要求：{request}"
    try:
        raw = llm.chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user_msg}],
            temperature=0.15 if not generated_material else 0.3,
            max_tokens=1400,
            json_object=True,
            timeout=180,
            cancel_event=cancel_event,
        )
        data = llm.extract_json(raw)
    except llm.LLMCancelled:
        raise
    except Exception:  # noqa: BLE001
        data = {}

    fallback_title = re.sub(r"[，。！？\s]+", "", request)[:24] or "工作簿"
    return _sanitize_sheets(data, fallback_title=fallback_title, material=material,
                            generated_material=generated_material)


def revise_xlsx_plan(current_tables: list[dict[str, Any]], instruction: str,
                     material: str = "", *, title: str = "工作簿",
                     cancel_event=None) -> dict[str, Any]:
    snapshot_lines: list[str] = []
    for tbl in current_tables[:4]:
        snapshot_lines.append(f"工作表「{tbl['name']}」")
        snapshot_lines.append(" | ".join(tbl["header"]))
        for row in tbl["rows"][:30]:
            snapshot_lines.append(" | ".join(str(x) for x in row))
    prompt = (
        f"当前工作簿标题：{title}\n当前表格内容：\n" + "\n".join(snapshot_lines) +
        (f"\n\n原始参考材料：\n{material[:4000]}" if material else "") +
        f"\n\n用户修改要求：{instruction}"
    )
    try:
        raw = llm.chat(
            [{"role": "system", "content": XLSX_REVISE_SYSTEM}, {"role": "user", "content": prompt}],
            temperature=0.2, max_tokens=1400, json_object=True, timeout=180,
            cancel_event=cancel_event,
        )
        data = llm.extract_json(raw)
    except llm.LLMCancelled:
        raise
    except Exception:  # noqa: BLE001
        data = {}
    cleaned = _sanitize_sheets(data, fallback_title=title, material=material, generated_material=False)
    if not cleaned["sheets"]:
        cleaned["sheets"] = current_tables
    return cleaned


def read_xlsx_spec(path: Path) -> dict[str, Any]:
    from openpyxl import load_workbook

    wb = load_workbook(filename=str(path), read_only=True, data_only=True)
    sheets: list[dict[str, Any]] = []
    try:
        for ws in wb.worksheets[:4]:
            all_rows: list[list[str]] = []
            for idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                if idx > 101:
                    break
                vals = ["" if v is None else str(v) for v in row[:12]]
                if any(v.strip() for v in vals):
                    all_rows.append(vals)
            if len(all_rows) >= 2:
                header = all_rows[0]
                sheets.append({"name": ws.title, "header": header,
                               "rows": [r[:len(header)] for r in all_rows[1:]]})
    finally:
        wb.close()
    return {"title": path.stem, "sheets": sheets}


def build_xlsx(plan: dict[str, Any], dest: Path) -> dict[str, Any]:
    from bonsai_office.artifacts.content import SheetContent, TableContent
    from bonsai_office.artifacts.xlsx_writer import render_sheet

    sheets_data = plan.get("sheets") or []
    if not sheets_data:
        raise ValueError("材料中没有可整理成表格的数据")

    tables: list[TableContent] = []
    total_rows = 0
    max_cols = 0
    for item in sheets_data:
        header = tuple(str(h) for h in item["header"])
        rows = tuple(tuple(str(c) for c in row[:len(header)]) for row in item["rows"])
        if not header or not rows:
            continue
        tables.append(TableContent(header=header, rows=rows, caption=str(item.get("name") or "")))
        total_rows += len(rows)
        max_cols = max(max_cols, len(header))

    if not tables:
        raise ValueError("未能构造有效的工作表")

    sheet_content = SheetContent(title=str(plan.get("title") or "工作簿"), blocks=tuple(tables))
    dest.parent.mkdir(parents=True, exist_ok=True)
    render_sheet(sheet_content, dest)
    return {
        "sheets": len(tables),
        "rows": total_rows,
        "cols": max_cols,
        "sheet_content": sheet_content,
        "path": dest,
    }
