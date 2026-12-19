"""task-32 / R-60：原生图表分支不得编造 `1/2/3` + 共享决策点守卫。

## 本文件锁的是什么

`plan.md` **R-60**（A2）是**三处同源**缺陷：渲染器在 `categories` 缺失时**静默编造**序号，
把"缺失"伪装成"正常"。

```
chart.py:433        return f"{index + 1}"                    ← task-31 已修（SVG 分支）
pptx_writer.py:1250 list(chart.categories) or [str(i+1)…]    ← 本文件锁（原生图表）
docx_writer.py:413  data.categories = list(...) or [str(i+1)…] ← 本文件锁（原生图表）
```

## ★为什么"三处"要变成"一处 + 守卫"

**三处各写一份 ⇒ 第 4 处迟早出现**（`xlsx_writer` 尚未交付，交付时同一个坑会踩第三次）。
故 Lead 裁决：**新建 `chart_categories.py` 作为唯一决策点**，并**加一条守卫扫描**，
**机械地探测"有人绕过它自己写兜底"**。

**⇒ `test_no_writer_bypasses_the_shared_decision_point` 就是"第 4 处"的探测器。**

## ★为什么是"占位文字"而不是"响亮失败"（产品决策，非技术必然）

R-62 实测：多产物档下单条目失败会**抹掉同批其他条目的成功记录**
（磁盘上有 `pptx-01.pptx`，报告却说"产物数 0"）。
**⇒ 我们选择让读者看见"类目缺失"，而不是拒绝交付。**

## ★为什么占位文字**不带序号**

`（未提供类目 1）` 的 `1` 是**数字**，而 `provenance` 门禁的判据是"数字能否溯源到材料"。
**⇒ 带序号会把一个【显示问题】换成一个【门禁问题】**，后者更贵（会让契约合法的产物被判 fail）。
⚠️ 本理由的**前提**是「回读当前不读 `c:cat`」这个实现细节（非契约保证）——
见 `chart_categories` 模块 docstring 与 `test_category_label_carries_no_digits`。
"""

from __future__ import annotations

import ast
import re
import sys
import zipfile
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from bonsai_office.artifacts import chart_categories as cc  # noqa: E402
from bonsai_office.artifacts.content import (  # noqa: E402
    ChartContent,
    SeriesContent,
)


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


def _missing() -> ChartContent:
    """契约合法、但**没给 `categories`**（`ChartBlock.categories` 是可选字段）。"""
    return ChartContent(
        chart_type="bar",
        title="各片区产量对比",
        series=(SeriesContent(name="东片区", values=(1280.0, 1150.0, 960.0)),),
    )


def _present() -> ChartContent:
    return ChartContent(
        chart_type="bar",
        title="各片区产量对比",
        categories=("东片区", "西片区", "南片区"),
        series=(SeriesContent(name="产量(吨)", values=(1280.0, 1150.0, 960.0)),),
    )


def _category_values(path: Path, part: str) -> list[str]:
    """从产物 zip 的 chart part 里取出**类别缓存值**（`c:cat` 的 `c:pt` 值）。"""
    with zipfile.ZipFile(path) as archive:
        xml = archive.read(part).decode("utf-8")
    block = re.search(r"<c:cat>.*?</c:cat>", xml, re.S)
    if block is None:
        return []
    return re.findall(r'<c:pt idx="\d+"[^>]*><c:v>([^<]*)</c:v>', block.group(0))


# ---------------------------------------------------------------------------
# 防线 1：共享决策点本身
# ---------------------------------------------------------------------------


def test_missing_categories_yield_placeholder_not_ordinals():
    """★核心：缺失时给**占位文字**，不是 `1/2/3`。"""
    labels = cc.category_labels_or_placeholder(_missing())
    assert labels == [cc.CATEGORY_PLACEHOLDER] * 3, labels
    assert labels != ["1", "2", "3"], "仍在编造序号"


