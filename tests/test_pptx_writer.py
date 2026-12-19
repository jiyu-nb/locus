"""pptx 写入器与 SVG 图表的测试（T041 / T042）。

对应 spec: FR-014（数字可溯源）、FR-015（可回读、不越界）、FR-016（真表格/真图形）、
SC-005（占位文本零容忍）、C-1（图表 ≥3 数据点）。

## 测试纪律（宪法 3.5）：每个测试都必须带**负对照**

只有"干净输入 → 通过"的测试不构成证据 —— 一个什么都不做的实现也能过。
因此本文件的每个测试都遵循同一结构：

1. **在测试内部重建缺陷版本**（旧项目的做法），断言它在同一夹具上**确实会失败**；
2. 再用当前实现断言通过。

这样如果将来有人把缺陷改回来，测试会以"缺陷版本居然通过了"的形式报错，
而不是静默退化。这与 `tests/test_gates_pptx.py` 的做法一致。

## 本文件锁死的四个旧项目实测缺陷

| 缺陷 | 测试 |
|---|---|
| 表格用文本框拼的（假表格） | `test_table_is_real_a_tbl_not_textbox` |
| `**加粗**` 字面写进产物 | `test_markdown_bold_becomes_real_richtext` |
| 数据点不足照出图 | `test_insufficient_data_points_is_rejected` |
| 把占位符删掉当"洗干净了" | `test_bracket_placeholder_is_written_verbatim_and_caught_by_gate` |

## 环境说明

仓库尚无 `pyproject.toml`、未安装为包，故在 import 前手动把 `src/` 加入 `sys.path`。
产物一律写 pytest 的 `tmp_path`（本机 `/tmp`），**不污染根分区**（宪法 4.1）。
"""

from __future__ import annotations

import json
import re
import sys
import zipfile

from lxml import etree
from pathlib import Path
from types import SimpleNamespace

import pytest

# --- 让 src/ 可导入（仓库未打包，见模块 docstring） -------------------------
_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from bonsai_office.artifacts import chart as chart_mod  # noqa: E402
from bonsai_office.artifacts import pptx_writer as writer  # noqa: E402
from bonsai_office.artifacts.content import (  # noqa: E402
    ChartContent,
    DeckContent,
    SeriesContent,
    SlideContent,
    TableContent,
)
from bonsai_office.config import (  # noqa: E402
    MIN_CHART_DATA_POINTS,
    MIN_CONTENT_CHARS,
    PAGE_KINDS_WITHOUT_CONTENT_MINIMUM,
)
# `model/schema.py` 是 model-smith 的范围；这里只**读**它的公开 API
# （`loads_model_output` / `SchemaContractError`），用来守住契约边界。
from bonsai_office.model import schema  # noqa: E402
from bonsai_office.gates import content_amount, placeholder  # noqa: E402

# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------

_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"


def _sample_deck() -> DeckContent:
    """一份 ≥5 页、覆盖全部页型的样例，文本量足以让 content_amount 达标。"""
    return DeckContent(
        title="2026 年度经营分析",
        slides=(
            SlideContent(
                slide_kind="cover",
                title="2026 年度经营分析报告",
                paragraph="数据截至 2026 年 12 月 31 日，经财务部复核",
            ),
            SlideContent(
                slide_kind="content",
                title="本年度核心结论",
                paragraph=(
                    "全年营业收入达到 **1.24 亿元**，同比增长 18.4%，"
                    "其中海外业务贡献显著提升，是本年增长的主要来源之一；"
                    "国内存量客户续约率保持在 92% 以上，为收入提供了稳定的基本盘，"
                    "而新增客户贡献了约四分之一的增量，说明两条增长曲线同时在起作用。"
                ),
                bullets=(
                    "毛利率提升至 **42.1%**，较上年提升 3.9 个百分点，"
                    "主要来自供应链集中采购带来的成本下降与产品结构优化。",
                    "海外市场收入占比首次超过 30%，较上年提升 7.2 个百分点，"
                    "其中东南亚市场增速最快，是下一年度重点投入的方向。",
                    "经营性现金流净额 1.05 亿元，与净利润基本匹配，"
                    "说明收入增长没有依赖放宽信用政策来换取。",
                ),
            ),
            SlideContent(
                slide_kind="table",
                title="各季度关键指标",
                # 表格页带一段引导正文：真实的经营分析里表格从不单独出现，
                # 而且 `content_amount` 要求 ≥120 字 —— 纯表格往往达不到（见回报）。
                paragraph=(
                    "下表按季度列出收入与盈利质量指标。可以看到收入逐季抬升的同时，"
                    "毛利率同步改善，说明增长并非依靠降价换取，而是产品结构在优化。"
                ),
                table=TableContent(
                    header=("季度", "营业收入(万元)", "毛利率", "同比增速"),
                    rows=(
                        ("一季度", "2610", "38.2%", "+12.1%"),
                        ("二季度", "3080", "41.5%", "+16.7%"),
                        ("三季度", "3340", "43.0%", "+19.2%"),
                        ("四季度", "3370", "45.7%", "+23.8%"),
                    ),
                    caption="注：数据经财务部复核，增速以上年同期为基期计算",
                ),
            ),
            SlideContent(
                slide_kind="chart",
                title="营业收入趋势",
                paragraph=(
                    "下图把四个季度的收入按时间顺序排列。曲线呈稳定的逐季上行，"
                    "每个季度都实现了环比正增长，其中二季度提速最明显；"
                    "四季度增速虽略有放缓，但绝对额创下全年新高，趋势没有走坏，"
                    "这与前面表格里的毛利率改善是互相印证的。"
                ),
                chart=ChartContent(
                    chart_type="bar",
                    series=(SeriesContent("营业收入", (2610.0, 3080.0, 3340.0, 3370.0)),),
                    title="各季度营业收入",
                    categories=("一季度", "二季度", "三季度", "四季度"),
                ),
            ),
            SlideContent(
                slide_kind="content",
                title="下一年度重点举措",
                paragraph=(
                    "围绕 **效率** 与 **增长** 两条主线推进，重点是把已验证的增长"
                    "来源固化为可复制的流程，避免依赖单点突破；同时把成本侧的改善"
                    "沉淀成制度，而不是依赖个别供应商的临时让利。"
                ),
                bullets=(
                    "- 供应链：集中采购覆盖率提升到 80%，压缩中间环节成本，"
                    "预计可再释放约 2 个百分点的毛利空间。",
                    "- 产品：完成新一代平台发布，覆盖主要存量客户，"
                    "并在三个重点行业形成可复制的交付模板。",
                    "- 组织：把海外市场的本地化服务能力补齐，"
                    "支撑下一年度海外收入继续提升的目标。",
                ),
            ),
            SlideContent(
                slide_kind="closing",
                title="谢谢",
                paragraph="欢迎提问与指正",
            ),
        ),
    )


@pytest.fixture()
def rendered(tmp_path: Path) -> writer.PptxRenderResult:
    return writer.render_deck(_sample_deck(), tmp_path / "deck.pptx")


def _slide_xml(path: Path, index: int) -> str:
    """取 `ppt/slides/slideN.xml` 原文（1-based，与 PowerPoint 的页序一致）。"""
    with zipfile.ZipFile(path) as archive:
        return archive.read(f"ppt/slides/slide{index}.xml").decode("utf-8")


def _all_xml_text(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        return "".join(
            archive.read(name).decode("utf-8", "ignore")
            for name in archive.namelist()
            if name.endswith(".xml")
        )


def _rendered_text(path: Path) -> str:
    """产物里**真正会渲染出来的**文本（所有 `<a:t>` 节点）。

    断言 Markdown 残留必须用这个而不是原始 XML：XML 里还有大量非内容文本，
    例如图表数字格式 `0.##` 里就含 `##`（那是合法的格式代码，不是 Markdown）。
    """
    with zipfile.ZipFile(path) as archive:
        chunks: list[str] = []
        for name in archive.namelist():
            if not name.endswith(".xml"):
                continue
            root = etree.fromstring(archive.read(name))
            chunks.extend(
                t.text or "" for t in root.iter(f"{{{_A_NS}}}t")
            )
        return "\n".join(chunks)


def _shape_boxes(path: Path, index: int) -> list[tuple[str, float, float, float, float]]:
    """回读某页的形状：`(名字, left_in, top_in, width_in, height_in)`。"""
    from pptx import Presentation
    from pptx.util import Emu

    presentation = Presentation(str(path))
    slide = presentation.slides[index]
    boxes = []
    for shape in slide.shapes:
        boxes.append(
            (
                shape.name,
                shape.left / 914400,
                shape.top / 914400,
                shape.width / 914400,
                shape.height / 914400,
            )
        )
    return boxes


def _normalize_for_compare(text: str) -> str:
    """比对用归一化：去掉空白与 Markdown 标记。

    三件事都不算"内容丢失"，因此比对前先抹平，抹平后仍找不到的才是真的丢字：

    1. **折行**会插入换行；
    2. **加粗**会吃掉 `**`；
    3. **列表标记** `- `/`* `/`1. ` 被转成 OOXML 原生项目符号，不再出现在文本里
       （这是刻意的：见 `_set_paragraph_bullet`，符号不该污染门禁的字数统计）。
    """
    without_markers = "\n".join(
        re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", line)
        for line in text.splitlines()
    )
    return re.sub(r"[\s\*`#>]+", "", without_markers)


def _has_box_at(boxes, region: tuple[float, float, float, float],
                tolerance: float = 0.02) -> bool:
    left, top, width, height = region
    return any(
        abs(b[1] - left) < tolerance
        and abs(b[2] - top) < tolerance
        and abs(b[3] - width) < tolerance
        for b in boxes
    )


# ---------------------------------------------------------------------------
# FR-016 · 真表格
# ---------------------------------------------------------------------------


def test_table_is_real_a_tbl_not_textbox(rendered, tmp_path: Path):
    """表格必须是**真表格对象**（`<a:tbl>`），不是文本框拼的。

    负对照：重建旧项目的"假表格"（把每行用 ` | ` 拼进一个文本框），
    它在同一断言下**不可能**出现 `<a:tbl>` —— 证明本断言真的能分辨两者。
    """
    table_slide = _slide_xml(rendered.pptx_path, 3)
    assert "<a:tbl>" in table_slide, "表格页必须含 <a:tbl> 节点"
    assert "<a:tr" in table_slide and "<a:tc" in table_slide, "表格必须有行与单元格"

    # --- 缺陷版本重建：文本框拼的"表格" ---
    from pptx import Presentation
    from pptx.util import Inches

    defect_path = tmp_path / "defect_fake_table.pptx"
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(0.6), Inches(1.5), Inches(12), Inches(4))
    table = _sample_deck().slides[2].table
    box.text_frame.text = "\n".join(
        " | ".join(row) for row in (table.header,) + table.rows
    )
    presentation.save(str(defect_path))
    defect_xml = _slide_xml(defect_path, 1)
    assert "<a:tbl>" not in defect_xml, "缺陷版本（文本框拼表格）本就不该有 <a:tbl>"
    assert "一季度" in defect_xml, "缺陷版本里文字是在的 —— 所以只能靠对象类型分辨"

    # 对象类型层面再确认一次（独立于 XML 字符串匹配）
    from pptx import Presentation as P

    readback = P(str(rendered.pptx_path))
    kinds = [shape.has_table for shape in readback.slides[2].shapes]
    assert any(kinds), "回读时表格形状必须被识别为 has_table=True"


