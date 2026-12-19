r"""图表数据点门禁（检查项 `chart_data_points`）。

## 职责
校验 pptx 里**每一种图表**是否有足够**可成图的数据点**（`config.MIN_CHART_DATA_POINTS` = 3，
spec C-1 硬性裁定，实测来源是旧项目拒因 ``可用于成图的数据点不足（1 个）``）。

## 为什么必须读 OOXML 原文，而不是"有没有 chart 对象"
`real_table` 已负责"是不是**真图形**"（`_rels` 里连到 `ppt/charts/chartN.xml`）。
本检查项管的是**另一个**问题：图形是真的，但**里面没有足够的数据**。
一张只有 1 个数据点的柱状图，坐标轴刻度均分在孤点上 —— 它"是"真图形，
但它**不是**一张能支撑结论的图。旧项目正是这样产出骗人的图的。

因此本模块从 `c:numCache`/`c:strCache` 的**缓存值**里数点，而不是看 `<c:ser>` 存不存在。
（不取 `c:f` 里的 `Sheet1!$B$2:$B$5`：那是内部公式引用，不是画出来的内容。）

## fail-closed（宪法 6.5）
产物缺失 / 非 pptx 非 svg / zip 损坏 / 无 slide part → `not_checked`，**绝不 pass**。
- 无图表的 deck → `pass`（本检查项的空真：没有图，就没有"数据点不足"的问题）
- 有图表但解析不出任何系列 → **`fail`**（图在那儿却读不出数据，是缺陷，不是"没检查"）

## 判据层次（逐层都有负对照测试）
1. 层 1 · 产物可读性（不存在/非 pptx/坏 zip → not_checked）
2. 层 2 · 图表连接（每页连到几个 chart part）
3. 层 3 · 数据点计数（每个系列取**最少**的一组，与 `chart.require_min_points` 同口径）
4. 层 4 · 类别数一致性（类别数与数据点数不一致 → 轴标签与数据错位）
5. 层 5 · 无系列 / 空值 → 不得当 pass
6. 层 6 · （`.svg` 专属）**压平形态**：类目是渲染器编造的序号 **且** 各系列数值完全相同

## ★`.svg` 支持（task-26b-1）：从几何反推事实

### 为什么必须做
`provenance` 的 R-57 修复**只扫内容层 `<text>`**（`provenance.svg_text_layer`）。
实测后果（**Lead 端到端复现，R-65**）：**条形图的数据值编码在 `<rect>` 的 `y`/`height`
几何里，不在任何 `<text>` 里** ⇒ SVG 内容层**一个数字也没有** ⇒
把材料数值全改错，`provenance` 仍然 `pass`，且**两次运行 detail 逐字相同**。

⇒ `.pptx`（`c:numCache` 里有真数字）与 `.svg`（数字在几何里）**必须走不同的读取路径**。

### ⚠️ 这是【过渡实现】，依赖当前渲染器的实现约定（R-33 家族）

几何反推能 work，但它依赖这些**当前实现的巧合**：
- 轴刻度是 `text-anchor="end"` 且 x 相同（左轴）
- 类目标签是 `text-anchor="middle"` 且在绘图区下方
- 柱子底边**恰好**落在 0 刻度那条线上
- 图例色块是**正方形**且底边不在基线上（故可被"底边在基线"这一条排除）

**渲染器一改版式（圆角/阴影/堆叠/3D/横向柱），这些假设会【静默失效】。**
**根解是 task-33**：让 `chart.py` 在 SVG 里写出**机器可读数据**（`<desc>`/`data-*`）
并把轴刻度挂上 `class="chart-axis-tick"`。
**⇒ 本模块的几何路径是"在根解就位前也能看见数据"的桥；根解就位后应改走机器可读数据
（task-26b-2），届时本路径应降级为【交叉校验】而非主口径。**

### ⚠️ 防过度收紧（R-32 / R-55）：两个信号都**不单独**判 fail

`svg_chart_facts()` 先**恢复**事实，再由 `_svg_flattening_hits()` 判定。判定规则：
- **类目是纯序号**（`1..N` 连续整数）→ 可能是渲染器编造（R-60/A2），
  但**也可能是真实类目**（月份 1/2/3）⇒ **单独不判 fail**
- **各系列数值完全相同** → 可能是压平（R-56），
  但**也可能是真实数据**（两片区产量恰好相同）⇒ **单独不判 fail**
- **两者同时成立** → 判 **fail**（并发概率极低，且这正是 R-56 实测形态）
- **只有其一** → `not_checked` + 明确原因（**绝不猜**）

**⇒ 兜底者**：只带一个信号时，由 `provenance`（数值溯源）+ 人工核对兜底；
本判据**如实声明自己判不了**，而不是给一个可能误杀的结论。
**待 task-33 落地后**，"类目是否缺失"会成为**机器可读的确定性事实**
⇒ 该信号从"启发式"升级为"契约"（这正是 R-65 的根解）。
"""

from __future__ import annotations

import html
import json
import re
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from bonsai_office.config import MIN_CHART_DATA_POINTS
from bonsai_office.gates.placeholder import make_check_result

#: 契约 `CheckResult.name` 枚举值。
CHECK_NAME = "chart_data_points"

#: `fail` 时 `detail` 里"不满足的是什么"的分类顺序。
#:
#: ## ★R-71：`detail` 必须按**实际命中的种类**生成
#:
#: task-12 写的 `detail` 是：
#: `"…发现 N 处不满足（要求每系列 ≥3 个数据点）"`
#: —— **当时只有「点不够」一条判据，所以那个模板是对的**。
#:
#: task-26b 新增「压平」「图例名与类目名重合」后，**`hits` 的种类变多了，
#: 而 `detail` 的措辞没跟着改** ⇒ **"扩了判据、没扩文案"**（与 R-63 同族）。
#:
#: 实测（Lead 独立复现，`D_flat_9bars.svg`）：
#: ```
#: detail: 「…发现 1 处不满足（要求每系列 ≥3 个数据点）」   ← ★错的
#: hits  : 「…类目是 1..3 的纯序号…且 3 个系列的数据完全相同…」 ← 对的
#: ```
#: 该图是 **9 根柱 / 3 个系列各 3 点** —— **点太多了（3 个语义被复制成 9 根），
#: 不是"不够"**。`detail` 会把排查方向引到「模型为什么只给 3 个点」，
#: 而真实问题是「渲染器把 3 个语义复制成了 9 根柱」。
#:
#: **`detail` 是人在门禁报告里唯一会读的字段**（`hits` 是给机器/调试的）
#: ⇒ **状态对、理由错**，比状态错更隐蔽（R-54 的原始教训）。
_FAIL_KIND_ORDER = (
    "数据点不足",
    "类别数与点数不一致",
    "没有任何数据系列",
    "压平形态",
    "图例名与类目名重合",
)


def _fail_from_findings(
    scan_note: str, findings: Sequence[tuple[str, str]]
) -> dict[str, Any]:
    """把 `(种类, 说明)` 列表变成 `fail` 结果。

    **`detail` 由实际命中的种类生成**，不用万能模板（★R-71）。
    `hits` 仍只含说明文本，保持既有消费者不受影响。
    """
    hits = [text for _kind, text in findings]
    counts: dict[str, int] = {}
    for kind, _text in findings:
        counts[kind] = counts.get(kind, 0) + 1
    ordered = [kind for kind in _FAIL_KIND_ORDER if kind in counts]
    ordered += [kind for kind in counts if kind not in ordered]
    summary = "；".join(f"{kind} {counts[kind]} 处" for kind in ordered)
    return make_check_result(
        CHECK_NAME,
        "fail",
        f"{scan_note}，发现 {len(findings)} 处不满足：{summary}",
        hits,
    )

#: OOXML 命名空间（**按原文解析**，不依赖 python-pptx —— 与 `real_table` 同策略，
#: 这样即使 python-pptx 升级改变 API 也不会静默失效）。
_C_NS = "http://schemas.openxmlformats.org/drawingml/2006/chart"
_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_URI_CHART = "chart"

#: SVG 根元素（判定"这是不是一份 SVG"）。只扫开头，避免把正文里提到 `<svg>` 误判。
_SVG_ROOT_RE = re.compile(r"<svg[\s>]", re.IGNORECASE)

#: 图表类型元素名（`<c:barChart>` → `barChart`）。
#:
#: ★★task-59：前缀 `c:` **必须可选**。实测两种写入器：
#:
#: | 写入器 | chart XML 形态 |
#: |---|---|
#: | `pptx_writer`（python-pptx） | `<c:chartSpace>`…**带 `c:` 前缀** |
#: | `openpyxl`（xlsx 图表） | `<chartSpace xmlns="…/chart">`…**用默认命名空间、无前缀** |
#:
#: ⇒ 写死 `<c:` 会让 **xlsx 的图表一个系列都读不到**（实测：`<c:ser>=0`），
#: 于是"含图表的 xlsx"会被判成"0 个数据点" ⇒ **凭空 fail**（R-55 误杀）。
#: **⇒ 判据只关心元素名，不关心前缀** —— 这是同一个 DrawingML 图表 schema（R-50）。
_CHART_ELEMENT_PREFIX = r"(?:c:)?"

#: 图表类型元素名（`<c:barChart>` / `<barChart>` → `barChart`）。
_CHART_TYPE_RE = re.compile(
    rf"<{_CHART_ELEMENT_PREFIX}(barChart|bar3DChart|lineChart|line3DChart|pieChart|pie3DChart|doughnutChart|"
    r"areaChart|area3DChart|scatterChart|bubbleChart|radarChart|stockChart|surfaceChart|"
    r"surface3DChart|ofPieChart)\b"
)


def _chart_parts(archive: zipfile.ZipFile, *, directory: str = "ppt/charts") -> list[str]:
    """按名称序号返回全部 chart part 路径（`<directory>/chart1.xml` …）。

    ★task-59：`directory` 参数化 —— pptx 用 `ppt/charts`，**xlsx 用 `xl/charts`**。
    同一个 DrawingML 图表 schema、同一种部件命名约定（R-50：一份实现，两种载体）。
    """
    pattern = re.compile(rf"{re.escape(directory)}/chart\d+\.xml")
    names = [name for name in archive.namelist() if pattern.fullmatch(name)]
    names.sort(key=lambda name: int(re.search(r"(\d+)", name.split("/")[-1]).group(1)))
    return names


