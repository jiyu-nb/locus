"""pptx 写入器（T041 / FR-014~016）。

## 设计立场：版式由确定性代码裁定，模型只填内容

这是 plan.md §4 对 `pptx_writer.py` 的定位，也是本项目与旧项目最根本的差别：

- **模型**只产出内容（`SlideKind` + 标题 + 要点/段落/表格数据/图表数据）。
- **本模块**决定这句话放在哪个框里、多大字号、要不要分栏、表格占多宽。

旧项目把版式决定权交给模型，结果是模型输出"一段文字 + 若干 Markdown 井号"，
写入器只能把它们全塞进一个文本框 —— PPT 于是变成"带背景的 Word"。

## 旧项目四种具体缺陷 → 本模块的对策

| 旧缺陷 | 对策 | 本模块对应实现 |
|---|---|---|
| 表格用文本框拼的（假表格） | `shapes.add_table` 真表格对象 | `_add_table_region` |
| 图表是图片/文字描述 | 原生 OOXML chart（`c:chart`） | `_add_chart_region` |
| 文字溢出页面、重叠 | 生成时就裁定几何 + 按宽度换行 + 字号自适应降级 | `_fit_text` / `_wrap_runs` |
| 把 `**加粗**` 字面写进产物 | Markdown → 真富文本（`a:rPr b="1"`） | `markdown.py`-式解析（本模块内联，见 `_parse_inline`） |

## 两条「不做」的纪律（宪法 6.3 / 「不得静默修补」）

1. **不修补内容**：模型输出 `[您的姓名]` 这类未填充模板，**原样写入**，
   由 `gates/placeholder` 拦截。写入器删掉它就等于替模型掩盖缺陷。
2. **不静默降级**：数据点不足、饼图多系列等无法如实呈现的情况**显式抛错**
   （`PptxWriteError` / `ChartRenderError`），绝不"画个大概"糊过去。

## 为什么图表走「原生 chart」而不是「插 SVG 图片」

实测事实（2026-10-11，本机 venv）：

- `python-pptx 1.0.2` 的 `add_picture()` **不认 SVG** → `UnidentifiedImageError`；
- `cairosvg` / `svglib` / `matplotlib` / `reportlab` **都没装**，而 T042 要求零新依赖；
- 系统有 `/usr/bin/convert`（ImageMagick），但它的 SVG 代理 `rsvg-convert` **缺失**，
  只好用内建 MSVG 渲染器 —— **实测它把 `<text>` 整段丢掉**：一张只有文字的 SVG
  转 PNG 后只剩 **1 种颜色**（纯白）。用它栅格化 = 图表标签全部消失。

所以：**SVG 作为矢量旁路产物落盘**（`chart.py` 的完整性产物，供后续无依赖嵌入），
而 pptx 页面里放**原生 chart 对象** —— 它是真正的矢量图形、可编辑、可回读
（`shape.has_chart` → 类别/系列/数值），且不需要任何新依赖。这是**如实取舍**，
不是把 SVG 假装成图片混进去。

## 回读契约（谁读回去、怎么读）

产物必须能被回读喂给门禁。本模块提供两种读回，**同一份 `RoundTripView` 类型**，
以便测试断言两条路径看到的文本一致：

- `read_deck_views(path)` —— 用 python-pptx 走**形状/表格/chart 对象**读回。
- `read_slide_xml_views(path)` —— 解析 `ppt/slides/slideN.xml` 的 `<a:t>` 节点，
  **只认真正会渲染出来的字符**。这条路径同时是"没有隐藏文本逃过门禁"的保证。

> ### 标题与页型在产物里如何被认出来
>
> 标题写成名为 `pptx-title` 的形状，所以回读时**标题与正文是分开的** ——
> 这与 `gates/content_amount` 的定义一致（"标题不计入正文量"）。
> 页型与版式编码在 `cSld@name`（`页型/版式`），因此 `cover`/`closing` 的
> 内容量豁免在**回读路径上依然成立**，不依赖内存里的对象。
>
> 但**喂给门禁时，本模块不把标题塞进 `paragraphs`**。这是实测得出的判断：
> 标题同时出现在页面顶部和（模型常写的）内容里时，文字会被数两遍，
> `gates/repetition` 的 Jaccard 会被抬高（实测某两页从 0.136 升到 0.231，
> 4 页项下可到约 0.48），并且标题恰为 `标题`/`正文` 时会触发整字段占位误报。
> 标题的去向由 `gates/render.py` 决定（它可以从 `SlideContent` 侧取到原值）。
>
> ### 讲者备注
>
> `speaker_notes` 写入 pptx 的 notesSlide part（`slide.notes_slide.notes_text_frame`）。
> **注意**：我最初在本文档里写过"python-pptx 1.0.2 不能创建 notesSlide part"，
> 那是**未经实测的错误推断** —— 实测后确认它可以创建并正确回读
> （`Presentation(...).slides[0].notes_slide.notes_text_frame.text` 能取回原文）。
> 该错误声明已删除，备注改为正常写入。
>
> 备注写入过程中的任何异常都会被捕获并记入 `PptxRenderResult.notes_issues`
> ——**报出来，不吞掉**（宪法 6.3）：产物能生成，但问题必须可见。
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from lxml import etree
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt

from bonsai_office.artifacts.chart import (
    ChartRenderError,
    render_svg,
    require_min_points,
    require_single_series_for_pie,
)
from bonsai_office.artifacts.chart_categories import (
    category_labels_or_placeholder,
    title_with_gap_note,
)
from bonsai_office.artifacts import slots as _slots
from bonsai_office.artifacts.content import (
    ChartContent,
    DeckContent,
    SlideContent,
    TableContent,
)

__all__ = [
    "PptxWriteError",
    "PptxRenderResult",
    "RoundTripView",
    "SLIDE_WIDTH_IN",
    "SLIDE_HEIGHT_IN",
    "SLIDE_KIND_LAYOUT",
    "LayoutSpec",
    "LAYOUTS",
    "LAYOUT_REGIONS",
    "decide_layout",
    "deck_to_render_views",
    "read_deck_views",
    "read_slide_xml_views",
    "render_deck",
    "write_pptx",
    # §14.4 槽位替换（task-70）。★登记在这里是**纪律**而非形式：
    # 未登记的公开函数 = 下一个读代码的人不知道它存在 ⇒ 会另写一份（R-50 的成因）。
    # `deck_has_slots` 尤其容易被忽略 —— 它存在只为了让"无槽位"路径**不执行**替换代码
    # （R-55 向后兼容靠"不执行"，而不是靠"执行了结果相同"）。
    "substitute_deck_slots",
    "deck_has_slots",
]


class PptxWriteError(RuntimeError):
    """产物无法如实写出时抛出（结构不可识别 / 内容缺失到无法成页）。"""


# ---------------------------------------------------------------------------
# 版面常量与版式裁定
# ---------------------------------------------------------------------------

#: 16:9。**显式设定**，不依赖 python-pptx 默认的 4:3 ——
#: 旧项目产物在宽屏上左右留黑边就是默认值没改。
SLIDE_WIDTH_IN = 13.333
SLIDE_HEIGHT_IN = 7.5

#: 中文字体：`a:ea` 指定东亚字体，`a:latin` 指定西文。**两个都要设** ——
#: 只设 latin 时中文会走阅读器的默认回退，字号基线不一致。
EA_FONT = "Microsoft YaHei"
LATIN_FONT = "Calibri"

#: 表格/图表页里"引导正文"的高度（英寸）。**必须有这块** ——
#: 早期的实现只画表格/图表，把模型给的段落与要点整段丢掉（静默丢内容，违反宪法 6.3）。
#: 实测：真实经营分析里表格从不单独出现，表格页几乎总有引导句。
LEAD_IN_HEIGHT_IN = 1.05

#: 表格说明/图题的高度（英寸），从正文区底部预留。
CAPTION_HEIGHT_IN = 0.5

#: 正文字号区间（pt）。超出下限仍放不下时不再缩字号（宁可有溢出风险也不做不可读的小字），
#: 由 `gates/render` 的几何校验去发现 —— 见 `_fit_text`。
BODY_FONT_PT = 18.0
MIN_FONT_PT = 10.0
TITLE_FONT_PT = 30.0
COVER_TITLE_FONT_PT = 44.0
SECTION_FONT_PT = 36.0

#: 标题形状的名字。回读时要**把标题与正文分开**：`gates/content_amount` 明确定义
#: "标题不计入正文量"，因此回读视图必须能区分两者，否则标题字数会虚增正文量。
#: 写进 `<p:cNvPr name="...">`，因此这是产物里可核对的事实，不是约定俗成。
TITLE_SHAPE_NAME = "pptx-title"

#: `cSld@name` 的编码：`页型/版式`。
#:
#: 一个字符串同时承载两条事实，是为了让**产物自证**两件事：
#: 1. 页型（回读时还原 `slide_kind`，门禁据此判 cover/closing 豁免）；
#: 2. 版式由代码裁定（回读时能看到实际选的版式名，不由模型决定）。
#: 这两条都是可被测试从 `.pptx` 原文断言的，而不是只看内存对象。
CSLD_NAME_SEP = "/"

#: 版式用到的"区域"。区域名即占位框语义 —— 判定版式就是判定区域集合。
REGION_MAIN_TITLE = "main_title"
REGION_SUBTITLE = "subtitle"
REGION_TITLE = "title"
REGION_BODY = "body"


@dataclass(frozen=True)
class LayoutSpec:
    """一个版式的确定性定义：区域 → 几何（英寸）。"""

    name: str
    regions: tuple[str, ...]
    #: 区域 → `(left, top, width, height)`，单位英寸。
    geometry: dict[str, tuple[float, float, float, float]]
    #: 区域 → 基础字号（pt）。
    font_pt: dict[str, float]
    #: 区域 → 对齐。
    align: dict[str, str] = field(default_factory=dict)

    def box(self, region: str) -> tuple[float, float, float, float]:
        return self.geometry[region]


_EMU_PER_IN = 914400


LAYOUTS: dict[str, LayoutSpec] = {
    "cover": LayoutSpec(
        name="cover",
        regions=(REGION_MAIN_TITLE, REGION_SUBTITLE),
        geometry={
            REGION_MAIN_TITLE: (1.0, 2.25, 11.333, 1.7),
            REGION_SUBTITLE: (1.0, 4.05, 11.333, 1.5),
        },
        font_pt={REGION_MAIN_TITLE: COVER_TITLE_FONT_PT, REGION_SUBTITLE: 20.0},
        align={REGION_MAIN_TITLE: "center", REGION_SUBTITLE: "center"},
    ),
    "section": LayoutSpec(
        name="section",
        regions=(REGION_MAIN_TITLE, REGION_SUBTITLE),
        geometry={
            REGION_MAIN_TITLE: (1.0, 2.6, 11.333, 1.4),
            REGION_SUBTITLE: (1.0, 4.2, 11.333, 1.6),
        },
        font_pt={REGION_MAIN_TITLE: SECTION_FONT_PT, REGION_SUBTITLE: 18.0},
        align={REGION_MAIN_TITLE: "center", REGION_SUBTITLE: "center"},
    ),
    "closing": LayoutSpec(
        name="closing",
        regions=(REGION_MAIN_TITLE, REGION_SUBTITLE),
        geometry={
            REGION_MAIN_TITLE: (1.0, 2.7, 11.333, 1.4),
            REGION_SUBTITLE: (1.0, 4.3, 11.333, 1.4),
        },
        font_pt={REGION_MAIN_TITLE: SECTION_FONT_PT, REGION_SUBTITLE: 18.0},
        align={REGION_MAIN_TITLE: "center", REGION_SUBTITLE: "center"},
    ),
    "title_body": LayoutSpec(
        name="title_body",
        regions=(REGION_TITLE, REGION_BODY),
        geometry={
            REGION_TITLE: (0.6, 0.4, 12.133, 1.0),
            REGION_BODY: (0.6, 1.6, 12.133, 5.4),
        },
        font_pt={REGION_TITLE: TITLE_FONT_PT, REGION_BODY: BODY_FONT_PT},
    ),
    "title_table": LayoutSpec(
        name="title_table",
        regions=(REGION_TITLE, REGION_BODY),
        geometry={
            REGION_TITLE: (0.6, 0.4, 12.133, 1.0),
            REGION_BODY: (0.6, 1.55, 12.133, 4.6),
        },
        font_pt={REGION_TITLE: TITLE_FONT_PT, REGION_BODY: 14.0},
    ),
    "title_chart": LayoutSpec(
        name="title_chart",
        regions=(REGION_TITLE, REGION_BODY),
        geometry={
            REGION_TITLE: (0.6, 0.4, 12.133, 1.0),
            REGION_BODY: (0.9, 1.5, 11.5, 5.2),
        },
        font_pt={REGION_TITLE: TITLE_FONT_PT, REGION_BODY: 14.0},
    ),
}

#: 页型 → 版式名。**这是版式裁定的唯一映射表**，测试直接锁它。
#:
#: `table`/`chart` 归到各自的版式；page kind 与内容不符时由 `decide_layout` 兜底。
SLIDE_KIND_LAYOUT: dict[str, str] = {
    "cover": "cover",
    "section": "section",
    "content": "title_body",
    "table": "title_table",
    "chart": "title_chart",
    "closing": "closing",
}

#: 版式 → 区域集合（测试与文档用）。`cover` 一类**不含** `body` 区域，
#: 因此断言"封面页没有正文占位"就是断言它的区域集合里没有 `body`。
LAYOUT_REGIONS: dict[str, tuple[str, ...]] = {
    name: spec.regions for name, spec in LAYOUTS.items()
}


def decide_layout(slide: SlideContent) -> LayoutSpec:
    """**确定性版式裁定**：看 `slide_kind`，再看内容形状。模型不参与。

    规则（顺序即优先级）：

    1. `cover`/`section`/`closing` → 对应版式；即便模型在这些页塞了要点，
       也归入 `subtitle` 区域渲染 —— **不丢弃任何内容**，但版式不变。
    2. `table` → 有 `table` 数据用 `title_table`；声称是表格页却没有表格数据时
       降级为 `title_body`（内容照写，缺陷留给门禁报）。
    3. `chart` → 同理用 `title_chart`。
    4. `content` → 按内容形状升版：带表格数据→`title_table`，带图表数据→`title_chart`，
       否则 `title_body`。模型把表格画在 `content` 页里是常见形态，这里补救。
    """
    kind = slide.slide_kind
    base = SLIDE_KIND_LAYOUT.get(kind)
    if base is None:
        raise PptxWriteError(
            f"未知页型 {kind!r}，无法裁定版式（content.SLIDE_KINDS 应已挡住此类输入）"
        )

    if kind in ("cover", "section", "closing"):
        return LAYOUTS[base]

    if slide.table is not None:
        return LAYOUTS["title_table"]
    if slide.chart is not None:
        return LAYOUTS["title_chart"]
    return LAYOUTS[base]


# ---------------------------------------------------------------------------
# 回读视图（门禁输入）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RoundTripView:
    """从**产物**回读出来的归一化页面视图。

    形状刻意与 `gates.placeholder.normalize_slides()` 的输入一致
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