def test_table_content_survives_roundtrip(rendered):
    """表格单元格文本要能原样读回（列不丢、行不丢）。"""
    views = writer.read_deck_views(rendered.pptx_path)
    table_view = views[2]
    assert "季度 | 营业收入(万元) | 毛利率 | 同比增速" in table_view.paragraphs
    assert "四季度 | 3370 | 45.7% | +23.8%" in table_view.paragraphs


# ---------------------------------------------------------------------------
# Markdown → 真富文本
# ---------------------------------------------------------------------------


def test_markdown_bold_becomes_real_richtext(rendered):
    """`**加粗**` 必须变成 `a:rPr b="1"`，且**不得**留下字面 `**`。

    负对照：重建"直接把原文写进去"的缺陷写入器 —— 它的产物里
    `**` 会原样出现、且计数为 0 的加粗 run，两个断言都会失败。
    """
    xml = _slide_xml(rendered.pptx_path, 2)
    assert 'b="1"' in xml, "加粗必须落成 a:rPr@b=1"
    assert "**" not in xml, "产物里不得残留字面 Markdown 标记"
    assert "1.24 亿元" in xml, "加粗文字本身必须还在（样式换掉了标记，不是删掉了文字）"

    # --- 缺陷版本重建：不解析 Markdown，原文写入 ---
    from pptx import Presentation
    from pptx.util import Inches
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        defect_path = Path(tmp) / "defect_markdown.pptx"
        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        box = slide.shapes.add_textbox(Inches(0.6), Inches(1.6), Inches(12), Inches(5))
        box.text_frame.text = "全年营业收入达到 **1.24 亿元**，同比增长 18.4%。"
        presentation.save(str(defect_path))
        defect_xml = _slide_xml(defect_path, 1)

    assert "**" in defect_xml, "缺陷版本必然残留字面 ** —— 这正是被拦下的形态"
    assert 'b="1"' not in defect_xml, "缺陷版本没有任何加粗 run"


def test_markdown_heading_and_bullets_are_not_literal(rendered):
    """`##` 标题与 `- ` 列表不得以字面形式出现。

    项目符号走 OOXML 原生 `buChar`/`buAutoNum`，**不写进文本** ——
    这样门禁读到的是用户读到的字，字数统计不被符号污染。
    """
    all_xml = _all_xml_text(rendered.pptx_path)
    text = _rendered_text(rendered.pptx_path)
    assert "##" not in text, "ATX 标题标记不得出现在**渲染文本**里"
    assert "buChar" in all_xml, "要点应使用原生项目符号"

    # 负对照：字面写入时，`##`/`- ` 会出现在 <a:t> 文本节点里
    from pptx import Presentation
    from pptx.util import Inches
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        defect = Path(tmp) / "literal_markdown.pptx"
        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        box = slide.shapes.add_textbox(Inches(0.6), Inches(1.6), Inches(12), Inches(4))
        box.text_frame.text = "## 一级标题\n- 列表项"
        presentation.save(str(defect))
        defect_text = _rendered_text(defect)
    assert "##" in defect_text and "- 列表项" in defect_text, (
        "缺陷版本会把标记留在渲染文本里 —— 证明该断言能分辨"
    )

    # 文本里不应出现用来伪装列表的 "- " 行首
    views = writer.read_deck_views(rendered.pptx_path)
    assert not any(p.lstrip().startswith("- ") for v in views for p in v.paragraphs)

    # 负对照：字面写入会留下 "- "
    assert _sample_deck().slides[4].bullets[0].startswith("- 供应链："), (
        "样例本身确实含字面 '- ' 标记 —— 因此上面的断言有分辨力"
    )


def test_parse_markdown_preserves_text_exactly():
    """解析器**只换样式，不增删字**（含未闭合标记的退化情形）。"""
    cases = {
        "**加粗**普通": "加粗普通",
        "未闭合的 **加粗": "未闭合的 **加粗",
        "价格 *1* 元": "价格 1 元",
        "`code` 与 **粗**": "code 与 粗",
        "纯文本无标记": "纯文本无标记",
        "**a**b**c**": "abc",
    }
    for raw, expected in cases.items():
        assert writer.parse_markdown(raw)[0].text == expected, raw


# ---------------------------------------------------------------------------
# FR-016 · 真图形 + C-1 数据点闸门
# ---------------------------------------------------------------------------


def _forged_chart(values: tuple[float, ...], chart_type: str = "bar"):
    """绕过 `ChartContent` 的构造校验，伪造一个数据点不足的图表。

    这是**必须的**：`content.SeriesContent` 已按 `MIN_CHART_DATA_POINTS` 拦了一道，
    但"上游放宽了校验"正是旧项目出的事 —— 因此渲染层要有**自己的**闸门。
    """
    return SimpleNamespace(
        chart_type=chart_type,
        title="伪造图表",
        categories=tuple(f"c{i}" for i in range(len(values))),
        series=[SimpleNamespace(name="系列", values=values)],
    )


@pytest.mark.parametrize("chart_type", ["bar", "line", "pie"])
def test_insufficient_data_points_is_rejected(chart_type: str):
    """数据点 < `MIN_CHART_DATA_POINTS` 必须**显式报错**，不得静默出残缺图。

    负对照：重建旧项目的判据（只要求 ≥1 个点），它在同一夹具上**放行** ——
    证明这组夹具确实构成违规，而不是"随便什么都会报错"。
    """
    forged = _forged_chart((10.0, 20.0), chart_type=chart_type)

    # --- 缺陷版本重建：旧判据只要求 ≥1 个点 ---
    def defective_guard(data: object, minimum: int = 1) -> bool:
        return all(len(s.values) >= minimum for s in data.series)

    assert defective_guard(forged) is True, "缺陷判据会放行 2 个点的图表（这就是漏检）"
    assert len(forged.series[0].values) < MIN_CHART_DATA_POINTS

    with pytest.raises(chart_mod.ChartRenderError) as excinfo:
        chart_mod.render_svg(forged)
    message = str(excinfo.value)
    assert "数据点不足" in message
    assert str(MIN_CHART_DATA_POINTS) in message, "报错必须写明要求的点数（可追溯）"


def test_insufficient_points_rejected_by_writer_too():
    """pptx 分支（原生 chart）走**同一条**闸门 —— 两条路径不得行为不一致。

    实测依据：`python-pptx` 的 `add_chart()` 对 1 个数据点**照建不误**
    （本测试下方有断言），所以这道闸门不能省。

    这里用一个"被访问就爆炸"的假 slide：闸门若在**任何渲染动作之前**生效，
    就永远不会碰到它 —— 这同时证明了"拒绝是前置的"，而不是建完图再回滚。
    """
    class ExplodingSlide:
        @property
        def shapes(self):  # pragma: no cover - 一旦被访问就说明闸门顺序错了
            raise AssertionError("闸门必须在触碰 shapes 之前就拒绝")

    forged = _forged_chart((10.0,))
    with pytest.raises(chart_mod.ChartRenderError):
        writer._add_chart(ExplodingSlide(), forged, (0, 0, 1, 1))

    # 负对照：python-pptx 自己**不会**拦 1 个数据点（所以这道闸门是必需的）
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE

    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    data = CategoryChartData()
    data.categories = ["只有一个季度"]
    data.add_series("营业收入", (2610.0,))
    frame = slide.shapes.add_chart(
        XL_CHART_TYPE.COLUMN_CLUSTERED, 0, 0, 914400, 914400, data
    )
    assert frame.has_chart, (
        "python-pptx 对 1 个数据点照建不误 —— 若无本模块的闸门，残缺图表就会进产物"
    )


def test_min_points_threshold_comes_from_config(monkeypatch):
    """阈值必须从 `config` 读，**不得硬编码**（宪法 3.1 单一真相源）。

    做法：把 chart 模块里的常量改成 5，断言 4 个点的新数据也被拒 ——
    如果实现里写死了 3，这个测试会失败。
    """
    assert chart_mod.MIN_CHART_DATA_POINTS == MIN_CHART_DATA_POINTS

    monkeypatch.setattr(chart_mod, "MIN_CHART_DATA_POINTS", 5)
    four_points = _forged_chart((1.0, 2.0, 3.0, 4.0))
    with pytest.raises(chart_mod.ChartRenderError):
        chart_mod.render_svg(four_points)


