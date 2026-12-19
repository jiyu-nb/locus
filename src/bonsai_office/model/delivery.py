"""交付前的确定性内容契约检查（D1）。

这里只做**结构/意图**检查，不读产物，也不跑质量门禁：

* 请求明确要表格（``wants_table=True``）时，docx 必须有 flat ``table`` 块，
  pptx 必须有 ``SlideBlock.table``，xlsx 必须有 ``table`` 块；
* pptx 不得只有 1 页封面：至少 2 页，且至少 1 页是 content/table/chart 页。

它由调用方通过 ``runtime.generate(output_validator=...)`` 注入；失败不是一个
“提示”，而是走与 schema 错误相同的“换提示词重试一次 → 仍失败显式
ModelOutputInvalid”路径（宪法 6.3 / 6.5）。

✅ 当前状态（2026-10-31 起）：**已接入生产路径，但只做「重试触发」**。

接线点 = `orchestration/dispatch.py::_delivery_validator_for`：真实模型路径上，
pptx 条目拿到一个**只触发一次重试**的校验器（第 1 次返回问题 ⇒ 换提示词重试；
第 2 次返回 `None` ⇒ 放行，交门禁裁决）。

为什么不是"严格拒绝"：D1 的 8 条 A/B 实测，严格拒绝会把 3 条非交付变成
**不可构建**，可交付数没有增加（acceptance-20261027-2055/D1-RESULTS-REPORT.md）。
⇒ 拿"退出码 3"换"门禁 fail"是负收益。故本模块的判据进**重试**、不进**终态**；
终态仍由 `gates/` 裁决（门禁判据不搬家）。

不把这段逻辑放进 ``gates/``：门禁需要落盘产物并回读 OOXML；这里只需要
``ModelOutput`` 的块结构，属于模型层的交付前检查。也不在这里实现表格意图
识别；调用方（实验脚本）复用 ``gates.real_table`` 的三态判据，
避免两套“要表”词表漂移。
"""
from __future__ import annotations

from typing import Any

from bonsai_office.model import schema

__all__ = ["delivery_contract_problem"]

_CONTENT_SLIDE_KINDS = frozenset({"content", "table", "chart"})


def _has_table(item: Any) -> bool:
    """item 是否含真表格块（docx/xlsx 的 flat table，或 pptx 的 slide.table）。"""
    for block in getattr(item, "blocks", []) or []:
        if getattr(block, "type", None) == "table":
            return True
        if getattr(block, "type", None) == "slide" and getattr(block, "table", None) is not None:
            return True
    return False


def _has_content_slide(slides: list[Any]) -> bool:
    for slide in slides:
        if getattr(slide, "slide_kind", None) not in _CONTENT_SLIDE_KINDS:
            continue
        if getattr(slide, "table", None) is not None or getattr(slide, "chart", None) is not None:
            return True
        if str(getattr(slide, "paragraph", "") or "").strip():
            return True
        if any(str(x).strip() for x in (getattr(slide, "bullets", None) or [])):
            return True
    return False


def delivery_contract_problem(
    output: schema.ModelOutput,
    *,
    kind: str | None = None,
    wants_table: bool = False,
) -> str | None:
    """返回第一个交付前问题；``None`` 表示通过。

    只检查第一层 Item 的结构；一个请求正常只有一个 Item，但多 Item 时逐个检查。
    """
    items = list(getattr(output, "items", []) or [])
    if not items:
        return "交付前检查：items 为空"

    for index, item in enumerate(items, 1):
        actual_kind = getattr(item, "kind", None) or kind
        if actual_kind == "pptx":
            slides = [b for b in (getattr(item, "blocks", []) or [])
                      if getattr(b, "type", None) == "slide"]
            if len(slides) < 2:
                return (f"交付前检查：pptx 第 {index} 个条目只有 {len(slides)} 页；"
                        "至少需要封面/封底之外的 2 页，不能交 1 页空壳。")
            if not _has_content_slide(slides):
                return (f"交付前检查：pptx 第 {index} 个条目没有 content/table/chart 正文页；"
                        "拒绝只有封面/章节页的空壳 deck。")
        if wants_table and actual_kind in {"docx", "pptx", "xlsx"}:
            if not _has_table(item):
                return (f"交付前检查：请求明确要求表格，但 {actual_kind} 第 {index} 个条目"
                        "没有 table 块（pptx 必须有 SlideBlock.table）。请补一张真表格后重试。")
    return None
