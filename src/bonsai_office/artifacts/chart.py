"""SVG 图表生成（T042 / FR-016「真图形」）。

## 为什么是「SVG + 原生 chart 双轨」而不是「截图」

FR-016 要求图表是**真图形**，旧项目的做法（把图表画成图片 / 用一段文字描述）
被审计定为缺陷。本模块负责其中的 **SVG 分支**：

| 分支 | 实现 | 产物形态 | 回读方式 |
|---|---|---|---|
| **SVG**（本模块） | 自己拼 SVG 字符串 | 矢量，真实文本节点 | 读回 SVG 源 → 数值/标签 |
| **原生 chart**（`pptx_writer`） | python-pptx `add_chart` | OOXML `c:chart` | `shape.has_chart` → 数值 |

**为什么不走"SVG 转 PNG 再插入"**：本机实测（2026-10-11）——

- `cairosvg` / `svglib` / `matplotlib` / `reportlab` **均未安装**；
- `python-pptx 1.0.2` 的 `add_picture()` **不认 SVG**，实测抛
  `UnidentifiedImageError`（它只走 Pillow 的栅格解析路径）。

要栅格化就得新增依赖或引入外部渲染器，而 T042 明确要求**零新依赖**。
因此本模块的产物**直接以矢量 SVG 落盘**，由调用方决定如何嵌入 —— 这是
"图纸交给上层"，不是"糊一张图蒙混过关"。具体取舍见 `pptx_writer` 的模块文档。

## 图形质量硬要求（都是旧项目的实测缺陷）

1. **中文标签必须能显示**：SVG 里显式写 `font-family` 字体栈（含 CJK 字体），
   否则阅读器回退到默认字体时中文变方框。所有文本节点都是 `<text>`，不是路径。
2. **画布零溢出**：几何在生成时就裁定（`ChartGeometry` 记录所有文本与绘图区的
   外接矩形），调用方可据此缩放 —— 避免旧项目"文字溢出页面/重叠"。
3. **数据点不足显式报错**：`MIN_CHART_DATA_POINTS`（来自 `config`，唯一真相源）
   不足时抛 `ChartRenderError`，**绝不静默画一张残缺图**。
4. **不修补数据**：数值/标签原样画上去，方括号占位符（`[公司名称]`）也画 ——
   那是模型缺陷，由门禁拦截（宪法「不得静默修补」）。
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from html import escape, unescape
from pathlib import Path
from typing import Any, Iterable, Sequence
from xml.sax.saxutils import escape as _xml_escape

from bonsai_office.artifacts.chart_categories import GAP_NOTE, GAP_NOTE_SHORT
from bonsai_office.artifacts.content import ChartContent
from bonsai_office.config import MIN_CHART_DATA_POINTS

__all__ = [
    "ChartRenderError",
    "ChartGeometry",
    "PALETTE",
    "FONT_STACK",
    "DEFAULT_WIDTH",
    "DEFAULT_HEIGHT",
    "DEFAULT_DPI",
    "GAP_NOTE_CLASS",
    "AXIS_TICK_CLASS",
    "DESC_TAG",
    "chart_desc_json",
    "render_svg",
    "require_min_points",
    "require_single_series_for_pie",
    "chart_content_gaps",
]


class ChartRenderError(ValueError):
    """图表无法如实渲染时抛出。

    继承 `ValueError` 是刻意的：调用方按"这个内容不可用"处理（该条目 rejected），
    而不是当成"内部 bug"吞掉。宪法 6.3/6.5：能力不足要**响亮失败**，不降级。
    """


#: CJK 字体栈。**顺序有意义**：先本机常见的中文无衬线，再兜底。
#: 每个阅读器都会按顺序找第一个可用的 —— 只要命中一个中文字体，标签就不会变方框。
FONT_STACK = (
    "Noto Sans CJK SC, Source Han Sans SC, WenQuanYi Zen Hei, "
    "Microsoft YaHei, SimHei, PingFang SC, Hiragino Sans GB, "
    "Arial Unicode MS, DejaVu Sans, sans-serif"
)

#: 系列配色。取自办公场景常见的深色系 —— 在白底投影上可辨，且灰度打印下明度有差。
PALETTE: tuple[str, ...] = (
    "#1F3B57",  # 深蓝
    "#C0504D",  # 砖红
    "#4F81BD",  # 中蓝
    "#9BBB59",  # 橄榄绿
    "#8064A2",  # 紫
    "#E36C0A",  # 橙
    "#2E7D5B",  # 墨绿
    "#7F7F7F",  # 灰
)

#: 默认画布（16:9，96 dpi → 10 × 5.625 英寸）。调用方按内容区缩放。
DEFAULT_WIDTH = 960
DEFAULT_HEIGHT = 540

#: SVG 用户单位与英寸的换算基准。python-pptx 的图片 DPI 也按 96 处理。
DEFAULT_DPI = 96.0

_AXIS = "#5A5A5A"
_GRID = "#D9D9D9"
_TEXT = "#222222"
_MUTED = "#666666"


@dataclass(frozen=True)
class ChartGeometry:
    """图表的几何事实 —— 供上层做"不溢出页面"的裁定。

    坐标为 SVG 用户单位（左上原点），`*_inches()` 换算成英寸（相对 SVG 左上角），
    若 SVG 被等比缩放，调用方按缩放比乘一下即可。
    """

    width: float
    height: float
    #: 全部文本节点的外接矩形。
    text_left: float
    text_top: float
    text_right: float
    text_bottom: float
    #: 绘图区（坐标轴/扇形所在的矩形）。
    plot_left: float
    plot_top: float
    plot_right: float
    plot_bottom: float
    #: 记录到的文本，便于测试与调试（`(基底, 文本)` 顺序与绘制顺序一致）。
    texts: tuple[str, ...] = ()

    def extents_inches(
        self, dpi: float = DEFAULT_DPI
    ) -> tuple[float, float, float, float]:
        """返回 `(left, top, width, height)`，单位为英寸。

        （与 `python-pptx` 同名方法语义一致，便于调用方直接比较形状几何。）
        """
        return (
            self.text_left / dpi,
            self.text_top / dpi,
            (self.text_right - self.text_left) / dpi,
            (self.text_bottom - self.text_top) / dpi,
        )

    def overflows(self, width: float, height: float, tolerance: float = 0.5) -> bool:
        """内容是否超出给定画布（默认 0.5 用户单位的容差，吸收浮点误差）。"""
        return (
            self.text_left < -tolerance
            or self.text_top < -tolerance
            or self.text_right > width + tolerance
            or self.text_bottom > height + tolerance
        )


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def require_min_points(chart: Any) -> int:
    """校验图表数据点是否够成图，返回实际点数。

    **这是本模块唯一的"拒绝"闸门**。旧项目实测拒因
    `可用于成图的数据点不足（1 个）` 说明：数据不够时若照样出图，
    产物就是一张骗人的图（轴刻度均分在 1 个点上毫无意义）。

    用**鸭子类型**读 `series`，因此在 `ChartContent` 之外的最小结构上也能拦住 ——
    防的是"上游放宽了构造校验，这里却没兜住"。
    """
    series = getattr(chart, "series", None)
    if not series:
        raise ChartRenderError("图表没有任何数据系列，无法成图（FR-016）")

    counts: list[int] = []
    for index, one in enumerate(series, start=1):
        values = getattr(one, "values", None)
        name = getattr(one, "name", f"#{index}")
        if values is None:
            raise ChartRenderError(f"图表系列「{name}」缺 values，结构不可识别")
        counts.append(len(values))

    if not counts:
        raise ChartRenderError("图表没有任何数据系列，无法成图（FR-016）")

    fewest = min(counts)
    if fewest < MIN_CHART_DATA_POINTS:
        raise ChartRenderError(
            f"可用于成图的数据点不足（最少的一组只有 {fewest} 个，"
            f"要求 ≥{MIN_CHART_DATA_POINTS} 个，config.MIN_CHART_DATA_POINTS / spec C-1）。"
            "拒绝生成残缺图表，请补齐数据或改由表格承载。"
        )

    categories = getattr(chart, "categories", ()) or ()
    if categories and len(categories) != counts[0] and len(categories) not in counts:
        raise ChartRenderError(
            f"类别数 {len(categories)} 与数据点数 {sorted(set(counts))} 不一致，"
            "会让轴标签与数据错位（旧项目实测缺陷：标签偏移一位）"
        )
    return fewest


def require_single_series_for_pie(chart: Any) -> None:
    """饼图只接受单系列，否则抛 `ChartRenderError`。

    **为什么这是硬错误而不是"取第一个系列"**：饼图表达的是一维占比；
    多系列时静默丢弃其余系列，读者会按错误的合计去理解份额，
    属于会误导决策的渲染（旧项目实测缺陷类型：标签与数据错位）。
    调用方应改用 `bar`/`line`，或拆成多页。

    公开导出是因为 `pptx_writer` 走**原生 chart** 分支、不经过 `render_svg`，
    但仍须用**同一条判据** —— 两条路径行为不一致就会出现"SVG 拒绝、pptx 照画"。
    """
    series = getattr(chart, "series", ()) or ()
    if getattr(chart, "chart_type", None) == "pie" and len(series) > 1:
        names = "、".join(str(getattr(s, "name", "?")) for s in series)
        raise ChartRenderError(
            f"饼图只有一维比例，却收到 {len(series)} 个系列（{names}）。"
            "静默丢弃其它系列会得出错误的占比结论，故拒绝渲染 —— "
            "请改用 bar/line，或拆成多页。"
        )


def render_svg(
    chart: ChartContent,
    width: float = DEFAULT_WIDTH,
    height: float = DEFAULT_HEIGHT,
) -> str:
    """把一个 `ChartContent` 渲染成 SVG 字符串。

    支持 `bar` / `line` / `pie`（契约 `ChartBlock.chart_type` 枚举）。

    抛 `ChartRenderError` 的情形：数据点不足、`pie` 带多个系列（无法如实呈现）、
    未知类型。**不含**的情形：内容里出现占位符 —— 那由门禁拦截，本模块只负责画。
    """
    require_min_points(chart)

    builders = {"bar": _render_bar, "line": _render_line, "pie": _render_pie}
    builder = builders.get(chart.chart_type)
    if builder is None:
        # content.ChartContent 已挡过一道，这里是第二道（防上游放宽）。
        raise ChartRenderError(
            f"未知图表类型 {chart.chart_type!r}，只支持 {sorted(builders)}"
        )

    canvas = _Canvas(width=float(width), height=float(height))
    builder(chart, canvas)
    # **最后画留痕**：它在画布左下角，与类目标签分离（A2 / R-60）。
    _annotate_gaps(chart, canvas)
    # 机器可读数据（task-33 / R-65）：数据值只存在于 `<rect>` 几何里，
    # 门禁从文本层看不见它们 ⇒ 必须显式写出契约。见 `chart_desc_json`。
    canvas.desc = chart_desc_json(chart)
    return canvas.to_svg()


# ---------------------------------------------------------------------------
# 绘制画布
# ---------------------------------------------------------------------------


@dataclass
class _Text:
    x: float
    y: float
    content: str
    size: float
    anchor: str = "middle"  # start / middle / end
    baseline: str = "middle"  # middle / bottom（SVG 的 dominant-baseline 语义）


class _Canvas:
    """SVG 拼装器。**所有文本都经由 `text()` 记录**，以便算外接矩形。"""

    def __init__(self, width: float, height: float) -> None:
        self.width = width
        self.height = height
        self._body: list[str] = []
        self._texts: list[_Text] = []
        #: 绘图区矩形登记（`(left, top, right, bottom)`），用于几何裁定。
        self._plots: list[tuple[float, float, float, float]] = []
        #: 机器可读的 `<desc>` 负载（task-33 / R-65）。空串 = 不产出该元素。
        self.desc: str = ""

    # -- 图元 --------------------------------------------------------------

    def rect(
        self, x: float, y: float, w: float, h: float, fill: str, opacity: float = 1.0
    ) -> None:
        if w <= 0 or h <= 0:
            return
        extra = "" if opacity >= 1.0 else f' fill-opacity="{opacity:g}"'
        self._body.append(
            f'<rect x="{_n(x)}" y="{_n(y)}" width="{_n(w)}" height="{_n(h)}"'
            f' fill="{fill}"{extra}/>'
        )

    def line(self, x1: float, y1: float, x2: float, y2: float, stroke: str,
             width: float = 1.0, dash: str | None = None) -> None:
        d = f' stroke-dasharray="{dash}"' if dash else ""
        self._body.append(
            f'<line x1="{_n(x1)}" y1="{_n(y1)}" x2="{_n(x2)}" y2="{_n(y2)}"'
            f' stroke="{stroke}" stroke-width="{_n(width)}"{d}/>'
        )

    def polyline(self, points: Sequence[tuple[float, float]], stroke: str,
                 width: float = 2.5) -> None:
        if len(points) < 2:
            return
        pts = " ".join(f"{_n(x)},{_n(y)}" for x, y in points)
        self._body.append(
            f'<polyline points="{pts}" fill="none" stroke="{stroke}"'
            f' stroke-width="{_n(width)}" stroke-linejoin="round"/>'
        )

    def circle(self, cx: float, cy: float, r: float, fill: str,
               stroke: str | None = None, width: float = 1.5) -> None:
        s = f' stroke="{stroke}" stroke-width="{_n(width)}"' if stroke else ""
        self._body.append(
            f'<circle cx="{_n(cx)}" cy="{_n(cy)}" r="{_n(r)}" fill="{fill}"{s}/>'
        )

    def path(self, d: str, fill: str, stroke: str | None = None,
             width: float = 1.5) -> None:
        s = f' stroke="{stroke}" stroke-width="{_n(width)}"' if stroke else ""
        self._body.append(f'<path d="{d}" fill="{fill}"{s}/>')

    def text(self, x: float, y: float, content: str, size: float,
             anchor: str = "middle", baseline: str = "middle",
             fill: str = _TEXT, bold: bool = False,
             css_class: str | None = None) -> None:
        """画一段文本。`content` 为空则**不产出任何节点**。

        `css_class` 用于给特定文本打**机器可读的抓手**（标准 SVG `class` 属性，
        不参与渲染）。用途见 `_annotate_gaps`。
        """
        if not content:
            return
        self._texts.append(
            _Text(x=x, y=y, content=content, size=size, anchor=anchor, baseline=baseline)
        )
        weight = ' font-weight="bold"' if bold else ""
        klass = f' class="{css_class}"' if css_class else ""
        # dominant-baseline 用 hanging/middle/auto：阅读器兼容性比 `central` 好。
        dom = {"middle": "middle", "bottom": "auto", "top": "hanging"}[baseline]
        self._body.append(
            f'<text x="{_n(x)}" y="{_n(y)}" font-size="{_n(size)}"'
            f' text-anchor="{anchor}" dominant-baseline="{dom}" fill="{fill}"{weight}'
            f'{klass}>{escape(content)}</text>'
        )

    # -- 输出 --------------------------------------------------------------

    def to_svg(self) -> str:
        geo = self.geometry()
        # 机器可读数据（task-33 / R-65）：`<desc>` 是**标准 SVG 描述元素**，
        # 不参与渲染（实测 LibreOffice 渲染输出不变）。放在最前 —— 阅读器按文档顺序解析，
        # 描述先于图形是惯例。
        # ⚠️ 必须转义：类目名可能含 `<`/`&`，裸 `<` 会截断消费者的
        # `<desc>[^<]*</desc>` 取出命令（已实测该边界）。
        # ⚠️ 用 **XML** 转义（`&`/`<`/`>`），**不用 `html.escape`** ——
        # 后者会把 JSON 的每个 `"` 变成 `&quot;`，使 `desc` 体积翻倍且人不可读
        # （JSON 的引号在 XML 文本内容里**无需转义**）。
        desc = f"<desc>{_xml_escape(self.desc)}</desc>" if self.desc else ""
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{_n(self.width)}"'
            f' height="{_n(self.height)}" viewBox="0 0 {_n(self.width)} {_n(self.height)}"'
            f' role="img" font-family="{FONT_STACK}">'
            + desc
            + f'<rect x="0" y="0" width="{_n(self.width)}" height="{_n(self.height)}"'
            ' fill="#FFFFFF"/>'
            + "".join(self._body)
            + "</svg>"
        )

    def geometry(self) -> ChartGeometry:
        if self._texts:
            left = min(_text_left(t) for t in self._texts)
            top = min(t.y - _text_height(t.content, t.size) * _top_ratio(t.baseline)
                      for t in self._texts)
            right = max(_text_left(t) + _text_width(t.content, t.size) for t in self._texts)
            bottom = max(
                t.y + _text_height(t.content, t.size) * _bottom_ratio(t.baseline)
                for t in self._texts
            )
        else:
            left = top = right = bottom = 0.0

        if self._plots:
            left = min(left, min(p[0] for p in self._plots))
            top = min(top, min(p[1] for p in self._plots))
            right = max(right, max(p[2] for p in self._plots))
            bottom = max(bottom, max(p[3] for p in self._plots))

        return ChartGeometry(
            width=self.width,
            height=self.height,
            text_left=left,
            text_top=top,
            text_right=right,
            text_bottom=bottom,
            plot_left=min((p[0] for p in self._plots), default=0.0),
            plot_top=min((p[1] for p in self._plots), default=0.0),
            plot_right=max((p[2] for p in self._plots), default=self.width),
            plot_bottom=max((p[3] for p in self._plots), default=self.height),
            texts=tuple(t.content for t in self._texts),
        )

    def plot(self, left: float, top: float, right: float, bottom: float) -> None:
        self._plots.append((left, top, right, bottom))


# ---------------------------------------------------------------------------
# 文本度量（近似即可 —— 目的是"不溢出"，不是排版精度）
# ---------------------------------------------------------------------------

#: 中日韩字符宽度 ≈ 1 em；拉丁/数字 ≈ 0.55 em。
_CJK_RANGES = (
    (0x2E80, 0x9FFF),    # CJK 部首、假名、统一表意文字
    (0xAC00, 0xD7AF),    # 谚文
    (0xF900, 0xFAFF),    # 兼容表意文字
    (0xFF00, 0xFF60),    # 全角形式
    (0x3000, 0x303F),    # CJK 标点
)


def _is_wide(ch: str) -> bool:
    code = ord(ch)
    return any(low <= code <= high for low, high in _CJK_RANGES)


#: 拉丁字符（含数字）的**字宽系数**。
#:
#: ⚠️ 原来是 **0.55**，实测**低估**：`render_readback` 抓到
#: `「1460000000000」框 (-5.2,33.7)-(75.4,45.0) 超出页面 720.0×405.0` ——
#: 13 位数字在 13px 字号下实际占约 **107.5** 用户单位（≈0.64 em），0.55 只估出 92.95，
#: 差 14.5 ⇒ 刻度标签左侧顶出画布。取 0.62 覆盖常见无衬线字体（实测 ≈0.60–0.64）。
LATIN_WIDTH_RATIO = 0.62


def _text_width(text: str, size: float) -> float:
    return sum(size if _is_wide(ch) else size * LATIN_WIDTH_RATIO for ch in text)


def _text_height(text: str, size: float) -> float:
    return size * 1.25


def _top_ratio(baseline: str) -> float:
    return {"middle": 0.5, "bottom": 1.0, "top": 0.0}[baseline]


def _bottom_ratio(baseline: str) -> float:
    return {"middle": 0.5, "bottom": 0.15, "top": 1.0}[baseline]


def _text_left(t: "_Text") -> float:
    w = _text_width(t.content, t.size)
    if t.anchor == "middle":
        return t.x - w / 2
    if t.anchor == "end":
        return t.x - w
    return t.x


def _n(value: float) -> str:
    """数值格式化：去掉多余小数位，避免 SVG 里出现 `12.000000000000002`。"""
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.2f}".rstrip("0").rstrip(".")


#: 机器可读数据的 SVG 载体标签。选 `<desc>` 的理由（task-33 设计报告 §1）：
#: **穷举三维后只剩它** —— 标准 SVG（专为描述设计）+ 不影响视觉 + 一条命令可取。
#: `data-*` 非标准（HTML5 属性）、`<metadata>` 语义错位且易被工具剥离。
DESC_TAG = "desc"

#: 轴刻度标签的语义 `class`（task-33）。
#:
#: **为什么必需**：门禁原先按 `text-anchor="end"` 排除轴刻度 —— 那是**渲染器的实现约定**，
#: 不是语义契约。挂上本 class 后，排除变成**可验证的契约**：
#: 挂 class → 判据排除它；**不挂 class → 必须 fail**（证明排除是精确的，不是砍掉整个文本层）。
#:
#: ⚠️ **刻意保留 `text-anchor="end"`** —— 让旧判据继续工作，
#: 消费者（gate-smith）可以**逐步迁移**，不出现"我改了、他还没改"的窗口期。
AXIS_TICK_CLASS = "chart-axis-tick"


def chart_desc_json(chart: Any) -> str:
    """把图表内容序列化成**单行 JSON**（机器可读，供门禁确定性取出）。

    ## 为什么需要它（R-65 的根解）

    条形图的**数据值编码在 `<rect>` 的 `y`/`height` 几何里，不在任何 `<text>` 里**：
    ```
    实测（Lead 的真实产物 /data/tmp-lead/v29b/output/chart-01.svg）:
      文本层数字 = 0 | 320 | 640 | 960 | 1280   ← ★全是轴刻度
      材料真值 1150 在文本层【完全不存在】
    ⇒ 排除轴刻度后，内容层一个数字都不剩
    ⇒ provenance 门禁"没有数字可溯源"→ 报 pass ★空真 pass（错的也 pass）
    ```
    **几何反推能 work，但依赖"柱顶 = 数据值"这个当前实现约定** ——
    渲染器一改版式（阴影/圆角/堆叠/3D）就静默失效（R-33 同族）。
    **⇒ 显式写出契约，让判据不依赖几何。**

    ## 字段设计（Lead 裁决）

    | 字段 | 说明 |
    |---|---|
    | `chart_type` | `bar`/`line`/`pie` |
    | `title` | **原文**（`chart.title`），**不含** task-32 的留痕后缀 |
    | `title_gap_note` | 留痕文本或 `null` —— **与 `title` 分开，两个语义不共用一个字段** |
    | `categories` | `[]` = 类目缺失这一**事实本身**（不编造序号，R-60） |
    | `series[].name` / `.values` | 系列名与数值（数值语义，供溯源） |

    **⚠️ `title` 用原文的理由**（Lead 裁决 1）：`<desc>` 是**机器可读契约**，必须描述**上游给的内容**；
    留痕是**宿主对缺口的标注**，是另一层语义。
    **把两者混在一个字段里，消费者就无法区分"模型给的标题"与"宿主追加的标注"** ——
    那正是 R-54/R-59/R-71 那类"两个语义共用一个字段"的病灶。

    **⚠️ 已知边界（必须告知消费者）**：本函数输出 `1280.0`（JSON 浮点），
    而材料原文是 `1280`（字符串）—— **数字溯源判据必须按【数值】比对，不能按字符串比对**，
    否则会误报（R-60/R-64 同族："看起来不一样 ≠ 是缺陷"）。

    **⚠️ XML 转义**：调用方须 `escape()` 后再放进 `<desc>`；
    消费者取出后须 `unescape()` 再 `json.loads()`（类目名可能含 `<`/`&`）。
    """
    payload = {
        "chart_type": str(getattr(chart, "chart_type", "") or ""),
        # 原文标题 —— 不含留痕（见 docstring）
        "title": str(getattr(chart, "title", "") or "").strip(),
        # 留痕独立成字段（task-32 的 `_GAP_NOTES` 语义；无缺口时为 None）
        "title_gap_note": _gap_note_text(chart),
        "categories": [str(c) for c in (getattr(chart, "categories", None) or ())],
        "series": [
            {
                "name": str(getattr(one, "name", "") or ""),
                "values": [float(v) for v in (getattr(one, "values", None) or ())],
            }
            for one in (getattr(chart, "series", None) or ())
        ],
    }
    # `separators` 去空格 ⇒ 单行；`ensure_ascii=False` ⇒ 中文可读（SVG 是 UTF-8）
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _gap_note_text(chart: Any) -> str | None:
    """缺口留痕文本（无缺口 → `None`）。**与 `_annotate_gaps` 共用同一份码表。**"""
    codes = chart_content_gaps(chart)
    if not codes:
        return None
    return "；".join(_GAP_NOTES.get(code, code) for code in codes)


#: `<desc>` 的取出判据（**与 `chart_desc_json()` 成对**）。
#:
#: ⚠️ **`re.S` 必需**：本仓库写出的是**单行** JSON，但其他写入器可能折行。
_DESC_RE = re.compile(r"<desc>(.*?)</desc>", re.S)


def chart_desc_payload(source: str) -> dict[str, Any] | None:
    """`chart_desc_json()` 的**逆函数**：从 SVG 源码里取回机器可读契约。

    拿不到 / 结构不符 ⇒ `None`（**调用方必须降级，绝不得当成"契约没问题"**，宪法 6.5）。

    ## ★为什么它在这里，而不是只在门禁里（R-50 的正面形态）

    `<desc>` 的**生产者**是本模块的 `chart_desc_json()`。**逆函数与它同处一模块**
    才可能被一起改到 —— 分开放在两个文件里，"改了写、忘了读"不会有任何东西变红。

    ⚠️ **已知的第二处实现**：`gates/chart_data_points.py::svg_desc_payload()`
    也在解析同一个 `<desc>`（门禁侧需要它做数值溯源）。
    **本模块不能 import 它** —— 那会引入 `artifacts → gates` 的**向上依赖**（宪法 6.2）。
    ⇒ 处置：**不复制判断逻辑，而是用测试把两者钉成一致**
    （`tests/test_gates_chart_views.py::test_the_two_desc_parsers_agree`）——
    把"静默的两处实现"变成"有守卫的两处实现"。

    ## 取出步骤（**三步都不能省**）

    1. 取出 `<desc>…</desc>` 内容
    2. **`html.unescape()`** —— ⚠️ 它的作用是**让值正确**，不是**让解析成功**：
       纯中文语料下不 unescape 也能 parse 且值相同；含 `<`/`&` 时**仍然 parse 成功
       但值是错的**（`东<片区>` 读成 `'东&lt;片区&gt;'`）。
       ⇒ 漏掉这一步的失败形态是**静默的值损坏**，不是异常。
    3. `json.loads()`
    """
    if not isinstance(source, str):
        return None
    match = _DESC_RE.search(source)
    if match is None:
        return None
    try:
        data = json.loads(unescape(match.group(1)))
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    if not isinstance(data.get("series"), list):
        return None
    return data


def _format_number(value: Any) -> str:
    """数值的**人读形态**：整数不带小数点（`640.0` → `"640"`），其余原样。

    与 `gates/crosscheck.values_agree()` 的"按较粗位数比对"配合：
    `640` 与 `640.0` 会被判为一致，所以这里只影响可读性，不影响判定。
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number.is_integer():
        return str(int(number))
    return repr(number)