def deck_to_render_views(deck: DeckContent) -> list[dict[str, Any]]:
    """**预期**视图：内容模型 → 门禁输入。

    这是"内容侧"的真相，与 `read_deck_views()`（"产物侧"的真相）**同型**，
    两者一致即证明写入没有丢内容、没有变形。
    """
    return deck.to_views()


#: 一个形状在回读视图里的语义类别。
SHAPE_CATEGORY = {
    "table": "table",
    "chart": "chart",
    "text": "text",
}


def _shape_kind(shape: Any) -> str:
    """把一个 python-pptx 形状归类到 `SHAPE_CATEGORY` 的键。"""
    if getattr(shape, "has_table", False):
        return "table"
    if getattr(shape, "has_chart", False):
        return "chart"
    if getattr(shape, "has_text_frame", False):
        return "text"
    return "other"


def _iter_table_cells(table: Any) -> Iterator[str]:
    """表格按**一行一个字段**展开（与 `SlideContent.body_fields()` 同口径）。"""
    rows: list[list[str]] = []
    for row in table.rows:
        rows.append([cell.text for cell in row.cells])
    for row in rows:
        yield " | ".join(row)


def _iter_chart_series(chart: Any, categories: Sequence[str]) -> Iterator[str]:
    """图表按「系列名：值, 值」展开，与内容模型同口径（数值可溯源）。"""
    for plot in chart.plots:
        for series in plot.series:
            points = ", ".join(_fmt_number(v) for v in series.values)
            yield f"{series.name}：{points}"


def _fmt_number(value: Any) -> str:
    number = float(value)
    return str(int(number)) if number.is_integer() else f"{number:g}"


#: `cSld@name` 里的版式名 → 原 `slide_kind` 的反查表。
#:
#: `title_*` 三个版式会被 `content` 页复用（见 `decide_layout` 的升版规则），
#: 因此反查只是"版式能服务哪些页型"的说明，**真正的页型以 `cSld@name` 前半段为准**。
LAYOUT_NAME_TO_KIND: dict[str, str] = {
    "cover": "cover",
    "section": "section",
    "closing": "closing",
    "title_body": "content",
    "title_table": "table",
    "title_chart": "chart",
}


def decode_csld_name(raw: str | None) -> tuple[str, str]:
    """解析 `cSld@name` → `(slide_kind, layout_name)`。

    产物里没有该标记时返回 `("", "")` —— 调用方（门禁路径）据此 fail-closed，
    **不猜测页型**（猜错会让 cover 被当成正文页而误判内容不足）。
    """
    if not raw or CSLD_NAME_SEP not in raw:
        return "", ""
    kind, _, layout = raw.partition(CSLD_NAME_SEP)
    return kind.strip(), layout.strip()


def read_deck_views(path: str | Path) -> list[RoundTripView]:
    """用 python-pptx 回读产物，产出门禁可用的视图。

    - `kind` 取自 `cSld@name`（页型）—— 门禁据此判 `cover`/`closing` 豁免。
    - `title` 取标记为 `pptx-title` 的形状；**其余文本一律进 `paragraphs`**。
      这样 `content_amount` 的"标题不计入正文量"语义与产物一致。
    - 表格按「一行一个字段」、图表按「系列名：值, 值」展开，与内容模型同口径；
      图表标题也算字段（模型写的图题是用户看得到的内容，不能丢）。
    - 文本形状、表格、图表**按落入产物的真实顺序**收集。
    """
    presentation = Presentation(str(path))
    views: list[RoundTripView] = []
    for index, slide in enumerate(presentation.slides):
        kind, _layout = decode_csld_name(slide._element.cSld.get("name"))
        title = ""
        fields: list[str] = []
        for shape in slide.shapes:
            category = _shape_kind(shape)
            if category == "text":
                lines: list[str] = []
                for para in shape.text_frame.paragraphs:
                    # 逐 run 取文本：富文本的样式不同但文本是连续的，
                    # 因此这里等价于用户读到的那一行。
                    text = "".join(run.text for run in para.runs)
                    if text.strip():
                        lines.append(text)
                if shape.name == TITLE_SHAPE_NAME:
                    title = "\n".join(lines)
                else:
                    fields.extend(lines)
            elif category == "table":
                fields.extend(f for f in _iter_table_cells(shape.table) if f.strip())
            elif category == "chart":
                chart = shape.chart
                if chart.has_title:
                    chart_title = "".join(
                        run.text
                        for para in chart.chart_title.text_frame.paragraphs
                        for run in para.runs
                    )
                    if chart_title.strip():
                        fields.append(chart_title.strip())
                categories = [str(c) for c in chart.plots[0].categories]
                fields.extend(f for f in _iter_chart_series(chart, categories) if f.strip())
        views.append(
            RoundTripView(
                index=index,
                kind=kind,
                title=title,
                paragraphs=tuple(fields),
                text="\n".join(((title,) if title else ()) + tuple(fields)),
            )
        )
    return views


#: OOXML 命名空间（本模块需要按原文解析，故显式写全）。
_P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_C_NS = "http://schemas.openxmlformats.org/drawingml/2006/chart"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

_A_T = "{%s}t" % _A_NS
_A_P = "{%s}p" % _A_NS
_A_TBL = "{%s}tbl" % _A_NS
_A_TR = "{%s}tr" % _A_NS
_A_TC = "{%s}tc" % _A_NS
_P_SP = "{%s}sp" % _P_NS
_P_GRAPHIC_FRAME = "{%s}graphicFrame" % _P_NS
_P_CNVPR = "{%s}cNvPr" % _P_NS
_P_CSLD = "{%s}cSld" % _P_NS
_C_CHART = "{%s}chart" % _C_NS

#: `p:graphicData@uri` 的后缀 —— 用来认出这一帧里装的是表格还是图表。
_URI_TABLE = "table"
_URI_CHART = "chart"


def _xml_text_of_paragraphs(node: Any) -> list[str]:
    """按 `<a:p>` 取文本，**逐 run 拼接**（`<a:t>` 才是会渲染的字符）。"""
    lines: list[str] = []
    for para in node.iter(_A_P):
        text = "".join(t.text or "" for t in para.iter(_A_T))
        if text.strip():
            lines.append(text)
    return lines


def _xml_table_rows(tbl: Any) -> list[str]:
    """表格按**一行一个字段**展开，单元格用 ` | ` 连接。

    与 `_iter_table_cells()`（对象路径）刻意保持同一口径 —— 两条回读路径
    必须看到同一份文本，否则"门禁看到的内容"取决于用哪条路径，等于没有保证。
    """
    rows: list[str] = []
    for tr in tbl.iter(_A_TR):
        cells = [
            "".join(t.text or "" for t in tc.iter(_A_T))
            for tc in tr.iter(_A_TC)
        ]
        joined = " | ".join(cells)
        if joined.strip():
            rows.append(joined)
    return rows


def _xml_chart_fields(chart_xml: bytes) -> list[str]:
    """从 `ppt/charts/chartN.xml` 原文取出**用户看得到的图内文本**。

    包括：图题、每个系列的「系列名：值, 值」。

    为什么不用 `c:f`（`Sheet1!$B$1` 这类公式引用）：那是**内部引用**，不是内容；
    数值与名称都在 `c:strCache`/`c:numCache` 里，取缓存才是"图里真正画出来的"。
    """
    root = etree.fromstring(chart_xml)
    fields: list[str] = []

    chart = root.find(_C_CHART)
    if chart is None:
        return fields

    title_el = chart.find("{%s}title" % _C_NS)
    if title_el is not None:
        title = "".join(t.text or "" for t in title_el.iter(_A_T)).strip()
        if title:
            fields.append(title)

    for series in chart.iter("{%s}ser" % _C_NS):
        tx = series.find("{%s}tx" % _C_NS)
        name = ""
        if tx is not None:
            name = "".join(v.text or "" for v in tx.iter("{%s}v" % _C_NS)).strip()
        val = series.find("{%s}val" % _C_NS)
        values: list[float] = []
        if val is not None:
            for v in val.iter("{%s}v" % _C_NS):
                try:
                    values.append(float(v.text or ""))
                except ValueError:
                    continue
        if name or values:
            points = ", ".join(_fmt_number(v) for v in values)
            fields.append(f"{name}：{points}")

    return fields