@pytest.mark.parametrize("chart_type", ["bar", "line", "pie"])
def test_svg_is_real_vector_with_cjk_labels(chart_type: str):
    """SVG 必须是**矢量文本**（不是把字符串塞进注释），且带 CJK 字体栈。

    负对照：断言标签真的出现在 `<text>` 节点之内 —— 一个"只把标题写进
    `<!-- -->`"的假实现过不了。
    """
    content = ChartContent(
        chart_type=chart_type,
        series=(SeriesContent("营业收入", (2610.0, 3080.0, 3340.0)),),
        title="各季度营业收入",
        categories=("一季度", "二季度", "三季度"),
    )
    svg = chart_mod.render_svg(content)

    assert svg.startswith("<svg ") and svg.rstrip().endswith("</svg>")
    assert "font-family" in svg, "必须显式声明字体栈，否则中文回退成方框"
    assert "Noto Sans CJK SC" in svg, "字体栈里必须有中文字体"

    texts = re.findall(r"<text[^>]*>(.*?)</text>", svg)
    assert texts, "必须存在 <text> 节点"
    assert any("各季度营业收入" == t for t in texts), "标题必须是一个 <text> 节点"
    assert any("一季度" in t for t in texts), "类别标签必须是 <text> 节点"
    # 数据值也必须可见（旧项目"看完不知道数是多少"）。
    # bar/line 的 y 轴刻度由 `_nice_range` 生成（0~1.25 这类"好看"的档位），
    # 因此断言"最高刻度 ≥ 数据最大值"而不是断言某个具体数字 —— 后者会锁死刻度算法。
    if chart_type != "pie":
        ticks = [float(t) for t in texts if re.fullmatch(r"-?\d+(\.\d+)?", t)]
        assert ticks, "必须画出数值刻度"
        assert max(ticks) >= 3340.0, f"刻度必须覆盖到最大数据值：{ticks}"
    else:
        assert any("%" in t for t in texts), "饼图必须显示占比"


def test_svg_geometry_does_not_overflow():
    """几何在生成时就裁定：文本与绘图区都不得越出画布（FR-015 的不越界要求）。"""
    for chart_type in ("bar", "line", "pie"):
        content = ChartContent(
            chart_type=chart_type,
            series=(SeriesContent(
                "一个相当长的系列名称用于测试边界", (1.0, 2.0, 3.0, 4.0, 5.0)),),
            title="这是一个比较长的图表标题，用于检验是否会溢出画布边界",
            categories=tuple(f"很长的类别名称{i}" for i in range(5)),
        )
        canvas = chart_mod._Canvas(width=chart_mod.DEFAULT_WIDTH,
                                   height=chart_mod.DEFAULT_HEIGHT)
        builder = {"bar": chart_mod._render_bar, "line": chart_mod._render_line,
                   "pie": chart_mod._render_pie}[chart_type]
        builder(content, canvas)
        geometry = canvas.geometry()

        assert not geometry.overflows(canvas.width, canvas.height), (
            f"{chart_type} 溢出画布：{geometry}"
        )
        # 负对照：把画布缩到一半，同一份几何**应当**判定溢出
        assert geometry.overflows(canvas.width / 2, canvas.height / 2), (
            "overflow 判定本身必须有效（缩小画布应能判出溢出）"
        )


def test_pie_with_multiple_series_is_rejected():
    """饼图多系列必须报错 —— 静默丢弃系列会得出错误的占比结论。"""
    multi = SimpleNamespace(
        chart_type="pie",
        title="构成",
        categories=("甲", "乙", "丙"),
        series=[
            SimpleNamespace(name="系列一", values=(1.0, 2.0, 3.0)),
            SimpleNamespace(name="系列二", values=(3.0, 2.0, 1.0)),
        ],
    )
    with pytest.raises(chart_mod.ChartRenderError) as excinfo:
        chart_mod.render_svg(multi)
    assert "饼图" in str(excinfo.value)

    # 负对照：丢弃第二个系列会"成功"——那正是被拒绝的错误行为
    dropped = SimpleNamespace(
        chart_type="pie", title="构成", categories=("甲", "乙", "丙"),
        series=[multi.series[0]],
    )
    assert "<svg" in chart_mod.render_svg(dropped), "丢弃系列后能出图 —— 所以必须显式拒绝"


def test_chart_in_deck_is_a_real_chart_object(rendered):
    """deck 里的图表页必须是**真 chart 对象**，不是图片、不是文字描述。"""
    from pptx import Presentation

    presentation = Presentation(str(rendered.pptx_path))
    chart_shapes = [
        shape for slide in presentation.slides for shape in slide.shapes
        if shape.has_chart
    ]
    assert len(chart_shapes) == 1, "样例里恰有一页图表"

    chart = chart_shapes[0].chart
    series = chart.plots[0].series[0]
    assert series.name == "营业收入"
    assert [float(v) for v in series.values] == [2610.0, 3080.0, 3340.0, 3370.0]
    assert [str(c) for c in chart.plots[0].categories] == [
        "一季度", "二季度", "三季度", "四季度"
    ]
    # 图片形状数为 0：不得用截图代替图形
    assert not any(shape.shape_type is not None and "PICTURE" in str(shape.shape_type)
                   for slide in presentation.slides for shape in slide.shapes)


# ---------------------------------------------------------------------------
# 版式由确定性代码裁定
# ---------------------------------------------------------------------------


def test_cover_layout_has_no_body_region(rendered, tmp_path: Path):
    """封面页**不含正文区域**；内容页含 —— 版式由代码裁定，不是模型说了算。

    负对照：把同一份内容按 `content` 渲染，正文区域就出现了 ——
    于是本测试的断言在"缺陷版版式裁定"上确实会失败。
    """
    cover_boxes = _shape_boxes(rendered.pptx_path, 0)
    cover_region = writer.LAYOUTS["cover"]
    body_region = cover_region.box(writer.REGION_BODY) if writer.REGION_BODY in cover_region.geometry else None
    assert body_region is None, "cover 版式定义里就不该有 body 区域"
    assert writer.REGION_BODY not in writer.LAYOUT_REGIONS["cover"]
    assert writer.REGION_BODY in writer.LAYOUT_REGIONS["title_body"]

    content_slide = _sample_deck().slides[1]
    content_body = writer.LAYOUTS["title_body"].box(writer.REGION_BODY)
    assert not _has_box_at(cover_boxes, content_body), "封面上不得出现正文框"

    # --- 缺陷版本重建：同一份内容按 content 版式渲染 ---
    defect = writer.render_deck(
        DeckContent(title="d", slides=(SlideContent(
            slide_kind="content",
            title=content_slide.title,
            paragraph=content_slide.paragraph,
            bullets=content_slide.bullets,
        ),)),
        tmp_path / "defect_layout.pptx",
    )
    defect_boxes = _shape_boxes(defect.pptx_path, 0)
    assert _has_box_at(defect_boxes, content_body), (
        "缺陷版本（把封面当正文页）会出现正文框 —— 证明该断言能分辨版式"
    )


def test_cover_receives_cover_layout_even_with_bullets(tmp_path: Path):
    """模型在封面页塞了要点时，版式**仍是 cover**（内容进副标题区，不丢）。"""
    deck = DeckContent(title="x", slides=(SlideContent(
        slide_kind="cover",
        title="年度报告",
        bullets=("要点一：内容不会被丢弃",),
    ),))
    result = writer.render_deck(deck, tmp_path / "cover_bullets.pptx")
    assert result.layouts == ("cover",)

    views = writer.read_deck_views(result.pptx_path)
    assert views[0].kind == "cover"
    assert any("要点一" in p for p in views[0].paragraphs), "封面上的要点不得被丢弃"
    assert not _has_box_at(_shape_boxes(result.pptx_path, 0),
                           writer.LAYOUTS["title_body"].box(writer.REGION_BODY))


def test_layout_is_decided_by_content_shape_for_content_pages():
    """`content` 页带表格/图表数据时升到对应版式（模型常这么输出）。"""
    table = TableContent(header=("a", "b"), rows=(("1", "2"),))
    chart = ChartContent(
        chart_type="bar",
        series=(SeriesContent("s", (1.0, 2.0, 3.0)),),
    )
    cases = {
        "cover": "cover",
        "section": "section",
        "closing": "closing",
    }
    for kind, expected in cases.items():
        assert writer.decide_layout(
            SlideContent(slide_kind=kind, title="t")
        ).name == expected

    assert writer.decide_layout(
        SlideContent(slide_kind="content", title="t", table=table)
    ).name == "title_table"
    assert writer.decide_layout(
        SlideContent(slide_kind="content", title="t", chart=chart)
    ).name == "title_chart"
    assert writer.decide_layout(
        SlideContent(slide_kind="content", title="t", bullets=("x",))
    ).name == "title_body"

    # 缺陷版本重建：完全听模型自称的页型（"content" 就叫 title_body）
    def defective_layout(slide: SlideContent) -> str:
        return writer.SLIDE_KIND_LAYOUT[slide.slide_kind]

    assert defective_layout(
        SlideContent(slide_kind="content", title="t", table=table)
    ) == "title_body", "缺陷版本会把表格页当普通正文页 —— 表格于是无处安放"


