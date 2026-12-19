"""图表**类目缺失**的单一决策点（task-32 / plan R-60）。

## 为什么要有这个文件

`plan.md` 的 **R-60**（A2）记录了一个**三处同源**的缺陷：渲染器在 `categories` 缺失时
**静默编造** `1/2/3`，把"缺失"伪装成"正常"。

```
chart.py:433        return f"{index + 1}"                               ← task-31 已修（SVG 分支）
pptx_writer.py:1250 list(chart.categories) or [str(i + 1) …]            ← 本模块接管
docx_writer.py:413  list(chart.categories) or [str(i + 1) …]            ← 本模块接管
```

**三处各写一份 = 第 4 处迟早出现**（`xlsx_writer` 尚未交付，交付时同一个坑会踩第三次）。
**R-50 的处置是「把两处登记表合成一处」**，故本模块是**唯一决策点**，
两个写入器都从这里取。**标记文本只在本文件里出现一次。**

## ⚠️ 为什么"不带序号"（Lead 裁决 1；这个理由有前提，见下）

早期候选是 `（未提供类目 1）/（未提供类目 2）/（未提供类目 3）`（带序号可区分，显示更好）。
**但序号是数字** —— `provenance` 门禁的判据是「产物里的数字能否溯源到材料」，
**带序号会把一个【显示问题】换成一个【门禁问题】**，而后者更贵：
**它会让一份【契约合法】的产物被判 fail**（R-62 同族：代价错配）。

**⚠️ 本理由的前提（R-33 同族：理由会过期，前提必须一起写下来）**：
「不带序号」之所以当前"安全得不明显"，是因为**类别名当前不进入门禁文本** ——
```
pptx_writer.py:_iter_chart_series(chart, categories)  ← 收了 categories，但【函数体只 yield 系列名:值】
pptx_writer.py:_xml_chart_fields                      ← 只取 c:title 与 c:ser，★不读 c:cat
```
**⇒ 前提是「回读当前不读 `c:cat`」这个实现细节，不是契约保证。**
**若将来有人让回读带上类别名（那是合理的改进 —— 类别名是用户可见内容），
带序号的方案就会立刻变成"引入无法溯源的数字"。** 故**不引新数字**是稳妥解。

## ⚠️ 为什么"不让整块消失"（Lead 裁决 2：这是【产品决策】）

**没有选「响亮失败」**（R-62 实测：多产物档下单条目失败会抹掉同批其他条目的**成功记录** ——
磁盘上有 `pptx-01.pptx`，报告却说"产物数 0 / 未产出任何产物"）。

**⇒ 这是【产品决策】而非【技术必然】**：
**我们选择让读者看见"类目缺失"，而不是选择拒绝交付** ——
**审批链路上，读者看到"这个图缺类目"能自己判断还要不要用；
而"整份产物被拒交"让他连判断的机会都没有。**

## 与 `chart.py:chart_content_gaps()` 的关系

`chart.py`（task-31，SVG 分支）已有 `chart_content_gaps(chart) -> tuple[str, ...]`，
返回机器可读码（`categories_missing` / `categories_short`）。
**本模块复用同一套语义**（同样的码），但**不 import `chart.py`** ——
本模块只依赖"有没有 `categories`"这一件事，避免与渲染层互相依赖。

**⚠️ 重复的是"判据"，不是"文本"**：文本（`CATEGORY_PLACEHOLDER`/`GAP_NOTE`）**只在本文件定义一次**。

**★task-33 裁决 2：文本已收口到本模块为唯一来源** ——
先前 `chart.py` 的 SVG 图内留痕与 OOXML 标题留痕**各自定义了一份**，
且前者是后者的"前缀 + 补充说明"（真实的轻微重复，R-50 形态）。
**⇒ 现在 `chart.py` 反过来 `import` 本模块的 `GAP_NOTE`/`GAP_NOTE_SHORT`**，
两处文本**逐字相同**，并有行为断言守住（不是靠"看起来一样"）。
"""

from __future__ import annotations

from typing import Any, Sequence

__all__ = [
    "CATEGORY_PLACEHOLDER",
    "GAP_NOTE",
    "GAP_NOTE_SHORT",
    "category_labels_or_placeholder",
    "category_gap_note",
    "is_categories_missing",
    "title_with_gap_note",
]

#: 类目缺失时**写在类别名位置**的占位文字。
#:
#: ⚠️ **刻意不带序号** —— 理由与前提见模块 docstring（Lead 裁决 1）。
CATEGORY_PLACEHOLDER = "（未提供类目）"