def _slide_chart_targets(archive: zipfile.ZipFile, slide_name: str) -> list[str]:
    """某页引用的 chart part 列表（经 `_rels` 解析，复用 `real_table` 同口径）。"""
    rels_name = f"ppt/slides/_rels/{slide_name}.rels"
    try:
        rels_xml = archive.read(rels_name)
    except KeyError:
        return []

    from lxml import etree

    try:
        root = etree.fromstring(rels_xml)
    except Exception:  # noqa: BLE001 —— rels 坏掉 = 无法确认，按"没有"处理
        return []

    targets: list[str] = []
    for rel in root.iter("{%s}Relationship" % _REL_NS):
        if not rel.get("Type", "").endswith(_URI_CHART):
            continue
        target = rel.get("Target", "")
        if not target:
            continue
        resolved = target.replace("../", "ppt/").lstrip("/")
        if resolved in archive.namelist():
            targets.append(resolved)
    return targets


def _count_cached_points(block: str) -> int:
    """数一个 `<c:numCache>`/`<c:strCache>` 块里的数据点数。

    优先用 `c:ptCount@val`（写入器声明的点数）；它缺失或非法时退化为数 `<c:pt>` 个数。
    **两者不一致时取较小值** —— 声称 9 个点却只写了 4 个 `<c:pt>` 是缺陷
    （图表会画出空洞），取小值才会判为不足。

    ⚠️ 前缀可选（见 `_CHART_ELEMENT_PREFIX`）：openpyxl 写的 xlsx 图表无 `c:` 前缀。
    """
    counts: list[int] = []
    declared = re.search(rf'<{_CHART_ELEMENT_PREFIX}ptCount\s+val="(\d+)"', block)
    if declared:
        counts.append(int(declared.group(1)))
    counts.append(len(re.findall(rf"<{_CHART_ELEMENT_PREFIX}pt\b", block)))
    return min(counts) if counts else 0


#: 一个数据系列里承载**数值**的容器，按 OOXML 图表类型分两族：
#:
#: - 类别型图（bar / line / pie / area / radar…）用 `<c:val>`
#: - 散点/气泡图（`scatterChart` / `bubbleChart`）用 `<c:xVal>` + `<c:yVal>`
#:
#: ⚠️ **这个区分是实测发现的真实假阳性**：首版只读 `<c:val>`，于是
#: **一个合法的 3 点散点图被判 `fail`（"0 个数据点"）**。
#: `XL_CHART_TYPE.XY_SCATTER` 是常用图型，必须支持。
_VALUE_TAGS = ("yVal", "val")

#: 承载**类别/横轴**的容器（散点图用 `xVal` 代替 `cat`）。
_CATEGORY_TAGS = ("cat", "xVal")


def _first_block(block: str, tags: Sequence[str]) -> str | None:
    """按优先级取第一个存在的 `<c:TAG>…</c:TAG>` 内容（前缀可选，见 `_CHART_ELEMENT_PREFIX`）。"""
    for tag in tags:
        found = re.search(
            rf"<{_CHART_ELEMENT_PREFIX}{tag}>(.*?)</{_CHART_ELEMENT_PREFIX}{tag}>",
            block,
            re.S,
        )
        if found:
            return found.group(1)
    return None


def _parse_chart(xml_text: str) -> dict[str, Any]:
    """解析单个 chart part，返回 `{type, series: [{name, points, categories}]}`。

    `points` = 该系列**实际画出来的**数据点数（`c:val`，散点图取 `c:yVal`）。
    `categories` = 类别数（`c:cat`，散点图取 `c:xVal`），用于一致性校验。
    """
    types = _CHART_TYPE_RE.findall(xml_text)
    chart_type = types[0] if types else "unknown"

    series_list: list[dict[str, Any]] = []
    # 逐个 `<c:ser>` 块取（非贪婪；`ser` 不嵌套，安全）。前缀可选（见 `_CHART_ELEMENT_PREFIX`）。
    for block in re.findall(
        rf"<{_CHART_ELEMENT_PREFIX}ser>.*?</{_CHART_ELEMENT_PREFIX}ser>", xml_text, re.S
    ):
        name_match = re.search(
            rf"<{_CHART_ELEMENT_PREFIX}tx>.*?<{_CHART_ELEMENT_PREFIX}v>(.*?)"
            rf"</{_CHART_ELEMENT_PREFIX}v>",
            block,
            re.S,
        )
        name = (name_match.group(1) if name_match else "").strip()

        val_block = _first_block(block, _VALUE_TAGS)
        points = _count_cached_points(val_block) if val_block else 0

        cat_block = _first_block(block, _CATEGORY_TAGS)
        categories = _count_cached_points(cat_block) if cat_block else 0

        series_list.append({"name": name, "points": points, "categories": categories})

    return {"type": chart_type, "series": series_list}


def inspect_charts(path: Path) -> list[dict[str, Any]] | None:
    """读取 pptx，返回逐图表事实。`None` = 无法读取（上层记 not_checked）。

    返回 `[{"page": int, "part": str, "type": str, "series": [...]}]`。
    `page` 是从 1 开始的页码（能归页的才有；归不到页的记 0）。
    """
    if not path.exists() or not path.is_file():
        return None
    if path.suffix.lower() != ".pptx":
        return None

    try:
        with zipfile.ZipFile(path) as archive:
            # 建立 part → 页码 的映射
            slide_names = [
                name for name in archive.namelist()
                if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)
            ]
            slide_names.sort(
                key=lambda name: int(re.search(r"(\d+)", name.split("/")[-1]).group(1))
            )
            part_to_page: dict[str, int] = {}
            for page_number, slide_name in enumerate(slide_names, start=1):
                short = slide_name.split("/")[-1]
                for part in _slide_chart_targets(archive, short):
                    part_to_page.setdefault(part, page_number)

            found: list[dict[str, Any]] = []
            for part in _chart_parts(archive):
                try:
                    xml_text = archive.read(part).decode("utf-8", errors="replace")
                except KeyError:
                    continue
                parsed = _parse_chart(xml_text)
                parsed["part"] = part
                parsed["page"] = part_to_page.get(part, 0)
                found.append(parsed)
            return found
    except (zipfile.BadZipFile, OSError):
        return None


# ---------------------------------------------------------------------------
# ★`.svg` 路径（task-26b-1）：从几何反推事实
#
# ⚠️ 这是【过渡实现】，依赖当前渲染器的实现约定（R-33 家族）。
# 根解是 task-33（`chart.py` 写出机器可读数据 + 轴刻度挂 `class="chart-axis-tick"`）。
# 判据为何仍需这一层：见模块 docstring「为什么必须做」。
# ---------------------------------------------------------------------------

#: 从 `<tag ...>` 里取标签名与属性串。
#:
#: ⚠️ 属性串用 `[^>]*` 而**不是** `.*?` —— 后者在属性值含 `>` 时会回溯。
_SVG_TAG_RE = re.compile(r"<(?P<tag>[a-zA-Z][\w:-]*)(?P<attrs>[^>]*)>?")

#: `<text …>` 起始 / `</text>` 结束 —— **一个正则同时匹配两种标记**，单趟扫描。
#:
#: ## ★为什么必须是"单趟"（我在这里栽了两次）
#:
#: **第一版**：`<text(?P<attrs>[^>]*)>(?P<text>.*?)</text>` 配 `re.S`。
#: 每个**未闭合**的 `<text` 都会让 `.*?</text>` 从该位置扫到文件尾再回溯
#: ⇒ **O(n²)**。实测 20,000 个未闭合标签（360 KB）→ **17,194 ms**
#: （格式正确的同样数量只要 60 ms）。
#:
#: **第二版**：改成"先 `finditer` 找 `<text`，再对每个 `source.find('</text>')`"。
#: **仍然 O(n²)** —— 因为文件里**一个 `</text>` 都没有**时，
#: 每次 `find` 都要扫到串尾。实测 50,000 个 → **9,900 ms**（只快了 1.7 倍）。
#:
#: **第三版（本版）**：**一个正则匹配两种标记，单趟配对** ⇒ 真 O(n)。
#:
#: ⚠️ **这是"我以为修好了、其实只是变快了一点"的活例**：
#: 第二版从 17.2 s 降到 9.9 s 看起来"有效"，但那只是常数因子 ——
#: **若我只测到 20,000 就收手，我会把 O(n²) 当成已修**。
#: ⇒ 教训：**验证性能修复必须给出增长曲线，不能只看单点变快**（R-25 的推广）。
_SVG_TEXT_SCAN_RE = re.compile(r"<text(?P<attrs>[^>]*)>|</text>")

#: `text-anchor="start"` 的文本（图例文字与**标题**都是它）。
#: ⚠️ 必须与图例色块按 y 配对后才能当系列名 —— 标题也是 `start`。
_STARTS_RE = re.compile(r'<text([^>]*text-anchor="start"[^>]*)>')

#: **纯序号类目**：`1`/`01`/`1.0` 形式的连续整数。
#: 用于识别 R-60/A2 的"渲染器编造序号"。⚠️ 单独**不构成** fail（月份 1/2/3 合法）。
_PURE_INDEX_RE = re.compile(r"^\d+(?:\.0+)?$")

#: `text-anchor` 的两种取值 → 语义。
#: ⚠️ **这是当前渲染器的实现约定**（左轴刻度用 `end`、类目标签用 `middle`）。
_ANCHOR_AXIS = "end"
_ANCHOR_CATEGORY = "middle"


def _svg_attr(attrs: str, name: str) -> str | None:
    found = re.search(rf'\b{re.escape(name)}="([^"]*)"', attrs)
    return found.group(1) if found else None