@dataclass(frozen=True)
class ChartRoundTripView:
    """从**真实产物**（`.svg`）读回的一张图表。

    ⚠️ 与 `xlsx_writer.SheetRoundTripView` / `pptx_writer.RoundTripView` **同型**：
    都提供 `to_view()`。**这不是可选的** —— 见 `to_view()` 的 docstring。
    """

    #: 图表标题（`<desc>.title` 原文；无 `<desc>` 时为空串）。
    title: str = ""
    #: 门禁可扫描的文本行（**已排除轴刻度**，见 `read_chart_views` 的 docstring）。
    paragraphs: tuple[str, ...] = ()
    #: 视图类型。`"chart"` —— 与 `content_amount.EXEMPT_KINDS` 无关，
    #: 即图表**不被当作**封面/结尾页豁免。
    kind: str = "chart"
    #: 是否取到了机器可读的 `<desc>` 契约。`False` ⇒ 数字**不可见**（见 docstring）。
    desc_present: bool = False
    #: 内容层文本节点数 / 被排除的轴刻度节点数（**R-54：报扫描量**）。
    content_node_count: int = 0
    axis_tick_count: int = 0

    def to_view(self) -> dict[str, Any]:
        """转成 `artifact_pages()` / `normalize_slides()` 的输入项。

        ## ★为什么必须有这个方法（R-111：只登记 provider **不够**）

        `gates/report.py::_slides_from_artifact()` 取视图的方式是
        ```
        view.to_view() if hasattr(view, "to_view") else view
        ```
        —— **没有 `to_view()` 的视图会被【原样透传】**，而 `artifact_pages()`
        认不得 `{"title","paragraphs",…}` 这个 dataclass ⇒ 返回 `None`
        ⇒ 被记成「**读不出文本**」⇒ 在 fail-closed 下等于**拒交**。

        ⇒ **"接线"（登记 `_VIEW_PROVIDERS`）与"形状适配"（提供 `to_view()`）
        是两件必须同时做的事。** 只做前者，`cross_artifact_consistency`
        依然报「读不出文本」，而**状态看起来完全像合理的 fail-closed 结果**
        ⇒ 只断言端到端 `status` 抓不到这类缺陷。

        ## 形状约定

        与 pptx / docx / xlsx 同型：`kind` / `title` / `paragraphs`。
        """
        return {
            "kind": self.kind,
            "title": self.title,
            "paragraphs": list(self.paragraphs),
        }