def _xml_chart_targets(archive: zipfile.ZipFile, slide_part: str
                       ) -> list[str]:
    """找出某页引用的 chart part 路径（按 `_rels` 里的关系解析）。"""
    rels_part = slide_part.replace("ppt/slides/", "ppt/slides/_rels/") + ".rels"
    try:
        rels = etree.fromstring(archive.read(rels_part))
    except KeyError:
        return []

    targets: list[str] = []
    for rel in rels.iter("{%s}Relationship" % _REL_NS):
        if rel.get("Type", "").endswith(_URI_CHART):
            target = rel.get("Target", "")
            # `../charts/chart1.xml` → `ppt/charts/chart1.xml`
            normalized = target.replace("../", "ppt/")
            if normalized in archive.namelist():
                targets.append(normalized)
    return targets


def read_slide_xml_views(path: str | Path) -> list[RoundTripView]:
    """解析 OOXML 原文回读文本。**独立于 python-pptx 的第二条回读路径**。

    价值有两层：

    1. **证明文本真的落在 `slideN.xml` 里**，而不是只停在内存对象上
       （python-pptx 的回读是"它自己写的它自己读"，单靠它无法排除
       "形状有文本、序列化时丢了"这类缺陷）。
    2. **只有 `<a:t>` 会被读到** —— 因此"把内容藏进不会渲染的属性里"
       （比如塞进 `name`、或者塞进 `extLst`）骗不过门禁。

    口径与 `read_deck_views()` **严格一致**（标题按 `pptx-title` 形状分离、
    表格一行一字段、图表「系列名：值」），测试会断言两条路径结果相等。
    """
    views: list[RoundTripView] = []
    with zipfile.ZipFile(path) as archive:
        names = [
            n for n in archive.namelist()
            if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)
        ]
        names.sort(key=lambda n: int(re.search(r"(\d+)", n.split("/")[-1]).group(1)))

        for index, name in enumerate(names):
            root = etree.fromstring(archive.read(name))
            csld = root.find(_P_CSLD)
            kind, _layout = decode_csld_name(csld.get("name") if csld is not None else None)

            title = ""
            fields: list[str] = []

            # **按文档顺序**遍历 spTree 的直接子元素，而不是"先把所有 graphicFrame
            # 收完、再收所有 sp"。后者会让表格/图表的位置在文本视图里被搬到最前，
            # 与对象回读路径的顺序不一致 —— 两条回读路径必须看到同一份内容
            # （测试 `test_both_readback_paths_agree` 就是锁这一点的）。
            sp_tree = root.find(f"{{{_P_NS}}}cSld/{{{_P_NS}}}spTree")
            if sp_tree is None:
                sp_tree = root
            for child in sp_tree:
                if child.tag == _P_GRAPHIC_FRAME:
                    graphic_data = child.find(".//{%s}graphicData" % _A_NS)
                    uri = graphic_data.get("uri", "") if graphic_data is not None else ""
                    if uri.endswith(_URI_TABLE):
                        tbl = child.find(".//" + _A_TBL)
                        if tbl is not None:
                            fields.extend(_xml_table_rows(tbl))
                    elif uri.endswith(_URI_CHART):
                        # 图表内容在独立的 chartN.xml part 里，不在 slide xml 内，
                        # 因此要顺着该页的 _rels 找过去再解析（仍是"读产物原文"）。
                        for target in _xml_chart_targets(archive, name):
                            fields.extend(_xml_chart_fields(archive.read(target)))
                elif child.tag == _P_SP:
                    cnv = child.find(".//" + _P_CNVPR)
                    shape_name = cnv.get("name") if cnv is not None else ""
                    lines = _xml_text_of_paragraphs(child)
                    if shape_name == TITLE_SHAPE_NAME:
                        title = "\n".join(lines)
                    else:
                        fields.extend(lines)

            views.append(
                RoundTripView(
                    index=index,
                    kind=kind,
                    title=title,
                    paragraphs=tuple(fields),
                    text="\n".join(((title,) if title else ()) + tuple(fields)),
                )
            )
    return views


# ---------------------------------------------------------------------------
# Markdown → 富文本
# ---------------------------------------------------------------------------

#: 行内加粗：`**x**` 与 `__x__`。非贪婪，允许中文。
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
#: 行内斜体：`*x*`（不匹配 `**`，因为上面先消费掉了）。
_ITALIC_RE = re.compile(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)")
#: 行内代码：`` `x` ``。
_CODE_RE = re.compile(r"`([^`]+)`")
#: 列表项：`- ` / `* ` / `+ `。
_BULLET_RE = re.compile(r"^\s*[-*+]\s+")
#: 有序列表项：`1. ` / `1) `。
_ORDERED_RE = re.compile(r"^\s*(\d+)[.)]\s+")
#: ATX 标题：`### 标题`。
_HEADING_RE = re.compile(r"^\s*(#{1,6})\s+(.*?)\s*#*\s*$")


@dataclass(frozen=True)
class InlineRun:
    """一段行内富文本。"""

    text: str
    bold: bool = False
    italic: bool = False
    code: bool = False


@dataclass(frozen=True)
class ParsedLine:
    """一行解析结果。"""

    runs: tuple[InlineRun, ...]
    #: 0=正文；1..6=Markdown 标题层级；`None` 表示列表项。
    heading_level: int | None = None
    #: 列表项标记文本（`•` 或 `1.`），非列表为 `None`。
    list_marker: str | None = None

    @property
    def text(self) -> str:
        return "".join(r.text for r in self.runs)


def _parse_inline(text: str) -> tuple[InlineRun, ...]:
    """把一行文本切成富文本片段。**保序、不丢字。**

    实现要点：用一条"联合扫描"逐个消费标记，遇到就切换样式、遇到非标记字符就
    原样累积。这样 `**a**b`、`x*1*`、未闭合的 `**` 都能退化处理，不会吞字符。
    """
    runs: list[InlineRun] = []
    buffer: list[str] = []
    index = 0
    length = len(text)

    def flush(bold: bool = False, italic: bool = False, code: bool = False) -> None:
        if buffer:
            runs.append(InlineRun("".join(buffer), bold=bold, italic=italic, code=code))
            buffer.clear()

    while index < length:
        char = text[index]

        if text.startswith("**", index):
            end = text.find("**", index + 2)
            if end > index + 2:
                flush()
                runs.append(InlineRun(text[index + 2:end], bold=True))
                index = end + 2
                continue

        if char == "`":
            end = text.find("`", index + 1)
            if end > index + 1:
                flush()
                runs.append(InlineRun(text[index + 1:end], code=True))
                index = end + 1
                continue

        if char == "*" and index + 1 < length and not text[index + 1].isspace():
            end = text.find("*", index + 1)
            if end > index + 1 and not text[end - 1].isspace():
                flush()
                runs.append(InlineRun(text[index + 1:end], italic=True))
                index = end + 1
                continue

        if char == "_" and text.startswith("__", index):
            end = text.find("__", index + 2)
            if end > index + 2:
                flush()
                runs.append(InlineRun(text[index + 2:end], bold=True))
                index = end + 2
                continue

        buffer.append(char)
        index += 1

    flush()
    return tuple(runs) if runs else (InlineRun(""),)


def parse_markdown(text: str) -> tuple[ParsedLine, ...]:
    """把一行/多行文本解析成 `ParsedLine` 序列。

    处理：`##` ATX 标题（层级 → 字号/加粗）、`- `/`* `/`1. ` 列表、行内 `**粗**`
    `*斜*` `` `码` ``。**未识别的标记原样保留为文本** —— 不猜测、不丢弃。
    """
    lines: list[ParsedLine] = []
    for raw in text.splitlines():
        if not raw.strip():
            continue

        heading = _HEADING_RE.match(raw)
        if heading:
            runs = _parse_inline(heading.group(2).strip())
            lines.append(ParsedLine(runs=runs, heading_level=len(heading.group(1))))
            continue

        ordered = _ORDERED_RE.match(raw)
        if ordered:
            runs = _parse_inline(_ORDERED_RE.sub("", raw))
            lines.append(ParsedLine(runs=runs, list_marker=f"{ordered.group(1)}."))
            continue

        if _BULLET_RE.match(raw):
            runs = _parse_inline(_BULLET_RE.sub("", raw))
            lines.append(ParsedLine(runs=runs, list_marker="•"))
            continue

        lines.append(ParsedLine(runs=_parse_inline(raw)))
    return tuple(lines)


# ---------------------------------------------------------------------------
# 文本度量与排版（几何在生成时就裁定，避免溢出/重叠）
# ---------------------------------------------------------------------------

#: 一个"em"宽度：CJK 全角 ≈ 1.0，拉丁/数字 ≈ 0.55。
_WIDE_RANGES = (
    (0x1100, 0x115F), (0x2E80, 0x9FFF), (0xA960, 0xA97F),
    (0xAC00, 0xD7AF), (0xF900, 0xFAFF), (0xFE30, 0xFE4F),
    (0xFF00, 0xFF60), (0xFFE0, 0xFFE6),
)


def _char_width_em(char: str) -> float:
    code = ord(char)
    for low, high in _WIDE_RANGES:
        if low <= code <= high:
            return 1.0
    return 0.55


#: CJK 与拉丁/数字**交界处**的自动间距（em）。
#:
#: ★为什么必须有这一项（真环境实测，R-…）：CJK 排版惯例会在汉字与西文/数字之间
#: 插入约 0.25 em 的自动间距，LibreOffice / PowerPoint 都这么做。旧模型只算
#: 字符本身宽度 ⇒ 跨文种的行被**低估**约 0.25 em/处，于是"我们排成 1 行"的文字
#: 在真实渲染里被**再折一次**：
#:
#: * idx 142 封面标题 `国金证券股份有限公司2025年度年报审计`（44 pt，框宽 816 pt）
#:   估算 800.8 pt（放得下）→ 实际 807.8 pt + 两处边界间距 ≈ 829.8 pt（放不下）
#:   ⇒ 渲染器把末字 `计` 推下一行 ⇒ 封面标题变 3 行、压到副标题上，
#:   `render_readback` 报「重叠 49%（5099.6 pt²）」。**这是我们自己量错，不是模型写坏。**
#:
#: 取 0.25（不是 0.5）：间距是**两侧各 0.125 em** 的合成，按 0.25 记略偏保守 ——
#: 宁可少放一个字，也不要让渲染器替我们折行。
_CJK_LATIN_GAP_EM = 0.25


def _is_wide_char(char: str) -> bool:
    code = ord(char)
    return any(low <= code <= high for low, high in _WIDE_RANGES)


def _boundary_gap_em(previous: str, current: str) -> float:
    """两个相邻字符之间是否会有**自动间距**（CJK ↔ 拉丁/数字）。"""
    if not previous or not current:
        return 0.0
    prev_latin = previous.isascii() and previous.isalnum()
    cur_latin = current.isascii() and current.isalnum()
    if (_is_wide_char(previous) and cur_latin) or (prev_latin and _is_wide_char(current)):
        return _CJK_LATIN_GAP_EM
    return 0.0