def test_negative_control_the_old_fallback_produced_ordinals():
    """**负对照（R-24①）**：旧的兜底写法确实产出 `1/2/3` —— 证明"尺子有刻度"。

    `monkeypatch`（R-26：不改仓库文件、无窗口期）。
    """
    original = cc.category_labels_or_placeholder

    def old_fallback(chart):
        return list(chart.categories) or [
            str(i + 1) for i in range(len(chart.series[0].values))
        ]

    cc.category_labels_or_placeholder = old_fallback
    try:
        labels = cc.category_labels_or_placeholder(_missing())
        assert labels == ["1", "2", "3"], f"负对照未生效：{labels}"
        assert labels != [cc.CATEGORY_PLACEHOLDER] * 3, "缺陷版本竟也产出占位 → 对照无效"
    finally:
        cc.category_labels_or_placeholder = original


def test_negative_control_weak_checker_goes_blind():
    """**负对照（R-24②）**：破坏"检查器本身" → 必须观察到它失效。

    弱尺子（只问"返回的是 list 吗"）→ 对缺陷无感（通过）
    强尺子（断言不含裸序号）        → 变红
    """
    weak_passed = isinstance(cc.category_labels_or_placeholder(_missing()), list)
    assert weak_passed, "弱尺子在缺陷无关维度上竟红了 → 无法隔离'编造'这一维"

    strong_labels = cc.category_labels_or_placeholder(_missing())
    strong_passed = strong_labels == ["1", "2", "3"]
    assert not strong_passed, "强尺子竟认为缺类目时应给序号"


# ---------------------------------------------------------------------------
# 防线 2：防过度收紧（Lead 验收标准 2）
# ---------------------------------------------------------------------------


def test_categories_present_are_used_verbatim():
    """**有类目时必须原样使用** —— 修正不得误伤正常路径。"""
    assert cc.category_labels_or_placeholder(_present()) == [
        "东片区", "西片区", "南片区",
    ]
    assert cc.category_gap_note(_present()) is None
    assert cc.title_with_gap_note(_present()) == "各片区产量对比"


def test_short_categories_are_padded_not_fabricated():
    """类目**不足**时，缺的那几项用占位补齐 —— 不足处同样不编造序号。"""
    class _Short:
        categories = ("东片区",)
        series = (SeriesContent(name="s", values=(1.0, 2.0, 3.0)),)
        title = "t"

    labels = cc.category_labels_or_placeholder(_Short())
    assert labels == ["东片区", cc.CATEGORY_PLACEHOLDER, cc.CATEGORY_PLACEHOLDER], labels


def test_no_data_is_not_a_category_gap():
    """**没有数据**不是"类目缺口" —— 那是 `require_min_points` 的职责。"""
    class _Empty:
        categories = ()
        series = ()
        title = "t"

    assert cc.is_categories_missing(_Empty()) is False
    assert cc.category_gap_note(_Empty()) is None


# ---------------------------------------------------------------------------
# 防线 3：留痕（读者可见 + 机器可读）
# ---------------------------------------------------------------------------


def test_gap_note_is_appended_to_title():
    """留痕追加到**标题**（唯一同时满足"读者可见 + 门禁可读"的载体）。"""
    title = cc.title_with_gap_note(_missing())
    assert title == f"各片区产量对比（{cc.GAP_NOTE}）", title


def test_negative_control_title_without_gap_is_unchanged():
    """负对照：类目齐全时标题**逐字不变**（否则就是过度收紧）。"""
    assert cc.title_with_gap_note(_present()) == "各片区产量对比"


def test_category_label_carries_no_digits():
    """★`（未提供类目）` **不得含数字** —— 这是"不带序号"的机械保证。

    **理由的前提**（R-33 同族，会过期）：
    类别名当前**不进入**门禁文本（`_iter_chart_series` 收了 `categories` 却只用系列名:值；
    `_xml_chart_fields` 不读 `c:cat`）。**一旦回读带上类别名**（那是合理改进），
    带序号的占位就会变成"无法溯源到材料的数字" → `provenance` fail。
    **⇒ 本测试是那条理由的机械守卫，不依赖注释。**
    """
    assert not re.search(r"\d", cc.CATEGORY_PLACEHOLDER), (
        f"占位文字含数字：{cc.CATEGORY_PLACEHOLDER!r} —— 会把显示问题变成门禁问题"
    )


