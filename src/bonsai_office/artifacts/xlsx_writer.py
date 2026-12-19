"""xlsx 写入器（T053 / task-37）：真工作簿 + 真单元格 + 数值保真。

## ★本模块的职责边界（**窄，但这是刻意的**）

**只做「数值保真」的搬运，不做任何判定。**

| 做 | 不做 |
|---|---|
| 把 `SheetContent.blocks` 写成真工作表 | ❌ 不判定合计对不对 |
| 数值单元格写成**真数值**（Excel 可参与计算） | ❌ 不重算合计、**不覆盖**模型给的值 |
| 表名确定性清洗 + **留痕** | ❌ 不静默截断 / 不静默改名 |
| 回读证据（`read_sheet_views`） | ❌ 不 raise 内容缺陷 |

## ★★为什么不"重算并覆盖"（FR-019 写入侧的关键论证）

设计报告 §2.3 的三条理由，其中第一条是决定性的：

```
若写入器把模型给的错合计改成正确值
  ⇒ 产物里的合计【永远正确】
  ⇒ gates/arithmetic 的 _check_horizontal_totals_with_spec 【永远看不到不符】
  ⇒ 那条判据从"防线"退化成"永远 pass 的装饰"
```
**⇒ 这是 R-65 的【上游形态】**：R-65 是"数据只在几何里 ⇒ 溯源看不见"；
**本形态是"写入器把错值改对了 ⇒ 判据永远看不到错"。**
**⚠️ 而且它更难发现：门禁每次都 pass，看不出它已经不会 fail 了。**

**★并且静默覆盖是 FR-024 明文禁止的**：
> FR-024 失败必须显式：不得静默降级、静默截断、静默回退。

**⇒ 判定归 `gates/arithmetic`（①核对侧，已接通且经 task-34 承载实测载重）。**

## ⚠️ 由此产生的已知依赖（**必须如实登记**，见设计报告 §6.2）

**FR-019 的【写入侧】不由本模块满足** —— 它属于 ⑦ 宿主写入（宿主先算再写）。
本模块只满足 **FR-019 的【核对侧可达性】**：让门禁能看见 xlsx 的表。

**⇒ 前瞻风险（Lead 追加登记）**：⑦ 落地后，若宿主用**同一批行数据**算合计、
门禁也用**同一批行数据**重算 ⇒ 两侧必然一致 ⇒ **横向合计判据【按构造】变成空真**。
**⇒ 必须在 ⑦ 落地前给合计格加【来源标记】**（宿主算的 / 模型给的），
门禁只对"模型给的"做判定（R-77：判据必须知道值的来源，否则无法区分"谁错"）。
**本模块不为 ⑦ 实现该标记，但把这条依赖写在这里，避免它被遗忘。**

## 数值保真（**本模块唯一真实的技术风险**）

**实测 openpyxl 往返精度**（写 → 读回）：
```
  0.30000000000000004   → 0.3                   ★不再精确相等
  1.2345678901234568e+17 → 1.234567890123457e+17 ★不再精确相等
  0.12345678901234568   → 0.1234567890123457    ★不再精确相等
  ★3/10 个值往返后不再精确相等（openpyxl 只存 ~16 位有效数字）
```
**⇒ 但门禁容差是 `REL_TOLERANCE = 1e-9`（`gates/arithmetic.py`），
而截断误差 ~1e-16 相对 ⇒ 【余量 7 个数量级】** ✅
**⇒ 只要不把数值写成文本、不四舍五入、不 `round()` 格式化，就不会造成误报 `fail`（R-55）。**

## 表名清洗（**必须自己做，openpyxl 的行为不够**）

实测 openpyxl：
```
  'bad[name]'  → ★ValueError: Invalid character [ found in sheet title
  'has/slash'  → ★ValueError: Invalid character / found in sheet title
  ''           → ★ValueError: Title must have at least one character
  'a'*40       → ★只 warn（不报错）⇒ 产出【某些应用读不了】的文件
```
**⇒ 前三种会响亮失败，第四种是【静默质量缺陷】** ——
故本模块**自己截断到 31 字符**，并**把每一次改写都记进 `renames` 留痕**（FR-024）。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Sequence

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter

from bonsai_office.artifacts import slots as _slots
from bonsai_office.artifacts.content import SheetContent, TableContent
from bonsai_office.artifacts.pptx_writer import _SLOT_MAYBE_RE

#: Excel 表名的非法字符（实测 openpyxl 对它们抛 `ValueError`）。
_ILLEGAL_TITLE_CHARS = r"[]:*?/\\"

#: Excel 表名长度上限。**openpyxl 只 warn 不报错** ⇒ 必须自己截断。
_MAX_TITLE_LEN = 31

#: 回落到「第 N 张表」时的模板（表名为空或清洗后为空时使用）。
_FALLBACK_TITLE = "Sheet{n}"


# ---------------------------------------------------------------------------
# ★槽位残留守卫（task-73）：写入器遇槽位 ⇒ 显式拒绝（FR-024 fail-closed）
# ---------------------------------------------------------------------------
#
# ## 缺陷来源（run3 实测，plan.md §14.13）
#
# `run3/eval-agr6_021-docx-048` 等 **3 份 xlsx 产物**把**未替换的槽位原文**
# 直接交付用户：
#     xl/worksheets/sheet1.xml: <c r="E6" t="inlineStr"><is><t>{calc:sum(n1,n2,n3)}</t>
# 同行 B6/C6/D6 已由**宿主表格通道**算出（4440/622.2/2762.6），**只有 E6 留槽位**
# ⇒ 两条机制在同一产物里并存且不一致（§14.1 被越界的铁证）。
# 该条目 **exit=1、无任何门禁报红** ⇒ **fail-open，FR-024 违规**。
#
# ## 为什么是"拒绝"而不是"替它替换"（Lead 预裁定）
#
# xlsx 的数字走**宿主表格通道**（`total_row_spec`），与**文本槽位**是两条独立机制。
# 在此处替它求值会让两条机制**混流** —— 而 run3 正是要证明"文本槽位机制"是否有效，
# 混流会让 A/B 归因变脏。⇒ 写入器只**显式拒绝**。
#
# ## ★为什么守卫在【输入级】扫，而不是写完再扫产物（实测得出）
#
# 直觉做法是"写完产物 → 扫 XML → 有槽位就删文件"。**实测那样会漏**：
# ```
# 输入 caption="{calc:sum(n1,n2)}"  → 产物表名="{calcsum(n1,n2)}"
#                                        ★冒号被 Excel 非法字符清洗吃掉
# ⇒ 产物里 "{calc:" 已【不存在】⇒ 产物级扫描查不出来
# ```
# 而该表名**确实被写进了产物**（读者可见）⇒ 这是真实泄漏路径。
# ⇒ 守卫必须在**输入级**扫（也顺带保证"拒绝时一个字节都不写"，fail-closed 更干净）。
#
# ## ★只守【真正被写入产物】的出口（否则是假阳性，R-55）
#
# 出口清单是**逐个字段注入标记实测**得出的，不是照抄字段名（**实测表见
# `tests/test_slot_residue_guard.py`**）。关键差别：
# `SheetContent.title` 与 `TableContent.aggregation_derivation`
# **从未被本写入器写入产物**（标记注入实测 `进产物: False`）
# ⇒ 守它们会拒绝一份**产物干净**的输入 = 过度收紧。
# **⇒ 它们各自是另一个缺陷（静默丢弃），已在回报里单独列出，不在本守卫范围。**
#
# ⚠️ **新增文本字段的人请注意**：本清单是**登记表**，漏一处 = 那个出口静默泄漏。
# `tests/test_slot_residue_guard.py::test_guard_rejects_exactly_the_measured_outlets`
# 会**逐字段实测**「注入标记后是否真进产物」并与守卫行为对账：
# 新增字段若会进产物而没进本清单 ⇒ 变红（静默泄漏）。

#: 槽位标记的**粗筛**（刻意比权威文法宽 —— 守卫要**敏感**，不是要精确）。
#:
#: ⚠️ **这不是第二套文法**（R-50）：槽位文法的唯一权威是
#: `orchestration.numbers.SLOT_TEXT_RE`，pptx 写入器用它做替换后的精确复查。
#: 本正则只判"这里像不像一个槽位"，**刻意宁枉勿纵**：
#: 连**写坏了的**槽位（如 `{calc:sum(}`、未闭合）也要拦住 ——
#: 那种东西同样不该交付给用户，而精确文法恰恰**匹配不到**它。
#:
#: ★**直接复用** `pptx_writer._SLOT_MAYBE_RE`（同一个 pattern 对象）而不是抄一份：
#: 同一判据写三遍 ⇒ 第 4 处迟早出现（见 `chart_categories.py:14` 记过的教训），
#: 且三处漂移时**每处各自测自己、没有任何测试会变红**。
#: 由 `test_slot_residue_regex_is_identical_across_all_three_writers` 钉住"同一对象"。
#:
#: ⚠️ **实测补充（与 pptx 的判据差异，别误读为不一致）**：pptx 是"先替换、后按
#: **精确文法**复查"，故**非法文法形态**（`{calc:k1}`、未闭合）在 pptx 上
#: **不会被拦**、原文会进产物（实测，已冻结为已知缺口，见
#: `test_pptx_malformed_slot_forms_are_a_known_uncovered_gap`）。
#: xlsx/docx 走的是**入口粗筛拒绝**，故这类形态**被拦住**。
#: 两者都符合各自任务书的裁定；差异来源是**复查用的判据不同**，不是形态漂移。
SLOT_RESIDUE_RE = _SLOT_MAYBE_RE


class XlsxWriteError(Exception):
    """写入器自身的失败（结构性，不是内容缺陷）。

    ⚠️ **本类不得用于"合计写错"这类内容缺陷** —— 那属门禁判定（退出码 1），
    写成写入器异常会把它降级成运行时错误（退出码 3），并触发 R-62
    （单条目失败抹掉同批成功记录）。
    """


def find_slot_residue(texts: Any) -> str | None:
    """在若干文本里找**第一个**残留槽位标记；没有 ⇒ `None`。

    返回**匹配到的原文片段**（供错误消息点名"是哪个槽位"），
    而不是布尔值 —— 只报 True/False 的错误消息无法定位问题（R-71）。
    """
    if isinstance(texts, str):
        texts = (texts,)
    for text in texts:
        if not isinstance(text, str) or not text:
            continue
        match = SLOT_RESIDUE_RE.search(text)
        # ★写坏的槽位（`>=n1`）不命中粗筛，同一守卫一并拦（详见 artifacts/slots.py）
        mangled = _slots.find_mangled_slot(text) if match is None else None
        if mangled is not None:
            return mangled
        if match is not None:
            # 截到最近的 `}`，让消息里能看到完整槽位（便于定位）
            tail = text[match.start():]
            end = tail.find("}")
            return tail[: end + 1] if end >= 0 else tail[:40]
    return None


def _table_text_outlets(table: TableContent) -> list[str]:
    """一张表里**会被写入产物**的全部文本（顺序稳定，供扫描用）。"""
    texts: list[str] = list(table.header)
    for row in table.rows:
        texts.extend(row)
    texts.append(table.caption)
    return texts


def table_has_slots(table: TableContent) -> bool:
    """一张表里**是否可能出现**槽位（粗筛）。理由同 `pptx_writer.deck_has_slots`：
    无槽位时走与改动前**完全相同**的路径（R-55）。"""
    return any(_slots.has_slot_marker(text) for text in _table_text_outlets(table) if text)


def substitute_table_slots(table: TableContent, number_table: Any) -> TableContent:
    """把表里的槽位替换成宿主裁定的值（§14.4 / R-185）。

    与 `docx_writer.substitute_doc_slots` 同一套理由与同一份实现
    （`artifacts.slots`）：之前 xlsx **也只有守卫、没有替换**，
    而提示词对所有 kind 都注入槽位规则 ⇒ 材料含数字时 xlsx 请求同样必然失败。

    覆盖 `header` / `rows` / `caption` —— 与 `_table_text_outlets`（守卫登记表）逐字一致。
    """
    def _sub(text: str) -> str:
        # ★同 docx：粗筛用 `has_slot_marker`，否则写坏的槽位会被跳过后被守卫拒绝。
        if not text or not _slots.has_slot_marker(text):
            return text
        try:
            return _slots.substitute_text(text, number_table)
        except _slots.SlotSubstitutionError as error:
            raise XlsxWriteError(str(error)) from error
        except KeyError as error:
            # ★R-185：`dispatch` 在**没有 materials** 时给的是**空表** `{}`，
            # 空表意味着"一个 id 都查不到" ⇒ `render_slots_in_text` 抛 `KeyError`。
            # 必须转成写入器自己的错误类型并**点名槽位原文**（R-71）：
            # 裸 `KeyError: 'n1'` 既不是本产物的错误类型，也说不出是哪个字段写坏了，
            # 而调用方（隔离层/门禁）正是按错误类型与文本判定的。
            raise XlsxWriteError(
                f"槽位无法求值：{text!r}（数字表里查不到 id {error}；"
                "常见原因：materials 缺失导致空表、或模型写了不存在的 id）"
                "按 FR-024 显式拒绝，不把槽位原文交付给用户"
            ) from error

    return replace(
        table,
        header=tuple(_sub(cell) for cell in table.header),
        rows=tuple(tuple(_slots.strip_value_prefix(_sub(cell)) for cell in row) for row in table.rows),
        caption=_sub(table.caption),
    )


def assert_no_slot_residue(table: TableContent, *, sheet_index: int) -> None:
    """★task-73 守卫：表里出现槽位 ⇒ 抛 `XlsxWriteError`（fail-closed）。

    调用点在 `render_sheet()` **最前面** ⇒ 拒绝时**一个字节都不写**
    （不会留下半成品文件让下游误以为"产出了"）。
    """
    residue = find_slot_residue(_table_text_outlets(table))
    if residue is None:
        return
    raise XlsxWriteError(
        f"第 {sheet_index} 张工作表里出现【未替换的槽位标记】{residue!r}："
        "槽位**替换后仍然残留** ⇒ 判不了（数字表缺该 id，或 calc 除零等）；"
        "⚠️ R-185 之后 xlsx **已支持**槽位替换（`substitute_table_slots`），"
        "故正常路径不会走到这里；走到这里说明**替换本身失败**。"
        "按 FR-024 显式拒绝，不把槽位原文交付给用户"
        "（run3 实测缺陷：3 份 xlsx 产物把 `{calc:sum(n1,n2,n3)}` 直接交付，"
        "同行的宿主通道却已算出数值 ⇒ 两条机制在同一产物里不一致）。"
        "若这是模型输出，应收紧提示词/契约让它别在 xlsx 里写槽位。"
    )


@dataclass(frozen=True)
class XlsxRenderResult:
    """`render_sheet()` 的富返回 —— **含全部留痕**。

    `write_xlsx()` 是薄入口（只返回 `Path`），需要留痕的调用方用本结果。
    """

    path: Path
    #: 实际写入的表名（清洗/去重/截断**之后**的）。
    sheet_names: tuple[str, ...]
    #: ★留痕：每一次表名改写 `(原始名, 最终名, 原因)`。空 = 未改写。
    #: **FR-024：不得静默截断/静默改名** ⇒ 凡改写必在此留痕。
    renames: tuple[tuple[str, str, str], ...] = ()
    #: 写成**数值**的单元格数（Excel 可参与计算）。
    numeric_cells: int = 0
    #: 写成**文本**的单元格数（含表头与非数值内容）。
    text_cells: int = 0


def _clean_title(raw: str, index: int, used: set[str]) -> tuple[str, str | None]:
    """把 `raw` 清洗成一个合法且唯一的 Excel 表名。

    Returns:
        `(最终表名, 改写原因)`；未改写时原因为 `None`。

    清洗步骤（**每一步都可能留痕**）：
      1. 剔除非法字符 `[]:*?/\\`
      2. 截断到 31 字符（**openpyxl 只 warn ⇒ 必须自己做**）
      3. 空 ⇒ 回落 `Sheet{n}`
      4. 与已用名重复 ⇒ 加数字后缀
    """
    reasons: list[str] = []

    cleaned = raw
    if not cleaned.strip():
        cleaned = _FALLBACK_TITLE.format(n=index)
        reasons.append("表名为空")
    else:
        stripped = re.sub(f"[{re.escape(_ILLEGAL_TITLE_CHARS)}]", "", cleaned)
        if stripped != cleaned:
            reasons.append(f"剔除 Excel 非法字符（{_ILLEGAL_TITLE_CHARS}）")
            cleaned = stripped
        if not cleaned.strip():
            cleaned = _FALLBACK_TITLE.format(n=index)
            reasons.append("清洗后为空")
        elif len(cleaned) > _MAX_TITLE_LEN:
            cleaned = cleaned[:_MAX_TITLE_LEN]
            reasons.append(
                f"截断到 {_MAX_TITLE_LEN} 字符"
                "（openpyxl 对超长表名只 warn，会产出某些应用读不了的文件）"
            )

    # 去重：Excel 表名必须唯一。⚠️ 不去重 openpyxl 会**静默改名** ⇒ 那才是真静默。
    base = cleaned
    suffix = 2
    while cleaned in used:
        tail = f"({suffix})"
        cleaned = base[: _MAX_TITLE_LEN - len(tail)] + tail
        reasons.append("与已有表名重复")
        suffix += 1
    used.add(cleaned)

    return cleaned, ("；".join(reasons) if reasons else None)


#: 「只有符号」的单元格：`>` / `>=` / `+` / `≤` …… 没有任何字或数字可读。
#: 这类格子在交付物里等于空白，但会让门禁「没有数字可审」而放行。
_SYMBOL_ONLY_RE = re.compile(r"^[><+＋＞＜]+$")


def count_symbol_only_cells(rows: tuple[tuple[str, ...], ...]) -> int:
    """数一份表里有几个「纯符号格」。"""
    hits = 0
    for row in rows:
        for cell in row:
            if isinstance(cell, str) and cell.strip() and _SYMBOL_ONLY_RE.match(cell.strip()):
                hits += 1
    return hits


def _parse_number(text: str) -> float | None:
    """把单元格文本解析成数值；不是数值 ⇒ `None`。

    ⚠️ **只做解析，不做判定** —— 解析失败（如 `"—"`、`"N/A"`、空串）就当文本写，
    **绝不填 0**（填 0 会凭空造出一个数字，属静默编造，宪法 6.3）。
    """
    candidate = text.strip()
    if not candidate:
        return None
    # 容忍常见的千分位与百分号外衣，但**不**容忍"含中文/字母"的混杂串
    # （如 `"约 700"`）—— 那类应当原样保留为文本，避免把说明文字变成数字。
    normalised = candidate.replace(",", "").replace("，", "")
    percent = normalised.endswith("%")
    if percent:
        normalised = normalised[:-1]
    try:
        value = float(normalised)
    except ValueError:
        return None
    if percent:
        value /= 100.0
    return value


def _cell_value(text: str) -> tuple[Any, bool]:
    """单元格文本 → 写入值。返回 `(值, 是否写成数值)`。"""
    number = _parse_number(text)
    if number is None:
        return text, False
    # 整数值写成 int：Excel 里显示为 `700` 而不是 `700.0`，且往返更稳。
    if number.is_integer() and abs(number) < 2**53:
        return int(number), True
    return number, True


def _display_width(text: str) -> int:
    """Estimate Excel column width units without changing cell content.

    Full-width East Asian characters occupy about two Latin width units.
    Newlines are measured per line because Excel wraps within a cell.
    """
    widths = []
    for line in text.splitlines() or [text]:
        width = 0
        for char in line:
            if unicodedata.combining(char):
                continue
            width += 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
        widths.append(width)
    return max(widths, default=0)


def render_sheet(sheet: SheetContent, xlsx_path: str | Path,
                 number_table: Any = None) -> XlsxRenderResult:
    """把 `SheetContent` 写成真 `.xlsx`，并返回**含留痕**的结果。

    ⚠️ 本函数**不做任何判定、不重算、不覆盖**（见模块 docstring 的论证）。
    """
    if not isinstance(sheet, SheetContent):
        raise XlsxWriteError(
            f"render_sheet 需要 SheetContent，收到 {type(sheet).__name__}"
        )
    if not sheet.blocks:
        # content.SheetContent.__post_init__ 已挡，这里是第二道（防直接构造绕过）
        raise XlsxWriteError("工作簿没有任何工作表，拒绝产出空壳文件（fail-closed）")

    # ★task-73：槽位残留守卫，**必须在任何写入动作之前**（fail-closed 的干净形态：
    # 拒绝时一个字节都不写，不留半成品让下游误以为"产出了"）。
    # 放在这个位置还有第二个好处：它在 `path.parent.mkdir()` 之前，
    # 连输出目录都不会被创建。
    # ★R-185：槽位替换 **先于** 守卫（与 pptx/docx 同序）。
    # `number_table is None` ⇒ 完全不碰替换，旧调用路径逐字节不变（R-55）。
    if number_table is not None:
        blocks = tuple(
            substitute_table_slots(table, number_table) if table_has_slots(table) else table
            for table in sheet.blocks
        )
        if blocks != sheet.blocks:
            sheet = replace(sheet, blocks=blocks)

    for index, table in enumerate(sheet.blocks, start=1):
        assert_no_slot_residue(table, sheet_index=index)

    path = Path(xlsx_path)
    workbook = Workbook()
    # 默认会有一张空表；逐张替换，最后删掉它。
    default_sheet = workbook.active

    names: list[str] = []
    renames: list[tuple[str, str, str]] = []
    used: set[str] = set()
    numeric = 0
    text = 0

    for index, table in enumerate(sheet.blocks, start=1):
        final, reason = _clean_title(table.caption, index, used)
        names.append(final)
        if reason is not None:
            renames.append((table.caption, final, reason))

        symbols = count_symbol_only_cells(table.rows)
        if symbols >= 2:
            raise XlsxWriteError(
                f"表格「{final}」里有 {symbols} 个格子只有符号（如 `>` / `+`），没有任何可读数值 —— "
                "这通常是模型在数值格写了占位符，不作为交付物；请重跑一次，"
                "或在请求里点名要哪几列数字。"
            )

        worksheet = workbook.create_sheet(title=final)
        written_cells: list[Any] = []
        column_widths: dict[int, int] = {}
        for row_index, row in enumerate((table.header,) + tuple(table.rows), start=1):
            for column_index, cell_text in enumerate(row, start=1):
                value, is_number = _cell_value(_slots.strip_value_prefix(cell_text))
                cell = worksheet.cell(row=row_index, column=column_index, value=value)
                written_cells.append(cell)
                column_widths[column_index] = max(
                    column_widths.get(column_index, 0),
                    _display_width("" if value is None else str(value)),
                )
                if is_number:
                    numeric += 1
                else:
                    text += 1

        # The default 8.43-character columns made long labels overlap adjacent
        # values in actual LibreOffice renders. Size from visible text and wrap;
        # never truncate or rewrite cell values. Only touch cells emitted by the
        # writer; styled blank cells would inflate OOXML cell counts on ragged tables.
        for column_index, display_width in column_widths.items():
            worksheet.column_dimensions[get_column_letter(column_index)].width = min(
                max(display_width + 2, 10), 48
            )
        for cell in written_cells:
            if cell.value is not None and cell.value != "":
                cell.alignment = Alignment(wrap_text=True, vertical="top")

    workbook.remove(default_sheet)
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)

    return XlsxRenderResult(
        path=path,
        sheet_names=tuple(names),
        renames=tuple(renames),
        numeric_cells=numeric,
        text_cells=text,
    )


def write_xlsx(sheet: SheetContent, xlsx_path: str | Path,
               number_table: Any = None) -> Path:
    """★`dispatch.GENERATOR_SPECS` 声明的入口。

    **形参名 `sheet` / `xlsx_path` 必须与声明逐字一致**（`dispatch.py:133-135`）——
    该处有守卫，不符会在交付当天变红。测试用 `inspect.signature` 锁死。
    """
    return render_sheet(sheet, xlsx_path, number_table=number_table).path


# ---------------------------------------------------------------------------
# 回读（FR-015 的独立证据链）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SheetRoundTripView:
    """从**真实产物**读回的一张工作表。"""

    name: str
    rows: tuple[tuple[Any, ...], ...] = ()

    def to_view(self) -> dict[str, Any]:
        """转成 `artifact_pages()` / `normalize_slides()` 的输入项（R-107 修）。

        ## ★为什么必须有这个方法（而不是"在 `_VIEW_PROVIDERS` 里登记一下就够了"）

        `gates/report.py` 的 `_VIEW_PROVIDERS` 里，pptx/docx 的读回视图都带 `to_view()`：
        ```
        pptx: RoundTripView.to_view()    → {"kind","title","paragraphs"}
        docx: DocRoundTripView.to_view() → 同型
        ```
        而 `crosscheck` 取视图的方式是
        `view.to_view() if hasattr(view, "to_view") else view`
        —— **没有 `to_view()` 的视图会被【原样透传】**，而 `artifact_pages()` 认不得
        `{"name","rows"}` 这个形状 ⇒ 返回 `None` ⇒ 被记成「**读不出文本**」
        ⇒ 在 fail-closed 下等于**拒交**。

        **⇒ Lead 实测后果**：只登记 `_VIEW_PROVIDERS` 而**不**加这个方法，
        `crosscheck` 依然报「共 2 份产物，其中 1 份读不出文本」——
        **任何含 xlsx 的多产物运行都无法通过 FR-021 跨产物一致性。**
        ⇒ **"接线"与"形状适配"是两件必须同时做的事**（这是 R-107 的完整形态）。

        ## 形状约定

        与 pptx 同型：`kind` / `title` / `paragraphs`。
        单元格值**全部转成字符串并逐行拼接** —— 这样门禁的数字扫描
        （`provenance` 的带标签数字、`crosscheck` 的跨产物比对）才能看到 xlsx 里的数。
        """
        lines: list[str] = []
        for row in self.rows:
            cells = ["" if cell is None else str(cell) for cell in row]
            line = " ".join(cell for cell in cells if cell)
            if line.strip():
                lines.append(line)
        return {
            "kind": "table",
            "title": self.name,
            "paragraphs": lines,
        }


def read_sheet_views(path: str | Path) -> list[SheetRoundTripView]:
    """用 `openpyxl` 从**已落盘的产物**读回工作表。

    **这是独立证据链**：`write_xlsx` 的返回值不构成证据 ——
    "我写了我以为的东西"与"文件里确实有那个东西"是两件事（FR-015）。
    """
    file_path = Path(path)
    if not file_path.exists():
        raise XlsxWriteError(f"产物不存在，无法回读：{file_path}")
    workbook = load_workbook(file_path, data_only=True)
    views: list[SheetRoundTripView] = []
    for name in workbook.sheetnames:
        worksheet = workbook[name]
        rows = tuple(
            tuple(cell for cell in row)
            for row in worksheet.iter_rows(values_only=True)
        )
        views.append(SheetRoundTripView(name=name, rows=rows))
    workbook.close()
    return views


def numeric_round_trip_error(
    sheet: SheetContent, path: str | Path
) -> list[tuple[str, str, Any, float]]:
    """★数值保真检查：产物里的数值 vs 内容里的数值。

    Returns:
        不一致项 `(表名, 单元格文本, 读回值, 期望值)`；空 = 全部保真。

    **用途**：证明"写入器没有把数值写坏"（门禁容差 1e-9，实测余量 7 个数量级）。
    ⚠️ 它**不是**门禁判据的替代 —— 它只回答"搬运是否无损"，
    不回答"合计对不对"（后者归 `gates/arithmetic`）。
    """
    views = read_sheet_views(path)
    mismatches: list[tuple[str, str, Any, float]] = []
    by_name = {view.name: view for view in views}

    used: set[str] = set()
    for index, table in enumerate(sheet.blocks, start=1):
        final, _ = _clean_title(table.caption, index, used)
        view = by_name.get(final)
        if view is None:
            continue
        expected_rows = (table.header,) + tuple(table.rows)
        for row_index, row in enumerate(expected_rows):
            if row_index >= len(view.rows):
                break
            actual_row = view.rows[row_index]
            for column_index, cell_text in enumerate(row):
                if column_index >= len(actual_row):
                    break
                expected = _parse_number(cell_text)
                if expected is None:
                    continue          # 文本格不参与数值保真比对
                actual = actual_row[column_index]
                if not isinstance(actual, (int, float)) or isinstance(actual, bool):
                    mismatches.append((final, cell_text, actual, expected))
                    continue
                if float(actual) != expected:
                    mismatches.append((final, cell_text, actual, expected))
    return mismatches
