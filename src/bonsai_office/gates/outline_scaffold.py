"""检查项 `outline_scaffold`（第 14 项）：产物正文里的提纲标记（SPEC 009 §5.4）。

判据字面量**不在这里**：一律 `from bonsai_office.textquality.scaffold import
OUTLINE_MARKER_RE`（AC-07 断言 `is` 同一对象）。本模块只做「取文本 → 匹配 →
按材料豁免 → 出 hits」，**绝不做删改**（AC-08：检查前后产物 sha256 必须相同）。

## 取文本为什么 docx 单独走一条路（实测偏差，SPEC 009 §4.2 的前提在此修正）

§4.2 说「复用 `instruction_echo.extract_text_fields()` 即自动满足段落拼接」。
**对 pptx 成立**（它走 `read_deck_views()`，`paragraphs` 是段落级拼接）；
**对 docx 不成立**：`_ooxml_text()` 返回的是**逐个 `<w:t>`**（= 逐 run）。

实测（2026-11-16，我本机 python-docx 构造 `第` + `三条：…` 两个 run）：
`extract_text_fields(..., "docx") == ['第', '三条：适用范围与执行口径如下。']`
⇒ 逐 run 匹配会漏掉真实可见的「第三条：」。同一份调研的**影响面**：
final9c 全部 199 例的交付 docx 里，段落拼接口径命中 = 2 处（idx 040），
逐 run 口径也是 2 ⇒ **当前数据没有实际漏检**，但口径不满足 §4.2 的硬约束。

⇒ 这里对 `.docx` 用 python-docx 的**段落文本**（`paragraph.text` 自动拼 run），
其余后缀仍复用 `extract_text_fields()`（pptx/xlsx/svg 都满足各自的 §4.2 口径）。
"""
from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from bonsai_office.gates.instruction_echo import extract_text_fields
from bonsai_office.gates.placeholder import make_check_result
from bonsai_office.textquality.scaffold import (
    OUTLINE_MARKER_SPAN_RE,
    exempt_tokens,
)

NAME = "outline_scaffold"

#: hits 里片段的左右上下文长度（够读者定位，又不必回读产物）。
_LEFT = 12
_RIGHT = 18


def _docx_paragraph_texts(path: Path) -> list[str] | None:
    """`<w:p>` 级别的文本（段落内 run 拼接）。读不出来返回 `None`。"""
    try:
        from docx import Document

        document = Document(str(path))
    except Exception:  # noqa: BLE001 —— 读不出就走调用方的 not_checked
        return None

    texts = [p.text for p in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                texts.extend(p.text for p in cell.paragraphs)
    return [t for t in texts if isinstance(t, str)]


def _fields_for(artifact: Any, kind: str | None, fields: Sequence[str] | None):
    if fields is not None:
        return list(fields)
    if artifact is not None:
        path = Path(artifact)
        if path.suffix.lower() == ".docx" and path.is_file():
            paragraphs = _docx_paragraph_texts(path)
            if paragraphs is not None:
                return paragraphs
    return extract_text_fields(artifact, kind)


def _excerpt(field: str, start: int, end: int) -> str:
    left = max(0, start - _LEFT)
    right = min(len(field), end + _RIGHT)
    prefix = "…" if left else ""
    suffix = "…" if right < len(field) else ""
    return prefix + field[left:right].replace("\n", " ") + suffix


def check(
    artifact: Any = None,
    *,
    kind: str | None = None,
    materials_text: str | None = "",
    fields: Sequence[str] | None = None,
    **_ignored: Any,
) -> dict[str, Any]:
    """返回契约 `CheckResult`：有未豁免命中 ⇒ `fail`；不可读 ⇒ `not_checked`。

    `fields` 可直接给已抽取的文本（测试/非文件场景）；给了就不读磁盘。
    `materials_text` 是**本次材料正文**，用于 §4.4 的材料豁免（法条原样引用）。
    """
    resolved = _fields_for(artifact, kind, fields)
    if resolved is None:
        return make_check_result(
            NAME,
            "not_checked",
            "产物文本读不出来（不可判定）：按 fail-closed 不得视为通过",
        )

    exempt = exempt_tokens(materials_text or "")
    hits: list[str] = []
    checked = 0
    for index, field in enumerate(resolved, start=1):
        if not isinstance(field, str) or not field:
            continue
        checked += 1
        for match in OUTLINE_MARKER_SPAN_RE.finditer(field):
            if match.group(0) in exempt:
                continue
            hits.append(f"字段{index}：{_excerpt(field, match.start(), match.end())}")

    if hits:
        return make_check_result(
            NAME,
            "fail",
            f"产物正文有 {len(hits)} 处提纲标记（读者会看到『第一段：』这类编号）",
            hits,
        )
    return make_check_result(
        NAME,
        "pass",
        f"正文无提纲标记（检查 {checked} 段文字，0 命中）",
    )


__all__ = ["NAME", "check"]