def test_negative_control_the_digit_scan_actually_works():
    """负对照：数字扫描本身必须有效（否则上一条是假绿）。"""
    assert re.search(r"\d", "（未提供类目 1）"), "扫描对明显含数字的串视而不见"


def test_placeholder_is_not_a_placeholder_gate_word():
    """★占位文字**不得命中 `config.PLACEHOLDER_PATTERNS`**。

    否则我为了"如实标注"写进去的文字，会被 `placeholder_text` 门禁当成
    **模型留下的未填充模板** → 反而把一份合法产物判死（R-32 过度收紧）。
    """
    from bonsai_office.config import (
        BRACKET_PLACEHOLDER_HINTS,
        PLACEHOLDER_PATTERNS,
    )

    for text in (cc.CATEGORY_PLACEHOLDER, cc.GAP_NOTE):
        hits = [p for p in PLACEHOLDER_PATTERNS if p in text]
        assert hits == [], f"{text!r} 命中占位词表 {hits} → 会误判为未填充模板"
        brackets = [h for h in BRACKET_PLACEHOLDER_HINTS if h in text]
        assert brackets == [], f"{text!r} 命中方括号占位提示 {brackets}"


# ---------------------------------------------------------------------------
# 防线 4：★"第 4 处"的机械探测（Lead 裁决 3 明确要求）
# ---------------------------------------------------------------------------


#: 绕过共享决策点的**写法**（AST 判据用）：`or [str(<名> + 1) …]`。
#: 语义 = "用序号兜底类目"（R-60 的"第 4 处"）。
def _is_str_of_index_plus_one(node: ast.AST) -> bool:
    """判定 `str(<名字> + 1)` 这个调用形态。"""
    if not isinstance(node, ast.Call):
        return False
    if not (isinstance(node.func, ast.Name) and node.func.id == "str"):
        return False
    if len(node.args) != 1:
        return False
    argument = node.args[0]
    return (
        isinstance(argument, ast.BinOp)
        and isinstance(argument.op, ast.Add)
        and isinstance(argument.left, ast.Name)
        and isinstance(argument.right, ast.Constant)
        and argument.right.value == 1
    )


def _bypass_offenses(source: str) -> list[int]:
    """找出源码里"用序号兜底类目"的**代码**行号。

    ## ★为什么用 AST 而不是文本搜索（R-75，**这是本轮改掉的真缺陷**）

    本函数的前身是一条 regex over **整个文件文本**，只跳过以 `#` 开头的行：

    ```
    真代码里写兜底        → 抓到 ✅（应当抓）
    只在【注释】里写      → 未抓到 ✅（设计上跳过）
    只在【docstring】里写 → ★抓到（误伤）
    多行 docstring 里写   → ★抓到（误伤）
    ```
    **⇒ 它今天绿着，只是"还没人在 docstring 里写下 `or [str(i + 1)]` 这种反例"。**
    **⚠️ 而 `content.py` 的 docstring 已经因为同类原因让另一条守卫变红过一次** ——
    **同一族缺陷的第 4 次**（R-66 / R-75 家族）：

    > **判据的输入是【文本】，而文本里同时承载了【代码】与【关于代码的说明】。**

    **⇒ 改用 AST**：只认真正的表达式节点，docstring / 注释**天然不在 AST 里**。

    ## 判据

    `BoolOp(op=Or)` 的**右侧**（`values[1:]`）是：
      - `ListComp` 且其 `elt` 是 `str(<名> + 1)`，或
      - `List` 且其首元素是 `str(<名> + 1)`

    **不**匹配 `a or b` 这类无关的 `or`（右侧不是列表）。
    """
    tree = ast.parse(source)
    lines: list[int] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or)):
            continue
        for rhs in node.values[1:]:
            if isinstance(rhs, ast.ListComp) and _is_str_of_index_plus_one(rhs.elt):
                lines.append(rhs.lineno)
            elif (
                isinstance(rhs, ast.List)
                and rhs.elts
                and _is_str_of_index_plus_one(rhs.elts[0])
            ):
                lines.append(rhs.lineno)
    return sorted(lines)