def test_layout_name_is_recorded_in_artifact(rendered):
    """产物自证版式：`cSld@name` 记录了「页型/版式」。"""
    from pptx import Presentation

    presentation = Presentation(str(rendered.pptx_path))
    names = [slide._element.cSld.get("name") for slide in presentation.slides]
    assert names == [
        "cover/cover",
        "content/title_body",
        "table/title_table",
        "chart/title_chart",
        "content/title_body",
        "closing/closing",
    ]
    kinds = [writer.decode_csld_name(n) for n in names]
    assert kinds[0] == ("cover", "cover")
    # 未标记的产物不得被猜成任何页型（fail-closed）
    assert writer.decode_csld_name(None) == ("", "")


# ---------------------------------------------------------------------------
# FR-015 · 回读
# ---------------------------------------------------------------------------


def test_slide_size_is_16_9(rendered):
    """必须显式设成 16:9（13.333×7.5）。默认 4:3 会在宽屏上留黑边。"""
    from pptx import Presentation

    presentation = Presentation(str(rendered.pptx_path))
    assert abs(presentation.slide_width / 914400 - 13.333) < 0.01
    assert abs(presentation.slide_height / 914400 - 7.5) < 0.01

    # 负对照：python-pptx 的默认是 4:3 —— 不显式设置就会是这个值
    default_width = Presentation().slide_width / 914400
    assert abs(default_width - 10.0) < 0.01, "默认 10 英寸宽 = 4:3，正是要避免的"


def test_both_readback_paths_agree(rendered):
    """对象回读与 XML 原文回读必须看到**完全相同**的内容。

    这是"写入器没有偷偷藏东西"的证明：任何只在内存对象里、没落进
    `slideN.xml` 的内容都会让两条路径不一致。
    """
    object_views = writer.read_deck_views(rendered.pptx_path)
    xml_views = writer.read_slide_xml_views(rendered.pptx_path)

    assert len(object_views) == len(xml_views) == 6
    for obj, xml in zip(object_views, xml_views):
        assert (obj.kind, obj.title, obj.paragraphs) == (
            xml.kind, xml.title, xml.paragraphs
        ), f"第{obj.index + 1}页两条回读路径不一致"

    # 负对照：故意往"不会渲染"的属性里塞内容，XML 路径**不应**看到它
    from pptx import Presentation
    from pptx.util import Inches
    import shutil
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        sneaky = Path(tmp) / "sneaky.pptx"
        shutil.copy(rendered.pptx_path, sneaky)
        presentation = Presentation(str(sneaky))
        box = presentation.slides[1].shapes.add_textbox(
            Inches(0.6), Inches(1.6), Inches(4), Inches(1)
        )
        box.name = "隐藏内容不会渲染的占位符 [您的姓名]"
        presentation.save(str(sneaky))

        xml_text = "\n".join(
            p for v in writer.read_slide_xml_views(sneaky) for p in v.paragraphs
        )
        assert "[您的姓名]" not in xml_text, (
            "只写在 name 属性里的内容不会被渲染，门禁也不该看到它"
        )


def test_title_is_separately_identified(rendered):
    """标题与正文在回读时是分开的（`content_amount` 不计标题的正文量）。"""
    views = writer.read_deck_views(rendered.pptx_path)
    assert views[1].title == "本年度核心结论"
    assert all("本年度核心结论" != p for p in views[1].paragraphs), (
        "标题不得同时混进正文段落，否则字数会被数两遍"
    )
    # 负对照：假如把标题也算进正文，它会被数两遍 —— 这里证明分离是有意义的
    assert views[1].title not in views[1].paragraphs


def test_pages_are_read_back_by_gates(rendered):
    """**往返测试**：产物回读 → 喂 `gates/placeholder` 与 `gates/content_amount`。

    这证明产物是"可被门禁判定的"，而不是"写着好看却读不回来"。
    关键断言是**不得为 `not_checked`** —— 那是 fail-closed 的"读不出来"信号。
    """
    views = [view.to_view() for view in writer.read_deck_views(rendered.pptx_path)]

    placeholder_result = placeholder.check(views)
    assert placeholder_result["name"] == "placeholder_text"
    assert placeholder_result["status"] in ("pass", "fail", "not_checked")
    assert placeholder_result["status"] != "not_checked", (
        f"产物必须能被门禁解析：{placeholder_result['detail']}"
    )
    assert placeholder_result["status"] == "pass", placeholder_result["detail"]

    amount_result = content_amount.check(views)
    assert amount_result["name"] == "content_amount"
    assert amount_result["status"] != "not_checked", (
        f"产物必须能被门禁解析：{amount_result['detail']}"
    )
    assert amount_result["status"] == "pass", amount_result["detail"]

    # 同一份内容走"预期视图"（不经产物）应当得到同样的结论 —— 内容没有在写入时变形
    expected = writer.deck_to_render_views(_sample_deck())
    assert len(expected) == len(views)
    assert [v["kind"] for v in expected] == [v["kind"] for v in views]
    for exp, got in zip(expected, views):
        assert exp["title"] == got["title"]
        # 正文会被**折行**（一行一个段落），所以不能按字段逐个比对；
        # 正确做法是把两侧都归一化（去空白、去 Markdown 标记）后做包含判断 ——
        # 这样既容忍折行与样式，又能抓出真正的丢字。
        artifact_text = _normalize_for_compare("".join(got["paragraphs"]))
        for field in exp["paragraphs"]:
            needle = _normalize_for_compare(field)
            assert needle in artifact_text, (
                f"模型给的正文内容在产物里丢失：{field[:40]}…"
            )


def test_bracket_placeholder_is_written_verbatim_and_caught_by_gate(tmp_path: Path):
    """未填充的方括号模板**原样写入**，由门禁拦截 —— 写入器不得替模型"洗干净"。

    负对照：重建"顺手删掉占位符"的缺陷做法，断言它在同一份输入上
    **让门禁从 fail 变成 pass** —— 那正是"掩盖模型缺陷"（宪法「不得静默修补」）。
    """
    deck = DeckContent(title="x", slides=(SlideContent(
        slide_kind="content",
        title="合作邀请函",
        paragraph=(
            "本次活动由 [公司名称] 主办，请联系 [您的姓名] 获取详细安排，"
            "我们会尽快回复您的咨询并安排后续对接事宜。"
        ),
    ),))

    result = writer.render_deck(deck, tmp_path / "placeholder.pptx")
    xml = _all_xml_text(result.pptx_path)
    assert "[公司名称]" in xml, "占位符必须原样写入产物（不得删除、不得替换）"
    assert "[您的姓名]" in xml
    assert "[公司名称]" in _rendered_text(result.pptx_path), (
        "占位符必须在**渲染文本**里（不是只藏在某个属性中）"
    )

    views = [v.to_view() for v in writer.read_deck_views(result.pptx_path)]
    gate = placeholder.check(views)
    assert gate["status"] == "fail", f"占位符必须被门禁拦下：{gate['detail']}"

    # --- 缺陷版本重建：写入器自己把方括号模板删掉 ---
    scrubbed = re.sub(r"\[[^\]]*\]", "", deck.slides[0].paragraph)
    scrubbed_views = [{
        "kind": "content",
        "title": "合作邀请函",
        "paragraphs": [scrubbed],
    }]
    defect_gate = placeholder.check(scrubbed_views)
    assert defect_gate["status"] == "pass", (
        "删掉占位符后门禁会通过 —— 这就是『静默修补』如何掩盖模型缺陷"
    )


# ---------------------------------------------------------------------------
# 不丢内容 / 不越界
# ---------------------------------------------------------------------------


def test_wrapping_never_loses_characters():
    """折行在**任意字号/任意宽度**下都不得吞字（内容完整性是硬要求）。

    这个不变量值得单独立测试，因为它在开发中真的被打破过一次：
    `_wrap_runs` 里"回退到标点断点"时误把宽度切片已取出的剩余部分丢掉，
    结果一段 103 字的正文只有 59 字落进产物 —— **静默丢字**（违反宪法 6.3）。

    唯一允许的差异是"折行处的空白被丢弃"（`英文 词汇` 在空格处断行，
    行尾空格不渲染），因此比对时抹掉空白再看。
    """
    samples = [
        "**加粗**与普通文本混排，中文标点、English words 与 123 数字混合。",
        "一段没有任何标点的超长中文文本" * 8,
        "a" * 300,
        "*斜体* **粗体** `code` 混合 **未闭合",
        "多个   空格   与\t制表符混排，测试断行处的空白处理。" + "**重点**：" + "收入",
        "**重点**：收入 1.24 亿元（+18.4%），毛利率 42.1%。",
    ]

    def strip_ws(text: str) -> str:
        return text.replace(" ", "").replace("\t", "")

    checked = 0
    for sample in samples:
        target = "".join(run.text for run in writer._parse_inline(sample))
        for size in (9.0, 12.0, 14.0, 18.0, 44.0):
            for width in (1.5, 4.0, 8.0, 12.133):
                lines = writer._wrap_runs(writer._parse_inline(sample), size, width)
                produced = "".join(run.text for line in lines for run in line)
                assert strip_ws(produced) == strip_ws(target), (
                    f"折行丢字：size={size} width={width} "
                    f"{target!r} → {produced!r}"
                )
                checked += 1
    assert checked == len(samples) * 20

    # --- 缺陷版本重建：丢掉"宽度切片后的剩余部分"（本次真实踩过的坑） ---
    def defective_wrap(runs, font_pt, box_width_in):
        limit = box_width_in * 72.0
        head, rest, width = writer._slice_runs(runs, limit, font_pt)
        preferred = writer._prefer_break(head, font_pt, limit)
        if preferred is not None:
            head, rest = preferred  # 缺陷：rest 被覆盖，尾部内容消失
        return [head]

    sample = samples[0]
    target = "".join(r.text for r in writer._parse_inline(sample))
    defect_out = "".join(
        r.text for line in defective_wrap(writer._parse_inline(sample), 14.0, 2.0)
        for r in line
    )
    assert strip_ws(defect_out) != strip_ws(target), (
        "缺陷版本本应丢字 —— 若这里相等，说明缺陷注入失效，本测试失去分辨力"
    )


