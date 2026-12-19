r"""数量语义门禁（检查项 `count_semantics`，FR-011）。

## 职责
校验产物的**实际数量**是否兑现了请求的**数量语义**：精确 / 下限 / 上限 / 近似。

## 复用优先（宪法 6.1）—— **绝不另造一套解析**
语义解析与判定**全部复用** `orchestration/planner.py`（T040 已交付）：
- `parse_page_count()` —— 把请求文本解析成 `{"mode", "value", "source_span", ...}`
- `page_count_satisfied()` —— 判定 `(是否满足, 判定说明)`
- `PAGE_COUNT_MODES` / `DEFAULT_APPROX_TOLERANCE`

本模块只做两件 planner 不做的事：**① 拿到产物的真实数量；② 包成契约 `CheckResult`**。
复制一份解析逻辑会导致两处漂移 —— 旧项目"三份复制且已漂移"正是这样坏掉的。

## ⚠️ 从 `provenance` 学到的教训（本模块最大的误报陷阱）
`provenance` 里踩过：`第二部分` / `两者` / `三项工作` 被当成数字 → 误报。
**本模块不解析产物文本里的中文数字**，因而不重复这个坑：
数量来自**产物结构**（pptx 的 slide part 数），不是从文字里"读出来的数"。
这一点很重要 —— 门禁判"实际几页"必须来自文件结构，不能来自文案里的"共 8 页"
（文案可能说谎，结构与渲染才是事实）。

## fail-closed（宪法 6.5）
- 产物缺失 / 无法读出真实数量 → `not_checked`，**绝不 pass**
- 约束不完整（mode 非法 / value 不是 int）→ `not_checked`
  （注意：planner 的 `page_count_satisfied` 对不完整约束返回 `(False, ...)`，
  即判为"不满足"。但**无法判定 ≠ 不满足**：约束本身残缺时应记 `not_checked`，
  不该把它说成产物违约。故本模块自己区分这两种情况。）
- 请求未提出数量约束 → `pass`（无可判定项，空真）

## 判据层次（逐层都有负对照测试）
1. 层 1 · 产物可读性（不存在 / 非 pptx / 坏 zip / 无 slide part → not_checked）
2. 层 2 · 约束完整性（mode 非法 / value 非 int → not_checked）
3. 层 3 · 四种语义判定（exact / at_least / at_most / approximately 各自的边界）
4. 层 4 · 近似容差（用 `planner.DEFAULT_APPROX_TOLERANCE`，不自己定）
"""

from __future__ import annotations

import re
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from bonsai_office.gates.placeholder import make_check_result
from bonsai_office.orchestration import planner

#: 契约 `CheckResult.name` 枚举值。
CHECK_NAME = "count_semantics"


def _count_slides(path: Path) -> int | None:
    """产物里的**真实**页数（pptx 的 slide part 数）。`None` = 读不出。

    用 OOXML 结构计数（与 `real_table`/`chart_data_points` 同策略），
    **不用** python-pptx 的 `len(prs.slides)` —— 结构计数对损坏文件更稳，
    且与"渲染出来几页"更接近事实。
    """
    if not path.exists() or not path.is_file():
        return None
    if path.suffix.lower() != ".pptx":
        return None
    try:
        with zipfile.ZipFile(path) as archive:
            names = [
                name for name in archive.namelist()
                if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)
            ]
            return len(names)
    except (zipfile.BadZipFile, OSError):
        return None


def _constraint_is_usable(constraint: Any) -> tuple[bool, str]:
    """约束是否**足够完整到可以判定**。

    与 planner 的口径一致（`mode ∈ PAGE_COUNT_MODES` 且 `value` 是 int），
    但这里只回答"能不能判"，不回答"满足不满足" —— 后者交给 planner。
    """
    if not isinstance(constraint, Mapping):
        return False, f"页数约束不是映射（收到 {type(constraint).__name__}）"
    mode = constraint.get("mode")
    value = constraint.get("value")
    if mode not in planner.PAGE_COUNT_MODES:
        return False, f"未知的页数语义 mode={mode!r}（合法值：{planner.PAGE_COUNT_MODES}）"
    if not isinstance(value, int) or isinstance(value, bool):
        return False, f"页数约束的 value 不是整数（收到 {value!r}）"
    return True, ""


