"""docx 写入器（T049）：真表格 + 真图形 + Markdown → 真富文本。

## 设计立场：版式由确定性代码裁定，模型只填内容

与 `pptx_writer.py` 同源。docx 的"版式"退化为**块的顺序与样式**：

| 内容 | 呈现 |
|---|---|
| `DocContent.title` | 文档标题（`Title` 样式） |
| 每个 `SlideContent.title` | 一级标题（`Heading 1`） |
| `paragraph` | 正文段落（Markdown 解析后按 run 加粗/斜体） |
| `bullets` | `List Bullet` / `List Number` |
| `table` | **真表格对象**（`<w:tbl>`，`Table Grid` 样式） |
| `chart` | **真图形**（原生 OOXML chart part，`word/charts/chartN.xml`） |

## 为什么图表走「原生 chart」而不是「插图片」

与 `pptx_writer.py` 的同名裁决一致，且本机实测更严：

- `python-docx 1.2.0` **没有**原生图表 API（`add_chart` 不存在），
  但 OOXML 的 `word/charts/chartN.xml` 与 pptx 侧的 `ppt/charts/chartN.xml` **同源同格式**；
- **实测（本机）**：`/usr/bin/convert`（ImageMagick）栅格化 `chart.py` 的 SVG 时
  **把 `<text>` 整段丢弃** —— 只有矩形/线条被画出来，中文标签与图题**全部消失**。
  差分实验证据：同一组柱子、只改标题（`甲甲甲甲` vs `乙乙乙乙`），
  两张 PNG **逐像素完全相同**（差异像素 = 0，黑像素均 183748）。
  根因也定位到了：`chart.py` 输出的 `font-family` 是**逗号分隔字体列表**，
  ImageMagick 的内建 MSVG 渲染器解析不了 → 整段文本被跳过；
  改成单个字体名后同一实验差异像素 = 1184（文本回来了）。
  **但我们不能依赖它**：`cairosvg`/`rsvg-convert` 都没装，而 T042 要求零新依赖。
- 结论：**不用截图、不用栅格图**。图表写成**原生 chart part** ——
  真矢量、可在 Word 里编辑、且文本在 XML 里**可回读**（门禁能验）。

所以 SVG 依旧由 `chart.py` 生成并**作为旁路产物落盘**（`svg_dir` 参数），
但**不参与 docx 的图形呈现** —— 这是如实取舍，不是把 SVG 假装成图片混进去。

## 占位符不静默修补（宪法）

模型输出的 `[您的姓名]` 这类占位文本 **原样写入产物**，由门禁 `placeholder` 拦截。
写入器**不得**自作主张删掉 —— 那会掩盖模型缺陷（`pptx_writer.py` 同款裁决）。

## 回读契约（谁读回去、怎么读）

产物必须能被回读喂给门禁。本模块提供**两条独立证据链**，同一份 `DocRoundTripView` 类型：

| 函数 | 证据链 | 能看见 |
|---|---|---|
| `read_doc_views()` | `python-docx` 对象模型 | 段落、真表格、图表（经 part rels） |
| `read_doc_xml_views()` | `zipfile` + `lxml` 读 **OOXML 原文** | 同上，但绕过 python-docx |

两条路径**必须看到同一份内容**（测试 `test_both_readback_paths_agree` 锁这一点）。
第二条链的价值：`python-docx` 的读回是"它自己写的它自己读"，
无法排除"对象有内容、序列化时丢了"这类缺陷；读 zip 里的 XML 原文才是独立证据。

## 顺序保真

`content.py` 按 `heading` 切分节（section），**节内** table/chart 各至多一个
（`doc_from_item` 已响亮拒绝重复与互斥组合）。本写入器**严格按 `DocContent.blocks`
给定的顺序**渲染，**不另造一套顺序语义、不做重排**。

正文里的 Markdown 标题（`## x`）会被**降一级**渲染（`## x` → `Heading 2`），
以保证 `Heading 1` 唯一地表示"节的标题" —— 回读时据此切分节，
避免"节标题"与"正文里的标题"混淆。这是**保内容、不保语法层级**的取舍，
故 `## x` 的文本照旧出现在产物里（无损）。
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterator

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from docx.table import Table as DocxTable
from docx.text.paragraph import Paragraph as DocxParagraph

from bonsai_office.artifacts import slots as _slots
from bonsai_office.artifacts.chart import ChartRenderError, render_svg
from bonsai_office.artifacts.chart_categories import (
    category_labels_or_placeholder,
    title_with_gap_note,
)
from bonsai_office.artifacts.content import (
    ChartContent,
    DocContent,
    SlideContent,
)
from bonsai_office.artifacts.pptx_writer import _SLOT_MAYBE_RE, parse_markdown

__all__ = [
    "DocxWriteError",
    "DocxRenderResult",
    "DocRoundTripView",
    "BLOCK_TITLE_STYLE",
    "KIND_STYLES",
    "PREAMBLE_KIND",
    "doc_to_render_views",
    "read_doc_views",
    "read_doc_xml_views",
    "render_doc",
    "write_docx",
    # ★task-73 槽位残留守卫（登记纪律见 pptx_writer.__all__ 同款注释）
    "SLOT_RESIDUE_RE",
    "find_slot_residue",
    "block_text_outlets",
    "doc_text_outlets",
    "assert_no_slot_residue",
    # ★R-185：槽位替换（与 pptx 对齐）。守卫只负责"替换后仍残留"这一种失败。
    "doc_has_slots",
    "substitute_doc_slots",
]


class DocxWriteError(RuntimeError):
    """产物无法如实写出时抛出（结构不可识别 / 内容缺失到无法成文）。"""


# ---------------------------------------------------------------------------
# ★槽位残留守卫（task-73）：写入器遇槽位 ⇒ 显式拒绝（FR-024 fail-closed）
# ---------------------------------------------------------------------------
#
# ## 为什么 docx 要一起做（run3 实测零残留，但同属一个机制）
#
# run3 全量扫描：3 文件 / 7 实例 / **100% xlsx**，docx **零残留**。
# 但残留的成因是「**文本槽位机制被越界到非 pptx 产物**」——
# docx 与 xlsx 同属"该机制本来不覆盖"的产物类型。
# **docx 这次零残留是运气（模型这次没往 docx 里写槽位），不是结构保证。**
# ⇒ 同判据同守卫，一次做对，防 run4 复发（Lead 预裁定）。
#
# ## 只守【真正被写入产物】的出口（实测得出，不是照抄字段名）
#
# 逐个字段注入标记实测（详见 `tests/test_slot_residue_guard.py`）：
#
# | 出口 | 进产物 | 是否守 |
# |---|---|---|
# | `doc.title` | ✅ | 守 |
# | `block.title` / `paragraph` / `bullets` | ✅ | 守 |
# | `table.header` / `rows` / `caption` | ✅ | 守 |
# | `chart.title` / `categories` / `series.name` | ✅ | 守 |
# | **`block.speaker_notes`** | **❌ 静默丢弃** | **不守** |
# | **`table.aggregation_derivation`** | **❌ 静默丢弃** | **不守** |
#
# ★后两个**不守**是刻意的：守一个"根本不会进产物"的字段，
# 会拒绝一份**产物干净**的输入 = 过度收紧（R-55）。
# ⚠️ 但"静默丢弃"本身是**另一个缺陷**（FR-024 同族），已单独列进回报，不在本守卫范围。
#
# ⚠️ **新增文本字段的人请注意**：本清单是**登记表**，漏一处 = 那个出口静默泄漏。
# `tests/test_slot_residue_guard.py::test_guard_rejects_exactly_the_measured_outlets`
# 会**逐字段实测**「注入标记后是否真进产物」并与守卫行为对账：
# 新增字段若会进产物而没进本清单 ⇒ 变红（静默泄漏）。

#: 槽位标记的粗筛 —— ★**直接复用** `pptx_writer._SLOT_MAYBE_RE`（R-50：同一判据
#: 不得有两份形态；同一正则写三遍 ⇒ 第 4 处迟早出现，`chart_categories.py:14`
#: 已记过这个教训）。三处共用**同一个 pattern 对象**，形态漂移在结构上不可能。
#:
#: ⚠️ 刻意比权威文法（`numbers.SLOT_TEXT_RE`）**宽**：守卫要**敏感**。
#: 连写坏的槽位（`{calc:sum(}`、未闭合）也拦 —— 那种东西同样不该交付，
#: 而精确文法恰恰匹配不到它。**这不是第二套文法**（R-50）。
SLOT_RESIDUE_RE = _SLOT_MAYBE_RE


def find_slot_residue(texts: Any) -> str | None:
    """在若干文本里找**第一个**残留槽位标记；没有 ⇒ `None`。

    返回**匹配到的原文片段**（供错误消息点名"是哪个槽位"）——
    只报 True/False 的错误消息无法定位问题（R-71）。
    """
    if isinstance(texts, str):
        texts = (texts,)
    for text in texts:
        if not isinstance(text, str) or not text:
            continue
        match = SLOT_RESIDUE_RE.search(text)
        if match is not None:
            tail = text[match.start():]
            end = tail.find("}")
            return tail[: end + 1] if end >= 0 else tail[:40]
        # ★写坏的槽位（`>=n1` / `>=calc:sum(...)`）不命中上面的粗筛，
        #   会擦过守卫直接进产物（实测 pptx 表格整列如此）。同一守卫一并拦。
        mangled = _slots.find_mangled_slot(text)
        if mangled is not None:
            return mangled
    return None


def block_text_outlets(block: SlideContent) -> list[str]:
    """一个节里**会被写入产物**的全部文本（顺序稳定，供扫描用）。

    ⚠️ **`speaker_notes` 刻意不在其中**：实测它**从未被本写入器写入产物**
    （标记注入 ⇒ `进产物: False`）。守它会误伤（R-55）。见上方登记表说明。
    """
    texts: list[str] = [block.title, block.paragraph, *block.bullets]
    table = block.table
    if table is not None:
        texts.extend(table.header)
        for row in table.rows:
            texts.extend(row)
        texts.append(table.caption)
    chart = block.chart
    if chart is not None:
        texts.append(chart.title)
        texts.extend(chart.categories)
        for series in chart.series:
            texts.append(series.name)
    return texts


def doc_text_outlets(doc: DocContent) -> list[str]:
    """整份文档里**会被写入产物**的全部文本。"""
    texts: list[str] = [doc.title]
    for block in doc.blocks:
        texts.extend(block_text_outlets(block))
    return texts


def doc_has_slots(doc: DocContent) -> bool:
    """文档里**是否可能出现**槽位（粗筛，不校验文法）。

    ★存在的唯一理由是**向后兼容（R-55）**：无槽位时 `render_doc` 走与改动前
    **完全相同**的代码路径 —— 连 `orchestration.numbers` 都不 import，
    因此"旧格式文本行为零变化"不依赖新代码的正确性，只依赖它**没被执行**。
    （与 `pptx_writer.deck_has_slots` 同一判据、同一理由。）
    """
    return any(_slots.has_slot_marker(text) for text in doc_text_outlets(doc) if text)


def substitute_doc_slots(doc: DocContent, number_table: Any) -> DocContent:
    """把文档里所有槽位标记替换成**宿主裁定**的文本（§14.4 / R-185）。

    ## 为什么必须有它（R-185 的根因）

    在它之前，docx **只有守卫、没有替换**：`render_doc` 第一件事是
    `assert_no_slot_residue` ⇒ 见到任何 `{num:…}` 就抛错；
    而 `prompt._render_number_table` **不按 kind 过滤** ⇒ 只要有数字表就要求模型写槽位。
    ⇒ **生产上只要材料含数字，docx 请求必然失败**。

    ## 替换发生在守卫**之前**

    顺序：`substitute_doc_slots` → `assert_no_slot_residue`。
    替换后仍残留（判不了）⇒ 守卫照样拒绝 —— 守卫没有被削弱，
    它现在只针对**真正替换不掉**的槽位，而不是"一切槽位"。

    ## 写入器**不做算术**（R-50 / R-123）

    求值与格式化全部委托 `artifacts.slots.substitute_text` →
    `orchestration.numbers.render_slots_in_text`。本函数只负责"找到字段、换掉、放回去"。

    ## 覆盖的字段 = 会被写进产物的字段

    与 `doc_text_outlets`（守卫的登记表）**逐字一致**：
    `title` / `block.title` / `paragraph` / `bullets` / `table.header`+`rows`+`caption`
    / `chart.title`+`categories`+`series.name`。
    ⚠️ `speaker_notes` 与 `aggregation_derivation` **不在其中**（实测不进产物，
    守它们会误伤 —— R-55），故也不替换。
    """
    def _sub(text: str) -> str:
        # ★粗筛必须用 `has_slot_marker`（合法 **或** 写坏）：只用合法文法筛，
        #   写坏的 `>=n7` 会被跳过、然后被守卫整份拒绝（实测 idx 44 ⇒ exit 3）。
        if not text or not _slots.has_slot_marker(text):
            return text  # 粗筛未命中 ⇒ 原样返回（逐字节相同）
        try:
            return _slots.substitute_text(text, number_table)
        except _slots.SlotSubstitutionError as error:
            # 错误类型**不混**：docx 路径只抛 DocxWriteError（R-55）
            raise DocxWriteError(str(error)) from error
        except KeyError as error:
            # ★R-185：`dispatch` 在**没有 materials** 时给的是**空表** `{}`，
            # 空表意味着"一个 id 都查不到" ⇒ `render_slots_in_text` 抛 `KeyError`。
            # 必须转成写入器自己的错误类型并**点名槽位原文**（R-71）：
            # 裸 `KeyError: 'n1'` 既不是本产物的错误类型，也说不出是哪个字段写坏了，
            # 而调用方（隔离层/门禁）正是按错误类型与文本判定的。
            raise DocxWriteError(
                f"槽位无法求值：{text!r}（数字表里查不到 id {error}；"
                "常见原因：materials 缺失导致空表、或模型写了不存在的 id）"
                "按 FR-024 显式拒绝，不把槽位原文交付给用户"
            ) from error

    def _sub_tuple(values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(_sub(value) for value in values)

    def _cell(value: str) -> str:
        # 表格数值格：去掉 `>=` / `≥` 这类比较运算符残渣（B5-2）。
        return _slots.strip_value_prefix(_sub(value))

    blocks: list[SlideContent] = []
    for block in doc.blocks:
        table = block.table
        if table is not None:
            table = replace(
                table,
                header=_sub_tuple(table.header),
                rows=tuple(tuple(_cell(cell) for cell in row) for row in table.rows),
                caption=_sub(table.caption),
            )
        chart = block.chart
        if chart is not None:
            chart = replace(
                chart,
                title=_sub(chart.title),
                categories=_sub_tuple(chart.categories),
                series=tuple(replace(series, name=_sub(series.name))
                             for series in chart.series),
            )
        blocks.append(replace(
            block,
            title=_sub(block.title),
            paragraph=_sub(block.paragraph),
            bullets=_sub_tuple(block.bullets),
            table=table,
            chart=chart,
        ))
    return replace(doc, title=_sub(doc.title), blocks=tuple(blocks))



def assert_no_slot_residue(doc: DocContent) -> None:
    """★task-73 守卫：文档里出现槽位 ⇒ 抛 `DocxWriteError`（fail-closed）。

    调用点在 `render_doc()` **最前面**（早于 `mkdir` 与任何写入）⇒
    拒绝时**一个字节都不写**，也不创建输出目录。
    """
    residue = find_slot_residue(doc_text_outlets(doc))
    if residue is None:
        return
    raise DocxWriteError(
        f"文档里出现【未替换的槽位标记】{residue!r}："
        "槽位**替换后仍然残留** ⇒ 判不了（数字表缺该 id，或 calc 除零等）。"
        "⚠️ R-185 之后 docx **已支持**槽位替换（`substitute_doc_slots`），"
        "故正常路径不会走到这里；走到这里说明**替换本身失败** —— "
        "查数字表是否含该 id、或该槽位是否写坏（未闭合/文法错）。"
        "按 FR-024 显式拒绝，不把槽位原文交付给用户。"
    )


#: 节标题样式：**按块的 kind 各建一个样式**，全部 `basedOn` `Heading 1`。
#:
#: 为什么要自建样式而不是统一用 `Heading 1`（这是我写回读时发现的**保真缺口**）：
#: `SlideContent.slide_kind`（`content`/`table`/`chart`…）是一等语义 ——
#: `pptx` 侧把它写进 slide 的 layout 并能回读；而 docx 侧若统一用 `Heading 1`，
#: 这个信息在产物里**根本不存在**，回读只能把每节都猜成 `content`。
#: 后果不是学术问题：`content_amount` 按 kind 决定豁免
#: （`PAGE_KINDS_WITHOUT_CONTENT_MINIMUM`），kind 认错就判错。
#: 故把 kind 写进样式名 —— 信息进产物，回读可还原，两侧保真度对等。
#:
#: 样式 `basedOn` `Heading 1`，故大纲级别/导航窗格/目录仍按标题工作。
KIND_STYLES: dict[str, str] = {
    "content": "Bonsai Content",
    "table": "Bonsai Table",
    "chart": "Bonsai Chart",
    "section": "Bonsai Section",
    "cover": "Bonsai Cover",
    "closing": "Bonsai Closing",
}

#: 节标题的**标准**样式名（`Heading 1`）。
#:
#: ⚠️ 保留它只作为**文档/对照用途**，不再参与回读判定 ——
#: 回读现在靠 `KIND_STYLES` 编出的专属样式名。
#:
#: **更正一条曾被写错的注释**：我一度在这里写「未识别样式（含 `Heading 1`）
#: 按 `content` 处理」，但实测 `_kind_of_style_name("Heading 1")` 返回 `None`
#: —— 即**根本没有这个兜底**。差别很要紧：`None` 意味着"这不是节标题"，
#: 于是一个用 `Heading 1` 排版的旧文档，其标题会被当成**正文**并入上一节
#: （静默改写结构），而不是被当成一节的开头。
#: 这不是缺陷（本写入器只承诺读回**自己写的**产物），
#: 但注释与行为不一致本身就是误导，故在此如实记下。
BLOCK_TITLE_STYLE = "Heading 1"

#: 文档标题（`DocContent.title`）归属的 kind。
#:
#: ⚠️ 这里**必须**是契约内的 kind。我最初自造了一个 `"preamble"` ——
#: 实测 `normalize_slides()` **不校验** kind 就放行（于是不报错、测试全绿），
#: 但 `"preamble" not in SLIDE_KINDS`：契约消费者（按 kind 分支的门禁、
#: 以后新增的格式）会踩到未定义值。**不报错 ≠ 合法**。
#: 改用契约已有的 `cover`：文档标题本就是**标题材料**，与 pptx 的封面页语义对应；
#: `content_amount` 的 `PAGE_KINDS_WITHOUT_CONTENT_MINIMUM` 也正是这样豁免它的
#: —— 于是"标题不参与内容量下限"这一判断**复用契约的既有裁定**，不另立一套。
#:
#: ⚠️ **跨模块耦合（Lead 实测指出，务必知悉）**：`"cover" ∈ EXEMPT_KINDS`，
#: 故 **docx 的标题节现在也算一个「豁免页」，会占掉一个豁免名额**。
#: 正常场景无害（实测：短标题 + 达标正文 → `pass`；+ 不足正文 → `fail`，正确）。
#: 但它让"**分母归零**"在 docx 侧更容易达成 —— 例如一份只有标题 + 若干
#: `cover`/`closing` 节、没有任何 `content` 节达标的文档。
#: 那种情形由 `content_amount` 的"分母为 0 → fail-closed"守卫兜住
#: （gate-smith 的 task-18）；**即本改动提升了那条守卫的重要性**。
#: 后人若改动此处，请一并复核那条守卫仍在 —— 否则这里就会变成 fail-open 的入口。
PREAMBLE_KIND = "cover"

#: 正文里的 Markdown 标题**起**层级（`# x` → 2 级），避免与节标题（1 级）撞车。
_MARKDOWN_HEADING_BASE = 1

#: 中日韩优先字体。写入 `w:rFonts` 的 `eastAsia`，否则中文在 Word 里回落成宋体/方框。
_CJK_FONT = "Microsoft YaHei"
_LATIN_FONT = "Calibri"

#: OOXML 命名空间（写 chart part / 读 document.xml 都要用）。
_NS_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_NS_C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
_NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS_WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_URI_CHART = "http://schemas.openxmlformats.org/drawingml/2006/chart"

_CHART_CT = (
    "application/vnd.openxmlformats-officedocument.drawingml.chart+xml"
)
_CHART_REL_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart"
)


# ---------------------------------------------------------------------------
# 写入器自己的防线（与 pptx_writer._assert_renderable 对称）
# ---------------------------------------------------------------------------


def _assert_renderable(block: SlideContent) -> None:
    """拒绝**写入器无法忠实呈现**的块（fail-closed，宪法 6.5）。

    ⚠️ **改内容模型的人必须先读这里：本函数与 `content.py` 是刻意的两份表达。**

    为什么写入器还要自己拦一次（与 `pptx_writer._assert_renderable` 同一理由）：
    `SlideContent` 可以被**直接构造**（`from_mapping`、dataclass 构造、别的调用方），
    **不经过** `doc_from_item`。实测这条旁路存在：

        SlideContent(slide_kind="content", title="T",
                     table=..., chart=...)   ← 直接构造，doc_from_item 拦不到

    若没有本层，被内容模型拒绝的组合只要绕过 `doc_from_item` 就会重新变成
    **静默改写**：`body_fields()` 把表格**固定**渲染在图表之前，
    于是 `[table, chart]` 与 `[chart, table]` 产出**完全相同** → 顺序被静默销毁。

    与 pptx 侧的差别（**如实说明**）：docx 的区块是顺序排列的，
    技术上"表格后跟图表"画得出来；但**输入顺序信息在 `SlideContent` 里已经不存在**
    （两个字段，无先后），写入器**无法知道**调用方想要哪个在前。
    任何渲染顺序都是**替调用方做结构决策** —— 按路线 B，结构决策属宿主骨架层。
    故与内容模型一致地**响亮拒绝**。
    """
    if block.table is not None and block.chart is not None:
        raise DocxWriteError(
            f"节「{block.title}」同时包含 table 与 chart：`SlideContent` 的两个字段"
            "没有先后信息，任何渲染顺序都是替调用方猜结构（表格总在前 = 静默改写）。"
            "请拆成两节（`doc_from_item` 同样拒绝该组合）。"
        )


# ---------------------------------------------------------------------------
# 回读视图
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DocRoundTripView:
    """从**产物**回读出来的归一化块视图。

    形状刻意与 `content.SlideContent.to_view()` 一致
    （`kind` / `title` / `paragraphs`），从而**同一份结构既能断言写入正确性，
    也能直接喂门禁**，避免"测试看到的形状"与"门禁接受的形状"两套。
    """

    index: int
    kind: str
    title: str
    paragraphs: tuple[str, ...]
    #: 汇总文本，便于断言"某个字符串确实出现在产物里"。
    text: str

    def to_view(self) -> dict[str, Any]:
        """转成 `normalize_slides()` / `content_amount.check()` 的输入项。"""
        return {
            "kind": self.kind,
            "title": self.title,
            "paragraphs": list(self.paragraphs),
        }


def doc_to_render_views(doc: DocContent) -> list[dict[str, Any]]:
    """**预期**视图：内容模型 → 门禁输入。

    与 `read_doc_views()`（产物侧）**同型**，两者一致即证明写入没有丢内容、没有变形。
    """
    return doc.to_views()


@dataclass
class DocxRenderResult:
    """一次渲染的结果。"""

    docx_path: Path
    #: 每节的标题（自证"结构由代码裁定"）。
    block_titles: list[str] = field(default_factory=list)
    #: 旁路落盘的 SVG（`svg_dir` 非空时才有）。
    svg_files: list[Path] = field(default_factory=list)
    #: 写入的 chart part 名（证明图表是真图形）。
    chart_parts: list[str] = field(default_factory=list)

    @property
    def block_count(self) -> int:
        return len(self.block_titles)


# ---------------------------------------------------------------------------
# 富文本
# ---------------------------------------------------------------------------


def _set_run_font(run: Any) -> None:
    """给 run 设中西文字体（中文若不设 `eastAsia`，Word 里会回落成方框/宋体）。"""
    run.font.name = _LATIN_FONT
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(f"{{{_NS_W}}}rFonts")
    if rfonts is None:
        rfonts = parse_xml(f'<w:rFonts {nsdecls("w")}/>')
        rpr.insert(0, rfonts)
    rfonts.set(f"{{{_NS_W}}}eastAsia", _CJK_FONT)


def _add_runs(paragraph: Any, runs: Any) -> None:
    """把 `InlineRun` 序列写成富文本 run。**保序、不丢字。**"""
    for run_spec in runs:
        if not run_spec.text:
            continue
        run = paragraph.add_run(run_spec.text)
        run.bold = bool(run_spec.bold)
        run.italic = bool(run_spec.italic)
        if getattr(run_spec, "code", False):
            run.font.name = "Consolas"
        else:
            _set_run_font(run)


def _add_text(container: Any, text: str, *, style: str | None = None) -> int:
    """把一段（可能含 Markdown 的）文本写进文档，返回写入的段落数。

    Markdown 的 `**粗**`/`*斜*`/`` `码` `` 被转成**真富文本**（run 级样式），
    **不把标记字面写进产物**。未识别的标记按 `parse_markdown` 的约定**原样保留**
    （不猜测、不丢弃）。
    """
    written = 0
    for line in parse_markdown(text):
        if line.heading_level is not None:
            # 正文里的 Markdown 标题降一级，让 Heading 1 唯一表示"节标题"
            level = min(line.heading_level + _MARKDOWN_HEADING_BASE, 6)
            paragraph = container.add_heading("", level=level)
        elif line.list_marker is not None:
            # `1.` → List Number；`•` → List Bullet
            bullet_style = "List Number" if line.list_marker.rstrip(".").isdigit() else "List Bullet"
            paragraph = container.add_paragraph(style=bullet_style)
        else:
            paragraph = container.add_paragraph(style=style)
        _add_runs(paragraph, line.runs)
        written += 1
    return written


# ---------------------------------------------------------------------------
# 真表格
# ---------------------------------------------------------------------------


def _add_table(container: Any, table: Any) -> None:
    """写**真表格对象**（`<w:tbl>`），不是文本框拼装（FR-016）。

    口径与 `SlideContent.grid_fields()` 一致：一行一个字段，单元格用 ` | ` 语义分隔。
    """
    header = tuple(table.header)
    if not header:
        raise DocxWriteError("表格没有表头，无法写出真表格（契约要求 header 非空）")

    docx_table = container.add_table(rows=1, cols=len(header))
    docx_table.style = "Table Grid"  # 有边框，读者看到的是真表格

    for cell, text in zip(docx_table.rows[0].cells, header):
        cell.text = ""
        paragraph = cell.paragraphs[0]
        # 数值格去掉 `>=` 这类比较运算符残渣（B5-2；幂等，纯格式层）
        run = paragraph.add_run(_slots.strip_value_prefix(str(text)))
        run.bold = True
        _set_run_font(run)

    for row in table.rows:
        cells = docx_table.add_row().cells
        for cell, text in zip(cells, row):
            cell.text = ""
            run = cell.paragraphs[0].add_run(_slots.strip_value_prefix(str(text)))
            _set_run_font(run)

    if table.caption.strip():
        caption = container.add_paragraph()
        run = caption.add_run(table.caption)
        run.italic = True
        _set_run_font(run)


# ---------------------------------------------------------------------------
# 真图形（原生 OOXML chart）
# ---------------------------------------------------------------------------

#: 契约 `chart_type` → python-pptx 的图表类型枚举名。
_CHART_TYPE_NAME = {
    "bar": "COLUMN_CLUSTERED",
    "line": "LINE",
    "pie": "PIE",
}


def _build_chart_xml(chart: ChartContent) -> str:
    """生成**合法**的 `c:chartSpace` XML。

    复用 `python-pptx` 生成（而不是手写 XML）—— 手写极易漏掉 Word 要求的必需元素，
    而 pptx 与 docx 的 chart part **格式同源**，库生成的必然合法。

    `c:externalData` 会被剥掉：它指向一个内嵌 xlsx，本写入器不随迁；
    Word 用 `c:strCache`/`c:numCache` 渲染，故数值仍然可见（实测如此）。
    """
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches

    # 与 SVG 分支共用同一条判据（单一真相源），避免"SVG 拒绝、docx 照画"
    from bonsai_office.artifacts.chart import (
        require_min_points,
        require_single_series_for_pie,
    )

    require_min_points(chart)
    if chart.chart_type == "pie":
        require_single_series_for_pie(chart)

    enum_name = _CHART_TYPE_NAME.get(chart.chart_type)
    if enum_name is None:
        raise ChartRenderError(
            f"未知图表类型 {chart.chart_type!r}，契约只允许 {sorted(_CHART_TYPE_NAME)}"
        )

    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])

    data = CategoryChartData()
    # R-60（A2）：**缺失类目时不得编造序号** —— 与 pptx 写入器共用同一决策点
    # （`chart_categories`，三处同源缺陷的单一处置，见该模块 docstring）。
    data.categories = category_labels_or_placeholder(chart)
    for series in chart.series:
        data.add_series(series.name, tuple(series.values))

    graphic_frame = slide.shapes.add_chart(
        getattr(XL_CHART_TYPE, enum_name),
        Inches(1), Inches(1), Inches(6), Inches(4), data,
    )
    # 缺类目时在标题上留痕（读者可见 + 门禁可读）——⚠️ 这是【产品决策】：
    # 让读者看见"类目缺失"，而不是拒绝交付整份产物（R-62）。
    title_text = title_with_gap_note(chart).strip()
    if title_text:
        graphic_frame.chart.has_title = True
        graphic_frame.chart.chart_title.text_frame.text = title_text

    buffer = io.BytesIO()
    presentation.save(buffer)
    with zipfile.ZipFile(buffer) as archive:
        xml = archive.read("ppt/charts/chart1.xml").decode("utf-8")

    xml = re.sub(r"<c:externalData.*?</c:externalData>", "", xml, flags=re.S)
    xml = re.sub(r"<c:externalData[^>]*/>", "", xml)
    return xml


def _add_chart_placeholder(document: Any, rel_id: str, drawing_id: int) -> None:
    """在正文里放一个引用 chart part 的 `w:drawing`（真图形的锚点）。

    锚点段落**本身没有文本** —— 图表内容在 `word/charts/chartN.xml` 里，
    回读时顺 rels 找过去（两条回读链都这么做）。

    ⚠️ **必须用 `document.add_paragraph()` 建段落，不能直接 `body.append()`。**
    实测（我写的，被自己的测试抓到）：`document.element.body.append(...)` 会把段落
    追加到**尾部 `w:sectPr` 之后** ——
    ① 那是**非法 OOXML 位置**（`sectPr` 必须是 `body` 的最后一个子元素）；
    ② 于是图表锚点落到了**最后一节之外**，回读时被归给**前面那一节**：
       `[图表节, 表格节]` 回读成 `图表节=[]`、`表格节=[表, 图]`
       —— **图表的节归属被静默改写**（顺序信息丢失，正是本任务要消灭的缺陷类别）。
    `add_paragraph()` 会把段落插到 `sectPr` **之前**，即当前位置的正确位置。
    """
    run_xml = (
        f'<w:r {nsdecls("w", "wp", "a", "c", "r")}>'
        f"<w:drawing><wp:inline distT=\"0\" distB=\"0\" distL=\"0\" distR=\"0\">"
        f'<wp:extent cx="5486400" cy="3200400"/>'
        f'<wp:docPr id="{drawing_id}" name="BonsaiChart{drawing_id}"/>'
        f'<a:graphic><a:graphicData uri="{_URI_CHART}">'
        f'<c:chart r:id="{rel_id}"/>'
        f"</a:graphicData></a:graphic>"
        f"</wp:inline></w:drawing></w:r>"
    )
    paragraph = document.add_paragraph()
    paragraph._element.append(parse_xml(run_xml))


def _inject_chart_parts(
    base_path: Path, out_path: Path, charts: list[tuple[str, str]]
) -> list[str]:
    """把 chart XML 作为**真 part** 注入 docx（含 `[Content_Types]` 与 rels）。

    `charts` 是 `(rel_id, chart_xml)` 序列。返回写入的 part 名。
    """
    part_names: list[str] = []
    with zipfile.ZipFile(base_path) as source, zipfile.ZipFile(
        out_path, "w", zipfile.ZIP_DEFLATED
    ) as target:
        for item in source.infolist():
            data = source.read(item.filename)

            if item.filename == "[Content_Types].xml":
                text = data.decode("utf-8")
                for index, _ in enumerate(charts, start=1):
                    part = f"/word/charts/chart{index}.xml"
                    if part not in text:
                        text = text.replace(
                            "</Types>",
                            f'<Override PartName="{part}" ContentType="{_CHART_CT}"/>'
                            "</Types>",
                        )
                data = text.encode("utf-8")

            elif item.filename == "word/_rels/document.xml.rels":
                text = data.decode("utf-8")
                for index, (rel_id, _) in enumerate(charts, start=1):
                    if rel_id not in text:
                        text = text.replace(
                            "</Relationships>",
                            f'<Relationship Id="{rel_id}" Type="{_CHART_REL_TYPE}"'
                            f' Target="charts/chart{index}.xml"/></Relationships>',
                        )
                data = text.encode("utf-8")

            target.writestr(item, data)

        for index, (_, chart_xml) in enumerate(charts, start=1):
            name = f"word/charts/chart{index}.xml"
            target.writestr(name, chart_xml)
            part_names.append(name)

    return part_names


# ---------------------------------------------------------------------------
# 渲染
# ---------------------------------------------------------------------------


#: 文档标题样式名（归属 `PREAMBLE_KIND`）。`basedOn` `Title`，保留标题观感。
_TITLE_STYLE_NAME = "Bonsai Doc Title"

#: 样式名（去掉空格，因 OOXML `styleId` 不允许空格）→ kind。回读用。
_STYLE_KIND: dict[str, str] = {
    **{name.replace(" ", ""): kind for kind, name in KIND_STYLES.items()},
    _TITLE_STYLE_NAME.replace(" ", ""): PREAMBLE_KIND,
}


def _ensure_kind_styles(document: Any) -> None:
    """建出携带 kind 的段落样式（幂等；已存在则复用）。

    基础样式选择刻意不同：
    - 节的样式 `basedOn` **`Heading 1`** —— 保持大纲级别，
      这样 Word 的导航窗格/自动目录仍把这些节当标题（不牺牲可用性换信息）；
    - 标题样式 `basedOn` **`Title`** —— 保留文档标题的观感。

    ⚠️ **先自检 `KIND_STYLES` 的值互不相同**（我的负对照注入顺带发现的脆弱性）：
    若两个 kind 映射到同一个样式名，`add_style` 会抛
    `ValueError: document already contains style ...` ——
    报错发生在**建样式**这一步，离真正的问题（"两个 kind 无法区分"）很远，
    排查者会以为是样式系统的问题。
    更重要的是：**共用样式名意味着 kind 在产物里不可区分**，
    回读只能两个 kind 任选其一 —— 那正是本模块要消灭的静默性质。
    故这里**主动响亮报错**，把原因说清楚。
    """
    from docx.enum.style import WD_STYLE_TYPE

    names = list(KIND_STYLES.values())
    if len(set(names)) != len(names):
        duplicates = sorted({n for n in names if names.count(n) > 1})
        raise DocxWriteError(
            f"KIND_STYLES 的样式名必须互不相同，重复：{duplicates}。"
            "两个 kind 共用样式名会让 kind 在产物里不可区分，回读只能瞎猜一个。"
        )

    existing = {style.name for style in document.styles}

    for style_name in names:
        if style_name in existing:
            continue
        style = document.styles.add_style(style_name, WD_STYLE_TYPE.PARAGRAPH)
        style.base_style = document.styles["Heading 1"]

    if _TITLE_STYLE_NAME not in existing:
        title_style = document.styles.add_style(
            _TITLE_STYLE_NAME, WD_STYLE_TYPE.PARAGRAPH
        )
        title_style.base_style = document.styles["Title"]


def _kind_of_style_name(style_name: str) -> str | None:
    """样式名 → kind；未识别的样式返回 `None`（由调用方决定如何如实处理）。"""
    return _STYLE_KIND.get((style_name or "").replace(" ", ""))


def _is_title_style(style_name: str) -> bool:
    """该样式是否是**文档标题**（`DocContent.title`）专用的样式。

    ⚠️ 前置节**必须靠样式识别，不能靠 kind 识别**（我实测抓到的第二个缺陷）：
    我最初写成"kind == PREAMBLE_KIND 就归入前置节"，而 `PREAMBLE_KIND` 是 `cover`。
    于是**一个货真价实的 `cover` 型块**（比如"封面"节，有标题、有正文）
    只要排在文档第一位，就会被当成文档标题**吞进前置节** ——
    实测：`SlideContent(slide_kind='cover', title='MCOVERTITLE')` 放在首个位置时，
    回读结果变成 `cover` 节且 `title=''`，真正的标题丢失为节标题
    （内容还在，但**节结构被静默改写**，门禁看到的页型与页序都错了）。

    根因：`PREAMBLE_KIND`（文档标题）与契约里的 `cover`（封面页）**语义不同**，
    我让它们共用了一个 kind 值，于是回读无法区分二者。
    修法：文档标题有**专属样式**（`Bonsai Doc Title`），用它做判据 ——
    kind 仍报 `cover`（文档标题确实是标题材料，复用契约的豁免裁定），
    但"是不是前置节"由**样式**唯一决定，与任何块的 kind 都不冲突。
    """
    return (style_name or "").replace(" ", "") == _TITLE_STYLE_NAME.replace(" ", "")


def _render_block(
    document: Any, block: SlideContent, *, svg_dir: Path | None,
    charts: list[tuple[str, str]], state: dict[str, int],
) -> list[Path]:
    """渲染一个节，返回本节的 SVG 旁路产物。"""
    _assert_renderable(block)

    # kind 写进样式名 —— 信息进产物，回读才还原得出来（见 KIND_STYLES 注释）
    style_name = KIND_STYLES.get(block.slide_kind)
    if style_name is None:
        raise DocxWriteError(
            f"未知的 slide_kind {block.slide_kind!r}，契约只允许 "
            f"{sorted(KIND_STYLES)}。不能默认成 content —— 那会让门禁按错误的"
            "页类型判定（content_amount 按 kind 决定豁免）。"
        )
    heading = document.add_paragraph(style=style_name)
    run = heading.add_run(block.title)
    _set_run_font(run)

    svg_files: list[Path] = []

    if block.paragraph.strip():
        _add_text(document, block.paragraph)

    for bullet in block.bullets:
        if bullet.strip():
            _add_text(document, bullet, style="List Bullet")

    if block.table is not None:
        _add_table(document, block.table)

    if block.chart is not None:
        state["drawing"] += 1
        rel_id = f"rIdBonsaiChart{state['drawing']}"
        _add_chart_placeholder(document, rel_id, state["drawing"])
        charts.append((rel_id, _build_chart_xml(block.chart)))
        if svg_dir is not None:
            svg_dir.mkdir(parents=True, exist_ok=True)
            svg_path = svg_dir / f"chart-block{state['drawing']:03d}.svg"
            svg_path.write_text(render_svg(block.chart), encoding="utf-8")
            svg_files.append(svg_path)

    return svg_files


def render_doc(doc: DocContent, docx_path: str | Path,
               svg_dir: str | Path | None = None,
               number_table: Any = None) -> DocxRenderResult:
    """把一个 `DocContent` 渲染成 docx（外加可选的 SVG 旁路产物）。

    - `docx_path` 的父目录会被创建。
    - `svg_dir` 非空时，图表节会**额外**落一份矢量 SVG（`chart.py` 的完整产物）。
      SVG **不嵌入 docx**（理由见模块 docstring），因此不影响 docx 回读。
    """
    if not doc.blocks:
        raise DocxWriteError("文档没有任何块，拒绝产出空壳文件（fail-closed）")

    # ★R-185：槽位替换 **先于** 守卫 —— 这是 docx 与 pptx 对齐的关键一步。
    # `number_table is None` ⇒ 完全不碰替换（连 numbers 都不 import），
    # 旧调用路径逐字节不变（R-55）。**不要把默认值改成 `{}`**。
    if number_table is not None and doc_has_slots(doc):
        doc = substitute_doc_slots(doc, number_table)

    # ★task-73：槽位残留守卫，**必须在任何写入动作之前**（fail-closed 的干净形态：
    # 拒绝时一个字节都不写，连输出目录都不创建）。
    # R-185 之后它的职责收窄为：**替换后仍残留** ⇒ 判不了 ⇒ 拒绝。
    assert_no_slot_residue(doc)

    docx_path = Path(docx_path)
    docx_path.parent.mkdir(parents=True, exist_ok=True)
    svg_path_dir = Path(svg_dir) if svg_dir is not None else None

    document = Document()
    _ensure_kind_styles(document)
    if doc.title.strip():
        title_paragraph = document.add_paragraph(style=_TITLE_STYLE_NAME)
        title_run = title_paragraph.add_run(doc.title)
        _set_run_font(title_run)

    charts: list[tuple[str, str]] = []
    state = {"drawing": 0}
    block_titles: list[str] = []
    svg_files: list[Path] = []

    for block in doc.blocks:
        block_titles.append(block.title)
        svg_files.extend(
            _render_block(document, block, svg_dir=svg_path_dir,
                          charts=charts, state=state)
        )

    if not charts:
        document.save(str(docx_path))
        return DocxRenderResult(
            docx_path=docx_path, block_titles=block_titles,
            svg_files=svg_files, chart_parts=[],
        )

    # 有图表：先落到临时文件，注入 chart part 后再就位。
    temp_path = docx_path.with_suffix(".docx.tmp")
    document.save(str(temp_path))
    try:
        chart_parts = _inject_chart_parts(temp_path, docx_path, charts)
    finally:
        temp_path.unlink(missing_ok=True)

    return DocxRenderResult(
        docx_path=docx_path, block_titles=block_titles,
        svg_files=svg_files, chart_parts=chart_parts,
    )


def write_docx(doc: DocContent, docx_path: str | Path,
               number_table: Any = None) -> Path:
    """`dispatch.GENERATOR_TABLE['docx']` 的入口，返回产物路径。"""
    return render_doc(doc, docx_path, number_table=number_table).docx_path


# ---------------------------------------------------------------------------
# 回读：证据链 ①（python-docx 对象模型）
# ---------------------------------------------------------------------------


def _iter_body_items(document: Any) -> Iterator[tuple[str, Any]]:
    """按**文档顺序**产出正文项（`p` / `tbl`）。

    `document.paragraphs` 与 `document.tables` 是两个独立列表，
    各自有序但**合起来不是文档顺序** —— 直接用会把表格的位置搬走。
    """
    body = document.element.body
    for child in body.iterchildren():
        if child.tag == f"{{{_NS_W}}}p":
            yield "p", DocxParagraph(child, document)
        elif child.tag == f"{{{_NS_W}}}tbl":
            yield "tbl", DocxTable(child, document)


def _chart_xml_from_paragraph(paragraph: Any, document: Any) -> str | None:
    """若该段落里嵌了 chart drawing，返回其 chart part 的 XML。"""
    for graphic_data in paragraph._element.iter(
        f"{{{_NS_A}}}graphicData"
    ):
        if not (graphic_data.get("uri") or "").endswith("/chart"):
            continue
        chart_el = graphic_data.find(f"{{{_NS_C}}}chart")
        if chart_el is None:
            continue
        rel_id = chart_el.get(f"{{{_NS_R}}}id")
        if not rel_id:
            continue
        try:
            part = document.part.rels[rel_id].target_part
        except KeyError:
            continue
        return part.blob.decode("utf-8")
    return None


def read_doc_views(path: str | Path) -> list[DocRoundTripView]:
    """用 `python-docx` 回读产物，切成与 `DocContent.blocks` 同型的节视图。

    ⚠️ **首个节标题之前的内容**（例如 `DocContent.title` 写出的 `Title` 段落）
    不能被静默丢掉 —— 否则"回读"会掩盖"写入器把内容写丢了"这类缺陷
    （回读看不见 == 门禁看不见 == 缺陷不可见，属 fail-open）。
    故这些内容被归入一个 `kind="preamble"` 的**前置节**，显式可见。
    """
    document = Document(str(path))
    views: list[DocRoundTripView] = []

    current_title: str | None = None
    current_kind: str = "content"
    fields: list[str] = []
    #: 首个节标题之前的文本（文档标题/引言），显式保留为前置节。
    preamble: list[str] = []

    def flush() -> None:
        if current_title is None:
            return
        views.append(
            DocRoundTripView(
                index=len(views),
                kind=current_kind,
                title=current_title,
                paragraphs=tuple(fields),
                text=" ".join([current_title] + fields),
            )
        )

    for kind_tag, item in _iter_body_items(document):
        if kind_tag == "p":
            style_name = getattr(getattr(item, "style", None), "name", "") or ""
            text = item.text.strip()
            block_kind = _kind_of_style_name(style_name)
            if _is_title_style(style_name) and current_title is None:
                # 文档标题：归入前置区，不开启普通节
                if text:
                    preamble.append(text)
                continue
            if block_kind is not None:
                flush()
                current_title = text
                current_kind = block_kind
                fields = []
                continue
            chart_xml = _chart_xml_from_paragraph(item, document)
            chart_fields = _chart_fields(chart_xml) if chart_xml else []
            if current_title is None:
                # 前置区：图表锚点等（无文本，内容在 chart part 里）
                preamble.extend(chart_fields)
                if text:
                    preamble.append(text)
                continue
            fields.extend(chart_fields)
            if text:
                fields.append(text)
        else:
            rows: list[str] = []
            for row in item.rows:
                cells = [cell.text.strip() for cell in row.cells]
                if any(cells):
                    rows.append(" | ".join(cells))
            (preamble if current_title is None else fields).extend(rows)

    flush()

    # 前置节**只在有内容时**才产出（空前置区不该造出一个空节）
    if any(f.strip() for f in preamble):
        views.insert(
            0,
            DocRoundTripView(
                index=0,
                kind=PREAMBLE_KIND,
                title="",
                paragraphs=tuple(preamble),
                text=" ".join(preamble),
            ),
        )
        views = [
            DocRoundTripView(
                index=i, kind=v.kind, title=v.title,
                paragraphs=v.paragraphs, text=v.text,
            )
            for i, v in enumerate(views)
        ]
    return views


# ---------------------------------------------------------------------------
# 回读：证据链 ②（zip + OOXML 原文，绕过 python-docx）
# ---------------------------------------------------------------------------


def _xml_paragraph_text(paragraph: Any) -> str:
    """取 `w:p` 里的**全部** `w:t`（含 run 拆分后的每一段），保序拼接。"""
    return "".join(t.text or "" for t in paragraph.iter(f"{{{_NS_W}}}t"))


def _xml_table_rows(table: Any) -> list[str]:
    """`w:tbl` → 一行一个字段（与 `grid_fields()` 同口径）。"""
    rows: list[str] = []
    for row in table.iter(f"{{{_NS_W}}}tr"):
        cells: list[str] = []
        for cell in row.findall(f"{{{_NS_W}}}tc"):
            cells.append(
                "".join(t.text or "" for t in cell.iter(f"{{{_NS_W}}}t"))
            )
        if any(c.strip() for c in cells):
            rows.append(" | ".join(c.strip() for c in cells))
    return rows


def _chart_fields(chart_xml: str) -> list[str]:
    """从 `chartN.xml` 原文取出**用户看得到的图内文本**（图题 + 系列名：值）。

    口径与 `pptx_writer._xml_chart_fields` 一致：取 `c:strCache`/`c:numCache`
    （图里真正画出来的），**不取** `c:f` 这类内部公式引用。
    """
    from lxml import etree

    root = etree.fromstring(chart_xml.encode("utf-8"))
    fields: list[str] = []

    chart = root.find(f"{{{_NS_C}}}chart")
    if chart is None:
        return fields

    title_el = chart.find(f"{{{_NS_C}}}title")
    if title_el is not None:
        title = "".join(t.text or "" for t in title_el.iter(f"{{{_NS_A}}}t")).strip()
        if title:
            fields.append(title)

    for series in chart.iter(f"{{{_NS_C}}}ser"):
        tx = series.find(f"{{{_NS_C}}}tx")
        name = ""
        if tx is not None:
            name = "".join(v.text or "" for v in tx.iter(f"{{{_NS_C}}}v")).strip()
        val = series.find(f"{{{_NS_C}}}val")
        values: list[float] = []
        if val is not None:
            for v in val.iter(f"{{{_NS_C}}}v"):
                try:
                    values.append(float(v.text or ""))
                except ValueError:
                    continue
        if name or values:
            points = ", ".join(_fmt_number(v) for v in values)
            fields.append(f"{name}：{points}")

    return fields


def _fmt_number(value: float) -> str:
    """与 `content._format_number` 同口径：整数不带小数点。"""
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def read_doc_xml_views(path: str | Path) -> list[DocRoundTripView]:
    """解析 **OOXML 原文**回读文本。**独立于 python-docx 的第二条回读路径。**

    价值有两层（与 `pptx_writer.read_slide_xml_views` 同思路）：

    1. **证明文本真的落在 `word/document.xml` 里**，而不是只停在内存对象上
       （python-docx 的回读是"它自己写的它自己读"，单靠它无法排除
       "对象有文本、序列化时丢了"这类缺陷）。
    2. **只有 `w:t` 会被读到** —— 因此"把内容藏进不渲染的属性里"骗不过门禁。
    """
    from lxml import etree

    views: list[DocRoundTripView] = []
    current_title: str | None = None
    current_kind: str = "content"
    fields: list[str] = []
    #: 首个节标题之前的文本（文档标题等），显式保留为前置节（与对象模型链同口径）。
    preamble: list[str] = []

    def flush() -> None:
        if current_title is None:
            return
        views.append(
            DocRoundTripView(
                index=len(views),
                kind=current_kind,
                title=current_title,
                paragraphs=tuple(fields),
                text=" ".join([current_title] + fields),
            )
        )

    with zipfile.ZipFile(path) as archive:
        # 先读文档 rels，把 rId → chart part 名映射出来
        rels: dict[str, str] = {}
        rels_name = "word/_rels/document.xml.rels"
        if rels_name in archive.namelist():
            rels_root = etree.fromstring(archive.read(rels_name))
            for rel in rels_root:
                target = rel.get("Target") or ""
                if "chart" in (rel.get("Type") or ""):
                    rels[rel.get("Id")] = "word/" + target.lstrip("/")

        root = etree.fromstring(archive.read("word/document.xml"))
        body = root.find(f"{{{_NS_W}}}body")
        if body is None:
            return views

        for child in body.iterchildren():
            if child.tag == f"{{{_NS_W}}}p":
                style_el = child.find(
                    f"{{{_NS_W}}}pPr/{{{_NS_W}}}pStyle"
                )
                # OOXML 里的 `w:pStyle` 是 **styleId**（无空格），与样式名不同
                style_id = style_el.get(f"{{{_NS_W}}}val") if style_el is not None else ""
                text = _xml_paragraph_text(child).strip()

                chart_fields: list[str] = []
                for chart_el in child.iter(f"{{{_NS_C}}}chart"):
                    rel_id = chart_el.get(f"{{{_NS_R}}}id")
                    target = rels.get(rel_id or "")
                    if target and target in archive.namelist():
                        chart_fields.extend(
                            _chart_fields(archive.read(target).decode("utf-8"))
                        )

                block_kind = _kind_of_style_name(style_id)
                if _is_title_style(style_id) and current_title is None:
                    # 文档标题：归入前置区，不开启普通节
                    if text:
                        preamble.append(text)
                    continue
                if block_kind is not None:
                    flush()
                    current_title = text
                    current_kind = block_kind
                    fields = []
                    continue
                target_list = preamble if current_title is None else fields
                target_list.extend(chart_fields)
                if text:
                    target_list.append(text)
            elif child.tag == f"{{{_NS_W}}}tbl":
                rows = _xml_table_rows(child)
                (preamble if current_title is None else fields).extend(rows)

    flush()

    if any(f.strip() for f in preamble):
        views.insert(
            0,
            DocRoundTripView(
                index=0,
                kind=PREAMBLE_KIND,
                title="",
                paragraphs=tuple(preamble),
                text=" ".join(preamble),
            ),
        )
        views = [
            DocRoundTripView(
                index=i, kind=v.kind, title=v.title,
                paragraphs=v.paragraphs, text=v.text,
            )
            for i, v in enumerate(views)
        ]
    return views