def _svg_attr_float(attrs: str, name: str) -> float | None:
    raw = _svg_attr(attrs, name)
    if raw is None:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def svg_chart_facts(source: str) -> dict[str, Any] | None:
    """从 SVG 源码**恢复**图表事实（**不判定**，判定在 `_svg_flattening_hits`）。

    返回 `None` = 不是 SVG（或无法解析）⇒ 上层记 `not_checked`。

    返回结构：
    ```
    {
      "categories": [str, ...],       # text-anchor="middle" 且在下方的标签（Q1 见下）
      "ticks": [(value:str, y:float), ...],   # text-anchor="end" 的轴刻度
      "bars": [(x, y, width, height, fill), ...],  # 底边落在基线上的柱
      "series_values": {fill: [(x, value), ...]},  # 按颜色分组的反推数值
      "series_count": int,
      "legend_swatches": int,
      "chart_type_hint": str,
    }
    ```

    ## 三个**实测踩到的**陷阱（都在这里处理了）

    **① 图例色块也是 `<rect>`。** 实测 `D_flat_9bars.svg`：按 `fill` 分组会多出
    3 个图例方块，反推出的值变成 `1430.6 / 1271.3 / 1196.0`（**全错**）。
    ⇒ 用「**底边落在基线上**」排除图例（图例方块浮在右上角）。

    **② 背景白矩形也是 `<rect>`**（`0,0,960,540` 铺满画布）⇒
    「底边在基线」对它不成立（其底边 540 ≠ 494），故被同一条规则排除。

    **③ 轴刻度是【真实数值文本】**，不是类目。
    实测：`end` 侧是 `['0','320','640','960','1280']`，`middle` 侧才是
    `['东片区','西片区','南片区']`。
    ⇒ 用 `text-anchor` 区分。⚠️ 但这正是"当前实现约定"（R-33）。
    """
    if not isinstance(source, str) or not _SVG_ROOT_RE.search(source):
        return None

    ticks: list[tuple[str, float]] = []
    middle_labels: list[tuple[str, float, float]] = []

    def _consume_text(attrs: str, raw_text: str) -> None:
        """把一个已配对的 `<text>` 节点归类为轴刻度或类目标签。"""
        text = re.sub(r"<[^>]+>", "", raw_text).strip()
        if not text:
            return
        anchor = _svg_attr(attrs, "text-anchor")
        y = _svg_attr_float(attrs, "y")
        x = _svg_attr_float(attrs, "x")
        if anchor == _ANCHOR_AXIS and y is not None:
            ticks.append((text, y))
        elif anchor == _ANCHOR_CATEGORY and y is not None and x is not None:
            middle_labels.append((text, x, y))

    # ★**单趟**扫描（真 O(n)）：一个正则同时匹配 `<text …>` 与 `</text>`。
    # 见 `_SVG_TEXT_SCAN_RE` 的注释 —— 前两版都是 O(n²)，且第二版"看起来修好了"。
    pending_attrs: str | None = None
    pending_start = 0
    for match in _SVG_TEXT_SCAN_RE.finditer(source):
        if match.group("attrs") is None:
            # 结束标记 `</text>`：与最近一个未配对的起始标记配对
            if pending_attrs is None:
                continue  # 孤立的 `</text>`：忽略
            _consume_text(pending_attrs, source[pending_start:match.start()])
            pending_attrs = None
        else:
            # 起始标记。⚠️ 若上一个还没配对（未闭合），**丢弃它**并从新的开始 ——
            # 这样既不会把两个节点粘成一个，也不会有任何"扫到串尾"的操作。
            pending_attrs = match.group("attrs")
            pending_start = match.end()
    # 文件结束时仍未闭合的 `<text>`：**丢弃**（无法判定它到哪里结束）

    rects: list[tuple[float, float, float, float, str]] = []
    for match in _SVG_TAG_RE.finditer(source):
        if match.group("tag").lower() != "rect":
            continue
        attrs = match.group("attrs")
        x = _svg_attr_float(attrs, "x")
        y = _svg_attr_float(attrs, "y")
        width = _svg_attr_float(attrs, "width")
        height = _svg_attr_float(attrs, "height")
        if None in (x, y, width, height):
            continue
        fill = _svg_attr(attrs, "fill") or ""
        rects.append((x, y, width, height, fill))

    # 基线 = 数值最小的那条轴刻度的 y（通常是最底部的 0 刻度）。
    baseline = max((y for _, y in ticks), default=None)

    bars: list[tuple[float, float, float, float, str]] = []
    if baseline is not None and rects:
        for x, y, width, height, fill in rects:
            bottom = y + height
            if abs(bottom - baseline) <= 0.51:
                bars.append((x, y, width, height, fill))

    # 图例色块：正方形、且**不**贴基线（浮在上方）。记录其**垂直中心**用于配对文字。
    legend_rects: list[tuple[float, float]] = []
    if baseline is not None:
        for x, y, width, height, fill in rects:
            bottom = y + height
            if abs(bottom - baseline) > 0.51 and abs(width - height) <= 0.51:
                legend_rects.append((x, y + height / 2.0))
    legend_swatches = len(legend_rects)

    # ★图例**文字**：与图例色块**垂直居中对齐**的 `text-anchor="start"` 文本。
    # ⚠️ 必须按 y 配对，不能把所有 `start` 文本都当图例 ——
    # 图表**标题**也是 `start`（实测 `x=70, y=26`），会把标题混进系列名。
    legend_names: list[str] = []
    if legend_rects:
        for match in _STARTS_RE.finditer(source):
            attrs = match.group(1)
            y = _svg_attr_float(attrs, "y")
            if y is None:
                continue
            if any(abs(y - centre) <= 0.51 for _x, centre in legend_rects):
                raw = source[match.end():source.find("</text>", match.end())]
                name = re.sub(r"<[^>]+>", "", raw).strip()
                if name:
                    legend_names.append(name)

    # 按颜色分组 → 每个颜色是一个系列
    by_fill: dict[str, list[tuple[float, float]]] = {}
    for x, y, width, height, fill in bars:
        if not fill or fill.upper() in ("#FFFFFF", "#FFF", "WHITE", "NONE"):
            continue
        by_fill.setdefault(fill, []).append((x, y))

    # 反推数值：把柱顶的 y 按轴刻度线性映射回数值。
    series_values: dict[str, list[tuple[float, float]]] = {}
    if len(ticks) >= 2:
        ordered = sorted(((y, _to_float(text)) for text, y in ticks), key=lambda t: t[0])
        ordered = [(y, v) for y, v in ordered if v is not None]
        if len(ordered) >= 2:
            (y_lo, v_lo), (y_hi, v_hi) = ordered[0], ordered[-1]
            span = y_lo - y_hi
            if abs(span) > 1e-9:
                for fill, tops in by_fill.items():
                    recovered: list[tuple[float, float]] = []
                    for x, top in sorted(tops):
                        value = v_lo + (y_lo - top) / span * (v_hi - v_lo)
                        recovered.append((x, value))
                    series_values[fill] = recovered

    categories = [
        text for text, _x, y in sorted(middle_labels, key=lambda item: item[1])
        if baseline is None or y > baseline
    ]

    # 类型线索：靠元素形状判（**仅用于 detail 文案**，不参与判定）
    low = source.lower()
    if "<polyline" in low or (bars and "<circle" in low):
        hint = "line"
    elif "<path" in low and not bars:
        hint = "pie"
    elif bars:
        hint = "bar"
    else:
        hint = "unknown"

    return {
        "categories": categories,
        "ticks": ticks,
        "bars": bars,
        "series_values": series_values,
        "series_count": len(series_values),
        "legend_swatches": legend_swatches,
        "legend_names": legend_names,
        "chart_type_hint": hint,
    }


#: task-33 的**机器可读数据**载体：`<desc>` 里是**单行 JSON**。
#:
#: ## ★为什么这是根治方向（R-65 / R-33 家族）
#:
#: 条形图的数据值**不在 `<text>` 内容层里**，而在 `<rect>` 的 `y`/`height`
#: **几何**里。任何"只读文本层"的判据（`provenance` 的 R-57 修复）都**看不见**它们
#: ⇒ 材料数值全改错，`provenance` 仍 `pass`、两次 detail 逐字相同（**R-65**）。
#:
#: 几何反推（本模块 task-26b(1)）能读出来，但它**依赖当前渲染器的版式约定**
#: （轴刻度 `text-anchor="end"`、柱底贴基线、柱顶=数据值）—— 渲染器一改版式就
#: **静默失效**（**R-33**：判据挂在一个"当前实现的巧合"上）。
#:
#: **⇒ 渲染器显式写出契约（task-33），门禁读它 ⇒ 判据不再依赖版式约定。**
_DESC_RE = re.compile(r"<desc>(.*?)</desc>", re.S)

#: `categories` 为 `[]` 时表示**类目缺失**（渲染器如实留空，不再编造 `1..N`）。
#: ⚠️ 这是**确定性事实**，不是启发式 —— 它把 task-26b(1) 里那个
#: "纯序号可能是编造的、也可能是真实月份"的**歧义**彻底消掉了。


def svg_desc_payload(source: str) -> dict[str, Any] | None:
    """解析 task-33 的机器可读 `<desc>`；拿不到就返回 `None`。

    ## 取出步骤（**三步都不能省**）

    1. `re.search(r"<desc>(.*?)</desc>", source, re.S)` —— **单行 JSON**
    2. **`html.unescape()`** —— ⚠️ **它的作用是【让值正确】，不是【让解析成功】**
       （★实测，我原先写错了、Lead 核出后我更正）：

       | 数据 | 裸 parse（不 unescape）| 结果 |
       |---|---|---|
       | 纯中文（当前语料）| **成功** | **值也对** ⇒ `unescape` 无差别 |
       | 含 `<` / `&` | **仍然成功** | **值错了**：`东<片区>` 被读成 `'东&lt;片区&gt;'` |

       **原因**：XML 文本内容里只有 `<` 与 `&` **必须**转义，**引号不需要**
       ⇒ JSON 的 `"` 是**裸的**（合法 XML）。
       ⇒ **不 `unescape` 的失败形态是【静默的值损坏】，不是【解析异常】**
       —— 它不报错，只是给出错的名字（**R-41 家族**：不留痕地给错值）。
       ⇒ 故这一步是**【数据相关的防御性必需】**，不是"无条件必需"。
    3. `json.loads()`

    ## 为什么失败一律返回 `None` 而不是抛错

    调用方据此**降级到几何反推**（并标注 R-33 依赖），**绝不因此判 pass**。
    畸形/缺失的 `<desc>` 是"读不到契约"，不是"契约没问题"（宪法 6.5）。

    ## 校验（结构不符也返回 `None`）

    - 必须是 JSON **对象**
    - `series` 必须是**列表**，每项含 `name`（可为空串）与 `values`（数值列表）
    - 数值**必须能转成 float**（`1280.0` 与 `1280` 都接受 —— 按**数值**比对，
      **不按字符串**比对，R-60/R-64 同族）
    """
    if not isinstance(source, str):
        return None
    match = _DESC_RE.search(source)
    if match is None:
        return None
    try:
        data = json.loads(html.unescape(match.group(1)))
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None

    raw_series = data.get("series")
    if not isinstance(raw_series, list):
        return None

    series: list[dict[str, Any]] = []
    for entry in raw_series:
        if not isinstance(entry, Mapping):
            return None
        values_raw = entry.get("values")
        if not isinstance(values_raw, list):
            return None
        values: list[float] = []
        for value in values_raw:
            number = _to_float(value)
            if number is None:
                return None
            values.append(number)
        series.append({"name": str(entry.get("name") or ""), "values": values})

    categories_raw = data.get("categories")
    categories = (
        [str(item) for item in categories_raw]
        if isinstance(categories_raw, list)
        else []
    )

    return {
        "chart_type": str(data.get("chart_type") or ""),
        "title": str(data.get("title") or ""),
        "categories": categories,
        "series": series,
    }


