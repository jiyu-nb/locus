"""正文提纲标记（B5）的**中立判据层**：门禁与生成侧共用同一份判据。

放这里而不是 `gates/`，理由与 `self_reference` 相同：生成侧必须在**写入之前**
用同一判据剔除，否则就是「只在走了某条路径时才生效」的假修复（SPEC 009 §5.3）。

判据字面量**只此一处**：`gates/outline_scaffold.py` 必须 `from` 本模块的
`OUTLINE_MARKER_RE`，并由单测断言 `is` 同一对象（SPEC 009 AC-07）。

## 两层职责必须分清（2026-11-16 实测修正）

| 层 | 函数 | 语义 |
|---|---|---|
| 判据层 | `strip_outline_markers()` | **纯删除**：只删 token 本身，不设「剩多少字才算数」的门槛 |
| 策略层 | `normalize_item_text()` | 逐字段删除；某字段删完变空 ⇒ **保留原样**（不制造空字段，让门禁 fail 得响） |
| 调用方 | `topup_expand.parse_candidate()` | 行级删除后**丢空行**（「第三段：」这种整行只有标记的，应当消失而不是留成空串） |

一开始把「剩不到 4 个非空字符就不删」塞进判据层，实测立刻出错：
`parse_candidate("第一段：标题")` 返回的还是带标记的原串（「标题」只有 2 字）。
门槛属于策略，不属于判据。
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

#: SPEC 009 §4.1 —— 主管给定，逐字照抄，不得改写。
_CORE = r"第[一二三四五六七八九十百]+[段条]\s*[：:]"

#: 门禁用（纯匹配）。
OUTLINE_MARKER_RE = re.compile(_CORE)

#: 清洗用（按 span 删除）。与 `OUTLINE_MARKER_RE` 同一字面量，故命中区间必然相同。
OUTLINE_MARKER_SPAN_RE = re.compile(r"(?:" + _CORE + r")")

#: 结构键：不是给人读的正文，清洗必须跳过（与 `topup._STRUCTURAL_KEYS` 同义）。
_STRUCTURAL_KEYS = frozenset(
    {
        "type",
        "kind",
        "slide_kind",
        "level",
        "source_refs",
        "id",
        "checklist_item_id",
    }
)


def exempt_tokens(materials_text: str = "") -> set[str]:
    """材料正文里原样出现的 token ⇒ 视为「引用材料」，不删、不判 fail（§4.4）。

    规则与清洗同源：清洗与门禁都调它，避免「一边豁免一边删」的两套口子。
    """
    if not materials_text:
        return set()
    return {m.group(0) for m in OUTLINE_MARKER_SPAN_RE.finditer(materials_text)}


def strip_outline_markers(text: str, *, materials_text: str = "") -> str:
    """**纯删除**：只删 token 本身，其它字节一个不动（§5.2）。

    - 删除区间 = 正则命中区间的并集，因此「原文 == 删除段逐段回填」可逐字节复原。
    - 材料里原样出现的 token 不删（§4.4 豁免）。
    - 删完可能得到空串 —— 这是调用方该处理的（`normalize_item_text` 保留原样、
      `parse_candidate` 丢空行），**不在判据层加门槛**。
    """
    if not isinstance(text, str) or not text:
        return text
    if not OUTLINE_MARKER_SPAN_RE.search(text):
        return text

    exempt = exempt_tokens(materials_text)
    pieces: list[str] = []
    removed = 0
    last = 0
    for match in OUTLINE_MARKER_SPAN_RE.finditer(text):
        if match.group(0) in exempt:
            continue
        pieces.append(text[last : match.start()])
        last = match.end()
        removed += 1
    if not removed:
        return text

    pieces.append(text[last:])
    return "".join(pieces)


def count_outline_markers(text: str, *, materials_text: str = "") -> int:
    """数一处文本里有几个未豁免的提纲标记（门禁与统计共用）。"""
    if not isinstance(text, str) or not text:
        return 0
    exempt = exempt_tokens(materials_text)
    return sum(1 for m in OUTLINE_MARKER_SPAN_RE.finditer(text) if m.group(0) not in exempt)


def normalize_item_text(
    item: Mapping[str, Any], *, materials_text: str = ""
) -> tuple[dict[str, Any], int]:
    """返回**规范化后的 item 深拷贝**与删除处数（不改入参）。

    形状照抄 `topup.sanitize_reader_terms()`：只改字符串叶子，结构键原样保留。

    某字段删完只剩空白 ⇒ **保留原样**并**不计入删除数**：宁可让
    `outline_scaffold` 判 fail（用户看得见、修得动），也不要把页面/标题清成空串
    变成一个更要命的缺陷（§5.5 的「不许留空字段」）。

    调用方**必须**把返回值同时写回 `model_output` 与 `content`（§5.3 ①），
    否则 `topup.shortfall_pages()` 仍看到旧字数 ⇒ 待补页 = 0 ⇒ 假修复。
    """
    removed = 0

    def walk(node: Any) -> Any:
        nonlocal removed
        if isinstance(node, str):
            new = strip_outline_markers(node, materials_text=materials_text)
            if new != node:
                if not new.strip():
                    return node
                removed += count_outline_markers(node, materials_text=materials_text)
            return new
        if isinstance(node, list):
            return [walk(x) for x in node]
        if isinstance(node, tuple):
            return tuple(walk(x) for x in node)
        if isinstance(node, Mapping):
            return {
                k: (v if k in _STRUCTURAL_KEYS else walk(v)) for k, v in node.items()
            }
        return node

    return walk(item), removed  # type: ignore[return-value]


__all__ = [
    "OUTLINE_MARKER_RE",
    "OUTLINE_MARKER_SPAN_RE",
    "count_outline_markers",
    "exempt_tokens",
    "normalize_item_text",
    "strip_outline_markers",
]