def test_no_writer_bypasses_the_shared_decision_point():
    """★**守卫**：扫描 `artifacts/` 下是否有人**绕过共享决策点**自己写兜底。

    命中的形态：`or [str(i + 1) …]` 这类"用序号兜底类目"的写法。
    **⇒ 这条测试就是"第 4 处"的探测器** —— `xlsx_writer` 于 task-37 交付，
    **它正是本条测试等的第 4 个文件**（实测：交付后本条仍绿，即未踩同一个坑）。

    ⚠️ **不要为了让它变绿而放宽它** —— 变红意味着**真的有人绕过了单一决策点**，
    正确处置是**改成调用 `chart_categories`**，而不是改这条测试。
    """
    artifacts = _SRC / "bonsai_office" / "artifacts"
    offenders: list[str] = []

    for path in sorted(artifacts.rglob("*.py")):
        if path.name == "chart_categories.py":
            continue          # 决策点自身
        source = path.read_text(encoding="utf-8")
        for lineno in _bypass_offenses(source):
            line = source.splitlines()[lineno - 1].strip()
            offenders.append(f"{path.name}:{lineno}: {line}")

    assert offenders == [], (
        "发现**绕过共享决策点**的类目兜底写法（R-60 的'第 4 处'）：\n  "
        + "\n  ".join(offenders)
        + "\n⇒ 请改为调用 `chart_categories.category_labels_or_placeholder()`，"
        "**不要**改这条测试。"
    )


def test_negative_control_the_bypass_scan_actually_works():
    """★负对照（**方向 1：真阳性**）：真代码里写了绕过 ⇒ 必须抓到。

    ⚠️ 多行形态必须抓到：真实写法是 `or [` 换行后再 `str(i + 1)`。
    **我第一版写成单行 regex，结果负对照没变红** ——
    ★那正是"负对照发现了守卫的缺陷"。
    """
    source = (
        "categories = list(chart.categories) or [\n"
        "    str(i + 1) for i in range(len(chart.series[0].values))\n"
        "]\n"
    )
    assert _bypass_offenses(source), "扫描对真实的绕过写法视而不见 → '零绕过'不可信"

    # 列表字面量形态也要抓到
    assert _bypass_offenses("x = c or [str(i + 1), str(i + 2)]\n"), (
        "列表字面量形态的绕过未被抓到"
    )


def test_negative_control_docstring_and_comment_mentions_are_not_offenses():
    """★负对照（**方向 2：真阴性**）—— **单向负对照测不出这一向**。

    ★这正是我在 task-33 里自己总结的形态：
    > 我第一版只测了"真代码必须抓到"这一向，**单向负对照测不出假阳性**。

    **⇒ 纯 docstring / 纯注释里提及该写法，必须【不】算违规** ——
    否则**守卫会因"有人把反例写进文档"而变红，其实际效果是让人不敢写文档**（R-75）。
    """
    # 单行 docstring
    assert _bypass_offenses(
        'def f():\n    """这里提到 or [str(i + 1) 只是文档。"""\n    return None\n'
    ) == [], "单行 docstring 里的提及被误判为违规（假阳性）"

    # 多行 docstring
    assert _bypass_offenses(
        'def f():\n    """说明：\n    旧写法 or [\n        str(i + 1) ...\n    ]\n    """\n'
    ) == [], "多行 docstring 里的提及被误判为违规（假阳性）"

    # 注释
    assert _bypass_offenses(
        "# categories = list(c) or [str(i + 1) for i in range(n)]\n"
    ) == [], "注释里的提及被误判为违规（假阳性）"

    # ★反向确认：这些形态在**旧 regex 判据**下确实会误伤（证明本测试不是空真）
    legacy = re.compile(r"\bor\s*\[\s*str\(\s*\w+\s*\+\s*1\s*\)", re.S)
    assert legacy.search(
        'def f():\n    """这里提到 or [str(i + 1) 只是文档。"""\n    return None\n'
    ), "旧 regex 竟然不误伤单行 docstring —— 那本次改动的必要性需要重新论证"
    assert legacy.search(
        'def f():\n    """说明：\n    旧写法 or [\n        str(i + 1) ...\n    ]\n    """\n'
    ), "旧 regex 竟然不误伤多行 docstring —— 那本次改动的必要性需要重新论证"