def _materials_numbers(materials: Any) -> list[float] | None:
    """把材料正文里出现的**数值**抽出来（R-65 的独立来源）。

    ## ⚠️ 为什么按**数值**抽，而不是按字符串找

    材料里写 `1280`，`<desc>` 里是 `1280.0` —— **按字符串比对会误报**
    （R-60/R-64 同族：`1280` vs `1280.0` 是同一个数）。

    ## ⚠️ 为什么先去掉千分位再抽

    材料里可能写 `2,622.6`，直接抽会得到 `2` 与 `622.6` 两个错数。

    ## 拿不到材料 → `None`（调用方据此 `not_checked`，绝不 pass）
    """
    try:
        from bonsai_office.gates import provenance as provenance_module

        text = provenance_module.materials_text(materials)
    except Exception:  # noqa: BLE001 —— 材料模块不可用 ⇒ 视为拿不到
        return None
    if not isinstance(text, str) or not text.strip():
        return None

    cleaned = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)  # 去千分位
    numbers: list[float] = []
    for token in re.findall(r"-?\d+(?:\.\d+)?", cleaned):
        number = _to_float(token)
        if number is not None:
            numbers.append(number)
    return numbers or None


def _grounded_in_materials(value: float, numbers: Sequence[float]) -> bool:
    """`value` 是否能在材料数值里找到（**按数值**、带相对容差）。"""
    for candidate in numbers:
        if abs(value - candidate) <= max(abs(value), abs(candidate), 1.0) * 1e-6:
            return True
    return False


def _to_float(text: str) -> float | None:
    """把轴刻度文本转成数值（千分位/百分号/单位后缀都容忍）。"""
    cleaned = re.sub(r"[,\s，]", "", str(text))
    cleaned = cleaned.replace("%", "")
    found = re.match(r"^[-+]?\d*\.?\d+", cleaned)
    if not found:
        return None
    try:
        return float(found.group(0))
    except ValueError:
        return None


def _is_pure_index_sequence(labels: Sequence[str]) -> bool:
    """类目是否为 `1..N` 的连续纯序号（R-60/A2 的"渲染器编造"特征）。

    ⚠️ **单独不构成 fail** —— 真实类目**可以**是月份 `1/2/3`。
    """
    if len(labels) < 2:
        return False
    numbers: list[float] = []
    for label in labels:
        text = str(label).strip()
        if not _PURE_INDEX_RE.match(text):
            return False
        try:
            numbers.append(float(text))
        except ValueError:
            return False
    return numbers == [float(i + 1) for i in range(len(numbers))]


def _svg_flattening_hits(facts: Mapping[str, Any], where: str) -> tuple[list[str], str]:
    """判定 SVG 的**压平形态**（R-56 / R-60-A2）。返回 `(hits, verdict)`。

    `verdict` ∈ `{"fail", "ok", "not_checked"}`。

    ## ★两个信号都**不可单独**判 fail（R-55 论证，附对抗构造）

    - **信号 A**：**没有可用的类目标签** —— 要么是纯序号 `1..N`，
      要么**压根是空的**。⚠️ 两者都**可能合法**：
      真实月份类目就是 `1/2/3`，而 `categories` 在契约里是**可选字段**
      （`ChartBlock.required = ['type','chart_type','series']`）。
    - **信号 B**：**≥2 个系列的数据完全相同**。⚠️ 也**可能合法**：
      两个片区产量恰好相同是真实存在的。

    ## 判定规则（**A 且 B** 才 fail）

    | 信号 A | 信号 B | 结果 |
    |---|---|---|
    | ✔ | ✔ | **fail**（R-56 实测形态）|
    | ✔ | ✘ | `not_checked`（可能只是没标签 / 月份类目）|
    | ✘ | ✔ | `not_checked`（可能只是数据恰好相同）|
    | ✘ | ✘ | ok |

    **单个信号很弱，合起来很强**：一份**没有 x 轴标签**且**各系列数据逐值相同**
    的图 —— 两个巧合同时发生的概率极低，而这正是 R-56 实录的形态
    （模型把类目名塞进了 `series.name`，数值原样重复成 3 个系列）。

    ## ★post-task-31 的可达性变化（**如实记录**）

    task-31 修掉了 R-60/A2（`categories` 缺失时**不再编造** `1/2/3`，改为空标签）。
    **⇒ 信号 A 的"纯序号"分支在新产物上【不再可达】**（老产物仍可达，实测
    `D_flat_9bars.svg` / `A_lead_materials.svg` 仍判 fail）。
    新产物上信号 A 走的是"**标签为空**"分支。

    保留纯序号分支的理由：① 老产物仍需它；② task-32 正在改
    `pptx_writer`/`docx_writer` 的**同源** `str(i+1)` 出口。
    **不是死代码，但在新 SVG 链路上不可达** —— 如实记录，不粉饰。
    """
    hits: list[str] = []
    categories = [str(item) for item in (facts.get("categories") or [])]
    series_values: Mapping[str, list[tuple[float, float]]] = (
        facts.get("series_values") or {}
    )

    index_like = _is_pure_index_sequence(categories)
    # ★post-task-31 的可观察形态：类目标签**完全缺失**（渲染器不再编造）
    labels_absent = not categories
    no_usable_labels = index_like or labels_absent

    # 信号 B：把各系列的数值序列规范化后比较
    normalized: dict[str, tuple[float, ...]] = {}
    for fill, points in series_values.items():
        values = tuple(round(value, 4) for _x, value in points)
        if len(values) >= 2:
            normalized[fill] = values
    identical_series = 0
    if len(normalized) >= 2:
        seen: dict[tuple[float, ...], int] = {}
        for values in normalized.values():
            seen[values] = seen.get(values, 0) + 1
        identical_series = sum(count for count in seen.values() if count >= 2)

    flat_data = identical_series >= 1 and facts.get("series_count", 0) >= 2

    # ★信号 C（**第三个方向**的压平，我第三轮才通过对抗构造发现）：
    # **图例名与类目名重合** ⇒ 模型把「类目名」当成了「系列名」（R-56 的真实成因）。
    # 实测形态 `B_colon_materials.svg`：
    #     categories = ['东片区','西片区','南片区']
    #     series     = [{name:'东片区', values:[412,412,412]},
    #                   {name:'西片区', values:[398,398,398]},
    #                   {name:'南片区', values:[355,355,355]}]
    # ⇒ 图上 9 根柱，语义上只有 3 个数；且**每个系列沿类目方向恒定**（秩1）。
    #
    # ⚠️ 我的信号 B（**系列之间**数值相同）**抓不到它**（B 里系列之间是 412/398/355，不同）
    # —— 这是**另一个方向**的压平。**我第一版把这份产物当成了"正确对照"。**
    legend_names = [str(name) for name in (facts.get("legend_names") or [])]
    name_collision = (
        len(legend_names) >= 2
        and len(categories) >= 2
        and set(legend_names) == set(categories)
        and len(set(legend_names)) == len(legend_names)
    )

    # 每个系列**自身内部**是否恒定（秩1 特征：沿类目方向不变）
    series_self_constant = sum(
        1 for values in normalized.values() if len(set(values)) == 1
    )
    degenerate = (
        len(normalized) >= 2
        and series_self_constant == len(normalized)
        and len(categories) >= 2
    )

    count_note = (
        f"（类目 {len(categories)} 个、按颜色分出 {facts.get('series_count', 0)} 个系列、"
        f"图例方块 {facts.get('legend_swatches', 0)} 个）"
    )

    if name_collision and degenerate:
        hits.append(
            f"{where} · SVG 图表【压平·转置形态】：**图例名与类目名完全重合**"
            f"（{legend_names!r} vs {categories!r}）—— 模型把「类目名」当成了「系列名」"
            f"（plan R-56 的成因），且**每个系列沿类目方向恒定**"
            f"（{facts.get('series_count')} 个系列各自的值全相同）"
            f"⇒ 图上画了 {len(facts.get('bars') or [])} 根柱，"
            f"语义上只有 {len(normalized)} 个数据值"
            f"{count_note}"
        )
        return hits, "fail"

    if no_usable_labels and flat_data:
        if index_like:
            why = (
                f"类目是 `1..{len(categories)}` 的**纯序号**"
                f"（渲染器在 `categories` 缺失时会静默编造，plan R-60/A2）"
            )
        else:
            why = (
                "**完全没有类目标签**（`categories` 缺失，渲染器按 R-60/A2 的修复"
                "如实留空、不再编造序号）"
            )
        hits.append(
            f"{where} · SVG 图表【压平】：{why}，"
            f"且 {facts.get('series_count')} 个系列的数据**完全相同**"
            f"（plan R-56 实测形态：模型把类目名写进了 series.name，数值原样重复）"
            f"{count_note}"
        )
        return hits, "fail"

    if no_usable_labels or flat_data:
        return [], "not_checked"
    return [], "ok"