def _text_width_pt(text: str, font_pt: float) -> float:
    total = 0.0
    previous = ""
    for char in text:
        total += _char_width_em(char) + _boundary_gap_em(previous, char)
        previous = char
    return total * font_pt


def _slice_runs(runs: tuple[InlineRun, ...], limit: float, font_pt: float
                ) -> tuple[tuple[InlineRun, ...], tuple[InlineRun, ...], float]:
    """从 `runs` 头部切下**显示宽度不超过 limit** 的一段。

    返回 `(本行 runs, 剩余 runs, 本行宽度)`。宽度是**逐字符累积**的，
    因此富文本样式在折行后依然保留 —— 这一点很关键：
    早期版本先把段落拍扁成字符串再折行，`**加粗**` 的样式信息会在折行处丢失。
    返回 `(剩余, ...)` 为空元组表示这一段吃完了全部内容。

    ## ★T118-A：硬切点**不得落在数字 token 内部**

    按宽度硬切会把 `127.04万元` 切成 `127.` + `04万元` ——
    实测这单独造成 **10/35 次 provenance 失败**（R-118）。
    **⇒ 切点若落在 token 内部，前移到 token 之前（整 token 推到下一行）。**

    ⚠️ **唯一例外**：token **从行首开始**且**本身就放不下** ⇒ **保持硬切**。
    否则切点会退到 0，`_wrap_runs` 的 `while` 拿到"空行 + 原样的剩余"会**死循环**；
    且这与"放不下时不裁字、由 render 门禁报告"的既有行为一致（不得改变）。
    """
    taken: list[InlineRun] = []
    used = 0.0
    cut: int | None = None          # 硬切点（相对 runs 展平文本的字符下标）
    position = 0                    # 已接受的字符数 = 当前边界
    previous = ""                   # 上一字符（跨 run 连续），用于边界间距
    for index, run in enumerate(runs):
        taken_chars: list[str] = []
        for char in run.text:
            width = (_char_width_em(char) + _boundary_gap_em(previous, char)) * font_pt
            if used + width > limit and (taken or taken_chars):
                cut = position
                break
            taken_chars.append(char)
            used += width
            position += 1
            previous = char
        if taken_chars:
            taken.append(InlineRun("".join(taken_chars), bold=run.bold,
                                   italic=run.italic, code=run.code))
        if cut is not None:
            break

    if cut is None:
        return tuple(taken), (), used

    # ★数字 token 不可切分：把切点前移（绝不退到 0）
    adjusted = _back_off_number_boundary(runs, cut)
    if adjusted != cut:
        head, rest = _split_runs_at(runs, adjusted)
        return head, rest, _text_width_pt("".join(r.text for r in head), font_pt)

    return tuple(taken), _split_runs_at(runs, cut)[1], used


#: 可断行字符：空格与中日英标点之后。（中文没有空格，不能只按词折行。）
_BREAK_CHARS = " \t、，。；：！？）】》」』,.;:!?)]}>"

#: 紧邻数字、**属于数字 token 本体**的单位与百分号（T118-A）。
#: 开发者裁决：`\d+(\.\d+)?` 及其**紧邻**的单位/百分号视为**不可切分单元**。
_NUMBER_UNITS = (
    "万元", "公里", "百分", "元", "吨", "亩", "%", "件", "人", "户",
    "家", "个", "次", "台", "份",
)

#: 不可切分的**数字 token**：数字（含小数点、千分位）＋紧邻的单位/百分号。
#:
#: ⚠️ **为什么必须把它当"原子"**：折行若在数字内部断开，回读后
#: `provenance` 门禁会把 `127.` 与 `04万元` 当成**两个 token**，
#: 而两个都不在材料里 ⇒ 报「无法溯源」。
#: **实测影响面**：真实产物 38 处腰斩，单变量实验下 **10/35 次 provenance
#: 失败纯由它造成**（R-118：缺陷在我们自己的装置里，却被读成被测对象的属性）。
#:
#: `[.,，]` 一并纳入：`1,234.5` 这类千分位与外来的 `1，234` 是**同一个失效模式**
#: （断点两侧都是数字）。**这一处比裁决书的字面略宽**，理由与影响已在
#: `reports/` 的回报里列明 —— 若开发者要求**严格按字面收窄**，
#: 把字符类改成 `\.` 即可。
_NUMBER_TOKEN_RE = re.compile(
    r"\d+(?:[.,，]\d+)*(?:" + "|".join(_NUMBER_UNITS) + r")?"
)


def _number_spans(text: str) -> list[tuple[int, int]]:
    """`text` 里全部不可切分数字 token 的 `(起, 止)` 半开区间。"""
    return [(m.start(), m.end()) for m in _NUMBER_TOKEN_RE.finditer(text)]


def _split_runs_at(runs: tuple[InlineRun, ...], index: int
                   ) -> tuple[tuple[InlineRun, ...], tuple[InlineRun, ...]]:
    """在展平文本的字符下标 `index` 处把 `runs` 切成 `(左, 右)`。

    ★**保留每段的粗体/斜体/等宽样式** —— 切点落在某一段内部时，
    把该段一分为二、样式各自继承。**不丢字符**（宪法 6.3）。
    """
    left: list[InlineRun] = []
    right: list[InlineRun] = []
    consumed = 0
    for run in runs:
        length = len(run.text)
        if consumed + length <= index:
            left.append(run)
        elif consumed >= index:
            right.append(run)
        else:
            take = index - consumed
            left.append(InlineRun(run.text[:take], bold=run.bold,
                                  italic=run.italic, code=run.code))
            right.append(InlineRun(run.text[take:], bold=run.bold,
                                   italic=run.italic, code=run.code))
        consumed += length
    return tuple(left), tuple(right)


def _back_off_number_boundary(runs: tuple[InlineRun, ...], cut: int) -> int:
    """把**落在数字 token 内部**的切点 `cut` 前移到该 token 之前（T118-A 第 2 条）。

    ⚠️ **绝不返回 0**：切点若前移到 0，调用方会拿到"空行 + 原样的剩余"，
    `_wrap_runs` 的 `while` 会**死循环**。当整个 token 从行首开始
    （即**单 token 本身就放不下**）时**保持硬切** ——
    这正是"放不下时不裁字、由 render 门禁报告"的既有行为，**不得改变**（第 3 条）。
    """
    flat = "".join(run.text for run in runs)
    for start, end in _number_spans(flat):
        if start < cut < end:
            return start if start > 0 else cut
    return cut


def _break_splits_number(flat: str, index: int) -> bool:
    """`flat[index]` 这个断点字符是否**夹在两个数字之间**（`\\d.\\d` 同族）。

    ⇒ 是则**不得**在此断开（T118-A 第 1 条：小数点不是句末）。
    """
    if index <= 0 or index + 1 >= len(flat):
        return False
    return flat[index - 1].isdigit() and flat[index + 1].isdigit()


def _prefer_break(runs: tuple[InlineRun, ...], font_pt: float, limit: float
                  ) -> tuple[tuple[InlineRun, ...], tuple[InlineRun, ...]] | None:
    """在本行已取的 runs 里找一个"更自然的断点"（标点/空格之后）。

    若断点就在行尾，或找不到，返回 `None`（表示按宽度硬断）。
    **不丢字符**：断点后的内容进入"剩余"，会出现在下一行。

    ## ★T118-A 第 1 条：小数点**不是**句末断点

    `_BREAK_CHARS` 里含 `.`，于是 `127.04万元` 会被断成 `127.` + `04万元`。
    **⇒ 断点字符若夹在两个数字之间（`\\d.\\d`），跳过它继续往前找。**

    ⚠️ **为什么不能直接把 `.` 从 `_BREAK_CHARS` 里删掉**：
    英文句末的 `.` **确实**是合法断点（`... end of sentence. Next`），
    删掉会让英文长句失去标点断点、退化成硬切。
    **⇒ 判据必须是"这个 `.` 在不在数字内部"，不是"它是不是 `.`"。**
    """
    positions: list[tuple[int, int]] = []  # (run 下标, run 内字符下标)
    for ri, run in enumerate(runs):
        for ci, char in enumerate(run.text):
            if char in _BREAK_CHARS:
                positions.append((ri, ci))
    if not positions:
        return None

    flat = "".join(run.text for run in runs)
    # 每个 (ri, ci) 对应的**展平下标**（跨 run 判断"前后都是数字"必需）
    starts: list[int] = []
    offset = 0
    for run in runs:
        starts.append(offset)
        offset += len(run.text)

    for ri, ci in reversed(positions):
        if _break_splits_number(flat, starts[ri] + ci):
            continue
        head = list(runs[:ri])
        head_text = runs[ri].text[: ci + 1]
        if head_text.strip():
            head.append(InlineRun(head_text, bold=runs[ri].bold,
                                  italic=runs[ri].italic, code=runs[ri].code))
        tail_text = runs[ri].text[ci + 1:]
        tail: list[InlineRun] = []
        if tail_text:
            tail.append(InlineRun(tail_text, bold=runs[ri].bold,
                                  italic=runs[ri].italic, code=runs[ri].code))
        tail.extend(runs[ri + 1:])
        # 行首空白不要带到下一行（视觉上会变成缩进）。
        while tail and tail[0].text and tail[0].text[0] in " \t":
            trimmed = tail[0].text.lstrip(" \t")
            if trimmed:
                tail[0] = InlineRun(trimmed, bold=tail[0].bold,
                                    italic=tail[0].italic, code=tail[0].code)
                break
            tail.pop(0)
        if not tail:
            return None  # 断点在末尾 = 整行都放得下，交给调用方判满
        # ★断点前的 head 也不得在数字内部收尾（否则等于换个方向腰斩）
        if _ends_inside_number("".join(r.text for r in head)):
            continue
        return tuple(head), tuple(tail)
    return None


def _ends_inside_number(text: str) -> bool:
    """`text` 的**结尾**是否落在某个数字 token 内部（该 token 还没写完）。"""
    if not text:
        return False
    if not text[-1].isdigit() and text[-1] not in ".,，":
        return False
    # 结尾是数字/小数点/千分位 ⇒ 看是否紧跟在某个已完结的 token 之后
    for start, end in _number_spans(text):
        if end == len(text):
            return False        # 恰好在 token 边界上 ⇒ 安全
        if start < len(text) < end:
            return True         # 落在 token 内部 ⇒ 会腰斩
    return False


def _wrap_runs(runs: tuple[InlineRun, ...], font_pt: float, box_width_in: float
               ) -> list[tuple[InlineRun, ...]]:
    """按**显示宽度**把富文本折成多行，**保留每段的粗体/斜体/等宽样式**。"""
    limit = box_width_in * 72.0
    if limit <= 0:
        return [runs]

    lines: list[tuple[InlineRun, ...]] = []
    remaining = runs
    while True:
        if not remaining:
            break
        head, rest, width = _slice_runs(remaining, limit, font_pt)
        if not rest:
            lines.append(head)
            break
        if width >= limit * 0.6:
            # 接近整行时才回退到标点断点，避免把行切得过短。
            preferred = _prefer_break(head, font_pt, limit)
            if preferred is not None:
                preferred_head, preferred_tail = preferred
                head = preferred_head
                # ⚠️ 必须把"断点之后的尾巴"接回**原来的剩余部分**上。
                # 早期版本写成 `head, rest = preferred`，于是 `_slice_runs`
                # 已经切出来的那一段（`rest`）被整段丢弃 —— 实测一段 103 字的
                # 正文只剩 59 字落进产物，属静默丢内容（违反宪法 6.3）。
                rest = preferred_tail + rest
        lines.append(head)
        remaining = rest
    return lines or [runs]