def test_gap_note_text_exists_in_exactly_one_place():
    """★R-50 处置：留痕文本的**字面量只定义一次**（三处各写一份 = 迟早不一致）。

    ⚠️ **用 AST 取字符串字面量，不用子串搜索** —— 我第一版用子串，结果把
    `chart.py` 也报成"持有者"。**那是我的扫描太粗（假阳性），不是真重复**：
    `chart.py`（task-31，冻结态）的 SVG 图内留痕是**另一条更长的消息**
    （`类目缺失：上游未提供 categories（x 轴标签留空，不编造序号）`），
    我的文本只是它的**前缀**，二者服务不同载体（SVG 图内 vs OOXML 标题）。

    **⇒ 真正要守的不变量是"字面量相等"，故按 AST 精确比对。**
    **⚠️ 历史**：两处文本曾共享同一前缀（`chart.py` 的是本模块文本 + 补充说明），
    那是**真实的轻微重复** —— task-33 已在 `chart.py` 的解冻窗口**完成统一**
    （`chart.py` 现在 import `GAP_NOTE`/`GAP_NOTE_SHORT`，不再持有字面量）。
    **⚠️ 但本测试只证明"源码里没有第二份字面量"，不证明"两处取值一致"** ——
    后者由 `test_svg_note_and_ooxml_note_are_now_verbatim_identical` 用**行为断言**守住。
    """
    import ast

    artifacts = _SRC / "bonsai_office" / "artifacts"
    holders: list[str] = []
    for path in sorted(artifacts.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if any(
            isinstance(node, ast.Constant) and node.value == cc.GAP_NOTE
            for node in ast.walk(tree)
        ):
            holders.append(path.name)

    assert holders == ["chart_categories.py"], (
        f"留痕文本的字面量出现在多个文件里：{holders} —— "
        "应只在决策点定义，其余文件引用常量 `GAP_NOTE`"
    )


def test_negative_control_the_text_holder_scan_works(tmp_path):
    """负对照：字面量归属扫描本身必须有效 —— 否则"只出现一次"是假结论。"""
    import ast

    probe = tmp_path / "fake.py"
    probe.write_text(f'NOTE = "{cc.GAP_NOTE}"\n', encoding="utf-8")
    tree = ast.parse(probe.read_text(encoding="utf-8"))
    assert any(
        isinstance(node, ast.Constant) and node.value == cc.GAP_NOTE
        for node in ast.walk(tree)
    ), "扫描对真实定义了该字面量的文件失明"


def test_svg_note_and_ooxml_note_are_now_verbatim_identical():
    """★R-50 收口（task-33 裁决 2）：两处文本现在**逐字相同** —— 且是【行为断言】。

    ## 本测试替代了 `test_known_prefix_overlap_with_frozen_svg_note_is_reported`

    那条测试当初把"两处文本共享前缀"这个**已知重复**钉在测试里，归 task-33 统一
    （`chart.py` 处于 task-31 冻结态，不能动）。**task-33 已解冻并完成统一** ⇒ 那条
    测试的使命结束，**替换为更强的断言**。

    ## 为什么必须断言【行为】而不是【源码里没有字面量】

    `test_gap_note_text_exists_in_exactly_one_place` 已经断言"字面量只在
    `chart_categories.py` 出现"。**但那只能证明源码里没有第二份字面量 ——
    不能证明 `chart.py` 真的【用了】这一份**：
    ```
    若有人把 _GAP_NOTES 改成 "类目缺失：上游未提供 categories ！！"（另一个字面量）
    ⇒ "字面量唯一" 仍然成立，但两处文本已经不一致了
    ```
    **⇒ 故本测试渲染真实 SVG，取出图内留痕的**实际文本**，与 `GAP_NOTE` 逐字比对。**

    **⚠️ 这正是 R-50 的形态**：「有没有登记」不是判据，
    **「两处登记表是否一致」才是** —— 本断言比对的是**两处的运行时取值**。
    """
    from bonsai_office.artifacts.chart import render_svg
    from bonsai_office.artifacts.content import ChartContent, SeriesContent

    # 缺类目 ⇒ 触发 categories_missing 留痕
    chart = ChartContent(
        chart_type="bar",
        title="各片区产量对比",
        series=(SeriesContent(name="东片区", values=(1280.0, 1150.0, 960.0)),),
    )
    svg = render_svg(chart)

    # SVG 图内留痕的实际文本（经 class 定位，与消费者同一条路径）
    found = re.findall(r'class="chart-gap-note"[^>]*>([^<]*)<', svg)
    assert found, "缺类目时 SVG 图内应有 chart-gap-note 留痕"
    svg_note = found[0]

    # OOXML 侧的实际文本（写入器用的同一个函数）
    ooxml_note = cc.category_gap_note(chart)

    assert svg_note == cc.GAP_NOTE, (
        f"SVG 图内留痕 {svg_note!r} 与单一来源 {cc.GAP_NOTE!r} 不一致 —— "
        "两处文本已漂移（R-50：要断言两处取值一致，不是'有没有定义'）"
    )
    assert ooxml_note == cc.GAP_NOTE, (
        f"OOXML 标题留痕 {ooxml_note!r} 与单一来源 {cc.GAP_NOTE!r} 不一致"
    )
    # ★两处逐字相同（统一前二者是"前缀 + 补充说明"关系）
    assert svg_note == ooxml_note, (
        f"SVG 留痕 {svg_note!r} 与 OOXML 留痕 {ooxml_note!r} 不是逐字相同 —— "
        "task-33 裁决 2 要求两处统一为同一文本"
    )


def test_negative_control_the_verbatim_assertion_actually_detects_drift(monkeypatch):
    """★负对照（R-24②）：上面那条"逐字相同"的断言**必须真的能发现漂移**。

    做法：把 `chart.py` 的 `_GAP_NOTES` 换成一份**不同的文本**（模拟有人改了一处），
    观察断言是否变红。**若这里不红，说明上面那条断言是空真的。**
    """
    from bonsai_office.artifacts import chart as chart_mod
    from bonsai_office.artifacts.chart import render_svg
    from bonsai_office.artifacts.content import ChartContent, SeriesContent

    # ★monkeypatch 直接改 dict 的取值（不改源码文件）—— R-26 优先
    drifted = dict(chart_mod._GAP_NOTES)
    drifted["categories_missing"] = cc.GAP_NOTE + "（有人改了这里）"
    monkeypatch.setattr(chart_mod, "_GAP_NOTES", drifted, raising=True)

    chart = ChartContent(
        chart_type="bar",
        title="t",
        series=(SeriesContent(name="东片区", values=(1280.0, 1150.0, 960.0)),),
    )
    found = re.findall(r'class="chart-gap-note"[^>]*>([^<]*)<', render_svg(chart))
    assert found, "留痕应仍然存在（只是文本不同）"
    # ★断言此刻【确实不一致】—— 证明上一条测试有鉴别力
    assert found[0] != cc.GAP_NOTE, (
        "注入漂移后文本仍与单一来源相同 —— 说明我的注入无效（探针失效），"
        "或 `_GAP_NOTES` 不是实际生效的文本来源"
    )