# ---------------------------------------------------------------------------
# T118-A：折行不得把**数字 token** 切成两半
# ---------------------------------------------------------------------------

#: 真实产物里被腰斩的那条原文（`eval-agr6_015-pptx-035`，slide1）。
#:
#: ⚠️ **出处**：产物 `ppt/slides/slide1.xml` 里它是**两段**
#: （`…387.60万元127.` + `04万元`），此处把两段**接回**成模型原本给的那一条。
#: **接回的依据**是"折行不丢字"这条不变量（`test_wrapping_never_loses_characters`
#: 锁着它）；且 slide3 里有同一数字的**完整**形态可交叉核对。
_T118_TRUNCATED_TEXT = (
    "数据统一口径：来源A东河5000亩2290吨573.30万元286.40万元；"
    "来源B西坡4100亩1844.5吨1680吨458.64万元198.30万元；"
    "来源C南湾3300亩1572吨1420吨387.60万元127.04万元"
)


#: 测试**自己**的"数字 token"判据（不复用被测实现的 regex ——
#: 否则实现里的判据漏洞会同时让测试失明，R-76 同族）。
#:
#: ★★**只含数字与小数点/千分位，不含单位** —— 这是**实测**出来的正确口径：
#: ```
#: provenance._NUMBER_RE = \d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?
#:   '1,234,567.89元'  → ['1,234,567.89']     ★单位本来就不在 token 里
#:   '1,234,567.89 元' → ['1,234,567.89']     ★空格也一样
#: ```
#: **⇒ 把"数字"与"空格分隔的单位"断到两行【无害】**（token 仍是 `1,234,567.89`）；
#: **只有把数字本体切开才有害**（`127.04` → `127` + `04`，两个都不在材料里）。
#: **⇒ 判据必须落在"数字本体是否被切开"上**，否则会把无害的断行误报成缺陷（R-55）。
_TEST_NUMBER_RE = re.compile(r"\d[\d.,，]*")


def _straddling_number(previous: str, following: str) -> str | None:
    """跨行边界的**完整**数字 token；没有 ⇒ `None`（断在数字之外，合法）。

    ⚠️ **必须取完整 token，不能只取边界附近的一段。**
    我第一版把 `previous + following` 丢给 `re.search`，它返回的是
    **边界之后的碎片**（`1,234,567.89` 被断成 `,` + `567.8…` 时只拿到 `567.8`），
    于是把"整 token 宽 290pt > 行宽 144pt 的**不得已**硬切"误判成"本可避免"。
    **⇒ 这是我的探针缺陷，不是产物缺陷**（R-25：变红的原因必须核对）。
    """
    combined = previous + following
    boundary = len(previous)
    for match in _TEST_NUMBER_RE.finditer(combined):
        if match.start() < boundary < match.end():
            return match.group(0)
    return None


def _number_split_offences(lines: list[str]) -> list[tuple[str, str, str]]:
    """找出"在数字 token **内部**断行"的相邻行对。

    返回 `[(完整 token, 上一行尾, 下一行头)]`。
    """
    offences: list[tuple[str, str, str]] = []
    for index, line in enumerate(lines[:-1]):
        stripped = line.rstrip()
        following = lines[index + 1].lstrip()
        if not stripped or not following:
            continue
        token = _straddling_number(stripped, following)
        if token is not None:
            offences.append((token, stripped[-12:], following[:12]))
    return offences


def test_decimal_point_is_never_a_line_break(tmp_path: Path):
    """★T118-A 核心：含 `127.04万元` 的正文，渲染**回读**后不得在数字内部断开。

    ## 缺陷来源（Lead 实测，本测试锁住它）

    `_prefer_break` 的 `_BREAK_CHARS` 里含 `.`，于是 `127.04万元` 被断成
    `127.` + `04万元`；回读后 `provenance` 门禁切成 `127` 与 `04万元`
    两个 token，**两个都不在材料里** ⇒ 报「无法溯源」。
    **实测影响面**：38 处腰斩；单变量实验下 **10/35 次 provenance 失败纯由它造成**
    （R-118：缺陷在我们自己的装置里，却被读成被测对象的属性）。

    ## ⚠️ 为什么必须断言"确实发生了折行"

    若正文根本没折行，本测试会**因为分母为零而通过**（R-32）。
    故此处先断言回读出的段落数 > 1，再查数字完整性。
    """
    deck = DeckContent(
        title="数据说明",
        slides=(
            SlideContent(
                slide_kind="content",
                title="数据统一口径",
                paragraph=_T118_TRUNCATED_TEXT,
            ),
        ),
    )
    result = writer.render_deck(deck, tmp_path / "numbers.pptx")
    view = writer.read_deck_views(result.pptx_path)[0]

    # ★分母不为零：必须真的折了行，否则下面的断言没有意义
    assert len(view.paragraphs) > 1, (
        f"正文没有折行（{len(view.paragraphs)} 段）⇒ 本测试失去分辨力，"
        f"请调小字号或加长正文：{view.paragraphs!r}"
    )

    # ★核心 1：`127.04万元` 必须完整落在**某一个**段里（不得跨段）
    holding = [p for p in view.paragraphs if "127.04万元" in p]
    assert holding, (
        "★`127.04万元` 被切开了 —— 回读后的段落里没有任何一段含完整数字：\n  "
        + "\n  ".join(repr(p) for p in view.paragraphs)
    )
    assert len(holding) == 1, "同一个数字出现在多个段落里（重复渲染）"

    # ★核心 2：不得出现"段尾 `数字.` + 下段以数字开头"
    offences = _number_split_offences(view.paragraphs)
    assert offences == [], (
        "★折行在数字内部断开（小数点被当成句末断点）：\n  "
        + "\n  ".join(f"token={t!r} …{a!r} | {b!r}…" for t, a, b in offences)
    )

    # ★核心 3：其余数字也必须完整（不只盯一个）
    joined = "".join(view.paragraphs)
    for token in ("387.60万元", "127.04万元", "573.30万元", "1844.5吨", "3300亩"):
        assert token in joined, f"{token} 在回读文本里不完整"


def test_no_number_token_is_ever_split_by_wrapping():
    """★T118-A 不变量：**任意字号 × 任意宽度**下，折行都不在数字内部断开。

    与 `test_wrapping_never_loses_characters` 互补：
    - 那条守**字符不丢**（内容完整性）；
    - 本条守**数字不被腰斩**（可溯源性的前提）。

    ⚠️ **允许的唯一例外**：数字 token **自身就宽于整行**时无法整体换行 ⇒
    保持硬切（"放不下时不裁字、由 render 门禁报告"的既有行为，不得改变）。
    本测试**显式排除**该情形，而不是把它当通过。
    """
    samples = [
        _T118_TRUNCATED_TEXT,
        "总投入 1,234,567.89 元，其中 1，234 万元来自补贴。",
        "编号1270与1271与1272连续出现" * 6,
        "**加粗127.04万元**与普通387.60万元混排" * 5,
        "收入 1.24 亿元（+18.4%），毛利率 42.1%。",
    ]

    avoidable: list[tuple] = []
    unavoidable = 0
    checked = 0
    for sample in samples:
        for size in (9.0, 12.0, 14.0, 18.0, 44.0):
            for width in (2.0, 4.0, 6.0, 8.0, 12.133):
                lines = [
                    "".join(run.text for run in line)
                    for line in writer._wrap_runs(
                        writer._parse_inline(sample), size, width
                    )
                ]
                checked += 1
                for token, previous, following in _number_split_offences(lines):
                    # 判断这次断开是否"不得已"：**完整 token** 自身是否已宽于整行
                    if writer._text_width_pt(token, size) > width * 72.0:
                        unavoidable += 1
                    else:
                        avoidable.append((size, width, token, previous, following))

    assert checked == len(samples) * 25
    assert avoidable == [], (
        "★折行把**本可整体换行**的数字切开了：\n  "
        + "\n  ".join(
            f"font={s} width={w} token={t!r} …{a!r} | {b!r}…"
            for s, w, t, a, b in avoidable[:10]
        )
    )
    # ★分母不为零：上面确实遇到过"token 自身放不下"的情形 ⇒ 排除逻辑是活的
    assert unavoidable > 0, (
        "扫描没有遇到任何『token 自身超过行宽』的情形 —— "
        "本轮的非空断言可能失去分辨力，请复核样本与字号"
    )