def check(
    artifact: Any = None,
    *,
    artifact_path: str | Path | None = None,
    kind: str | None = None,
    materials: Any = None,
    **_ignored: Any,
) -> dict[str, Any]:
    """检查项 `chart_data_points` 主入口（FR-016 / spec C-1）。

    `artifact_path` 优先（dispatch 明确传的产物路径）；为兼容直接调用也接受
    位置参数 `artifact`。

    ## 三条读取路径（`.pptx` / `.svg`×2）

    - `.pptx` → `c:numCache` 里的**缓存数字**（数据点真的写在 XML 里）
    - `.svg` + `<desc>` → **渲染器声明的机器可读数据**（task-33）
      ⇒ **确定性**，且能判"数值是否与材料一致"（**R-65 的修法**，需 `materials`）
    - `.svg` 无 `<desc>` → **几何反推**（数字编码在 `<rect>` 的 `y`/`height` 里，
      内容层 `<text>` 里一个数字也没有 —— 见模块 docstring / R-65）；
      ⚠️ 这条路径依赖当前渲染器的版式约定（R-33 家族），是**过渡实现**

    ## `materials`

    **只有 `.svg` + `<desc>` 路径会用它**（判数值溯源，R-65）。
    拿不到材料时该路径返回 `not_checked`（**绝不 pass**，宪法 6.3/6.5）——
    "有机器可读数据但没给材料"是**没法查**，不是**查过没问题**。

    ⚠️ 其余后缀（docx/xlsx）仍 `not_checked`：**不返回 pass** ——
    那会让它们的图表直接放行（宪法 6.5 fail-closed）。
    """
    target = artifact_path if artifact_path is not None else artifact
    if target is None:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            "未提供产物路径，无法判定图表数据点（fail-closed，宪法 6.5）",
        )

    path = Path(target)
    if not path.exists():
        return make_check_result(
            CHECK_NAME, "not_checked", f"产物不存在，无法判定图表数据点：{path}"
        )

    suffix = path.suffix.lower()

    if suffix == ".svg":
        return _check_svg(path, materials=materials)

    if suffix == ".docx":
        return _check_docx_charts(path)

    if suffix == ".xlsx":
        # ★task-59 接线（Lead 补完 —— gate-smith 写好了 `_check_xlsx` 但**没接进来**）：
        # 这正是 R-111 的形态 —— **"接线"与"实现"是两件必须同时做的事**。
        # 写完 `_check_xlsx` 而不在 `check()` 里分派，等于没写：
        # 实测 detail 仍报「判据未实现」，xlsx 仍不可交付。
        return _check_xlsx(path)

    if suffix != ".pptx":
        # 诚实的能力边界：不返回 pass —— 那会让其它后缀的图表直接放行。
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"**判据未实现**：本检查项目前只实现了 pptx / svg / docx / xlsx 的图表数据点判定，"
            f"收到 {suffix or '（无后缀）'}"
            "（⚠️ 指的是**本判据**未实现，**不是**「等某个任务交付」）："
            "按宪法 6.5 fail-closed 记为未检查，不得视为通过",
        )

    charts = inspect_charts(path)
    if charts is None:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"产物不是可解析的 pptx（zip/OOXML 读取失败），无法判定图表数据点：{path}",
        )

    if not charts:
        return make_check_result(
            CHECK_NAME,
            "pass",
            f"扫描 {path.name}：未发现任何图表，本检查项无可判定项（FR-016 空真）",
        )

    return _judge_chart_facts(charts, scanned=f"{path.name}")


def _judge_chart_facts(charts: Sequence[dict[str, Any]], *, scanned: str) -> dict[str, Any]:
    """对一组图表事实做统一判定。**pptx / docx / xlsx 共用这一份**。

    抽出来的理由：判据只该有一份。历史上 pptx 有校验、docx/xlsx 没有，
    于是同一件事（图表数据点够不够）在不同产物上结论不同 ——
    这类"同一判据多份实现"正是 R-211 那一族缺陷的共同形态。
    """
    findings: list[tuple[str, str]] = []
    for chart in charts:
        where = f"第{chart['page']}页" if chart.get("page") else chart["part"]
        series = chart["series"]

        if not series:
            findings.append(
                (
                    "没有任何数据系列",
                    f"{where} · 图表（{chart['type']}）没有任何数据系列，无法成图"
                    f"（FR-016；`{chart['part']}`）",
                )
            )
            continue

        for index, one in enumerate(series, start=1):
            label = one["name"] or f"系列#{index}"
            if one["points"] < MIN_CHART_DATA_POINTS:
                findings.append(
                    (
                        "数据点不足",
                        f"{where} · 图表「{label}」可用于成图的数据点不足"
                        f"（{one['points']} 个，要求 ≥{MIN_CHART_DATA_POINTS} 个，"
                        f"config.MIN_CHART_DATA_POINTS / spec C-1）",
                    )
                )
            # 类别数与点数不一致 → 轴标签与数据错位（旧项目实测缺陷）
            if one["categories"] and one["categories"] != one["points"]:
                findings.append(
                    (
                        "类别数与点数不一致",
                        f"{where} · 图表「{label}」类别数 {one['categories']} "
                        f"与数据点数 {one['points']} 不一致，轴标签会与数据错位",
                    )
                )

    total_series = sum(len(chart["series"]) for chart in charts)
    if findings:
        return _fail_from_findings(
            f"扫描 {scanned}：{len(charts)} 个图表 / {total_series} 个数据系列", findings
        )

    fewest = min(
        (one["points"] for chart in charts for one in chart["series"]), default=0
    )
    types = sorted({chart["type"] for chart in charts})
    return make_check_result(
        CHECK_NAME,
        "pass",
        f"扫描 {scanned}：{len(charts)} 个图表 / {total_series} 个数据系列，"
        f"最少的一组 {fewest} 个数据点（要求 ≥{MIN_CHART_DATA_POINTS}）；"
        f"类型：{'、'.join(types)}",
    )


def _desc_flattening_findings(
    categories: Sequence[str],
    named_series: Sequence[tuple[str, Sequence[float]]],
    *,
    where: str,
    bar_count: int,
) -> list[tuple[str, str]]:
    """用**渲染器声明的** `categories` / `series[].name` 判压平（task-26b-2）。

    ## ★与几何路径的区别：这里**没有歧义**

    几何路径（26b-1）必须靠启发式：类目是不是"编造的序号"只能猜
    （真实月份类目也是 `1/2/3`）⇒ 两个信号都成立才敢 fail，否则 `not_checked`。

    **`<desc>` 把这件事变成了确定性事实**：
    `categories: []` 就是**缺失**（渲染器按 R-60/A2 修复如实留空）；
    `series[].name` 就是**模型给的系列名**，不用再从图例文字反推。
    ⇒ 判据不再依赖版式约定（消掉 R-33 家族的一个依赖）。

    ## 三个形态（都要求 ≥2 个类目，否则"沿类目恒定"是必然的）

    | 信号 | 内容 | 判 fail 的条件 |
    |---|---|---|
    | A | 类目缺失（`[]`）或纯序号 | A ∧ B |
    | B | ≥2 个系列的数值序列**完全相同** | A ∧ B |
    | C | **系列名集合 == 类目名集合** | C ∧ D |
    | D | 每个系列**自身恒定**（秩1）| C ∧ D |
    """
    findings: list[tuple[str, str]] = []
    labels = [str(item) for item in categories]
    index_like = _is_pure_index_sequence(labels)
    labels_absent = not labels
    no_usable_labels = index_like or labels_absent

    normalized: dict[str, tuple[float, ...]] = {}
    for name, values in named_series:
        rounded = tuple(round(value, 4) for value in values)
        if len(rounded) >= 2:
            normalized[name] = rounded

    identical_series = 0
    if len(normalized) >= 2:
        seen: dict[tuple[float, ...], int] = {}
        for values in normalized.values():
            seen[values] = seen.get(values, 0) + 1
        identical_series = sum(count for count in seen.values() if count >= 2)

    count_note = (
        f"（`<desc>` 声明：类目 {len(labels)} 个、系列 {len(named_series)} 个、"
        f"数据点 {sum(len(values) for _name, values in named_series)} 个、"
        f"图上 {bar_count} 根柱）"
    )

    # 信号 C ∧ D：转置/秩1
    series_names = [name for name, _values in named_series]
    name_collision = (
        len(series_names) >= 2
        and len(labels) >= 2
        and set(series_names) == set(labels)
        and len(set(series_names)) == len(series_names)
    )
    self_constant = sum(
        1 for values in normalized.values() if len(set(values)) == 1
    )
    degenerate = (
        len(normalized) >= 2
        and self_constant == len(normalized)
        and len(labels) >= 2
    )
    if name_collision and degenerate:
        findings.append(
            (
                "图例名与类目名重合",
                f"{where} · SVG 图表【压平·转置形态】（`<desc>` 确定性判定）："
                f"**系列名与类目名完全重合**（{series_names!r} vs {labels!r}）——"
                "模型把「类目名」当成了「系列名」（plan R-56 的成因），"
                "且**每个系列沿类目方向恒定**"
                f"⇒ 图上 {bar_count} 根柱，语义上只有 {len(normalized)} 个数据值"
                f"{count_note}",
            )
        )

    # 信号 A ∧ B：跨系列压平
    if no_usable_labels and identical_series >= 1 and len(named_series) >= 2:
        why = (
            f"`<desc>` 里 `categories` 是**空列表**（渲染器按 R-60/A2 的修复"
            "如实留空、不再编造序号）"
            if labels_absent
            else f"`<desc>` 里 `categories` 是 `1..{len(labels)}` 的**纯序号**"
        )
        findings.append(
            (
                "压平形态",
                f"{where} · SVG 图表【压平】（`<desc>` 确定性判定）：{why}，"
                f"且 {len(named_series)} 个系列的数值**完全相同**"
                "（plan R-56 实测形态：模型把类目名写进了 series.name，数值原样重复）"
                f"{count_note}",
            )
        )

    return findings


