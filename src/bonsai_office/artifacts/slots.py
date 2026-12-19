"""槽位替换的**唯一实现** —— pptx / docx / xlsx 三个写入器共用（R-185）。

## 为什么要有这个模块

用户裁定（2026-10-19）：**「修复以功能和工程完成为主，不能做治标不治本的东西」**。

在它出现之前，"槽位 → 文本"的替换只存在于 `pptx_writer.substitute_deck_slots`
里，而 docx / xlsx 的写入器**只有守卫、没有替换**：

| 写入器 | 替换 | 守卫 |
|---|---|---|
| pptx | ✅ `substitute_deck_slots` | ✅ 替换后复查残留 |
| docx | ❌ 无 | ✅ **见到槽位就抛错** |
| xlsx | ❌ 无 | ✅ **见到槽位就抛错** |

而 `model/prompt._render_number_table` **不按 kind 过滤** —— 只要有数字表就要求模型
写槽位。三者合起来就是一个闭合的失败环：**生产上只要材料含数字，docx/xlsx 请求必然失败**
（提示词逼模型写槽位，写入器见到槽位就拒）。这就是 R-185。

⇒ 本模块把"替换"抽成一份实现，三个写入器各自只保留**字段清单**
（哪些字段会进产物），替换逻辑**不再有第二份**（宪法 3.1 / R-50 同族）。

## 判不了 ⇒ 抛错，**不**静默降级

`orchestration.numbers.render_slots_in_text` 判不了时**保留槽位原文**
（那个语义服务于"落盘供门禁判 fail"的场合）。而**写入器**若照抄，
产物里就会留着 `{calc:pct(n1,n2)}` —— 一个用户可见的、伪装成正常文本的失败。
⇒ 故替换后必须**复查**：任何没被替换掉的合法槽位 = 判不了 ⇒ 抛
`SlotSubstitutionError`，由各写入器转成自己的错误类型（`PptxWriteError` /
`DocxWriteError` / `XlsxWriteError`），错误类型不混。

## 算式全部委托 `orchestration.numbers`

本模块**不含任何 sum/avg/量化逻辑**。一旦这里自己算，宿主与门禁就会有两个算术实现，
而那正是 R-123 要防的分叉。
"""

from __future__ import annotations

import importlib
import re
from typing import Any, Callable, Mapping, Sequence

__all__ = [
    "MANGLED_SLOT_RE",
    "repair_mangled_slots",
    "strip_value_prefix",
    "SLOT_MAYBE_RE",
    "find_mangled_slot",
    "has_slot_marker",
    "SlotSubstitutionError",
    "find_leftover_slot",
    "substitute_text",
    "substitute_texts",
]

#: 槽位标记的**粗筛**正则 —— 只回答"这段文本里**可能**有槽位吗"。
#:
#: ⚠️ 与 `orchestration.numbers.SLOT_TEXT_RE`（**精确**文法）刻意不同：
#: 这里**故意放宽**（认 `{num:` / `{calc:` 开头即可），因为它的唯一用途是
#: **提前退出**（纯文本 ⇒ 零开销、零 import）。
#: **判定"是不是合法槽位"的权力在 `numbers` 模块**（§14.8 唯一真相源）——
#: 本模块**不**立第二份文法（同一规则两处实现终将不一致，宪法 3.1）。
SLOT_MAYBE_RE = re.compile(r"\{\s*(?:num|calc)\s*:")

#: ★**写坏的槽位**：模型没按文法写 `{num:n1}`，而是写成 `>=n1` /
#: `>=calc:sum(n1,n2,n3),digits:2`（`{num:` → `>=`，或丢了花括号）。
#:
#: 为什么必须单独认：`SLOT_MAYBE_RE` 只认 `{num:` / `{calc:` 开头，写坏的形态
#: **一条都不命中** ⇒ 擦着替换逻辑过去、原样写进产物。
#: 实测（job 20261114-011148，CUDA，pptx）：
#:
#: ```text
#: 指标            | 一季度 | 二季度 | 三季度 | 合计
#: 营业收入（万元） | >=n1   | >=n2   | >=n3   | >=calc:sum(n1,n2,n3),digits:2
#: ```
#:
#: 一份「看起来有表格」的交付物，格子里全是占位符 —— 读者拿到的是垃圾，
#: 而门禁只抱怨「合计列无法确定性判定」。这是**伪装成正常文本的失败**，
#: 比空产物更坏：它会被当成内容交付出去。
MANGLED_SLOT_RE = re.compile(
    # 只认**畸形**形态：`>=n1` / `>=calc:` / `>=num:`
    # ⚠️ **不要**把合法文法 `{num:` / `{calc:` 并进来 —— 合法槽位走替换路径，
    #    并进来会让「关掉粗筛」的负对照（tests/test_pptx_slot.py）误判成畸形。
    r">=\s*(?:n\s*\d+|num\s*:|calc\s*:)"
)


