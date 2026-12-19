"""A2 / R-60：`categories` 缺失时**渲染器不得编造序号**（task-31）。

## 本文件锁的是什么

`chart.py` 的 `_label()` 原先在 `categories` 缺失时返回 `str(index + 1)` ——
**渲染器替上游编造了一组看起来像类目名的序号**。实测后果（真实 CLI）：

```
x 轴类目标签 = ['1','2','3']                              ← ★读者会以为是真类目
图例         = ['东片区','西片区','南片区']（来自 series.name）
```

而 `categories` 在契约里**是可选字段**（`ChartBlock.required = ['type','chart_type','series']`）
⇒ 「没给类目」是**合法输入**，渲染器编造 = 替上游做内容决定（宪法「不得静默修补」）。

## 为什么不能靠"响亮失败"（A2 的裁决依据，实测）

Lead 初步倾向「缺失就报错」，但实测否掉了它：

```
(c) 响亮失败 → 退出码 3、产物【完全消失】、run.log「未产出任何产物」
```

**对合法输入让整份产物消失属过度收紧**，且在多产物档下 lead 实测出更重的后果（R-62）：
磁盘上有 `pptx-01.pptx`，报告却说"产物数 0"。故采纳 **(c2')**：
**不编造 + 图内留痕 + 结构化上报**。

## 三道防线（缺一不可）

| 防线 | 为什么需要 |
|---|---|
| `_label` 返回空串 | 不编造（读者不会误读） |
| `chart_content_gaps()` 返回机器可读码 | 程序可判定（但**读者看不到**） |
| 图内留痕 `<text class="chart-gap-note">` | **读者看得到**，且机器可取（R-41/R-52：不留痕的状态等于不存在） |

## 环境

仓库未安装为包，故 import 前手动把 `src/` 加入 `sys.path`（与其它测试一致）。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from bonsai_office.artifacts import chart as chart_module  # noqa: E402
from bonsai_office.artifacts.content import (  # noqa: E402
    ChartContent,
    SeriesContent,
)

render_svg = chart_module.render_svg
chart_content_gaps = chart_module.chart_content_gaps
GAP_NOTE_CLASS = chart_module.GAP_NOTE_CLASS


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


def _no_categories(chart_type: str = "bar", *, series: int = 1) -> ChartContent:
    """契约合法、但**没给 `categories`** 的图（这正是 A2 的触发形态）。"""
    return ChartContent(
        chart_type=chart_type,
        title="各片区产量对比",
        series=tuple(
            SeriesContent(name=f"系列{i + 1}", values=(1280.0, 1150.0, 960.0))
            for i in range(series)
        ),
    )


def _with_categories(chart_type: str = "bar") -> ChartContent:
    return ChartContent(
        chart_type=chart_type,
        title="各片区产量对比",
        categories=("东片区", "西片区", "南片区"),
        series=(SeriesContent(name="产量(吨)", values=(1280.0, 1150.0, 960.0)),),
    )


def _x_axis_labels(svg: str) -> list[str]:
    """x 轴的类目标签（`y=510` 是 `_render_bar`/`_render_line` 的标签基线）。"""
    return re.findall(r'<text x="[\d.]+" y="510"[^>]*>([^<]*)</text>', svg)


def _gap_notes(svg: str) -> list[str]:
    """从 SVG 里**机器取出**留痕文字（这是 Lead 点名要求的可取性证明）。"""
    return re.findall(
        rf'<text[^>]*class="{GAP_NOTE_CLASS}"[^>]*>([^<]*)</text>', svg
    )


# ---------------------------------------------------------------------------
# 防线 1：不编造序号
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("chart_type", ["bar", "line", "pie"])
def test_missing_categories_never_fabricates_index_labels(chart_type):
    """★A2 核心：`categories` 缺失时，**任何**图型都不得出现 `1/2/3` 这类编造标签。

    三种图型都要测 —— 实测它们**都**编造过（`_label` 是三者共用的出口）。
    """
    svg = render_svg(_no_categories(chart_type))

    if chart_type in ("bar", "line"):
        assert _x_axis_labels(svg) == [], (
            f"{chart_type} 仍在编造 x 轴类目标签：{_x_axis_labels(svg)}"
        )
    else:
        # 饼图的类目名进图例（`f"{_label(...)}（{值}）"`）
        assert "1（1280）" not in svg, "饼图图例仍在编造「1（1280）」这类标签"

    # 全局兜底：不得出现**孤立的** 1/2/3 文本节点（刻度值如 1280 不算）
    for fabricated in (">1<", ">2<", ">3<"):
        assert fabricated not in svg, f"留痕/标签里仍有编造的序号 {fabricated}"


def test_negative_control_the_old_fabricating_implementation_would_fail():
    """**负对照（R-24①）**：把旧的编造实现装回去，上面的断言必须变红。

    用 `monkeypatch`（R-26：不改仓库文件、无窗口期）。
    """
    original = chart_module._label
    chart_module._label = lambda chart, index: f"{index + 1}"
    try:
        svg = render_svg(_no_categories("bar"))
        labels = _x_axis_labels(svg)
        # 缺陷版本确实产出了编造标签 —— 证明"尺子有刻度"
        assert labels == ["1", "2", "3"], f"负对照未生效，实际标签：{labels}"
        # 而真实断言会红：
        assert labels != [], "缺陷版本下断言竟仍通过 → 该断言抓不住 A2"
        assert ">1<" in svg, "缺陷版本下未出现编造序号 → 本对照无效"
    finally:
        chart_module._label = original


def test_negative_control_weak_checker_goes_blind():
    """**负对照（R-24②）**：破坏"检查器本身"→ 必须能观察到它失效。

    两条尺子量**同一个缺陷图**（缺类目）：

        弱尺子（只问"是 ChartContent 吗"）     → 通过  ← ★观察到失效（假绿）
        强尺子（断言 x 轴标签为空）            → 失败  ← 变红

    弱通过 + 强红 ⟹ 变红的原因确实是"标签被编造"，不是别的（R-25）。
    """
    original = chart_module._label
    chart_module._label = lambda chart, index: f"{index + 1}"
    try:
        chart = _no_categories("bar")
        svg = render_svg(chart)

        weak_passed = isinstance(chart, ChartContent)      # 弱尺子：对缺陷无感
        assert weak_passed, "弱尺子在缺陷对象上竟红了 → 本对照无法隔离'编造'这一维"

        strong_passed = _x_axis_labels(svg) == []           # 强尺子：必须红
        assert not strong_passed, "强尺子在'编造版'上仍通过 → 它没在守这条防线"
    finally:
        chart_module._label = original


# ---------------------------------------------------------------------------
# 防线 2：正常路径不得误伤（Lead 验收标准 2）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("chart_type", ["bar", "line", "pie"])
def test_categories_present_are_used_verbatim(chart_type):
    """**有 `categories` 时必须原样使用** —— 修正不得误伤正常路径。"""
    svg = render_svg(_with_categories(chart_type))

    for name in ("东片区", "西片区", "南片区"):
        assert name in svg, f"{chart_type} 丢了真类目名 {name}"

    assert _gap_notes(svg) == [], "类目齐全时不该有留痕（那是误伤正常路径）"
    assert chart_content_gaps(_with_categories(chart_type)) == ()


def test_negative_control_the_probe_must_not_replace_the_whole_label_function():
    """**负对照：探针缺陷本身**（我在 A2 设计阶段踩过的坑）。

    我第一版回归探针把 `_label` **整个替换**掉 → **连"有 `categories`"的主线也被覆盖** →
    得出假象「修正会误伤正确产物」。**那是我探针的缺陷，不是方案的缺陷。**

    这条测试把那个坑锁住：**任何"只改兜底分支"的实现，在有类目时都必须与旧行为一致。**
    """
    chart = _with_categories("bar")

    # 正确改法：保留 `if categories` 主线
    def correct(chart_obj, index):
        cats = getattr(chart_obj, "categories", ()) or ()
        if cats and index < len(cats):
            return cats[index]
        return ""

    # 错误探针：整个替换（连主线一起覆盖）
    def broken_probe(chart_obj, index):
        return "（未提供类目）"

    original = chart_module._label
    try:
        chart_module._label = correct
        assert _x_axis_labels(render_svg(chart)) == ["东片区", "西片区", "南片区"]

        chart_module._label = broken_probe
        broken = _x_axis_labels(render_svg(chart))
        assert broken != ["东片区", "西片区", "南片区"], "本对照无效：错误探针竟也保留了真类目"
        assert broken == ["（未提供类目）"] * 3, f"错误探针的表现变了：{broken}"
    finally:
        chart_module._label = original


# ---------------------------------------------------------------------------
# 防线 2（续）：结构化上报
# ---------------------------------------------------------------------------


def test_chart_content_gaps_reports_missing_categories():
    """`chart_content_gaps()` 返回**机器可读码**，不是给人看的句子。"""
    assert chart_content_gaps(_no_categories()) == ("categories_missing",)
    assert chart_content_gaps(_with_categories()) == ()


def test_chart_content_gaps_reports_short_categories():
    """给了但**数量不足**也要报（`ChartContent` 挡得住，鸭子类型挡不住）。"""
    class _Duck:
        categories = ("只有一个",)
        series = (SeriesContent(name="s", values=(1.0, 2.0, 3.0)),)

    assert chart_content_gaps(_Duck()) == ("categories_short",)


def test_chart_content_gaps_is_silent_when_no_data():
    """**没有数据**不是"类目缺口" —— 那是 `require_min_points` 的职责。

    分开这两件事，避免"缺口码"变成一个什么都说的大口袋。
    """
    class _Empty:
        categories = ()
        series = ()

    assert chart_content_gaps(_Empty()) == ()


def test_negative_control_gap_codes_are_not_free_text():
    """负对照：缺口码必须是**稳定标识**，不能是句子 —— 否则消费者无法按码分支。"""
    codes = chart_content_gaps(_no_categories())
    assert all(re.fullmatch(r"[a-z_]+", code) for code in codes), (
        f"缺口码不是稳定标识符（含空格/中文？）：{codes}"
    )
    assert all(len(code) < 40 for code in codes), f"缺口码过长，像句子：{codes}"


# ---------------------------------------------------------------------------
# 防线 3：图内留痕（读者看得到 + 机器取得到）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("chart_type", ["bar", "line", "pie"])
def test_gap_note_is_rendered_as_its_own_text_node(chart_type):
    """★留痕必须是**独立 `<text>`**（Lead 明确要求），且**机器可取出**。

    **不能塞进类目标签的 `<text>` 里** —— 那样读者会把它误读成类目名，
    正是 A2 要修的那种误读。
    """
    svg = render_svg(_no_categories(chart_type))

    notes = _gap_notes(svg)
    assert len(notes) == 1, f"{chart_type} 的留痕不是恰好一个独立节点：{notes}"
    assert "类目缺失" in notes[0], f"留痕文字没说明缺口：{notes[0]}"

    # 它不是 x 轴类目标签（位置分离）
    assert notes[0] not in _x_axis_labels(svg), "留痕混进了类目标签位置"


def test_gap_note_is_locatable_by_a_real_shell_command(tmp_path):
    """**Lead 点名要求**：给出"如何从 SVG 机器取出留痕文字"的命令，并真的跑一遍。

    这条测试跑的就是回报里给的那条命令 —— **不是"我声称可以取"**。
    """
    import subprocess

    svg_path = tmp_path / "chart-01.svg"
    svg_path.write_text(render_svg(_no_categories("bar")), encoding="utf-8")

    pattern = f'class="{GAP_NOTE_CLASS}"[^>]*>[^<]*'
    completed = subprocess.run(
        ["grep", "-o", pattern, str(svg_path)],
        capture_output=True, text=True, check=False,
    )

    assert completed.returncode == 0, f"grep 没找到留痕（rc={completed.returncode}）"
    assert "类目缺失" in completed.stdout, f"取出的内容不对：{completed.stdout!r}"


def test_negative_control_removing_the_note_makes_it_unlocatable(tmp_path):
    """负对照：**没有留痕时，同一条命令必须取不到** —— 否则证明不了"留痕起了作用"。"""
    import subprocess

    svg_path = tmp_path / "ok.svg"
    svg_path.write_text(render_svg(_with_categories("bar")), encoding="utf-8")

    pattern = f'class="{GAP_NOTE_CLASS}"[^>]*>[^<]*'
    completed = subprocess.run(
        ["grep", "-o", pattern, str(svg_path)],
        capture_output=True, text=True, check=False,
    )

    assert completed.returncode != 0, "类目齐全的产物里竟也能取到留痕"
    assert completed.stdout == ""


def test_gap_note_does_not_overflow_narrow_canvas():
    """留痕不得顶出画布（本模块的既有硬约束：`ChartGeometry.overflows`）。

    窄画布上要先缩字号、再截断 —— **"不留痕"和"留痕但溢出"都不是可接受的解**。
    """
    for width in (960, 400, 260, 150):
        svg = render_svg(_no_categories("bar"), width=width, height=180)
        match = re.search(
            rf'<text x="([\d.]+)" y="[\d.]+" font-size="([\d.]+)"[^>]*'
            rf'class="{GAP_NOTE_CLASS}"[^>]*>([^<]*)<',
            svg,
        )
        assert match, f"画布 {width}px 时留痕消失了（应缩字号/截断，而不是不画）"
        x, size, text = float(match.group(1)), float(match.group(2)), match.group(3)
        right = x + chart_module._text_width(text, size)
        assert right <= width, f"画布 {width}px 时留痕右边缘 {right:.1f} 溢出"


def test_negative_control_overflow_judgement_itself_works():
    """负对照：`overflows()` 判定本身必须有效（否则上一条测试等于没测）。"""
    chart = _no_categories("bar")
    canvas = chart_module._Canvas(width=960, height=540)   # noqa: SLF001 —— 私有但需直接构造
    chart_module._render_bar(chart, canvas)
    chart_module._annotate_gaps(chart, canvas)

    geometry = canvas.geometry()
    assert not geometry.overflows(960, 540), f"正常画布竟判溢出：{geometry}"
    assert geometry.overflows(120, 90), "缩到很小竟判不溢出 → 判定本身无效"


# ---------------------------------------------------------------------------
# R-38/R-50 纪律：不许留死数据
# ---------------------------------------------------------------------------


def test_gap_reporting_has_no_consumers_yet_and_that_is_declared():
    """**「定义存在但无人读」必须被显式声明**（Lead 点名要求）。

    这条测试**主动记录**当前消费者数量 = 0。**它的价值在于「将来有人接线时会变红」** ——
    那时应当改写本测试为「消费者存在且行为正确」，而**不是**默默让它继续通过
    （R-38/R-50：死常量/死字段的教训）。

    ⚠️ **2026-10-12 修正（我自己踩的坑）**：本测试原用**逐行文本搜索**，结果被
    `chart_categories.py` 里**一句提到该名字的 docstring** 判红 —— **那是假阳性**：
    docstring 不是消费者。**⇒ 改为 AST 取真实代码引用**（`ast.Name` / `ast.Attribute`），
    字符串常量与注释自然不匹配。
    **★这是同一类缺陷的第二次出现**（`chart_categories` 守卫也踩过"扫描太粗"），
    故两处都用"**负对照双向验证**"（真引用要抓到、纯文档提及不许抓到）。
    """
    import ast

    source_root = _SRC / "bonsai_office"
    consumers: list[str] = []

    for path in source_root.rglob("*.py"):
        if path.name == "chart.py":
            continue          # 定义处本身
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            # 真实代码引用有三种形态：
            #   ① `chart_content_gaps(...)`      → ast.Name
            #   ② `mod.chart_content_gaps`       → ast.Attribute
            #   ③ `from ... import chart_content_gaps` → ast.alias（★接线的一种形态）
            is_ref = (
                isinstance(node, ast.Name) and node.id == "chart_content_gaps"
            ) or (
                isinstance(node, ast.Attribute) and node.attr == "chart_content_gaps"
            ) or (
                isinstance(node, ast.alias) and node.name == "chart_content_gaps"
            )
            if not is_ref:
                continue
            consumers.append(f"{path.relative_to(source_root)}:{node.lineno}")

    assert consumers == [], (
        "`chart_content_gaps()` 出现了新消费者 —— 这是**好消息**，但请同时更新本测试：\n"
        "  1. 把本测试改为断言「该消费者行为正确」（而不是「零消费者」）\n"
        "  2. 在回报里说明是谁接的线、接在哪一层\n"
        f"当前消费者：{consumers}"
    )


def test_negative_control_the_consumer_scan_actually_works(tmp_path):
    """**负对照（双向）**：扫描既要**抓到真引用**，又不能被**纯文档提及**骗到。

    ⚠️ 我第一版只测了"抓到真引用"这一向，**漏了另一向** ——
    于是 docstring 里的名字把我自己的测试判红了。**单向负对照测不出假阳性。**
    """
    import ast

    def refs(text: str) -> list[str]:
        tree = ast.parse(text)
        return [
            str(node.lineno)
            for node in ast.walk(tree)
            if (isinstance(node, ast.Name) and node.id == "chart_content_gaps")
            or (isinstance(node, ast.Attribute) and node.attr == "chart_content_gaps")
            or (isinstance(node, ast.alias) and node.name == "chart_content_gaps")
        ]

    # ① 真引用必须抓到
    real = tmp_path / "real.py"
    real.write_text(
        "from bonsai_office.artifacts.chart import chart_content_gaps\n"
        "gaps = chart_content_gaps(chart)\n",
        encoding="utf-8",
    )
    assert len(refs(real.read_text(encoding="utf-8"))) >= 2, (
        "扫描对真实引用失明 → 上一条的「零消费者」不可信"
    )

    # ② 纯文档提及（docstring / 注释）**不许**被抓到
    doc_only = tmp_path / "doc_only.py"
    doc_only.write_text(
        '"""本模块与 `chart_content_gaps()` 有关，但不调用它。"""\n'
        "# chart_content_gaps 只在注释里出现\n"
        "VALUE = 1\n",
        encoding="utf-8",
    )
    assert refs(doc_only.read_text(encoding="utf-8")) == [], (
        "扫描被文档提及骗到 → 会产生假阳性（★这正是我 2026-10-12 踩的坑）"
    )