def _fit_text(
    paragraphs: Sequence[ParsedLine],
    box_width_in: float,
    box_height_in: float,
    base_pt: float,
    min_pt: float = MIN_FONT_PT,
) -> tuple[float, list[tuple[tuple[InlineRun, ...], bool, bool]]]:
    """选定能把内容放进框里的字号，并返回折好行的富文本。

    返回的每行是 `(runs, is_bullet, is_heading)`：
    `run.bold/italic/code` 保留行内样式，`is_bullet` 决定要不要画项目符号
    （用 OOXML 的 `buChar`/`buAutoNum`，**不是**往文本里塞 `- `），
    `is_heading` 决定字号是否升一档。

    **确定性**：从 `base_pt` 起每次降 1pt，取第一个放得下的字号。
    降到 `min_pt` 仍放不下时返回 `min_pt` 的结果 —— **不裁字、不抛错**：
    剩余风险由 `gates/render` 的几何校验报告，而不是在这里悄悄删内容。
    """
    size = base_pt
    while size >= min_pt:
        laid = _layout_at(paragraphs, box_width_in, size)
        needed_in = sum(
            (size * 1.1 if heading else size) * 1.32 / 72.0 + 4.0 / 72.0
            for _, _, heading in laid
        )
        if needed_in <= box_height_in:
            return size, laid
        size -= 1.0
    return min_pt, _layout_at(paragraphs, box_width_in, min_pt)


def _layout_at(
    paragraphs: Sequence[ParsedLine], box_width_in: float, size_pt: float
) -> list[tuple[tuple[InlineRun, ...], bool, bool]]:
    """在固定字号下把段落折成 (runs, is_bullet, is_heading) 行序列。"""
    laid: list[tuple[tuple[InlineRun, ...], bool, bool]] = []
    for parsed in paragraphs:
        if parsed.heading_level:
            # Markdown 标题层级 → 字号档位：一级最大。层级只影响观感，
            # 章法上"这是标题"这一事实由 bold + 字号共同表达。
            heading_pt = size_pt * (1.0 + 0.12 * (4 - min(parsed.heading_level, 4)))
            indent = box_width_in * 0.02 * (parsed.heading_level - 1)
            runs = tuple(InlineRun(r.text, bold=True, italic=r.italic, code=r.code)
                         for r in parsed.runs)
            for line_runs in _wrap_runs(runs, heading_pt, box_width_in - indent):
                laid.append((line_runs, False, True))
            continue

        is_bullet = parsed.list_marker is not None
        marker_w = 0.35 if is_bullet else 0.0
        for line_idx, line_runs in enumerate(_wrap_runs(parsed.runs, size_pt, box_width_in - marker_w)):
            laid.append((line_runs, is_bullet and line_idx == 0, False))
    return laid


def _title_lines(title: str, font_pt: float, box_width_in: float
                 ) -> list[tuple[tuple[InlineRun, ...], bool, bool]]:
    """标题：加粗、无项目符号，按宽度折行。"""
    runs = tuple(InlineRun(r.text, bold=True, italic=r.italic, code=r.code)
                 for r in _parse_inline(title))
    return [(line, False, False) for line in _wrap_runs(runs, font_pt, box_width_in)]


def _title_font_pt(
    title: str, base_pt: float, box_width_in: float, box_height_in: float,
    min_pt: float = 20.0,
) -> float:
    """标题字号：从 `base_pt` 起每次降 1 pt，取第一个**行数放得进框高**的字号。

    ★为什么标题也要收缩（与 `_fit_text` 同一条纪律）：标题框是**固定高度**的，
    折出来的行数超过框高就会溢出到下一个区域 —— 封面标题压副标题、
    内容页标题压正文，`render_readback` 只能判「重叠」，读的人只能看到一团。
    旧实现标题一律用 `base_pt` 硬排：模型给的长标题（42 字）直接压上副标题。

    行高口径与 `_fit_text` 一致（`size * 1.32 + 4pt` 段后距），
    保证"同一份产物里标题与正文的行高估算不会各说一套"。

    降到 `min_pt` 仍放不下就返回 `min_pt` 的结果——**不裁字**：
    剩余风险由 `gates/render` 如实报告，而不是在这里悄悄删内容。
    """
    size = float(base_pt)
    while size >= min_pt:
        lines = _title_lines(title, size, box_width_in)
        needed_in = len(lines) * (size * 1.42 / 72.0 + 4.0 / 72.0)
        if needed_in <= box_height_in * 0.85:
            return size
        size -= 1.0
    return float(min_pt)


def _write_lines(
    frame: Any,
    lines: Sequence[tuple[tuple[InlineRun, ...], bool, bool]],
    size_pt: float,
    align: str = "left",
    color: RGBColor | None = None,
) -> None:
    """把折好行的富文本写进文本框。**每行一个段落，逐 run 保留样式**。"""
    alignment = {
        "left": PP_ALIGN.LEFT,
        "center": PP_ALIGN.CENTER,
        "right": PP_ALIGN.RIGHT,
    }[align]

    frame.clear()
    if not lines:
        lines = [((InlineRun(""),), False, False)]

    for index, (runs, is_bullet, is_heading) in enumerate(lines):
        para = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        para.alignment = alignment
        para.line_spacing = 1.15
        para.space_after = Pt(4)
        run_pt = size_pt * (1.1 if is_heading else 1.0)

        if align != "center":
            # 项目符号走 OOXML 原生 buChar —— 这样回读到的文本里**没有** `•`，
            # 门禁看到的就是用户读到的文字本身（旧项目把符号写进文本，
            # 导致字数统计与占位判定都被符号污染）。
            _set_paragraph_bullet(para, "•" if is_bullet else None)

        for run in runs:
            r = para.add_run()
            r.text = run.text
            _set_font(
                r.font,
                run_pt,
                bold=run.bold or is_heading,
                italic=run.italic,
                color=color,
                name_latin="Consolas" if run.code else LATIN_FONT,
            )


def _set_paragraph_bullet(para: Any, char: str | None) -> None:
    """设置/清除段落项目符号（`a:buChar` / `a:buNone`）。

    直接操作 XML 是因为 python-pptx 1.0.2 没有暴露项目符号 API。
    `a:pPr` 的子元素顺序在 OOXML 里是有约束的（`buNone`/`buChar` 必须在
    `lnSpc`/`spcBef`/`spcAft` **之后**、`defRPr` **之前**），所以用
    `buNone` 占位再替换，避免插到非法位置被阅读器判为损坏文档。
    """
    pPr = para._p.get_or_add_pPr()
    existing = pPr.find(qn("a:buNone"))
    if existing is None:
        existing = pPr.find(qn("a:buChar"))
    if existing is None:
        existing = etree.SubElement(pPr, qn("a:buNone"))
    if char is None:
        existing.tag = qn("a:buNone")
        for attr in list(existing.attrib):
            del existing.attrib[attr]
    else:
        existing.tag = qn("a:buChar")
        existing.set("char", char)


# ---------------------------------------------------------------------------
# 底层 XML 助手
# ---------------------------------------------------------------------------


def _set_font(font: Any, size_pt: float, *, bold: bool = False,
              italic: bool = False, color: RGBColor | None = None,
              name_latin: str = LATIN_FONT, name_ea: str = EA_FONT) -> None:
    """统一设置字体，**并显式写 `a:ea`**。

    `font.name` 只写 `a:latin`；而中文实际由 `a:ea`（East Asian）决定。
    不写 `a:ea` 时，阅读器用它自己的默认中文字体 —— 在别人的机器上
    字号、行高、甚至字形都会变（旧项目"同一份文件在不同电脑上排版不同"的成因之一）。
    """
    font.size = Pt(size_pt)
    font.bold = bold
    font.italic = italic
    font.name = name_latin
    if color is not None:
        font.color.rgb = color
    rpr = font._rPr
    ea = rpr.find(qn("a:ea"))
    if ea is None:
        ea = etree.SubElement(rpr, qn("a:ea"))
    ea.set("typeface", name_ea)


def _new_textbox(slide: Any, box: tuple[float, float, float, float],
                 name: str | None = None) -> Any:
    """在指定几何位置建一个文本框。**几何全部来自 `LayoutSpec`**（版式由代码裁定）。"""
    left, top, width, height = box
    shape = slide.shapes.add_textbox(
        Inches(left), Inches(top), Inches(width), Inches(height)
    )
    if name:
        shape.name = name
    frame = shape.text_frame
    frame.word_wrap = True
    # 不用"按文本缩放形状"：那会让形状尺寸随内容变化，几何不可预测、
    # 也无法在生成时判定是否溢出。宁可固定框、缩字号，也不让框乱跑。
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.vertical_anchor = MSO_ANCHOR.TOP
    frame.margin_left = frame.margin_right = Emu(int(0.04 * _EMU_PER_IN))
    frame.margin_top = frame.margin_bottom = Emu(int(0.02 * _EMU_PER_IN))
    return shape


# ---------------------------------------------------------------------------
# 真表格
# ---------------------------------------------------------------------------

#: 表格样式：Office 内建的"中蓝"网格样式 GUID。显式指定，
#: 避免不同阅读器按各自的默认样式渲染（旧项目表格在不同机器上观感不一致）。
_TABLE_STYLE = "{5940675A-B579-460E-94D1-54222C63F5DA}"
_HEADER_BG = RGBColor(0x1F, 0x3B, 0x57)
_BAND_BG = RGBColor(0xF2, 0xF5, 0xF9)
_WHITE = RGBColor(0xFF, 0xFF, 0xFF)


def _assert_grid_matches_model(table: TableContent,
                               declared: Sequence[str]) -> None:
    """锁住「写入器拼网格的口径 == 内容模型声明的 `grid_fields()` 口径」。

    **为什么不直接拿 `grid_fields()` 反解出单元格**：它返回的是供门禁阅读的
    *文本视图*，分隔符 `" | "` 本身可能就是单元格内容的一部分 ——
    `header=('a | b', 'c')` 会拼成 `'a | b | c'`，`split(" | ")` 反解出 3 个格子
    （实际 2 列），表格结构就被悄悄改坏了。故此处**只比对、不反解**：
    两种实现各自拼一次同一份原始数据，整条比对。

    **为什么不用 `cells()` 来比对**：`cells()` 会把短行**补齐**到 `width`
    （写入器需要它来画完整网格），而 `grid_fields()` 拼的是**未补齐**的原始行。
    实测：`rows=(('1',),)` 时 `cells()` 拼出 `'1 |  | '`，`grid_fields()` 是 `'1'`。
    拿补齐后的版本比对会**误报**。故比对一律用本体的 `header`/`rows`，
    与 `grid_fields()` 的实现口径严格对应。

    口径若被单方面改动（例如 content.py 换了分隔符而这里没跟上），此处立即抛错，
    而不是让「模型声明的表格」与「产物里的表格」悄悄变成两张不同的表
    —— 宪法 6.3（不静默）、6.5（fail-closed）。
    """
    ours = (" | ".join(table.header),) + tuple(" | ".join(row) for row in table.rows)
    if tuple(ours) != tuple(declared):
        raise PptxWriteError(
            "表格网格口径与内容模型不一致："
            f"写入器拼出 {list(ours)!r}，模型声明 {list(declared)!r}"
        )


