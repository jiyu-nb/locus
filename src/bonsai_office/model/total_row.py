"""契约层辅助：判定「合计列填得对不对」（T021 / plan R-36 修复）。

## 这个模块解决什么

`constraints.requires_total_row` 是个**布尔**，只说「要不要有合计行」，
**说不出「哪一列是合计、由哪几列相加得出」**。于是 F2 产物把合计列填成**别处**的值
却**全门禁通过**：

    华南 | 直营 386.4 | 加盟 158.3 | 合计 **274.9**   ← 应 544.7
                                      ↑ 274.9 正是**华北直营**的值

契约新增的 `TableBlock.total_row_spec` 把「合计列 ← 哪几列」**显式声明**出来，
本模块给出**据其判定**的纯函数。

## ★核心判据是「同一行横向」的，不是「纵向」的（实测得出）

声明里的 `addends` 是**列下标**，语义为**同行横向**相加：

    对任意一行：row[total_column_index] == sum(row[a] for a in addends)

这个判定**不需要**独立来源，也**不与自身循环** —— 它在**同一行内部**把合计列与
别的列对比。F2 形态（274.9 vs 386.4+158.3）当场被抓。

### ⚠️ 为什么**不**把「纵向合计行 vs 各数据行之和」做成判据（重要，勿回退）

纵向判定会 **fail-open**，实测两种情形都会放过真缺陷：

1. **单行数据表**：「合计」没有别的数据行可比 → 判「无法判定」→ 跳过。
2. **合计填成别行的值**（F2 形态）：`合计1434 != 之和3174` —— 只看产物会读成
   「该列不可加」而跳过，**而真相是「合计填错了」**。
   → R-25「红的原因不对」在**数值层**的变体：判据的结论与真相不是同一件事。

纵向要能做对，**必须**引入**独立来源**（材料/请求）的合计值：

| 独立来源合计 | 数据行之和 | 结论 |
|---|---|---|
| == 之和 | — | 该列**可加** → 产物合计不等则 **fail** |
| != 之和 | — | 该列**本就不可加**（加权平均亩产）→ **不判 fail** |

纵向判定由 `judge_total_row_vertical()` 提供，**必须**传 `independent_total`；
不传则返回 `not_checked`（fail-closed），绝不返回 `ok`。

## ⚠️ 已知局限（如实记录，勿当成已解决）

* **本模块尚未被 `gates/` 消费** —— task-21 的写入范围**明确不改** `gates/`。
  契约字段与本判定函数已就位，但「门禁真的去读它」**尚未接线**，
  故**当前 F2 产物仍会通过全门禁**。这一步必须由门禁层的任务完成，
  **不要误报为已修好**。
* 横向判定**覆盖不到**「整列都错」或「数据列本身抄错」的情形 ——
  它只验证**行内自洽**（合计列 == 指定列之和）。
* 单位不一致（万元 vs 元）**不做换算** —— 换算属业务规则，本层只比数值。
  若材料与产物单位不同，调用方须先统一，否则可能出现假 `fail`。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

__all__ = [
    "TotalRowVerdict",
    "parse_number",
    "header_index_of",
    "judge_total_row",
    "judge_total_row_vertical",
]

#: 判定状态。**只有 `fail` 是失败**；`not_checked` 与 `not_addable` 都不是「通过」
#: （宪法 6.5：`not_checked` ≠ pass）。
TotalRowStatus = Literal["ok", "fail", "not_checked"]

#: 数值比较容差：绝对值 0.05 与相对值 0.5% 取大者。
#: 相对项给大数（百万级）兜浮点尾差；绝对项给小数（亩产 1.40 级）。
#: ⚠️ 容差**只防浮点误差**，不是「允许抄错一点」—— 0.05 远小于 F2 的 269.8 差距。
_TOL_ABS = 0.05
_TOL_REL = 0.005

_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")


#: 模板槽位指令的**粗筛**正则（`{num:n7}` / `{calc:sum(n7,n7),digits:2}`）。
#:
#: ⚠️ 与 `artifacts.slots.SLOT_MAYBE_RE` 同形但**刻意各存一份**：
#: `model/` 不得 import `artifacts/`（宪法 6.2 分层），而 `parse_number`
#: 必须能独立判「这段文本里有槽位」。两处都只做「是否含槽位」的粗筛，
#: 精确文法仍在 `orchestration.numbers`（§14.8 唯一真相源）。
_SLOT_DIRECTIVE_RE = re.compile(r"\{\s*(?:num|calc|text|slot|date)\s*:")


def parse_number(text: object) -> float | None:
    """从单元格文本里取出**第一个**数（含负数）；取不到返回 `None`。

    ⚠️ 千分位逗号先剔除（材料里「1,200」很常见），否则会读成 `1`。
    ⚠️ 单位、中文、空白一律忽略 —— 本函数**只**取数，不做单位换算。
    ⚠️ `bool` 显式排除（它是 `int` 子类，否则 `True` 会变成 `1`）。
    ⚠️⚠️ **含模板槽位 ⇒ 返回 `None`**（2026-11-02 修，实测 idx 57）：
    槽位里的数字是**标识符编号**，不是值。`{num:n7}` 取成 `7` 会让
    「表内自证」拿两个编号比大小，凑巧相等就报「校验相符」——
    那是**假 pass**（比 `not_checked` 危险：它会放行错表）。
    """
    if text is None or isinstance(text, bool):
        return None
    if isinstance(text, (int, float)):
        return float(text)
    raw = str(text)
    if _SLOT_DIRECTIVE_RE.search(raw):
        # 槽位未求值 ⇒ 此处**取不到数**（不是 0，也不是标识符里的编号）
        return None
    cleaned = raw.replace(",", "").replace("，", "")
    match = _NUMBER_RE.search(cleaned)
    return float(match.group(0)) if match else None


def header_index_of(header: list[str], keyword: str) -> int | None:
    """在表头里找含 `keyword` 的列下标（如「合计」「总计」「小计」）。

    找不到返回 `None` —— 调用方据此走 `not_checked`，**不要**默认取最后一列
    （实测真实材料里「合计」经常不是最后一列，也不是数值列）。
    """
    for index, name in enumerate(header):
        if keyword in str(name):
            return index
    return None


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(_TOL_ABS, _TOL_REL * max(abs(a), abs(b)))


@dataclass(frozen=True)
class TotalRowVerdict:
    """一次判定的结果。`detail` 面向人，`status` 面向程序（fail-closed）。"""

    status: TotalRowStatus
    detail: str
    computed: float | None = None
    reported: float | None = None
    row_index: int | None = None

    @property
    def is_failure(self) -> bool:
        """只有 `fail` 是失败；`not_checked` 不是「通过」。"""
        return self.status == "fail"


def _check_row(
    row: list[str],
    *,
    total_column_index: int,
    addends: list[int],
    row_index: int,
) -> TotalRowVerdict:
    """单行横向校验：`row[合计列]` 是否等于 `addends` 各列之和。"""
    if not (0 <= total_column_index < len(row)):
        return TotalRowVerdict(
            "not_checked",
            f"第 {row_index} 行：合计列下标 {total_column_index} 越界（该行 {len(row)} 列）",
            row_index=row_index)
    reported = parse_number(row[total_column_index])
    if reported is None:
        return TotalRowVerdict(
            "not_checked",
            f"第 {row_index} 行：合计列 {row[total_column_index]!r} 里取不到数值",
            row_index=row_index)

    parts: list[float] = []
    for column in addends:
        if not (0 <= column < len(row)):
            return TotalRowVerdict(
                "not_checked",
                f"第 {row_index} 行：加数列下标 {column} 越界（该行 {len(row)} 列）",
                reported=reported, row_index=row_index)
        value = parse_number(row[column])
        if value is None:
            # 数据格里没有数（如「—」「暂无」）→ 该行不判定，**不是** fail。
            return TotalRowVerdict(
                "not_checked",
                f"第 {row_index} 行：加数列 {row[column]!r} 里取不到数值",
                reported=reported, row_index=row_index)
        parts.append(value)

    computed = float(sum(parts))
    if _close(reported, computed):
        return TotalRowVerdict(
            "ok",
            f"第 {row_index} 行合计正确（{reported:g} == {computed:g}）",
            computed=computed, reported=reported, row_index=row_index)
    return TotalRowVerdict(
        "fail",
        f"第 {row_index} 行合计错误：合计列写 {reported:g}，"
        f"而指定各列之和为 {computed:g}（差 {reported - computed:+g}）",
        computed=computed, reported=reported, row_index=row_index)


def judge_total_row(
    *,
    rows: list[list[str]],
    total_column_index: int,
    addends: list[int],
    skip_row_indices: tuple[int, ...] = (),
) -> TotalRowVerdict:
    """★核心判据：**同行横向**校验合计列。

    对每一行（可跳过 `skip_row_indices`，如合计**行**自身）检查
    `row[total_column_index] == sum(row[a] for a in addends)`。

    这条判据**不需要独立来源**、也不与自身循环 —— 它在同一行内部对比，
    能直接抓住 F2 形态：`华南 | 386.4 | 158.3 | 合计 274.9`（应 544.7）。

    Args:
        rows: 表格**全部**行（不含表头）。对应契约 `TableBlock.rows`。
        total_column_index: 合计列下标（0 起）。
        addends: 相加得到合计列的**列下标**列表（同在 `rows` 的列空间里）。
        skip_row_indices: 要跳过的行下标（通常是合计**行** ——
            它在纵向是合计、横向未必满足同行关系，视表设计而定）。

    Returns:
        任一行为 `fail` 则整体 `fail`（**取最严**）；
        否则若**至少一行** `ok` 则 `ok`；一行都没判定出来则 `not_checked`。
        **绝不**在无任何 `ok` 时返回 `ok`。
    """
    if not rows:
        return TotalRowVerdict("not_checked", "表格没有任何行，无法判定合计列")

    failures: list[TotalRowVerdict] = []
    oks = 0
    not_checked = 0
    for index, row in enumerate(rows):
        if index in skip_row_indices:
            continue
        verdict = _check_row(row, total_column_index=total_column_index,
                             addends=addends, row_index=index)
        if verdict.status == "fail":
            failures.append(verdict)
        elif verdict.status == "ok":
            oks += 1
        else:
            not_checked += 1

    if failures:
        first = failures[0]
        more = f"（另有 {len(failures) - 1} 行同样错误）" if len(failures) > 1 else ""
        return TotalRowVerdict("fail", first.detail + more,
                               computed=first.computed, reported=first.reported,
                               row_index=first.row_index)
    if oks:
        return TotalRowVerdict("ok", f"{oks} 行横向合计校验通过"
                                     + (f"，{not_checked} 行无数据未判定" if not_checked else ""))
    return TotalRowVerdict(
        "not_checked",
        f"全部 {not_checked} 行都无法判定（无数据或下标越界）—— fail-closed，不视为通过")


def judge_total_row_vertical(
    *,
    rows: list[list[str]],
    total_row_index: int,
    total_column_index: int,
    independent_total: float | None,
) -> TotalRowVerdict:
    """纵向判定：合计**行**某列 vs 各数据行之和。**必须**给独立来源。

    ⚠️ 不加 `independent_total` 时无法区分「该列本就不可加」（如加权平均亩产
    `1.40 != 0.62+0.75+0.18`）与「合计填错了」—— 只看产物自身会把后者误读成
    前者而**放过真缺陷**（实测 F2 形态即如此）。故本函数在缺独立来源时
    返回 `not_checked`，**绝不**返回 `ok`。

    Args:
        rows: 表格全部行（含合计行）。
        total_row_index: 合计**行**下标。
        total_column_index: 要校验的列下标。
        independent_total: **独立来源**（材料/请求）里该列的合计值。
            **不得**传产物自身的值 —— 那是循环论证。
    """
    if not (0 <= total_row_index < len(rows)):
        return TotalRowVerdict(
            "not_checked", f"合计行下标 {total_row_index} 越界（rows 共 {len(rows)} 行）")
    total_row = rows[total_row_index]
    if not (0 <= total_column_index < len(total_row)):
        return TotalRowVerdict(
            "not_checked",
            f"列下标 {total_column_index} 越界（该行 {len(total_row)} 列）")
    reported = parse_number(total_row[total_column_index])
    if reported is None:
        return TotalRowVerdict(
            "not_checked",
            f"合计行单元格 {total_row[total_column_index]!r} 里取不到数值")

    if independent_total is None:
        return TotalRowVerdict(
            "not_checked",
            "缺独立来源（材料/请求）的合计值 —— 只看产物自身无法区分"
            "「该列不可加」与「合计填错了」，故不判定",
            reported=reported, row_index=total_row_index)

    values: list[float] = []
    for index, row in enumerate(rows):
        if index == total_row_index:
            continue
        if not (0 <= total_column_index < len(row)):
            return TotalRowVerdict("not_checked", f"第 {index} 行列数不足",
                                   reported=reported, row_index=total_row_index)
        value = parse_number(row[total_column_index])
        if value is None:
            return TotalRowVerdict(
                "not_checked", f"第 {index} 行该列取不到数值",
                reported=reported, row_index=total_row_index)
        values.append(value)
    if not values:
        return TotalRowVerdict("not_checked", "没有数据行可比",
                               reported=reported, row_index=total_row_index)

    computed = float(sum(values))
    if not _close(independent_total, computed):
        return TotalRowVerdict(
            "not_checked",
            f"该列不可加（独立来源 {independent_total:g} != 数据行之和 {computed:g}，"
            "如加权平均）→ 不判失败",
            computed=computed, reported=reported, row_index=total_row_index)
    if _close(reported, computed):
        return TotalRowVerdict(
            "ok", f"合计行该列正确（{reported:g} == 数据行之和 {computed:g}）",
            computed=computed, reported=reported, row_index=total_row_index)
    return TotalRowVerdict(
        "fail",
        f"可加列但产物合计错误：产物写 {reported:g}，数据行之和 {computed:g}"
        f"（独立来源 {independent_total:g} 印证该列可加）",
        computed=computed, reported=reported, row_index=total_row_index)