#: 畸形标记 → 合法槽位的**修复**规则。
#:
#: 为什么选择「修」而不是「拒」：槽位标记的语法是**宿主自己的**，模型写错的是
#: **我们的方言**，不是内容。实测（pptx 表格）模型稳定地把 `{num:n1}` 写成 `>=n1`
#: —— 拒掉等于整张表（乃至整份 deck）永远交付不了；修好则读者拿到的是**正确数值**。
#: 只在**语法层**修，绝不改内容：修完仍走 `numbers.render_slots_in_text` 求值，
#: 判不了（缺 id / 除零）照样抛错。
#:
#: 安全性：`>=` 后必须紧跟 `n<数字>` / `calc:` / `num:` 才修 ——
#: 「结果 >=50 分」「≥ 3 项」这类正常文本不会被误伤。
_SLOT_REPAIR_RE = re.compile(
    r">=\s*"
    r"(?:(?P<calc>calc\s*:[A-Za-z_]+\s*\([^()]*\)(?:\s*,\s*digits\s*:\s*\d+)?)"
    r"|(?P<num>num\s*:)"
    r"|(?P<idx>n\s*\d+))"
)


#: 表格**数值格**里的比较运算符前缀：`>=1063` / `≥12.6万` / `≤9`。
#:
#: ⚠️ 只匹配「整格 = 运算符 + 数值（+ 至多一个量词）」：`≥50 分（合格线）` 这种
#: 带括号/多词的正文格**不匹配**，避免把正文判定句当数值清洗掉。
_CELL_VALUE_RE = re.compile(
    r"^\s*(?:>=|<=|≥|≤)\s*(?P<value>-?\d[\d,]*(?:\.\d+)?\s*[%‰万亿件家人条项次天月年元块]*)"
    r"\s*$"
)


def strip_value_prefix(text: str) -> str:
    """表格数值格去掉比较运算符前缀（`>=1063` → `1063`）。

    为什么必须有：模型把**我们的槽位方言**写成 `>=n13`，修复（`repair_mangled_slots`）
    把数值填进格子后，`>=` 留在原地 —— 产物里出现「大于等于 1063」。
    这是格式残渣，不是内容：同一格里的数值才是材料里的事实。
    """
    if not isinstance(text, str) or not text:
        return text
    match = _CELL_VALUE_RE.match(text)
    if match is None:
        return text
    return match.group("value").strip()


def repair_mangled_slots(text: str) -> str:
    """把模型写坏的槽位标记修回合法文法（`>=n1` → `{num:n1}`）。"""
    if not isinstance(text, str) or ">=" not in text:
        return text

    def _swap(match: re.Match[str]) -> str:
        if match.group("calc"):
            return "{" + re.sub(r"\s+", "", match.group("calc")) + "}"
        if match.group("num"):
            return "{num:"
        return "{num:" + re.sub(r"\s+", "", match.group("idx") or "") + "}"

    return _SLOT_REPAIR_RE.sub(_swap, text)


def has_slot_marker(text: str) -> bool:
    """粗筛：这段文本里**可能**有槽位（合法文法 **或** 写坏的方言）。

    ## 为什么必须是一个函数（R-50）

    合法 `{num:n1}` 与写坏的 `>=n1` 是**同一件事**的两种形态。若调用方只筛
    合法形态，写坏的那种就会擦过替换逻辑、直接撞上守卫 —— 结果从
    「修好并交付」变成「整份拒绝」。

    实测（2026-11-14，全量 199 回归 idx 44）：模型把 `{num:n7}` 写成 `>=n7`，
    docx 的替换前置条件只认 `{num:` ⇒ 跳过替换 ⇒ 守卫按 FR-024 拒绝
    ⇒ **exit 3、零产物**（同一例此前是 exit 1、有 docx 可看）。

    ⚠️ 判据只在**这边**定义一次；写入器不要各自 `SLOT_MAYBE_RE.search(...)`。
    """
    if not isinstance(text, str) or not text:
        return False
    return bool(SLOT_MAYBE_RE.search(text) or MANGLED_SLOT_RE.search(text))


def find_mangled_slot(text: str) -> str | None:
    """文本里是否有**写坏的**槽位标记（`>=n1` 这类）？有则返回匹配片段。"""
    if not isinstance(text, str) or not text:
        return None
    match = MANGLED_SLOT_RE.search(text)
    if match is None:
        return None
    tail = text[match.start():]
    end = tail.find(")")
    return tail[: end + 1] if 0 <= end <= 40 else tail[:40]