def read_chart_views(path: str | Path) -> list[ChartRoundTripView]:
    """**产物侧**：从 `.svg` 文件读回门禁可用的视图。

    ## ★文本来源：`<desc>` 契约优先，内容层文本兜底

    | 来源 | 有什么 | 数字可见吗 |
    |---|---|---|
    | `<desc>`（task-33 契约） | 标题 / 类目 / **各系列数值** | ✅ 可见（**这是跨产物比对要用的**） |
    | 内容层 `<text>` | 标题 / 类目标签 | ❌ **数据值不在文本层**（编码在 `<rect>` 几何里） |

    ⚠️ **数据值在文本层里完全不存在**（R-65 的实测结论）：条形图的数值编码在
    `<rect>` 的 `y`/`height` 里。⇒ 只用内容层文本，**图表的数字对
    `cross_artifact_consistency` 是隐形的**，图表与文本产物之间的矛盾**永远发现不了**。
    ⇒ 故本函数**优先读 `<desc>`**。

    ## ★轴刻度**必须排除**（R-57）

    轴刻度（`0 / 320 / 640 / …`）是**标尺**，不是产物的**声称**。
    把它们当"带标签数字"会凭空造出"图表声称 0 吨"这类假事实。
    ⇒ 复用 `gates/provenance.svg_text_layer()` 的**内容层/标记层分离**结论。

    ## ⚠️ 已知边界（如实报出，不静默）

    - **无 `<desc>`**（手写 SVG / 其他渲染器）⇒ 只能给出类目文本，**数字不可见**。
      视图的 `desc_present=False` 会留痕；**这仍然是"读到了东西"**（不是 `not_checked`），
      但读者必须知道**数字没被比对**。
    - 只读 `.svg`；不解析 PNG 等位图（**无任何内容层可读**）。

    返回**空列表**表示"文件在、但读不出任何视图"（调用方 `_slides_from_artifact`
    会把它转成 `None` ⇒ `not_checked`，**不是 pass**）。
    """
    target = Path(path)
    if not target.exists() or not target.is_file():
        return []
    if target.suffix.lower() != ".svg":
        return []

    try:
        source = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []

    # ★复用 R-57 的"内容层 vs 标记层"分离结论（宪法 6.1）。
    #   惰性 import：`gates` 依赖 `artifacts`，模块级 import 会成环。
    try:
        from bonsai_office.gates.provenance import svg_text_layer

        content_text, content_nodes, tick_nodes = svg_text_layer(source)
    except Exception:  # noqa: BLE001 —— 拿不到分离结论 ⇒ 退回"只读 desc"，绝不放宽
        content_text, content_nodes, tick_nodes = "", 0, 0

    payload = chart_desc_payload(source)
    if payload is None:
        # 无契约 ⇒ 只能给内容层文本（数字不可见，如实留痕）
        lines = [line.strip() for line in (content_text or "").splitlines() if line.strip()]
        if not lines:
            return []
        return [
            ChartRoundTripView(
                title=lines[0],
                paragraphs=tuple(lines[1:]),
                desc_present=False,
                content_node_count=content_nodes,
                axis_tick_count=tick_nodes,
            )
        ]

    title = str(payload.get("title") or "").strip()
    note = payload.get("title_gap_note")
    categories = [str(c) for c in (payload.get("categories") or [])]

    lines: list[str] = []
    if title:
        lines.append(title)
    if note:
        # 留痕是**产物里真实画出来的文字**，必须进视图（否则读不到它）
        lines.append(str(note))

    for entry in payload.get("series") or []:
        if not isinstance(entry, dict):
            continue
        values = entry.get("values") or []
        name = str(entry.get("name") or "").strip()
        if categories:
            # ★只有**类目存在**时才写「类目 值」——否则会凭空造出
            #   "总产量 640" 这种"某系列=某值"的**假声称**（R-60：不编造）。
            for index, value in enumerate(values):
                if index < len(categories):
                    lines.append(f"{categories[index]} {_format_number(value)}")
        else:
            # 无类目 ⇒ 系列名单独一行、数值单独一行，**不配对**（不造标签）
            if name:
                lines.append(name)
            if values:
                lines.append(" ".join(_format_number(v) for v in values))

    if not lines:
        return []
    return [
        ChartRoundTripView(
            title=title,
            paragraphs=tuple(lines[1:]),
            desc_present=True,
            content_node_count=content_nodes,
            axis_tick_count=tick_nodes,
        )
    ]