def test_negative_control_reconstructing_the_old_break_rule_splits_the_number():
    """★负对照（测试内重建缺陷版本，**不改源码**，R-26）：证明上面两条有分辨力。

    ## ★★必须同时关掉**两层**保护（这是我第一版踩到的坑）

    本修复有两层，**互相独立**：
    1. `_slice_runs` 的**硬切点前移**（把整 token 推到下一行）；
    2. `_prefer_break` 的**跳过数字内部断点**。

    **我第一版只重建了第 2 层（旧的 `_prefer_break`），仍然调用【修好后】的
    `_slice_runs`** ⇒ 第 1 层已经把 token 整体推走了，`_prefer_break` 根本
    看不到可切的地方 ⇒ **缺陷版本"竟然没腰斩"**，负对照变红。

    ⚠️ **这正是一个"负对照发现了自己的缺陷"的实例**：
    若我当时把那条断言删掉或放宽，就会得出"缺陷版本不复现 ⇒ 我的修复没必要"的
    **反向错误结论**。**⇒ 缺陷版本必须复刻【修复前的完整实现】，不是只关掉一层。**
    """
    def defective_slice_runs(runs, limit, font_pt):
        """复刻**修复前**的 `_slice_runs`：按宽度硬切，**不做数字保护**。"""
        taken: list = []
        used = 0.0
        for index, run in enumerate(runs):
            taken_chars: list[str] = []
            for pos, char in enumerate(run.text):
                width = writer._char_width_em(char) * font_pt
                if used + width > limit and (taken or taken_chars):
                    remaining_text = run.text[pos:]
                    rest = list(runs[index + 1:])
                    if remaining_text:
                        rest.insert(0, writer.InlineRun(
                            remaining_text, bold=run.bold,
                            italic=run.italic, code=run.code))
                    if taken_chars:
                        taken.append(writer.InlineRun(
                            "".join(taken_chars), bold=run.bold,
                            italic=run.italic, code=run.code))
                    return tuple(taken), tuple(rest), used
                taken_chars.append(char)
                used += width
            if taken_chars:
                taken.append(writer.InlineRun(
                    "".join(taken_chars), bold=run.bold,
                    italic=run.italic, code=run.code))
        return tuple(taken), (), used

    def defective_prefer_break(runs, font_pt, limit):
        """复刻**修复前**的 `_prefer_break`：不做任何数字保护。"""
        positions = [
            (ri, ci)
            for ri, run in enumerate(runs)
            for ci, char in enumerate(run.text)
            if char in writer._BREAK_CHARS
        ]
        for ri, ci in reversed(positions):
            head = list(runs[:ri])
            head_text = runs[ri].text[: ci + 1]
            if head_text.strip():
                head.append(
                    writer.InlineRun(head_text, bold=runs[ri].bold,
                                     italic=runs[ri].italic, code=runs[ri].code)
                )
            tail_text = runs[ri].text[ci + 1:]
            tail = []
            if tail_text:
                tail.append(
                    writer.InlineRun(tail_text, bold=runs[ri].bold,
                                     italic=runs[ri].italic, code=runs[ri].code)
                )
            tail.extend(runs[ri + 1:])
            if not tail:
                return None
            return tuple(head), tuple(tail)
        return None

    def defective_wrap(runs, font_pt, box_width_in):
        limit = box_width_in * 72.0
        lines = []
        remaining = runs
        while remaining:
            head, rest, _ = defective_slice_runs(remaining, limit, font_pt)
            if not rest:
                lines.append(head)
                break
            preferred = defective_prefer_break(head, font_pt, limit)
            if preferred is not None:
                head, tail = preferred
                rest = tail + rest
            lines.append(head)
            remaining = rest
        return lines

    runs = writer._parse_inline(_T118_TRUNCATED_TEXT)
    reproduced = []
    for size, width in ((12.0, 12.133), (9.0, 10.0), (18.0, 8.31), (14.0, 6.0)):
        lines = [
            "".join(run.text for run in line)
            for line in defective_wrap(runs, size, width)
        ]
        offences = _number_split_offences(lines)
        if offences:
            reproduced.append((size, width, offences))

    assert reproduced, (
        "★缺陷版本竟然没有腰斩（两层保护都关掉了）⇒ 缺陷注入失效，"
        "上面两条测试的通过不可信"
    )
    # ★并断言复刻出的缺陷形态与**真实产物**一致（R-76：结论要在真实对象上复现）
    #
    # ⚠️ **此处【不得】硬编码某个字面**（如 `"127"`）—— 那会让本断言"换一条原文即失效"：
    #    装置看起来在核对"与真实产物一致"，实际只核对"与这条原文一致"（R-79 家族）。
    #    我的 scratch 脚本曾用 `first + "04万元"` 硬拼后缀，被 Lead 登记为
    #    "结论对、装置脆"（`tasks.md:844`）。
    #
    # ★正确口径：**从这条原文自己推出**应有的腰斩形态（参数化，换原文仍成立）：
    #    `_number_split_offences` 返回的 `token` 是**被腰斩的那个完整小数**
    #    （例如原文 `127.04万元` 被断成 `127.` + `04万元` ⇒ token 是 `127.04`）。
    #    ⇒ 断言"复刻出的 token 就是本条原文里的小数"，而不是硬编码 `"127"`。
    expected_decimals = {
        token for token in _TEST_NUMBER_RE.findall(_T118_TRUNCATED_TEXT) if "." in token
    }
    assert expected_decimals, "★前提不成立：本条原文里没有小数 ⇒ 腰斩形态无从谈起（R-41）"
    shapes = {token for _, _, offs in reproduced for token, _, _ in offs}
    assert shapes & expected_decimals, (
        f"复刻出的腰斩形态与**本条原文**的小数不一致 —— 本断言由原文参数化推出，"
        f"不应硬编码某个字面：\n"
        f"  原文里的小数     = {sorted(expected_decimals)}\n"
        f"  实际复刻出的 token = {sorted(shapes)}"
    )


def test_every_model_field_reaches_the_artifact(rendered):
    """模型给的每一条文本都要出现在产物里（**不静默丢弃**）。"""
    views = writer.read_deck_views(rendered.pptx_path)
    for slide_content, view in zip(_sample_deck().slides, views):
        expected = set(slide_content.body_fields())
        actual = set(view.paragraphs)
        missing = expected - actual
        # 表格说明/图题会在产物侧以略作折行的形式出现，故按"是否包含"再核一轮
        missing = {
            m for m in missing
            if not any(m.replace(" ", "") in a.replace(" ", "") or
                       a.replace(" ", "") in m.replace(" ", "") for a in actual)
        }
        assert not missing, f"第{view.index + 1}页丢失内容：{missing}"


def test_text_boxes_stay_inside_the_slide(rendered):
    """所有形状都必须落在页面内（FR-015：文字不得越界）。"""
    from pptx import Presentation

    presentation = Presentation(str(rendered.pptx_path))
    width = presentation.slide_width
    height = presentation.slide_height
    for index, slide in enumerate(presentation.slides):
        for shape in slide.shapes:
            assert shape.left >= 0, f"第{index + 1}页 {shape.name} 左边界越界"
            assert shape.top >= 0, f"第{index + 1}页 {shape.name} 上边界越界"
            assert shape.left + shape.width <= width + 1000, (
                f"第{index + 1}页 {shape.name} 右边界越界"
            )
            assert shape.top + shape.height <= height + 1000, (
                f"第{index + 1}页 {shape.name} 下边界越界"
            )


def test_overlapping_text_boxes_are_avoided(rendered):
    """文本框之间不得重叠（旧项目最刺眼的缺陷之一）。"""
    from pptx import Presentation

    presentation = Presentation(str(rendered.pptx_path))

    def overlap(a, b) -> bool:
        return not (
            a.left + a.width <= b.left
            or b.left + b.width <= a.left
            or a.top + a.height <= b.top
            or b.top + b.height <= a.top
        )

    for index, slide in enumerate(presentation.slides):
        boxes = [s for s in slide.shapes if s.has_text_frame and s.text_frame.text.strip()]
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                assert not overlap(boxes[i], boxes[j]), (
                    f"第{index + 1}页 {boxes[i].name} 与 {boxes[j].name} 重叠"
                )


def test_ea_font_is_set_for_cjk(rendered):
    """必须显式写 `a:ea` 中文字体，否则中文在不同机器上排版会变。"""
    xml = _slide_xml(rendered.pptx_path, 2)
    assert "<a:ea" in xml, "必须写 a:ea（东亚字体），只写 a:latin 不够"
    assert writer.EA_FONT in xml


def test_speaker_notes_are_written_and_readable(tmp_path: Path):
    """讲者备注要真的写进产物并能回读。

    ⚠️ 本测试的存在理由值得记录：我在实现文档里**曾错误地声称**
    "python-pptx 1.0.2 不能创建 notesSlide part"，据此把备注降级成一条
    `notes_issues` 说明。实测后发现该推断是错的（备注可以正常写入回读），
    于是删除错误声明、改为真正写入。这个测试防止那个错误论断再回来。
    """
    deck = DeckContent(title="x", slides=(
        SlideContent(slide_kind="cover", title="封面", speaker_notes="开场问候语，先介绍议程"),
        SlideContent(slide_kind="closing", title="谢谢"),
    ))
    result = writer.render_deck(deck, tmp_path / "notes.pptx")

    assert result.notes_issues == (), f"备注本应写入成功：{result.notes_issues}"

    from pptx import Presentation

    presentation = Presentation(str(result.pptx_path))
    assert presentation.slides[0].notes_slide.notes_text_frame.text == "开场问候语，先介绍议程"

    # 负对照：不写备注的页不得凭空多出备注内容
    assert presentation.slides[1].notes_slide.notes_text_frame.text.strip() == ""
    # 备注**不得**混进正文（否则门禁会把讲稿字数算成页面内容量）
    assert "开场问候语" not in "".join(
        p for v in writer.read_deck_views(result.pptx_path) for p in v.paragraphs
    )


def test_render_result_reports_layouts_and_size(rendered):
    """渲染结果要如实报告页数、版式序列与文件大小（供上层与报告使用）。"""
    assert rendered.slide_count == 6
    assert rendered.layouts == (
        "cover", "title_body", "title_table", "title_chart", "title_body", "closing"
    )
    assert rendered.size_bytes == rendered.pptx_path.stat().st_size
    assert rendered.size_bytes > 10000, "产物不该是个空壳"


def test_svg_sidecar_is_written_when_requested(tmp_path: Path):
    """要求时图表页额外落一份矢量 SVG（`chart.py` 的完整产物）。"""
    result = writer.render_deck(
        _sample_deck(), tmp_path / "deck.pptx", svg_dir=tmp_path / "svg"
    )
    assert len(result.svg_files) == 1
    svg = result.svg_files[0].read_text(encoding="utf-8")
    assert "<svg" in svg and "font-family" in svg
    assert "各季度营业收入" in svg