def _check_svg_with_desc(
    path: Path,
    facts: dict[str, Any],
    desc: Mapping[str, Any],
    materials: Any,
) -> dict[str, Any]:
    """★`<desc>` 路径（task-33 / 26b-2）：**确定性**判定，不依赖版式约定。

    ## 这条路径比几何路径强在哪

    1. **类目是否缺失**是渲染器声明的事实，不用猜（消掉 R-33 的一个依赖）
    2. **系列名**来自契约，不用从图例文字反推（消掉"标题混进图例"那类陷阱）
    3. **数值**来自契约 ⇒ 可以做几何路径做不到的事：
       **判「数值是否与材料一致」**（★这正是 **R-65** 的修法）
    """
    categories = list(desc.get("categories") or [])
    raw_series = list(desc.get("series") or [])
    named_series: list[tuple[str, list[float]]] = []
    for index, entry in enumerate(raw_series, start=1):
        name = str(entry.get("name") or f"系列#{index}")
        named_series.append((name, list(entry.get("values") or [])))

    bar_count = len(facts.get("bars") or [])
    total_points = sum(len(values) for _name, values in named_series)
    scan_note = (
        f"扫描 {path.name}：读到渲染器声明的**机器可读数据**（`<desc>`，task-33）："
        f"{len(categories)} 个类目、{len(named_series)} 个系列、"
        f"{total_points} 个数据点（图表类型 {desc.get('chart_type')!r}）"
    )

    findings: list[tuple[str, str]] = []

    # ① 数据点是否够（与 pptx 路径同口径）
    for name, values in named_series:
        if len(values) < MIN_CHART_DATA_POINTS:
            findings.append(
                (
                    "数据点不足",
                    f"SVG 图表「{name}」可用于成图的数据点不足"
                    f"（{len(values)} 个，要求 ≥{MIN_CHART_DATA_POINTS} 个，"
                    f"config.MIN_CHART_DATA_POINTS / spec C-1）",
                )
            )

    # ② 压平 / 转置（确定性）
    findings.extend(
        _desc_flattening_findings(
            categories, named_series, where="SVG", bar_count=bar_count
        )
    )

    # ②b ★渲染器**自相矛盾**：`<desc>` 声明的值 vs 它**实际画出来**的几何
    #
    # 为什么值得单独一条：`<desc>` 是渲染器的**自我声明**。
    # 若声明与几何不符，说明渲染器在"说的"和"做的"之间漂移了 ——
    # 这既是真实缺陷，也**正是 R-33 家族要防的漂移**。
    # ⚠️ 只在**几何能恢复出柱子**时比（饼图/折线图几何路径不支持 ⇒ 跳过，
    #    不是"比过了没问题"）；且按**数值多重集**比，不受系列顺序影响。
    geometry_values = sorted(
        round(value, 4)
        for points in (facts.get("series_values") or {}).values()
        for _x, value in points
    )
    declared_values = sorted(
        round(value, 4) for _name, values in named_series for value in values
    )
    # ★R-272（外部审查 B-3）：容差必须**从像素量化推出**，不能写死相对比例。
    #
    # 几何反推是 `value = v_lo + (y_lo - top) / span * (v_hi - v_lo)`，
    # 而 `top` 只保留到 **0.01px** ⇒ 反推数值的误差是
    #       `(0.01 / span) * (v_hi - v_lo)`
    # 这个误差**与数值大小无关**，只取决于「值域 / 像素跨度」。
    #
    # 旧实现 `max(|v|)*1e-3` 的后果（两个方向都错）：
    #   · 大值 10000 ⇒ 容差 10.0 —— **过松**，差 1 也放过；
    #   · 小值 0.004 ⇒ 容差 0.001 —— **过紧**，同轴有 10000 时小值会被画成 0。
    # ⇒ 大小量级混在同一轴时**系统性误报**（审查实测 121/200）。
    #   ⚠️ 注意：放宽的方向是"按量化误差放宽"，不是"整体调松" ——
    #   量化误差之外的真实漂移仍然会被抓住（见下方 `mismatched` 仍用严格比较）。
    quantization_eps = 0.0
    _ticks = facts.get("ticks") or []
    _pairs = sorted(
        ((_y, _to_float(_t)) for _t, _y in _ticks if _to_float(_t) is not None),
        key=lambda pair: pair[0],
    )
    if len(_pairs) >= 2:
        (_y_lo, _v_lo), (_y_hi, _v_hi) = _pairs[0], _pairs[-1]
        _span = abs(_y_lo - _y_hi)
        if _span > 1e-9:
            # 2× 余量：渲染器可能四舍五入到 0.01px 后再被我们 round(4) 一次
            quantization_eps = abs(_v_hi - _v_lo) / _span * 0.01 * 2.0

    if geometry_values and declared_values and len(geometry_values) == len(declared_values):
        mismatched = [
            (drawn, declared)
            for drawn, declared in zip(geometry_values, declared_values)
            if abs(drawn - declared)
            > max(max(abs(drawn), abs(declared), 1.0) * 1e-3, quantization_eps)
        ]
        if mismatched:
            findings.append(
                (
                    "渲染器自相矛盾",
                    f"SVG · **渲染器声明与它画出来的几何不一致**："
                    f"`<desc>` 声明 {declared_values!r}，"
                    f"但从 `<rect>` 几何反推出来的是 {geometry_values!r}"
                    f"（{len(mismatched)} 处不符，例如 {mismatched[:3]!r}）。"
                    "⇒ 渲染器「说的」与「做的」漂移了（R-33 家族要防的正是这种漂移）",
                )
            )

    if findings:
        return _fail_from_findings(scan_note, findings)

    # ③ ★R-65：数值是否与**材料**一致（材料是独立来源）
    all_values = [value for _name, values in named_series for value in values]
    numbers = _materials_numbers(materials) if materials is not None else None
    if numbers is None:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"{scan_note}；**数值是否与材料一致：未检查** —— "
            "本判据需要材料作为**独立来源**（宪法 6.3/6.5：缺输入不得判 pass）。"
            "⚠️ 有 `<desc>` 说明渲染器已如实写出数据，"
            "但「写出来的值对不对」仍需材料才能判（这正是 R-65 的修法）",
        )

    ungrounded = [
        value for value in all_values if not _grounded_in_materials(value, numbers)
    ]
    if all_values and not ungrounded:
        return make_check_result(
            CHECK_NAME,
            "pass",
            f"{scan_note}；**全部 {len(all_values)} 个数值都能在材料里找到**"
            f"（按**数值**比对，非字符串 —— `1280.0` 与材料里的 `1280` 视为同一个数）；"
            f"类目 = {categories!r}；系列 = "
            f"{[(name, [round(v, 2) for v in values]) for name, values in named_series]!r}。"
            "数据来源 = 渲染器声明的 `<desc>`（**确定性**，不依赖版式约定）",
        )

    if len(all_values) >= 2 and len(ungrounded) == len(all_values):
        # ★R-65 的原症状：材料数值全改错，图照旧 ⇒ 现在能判 fail
        return _fail_from_findings(
            scan_note,
            [
                (
                    "数值与材料不符",
                    f"SVG · 图表里 **{len(all_values)} 个数值一个都不在材料里**："
                    f"{[round(v, 2) for v in all_values]!r}；"
                    f"材料里出现的数值是 {sorted(set(numbers))[:12]!r}"
                    f"（共 {len(numbers)} 个）。"
                    "⇒ 图表数据**无据可依**（plan R-65：材料数值被改错而门禁全绿）",
                )
            ],
        )

    return make_check_result(
        CHECK_NAME,
        "not_checked",
        f"{scan_note}；**部分数值不在材料里**（{len(ungrounded)}/{len(all_values)} 个）："
        f"{[round(v, 2) for v in ungrounded]!r}。"
        "⚠️ 不判 fail 也不判 pass —— 有些值可能是**派生值**"
        "（合计、占比、均值等合法地不逐字出现在材料里，R-67 同族）"
        "⇒ 只其一成立时刻意不下结论（R-55 防误杀）",
    )


#: docx 里承载图表的部件名特征。
#:
#: ★★R-89（`not_checked` 只应表示【判不了】，不应表示【没去看】）：
#: 判定"这份 docx 有没有图"**不需要**实现完整的 docx 图表抽取 ——
#: 只要**数一数 zip 里的图表部件**就能**正面**回答。
_DOCX_CHART_PART_RE = re.compile(r"chart|embed|graphic", re.IGNORECASE)

#: xlsx 里"图表相关"部件的判据（与 docx 同口径，但部件路径不同）。
_XLSX_CHART_PART_RE = re.compile(r"chart", re.IGNORECASE)

#: xlsx 图表的**数据引用**形态：`<numRef><f>'数据'!$B$2:$B$4</f></numRef>`
#: （openpyxl 只写引用，**不写 `numCache`** —— 数据点真身在工作表单元格里）
_SHEET_RANGE_RE = re.compile(r"<f>(.*?)</f>", re.S)
_A1_RANGE_RE = re.compile(
    r"^\s*(?:'(?P<quoted>[^']+)'|(?P<plain>[^!]+))!\s*\$?(?P<c1>[A-Za-z]+)\$?(?P<r1>\d+)"
    r"(?::\s*\$?(?P<c2>[A-Za-z]+)\$?(?P<r2>\d+))?\s*$"
)


def _column_index(letters: str) -> int:
    """A1 记法的列字母 → 0 起的列号（`A`→0、`B`→1、`AA`→26）。"""
    index = 0
    for char in letters.upper():
        index = index * 26 + (ord(char) - ord("A") + 1)
    return index - 1


def _range_cells(reference: str, sheets: Mapping[str, Any]) -> int | None:
    """把 `'数据'!$B$2:$B$4` 解析成**数值单元格个数**。`None` = 解不出。

    ★为什么 xlsx 必须走这条路径（而不是像 pptx 那样数 `numCache`）：

    | 写入器 | 图表数据点的**真身**在哪 |
    |---|---|
    | python-pptx（pptx） | **写在 chart part 的 `<c:numCache>` 里**（自包含缓存） |
    | openpyxl（xlsx） | **只在 chart part 里留一个引用**（`<numRef><f>…</f>`），真身在**工作表单元格** |

    实测 openpyxl 产物 `xl/charts/chart1.xml` **没有任何 `numCache`**
    ⇒ 若照搬 pptx 的"数缓存"路径，**每个 xlsx 图表都会被读成 0 个数据点**
    ⇒ **凭空 `fail`**（R-55 误杀）。⇒ 必须解引用，去工作表里数。

    ⚠️ 两种形态**都支持**：Excel 自己写的文件通常**同时**有 `numRef` 与 `numCache`，
    此时本函数优先用调用方给的缓存值（见 `_series_points`）。
    """
    match = _A1_RANGE_RE.match(reference)
    if match is None:
        return None
    sheet_name = match.group("quoted") or match.group("plain")
    sheet = sheets.get(sheet_name.strip())
    if sheet is None:
        return None

    column1 = _column_index(match.group("c1"))
    row1 = int(match.group("r1"))
    column2 = _column_index(match.group("c2")) if match.group("c2") else column1
    row2 = int(match.group("r2")) if match.group("r2") else row1
    if column2 < column1 or row2 < row1:
        return None

    cells = sheet.get("grid") or []
    count = 0
    for row_index in range(row1, row2 + 1):
        if row_index > len(cells):
            break
        row = cells[row_index - 1]
        for column_index in range(column1, column2 + 1):
            if column_index >= len(row):
                break
            value = row[column_index]
            # ★只数**数值**单元格：数据点是数字，标题/表头文字不算
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                count += 1
    return count


