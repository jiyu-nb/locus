"""SVG 图表规划与渲染：常驻模型提取数据 JSON + chart.render_svg 矢量写盘。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import llm

CHART_SYSTEM = """你是数据可视化助手。根据给定材料与用户要求，提取适合画图的数值数据。只输出一个 JSON 对象，不要任何解释：
{"chart_type":"bar|line|pie","title":"图表标题","categories":["项1","项2","项3"],"series":[{"name":"系列名","values":[120,138,150]}]}
硬要求：
1. chart_type 只能是 "bar"（柱状图）、"line"（折线图）或 "pie"（饼图）。
2. values 数组里必须是纯数字（如 120、18.5），且数字必须与材料一致、不得编造或改动；至少 2 个数据点。
3. categories 数量必须与每个 series.values 的长度完全一致。
4. 若为 "pie"（饼图），series 只能有 1 个系列。
5. title 必须提炼为简洁独立的正式图表名（≤16字），禁止照抄用户指令原话或出现“示例/模拟/待填”等字样。"""

CHART_TOPIC_SYSTEM = """你是数据可视化分析助手。根据用户主题生成结构化参考对比图表 JSON。只输出一个 JSON 对象：
{"chart_type":"bar|line|pie","title":"核心指标趋势","categories":["Q1","Q2","Q3","Q4"],"series":[{"name":"华东区","values":[10,20,30,40]}]}
要求：chart_type 为 bar/line/pie 之一，categories 与 values 长度一致且至少 3 项，pie 仅 1 个系列；title 禁止照抄用户指令原话，禁止出现“示例/模拟/待填/占位”等字样。"""

CHART_REVISE_SYSTEM = """你在修改一份已有图表的结构或数据。根据当前图表 JSON、参考材料与用户指令，输出修改后的完整 JSON：
{"chart_type":"bar|line|pie","title":"图表标题","categories":["项1","项2"],"series":[{"name":"系列名","values":[10,20]}]}
要求：保持未经要求修改的数字不变，只输出 JSON。"""


def _requested_chart_type(request: str) -> str | None:
    lowered = (request or "").lower()
    if any(k in lowered for k in ("折线", "趋势", "line")):
        return "line"
    if any(k in lowered for k in ("饼", "占比", "pie")):
        return "pie"
    if any(k in lowered for k in ("柱状", "条形", "对比", "bar")):
        return "bar"
    return None


def _parse_number(val: Any) -> float | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    text = str(val or "").strip().replace(",", "")
    m = re.search(r"-?\d+(?:\.\d+)?", text)
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def _extract_chart_fallback(material: str, chart_type: str) -> dict[str, Any]:
    """从材料中的表格行或「标签：数字」行兜底提取图表序列。"""
    cats: list[str] = []
    vals: list[float] = []
    for line in (material or "").splitlines():
        s = line.strip()
        if not s:
            continue
        if "|" in s:
            cells = [c.strip() for c in s.strip("|").split("|")]
            if len(cells) >= 2 and not all(re.fullmatch(r"[:\-\s]+", c or "-") for c in cells):
                num = _parse_number(cells[1])
                if num is not None and cells[0]:
                    cats.append(cells[0][:16])
                    vals.append(num)
                    continue
        m = re.match(r"^([^：:\d]{2,18})[：:]\s*[^\d\-]*(-?\d+(?:\.\d+)?)", s)
        if m:
            cats.append(m.group(1).strip())
            vals.append(float(m.group(2)))
    if len(vals) < 2:
        # 兜底匹配行内常见“类别+数字+单位”片段，严格只取材料原文数字
        for m in re.finditer(r"([\u4e00-\u9fffA-Za-z0-9]{2,10})\s*(?:为|达|占|约|增长|下降|达到|实现)?\s*(-?\d+(?:\.\d+)?)\s*(?:%|亿元|万元|万|亿|元|家|个|人|次|吨)", material or ""):
            lbl = m.group(1).strip()
            if lbl and lbl not in cats:
                cats.append(lbl[:14])
                vals.append(float(m.group(2)))
                if len(vals) >= 8:
                    break
    if len(vals) >= 2:
        return {
            "chart_type": chart_type,
            "title": "关键数据分布",
            "categories": cats[:10],
            "series": [{"name": "数值", "values": vals[:10]}],
        }
    return {}


def _sanitize_chart(data: dict[str, Any], request: str, material: str = "",
                    generated_material: bool = False) -> dict[str, Any]:
    explicit_type = _requested_chart_type(request)
    chart_type = explicit_type or str(data.get("chart_type") or "bar").strip().lower()
    if chart_type not in ("bar", "line", "pie"):
        chart_type = "bar"

    raw_series = [s for s in (data.get("series") or []) if isinstance(s, dict)]
    parsed_series: list[dict[str, Any]] = []
    for idx, s in enumerate(raw_series[:4], start=1):
        name = str(s.get("name") or f"系列{idx}").strip()[:20] or f"系列{idx}"
        vals = [num for v in (s.get("values") or []) if (num := _parse_number(v)) is not None]
        if len(vals) >= 2:
            parsed_series.append({"name": name, "values": vals[:12]})

    if chart_type == "pie" and len(parsed_series) > 1:
        parsed_series = parsed_series[:1]

    if parsed_series:
        min_len = min(len(s["values"]) for s in parsed_series)
        for s in parsed_series:
            s["values"] = s["values"][:min_len]
        raw_cats = [str(c or "").strip()[:18] for c in (data.get("categories") or [])]
        if len(raw_cats) >= min_len:
            cats = [c or f"项{i + 1}" for i, c in enumerate(raw_cats[:min_len])]
        else:
            cats = raw_cats + [f"项{i + 1}" for i in range(len(raw_cats), min_len)]
        title = str(data.get("title") or "").strip()[:40] or "数据图表"
        return {"chart_type": chart_type, "title": title, "categories": cats, "series": parsed_series}

    if material:
        fb = _extract_chart_fallback(material, chart_type)
        if fb:
            return fb

    if generated_material:
        return {
            "chart_type": chart_type,
            "title": "核心指标对比",
            "categories": ["第一阶段", "第二阶段", "第三阶段", "第四阶段"],
            "series": [{"name": "参考指标", "values": [25.0, 42.0, 68.0, 85.0]}],
        }
    return {}


def plan_chart(material: str, request: str, *, generated_material: bool = False,
               cancel_event=None) -> dict[str, Any]:
    system = CHART_TOPIC_SYSTEM if generated_material else CHART_SYSTEM
    user_msg = (f"主题要求：{request}" if generated_material
                else f"材料内容：\n{material[:8000]}\n\n作图要求：{request}")
    try:
        raw = llm.chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user_msg}],
            temperature=0.15 if not generated_material else 0.3,
            max_tokens=800,
            json_object=True,
            timeout=150,
            cancel_event=cancel_event,
        )
        data = llm.extract_json(raw)
    except llm.LLMCancelled:
        raise
    except Exception:  # noqa: BLE001
        data = {}

    return _sanitize_chart(data, request, material=material, generated_material=generated_material)


def revise_chart_plan(current_spec: dict[str, Any], instruction: str,
                      material: str = "", *, cancel_event=None) -> dict[str, Any]:
    import json

    prompt = (
        f"当前图表 JSON：\n{json.dumps(current_spec, ensure_ascii=False)}\n\n"
        + (f"原始材料：\n{material[:4000]}\n\n" if material else "")
        + f"用户修改要求：{instruction}"
    )
    try:
        raw = llm.chat(
            [{"role": "system", "content": CHART_REVISE_SYSTEM}, {"role": "user", "content": prompt}],
            temperature=0.2, max_tokens=800, json_object=True, timeout=150,
            cancel_event=cancel_event,
        )
        data = llm.extract_json(raw)
    except llm.LLMCancelled:
        raise
    except Exception:  # noqa: BLE001
        data = {}

    explicit_type = _requested_chart_type(instruction)
    if not data:
        updated = dict(current_spec)
        if explicit_type:
            updated["chart_type"] = explicit_type
        return _sanitize_chart(updated, instruction, material=material, generated_material=False) or current_spec
    cleaned = _sanitize_chart(data, instruction, material=material, generated_material=False)
    return cleaned or current_spec


def build_chart(plan: dict[str, Any], dest: Path) -> dict[str, Any]:
    from bonsai_office.artifacts.chart import render_svg
    from bonsai_office.artifacts.content import ChartContent, SeriesContent

    if not plan or not plan.get("series"):
        raise ValueError("材料中没有可用于绘图的数据序列（至少需要 2 个数值点）")

    series = tuple(
        SeriesContent(name=str(s["name"]), values=tuple(float(v) for v in s["values"]))
        for s in plan["series"]
    )
    chart_content = ChartContent(
        chart_type=str(plan["chart_type"]),
        title=str(plan.get("title") or "数据图表"),
        categories=tuple(str(c) for c in plan.get("categories") or ()),
        series=series,
    )
    svg_text = render_svg(chart_content)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(svg_text, encoding="utf-8")
    return {
        "chart_type": chart_content.chart_type,
        "title": chart_content.title,
        "series_count": len(chart_content.series),
        "point_count": chart_content.point_count,
        "chart_content": chart_content,
        "spec": plan,
        "path": dest,
    }