def test_no_content_minimum_exemption_matches_config():
    """封面/封底的豁免集合必须与 `config` 一致（判据不得在两处各写一份）。

    ⚠️ **本条测试修过一次「化石断言」**（gate-smith 发现，Lead 裁决，pptx-smith 修改）：

    原第 3 条断言把 **fail-open 当成了规格来锁**：

        # 豁免页在门禁里确实被跳过：只有封面/封底的两页 deck 应通过内容量
        result = content_amount.check([{cover}, {closing}])
        assert result["status"] == "pass"      # ← 缺陷：空壳产物被判"合格"

    只有封面/封底的 deck 是**空壳产物**，按宪法 6.3/6.5 必须 fail-closed
    （当时实测那份 `cover_only.pptx` **全门禁通过 → 可交付**，就是这个 fail-open）。

    它比"缺一条测试"更糟：**它会让修复者变红**，
    而修复者的自然反应是**把缺陷改回去**（"测试要求这样"）。
    gate-smith 已在门禁侧修好（task-18），故这里改为**新语义**：

        豁免 ≠ 整个文档可以没有内容页

    同时补了"不误伤"正例：**只把断言改严**会掩盖反向的过度收紧
    （若有人把门禁改成一律拒绝豁免页，正例会立刻变红）。
    """
    assert writer.LAYOUT_REGIONS["cover"] == ("main_title", "subtitle")
    assert PAGE_KINDS_WITHOUT_CONTENT_MINIMUM == {"cover", "closing"}

    # ① 全部页都被豁免 ⇒ **不是**「全部合格」（分母为 0 时 fail-closed）
    all_exempt = content_amount.check([
        {"kind": "cover", "title": "封面", "paragraphs": []},
        {"kind": "closing", "title": "谢谢", "paragraphs": []},
    ])
    assert all_exempt["status"] == "fail", (
        f"只有封面/封底的空壳产物竟被判合格（fail-open 复现）：{all_exempt}"
    )
    assert "豁免" in all_exempt["detail"], (
        f"失败原因须说清是「全部豁免/分母为 0」，否则无法诊断：{all_exempt['detail']}"
    )

    # ② **不误伤**：豁免页 + 至少一页达标正文 ⇒ 仍须 pass。
    #    正文按**实测计数**写足（门限取自 config，不写字面魔数）。
    body = (
        "本季度合作社各片区产量汇总如下，数据来源于各片区上报的统计表，"
        "经财务与生产部门共同核对，口径统一按亩产与总产量列示，"
        "各单位如有异议请在公示期内提出，逾期视为认可本次核定结果。"
        "本次汇总覆盖全部七个片区，其中三个片区受春季低温影响略有减产，"
        "两个片区因新修水渠而增产明显，其余片区与去年同期基本持平。"
    )
    assert content_amount.count_content_chars(body) >= MIN_CONTENT_CHARS, (
        "夹具自身不达标 —— 那会让本测试因夹具问题变红，无法检验门禁"
    )
    with_real = content_amount.check([
        {"kind": "cover", "title": "封面", "paragraphs": []},
        {"kind": "content", "title": "产量汇总", "paragraphs": [body]},
    ])
    assert with_real["status"] == "pass", (
        f"豁免页 + 达标正文页被误判为不合格（过度收紧）：{with_real}"
    )

    # 负对照：把同样的空内容标成 content，必须被判失败
    defect = content_amount.check([
        {"kind": "content", "title": "正文页", "paragraphs": ["太短"]},
    ])
    assert defect["status"] == "fail"
    assert str(MIN_CONTENT_CHARS) in defect["detail"]


# ---------------------------------------------------------------------------
# 字段分解的**单一语义**（写入器必须用 content.py 的公开分解，不得自立一份）
# ---------------------------------------------------------------------------


def test_writer_field_split_comes_from_content_model():
    """写入器的散文/说明划分必须**取用** `content.py` 的公开分解方法。

    背景（本测试锁的是一类真实缺陷）：写入器若自己判断"哪些是散文、哪些是说明"，
    就会形成 `content.py` 一份语义、`pptx_writer.py` 又一份 —— 门禁按前者读、
    产物按后者写，两边终将不一致。这里用 monkeypatch 把内容模型的方法换成
    可识别的标记值，断言写入器**确实走了公开方法**（若它自立一份，标记不会出现）。
    """
    slide = _sample_deck().slides[3]  # 图表页：prose_fields() 里含图题

    seen: list[str] = []
    original_prose = SlideContent.prose_fields

    def spy_prose(self):
        seen.append("prose_fields")
        return original_prose(self)

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(SlideContent, "prose_fields", spy_prose)
        writer._prose_paragraphs(slide)
    finally:
        monkeypatch.undo()

    assert seen == ["prose_fields"], (
        "写入器没有通过 content.py 的公开分解取散文 —— 语义又被复制了一份"
    )


def test_chart_page_renders_title_and_series_exactly_once(tmp_path: Path):
    """图表页的图题与系列说明**各渲染一次**（不得重复，也不得丢失）。

    图题写在 chart 对象的 `<c:title>` 里，而 `prose_fields()` 把图题算作散文。
    若图表页的引导文本框直接照抄 `prose_fields()`，同一句图题会在一页里出现两遍，
    门禁读到的字段数就比内容模型声明的多 —— 反过来若整段丢掉，内容就少了。
    故此处同时断言"出现"与"只出现一次"。
    """
    slide = _sample_deck().slides[3]
    result = writer.render_deck(
        DeckContent(title="p", slides=(slide,)), tmp_path / "chart_once.pptx"
    )
    fields = writer.read_deck_views(result.pptx_path)[0].paragraphs
    joined = "\n".join(fields)

    title = slide.chart.title
    assert title in joined, "图题丢了 —— 图表页必须能看到图题"
    assert joined.count(title) == 1, f"图题出现了 {joined.count(title)} 次，应为 1 次"

    series_key = "营业收入："
    assert joined.count(series_key) == 1, (
        f"系列说明出现了 {joined.count(series_key)} 次，应为 1 次"
    )

    # 缺陷版本重建：引导区照抄 prose_fields()（含图题）→ 图题出现两次
    naive = "\n".join(
        [line.text for line in writer._fields_to_paragraphs(slide.prose_fields())]
        + list(fields)
    )
    assert naive.count(title) == 2, (
        "缺陷版本本应让图题重复 —— 若这里不是 2，说明本测试失去分辨力"
    )


def test_chart_dedupe_keeps_a_bullet_that_merely_repeats_the_title():
    """剔除"chart 已渲染"的字段时，必须**按份数**剔，不能按集合剔。

    真实场景：模型在图表页写的要点恰好与图题同名（`prose_fields()` 于是给出
    两条字面相同的文本）。图题确实由 chart 对象渲染了一份，该剔一份；
    但那条同名要点**没有被 chart 渲染过**，必须留下。
    若用集合实现（`f not in owned`），一删全删 —— 要点被静默吃掉，
    正是本任务反复强调的"静默丢内容"缺陷。故此处锁定份数语义。
    """
    chart = ChartContent(
        chart_type="bar",
        title="各季度营业收入",
        categories=("一季度", "二季度", "三季度"),
        series=(SeriesContent("营业收入", (2610.0, 3080.0, 3340.0)),),
    )
    slide = SlideContent(
        slide_kind="chart", title="标题", bullets=("各季度营业收入",), chart=chart
    )
    # 内容模型声明了两条同名文本 + 一条系列说明
    assert list(slide.body_fields()).count("各季度营业收入") == 2

    lines = [line.text for line in writer._prose_for_chart_page(slide)]
    assert lines.count("各季度营业收入") == 1, (
        f"同名的正当要点被误删了：引导区实际写出 {lines!r}"
    )

    # 负对照：集合语义（缺陷版本）会把两条同名文本一起删掉
    owned = set(writer._chart_owned_fields(slide))
    defect = [f for f in slide.prose_fields() if f not in owned]
    assert "各季度营业收入" not in defect, (
        "缺陷版本本应连要点一起删 —— 若这里还在，说明本测试失去分辨力"
    )


def test_grid_convention_matches_content_model(tmp_path: Path):
    """表格网格口径必须与 `content.grid_fields()` 一致，不一致就**报错**（fail-closed）。

    `grid_fields()` 是给门禁看的文本视图，分隔符 `" | "` 可能是单元格内容的一部分，
    因此**不能**用它反解单元格（`header=('a | b','c')` 会被反解成 3 列）。
    写入器的做法是各自拼一次再整条比对，本测试锁这个比对真的会拦住漂移。
    """
    slide = SlideContent(
        slide_kind="table",
        title="表",
        paragraph="y" * 130,
        table=TableContent(header=("季度", "收入"), rows=(("Q1", "2610"),)),
    )
    # 正常口径：写入器与模型一致，能正常渲染
    writer.render_deck(DeckContent(title="p", slides=(slide,)), tmp_path / "ok.pptx")

    # 缺陷注入：模型声明的口径被改动（模拟"两处各写一份"漂移）
    forged = SlideContent.from_mapping({
        "slide_kind": "table",
        "title": "表",
        "paragraph": "y" * 130,
        "table": {"header": ["季度", "收入"], "rows": [["Q1", "2610"]]},
    })
    with pytest.raises(writer.PptxWriteError, match="口径"):
        writer._assert_grid_matches_model(forged.table, ("季度/收入", "Q1/2610"))