def _series_points(block: str, sheets: Mapping[str, Any]) -> tuple[int, str]:
    """一个 `<ser>` 的数据点数 + 读数来源（`"cache"` / `"reference"` / `"none"`）。

    优先 `numCache`（自包含、不依赖工作表），缺失则解 `numRef` 引用。
    """
    val_block = _first_block(block, _VALUE_TAGS)
    if val_block is None:
        return 0, "none"
    cached = _count_cached_points(val_block)
    if cached:
        return cached, "cache"
    reference = _SHEET_RANGE_RE.search(val_block)
    if reference is not None:
        resolved = _range_cells(reference.group(1), sheets)
        if resolved is not None:
            return resolved, "reference"
    return 0, "none"


def inspect_sheet_charts(path: Path) -> dict[str, Any] | None:
    """读取 xlsx 的图表事实。`None` = **无法读取**（上层记 `not_checked`）。

    返回结构：
        {"parts": [str],                 # 全部 `xl/charts/chartN.xml`
         "part_count": int,              # 全部 zip 部件数（R-54 报扫描量用）
         "charts": [{"part": str, "type": str,
                     "series": [{"name", "points", "categories", "source"}]}]}

    ## ★R-50：本函数**不新造**图表解析

    - 部件枚举 → `_chart_parts(archive, directory="xl/charts")`（参数化，不是复制）
    - 系列/类型/点数解析 → **同一个 `_parse_chart()`**（xlsx 与 pptx 是**同一个
      DrawingML 图表 schema**；前缀差异由 `_CHART_ELEMENT_PREFIX` 吸收）
    - 单元格读取 → `real_table` 的 xlsx 部件读取（task-58 写的**同一套**
      `_sheet_parts` / `_cell_text`），**不是第三套**
    """
    if not path.exists() or not path.is_file():
        return None
    if path.suffix.lower() != ".xlsx":
        return None

    from bonsai_office.gates import real_table

    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            parts = _chart_parts(archive, directory="xl/charts")
            if not parts:
                return {"parts": [], "part_count": len(names), "charts": []}

            # ★复用 `real_table` 的工作表读取（含**单元格值**，不只是计数）
            sheets = real_table.read_sheet_cells(path)
            if sheets is None:
                return None

            charts: list[dict[str, Any]] = []
            for part in parts:
                try:
                    xml_text = archive.read(part).decode("utf-8", errors="replace")
                except Exception:  # noqa: BLE001 —— 单个部件坏了 = 整体读不出（fail-closed）
                    return None
                parsed = _parse_chart(xml_text)
                series_list = []
                for block in re.findall(
                    rf"<{_CHART_ELEMENT_PREFIX}ser>.*?</{_CHART_ELEMENT_PREFIX}ser>",
                    xml_text,
                    re.S,
                ):
                    name_match = re.search(
                        rf"<{_CHART_ELEMENT_PREFIX}tx>.*?"
                        rf"<{_CHART_ELEMENT_PREFIX}v>(.*?)</{_CHART_ELEMENT_PREFIX}v>",
                        block,
                        re.S,
                    )
                    points, source = _series_points(block, sheets)
                    cat_block = _first_block(block, _CATEGORY_TAGS)
                    categories = _count_cached_points(cat_block) if cat_block else 0
                    series_list.append({
                        "name": (name_match.group(1) if name_match else "").strip(),
                        "points": points,
                        "categories": categories,
                        "source": source,
                    })
                charts.append({
                    "part": part,
                    "type": parsed["type"],
                    "series": series_list,
                })
    except (zipfile.BadZipFile, OSError):
        return None
    except Exception:  # noqa: BLE001 —— 任何解析异常都按"读不出"处理（fail-closed）
        return None

    return {"parts": parts, "part_count": len(names), "charts": charts}


def _check_xlsx(path: Path) -> dict[str, Any]:
    """xlsx 的图表数据点判定（task-59 / FR-016 / spec C-1）。

    ## ★本任务的核心：`NOT_IMPLEMENTED` 在这里是**假的**（R-107）

    修复前 xlsx 落进 `check()` 的兜底分支，返回
    「**判据未实现**：本检查项目前只实现了 pptx / svg / docx 的图表数据点判定」。

    ⚠️ **那句话对 xlsx 不成立**：「**这个工作簿里有没有图表**」对 xlsx 是
    **完全可判定**的 —— 数 `xl/charts/` 下的部件即可，结论是**确定的事实**。
    ⇒ 它**不需要**另一套"xlsx 专属的图表数据点抽取"。
    **⇒ 这正是 R-107 的形态：把"没接线"说成"没实现"。**
    而代价是真实的：fail-closed 下 `not_checked` == **拒交**（R-83）
    ⇒ **任何 xlsx 都不可能被交付**。

    ## 与 docx 同口径（R-42：三种"不判"不得混用）

    | 情形 | 判定 | 理由 |
    |---|---|---|
    | **0 个图表部件** | **`pass`** | **空真**：正面证明"一个图表部件都没有"（与 pptx/docx 无图同口径） |
    | 有图表、全部系列 ≥`MIN_CHART_DATA_POINTS` | `pass` | 真判定通过 |
    | 有图表、任一系列 <3 点 / 无系列 | **`fail`** | FR-016 真违约 |
    | 有图表部件但**解不出数据点** | `not_checked` | **真的判不了**（fail-closed） |
    | zip/OOXML 读不出 | `not_checked` | 真的判不了 |

    ⚠️ **"0 个图表部件 ⇒ `pass`"不是放宽判据**：`pass` 只在
    **正面枚举全部 zip 部件并逐个匹配**之后给出，且 detail 报出核对量（R-54）。
    """
    info = inspect_sheet_charts(path)
    if info is None:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"产物不是可解析的 xlsx（zip/OOXML 读取失败），无法判定图表数据点：{path}",
        )

    if not info["charts"]:
        # ★空真 pass：与 docx / pptx 无图**完全同口径**（R-42）。
        return make_check_result(
            CHECK_NAME,
            "pass",
            f"扫描 {path.name}：**已核对全部 {info['part_count']} 个 zip 部件**，"
            "未发现任何图表相关部件（`xl/charts/` 下为空）"
            "⇒ 本检查项无可判定项（FR-016 空真，与 pptx/docx 无图同口径）",
        )

    findings: list[tuple[str, str]] = []
    undecidable: list[str] = []
    total_points = 0
    for chart in info["charts"]:
        where = chart["part"]
        series = chart["series"]
        if not series:
            findings.append((
                "没有任何数据系列",
                f"{where} · 图表（{chart['type']}）没有任何数据系列，无法成图"
                f"（FR-016）",
            ))
            continue
        for index, one in enumerate(series, start=1):
            label = one["name"] or f"系列#{index}"
            total_points += one["points"]
            if one["points"] == 0 and one["source"] == "none":
                # ★"解不出"≠"是 0 个"（R-41）：不得凭空判 fail
                undecidable.append(f"{where} · {label}（`numCache` 与 `numRef` 都取不到）")
                continue
            if one["points"] < MIN_CHART_DATA_POINTS:
                findings.append((
                    "数据点不足",
                    f"{where} · {label} 只有 {one['points']} 个数据点"
                    f"（要求 ≥{MIN_CHART_DATA_POINTS}，FR-016；读数来源：{one['source']}）",
                ))

    if findings:
        return make_check_result(
            CHECK_NAME,
            "fail",
            f"命中 {len(findings)} 处图表数据点违约（FR-016 / spec C-1）"
            f"（全工作簿实测图表部件 {len(info['parts'])} 个、"
            f"共 {total_points} 个数据点，要求每系列 ≥{MIN_CHART_DATA_POINTS}）",
            [detail for _, detail in findings],
        )

    if undecidable:
        # 有图表、且**没有**确定违约，但有的系列解不出 ⇒ 判不了（**不得 pass**）
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"工作簿含 {len(info['parts'])} 个图表部件，但其中 "
            f"{len(undecidable)} 个系列的数据点数**无法确定**"
            f"（`numCache` 与 `numRef` 都取不到）⇒ 无法判定是否达到 "
            f"≥{MIN_CHART_DATA_POINTS} 个数据点。按宪法 6.5 fail-closed 记为未检查，"
            "不得视为通过",
            undecidable,
        )

    return make_check_result(
        CHECK_NAME,
        "pass",
        f"扫描 {path.name}：{len(info['parts'])} 个图表部件、"
        f"{sum(len(c['series']) for c in info['charts'])} 个数据系列，"
        f"共 {total_points} 个数据点，每系列均 ≥{MIN_CHART_DATA_POINTS}（FR-016 / spec C-1）",
    )


def _inspect_docx_charts(path: Path) -> list[dict[str, Any]] | None:
    """读取 docx 内的图表部件，返回逐图表事实。`None` = 读不出 zip。

    docx 的图表存在 `word/charts/chartN.xml`，与 xlsx 的 `xl/charts/chartN.xml`
    是**同一套 OOXML DrawingML 结构**（`c:chartSpace` → `c:ser` → `c:cat`/`c:val`
    里的 `c:strCache` / `c:numCache`），所以直接复用 pptx 用的 `_parse_chart()`。

    ⚠️ docx 没有"页"的概念 ⇒ `page` 恒为 0，判定里的定位改用部件名。
    """
    if not path.exists() or not path.is_file():
        return None
    try:
        with zipfile.ZipFile(path) as archive:
            parts = sorted(
                name for name in archive.namelist()
                if re.fullmatch(r"word/charts/chart\d+\.xml", name)
            )
            found: list[dict[str, Any]] = []
            for part in parts:
                xml_text = archive.read(part).decode("utf-8", errors="replace")
                parsed = _parse_chart(xml_text)
                parsed["part"] = part
                parsed["page"] = 0
                found.append(parsed)
            return found
    except (zipfile.BadZipFile, OSError, KeyError):
        return None


