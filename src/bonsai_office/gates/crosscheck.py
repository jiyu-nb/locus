r"""跨产物数字一致性核对（FR-021 / T052）。

## 这个模块存在的唯一理由

**FR-021 原文**（`specs/001-office-agent/spec.md:322`）：

> 每次请求产出多份产物时，必须做**跨产物数字一致性**核对，不一致即拒交并指出冲突。

**⇒ 它管的不是"某份产物对不对"，而是"多份产物对【同一件事】说的是不是同一个数"。**
一份 docx 写「总产量 2430 吨」、一份 pptx 写「总产量 2500 吨」——
**两份各自内部都自洽**，`provenance` 与 `arithmetic` 都查不出问题，
**只有把两份放在一起看**才发现矛盾。这就是本模块的职责。

## ★★为什么它属于【报告层】而不是产物层（C-3.1）

`REPORT_LEVEL_CHECK_NAMES = ("cross_artifact_consistency",)`（`report.py:102`）。
判定对象是"多份产物之间"的关系 —— **单份产物上这个关系不存在**。
把它放进产物层会让"每份产物都因跨产物检查未实现而 `not_checked`"，
语义上说不通（`report.py` 的常量注释已写明）。

**⇒ 由此产生本任务最容易踩的坑（R-87 / R-83）**：

> **一个【恒为某个值】的检查项，等价于一个【恒不满足的合取项】——
> 它会静默地把整个合取式变成 `false`。**

单产物入口上本项**恒为 `not_checked`**，而 `deliverable == true` 要求每一项都 `pass`
⇒ **`deliverable` 永久为 `false`**（实测 pptx 2 项 / docx 6 项 / xlsx 10 项 `not_checked`）。
**修法不是放宽判据，而是把判定范围缩到正确的层级**（裁定 C-3.1）：
单产物入口**只要求逐产物项全 pass**，报告层项排除出该合取式；
**多产物入口才纳入**（`report.is_deliverable_for_report()`）。

⚠️ **本模块不另造一套分层** —— 复用 `report.py:354` 的 `is_deliverable()`
与 `:416` 的 `is_deliverable_for_report()`（同一规则只能有一处实现，
旧项目的教训是"同一条规则三份复制且已漂移"）。

## ★三种状态各自的确切含义（R-89：`not_checked` 只表示【判不了】）

| 情形 | 状态 | 理由 |
|---|---|---|
| **有 ≥2 份产物、且存在【同名指标】** | `pass` / `fail` | **真的比过了** |
| 有 ≥2 份产物，但**没有任何同名指标** | `not_checked` | 比不了 —— **"没有共同指标"不能证明"一致"** |
| **只有 1 份**产物 | `not_checked` | FR-021 的适用条件（多份产物）**不成立** |
| 某份产物文本**读不出来** | `not_checked` | 读不到就不能断言一致（宪法 6.5） |

⚠️ **第 3 行不是"没去看"，而是"正面判定：本次不适用"** ——
detail 必须把这句话写出来，否则读者会把"不适用"误读成"没查"（R-54）。

⚠️ **第 2 行是最容易被误判成 `pass` 的**：两份产物一个讲农业、一个讲物流，
**没有任何共同指标** —— 此时说"一致"是**空真**（vacuous truth）。
本项目已有一条明确纪律：**空壳产物是「多个门禁各自空真」叠加出来的结果**
⇒ 空真**不得**记 `pass`（R-41 家族）。

## ★判据的确切形式（R-97：凡"共 N 条"必须给判据表达式）

**带标签数字**（labeled number）的定义：

```
一行里出现  <标签><分隔符><数值><单位?>
  标签   = 以 CJK 或字母开头、长度 1..12 的连续串
  分隔符 = ：:＝=｜|\t 或 空白（空白要求标签 ≥2 字且含 CJK）
  数值   = -?\d[\d,]*(\.\d+)?
  单位   = 紧随其后的 0..4 个 CJK/字母/% 字符
```

**同名指标** = 标签经 `normalize_text()` 归一化后**逐字相等**（大小写/全半角/空白差异被抹平）。

**冲突** = 存在一个标签，它在 ≥2 份产物里出现，且**各产物报告的数值集合两两不相交**
（即**没有任何一个共同值**）。

⚠️ **为什么用"完全不相交"而不是"集合不相等"**（R-55 防过度收紧）：
同一份产物里「合计」可以**合法地**出现在多张表里且值不同（两张不同的表各有一个合计）。
若判据是"集合必须逐字相等"，那种**完全正常**的产物会被判 `fail`。
⇒ 只有"**连一个共同值都没有**"才是**无可辩解**的矛盾。
（"有交集但不相等"这一中间情形**必须留痕**，见 `ambiguous` —— 见 `check()` 的 detail。）

## ★单位也算判据的一部分

`2430 吨` 与 `2430 公斤` 的**数值相等而语义相差 1000 倍**。
⇒ 同标签、同数值、**双方单位都非空且不同** ⇒ 同样判冲突。
⚠️ 一方单位为空时**不判**（"2430" 与 "2430 吨" 可能只是少写了单位）——
这是**有意**的保守：宁可漏判，不可误杀（R-55）。

## ★精度：按【写出来的位数】比（与 `arithmetic._close_at_written_precision` 同源）

`2430` 与 `2430.0` 必须算一致（否则每份产物的小数位写法差异都会变成"冲突"）；
而 `1.4457` 与 `1.43`（C-3.4 的实测反例）必须算**不一致**。
⇒ 判据：**把两个数都舍入到两者中【较粗】的那个位数，再比**。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Sequence

from bonsai_office.gates.placeholder import make_check_result
from bonsai_office.gates.provenance import artifact_pages, normalize_text

CHECK_NAME = "cross_artifact_consistency"

#: 标签与数值之间的分隔符。空白**也**算，但要求标签 ≥2 字且含 CJK（见 `_LABELED_RE`）。
_SEPARATORS = "：:＝=｜|\t"

#: 标签最长多少字。超过 ⇒ 那是句子，不是"指标名"。
MAX_LABEL_CHARS = 12

#: 带标签数字的判据表达式（R-97：这条正则**就是**判据，必须能被读者复核）。
#:
#: ⚠️ 标签首字符限定为 CJK 或字母 —— 否则 `2430 | 2430` 这种表格行里
#: **第二个数值**会被当成"标签"（数字开头），凭空造出指标。
_LABELED_RE = re.compile(
    r"(?P<label>[\u4e00-\u9fffA-Za-z]"
    r"[\u4e00-\u9fffA-Za-z0-9_（）()\[\]%％\-]{0,11})"
    r"(?:\s*[" + re.escape(_SEPARATORS) + r"]\s*|\s+)"
    r"(?P<value>-?\d[\d,]*(?:\.\d+)?)"
    r"\s*(?P<unit>[\u4e00-\u9fff%％A-Za-z]{0,4})"
)

#: 单位里**不算单位**的词（它们是量词/助词，出现在数字后面属于正常行文）。
_UNIT_STOPWORDS = frozenset(
    {"的", "个", "项", "条", "份", "张", "次", "种", "页", "行", "列", "节", "是", "和", "与", "为"}
)

#: 数值 + 单位 之间允许的单位字符数上限。
MAX_UNIT_CHARS = 4


@dataclass(frozen=True)
class LabeledNumber:
    """一份产物里的一处「带标签数字」。"""

    label: str          #: 归一化后的标签（同名指标的比对键）
    raw_label: str      #: 原文标签（报冲突时要让读者看到原话）
    value: Decimal
    unit: str
    source_id: str
    line: str           #: 原始行（报冲突时的证据）

    @property
    def display(self) -> str:
        return f"{self.raw_label}={self.value}{self.unit}"


@dataclass(frozen=True)
class Source:
    """一份待比对的产物。

    `id` 只用于**报冲突时指认是哪一份**（R-88：凡"这份产物"必须可指认）。
    """

    id: str
    kind: str | None = None
    path: str | Path | None = None
    content: Any = None
    text: str | None = None
    sha256: str | None = None


@dataclass
class CrosscheckOutcome:
    """内部结论（`check()` 把它渲染成契约 `CheckResult`）。"""

    status: str
    detail: str
    hits: list[str] = field(default_factory=list)
    #: 有交集但不完全相等的标签（**必须留痕**，见模块 docstring）
    ambiguous: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# 读取：产物 → 文本
# ---------------------------------------------------------------------------


def _pages_for(source: Source) -> list[tuple[int, str]] | None:
    """把一份产物归一化为 `[(页/节号, 文本)]`。`None` = **读不出来**。

    ⚠️ 三条路径**必须**都走 `provenance.artifact_pages()` ——
    它已经处理了 SVG 的"内容层 vs 标记层"（R-57：整份扫会把 137/146 个
    命名空间数字当声称）。**本模块不重新实现文本抽取**（宪法 6.1 复用优先）。
    """
    if source.text is not None:
        return artifact_pages(source.text) if source.text.strip() else None
    if source.content is not None:
        return artifact_pages(source.content)
    if source.path is None:
        return None
    path = Path(source.path)
    if not path.exists():
        return None

    # ★惰性 import：`report` 会 import 本模块（报告层接线），模块级 import 会成环。
    from bonsai_office.gates import report as report_module

    slides = report_module._slides_from_artifact(path, kind=source.kind)
    if slides is None:
        return None
    return artifact_pages(slides)


# ---------------------------------------------------------------------------
# 抽取：文本 → 带标签数字
# ---------------------------------------------------------------------------


def _strip_commas(raw: str) -> str:
    return raw.replace(",", "")


def _clean_unit(unit: str) -> str:
    """单位归一化。量词/助词不算单位（`共 3 项` 的「项」不是单位）。"""
    text = normalize_text(unit or "").strip()
    if not text or text in _UNIT_STOPWORDS:
        return ""
    return text[:MAX_UNIT_CHARS]


def _label_ok(raw_label: str) -> bool:
    """标签是否**够具体**到可以跨产物比对。

    ⚠️ 单字标签（`共`/`第`/`为`）一律拒绝 —— 它们在行文里太常见，
    跨产物"同名"几乎必然是巧合（R-33 家族：判据钉在一个巧合上）。
    """
    text = raw_label.strip()
    if not text or len(text) > MAX_LABEL_CHARS:
        return False
    if len(text) < 2:
        return False
    # 纯数字标签不是指标名（`2026 年` 之类）
    return not text.isdigit()


def extract_labeled_numbers(
    pages: Sequence[tuple[int, str]], *, source_id: str
) -> list[LabeledNumber]:
    """从 `[(页号, 文本)]` 里抽出**带标签数字**。

    ⚠️ 判据表达式就是 `_LABELED_RE`（R-97）—— 读者可以直接拿它复核。
    """
    found: list[LabeledNumber] = []
    for _page, page_text in pages:
        for line in (page_text or "").splitlines():
            for match in _LABELED_RE.finditer(line):
                raw_label = match.group("label")
                if not _label_ok(raw_label):
                    continue
                try:
                    value = Decimal(_strip_commas(match.group("value")))
                except (InvalidOperation, ValueError):
                    continue
                found.append(
                    LabeledNumber(
                        label=normalize_text(raw_label).strip(),
                        raw_label=raw_label.strip(),
                        value=value,
                        unit=_clean_unit(match.group("unit")),
                        source_id=source_id,
                        line=line.strip(),
                    )
                )
    return found


# ---------------------------------------------------------------------------
# 比对：数值是否一致
# ---------------------------------------------------------------------------


def _decimals_of(value: Decimal) -> int:
    exponent = value.as_tuple().exponent
    return -exponent if isinstance(exponent, int) and exponent < 0 else 0


def values_agree(left: Decimal, right: Decimal) -> bool:
    """两个数是否**一致**（按写出来的位数）。

    ★与 `arithmetic._close_at_written_precision` **同一条纪律**：
    把两个数都舍入到**较粗**的那个位数再比。

    ```
    2430   vs 2430.0   → 舍入到 0 位 → 2430 == 2430   ✅ 一致
    1.4457 vs 1.4457   → 舍入到 4 位 → 相等            ✅ 一致
    1.4457 vs 1.43     → 舍入到 2 位 → 1.45 != 1.43    ★冲突（C-3.4 的实测反例）
    2430   vs 2500     → 舍入到 0 位 → 不等            ★冲突
    ```

    ⚠️ **为什么不用 `1e-9` 相对容差**：那会把 `2430` 与 `2430.0` 判成一致（对），
    但也会把 `1.4457` 与 `1.44569` 判成一致 —— 而**跨产物**场景下
    "一份写 4 位、一份写 6 位"是**正常的**，故按较粗位数比是**有意**的选择。
    """
    if left == right:
        return True
    digits = min(_decimals_of(left), _decimals_of(right))
    quantum = Decimal(1).scaleb(-digits)
    try:
        return left.quantize(quantum) == right.quantize(quantum)
    except InvalidOperation:  # 极端位数 ⇒ 退回精确比较
        return left == right


def _find_conflict(
    per_source: Mapping[str, set[Decimal]],
) -> tuple[str, str] | None:
    """找出**第一对**数值互不相容的产物。`None` = 没找到冲突。

    ★判据（R-97：这就是判据表达式本身）：

    ```
    冲突 ⟺ ∃ 两份产物 A、B，使得 ∀a∈A.values, ∀b∈B.values: ¬values_agree(a, b)
    ```

    ⚠️ **必须用 `values_agree()` 而不是 `set` 精确相等** ——
    后者会把 `1.4457` 与 `1.44569`（写出的位数不同、值一致）判成冲突（**误杀**）。

    ⚠️ 为什么要求"**任意一对都不相容**"而不是"有一对不相容就冲突"：
    同一标签在**同一份**产物里可以合法地取多个值（多张表各有一个「合计」）。
    ⇒ 只要**存在**一对能对上的值，就不能断言矛盾（保守，R-55）。
    """
    ids = sorted(per_source)
    for i, left_id in enumerate(ids):
        for right_id in ids[i + 1:]:
            if not any(
                values_agree(left, right)
                for left in per_source[left_id]
                for right in per_source[right_id]
            ):
                return (left_id, right_id)
    return None


def _find_unit_conflict(
    per_source: Mapping[str, set[Decimal]],
    units: Mapping[str, set[str]],
) -> tuple[str, str] | None:
    """找出**第一对**"数值一致但单位冲突"的产物。`None` = 没找到。

    ⚠️ 只在**数值确实一致**时才看单位 —— 否则"数值不同 + 单位也不同"会被
    报成"单位冲突"，把读者的注意力引到错的地方（R-54：理由必须与实际判据一致）。

    ⚠️ 空单位**不参与**（一方写 `2430`、另一方写 `2430 吨` 极可能只是少写了单位，
    判成冲突会误杀 —— 这是**有意**的漏判方向）。
    """
    ids = sorted(per_source)
    for i, left_id in enumerate(ids):
        for right_id in ids[i + 1:]:
            agreeing = [
                (left, right)
                for left in per_source[left_id]
                for right in per_source[right_id]
                if values_agree(left, right)
            ]
            if not agreeing:
                continue
            left_units = {unit for unit in units.get(left_id, set()) if unit}
            right_units = {unit for unit in units.get(right_id, set()) if unit}
            if left_units and right_units and not (left_units & right_units):
                return (left_id, right_id)
    return None


# ---------------------------------------------------------------------------
# 门禁入口
# ---------------------------------------------------------------------------


def check(
    artifacts: Sequence[Source | Mapping[str, Any]] | None = None,
    *,
    sources: Sequence[Source | Mapping[str, Any]] | None = None,
    **_ignored: Any,
) -> dict[str, Any]:
    """跨产物数字一致性核对。返回契约 `CheckResult`。

    `artifacts` / `sources` 二者其一：一串 `Source` 或等价的映射
    （键 `id`/`kind`/`path`/`content`/`text`/`sha256`）。

    ## 状态判定（逐条对应模块 docstring 的那张表）
    """
    raw_sources = sources if sources is not None else artifacts
    items = _coerce_sources(raw_sources)

    if len(items) < 2:
        # ★不是"没去看"，而是**正面判定：FR-021 的适用条件不成立**（R-89）。
        # ⚠️ 这句话必须写进 detail —— 否则读者会把"不适用"误读成"没查"（R-54）。
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"本次共 **{len(items)}** 份产物 ⇒ FR-021 的适用条件是「**多份**产物」"
            f"（`spec.md:322`）—— **本项不适用**（正面判定，**不是**「没去看」）。"
            f"⚠️ 单产物入口上本项恒为 `not_checked`，按裁定 C-3.1 它"
            f"**不参与**单产物入口的交付合取式（`report.is_deliverable()`）；"
            f"多产物入口才纳入（`report.is_deliverable_for_report()`）",
        )

    # ── 逐份抽取 ────────────────────────────────────────────────────────────
    numbers: dict[str, list[LabeledNumber]] = {}
    unreadable: list[str] = []
    for source in items:
        pages = _pages_for(source)
        if pages is None:
            unreadable.append(source.id)
            continue
        numbers[source.id] = extract_labeled_numbers(pages, source_id=source.id)

    if unreadable:
        # 宪法 6.5 fail-closed：读不到 ⇒ **不能**断言"一致"。
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"共 {len(items)} 份产物，其中 **{len(unreadable)} 份读不出文本**"
            f"（{unreadable}）⇒ 无法核对一致性。"
            f"按宪法 6.5 fail-closed 记 `not_checked`（**不得**视为通过 —— "
            f"读不到与「一致」是两件事）",
        )

    total_numbers = sum(len(v) for v in numbers.values())
    if total_numbers == 0:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"共 {len(items)} 份产物，**未抽出任何带标签数字**"
            f"（判据：`<标签><分隔符><数值><单位?>`，标签 2..12 字且以 CJK/字母开头）"
            f"⇒ 无从比对。按宪法 6.5 fail-closed 记 `not_checked`"
            f"（**不得**视为通过 —— 「没有可比对象」不等于「一致」）",
        )

    # ── 按标签聚合 ──────────────────────────────────────────────────────────
    #: label → source_id → {value}
    by_label: dict[str, dict[str, set[Decimal]]] = {}
    #: label → source_id → {unit}
    units_by_label: dict[str, dict[str, set[str]]] = {}
    for source_id, found in numbers.items():
        for item in found:
            by_label.setdefault(item.label, {}).setdefault(source_id, set()).add(item.value)
            units_by_label.setdefault(item.label, {}).setdefault(source_id, set()).add(
                item.unit
            )

    shared = {label: per for label, per in by_label.items() if len(per) >= 2}
    if not shared:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"扫描 {len(items)} 份产物、共 {total_numbers} 个带标签数字，"
            f"但**没有任何标签同时出现在 ≥2 份产物里**"
            f"（标签总数 {len(by_label)}）⇒ 无从比对。"
            f"⚠️ 按宪法 6.5 fail-closed 记 `not_checked`："
            f"「没有共同指标」**不能**证明「一致」（那是空真），"
            f"**不得**视为通过",
        )

    # ── 逐标签判定 ──────────────────────────────────────────────────────────
    #
    # ★★冲突判据必须调用 `values_agree()` —— 这是我在本文件里**自己犯过**的缺陷：
    #   首版判据写的是 `set.intersection(*per_source.values())`，
    #   即"数值集合两两不相交" —— 而那是 **Decimal 精确相等**，
    #   `values_agree()` **定义了却从未被调用**。
    #   ⇒ `1.4457`（docx）与 `1.44569`（pptx）被当成"没有共同值" ⇒ **误判冲突（R-55 误杀）**。
    #   **这正是本项目最高频的形态：「算出来了、校验了、然后没用」** ——
    #   比"忘了写"更隐蔽，因为代码看起来完整（有函数、有 docstring、有注释）。
    #   ⇒ 现在**逐对**用 `values_agree()` 判，并配 `test_rounding_at_the_written_
    #     precision_is_not_a_conflict` 锁死（那条测试就是抓出本缺陷的那条）。
    hits: list[str] = []
    ambiguous: list[str] = []
    compared = 0
    for label in sorted(shared):
        per_source = shared[label]
        compared += 1
        # 判据 ①：存在**两份**产物，其数值**没有任何一对**满足 `values_agree`
        conflict = _find_conflict(per_source)
        if conflict is not None:
            hits.append(
                _conflict_hit(label, conflict[0], conflict[1], per_source, numbers)
            )
            continue
        # 判据 ②：数值一致，但**单位**互相矛盾（2430 吨 vs 2430 公斤）
        unit_conflict = _find_unit_conflict(per_source, units_by_label.get(label, {}))
        if unit_conflict is not None:
            hits.append(
                _unit_conflict_hit(
                    label, unit_conflict[0], unit_conflict[1], per_source,
                    units_by_label[label],
                )
            )
            continue
        # ③ 有交集但不完全相等 ⇒ **留痕**（可能是"同一标签在多张表里合法地取不同值"）
        sets = [frozenset(values) for values in per_source.values()]
        if any(values != sets[0] for values in sets[1:]):
            ambiguous.append(
                f"「{label}」在 {len(per_source)} 份产物里的取值集合不完全相同但有交集"
                f"（{ {sid: sorted(str(v) for v in vals) for sid, vals in per_source.items()} }）"
                f" —— 可能是同一标签在多张表里合法地取不同值 ⇒ **不判 fail**（R-55）"
            )

    detail_parts = [
        f"扫描 {len(items)} 份产物、共 {total_numbers} 个带标签数字，"
        f"其中 **{compared}** 个标签同时出现在 ≥2 份产物里（可比对）"
    ]
    if ambiguous:
        detail_parts.append(
            f"★另有 {len(ambiguous)} 个标签**有交集但不完全相等**（已留痕、未判 fail）："
            + "；".join(ambiguous[:2])
            + ("…" if len(ambiguous) > 2 else "")
        )

    if hits:
        return make_check_result(
            CHECK_NAME,
            "fail",
            f"{len(hits)} 处跨产物数字冲突 —— " + "；".join(detail_parts)
            + "。⚠️ 两份产物**各自内部都自洽**，只有放在一起看才发现矛盾"
            "（这正是 FR-021 要拦的形态）",
            hits=hits,
        )

    return make_check_result(
        CHECK_NAME,
        "pass",
        "跨产物数字一致 —— " + "；".join(detail_parts)
        + f"。判据：同名标签的数值按**较粗位数**比对一致，且非空单位不矛盾",
    )


def _coerce_sources(raw: Any) -> list[Source]:
    """把入参归一化成 `list[Source]`。`None` / 非法项 → 空/跳过。"""
    if raw is None:
        return []
    if isinstance(raw, (str, bytes, Mapping)):
        raw = [raw]
    out: list[Source] = []
    for index, item in enumerate(raw, start=1):
        if isinstance(item, Source):
            out.append(item)
            continue
        if isinstance(item, Mapping):
            out.append(
                Source(
                    id=str(item.get("id") or item.get("artifact_id") or f"产物{index}"),
                    kind=item.get("kind") or item.get("artifact_type"),
                    path=item.get("path") or item.get("absolute_path"),
                    content=item.get("content"),
                    text=item.get("text"),
                    sha256=item.get("sha256"),
                )
            )
            continue
        if isinstance(item, str):
            out.append(Source(id=f"产物{index}", text=item))
            continue
        # 不可识别 ⇒ 记成"读不出来"（fail-closed 由 `check()` 处理）
        out.append(Source(id=f"产物{index}"))
    return out


def _conflict_hit(
    label: str,
    left_id: str,
    right_id: str,
    per_source: Mapping[str, set[Decimal]],
    numbers: Mapping[str, list[LabeledNumber]],
) -> str:
    """冲突的**可核对**表述（R-97：必须给出判据表达式与被扫字段）。

    ⚠️ 必须**同时**给出冲突双方的**原行**（R-82/R-88：结论要可核对、可指认）——
    只说"不一致"读者无法判断是谁错了。
    """
    parts: list[str] = []
    for source_id in (left_id, right_id):
        values = sorted(per_source[source_id], key=str)
        shown = "、".join(str(value) for value in values)
        evidence = next(
            (
                item.line
                for item in numbers.get(source_id, [])
                if item.label == label
            ),
            "",
        )
        parts.append(
            f"{source_id} 写 {shown}" + (f"（原行：{evidence!r}）" if evidence else "")
        )
    return (
        f"指标「{label}」跨产物不一致：" + "；".join(parts)
        + " —— **这两份产物的数值没有任何一对满足 `values_agree`**"
        "（按两者中**较粗**的写出位数比对）"
    )


def _unit_conflict_hit(
    label: str,
    left_id: str,
    right_id: str,
    per_source: Mapping[str, set[Decimal]],
    units: Mapping[str, set[str]],
) -> str:
    values = sorted(per_source[left_id], key=str)
    return (
        f"指标「{label}」数值相同（{ '、'.join(str(v) for v in values) }）"
        f"但**单位冲突**：{left_id} 用 {sorted(units.get(left_id, set()))}，"
        f"{right_id} 用 {sorted(units.get(right_id, set()))}"
        " —— 数值相等而量级可能相差千倍（如「吨」与「公斤」）"
    )


__all__ = [
    "CHECK_NAME",
    "MAX_LABEL_CHARS",
    "LabeledNumber",
    "Source",
    "check",
    "extract_labeled_numbers",
    "values_agree",
]