def test_grid_guard_uses_raw_rows_not_padded_cells():
    """口径守卫必须用**原始** `header`/`rows` 比对，不能用补齐后的 `cells()`。

    `TableContent.cells()` 会把短行补齐到 `width`（写入器要靠它画满网格），
    而 `grid_fields()` 拼的是**未补齐**的原始行。两者在短行上**不相等**：

        rows=(('1',),)  →  cells() 拼出 ' |  | '   而  grid_fields() 是 '1'

    若谁"顺手"把守卫改成拿 `cells()` 比对，短行表格就会**误报口径漂移**、
    正常产物直接写不出来。本测试把这个陷阱钉住。
    """
    short = TableContent(header=("a", "b", "c"), rows=(("1",), ("4", "5", "6")))
    declared = ("a | b | c", "1", "4 | 5 | 6")  # 正是 grid_fields() 的口径

    # 原始行口径：与声明一致，守卫放行
    writer._assert_grid_matches_model(short, declared)

    # 缺陷版本重建：拿补齐后的 cells() 去比对 → 必然不相等（'1 |  | ' != '1'）
    padded = tuple(" | ".join(row) for row in short.cells())
    assert padded != declared, "补齐后的拼接本应与原始行不同 —— 否则本测试失去分辨力"
    with pytest.raises(writer.PptxWriteError, match="口径"):
        writer._assert_grid_matches_model(short, padded)


def test_short_table_rows_are_padded_to_full_width(tmp_path: Path):
    """模型的表格行比表头短时，产物里**仍要画满列数**（短行不得少画格子）。

    这是消费 `cells()` 的理由：补齐规则只在内容模型里实现一份。
    若写入器自己少画格子，产物就会出现缺列的表格 ——
    结构坏掉但看起来"没报错"，属静默缺陷。
    """
    table = TableContent(header=("a", "b", "c"), rows=(("1",), ("4", "5", "6")))
    slide = SlideContent(
        slide_kind="table", title="T", paragraph="x" * 130, table=table
    )
    result = writer.render_deck(
        DeckContent(title="p", slides=(slide,)), tmp_path / "short.pptx"
    )
    xml = _slide_xml(result.pptx_path, 1)
    # 三行（表头 + 两数据行），每行都必须有 3 个 <a:tc>
    assert xml.count("<a:tr ") == 3, f"行数不对：{xml.count('<a:tr ')}"
    assert xml.count("<a:tc>") + xml.count("<a:tc ") == 9, (
        f"单元格总数应为 3×3=9，实际 {xml.count('<a:tc>') + xml.count('<a:tc ')}"
    )


def test_contract_rejects_table_and_chart_on_one_page():
    """**契约层**必须拒绝同页 `table`+`chart`（D-1 的正式收尾）。

    这两条原本是 `xfail(strict=True)` 记录的**静默丢弃缺陷**：写入器
    `if table … elif chart …` 分派，画了表格就永远轮不到图表对象。
    Lead 裁决：**不改版式**，而是在契约层拒绝该组合，让"静默"无处发生。
    约束已在盘上（`model-output.schema.json` 的 `SlideBlock.allOf`），
    故本测试从"记录缺陷"转为"守住契约边界"。
    """
    payload = json.dumps({
        "items": [{
            "checklist_item_id": "1", "kind": "pptx", "title": "T",
            "blocks": [{
                "type": "slide", "slide_kind": "content", "title": "页",
                "table": {"type": "table", "header": ["a"], "rows": [["1"]]},
                "chart": {"type": "chart", "chart_type": "bar",
                          "series": [{"name": "s", "values": [1, 2, 3]}]},
            }],
        }],
    }, ensure_ascii=False)
    with pytest.raises(schema.SchemaContractError):
        schema.loads_model_output(payload)

    # 负对照：同页**只**放表格（合法组合）必须被接受 ——
    # 否则上面那条可能只是"任何一种页都被拒"，失去分辨力。
    ok = json.loads(payload)
    del ok["items"][0]["blocks"][0]["chart"]
    schema.loads_model_output(json.dumps(ok, ensure_ascii=False))


@pytest.mark.parametrize("kind", ["cover", "section", "closing"])
def test_contract_rejects_figures_on_pagetypes_without_body(kind: str):
    """**契约层**必须拒绝 cover/section/closing 带 `table`/`chart`（D-2 的正式收尾）。

    这些页型没有 `body` 区域（`LAYOUT_REGIONS` 已锁定），图形对象无处安放、
    会被静默丢弃。Lead 裁决同样转为契约约束。
    """
    def payload(block_extra: dict) -> str:
        block = {"type": "slide", "slide_kind": kind, "title": "页"}
        block.update(block_extra)
        return json.dumps({"items": [{
            "checklist_item_id": "1", "kind": "pptx", "title": "T", "blocks": [block],
        }]}, ensure_ascii=False)

    with pytest.raises(schema.SchemaContractError):
        schema.loads_model_output(payload(
            {"table": {"type": "table", "header": ["a"], "rows": [["1"]]}}
        ))
    with pytest.raises(schema.SchemaContractError):
        schema.loads_model_output(payload(
            {"chart": {"type": "chart", "chart_type": "bar",
                       "series": [{"name": "s", "values": [1, 2, 3]}]}}
        ))
    # 负对照：这些页型**不带**图形（合法）必须被接受
    schema.loads_model_output(payload({}))


def test_writer_refuses_unrenderable_combinations_instead_of_dropping(tmp_path: Path):
    """**写入器层**也必须拒绝这些组合（纵深防御，宪法 6.5）。

    契约层已挡住正常链路，但 `SlideContent` 可以被**绕过模型层直接构造** ——
    实测 `from_mapping({"slide_kind": "cover", …, "table": {...}})` 是接受的。
    若写入器不设防，被契约拒绝的组合一旦从这条旁路进来，就**重新变成静默丢弃**：
    产物看着正常，整张表消失了。故写入器必须显式报错。

    **必须走 `render_deck()` 这个真实入口**，不能只调 `_assert_renderable()` ——
    否则守卫在 `_render_slide` 里的**调用点**被删掉也测不出来（本测试最初的写法
    就有这个毛病：把调用点改成 `pass` 后仍然通过，等于没有分辨力）。
    """
    table = {"header": ["a", "b"], "rows": [["1", "2"]]}
    chart = {"chart_type": "bar", "series": [{"name": "s", "values": [1, 2, 3]}]}

    # 先证明旁路确实存在：内容层不拦这些组合
    bypass = SlideContent.from_mapping(
        {"slide_kind": "cover", "title": "T", "table": table}
    )
    assert bypass.table is not None, "内容层本应接受（这正是需要写入器设防的原因）"

    for name, mapping in (
        ("D-1 同页 table+chart",
         {"slide_kind": "content", "title": "T", "table": table, "chart": chart}),
        ("D-2 cover 带 table",
         {"slide_kind": "cover", "title": "T", "table": table}),
        ("D-2 closing 带 chart",
         {"slide_kind": "closing", "title": "T", "chart": chart}),
    ):
        slide = SlideContent.from_mapping(mapping)
        with pytest.raises(writer.PptxWriteError):
            writer.render_deck(
                DeckContent(title="p", slides=(slide,)), tmp_path / "bad.pptx"
            )

    # 负对照：合法组合必须能正常渲染 —— 否则上面可能只是"全都报错"
    for name, mapping in (
        ("table 页", {"slide_kind": "table", "title": "T", "table": table}),
        ("chart 页", {"slide_kind": "chart", "title": "T", "chart": chart}),
        ("cover 无图形", {"slide_kind": "cover", "title": "T"}),
    ):
        writer.render_deck(
            DeckContent(title="p", slides=(SlideContent.from_mapping(mapping),)),
            tmp_path / f"ok_{name}.pptx",
        )


@pytest.mark.parametrize("payload_kind,block", [
    ("D-1 同页 table+chart", {
        "type": "slide", "slide_kind": "content", "title": "页",
        "table": {"type": "table", "header": ["a"], "rows": [["1"]]},
        "chart": {"type": "chart", "chart_type": "bar",
                  "series": [{"name": "s", "values": [1, 2, 3]}]},
    }),
    ("D-2 cover 带 table", {
        "type": "slide", "slide_kind": "cover", "title": "页",
        "table": {"type": "table", "header": ["a"], "rows": [["1"]]},
    }),
    ("D-2 closing 带 chart", {
        "type": "slide", "slide_kind": "closing", "title": "页",
        "chart": {"type": "chart", "chart_type": "bar",
                  "series": [{"name": "s", "values": [1, 2, 3]}]},
    }),
])
def test_schema_file_itself_rejects_unrenderable_combinations(payload_kind, block):
    """**磁盘上的契约文件本身**必须拒绝这些组合（用 jsonschema 直接校验）。

    为什么不能只测 `schema.loads_model_output()`：约束是**双层**的 ——
    磁盘 schema 的 `SlideBlock.allOf` **和** pydantic 的
    `_reject_unrenderable_combinations` 各有一份。只测 pydantic 那层的话，
    把磁盘上 `allOf` 整段删掉测试照样通过（本测试最初的写法就有这个毛病），
    而契约文件才是**其它语言/工具**看到的唯一真相。故此处直接对文件校验。
    """
    import jsonschema  # 仅测试用；产物层零新依赖（见模块 docstring）

    schema_path = (
        Path(__file__).resolve().parents[1]
        / "specs/001-office-agent/contracts/model-output.schema.json"
    )
    document = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(document)  # 契约自身必须合法
    validator = jsonschema.Draft202012Validator(document)

    payload = {"items": [{
        "checklist_item_id": "1", "kind": "pptx", "title": "T", "blocks": [block],
    }]}
    assert not validator.is_valid(payload), (
        f"磁盘契约居然接受了「{payload_kind}」—— `SlideBlock.allOf` 的约束丢了？"
    )

    # 负对照：去掉图形字段后同一页型必须合法（否则可能只是"整个 schema 都拒")
    ok = json.loads(json.dumps(payload))
    ok["items"][0]["blocks"][0].pop("table", None)
    ok["items"][0]["blocks"][0].pop("chart", None)
    ok["items"][0]["blocks"][0]["slide_kind"] = "content"
    assert validator.is_valid(ok), "合法的 content 页被拒了 —— 约束写得太宽"