def _add_table(page: Any, slide: SlideContent,
               box: tuple[float, float, float, float]) -> Any:
    """写一个**真表格对象**（`<a:tbl>`），而不是文本框拼的。

    FR-016 的"真表格"在 OOXML 里就是 `<p:graphicFrame>` 内嵌 `<a:tbl>`；
    本函数走 `shapes.add_table()`，因此产物里必然出现 `<a:tbl>` 节点 ——
    这正是测试用 `zipfile` + XML 断言的证据。

    行高按**行数**摊分可用高度，保证表格整体落在给定框内（不溢出页面）。
    网格内容取自 `table.cells()`（内容模型的**单元格级**公开访问器）：
    「短行补齐到列数」这条规则只有那一处实现，本函数不再自己补一遍 ——
    同一规则两处实现终将不一致（宪法 3.1）。
    写盘前另与 `slide.grid_fields()` 核对口径，确保"模型声明的那张表"
    就是"产物里的那张表"。
    """
    table = slide.table
    if table is None:  # 调用方已保证；此处 fail-closed，而不是画个空表充数
        raise PptxWriteError("_add_table 收到 table 为 None 的页面")
    _assert_grid_matches_model(table, slide.grid_fields())

    # `cells()` 已把短行补齐到 `width`，故下面按行索引取值不会越界。
    cells = table.cells()
    header_row, data_rows = cells[0], cells[1:]
    left, top, width, height = box
    cols = table.width
    total_rows = 1 + len(data_rows)

    shape = page.shapes.add_table(
        total_rows, cols, Inches(left), Inches(top), Inches(width), Inches(height)
    )
    tbl = shape.table

    tbl_pr = tbl._tbl.find(qn("a:tblPr"))
    if tbl_pr is not None:
        style = tbl_pr.find(qn("a:tableStyleId"))
        if style is not None:
            style.text = _TABLE_STYLE

    # 等分列宽，首行固定较矮。
    col_width = Inches(width / cols)
    for column in tbl.columns:
        column.width = col_width
    header_h = Inches(min(0.5, height / max(total_rows, 1)))
    body_h = Inches(max((height - 0.5) / max(len(data_rows), 1), 0.3))
    tbl.rows[0].height = header_h
    for index in range(1, total_rows):
        tbl.rows[index].height = body_h

    # 表头字号按列宽自适应（列多则字小），避免长表头折行撑破行高。
    header_pt = min(16.0, max(9.0, width / cols * 72.0 / 6.0))
    body_pt = min(14.0, max(9.0, width / cols * 72.0 / 7.0))

    for col, text in enumerate(header_row):
        cell = tbl.cell(0, col)
        cell.fill.solid()
        cell.fill.fore_color.rgb = _HEADER_BG
        _fill_cell(cell, text, header_pt, RGBColor(0xFF, 0xFF, 0xFF), bold=True)

    for r, row in enumerate(data_rows, start=1):
        for col in range(cols):
            cell = tbl.cell(r, col)
            if r % 2 == 0:
                cell.fill.solid()
                cell.fill.fore_color.rgb = _BAND_BG
            # `cells()` 已补齐到 `width`，故 `row[col]` 恒有效。
            _fill_cell(cell, row[col], body_pt, None)

    return shape


def _fill_cell(cell: Any, text: str, size_pt: float,
               color: RGBColor | None, bold: bool = False) -> None:
    """写单元格。**单元格内也走富文本解析**（模型常把 `**关键**` 写进表格）。"""
    # 数值格去掉 `>=` 这类比较运算符残渣（B5-2；幂等，纯格式层）
    text = _slots.strip_value_prefix(text)
    frame = cell.text_frame
    frame.word_wrap = True
    frame.clear()
    paragraphs = parse_markdown(text) or (ParsedLine(runs=(InlineRun(""),)),)
    for index, parsed in enumerate(paragraphs):
        para = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        para.line_spacing = 1.05
        for run in parsed.runs:
            r = para.add_run()
            r.text = run.text
            _set_font(r.font, size_pt, bold=bold or run.bold,
                      italic=run.italic, color=color)


# ---------------------------------------------------------------------------
# 真图形
# ---------------------------------------------------------------------------

_CHART_TYPES = {
    "bar": XL_CHART_TYPE.COLUMN_CLUSTERED,
    "line": XL_CHART_TYPE.LINE_MARKERS,
    "pie": XL_CHART_TYPE.PIE,
}


def _add_chart(slide: Any, chart: ChartContent,
               box: tuple[float, float, float, float]) -> Any:
    """写一个**原生 OOXML chart**（`c:chartPart`），不是截图。

    先用 `chart.require_min_points` 拦一道 —— 数据点不足时抛
    `ChartRenderError`，**不出图**（旧项目拒因：`可用于成图的数据点不足（1 个）`）。
    python-pptx 自己**不会**拦：实测 1 个数据点也能建出图，所以这里是必须的闸门。

    饼图在 `chart.py` 侧限制为单系列（多系列占比会被静默丢弃 → 结论错误）。
    """
    require_min_points(chart)

    left, top, width, height = box
    # R-60（A2）：**缺失类目时不得编造序号** —— 单一决策点在 `chart_categories`，
    # 本处只是调用者（三处同源缺陷的处置，见该模块 docstring）。
    categories = category_labels_or_placeholder(chart)

    data = CategoryChartData()
    data.categories = categories
    for series in chart.series:
        data.add_series(series.name, tuple(series.values))

    chart_type = _CHART_TYPES.get(chart.chart_type)
    if chart_type is None:
        raise PptxWriteError(f"未知图表类型 {chart.chart_type!r}")

    # 与 SVG 分支共用同一条判据（单一真相源），避免"SVG 拒绝、pptx 照画"。
    require_single_series_for_pie(chart)

    frame = slide.shapes.add_chart(
        chart_type, Inches(left), Inches(top), Inches(width), Inches(height), data
    )
    ooxml_chart = frame.chart

    # R-60（A2）：缺类目时**在标题上留痕**（读者可见 + 门禁可读，载体论证见
    # `chart_categories.GAP_NOTE` 的三维穷举表）。⚠️ 这是【产品决策】：
    # 让读者看见"类目缺失"，而不是拒绝交付整份产物（R-62）。
    title_text = title_with_gap_note(chart).strip()
    if title_text:
        ooxml_chart.has_title = True
        title_frame = ooxml_chart.chart_title.text_frame
        title_frame.text = title_text
        for para in title_frame.paragraphs:
            for run in para.runs:
                _set_font(run.font, 16.0, bold=True)
            para.alignment = PP_ALIGN.LEFT

    ooxml_chart.has_legend = chart.chart_type == "pie" or len(chart.series) > 1
    if ooxml_chart.has_legend:
        ooxml_chart.legend.position = XL_LEGEND_POSITION.BOTTOM
        ooxml_chart.legend.include_in_layout = False

    # 数据标签：饼图显示占比，柱/线显示数值 —— 旧项目图表"看完不知道数是多少"。
    plot = ooxml_chart.plots[0]
    plot.has_data_labels = True
    labels = plot.data_labels
    labels.number_format = "0.##"
    labels.number_format_is_linked = False
    if chart.chart_type == "pie":
        labels.show_percentage = True
        labels.show_value = False
    else:
        labels.show_value = True

    # 中文轴标签要设 ea 字体，否则阅读器回退字体后中文变方框。
    for axis in (ooxml_chart.category_axis, ooxml_chart.value_axis):
        try:
            tick = axis.tick_labels.font
            tick.size = Pt(12)
            _set_font(tick, 12.0)
        except (AttributeError, ValueError):  # 饼图没有坐标轴
            pass

    return frame


# ---------------------------------------------------------------------------
# 单页渲染
# ---------------------------------------------------------------------------


def _fields_to_paragraphs(
    fields: Iterable[str], bullets: Sequence[str] = ()
) -> tuple[ParsedLine, ...]:
    """把内容模型的**文本字段**转成富文本行（Markdown 解析 + 要点符号）。

    `fields` 一律取自 `content.SlideContent` 的公开字段分解方法
    （`prose_fields()` / `caption_fields()`），本函数只做**呈现**：解析行内标记、
    给要点补原生项目符号。它**不再自己判断**"哪些文本算散文、哪些算说明" ——
    那是内容模型的语义，在这里再立一份，必然与门禁的口径漂移；
    而"同一规则多处实现终将不一致"正是本项目要避免的缺陷（见 `content.py`
    `prose_fields()` 的说明）。

    `bullets` 只用于**样式判定**（该字段要不要画项目符号）：内容取自公开方法，
    是否加点取自模型自身的结构，两者不冲突。
    """
    bullet_set = {b for b in bullets if b.strip()}
    parsed: list[ParsedLine] = []
    for field in fields:
        if not field.strip():
            continue
        lines = parse_markdown(field)
        if field in bullet_set and lines and lines[0].list_marker is None:
            # 要点统一带项目符号 —— 模型常把 "- " 省掉。
            lines = (ParsedLine(runs=lines[0].runs,
                                heading_level=lines[0].heading_level,
                                list_marker="•"),) + lines[1:]
        parsed.extend(lines)
    return tuple(parsed)


def _prose_paragraphs(slide: SlideContent) -> tuple[ParsedLine, ...]:
    """画在图形**上方**的散文行 —— 内容取 `SlideContent.prose_fields()`。"""
    return _fields_to_paragraphs(slide.prose_fields(), slide.bullets)


def _caption_paragraphs(slide: SlideContent) -> tuple[ParsedLine, ...]:
    """画在图形**下方**的说明行 —— 内容取 `SlideContent.caption_fields()`。"""
    return _fields_to_paragraphs(slide.caption_fields())


def _chart_owned_fields(slide: SlideContent) -> dict[str, int]:
    """**chart 对象自身已经渲染**的字段及其**渲染次数**（字段 → 份数）。

    图题落在 `ppt/charts/chartN.xml` 的 `<c:title>`，系列名与数值落在
    `c:strCache`/`c:numCache`（见 `_xml_chart_fields`）；两条回读路径都会从图形
    part 里把它们取出来喂门禁。若再画一份文本框，门禁输入就会出现两份，
    而内容模型（`body_fields()`）只声明了一份 ——
    "模型声明一次 ↔ 门禁看到一次"是内容模型与门禁之间的核心对称性。

    **为什么记次数而不是用集合**：字段是字符串，模型完全可能给出**两条字面相同**
    的文本（例如要点恰好与图题同名）。集合会把它们当同一条，剔除时一删全删，
    那条正当的要点就被静默吃掉了 —— 而它并没有被 chart 对象渲染过第二次。
    故按"chart 对象渲染了几份就只剔几份"来记。

    **只在确实画了 chart 对象的分支调用**（图表页：表格为空）。
    表格不参与：表头/数据行是网格、表注是说明文字，二者都由文本框或
    `<a:tbl>` 各画一份，不因为同页有 chart 就被挪进图形里。
    """
    chart = slide.chart
    if chart is None:
        return {}
    owned: dict[str, int] = {}
    # ⚠️ 这里登记的是 `chart.title`【原文】（= `SlideContent.prose_fields()` 登记的那个串），
    # **不是** `_add_chart` 实际写进 `<c:title>` 的串。
    # 剔重是按 `prose_fields()` 的字段整条匹配的，而 `prose_fields()` 收的是原文；
    # 若此处改登记追加留痕后的串，就会**匹配不上** → 原文图题留在引导文本框里，
    # 同时 chart 对象里又画一份带留痕的 → 一页两遍，门禁比内容模型多读到内容。
    # ⇒ 两处登记表的**键**必须一致（R-50），故这里保持原文。
    if chart.title.strip():
        owned[chart.title] = owned.get(chart.title, 0) + 1
    if slide.table is None:
        # 无表格时 `caption_fields()` 恰好只含 chart 系列说明（每个系列一条），
        # 正是 chart 对象承载的那部分；有表格时它还包括表注（表注由文本框画，
        # 不在此列）。每个系列在 chart 对象里渲染一次。
        for field in slide.caption_fields():
            owned[field] = owned.get(field, 0) + 1
    return owned