def _check_docx_charts(path: Path) -> dict[str, Any]:
    """docx 的图表数据点判定：**真抽取数据点**（R-220）。

    ## 修复前为什么必然失败

    旧实现 `_check_docx_no_chart_parts()` 只做"有没有图表部件"的**正面判定**：
    无图 → `pass`（空真），**有图 → `not_checked`**（"判据未实现"）。
    而 fail-closed 下 `not_checked` == 拒交 ⇒ **任何含图表的 docx 一定失败**。

    实测代价（2026-10-23）：
      * 采集试点 3 份材料里 **2 份栽在这条**（`chart_data_points=not_checked`）；
      * 评测侧同一判据会把"写得对但配了图"的 docx 判死，系统性压低 docx 得分。

    ## 修复方式

    `word/charts/chartN.xml` 与 xlsx 图表**同构**，`c:numCache` 里就有真实数字
    ⇒ 直接解析，再走与 pptx **完全相同**的 `_judge_chart_facts()`。
    判据只有一份，三种产物的结论才可能一致（这正是 R-211 那族缺陷的教训）。

    ## 仍然保持 fail-closed

    读不出 zip / 部件读失败 ⇒ `not_checked`，**绝不 `pass`**；
    "无图表部件"的 `pass` 仍必须由**枚举全部部件**正面证明，并报出核对量（R-54）。
    """
    if not path.exists():
        return make_check_result(
            CHECK_NAME, "not_checked", f"产物不存在，无法判定图表数据点：{path}"
        )

    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
    except (zipfile.BadZipFile, OSError):
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"产物不是可解析的 docx（zip/OOXML 读取失败），无法判定图表数据点：{path}",
        )

    charts = _inspect_docx_charts(path)
    if charts is None:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"docx 的图表部件读取失败，无法判定图表数据点：{path}",
        )

    if not charts:
        return make_check_result(
            CHECK_NAME,
            "pass",
            f"扫描 {path.name}：**已核对全部 {len(names)} 个 zip 部件**，"
            "未发现任何图表，本检查项无可判定项（FR-016 空真）",
        )

    return _judge_chart_facts(charts, scanned=f"{path.name}（核对 {len(names)} 个部件）")


def _check_docx_no_chart_parts(path: Path) -> dict[str, Any]:
    """docx 的图表数据点判定：**只做"有没有图"的正面判定**（R-89）。

    ## 为什么这条不是"放宽判据"（Lead 裁定，记为 R-89）

    修复前 `if suffix != ".pptx"` 这个守卫**先于**"有没有图表"的判断触发：
    ```
    pptx 无图 → pass       「未发现任何图表，本检查项无可判定项（FR-016 空真）」
    docx 无图 → not_checked「只实现了 pptx 与 svg 的图表数据点判定，收到 .docx」
    ```
    **⇒ 同一种情形（无图）给出相反状态，而 docx 连"我没图"这个空真结论都拿不到。**

    ★"无图 ⇒ 空真 `pass`"是 **pptx 已经在用的同一条判据**，
    让它对 docx 也成立**没有降低任何标准**：
    - **`pass` 只在【正面证明】"一个图表部件都没有"时给出**；
    - **有图表部件 → 仍然 `not_checked`**（判据未实现 —— 真的没实现，如实说）。

    ## ⚠️ 必须是【正面判定】，不得靠"没读到"倒推"没有"（R-41）

    本函数**枚举全部 zip 部件**并逐个匹配，`pass` 的理由里**报出核对量**
    （R-54：detail 必须报扫描量）。读不出 zip ⇒ `not_checked`，**绝不 `pass`**。
    """
    if not path.exists():
        return make_check_result(
            CHECK_NAME, "not_checked", f"产物不存在，无法判定图表数据点：{path}"
        )
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
    except (zipfile.BadZipFile, OSError):
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"产物不是可解析的 docx（zip 读取失败），无法判定图表数据点：{path}",
        )
    except Exception:  # noqa: BLE001 —— 任何解析异常都按"读不出"处理（fail-closed）
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"产物读取异常，无法判定图表数据点：{path}",
        )

    chart_parts = [name for name in names if _DOCX_CHART_PART_RE.search(name)]

    if chart_parts:
        # ★真的没实现 docx 的图表数据点抽取 ⇒ 如实说"判据未实现"，
        #   且**不得写成"等某个任务交付"**（R-79）。
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"产物含 {len(chart_parts)} 个图表相关部件"
            f"（已核对 {len(names)} 个部件，例如 {chart_parts[0]!r}），"
            "但**本判据尚未实现 docx 的图表数据点抽取**"
            "（⚠️ 指的是**本判据**未实现，**不是**「等某个任务交付」）⇒ "
            "按宪法 6.5 fail-closed 记为未检查，不得视为通过",
        )

    return make_check_result(
        CHECK_NAME,
        "pass",
        f"扫描 {path.name}：**已核对全部 {len(names)} 个 zip 部件**，"
        "未发现任何图表相关部件（chart / embed / graphic 均无）"
        "⇒ 本检查项无可判定项（FR-016 空真，与 pptx 无图同口径）",
    )


def _check_svg(path: Path, *, materials: Any = None) -> dict[str, Any]:
    """`.svg` 路径的**调度**：优先读 `<desc>`（确定性），读不到再几何反推。

    ## ★为什么"优先 `<desc>`"

    | | `<desc>` 路径（task-33）| 几何反推（26b-1）|
    |---|---|---|
    | 数值来源 | 渲染器**声明** | 从 `<rect>` 的 `y`/`height` **反推** |
    | 依赖版式约定 | **否** | **是**（R-33 家族）|
    | 类目是否缺失 | **确定性事实** | 只能猜（月份 `1/2/3` 也是序号）|
    | 能否判"数值对不对" | **能**（对材料，R-65）| 不能（没有独立来源）|

    ⇒ 有 `<desc>` 时用 `<desc>`；**没有时降级到几何反推**，
    并在 `detail` 里**明确标注**"数值由几何反推、依赖当前渲染器的版式约定"（R-33）。
    """
    try:
        source = path.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"SVG 产物不可读（{type(error).__name__}: {error}），"
            "按宪法 6.5 fail-closed 记为未检查",
        )

    facts = svg_chart_facts(source)
    if facts is None:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"{path.name} 不是可识别的 SVG（未找到 <svg> 根元素），"
            "无法判定图表数据点（fail-closed，宪法 6.5）",
        )

    desc = svg_desc_payload(source)
    if desc is not None:
        return _check_svg_with_desc(path, facts, desc, materials)

    return _check_svg_geometry(path, facts)


def _check_svg_geometry(path: Path, facts: dict[str, Any]) -> dict[str, Any]:
    """`.svg` 路径：从几何反推事实，再判**压平形态**（task-26b-1）。

    ## ⚠️ 这条路径是"过渡实现"，理由见模块 docstring

    数字**不在** `<text>` 里（在 `<rect>` 的几何里）⇒ 只能反推。
    反推依赖当前渲染器的版式约定（轴刻度 `text-anchor="end"`、
    柱底贴基线）⇒ **渲染器改版式会静默失效**（R-33 家族）。
    根解是 task-33（机器可读数据）；届时本路径降级为**交叉校验**。

    ## fail-closed

    - 读不到文件 / 不是 SVG / 解析不出任何几何 → **`not_checked`**（绝不 pass）
    - 反推成功 → 按 `_svg_flattening_hits()` 的规则判 fail / ok / not_checked
    """
    bars = facts.get("bars") or []
    series_values = facts.get("series_values") or {}
    ticks = facts.get("ticks") or []

    # ★R-54：detail 必须报**扫描量**，不只报结论。
    scan_note = (
        f"扫描 {path.name}：从几何恢复出 {len(ticks)} 个轴刻度、"
        f"{len(bars)} 根数据条（按颜色分 {len(series_values)} 个系列）"
    )

    if not bars or not series_values:
        # 读不到柱子 ⇒ **不能报 pass**：可能是饼图/折线图（本路径不支持），
        # 也可能是渲染器改了版式。两种情况都**不知道**，故 not_checked。
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"{scan_note}；**未能从中恢复出可判定的数据条**"
            f"（类型线索：{facts.get('chart_type_hint')}）。"
            "⚠️ 这不等于「没有数据点问题」，而是「本判据读不出数据」——"
            "SVG 的数据值编码在几何里，反推依赖当前渲染器的版式约定（R-33 家族）；"
            "根解是让渲染器写出机器可读数据（task-33）",
        )

    # 每个系列的点数：与 pptx 路径同口径（要求 ≥ MIN_CHART_DATA_POINTS）
    findings: list[tuple[str, str]] = []
    fewest = min(len(points) for points in series_values.values())
    if fewest < MIN_CHART_DATA_POINTS:
        for fill, points in series_values.items():
            if len(points) < MIN_CHART_DATA_POINTS:
                findings.append(
                    (
                        "数据点不足",
                        f"SVG 图表（颜色 {fill}）可用于成图的数据点不足"
                        f"（{len(points)} 个，要求 ≥{MIN_CHART_DATA_POINTS} 个，"
                        f"config.MIN_CHART_DATA_POINTS / spec C-1）",
                    )
                )

    flat_hits, verdict = _svg_flattening_hits(facts, "SVG")
    for text in flat_hits:
        # ★压平 / 转置 是**不同的种类**，必须与「数据点不足」区分开（R-71）
        kind = "图例名与类目名重合" if "转置形态" in text else "压平形态"
        findings.append((kind, text))

    if findings:
        return _fail_from_findings(scan_note, findings)

    if verdict == "not_checked":
        categories = facts.get("categories") or []
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"{scan_note}；**无法确定性判定是否为压平形态**。"
            f"类目 = {list(categories)!r}、各系列数值已恢复。"
            "⚠️ 这**不是**「查过没问题」，而是「没法查」——"
            "判压平需要「类目是渲染器编造的序号」**且**「各系列数值完全相同」"
            "两个信号同时成立（只其一可能是真实数据：月份 1/2/3、"
            "两片区产量恰好相同）⇒ 只其一时刻意不判 fail（R-55 防误杀）；"
            "根解是 task-33 让渲染器写出机器可读的 categories",
        )

    recovered = {
        fill: [round(value, 2) for _x, value in points]
        for fill, points in series_values.items()
    }
    return make_check_result(
        CHECK_NAME,
        "pass",
        f"{scan_note}，最少的一组 {fewest} 个数据点"
        f"（要求 ≥{MIN_CHART_DATA_POINTS}）；反推数值 = {recovered}；"
        f"类目 = {list(facts.get('categories') or [])!r}。"
        "⚠️ 数值由**几何反推**得到（依赖当前渲染器的版式约定，R-33 家族），"
        "不是渲染器声明的机器可读数据",
    )