def chart_to_render_views(chart: Any) -> list[dict[str, Any]]:
    """**内容侧**：`ChartContent` → 门禁输入（"预期视图"）。

    与 `read_chart_views()`（"产物侧"的真相）**同型** —— 两者对同一份内容
    必须给出同样的文本，否则"内容对但写进文件丢了"这类缺陷**判不出来**。
    ⇒ 由 `tests/test_gates_chart_views.py` 断言两者一致。

    ⚠️ **与产物侧共用同一段格式化逻辑**（`_format_number` + 类目配对规则），
    不各写一份 —— 那是 R-50 的形态（两处独立定义 ⇒ 迟早漂移）。
    """
    title = str(getattr(chart, "title", "") or "").strip()
    note = _gap_note_text(chart)
    categories = [str(c) for c in (getattr(chart, "categories", None) or ())]

    lines: list[str] = []
    if title:
        lines.append(title)
    if note:
        lines.append(note)

    for one in getattr(chart, "series", None) or ():
        values = list(getattr(one, "values", None) or ())
        name = str(getattr(one, "name", "") or "").strip()
        if categories:
            for index, value in enumerate(values):
                if index < len(categories):
                    lines.append(f"{categories[index]} {_format_number(value)}")
        else:
            if name:
                lines.append(name)
            if values:
                lines.append(" ".join(_format_number(v) for v in values))

    if not lines:
        return []
    return [
        {
            "kind": "chart",
            "title": title,
            "paragraphs": lines[1:],
        }
    ]