def _prose_for_chart_page(slide: SlideContent) -> tuple[ParsedLine, ...]:
    """**图表页的引导正文**：`prose_fields()` 减去 chart 对象已渲染的字段。

    图题由 `_add_chart` 写进 chart 对象的 `<c:title>`（`has_title=True`），
    而 `prose_fields()` 把图题算作散文 —— 直接在图表页用 `prose_fields()` 会让
    同一句图题既出现在引导文本框、又出现在 chart 对象里，一页两遍，
    门禁就会比内容模型多读到一份。故此处按**字段整条**剔除（不按行剔，避免
    误伤恰好同文的正文行），且**只剔 chart 对象真正渲染的份数**：
    若模型还有一条字面相同的要点，那条要留下（它没有被画第二遍）。
    """
    remaining = dict(_chart_owned_fields(slide))
    keep: list[str] = []
    for field in slide.prose_fields():
        if remaining.get(field, 0) > 0:
            remaining[field] -= 1  # 这一份由 chart 对象渲染，不再画文本框
            continue
        keep.append(field)
    keep_set = set(keep)
    return _fields_to_paragraphs(
        tuple(keep), tuple(b for b in slide.bullets if b in keep_set)
    )


def _body_paragraphs(slide: SlideContent) -> tuple[ParsedLine, ...]:
    """一个页面的全部正文 → 富文本行（散文 + 说明）。

    用于**没有图形对象**的页；有表格/图表的页由 `_render_slide` 分别摆放到
    引导区与说明区，避免这块内容被"图形分支"整体跳过。

    注意本函数**不含 `grid_fields()`**（表格网格）—— 网格只由真表格对象承载，
    这里若把网格拼成文本，就退化成了 FR-016 明令禁止的"用纯文本伪装表格"。
    """
    return _prose_paragraphs(slide) + _caption_paragraphs(slide)


def _split_figure_regions(
    body_box: tuple[float, float, float, float],
    has_prose: bool,
    has_caption: bool,
) -> tuple[tuple[float, float, float, float] | None,
           tuple[float, float, float, float],
           tuple[float, float, float, float] | None]:
    """把正文区切成「引导正文 / 图形 / 说明」三段。

    **三段之和严格等于正文区高度**，因此不可能溢出页面，也不可能互相重叠 ——
    这是把"不越界不重叠"（FR-015）从"事后检查"变成"构造上成立"。
    """
    left, top, width, height = body_box
    lead_h = LEAD_IN_HEIGHT_IN if has_prose else 0.0
    caption_h = CAPTION_HEIGHT_IN if has_caption else 0.0
    figure_h = max(height - lead_h - caption_h, 0.6)

    lead = (left, top, width, lead_h) if has_prose else None
    figure = (left, top + lead_h, width, figure_h)
    caption = (
        (left, top + lead_h + figure_h, width, caption_h) if has_caption else None
    )
    return lead, figure, caption


def _assert_renderable(slide: SlideContent) -> None:
    """拒绝**写入器无法忠实呈现**的组合（fail-closed，宪法 6.5）。

    ⚠️ **改契约的人必须先读这里：本函数与契约是刻意的两份表达，必须同步修改。**

    同一组规则在**三层**各有一份，各挡不同来路 —— 这是有意的纵深防御，
    不是疏忽的重复（Lead 裁决 2026-10-11：不做提取，理由见下）：

    | 层 | 位置 | 挡的是什么 |
    |---|---|---|
    | 契约（磁盘） | `contracts/model-output.schema.json` → `SlideBlock.allOf` | 其它语言/工具读的**唯一真相** |
    | 契约（解析） | `model/schema.py::SlideBlock._reject_unrenderable_combinations` | 走模型层的输入 |
    | **写入器** | **本函数**（由 `_render_slide` 调用） | **绕过模型层直接构造的内容** |

    **为什么不能只靠契约层**：`SlideContent` 可以被**直接构造**
    （`from_mapping`、dataclass 构造、别的调用方），不经过模型层校验。
    实测确认过这条旁路存在：
    `SlideContent.from_mapping({"slide_kind": "cover", "title": "T", "table": {...}})` **接受**。

    若没有本层，被契约拒绝的组合只要绕过模型层就会**重新变成静默丢弃** ——
    产物看起来正常、实际少了整张表格/图表。宁可显式报错，也不要静默少内容。

    **为什么不做成共享谓词**（Lead 裁决）：两层要挡的东西不同 ——
    契约层挡"模型输出的形状"，本层挡"调用方直接塞进来的内容"；
    强行合并会造出一个谁都不完全拥有的中间层，收益小于风险。
    漂移改由**测试**兜住：三层各有测试，任一层被删都会立刻变红。

    **同步义务**：改契约里那两条约束时，**必须同时改本函数**（反之亦然）。
    漏改会被以下测试抓住，不要绕过它们：
    - `test_schema_file_itself_rejects_unrenderable_combinations`（直查磁盘契约，3 例）
    - `test_contract_rejects_table_and_chart_on_one_page`
    - `test_contract_rejects_figures_on_pagetypes_without_body`（3 页型）
    - `test_writer_refuses_unrenderable_combinations_instead_of_dropping`（走 `render_deck`）

    两条约束与契约逐条对应：
    1. `table` 与 `chart` 不得同页 —— 图形区只放得下一个（`if table … elif chart …`）。
    2. `cover`/`section`/`closing` 不得带 `table`/`chart` —— 这些版式没有 `body` 区域。
    """
    if slide.table is not None and slide.chart is not None:
        raise PptxWriteError(
            f"第 {slide.slide_kind} 页同时包含 table 与 chart：图形区只放得下一个，"
            "另一个会被静默丢弃。请拆成两页（契约层同样禁止该组合）。"
        )
    if slide.slide_kind in ("cover", "section", "closing") and (
        slide.table is not None or slide.chart is not None
    ):
        raise PptxWriteError(
            f"{slide.slide_kind} 页型没有正文区，不得包含 table 或 chart"
            "（会被静默丢弃）。请改用 content/table/chart 页型"
            "（契约层同样禁止该组合）。"
        )


def _render_slide(slide: SlideContent, presentation: Any,
                  svg_dir: Path | None) -> list[Path]:
    """渲染一页，返回本页额外落盘的 SVG 文件（图表旁路产物）。"""
    _assert_renderable(slide)
    layout = decide_layout(slide)
    page = presentation.slides.add_slide(presentation.slide_layouts[6])
    # 在 cSld 上留版式名：产物自证"版式由代码裁定"，也便于回读核对。
    page._element.cSld.set(
        "name", f"{slide.slide_kind}{CSLD_NAME_SEP}{layout.name}"
    )

    written_svg: list[Path] = []

    if layout.name in ("cover", "section", "closing"):
        main_box = layout.box(REGION_MAIN_TITLE)
        main_pt = _title_font_pt(
            slide.title, layout.font_pt[REGION_MAIN_TITLE], main_box[2], main_box[3]
        )
        _write_lines(
            _new_textbox(page, main_box, TITLE_SHAPE_NAME).text_frame,
            _title_lines(slide.title, main_pt, main_box[2]),
            main_pt,
            align="center",
        )
        # 这些页型的内容（要点/段落）进 subtitle ——不丢内容，但版式不变。
        body = _body_paragraphs(slide)
        if body:
            sub_box = layout.box(REGION_SUBTITLE)
            size, lines = _fit_text(
                body, sub_box[2], sub_box[3], layout.font_pt[REGION_SUBTITLE]
            )
            _write_lines(
                _new_textbox(page, sub_box).text_frame, lines, size, align="center"
            )
        return written_svg

    title_box = layout.box(REGION_TITLE)
    title_pt = _title_font_pt(
        slide.title, layout.font_pt[REGION_TITLE], title_box[2], title_box[3]
    )
    _write_lines(
        _new_textbox(page, title_box, TITLE_SHAPE_NAME).text_frame,
        _title_lines(slide.title, title_pt, title_box[2]),
        title_pt,
        align="left",
    )

    body_box = layout.box(REGION_BODY)

    if slide.table is not None:
        prose = _prose_paragraphs(slide)
        caption = _caption_paragraphs(slide)
        lead_box, figure_box, caption_box = _split_figure_regions(
            body_box, has_prose=bool(prose), has_caption=bool(caption)
        )
        if lead_box is not None:
            size, lines = _fit_text(prose, lead_box[2], lead_box[3],
                                    layout.font_pt[REGION_BODY])
            _write_lines(_new_textbox(page, lead_box).text_frame, lines, size)
        _add_table(page, slide, figure_box)
        if caption_box is not None:
            _write_lines(
                _new_textbox(page, caption_box).text_frame,
                _layout_at(caption, caption_box[2], 11.0),
                11.0,
            )
    elif slide.chart is not None:
        # 图题/系列说明由 `_add_chart` 写进 chart 对象本体，故引导区先剔除它们，
        # 否则同一字段会被渲染两遍、门禁读到两份（内容模型只声明了一份）。
        prose = _prose_for_chart_page(slide)
        lead_box, figure_box, _ = _split_figure_regions(
            body_box, has_prose=bool(prose), has_caption=False
        )
        if lead_box is not None:
            size, lines = _fit_text(prose, lead_box[2], lead_box[3],
                                    layout.font_pt[REGION_BODY])
            _write_lines(_new_textbox(page, lead_box).text_frame, lines, size)
        _add_chart(page, slide.chart, figure_box)
        if svg_dir is not None:
            svg_dir.mkdir(parents=True, exist_ok=True)
            # 用页序号命名（页面刚 add 进来，因此当前页数即本页序号）。
            svg_path = svg_dir / f"chart-slide{len(presentation.slides._sldIdLst):03d}.svg"
            svg_path.write_text(render_svg(slide.chart), encoding="utf-8")
            written_svg.append(svg_path)
    else:
        body = _body_paragraphs(slide)
        size, lines = _fit_text(
            body, body_box[2], body_box[3], layout.font_pt[REGION_BODY]
        )
        # 正文区域**总是**写出（即使为空）—— 版式由页型决定，不由内容凑巧决定；
        # 空页会被 `gates/content_amount` 如实判失败，而不是被悄悄跳过。
        _write_lines(_new_textbox(page, body_box).text_frame, lines, size)

    return written_svg


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------


#: 槽位标记的**粗筛**正则 —— 只用来回答"这段文本里**可能**有槽位吗"。
#:
#: ★R-185：**实现已移到 `artifacts/slots.py`**（docx/xlsx 现在也要替换槽位，
#: 同一判据不许有三份）。此处保留旧名做**别名**，指向**同一个 pattern 对象** ——
#: `tests/test_slot_residue_guard.py` 的 `is` 身份断言因此仍然成立。
_SLOT_MAYBE_RE = _slots.SLOT_MAYBE_RE