class SlotSubstitutionError(RuntimeError):
    """槽位无法求值 / 替换后仍残留 ⇒ 写入器应显式失败（FR-024）。

    各写入器捕获本异常并转成自己的错误类型，**错误类型仍然分家**：
    调用方按产物类型捕获 `PptxWriteError` / `DocxWriteError` / `XlsxWriteError`
    的行为不变（R-55）。
    """


def _numbers_module() -> Any:
    """延迟导入 —— 无槽位路径**完全不 import**（R-55：旧行为零变化）。"""
    try:
        return importlib.import_module("bonsai_office.orchestration.numbers")
    except ImportError as error:  # pragma: no cover - 正常安装下不会发生
        raise SlotSubstitutionError(
            f"槽位替换需要 orchestration.numbers，但它不可导入：{error}。"
            "按 FR-024 显式报错（不静默跳过替换）"
        ) from error


def find_leftover_slot(rendered: str, slot_re: Any) -> str | None:
    """替换后复查：文本里是否还残留**合法槽位**？残留则返回其原文片段。"""
    if not isinstance(rendered, str) or not rendered:
        return None
    match = slot_re.search(rendered)
    if match is None:
        return None
    tail = rendered[match.start():]
    end = tail.find("}")
    return tail[: end + 1] if end >= 0 else tail[:40]


def substitute_text(
    text: str,
    number_table: Mapping[str, Any],
    *,
    leftover_probe: Callable[[str, Any], str | None] | None = None,
    coarse_re: Any = None,
) -> str:
    """把一段文本里的槽位替换成宿主裁定的值。

    - 粗筛未命中 ⇒ **原样返回**（逐字节相同，且不 import `numbers`）。
    - `KeyError`（引用不存在的 id）**不在此捕获** —— 让它冒泡到调用方转成条目级失败
      （§14.8 响亮失败）。
    - 替换后仍有合法槽位残留 ⇒ `SlotSubstitutionError`。

    `leftover_probe` / `coarse_re` 仅供既有测试做**负对照**注入
    （`tests/test_pptx_slot.py` 会 monkeypatch 掉残留复查与粗筛）；
    生产调用一律用默认值。
    """
    probe = leftover_probe if leftover_probe is not None else find_leftover_slot
    pattern = coarse_re if coarse_re is not None else SLOT_MAYBE_RE
    if not text:
        return text
    # ★写坏的槽位**先修**（`>=n1` → `{num:n1}`）：语法是宿主自己的方言，修好再求值。
    text = repair_mangled_slots(text)
    # ★修不动的（例如 `>=calc:` 后面没跟函数）才拦：不命中粗筛、会擦着替换逻辑进产物。
    # 只在**生产默认**路径上做畸形检查：测试的负对照会注入 `coarse_re`
    # 来证明「关掉替换就会残留槽位」，那类注入必须能绕过本守卫（否则负对照失效）。
    mangled = (
        find_mangled_slot(text)
        if coarse_re is None and MANGLED_SLOT_RE.search(text)
        else None
    )
    if mangled is not None and not pattern.search(text):
        raise SlotSubstitutionError(
            f"占位符写法坏了，拒绝写进产物：{mangled!r}（原文 {text!r}）。"
            "合法槽位形如 `{num:n1}` / `{calc:sum(n1,n2),digits:2}`；"
            "`>=n1` 这类是模型自行改写的畸形标记，读者会看到乱码 ⇒ 按 FR-024 显式失败"
        )
    if not pattern.search(text):
        return text
    numbers_module = _numbers_module()
    rendered = numbers_module.render_slots_in_text(text, number_table)
    leftover = probe(rendered, numbers_module.SLOT_TEXT_RE)
    if leftover is not None:
        raise SlotSubstitutionError(
            f"槽位无法求值，拒绝静默降级：{leftover} 在渲染后仍未被替换"
            f"（原文 {text!r}）。常见原因：calc 判不了（如除零）或数字表缺该 id。"
            "按 FR-024 显式报错，不把槽位原文写进产物"
        )
    return rendered


def substitute_texts(
    values: Sequence[str],
    number_table: Mapping[str, Any],
    *,
    leftover_probe: Callable[[str, Any], str | None] | None = None,
) -> tuple[str, ...]:
    """`substitute_text` 的元组版（表头/数据行/类目等 `tuple[str, ...]` 字段）。"""
    return tuple(substitute_text(value, number_table, leftover_probe=leftover_probe)
                 for value in values)