def _label(chart: ChartContent, index: int) -> str:
    """第 `index` 个类目的标签。**类目缺失时返回空串 —— 绝不编造。**
    ## 为什么这里不能兜底成 `str(index + 1)`（A2 / plan R-60）

    早期版本在 `categories` 缺失时返回 `"1"/"2"/"3"`。实测后果（真实 CLI）：

    ```
    x 轴类目标签 = ['1','2','3']     ← ★读者会以为这是真类目名
    而图例写着 ['东片区','西片区','南片区']（来自 series.name）
    ```

    **`categories` 在契约里是可选字段**（`ChartBlock.required = ['type','chart_type','series']`），
    故"没给类目"是**合法输入**；而渲染器**编造**一组看起来像类目的序号，
    就是替上游做了内容决定（宪法「不得静默修补」）。

    **兜底成空串** → 读者看到"没有标签"，这是**如实反映"不知道"**，而不是"假装知道"。

    ⚠️ **同款兜底还有两处，不在本模块**：
    `pptx_writer._add_chart()`（`:1251`）与 `docx_writer`（`:414`）各自也写了
    `str(i + 1)` —— 本模块的修正**不覆盖它们**（各有自己的写范围）。
    """
    categories = getattr(chart, "categories", ()) or ()
    if categories and index < len(categories):
        return categories[index]
    return ""