def _slot_scan_texts(deck: DeckContent) -> list[str]:
    """`deck` 里**所有会被渲染成文本**的字段（顺序稳定，供预扫描用）。

    覆盖 `SlideContent` 的全部文本出口 —— 标题、要点、段落、表格（表头/数据行/表注）、
    图表（图题/系列名/类目）。**`speaker_notes` 也算**：它会被写进 notesSlide
    并**能被回读**（见模块 docstring 的讲者备注一节），若漏掉它，
    一份"槽位只在备注里"的 deck 就会静默保留 `{num:n1}` 原文（FR-024 违例）。
    """
    texts: list[str] = []
    for slide in deck.slides:
        texts.append(slide.title)
        texts.extend(slide.bullets)
        texts.append(slide.paragraph)
        texts.append(slide.speaker_notes)
        table = slide.table
        if table is not None:
            texts.extend(table.header)
            for row in table.rows:
                texts.extend(row)
            texts.append(table.caption)
        chart = slide.chart
        if chart is not None:
            texts.append(chart.title)
            texts.extend(chart.categories)
            for series in chart.series:
                texts.append(series.name)
    return texts


def deck_has_slots(deck: DeckContent) -> bool:
    """deck 里**是否可能出现**槽位（粗筛，不校验文法）。

    ★存在的唯一理由是**向后兼容（R-55）**：无槽位时 `render_deck` 走与改动前
    **完全相同**的代码路径 —— 连 `orchestration.numbers` 都不 import，
    因此"旧格式文本行为零变化"不依赖新代码的**正确性**，只依赖它**没被执行**。
    这比"执行了新代码但恰好结果相同"是**强得多**的保证。
    """
    return any(
        _slots.has_slot_marker(text)
        for text in _slot_scan_texts(deck)
        if text
    )


def substitute_deck_slots(deck: DeckContent, number_table: Mapping[str, Any]) -> DeckContent:
    """把 `deck` 里所有槽位标记替换成**宿主裁定**的文本（§14.4）。

    ## 为什么在**渲染前**整体替换，而不是"边渲染边替换"

    任务书要求「换行守卫（T118-A）必须在替换**之后**生效」。本函数把替换结果
    做成**一个新的 `DeckContent`**，之后 `_render_slide` → `_body_paragraphs`
    → `_fit_text` → `_wrap_runs` → `_prefer_break` 看到的**已经是替换后的文本**，
    因此 `_break_splits_number()` 天然作用于 `53.90` 这样的**结果数字**。
    若改成"在 `_wrap_runs` 里替换"，守卫与替换的**先后顺序**就成了
    实现细节（谁先谁后都可能），而任务书的验收①专门要钉死这个顺序 ——
    把它做成**数据流上的先后**，顺序就不再依赖调用点的排列。

    ## 写入器**不做算术**（R-50）

    求值与格式化**全部**委托 `orchestration.numbers.render_slots_in_text`
    （它内部调 `eval_calc`）。本模块只负责"找到文本、换掉、放回去"，
    **不含任何 `sum`/`avg`/量化**逻辑 —— 一旦这里自己算，
    宿主与门禁就会有两个算术实现，而那正是 R-123 要防的分叉。

    ## 判不了 ⇒ 抛错，**不**静默降级（任务书第 2 条 / 宪法 6.3 / FR-024）

    ⚠️ 这里与 `render_slots_in_text` 的**默认语义刻意相反**：
    它判不了时**保留槽位原文**（那个语义服务于"落盘供门禁判 fail"的场合，
    见其 docstring）。而**写入器**若照抄，产物里就会留着 `{calc:pct(n1,n2)}`
    —— 一个**用户可见的、伪装成正常文本的失败**，且它**不会**让 `render_deck`
    报错 ⇒ 违反任务书第 2 条。
    ⇒ 故本函数**替换后复查**：任何**未被替换掉**的合法槽位 = 判不了 ⇒ `PptxWriteError`。
    这样"算不出来"必然显式失败，而不是写进产物。
    """
    import importlib

    try:
        numbers_module = importlib.import_module("bonsai_office.orchestration.numbers")
    except ImportError as error:  # pragma: no cover - 正常安装下不会发生
        # ★响亮失败，**不吞**（§14.8：与 dispatch 对未交付生成器同款）。
        # 静默跳过替换会让槽位原文进产物 —— 那是 FR-024 明令禁止的静默降级。
        raise PptxWriteError(
            f"槽位替换需要 orchestration.numbers，但它不可导入：{error}。"
            "按 FR-024 显式报错（不静默跳过替换）"
        ) from error

    render_slots_in_text = numbers_module.render_slots_in_text

    def _sub(text: str) -> str:
        """★R-185：替换逻辑**统一委托** `artifacts.slots`（三个写入器同一实现）。

        `leftover_probe` / `coarse_re` 仍取本模块的模块级名字 ——
        `tests/test_pptx_slot.py` 的两条负对照靠 monkeypatch 这两个名字生效。
        """
        # ★写坏的槽位（`>=n1`）不命中 `_SLOT_MAYBE_RE`，若在这里就跳过，
        #   畸形标记会直接落进产物（实测 job 20261114-011922：整张表格全是 `>=n1`）。
        #   故此处放行到 `substitute_text` —— 它负责**先修**（`>=n1` → `{num:n1}`）再求值。
        if not text or not (
            _slots.has_slot_marker(text)
        ):
            return text  # 粗筛未命中 ⇒ 原样返回（逐字节相同）
        try:
            return _slots.substitute_text(
                text, number_table,
                leftover_probe=_find_leftover_slot, coarse_re=_SLOT_MAYBE_RE)
        except _slots.SlotSubstitutionError as error:
            # 错误类型**不混**：pptx 路径仍然抛 PptxWriteError（R-55）
            raise PptxWriteError(str(error)) from error

    def _cell(value: str) -> str:
        # 表格数值格：去掉 `>=` / `≥` 这类比较运算符残渣（B5-2）。
        return _slots.strip_value_prefix(_sub(value))

    def _sub_tuple(values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(_sub(v) for v in values)

    slides: list[SlideContent] = []
    for slide in deck.slides:
        table = slide.table
        if table is not None:
            table = replace(
                table,
                header=_sub_tuple(table.header),
                rows=tuple(tuple(_cell(cell) for cell in row) for row in table.rows),
                caption=_sub(table.caption),
            )
        chart = slide.chart
        if chart is not None:
            chart = replace(
                chart,
                title=_sub(chart.title),
                categories=_sub_tuple(chart.categories),
                series=tuple(
                    replace(series, name=_sub(series.name)) for series in chart.series
                ),
            )
        slides.append(
            replace(
                slide,
                title=_sub(slide.title),
                bullets=_sub_tuple(slide.bullets),
                paragraph=_sub(slide.paragraph),
                speaker_notes=_sub(slide.speaker_notes),
                table=table,
                chart=chart,
            )
        )
    return replace(deck, slides=tuple(slides))


def _find_leftover_slot(rendered: str, slot_re: Any) -> str | None:
    """★R-185：委托 `artifacts.slots.find_leftover_slot`（唯一实现）。

    保留本模块的名字，是因为 `tests/test_pptx_slot.py` 用 monkeypatch
    替换它来构造"关闭残留复查"的负对照 —— 名字换掉会让那条测试失去意义。
    """
    return _slots.find_leftover_slot(rendered, slot_re)
    match = slot_re.search(rendered)
    return match.group(0) if match is not None else None


@dataclass(frozen=True)
class PptxRenderResult:
    """一次渲染的事实记录。"""

    pptx_path: Path
    size_bytes: int
    layouts: tuple[str, ...]
    svg_files: tuple[Path, ...]
    #: 写入过程中未能落盘的内容（**如实记录，不吞掉**）。
    #: 正常情况下为空；讲者备注写入失败时会在这里出现一条说明。
    notes_issues: tuple[str, ...] = ()

    @property
    def slide_count(self) -> int:
        return len(self.layouts)


def render_deck(deck: DeckContent, pptx_path: str | Path,
                svg_dir: str | Path | None = None,
                number_table: Mapping[str, Any] | None = None) -> PptxRenderResult:
    """把一个 `DeckContent` 渲染成 pptx（外加可选的 SVG 旁路产物）。

    - `pptx_path` 的父目录会被创建。
    - `svg_dir` 非空时，图表页会**额外**落一份矢量 SVG（`chart.py` 的完整产物）。
      SVG **不嵌入 pptx**（理由见模块 docstring），因此不影响 pptx 回读。
    - `number_table`（§14.2/§14.4）：宿主数字表。给出时，渲染前先把文本里的
      槽位标记替换成宿主裁定的值；**替换在排版之前**，故 T118-A 换行守卫
      同样保护替换进来的数字。

    ⚠️ `number_table` **默认 `None` ⇒ 完全不碰槽位替换**（连
    `orchestration.numbers` 都不 import）—— 这就是"无槽位的旧格式文本行为零变化"
    的机制（R-55）。**不要**把默认值改成 `{}`：那会让旧调用路径也走进替换分支。
    """
    if not deck.slides:
        raise PptxWriteError("演示文稿至少需要 1 页（content.DeckContent 应已挡住）")


    # ★§14.4：槽位替换 —— 必须在 `_render_slide` **之前**完成，
    # 这样 `_fit_text`/`_wrap_runs`/`_prefer_break` 看到的已是替换后的文本，
    # T118-A 换行守卫因此作用于 `53.90` 这类**结果数字**（任务书验收①）。
    if number_table is not None and deck_has_slots(deck):
        deck = substitute_deck_slots(deck, number_table)

    pptx_path = Path(pptx_path)
    pptx_path.parent.mkdir(parents=True, exist_ok=True)
    svg_path_dir = Path(svg_dir) if svg_dir is not None else None

    presentation = Presentation()
    presentation.slide_width = Inches(SLIDE_WIDTH_IN)
    presentation.slide_height = Inches(SLIDE_HEIGHT_IN)

    layouts: list[str] = []
    svg_files: list[Path] = []
    notes_issues: list[str] = []

    for index, slide in enumerate(deck.slides, start=1):
        svg_files.extend(_render_slide(slide, presentation, svg_path_dir))
        layouts.append(decide_layout(slide).name)

        if slide.speaker_notes.strip():
            # 备注写在 notesSlide part 里。失败必须显式记录，不静默丢弃（宪法 6.3）。
            try:
                frame = presentation.slides[index - 1].notes_slide.notes_text_frame
                frame.text = slide.speaker_notes
                for para in frame.paragraphs:
                    for run in para.runs:
                        _set_font(run.font, 12.0)
            except Exception as exc:  # noqa: BLE001 - 任何写入失败都要被记录并上报
                notes_issues.append(
                    f"第{index}页的讲者备注（{len(slide.speaker_notes)} 字）写入失败："
                    f"{type(exc).__name__}: {exc}"
                )

    presentation.save(str(pptx_path))

    return PptxRenderResult(
        pptx_path=pptx_path,
        size_bytes=pptx_path.stat().st_size,
        layouts=tuple(layouts),
        svg_files=tuple(svg_files),
        notes_issues=tuple(notes_issues),
    )


def write_pptx(deck: DeckContent, pptx_path: str | Path,
               number_table: Mapping[str, Any] | None = None) -> Path:
    """便捷入口：只写 pptx，返回路径。

    `number_table` 透传给 `render_deck`（§14.4 槽位替换）。
    ★它是**可选形参**且默认 `None`：`dispatch.generator_wiring_problems()` 会把
    "必填形参无人供给"报成接线缺陷，故不能设成必填 —— 而 `dispatch` 侧确实
    会注入它（`GENERATOR_SUPPLIED_KEYS` 已含 `number_table`）。
    """
    return render_deck(deck, pptx_path, number_table=number_table).pptx_path