#: 类目缺失时**追加到图表标题**的留痕文字。
#:
#: 载体选标题的理由：**穷举后只剩它同时满足三维** ——
#: | 载体 | 读者可见 | 机器可取 | 进回读路径 |
#: |---|---|---|---|
#: | **图表标题** | ✅ | ✅ | ✅ **两条回读路径都读** |
#: | 类别名 | ✅ | ✅ | ❌ 当前不读 |
#: | `c:chartSpace` 自定义属性 | ❌ 不可见 | ✅ | ❌ |
GAP_NOTE = "类目缺失：上游未提供 categories"

#: 类目**数量不足**（给了但比数据点少）的留痕文字。
#:
#: ⚠️ 与 `GAP_NOTE` **刻意不同**：那是"完全没给"，这是"给少了" ——
#: **两种情况的处置建议不同**，合并会让读者无法区分（R-59 同族：两个语义不共用一个字段）。
GAP_NOTE_SHORT = "类目不足：categories 少于数据点"


def _points(chart: Any) -> int:
    """每个系列的数据点数（取最小值 —— 与 `ChartContent.point_count` 同口径）。"""
    series = getattr(chart, "series", None) or ()
    counts = [len(getattr(one, "values", None) or ()) for one in series]
    return min(counts) if counts else 0


def _categories(chart: Any) -> tuple[str, ...]:
    return tuple(getattr(chart, "categories", None) or ())


def is_categories_missing(chart: Any) -> bool:
    """`chart` 是否**完全没有**类目（契约合法输入 —— `categories` 是可选的）。

    **无数据点时不报"缺失"** —— 那是 `require_min_points` 的职责，
    与"类目缺口"是两件事（避免本判据变成一个什么都说的大口袋）。
    """
    return _points(chart) > 0 and not _categories(chart)


def category_gap_note(chart: Any) -> str | None:
    """类目缺失时的留痕文本；不缺则 `None`。

    ⚠️ **签名与 Lead 原话略有出入（`category_gap_note()` → `category_gap_note(chart)`）**：
    无参版本无法判断"这个图缺不缺类目"，故必须收 `chart`。**这是必要的偏离，已在回报里说明。**
    """
    if is_categories_missing(chart):
        return GAP_NOTE
    categories = _categories(chart)
    points = _points(chart)
    if points > 0 and categories and len(categories) < points:
        # 部分缺失：不足处同样不得编造序号（`ChartContent` 挡得住，鸭子类型挡不住）
        return GAP_NOTE
    return None


def category_labels_or_placeholder(chart: Any) -> list[str]:
    """给写入器用的类别名列表。**缺失时不编造序号，写占位文字。**

    - 类目齐全 → **原样返回**（一个字符都不改 —— 防过度收紧，R-32）
    - 类目缺失 → `[CATEGORY_PLACEHOLDER] * 数据点数`
    - 类目**不足** → 缺的那几项用占位补齐（不足处不编造序号）

    **返回 `list` 而非 `tuple`**：`python-pptx` 的 `CategoryChartData.categories` 收序列即可，
    但调用方（两个写入器）都会直接赋值，`list` 最省事且与既有代码同形。
    """
    points = _points(chart)
    categories = _categories(chart)

    if points <= 0:
        # 无数据可画 —— 交给 `require_min_points` 响亮失败，本函数不越权
        return list(categories)

    if not categories:
        return [CATEGORY_PLACEHOLDER] * points

    if len(categories) < points:
        return list(categories) + [CATEGORY_PLACEHOLDER] * (points - len(categories))

    return list(categories)


def title_with_gap_note(chart: Any, title: str | None = None) -> str:
    """在图表标题上追加留痕（缺类目时），否则**原样返回标题**。

    **为什么留痕放标题**：见 `GAP_NOTE` 的三维穷举表 —— 标题是唯一"读者可见 + 门禁可读"的载体。

    ⚠️ **这是【产品决策】**：我们让读者看见"类目缺失"，而不是拒绝交付整份产物。
    **⚠️ 这修改了模型给的标题** —— 与 task-31 的图内留痕同性质（如实标注上游缺口，不替上游圆场），
    而非"篡改内容"。
    """
    base = (chart.title if title is None else title) or ""
    note = category_gap_note(chart)
    if not note:
        return base
    if not base.strip():
        return note
    return f"{base}（{note}）"