def chart_content_gaps(chart: Any) -> tuple[str, ...]:
    """`chart` 里**内容缺失**的机器可读清单（A2 / plan R-60）。

    定义在这里，**消费者不在本模块** —— 由上层（门禁/报告）决定"这个缺口该不该影响交付"。
    ⚠️ **当前零消费者**（`grep -rn "chart_content_gaps" src/` 只命中本文件的定义与自测）。
    接线时机由 Lead 决定，**本模块不自行接**（避免"字段存在但语义没人认领"，
    即 R-38/R-50 记过的死数据模式）。

    返回**稳定的机器可读码**（不是给人看的句子）：

    | 码 | 含义 |
    |---|---|
    | `categories_missing` | 完全没给 `categories`（契约允许） |
    | `categories_short`   | 给了但比数据点少（`ChartContent` 挡得住，鸭子类型挡不住） |

    空元组 = 没有缺口。**本函数不抛异常**：它描述事实，不裁决。
    """
    series = getattr(chart, "series", None) or ()
    counts = [len(getattr(one, "values", None) or ()) for one in series]
    points = min(counts) if counts else 0
    if points <= 0:
        return ()          # 无数据可画 —— 那是 require_min_points 的职责，不是"类目缺口"

    categories = getattr(chart, "categories", None) or ()
    if not categories:
        return ("categories_missing",)
    if len(categories) < points:
        return ("categories_short",)
    return ()


#: 图内留痕用的 SVG `class`。**机器可读的抓手** —— `class` 是标准 SVG 属性，不参与渲染。
#: 取值命令：
#: `grep -o 'class="chart-gap-note"[^>]*>[^<]*' out.svg`
GAP_NOTE_CLASS = "chart-gap-note"

_GAP_NOTE_SIZE = 11.0
_GAP_NOTE_FILL = "#B23A3A"          # 偏红：提示"这里有问题"，与常规说明色区分

#: 缺口码 → 图内留痕文字（人看的）。**画在画布左下角，与类目标签分离**，
#: 故读者不会把它误读成某个类目的名字。
#:
#: ## ★文本【不在这里定义】（task-33 裁决 2 统一）
#:
#: 先前本表与 `chart_categories`（OOXML 标题留痕）**各自定义了一份**，
#: 且本表的文本是对方的**前缀 + 补充说明** —— 那是两处独立定义的同一文本，
#: 正是 **R-50「两处登记表是否一致」** 的形态。
#: **⇒ 现在统一从 `chart_categories` 导入**，并有测试断言**本模块不含这些字面量**。
_GAP_NOTES: dict[str, str] = {
    "categories_missing": GAP_NOTE,
    "categories_short": GAP_NOTE_SHORT,
}


def _annotate_gaps(chart: Any, canvas: "_Canvas") -> None:
    """把 `chart_content_gaps()` 的结果**画进图里**（独立 `<text>`，带 `class`）。

    **为什么不只靠返回值**：返回值只有程序读得到，**读者看不到**
    （R-41/R-52：不留痕的状态等于不存在）。
    **为什么不塞进类目标签的 `<text>`**：那样读者会把留痕误读成类目名 ——
    正是 A2 要修的那种误读。
    """
    gaps = chart_content_gaps(chart)
    if not gaps:
        return

    note = "；".join(_GAP_NOTES.get(code, code) for code in gaps)
    x = 12.0
    y = canvas.height - 12.0
    available = canvas.width - x - 8.0

    # 画布窄时先缩字号，仍放不下再截断 —— 不溢出是硬约束（`ChartGeometry.overflows`）。
    size = _GAP_NOTE_SIZE
    while size > 8.0 and _text_width(note, size) > available:
        size -= 0.5
    if _text_width(note, size) > available:
        while note and _text_width(note + "…", size) > available:
            note = note[:-1]
        note += "…"

    canvas.text(x, y, note, size, anchor="start", baseline="middle",
                fill=_GAP_NOTE_FILL, css_class=GAP_NOTE_CLASS)


