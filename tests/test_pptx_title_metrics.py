"""标题排版加固：CJK↔拉丁自动间距 + 按框高收缩字号。

钉住两件真环境缺陷（都不是"模型写坏"，而是**我们自己量错/排错**）：

1. **宽度模型漏了 CJK↔拉丁边界间距**：`国金证券股份有限公司2025年度年报审计`
   在 44 pt 下估算 800.8 pt（框宽 816 pt，看似放得下），实际 807.8 pt +
   两处边界间距 ≈ 829.8 pt ⇒ LibreOffice 替我们多折一行 ⇒ 封面标题压副标题，
   `render_readback` 报「重叠 49%（5099.6 pt²）」（idx 142 实测）。

2. **标题一律用基础字号硬排**：标题框是**固定高度**，行数超了就溢出到下一个区域。
   旧实现没有收缩路径，模型给的长标题（42 字）必然压字。
"""
from __future__ import annotations

from bonsai_office.artifacts import pptx_writer as W


def test_boundary_gap_counts_between_cjk_and_latin_only() -> None:
    # 汉字 + 数字：交界处各算一处间距
    assert W._boundary_gap_em("份", "2") == W._CJK_LATIN_GAP_EM
    assert W._boundary_gap_em("5", "年") == W._CJK_LATIN_GAP_EM
    # 汉字 + 汉字、数字 + 数字：没有额外间距
    assert W._boundary_gap_em("年", "度") == 0.0
    assert W._boundary_gap_em("2", "0") == 0.0
    # 行首没有"上一个字符"
    assert W._boundary_gap_em("", "年") == 0.0


def test_real_cover_title_is_now_over_budget_at_44pt() -> None:
    """idx 142 的真实封面标题行：旧模型判"放得下"，新模型判"放不下"。"""
    line = "国金证券股份有限公司2025年度年报审计"
    width = W._text_width_pt(line, W.COVER_TITLE_FONT_PT)
    box = 11.333 * 72.0
    assert width > box, (width, box)          # 旧模型是 800.8 < 816
    # 差额 = 两处边界 × 0.25 em × 44 pt = 22 pt（浮点比较留 1e-6）
    assert abs(width - (800.8 + 22.0)) < 1e-6


def test_title_font_shrinks_until_lines_fit_box_height() -> None:
    box_h = 1.7                      # 封面主标题框高（英寸）
    box_w = 11.333
    long_title = "国金证券股份有限公司2025年度年报审计报告汇报"
    size = W._title_font_pt(long_title, W.COVER_TITLE_FONT_PT, box_w, box_h)
    lines = W._title_lines(long_title, size, box_w)
    needed = len(lines) * (size * 1.32 / 72.0 + 4.0 / 72.0)
    assert needed <= box_h, (size, len(lines), needed)
    assert size < W.COVER_TITLE_FONT_PT     # 确实降过字号


def test_short_title_keeps_base_font() -> None:
    """短标题不许被缩小 —— 收缩只能是"放不下时"的兜底，不能改变正常版面。"""
    assert W._title_font_pt("产业转型路径", 30.0, 12.133, 1.0) == 30.0
    assert W._title_font_pt("封面标题", 44.0, 11.333, 1.7) == 44.0


def test_title_font_stops_at_floor_and_never_drops_text() -> None:
    """极端长标题：字号停在地板，且**一个字都不丢**。

    ⚠️ 不断言"一定降到地板"：行数随字号非线性变化，可能在地板之上就放得下。
    这里断言的是"不越界"与"不丢字"这两条硬性质。
    """
    title = "很长的标题" * 40
    size = W._title_font_pt(title, 44.0, 11.333, 1.7, min_pt=20.0)
    assert 20.0 <= size <= 44.0
    joined = "".join("".join(r.text for r in line)
                     for line, _b, _h in W._title_lines(title, size, 11.333))
    assert joined == title


def test_slice_runs_agrees_with_text_width_pt() -> None:
    """折行用的逐字累加 与 单行总宽 必须是**同一把尺子**。

    两处口径不一致时会出现"切片认为放得下、总宽认为放不下"的行，
    那正是"我们排 1 行、渲染器折 2 行"的成因。
    """
    text = "2025年济南法院知识产权审判工作情况"
    size = 24.0
    limit = W._text_width_pt(text, size) + 0.01
    head, _rest, used = W._slice_runs(
        (W.InlineRun(text),), limit, size
    )
    assert "".join(r.text for r in head) == text
    assert abs(used - W._text_width_pt(text, size)) < 1e-6