def check(
    artifact: Any = None,
    *,
    artifact_path: str | Path | None = None,
    kind: str | None = None,
    constraints: Mapping[str, Any] | None = None,
    page_count: Mapping[str, Any] | None = None,
    request: str | None = None,
    **_ignored: Any,
) -> dict[str, Any]:
    """检查项 `count_semantics` 主入口（FR-011）。

    约束来源（按优先级）：
    1. `page_count=` —— 显式传入的契约 `CountConstraint`
    2. `constraints={"page_count": {...}}` —— dispatch 的 `constraints` 字典
    3. `request=` —— 请求原文，用 `planner.parse_page_count()` 现解析
       （评测脚本用；真实链路应走 1/2，避免重复解析）
    """
    target = artifact_path if artifact_path is not None else artifact

    # ---- 层 2 前置：先确定约束（省得白读产物）----
    #
    # ⚠️ 必须区分两种"没有约束"：
    #   (a) 调用方**给了**请求/约束来源，但里面确实没有页数表述
    #       → `pass`（请求未提要求，无可判定项）
    #   (b) 调用方**什么都没给** —— 无法区分"没要求"与"忘了传"
    #       → `not_checked`（fail-closed，宪法 6.5）
    # 首版把 (b) 也当成 (a) 放行了，那是 fail-open。
    has_source = (
        page_count is not None
        or bool(request)
        or isinstance(constraints, Mapping)
    )

    constraint: Any = None
    if page_count is not None:
        constraint = page_count
    elif isinstance(constraints, Mapping) and constraints.get("page_count") is not None:
        constraint = constraints.get("page_count")
    elif request:
        constraint = planner.parse_page_count(request)

    if constraint is None:
        if not has_source:
            return make_check_result(
                CHECK_NAME,
                "not_checked",
                "既未提供页数约束、请求原文，也未提供 constraints，"
                "无法区分「请求未提出页数要求」与「调用方漏传」"
                "（fail-closed，宪法 6.5）",
            )
        return make_check_result(
            CHECK_NAME,
            "pass",
            "请求未提出页数约束，本检查项无可判定项（FR-011 空真）",
        )

    usable, why = _constraint_is_usable(constraint)
    if not usable:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"页数约束不完整，无法判定：{why}（fail-closed，宪法 6.5）",
        )

    # ---- 层 1：读产物真实页数 ----
    if target is None:
        return make_check_result(
            CHECK_NAME, "not_checked", "未提供产物路径，无法判定页数语义（fail-closed）"
        )

    path = Path(target)
    if not path.exists():
        return make_check_result(
            CHECK_NAME, "not_checked", f"产物不存在，无法判定页数语义：{path}"
        )

    suffix = path.suffix.lower()
    if suffix != ".pptx":
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"本检查项目前只实现了 pptx 的页数语义判定，收到 {suffix or '（无后缀）'}："
            "按宪法 6.5 fail-closed 记为未检查，不得视为通过",
        )

    actual = _count_slides(path)
    if actual is None:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"产物不是可解析的 pptx（zip/OOXML 读取失败），无法判定页数语义：{path}",
        )

    if actual == 0:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"产物内没有任何 slide part，页数为 0 说明产物未成型，无法判定语义：{path}",
        )

    # ---- 层 3/4：交给 planner 判定（复用，不另造）----
    satisfied, reason = planner.page_count_satisfied(dict(constraint), actual)
    span = constraint.get("source_span")
    suffix_note = f"（请求原文：「{span}」）" if span else ""

    if satisfied:
        return make_check_result(
            CHECK_NAME, "pass", f"页数语义已兑现：{reason}{suffix_note}"
        )

    return make_check_result(
        CHECK_NAME,
        "fail",
        f"页数语义未兑现：{reason}{suffix_note}",
        [f"{path.name} · 实际 {actual} 页 · 约束 {dict(constraint)}"],
    )