def _fmt(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def _nice_range(values: Iterable[float], include_zero: bool) -> tuple[float, float]:
    """给出一段"好看"的轴范围，并保证非零跨度（全相等的数据也能画）。"""
    vals = list(values)
    lo = min(vals)
    hi = max(vals)
    if include_zero:
        lo = min(lo, 0.0)
        hi = max(hi, 0.0)
    if math.isclose(lo, hi):
        pad = abs(lo) * 0.2 or 1.0
        lo -= pad
        hi += pad
    elif not include_zero:
        pad = (hi - lo) * 0.1
        lo -= pad
        hi += pad
    return lo, hi


# ---------------------------------------------------------------------------
# 三种图
# ---------------------------------------------------------------------------


def _title_block(chart: ChartContent, canvas: _Canvas, margin_left: float,
                 margin_right: float | None = None) -> float:
    """画标题并返回绘图区顶部 y。

    **长标题必须自己收敛**：先缩字号（22 → 12），仍放不下就折成两行。
    早期版本直接写一行 —— 实测标题右边缘会顶出画布（`text_right` > `width`），
    正是旧项目"文字溢出页面"的同款缺陷。
    """
    text = chart.title.strip()
    if not text:
        return 28.0

    right_margin = margin_left if margin_right is None else margin_right
    available = canvas.width - margin_left - right_margin

    size = 22.0
    while size > 12.0 and _text_width(text, size) > available:
        size -= 1.0

    if _text_width(text, size) <= available:
        canvas.text(margin_left, 26, text, size, anchor="start", baseline="middle",
                    bold=True)
        return 52.0

    # 仍然放不下 → 折成两行（按宽度切，不丢字）。
    head, tail = _split_to_width(text, size, available)
    canvas.text(margin_left, 18, head, size, anchor="start", baseline="middle", bold=True)
    canvas.text(margin_left, 42, tail, size, anchor="start", baseline="middle", bold=True)
    return 66.0


def _split_to_width(text: str, size: float, available: float) -> tuple[str, str]:
    """把文本切成两段，使第一段尽量长但不超过 `available`。"""
    for cut in range(len(text) - 1, 0, -1):
        if _text_width(text[:cut], size) <= available:
            return text[:cut], text[cut:]
    return text, ""


def _measure_legend_width(names: Sequence[str], size: float = 15.0) -> float:
    """图例所需宽度（色块 + 间距 + 最长名称）。给绘图区让位时要用它。"""
    if not names:
        return 0.0
    return max(_text_width(name, size) for name in names) + 34.0


def _wrap_label(text: str, size: float, max_width: float, max_lines: int = 3) -> list[str]:
    """把类目标签折成不超过 `max_lines` 行，每行宽度 ≤ `max_width`。

    ## 为什么必须折行（这是实测的渲染缺陷，不是美化）

    `render_readback` 门禁把 SVG 真渲染成 PDF 后逐词比对边界框。实测
    `v4_sep_chart` 的 110 条 chart 里 **24 条**栽在同一条门禁上，原因是**长类目名互相重叠**：

    ```
    p1 「电力、热力、燃气及水生产和供应业」与「制造业」重叠 60%（重叠 233.7pt²）
    p1 「生态环境等犯罪案件侦破」与「经济犯罪案件初查」重叠 33%（重叠 424.1pt²）
    ```

    根因：画布 960 宽、8 个类目时每个槽约 106px，而 17 个汉字在 14px 字号下宽 **238px**
    —— 是槽宽的 2.2 倍，相邻标签必然压在一起。
    这在**基座臂上同样发生**（25 条缺口里 14 条），所以是**渲染器缺陷，与模型无关**。

    ## 折行策略

    按字符贪心累加，超宽就换行；中文可在任意字符处断，英文/数字尽量不断词。
    超过 `max_lines` 时最后一行加省略号 —— **宁可截断也不重叠**，
    因为重叠是硬缺陷（门禁 fail），截断只是信息损失（且 `chart_data_points`
    仍能从 `<desc>` 机器可读数据里读到完整值）。
    """
    if not text:
        return [""]
    if _text_width(text, size) <= max_width:
        return [text]

    lines: list[str] = []
    cur = ""
    for ch in text:
        if _text_width(cur + ch, size) <= max_width or not cur:
            cur += ch
        else:
            lines.append(cur)
            cur = ch
            if len(lines) >= max_lines:
                break
    if cur and len(lines) < max_lines:
        lines.append(cur)

    if len(lines) >= max_lines:
        # 还有没放下的内容 ⇒ 末行加省略号
        rest_start = sum(len(x) for x in lines)
        if rest_start < len(text):
            last = lines[-1]
            while last and _text_width(last + "…", size) > max_width:
                last = last[:-1]
            lines[-1] = last + "…"
    return lines or [text]


def _fit_category_labels(
    chart: ChartContent, n: int, slot: float, base_size: float = 14.0,
    min_size: float = 8.0, max_lines: int = 3,
) -> tuple[float, list[list[str]]]:
    """为 x 轴类目标签选字号与折行，使**相邻标签不再重叠**。

    返回 `(字号, 每个类目的行列表)`。

    判据：所有标签折行后宽度 ≤ `slot * 0.92`（留 8% 间隙）。
    优先保字号（可读性），字号降到 `min_size` 仍放不下才允许更多行。
    """
    if n <= 0:
        return base_size, []
    labels = [_label(chart, i) for i in range(n)]
    usable = max(slot * 0.92, 1.0)
    size = base_size
    while size >= min_size:
        lines = [_wrap_label(t, size, usable, max_lines) for t in labels]
        if all(len(x) <= max_lines for x in lines):
            widest = max((_text_width(l, size) for x in lines for l in x), default=0.0)
            if widest <= usable:
                return size, lines
        size -= 1.0
    lines = [_wrap_label(t, min_size, usable, max_lines) for t in labels]
    return min_size, lines


def _clamp_label_x(x: float, text: str, size: float, canvas_width: float,
                   pad: float = 2.0) -> float:
    """把居中标签夹在画布内。**不裁字**，只平移 —— 内容一个都不能少。"""
    half = _text_width(text, size) / 2.0
    return min(max(x, half + pad), canvas_width - half - pad)


def _plot_frame(chart: ChartContent, canvas: _Canvas,
                label_lines: int = 1) -> tuple[float, float, float, float]:
    """**统一裁定绘图区**：`(left, right, top, bottom)`。

    三处让位缺一不可，否则必有元素顶出画布（都是实测溢出点）：

    1. 左侧：数值刻度标签是 `text-anchor="end"`，从 `left - 8` 向左延伸，
       因此 `left` 至少要容下最宽的那个刻度值。
    2. 右侧与左侧：首尾**类别标签是居中的**，半个标签宽度会伸到绘图区之外。
    3. 右侧：多系列图例要占一栏。
    """
    series_names = [s.name for s in chart.series]
    show_legend = len(chart.series) > 1

    left = 70.0
    right = canvas.width - 30.0

    # (1) 数值刻度让位
    all_values = [v for s in chart.series for v in s.values]
    include_zero = chart.chart_type == "bar"
    low, high = _nice_range(all_values, include_zero=include_zero)
    tick_width = max(
        (_text_width(_fmt(low + (high - low) * i / 4), 13.0) for i in range(5)),
        default=0.0,
    )
    left = max(left, tick_width + 16.0)

    # (2) 首尾类别标签让位
    edge_half = 0.0
    if chart.categories:
        edge_half = max(
            _text_width(chart.categories[0], 14.0),
            _text_width(chart.categories[-1], 14.0),
        ) / 2.0
    left = max(left, edge_half + 4.0)
    right = min(right, canvas.width - (edge_half + 4.0))

    # (3) 图例让位
    if show_legend:
        right -= _measure_legend_width(series_names)

    top = _title_block(chart, canvas, left, canvas.width - right)
    # ★底部预留随折行行数增长：1 行 = 46px，每多 1 行加 20px。
    #   原来固定 46px 只够 1 行，折行后标签会顶出画布（`find_out_of_bounds` 会 fail）。
    bottom = canvas.height - (46.0 + max(0, label_lines - 1) * 20.0)
    return left, right, top, bottom


def _legend(canvas: _Canvas, names: Sequence[str], right: float, top: float) -> None:
    """竖排图例（多系列时才画 —— 单系列画图例是噪音）。"""
    for index, name in enumerate(names):
        y = top + index * 26
        canvas.rect(right - 200, y - 7, 14, 14, PALETTE[index % len(PALETTE)])
        canvas.text(right - 178, y, name, 15, anchor="start", baseline="middle",
                    fill=_MUTED)


def _render_bar(chart: ChartContent, canvas: _Canvas) -> None:
    left, right, top, bottom = _plot_frame(chart, canvas)

    # ★x 轴长类目名会互相重叠（实测 `render_readback` 24/110 栽在这里）
    #   ⇒ **先**定字号与折行，需要多行就重算绘图区（底部要让位），再画柱子。
    _n = len(chart.series[0].values)
    _slot = (right - left) / _n if _n else 1.0
    label_size, label_lines = _fit_category_labels(chart, _n, _slot)
    n_lines = max((len(x) for x in label_lines), default=1)
    if n_lines > 1:
        left, right, top, bottom = _plot_frame(chart, canvas, label_lines=n_lines)
        _slot = (right - left) / _n if _n else 1.0
        label_size, label_lines = _fit_category_labels(chart, _n, _slot)
        n_lines = max((len(x) for x in label_lines), default=1)

    all_values = [v for s in chart.series for v in s.values]
    lo, hi = _nice_range(all_values, include_zero=True)
    span = hi - lo or 1.0

    def y_of(value: float) -> float:
        return bottom - (value - lo) / span * (bottom - top)

    canvas.plot(left, top, right, bottom)

    # 网格 + 刻度值
    for step in range(5):
        value = lo + span * step / 4
        y = y_of(value)
        canvas.line(left, y, right, y, _GRID, 1.0)
        # 轴刻度挂语义 class（task-33）：把门禁的排除判据从 `text-anchor="end"`
        # 这个【实现约定】升级为【可验证契约】。⚠️ 保留 `text-anchor="end"` 让旧判据
        # 继续工作，消费者可逐步迁移（无窗口期）。
        _tick = _fmt(value)
        # ★兜底夹取：即使宽度估计仍有偏差，刻度标签也**不允许**顶出画布左边界
        #   （越界是硬缺陷，`find_out_of_bounds` 直接判 fail）。
        _tx = max(left - 8, _text_width(_tick, 13.0) + 2.0)
        canvas.text(_tx, y, _tick, 13, anchor="end", baseline="middle",
                    fill=_MUTED, css_class=AXIS_TICK_CLASS)
    canvas.line(left, y_of(max(lo, 0.0)), right, y_of(max(lo, 0.0)), _AXIS, 1.5)

    n = len(chart.series[0].values)
    slot = (right - left) / n
    bar_w = slot * 0.72 / len(chart.series)
    baseline_y = y_of(max(lo, 0.0))

    for si, series in enumerate(chart.series):
        color = PALETTE[si % len(PALETTE)]
        for i, value in enumerate(series.values):
            x = left + slot * i + slot * 0.14 + bar_w * si
            y = y_of(value)
            top_y, height = (y, baseline_y - y) if y <= baseline_y else (baseline_y, y - baseline_y)
            canvas.rect(x, top_y, bar_w, height, color)

    for i in range(n):
        rows = label_lines[i] if i < len(label_lines) else [_label(chart, i)]
        for li, row in enumerate(rows):
            canvas.text(
                _clamp_label_x(left + slot * (i + 0.5), row, label_size, canvas.width),
                bottom + 16 + li * (label_size * 1.15), row, label_size,
                anchor="middle", baseline="middle",
            )

    if len(chart.series) > 1:
        _legend(canvas, [s.name for s in chart.series], canvas.width - 20, top + 10)


def _render_line(chart: ChartContent, canvas: _Canvas) -> None:
    left, right, top, bottom = _plot_frame(chart, canvas)

    # ★与 `_render_bar` 同因同治：x 轴长类目名会互相重叠，先定字号与折行。
    _n = len(chart.series[0].values)
    _slot = (right - left) / _n if _n else 1.0
    label_size, label_lines = _fit_category_labels(chart, _n, _slot)
    n_lines = max((len(x) for x in label_lines), default=1)
    if n_lines > 1:
        left, right, top, bottom = _plot_frame(chart, canvas, label_lines=n_lines)
        _slot = (right - left) / _n if _n else 1.0
        label_size, label_lines = _fit_category_labels(chart, _n, _slot)
        n_lines = max((len(x) for x in label_lines), default=1)

    all_values = [v for s in chart.series for v in s.values]
    lo, hi = _nice_range(all_values, include_zero=False)
    span = hi - lo or 1.0

    def y_of(value: float) -> float:
        return bottom - (value - lo) / span * (bottom - top)

    canvas.plot(left, top, right, bottom)

    for step in range(5):
        value = lo + span * step / 4
        y = y_of(value)
        canvas.line(left, y, right, y, _GRID, 1.0)
        # 轴刻度挂语义 class（task-33）：把门禁的排除判据从 `text-anchor="end"`
        # 这个【实现约定】升级为【可验证契约】。⚠️ 保留 `text-anchor="end"` 让旧判据
        # 继续工作，消费者可逐步迁移（无窗口期）。
        _tick = _fmt(value)
        # ★兜底夹取：即使宽度估计仍有偏差，刻度标签也**不允许**顶出画布左边界
        #   （越界是硬缺陷，`find_out_of_bounds` 直接判 fail）。
        _tx = max(left - 8, _text_width(_tick, 13.0) + 2.0)
        canvas.text(_tx, y, _tick, 13, anchor="end", baseline="middle",
                    fill=_MUTED, css_class=AXIS_TICK_CLASS)
    canvas.line(left, bottom, right, bottom, _AXIS, 1.5)

    n = len(chart.series[0].values)
    step_x = (right - left) / max(n - 1, 1)

    for si, series in enumerate(chart.series):
        color = PALETTE[si % len(PALETTE)]
        points = [(left + step_x * i, y_of(v)) for i, v in enumerate(series.values)]
        canvas.polyline(points, color)
        for x, y in points:
            canvas.circle(x, y, 4.0, "#FFFFFF", stroke=color, width=2.0)

    for i in range(n):
        rows = label_lines[i] if i < len(label_lines) else [_label(chart, i)]
        for li, row in enumerate(rows):
            canvas.text(
                _clamp_label_x(left + step_x * i, row, label_size, canvas.width),
                bottom + 16 + li * (label_size * 1.15), row, label_size,
                anchor="middle", baseline="middle",
            )

    if len(chart.series) > 1:
        _legend(canvas, [s.name for s in chart.series], canvas.width - 20, top + 10)


def _render_pie(chart: ChartContent, canvas: _Canvas) -> None:
    require_single_series_for_pie(chart)

    series = chart.series[0]
    values = list(series.values)
    total = sum(values)
    if total <= 0:
        raise ChartRenderError(
            f"饼图数据合计为 {_fmt(total)}（非正数），无法计算占比，拒绝渲染"
        )

    n = len(values)
    legend_labels = [
        f"{_label(chart, i)}（{_fmt(values[i])}）" for i in range(n)
    ]
    legend_w = _measure_legend_width(legend_labels)

    top = _title_block(chart, canvas, 60.0, 60.0)
    # 圆直径要同时放得下"上方标题、下方留白、右侧图例"——三处都是硬约束。
    available_w = canvas.width - 60.0 - 60.0 - legend_w
    diameter = max(
        min(canvas.height - top - 40.0, 360.0, available_w), 120.0
    )
    r = diameter / 2
    cx = 60.0 + r
    cy = top + (canvas.height - top - 30.0) / 2
    canvas.plot(cx - r, cy - r, cx + r, cy + r)

    angle = -math.pi / 2  # 从 12 点方向顺时针
    for i, value in enumerate(values):
        sweep = value / total * 2 * math.pi
        end = angle + sweep
        x1, y1 = cx + r * math.cos(angle), cy + r * math.sin(angle)
        x2, y2 = cx + r * math.cos(end), cy + r * math.sin(end)
        large = 1 if sweep > math.pi else 0
        color = PALETTE[i % len(PALETTE)]
        canvas.path(
            f"M {_n(cx)} {_n(cy)} L {_n(x1)} {_n(y1)} "
            f"A {_n(r)} {_n(r)} 0 {large} 1 {_n(x2)} {_n(y2)} Z",
            color,
        )
        # 占比标签落在扇形中线上（小扇区标签挤不下时不画，避免互相压字）
        if sweep >= 0.28:
            mid = angle + sweep / 2
            lx, ly = cx + r * 0.62 * math.cos(mid), cy + r * 0.62 * math.sin(mid)
            canvas.text(lx, ly, f"{value / total * 100:.1f}%", 14, anchor="middle",
                        baseline="middle", fill="#FFFFFF", bold=True)
        angle = end

    # 图例（名称 + 绝对值），位置由实测宽度决定，不写死偏移。
    legend_x = cx + r + 46.0
    for i in range(n):
        y = top + 16 + i * 26
        canvas.rect(legend_x, y - 7, 14, 14, PALETTE[i % len(PALETTE)])
        canvas.text(legend_x + 22, y, legend_labels[i], 15, anchor="start",
                    baseline="middle", fill=_MUTED)
