r"""门禁汇总与质控报告（T044 / FR-017 / 宪法 6.5）。

本模块是 `orchestration/dispatch.py` 的**门禁汇总器**唯一入口：

```python
GATE_RUNNER_TABLE = (
    ("bonsai_office.gates.report", "run_gates"),      # ← 本模块
    ("bonsai_office.gates.report", "check_artifact"), # ← 本模块
)
```

dispatch 用 `_call_supported()` 按**目标函数的真实签名**过滤 kwargs 后调用，故本模块
声明它需要的参数名即可，多余的会被丢掉。它**期望返回 `Sequence[CheckResult]`**
（契约 `quality-report.schema.json#/$defs/CheckResult`），并会逐条校验
`name` 必须在契约枚举内、`status` 必须是三值之一、`fail`/`not_checked` 必须带 `detail`
（`dispatch._normalize_checks()`）—— 不合约就抛错，**不做"尽力解析"**。

## 一、本模块最要紧的一条设计：没跑的检查项必须留下 `not_checked`

契约列了 **12 个检查项**，本仓库当前只实现了其中一部分（其余由并行任务交付）。
自然的（错误的）写法是"只汇总跑得动的那些"——那会得到一个**看起来全绿的报告**：
报告里没有 `provenance`、没有 `arithmetic`，而 `deliverable` 可能是 `true`。
**这就是旧项目"看起来检查了"的老毛病**（宪法 6.3 禁止静默跳过）。

因此本模块的规则是：

> **契约里的每一个检查项，要么以真实结论（`pass`/`fail`）出现，要么以
> `not_checked` 出现并写明原因。绝不允许"因为没有实现就干脆不出现"。**

`ALL_CHECK_NAMES` 直接取自契约枚举，`_unimplemented_results()` 负责为未实现的项
补 `not_checked`。这条规则的直接后果是：**在 12 个检查项全部就绪之前，
`deliverable` 恒为 `false`** —— 这是 C-1/宪法 6.5 的**有意行为**，不是缺陷。
（已作为发现回报 Lead；这也是负对照要锁死的点：见
`tests/test_gates_report.py::test_dropping_unimplemented_check_makes_it_deliverable`。）

## 二、`deliverable` 的判据只有一条

```
deliverable == true  ⟺  至少一份产物  ∧  每份产物的每个检查项都是 pass
```

- 存在 `not_checked` → `false`（宪法 6.5：`not_checked` ≠ `pass`）
- 存在 `fail` → `false`
- **检查项列表为空 → `false`**（没有任何证据，不能算通过）
- 存在任何拒因（`rejections` 非空）→ `false`（`materials/` 被改动之类的问题
  不属于某个产物，却必须让整体结论变 false）

**本模块不另造一套判据**：报告的最终组装复用 `cli.make_quality_report()`
（CLI 已实现并验收过，是写 `output/quality-report.json` 的那条路径）。
`is_deliverable()` 是**产物层**的同一判据，并被
`test_deliverable_rule_agrees_with_cli_and_dispatch` 绑定到
`cli.make_quality_report()` 与 `dispatch.checks_deliverable()` ——
三者若漂移，该测试立刻变红。

## 三、跑门禁的顺序与"以产物为准"

- **优先回读产物**（`read_deck_views()`）：这是"产物侧真相"，能发现
  "内容在内存里对、写进文件丢了"这类缺陷。内容对象只在产物不可读时作兜底。
- **单个门禁崩了不能毁掉整份报告**，但**也绝不能变成 `pass`**：
  捕获异常 → 该项记 `not_checked` 并写明异常（fail-closed）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Callable

from bonsai_office.gates import (
    content_amount,
    instruction_echo,
    outline_scaffold,
    placeholder,
    real_table,
    repetition,
    total_section,
)
from bonsai_office.gates.placeholder import make_check_result

#: 契约 `quality-report.schema.json#/$defs/CheckResult.name` 的**完整**枚举。
#:
#: ⚠️ 必须与磁盘契约逐字一致 —— `test_check_names_match_contract_file` 直接从
#: `specs/.../quality-report.schema.json` 读出来比对（R-13：磁盘契约才是
#: 其它语言/工具看到的唯一真相，不能只信代码里的副本）。
ALL_CHECK_NAMES: tuple[str, ...] = (
    "placeholder_text",
    "provenance",
    "arithmetic",
    "repeated_slide",
    "content_amount",
    "chart_data_points",
    "count_semantics",
    "render_readback",
    "real_table",
    "cross_artifact_consistency",
    "instruction_echo",
    "template_residue",
    "total_section_summary",
    "outline_scaffold",
)

#: 逐产物判定的检查项（**不含** `cross_artifact_consistency`）。
#:
#: `cross_artifact_consistency`（FR-021）的判定对象是"多份产物之间"，
#: 不是单份产物 —— 它属于**报告层**，不属于产物层。把它放进产物层会导致
#: "每份产物都因跨产物检查未实现而 not_checked"，语义上说不通。
PER_ARTIFACT_CHECK_NAMES: tuple[str, ...] = tuple(
    name for name in ALL_CHECK_NAMES if name != "cross_artifact_consistency"
)

#: 报告层的检查项（不针对单份产物）。
REPORT_LEVEL_CHECK_NAMES: tuple[str, ...] = ("cross_artifact_consistency",)

#: 本模块**已实现**的检查项。
#:
#: `render_readback` 在列：`gates/render.py` 已由 Lead 交付，本模块会**真实调用**它，
#: 由它自己在环境缺 LibreOffice 时返回 `not_checked`（那比在此硬编码"未实现"准确）。
#: ⚠️ 首版把它漏在此集合外，导致它**同时**以"真实结论 pass"和"未实现 not_checked"
#: 出现两次 —— 报告里同一个检查项出现两条，`dispatch._normalize_checks()` 不会报错，
#: 但报告语义已经坏了。现由 `_assert_no_duplicate_names()` 兜底。
#:
#: `provenance` / `arithmetic` 在列：这两个门禁由 T038/T039 交付，本模块**真实调用**
#: 它们（见 `materials_gates()`）。⚠️ **加进本集合的同时必须真的调用** ——
#: 只改名单不调用会变成"假接入"：报告里有这两项、状态是 `pass`，但门禁从未运行。
#: 这正是我们在防的 fail-open 变体（"看起来检查了"），由
#: `test_provenance_is_really_invoked_not_faked` 用负对照锁死。
IMPLEMENTED_CHECK_NAMES: frozenset[str] = frozenset(
    {
        "placeholder_text",
        "repeated_slide",
        "content_amount",
        "real_table",
        "instruction_echo",
        "template_residue",
        "render_readback",
        "provenance",
        "arithmetic",
        "chart_data_points",
        "count_semantics",
        "total_section_summary",
        "outline_scaffold",
    }
)

#: 尚未实现的检查项 → 交付它的任务号（`reports/` 里可查）。
#: 这份映射让 `not_checked` 的 detail **可执行**：读者知道该等谁。
#:
#: ⚠️ 一个检查项必须在 `IMPLEMENTED_CHECK_NAMES` 与 `_UNIMPLEMENTED_OWNERS`
#: **恰好一个**里：两处都有 → 报告里出现两条（守卫抛错）；两处都没有 → 静默缺失。
#: 由 `test_implemented_and_unimplemented_partition_is_exact` 锁死。
#:
#: ⚠️ **措辞必须诚实**：若模块**已存在于磁盘**，这里说的是"**本汇总器尚未接入**"，
#: 不是"没有实现" —— 把它们说成"未实现"会误导读者以为没有代码可接。
#: 由 `test_unimplemented_wording_does_not_claim_module_is_absent` 锁死。
#:
#: ★**本集合曾经是空的"假接入"温床，现已收窄到只剩一项**（task-26b 记录）：
#: `chart_data_points.py` / `count_semantics.py` 此前列在本集合里，
#: **而它们的模块早已在磁盘上**（T040/T041 已交付）。后来本模块真的把它们
#: 接进来了（`chart_and_count_gates()`），两项随之移入 `IMPLEMENTED_CHECK_NAMES`
#: —— 那段"尚未把它们接进来"的旧说明**已失效，故删除**（**R-79**：
#: 交付会让以"它还没交付"为前提的理由文本变假，而它不会变红）。
_UNIMPLEMENTED_OWNERS: dict[str, str] = {
    # ★★**任务号曾经写错，已订正**（task-38 / R-79 家族）：
    #   原文写的是 **T043**，而 `T043` 是 **`gates/render.py`（渲染回读，FR-015）**
    #   —— **它早已交付**（tasks.md:151 `[x]`）。
    #   而 FR-021「跨产物数字一致性」的交付任务是 **T052**（`gates/crosscheck.py`，
    #   tasks.md:179，**尚未交付**，实测该文件不存在）。
    #   **⇒ 一处指向了"已完成的别的任务"的归因**：读者按 T043 去查会看到"已完成"，
    #   从而以为 FR-021 也已覆盖 —— 与 task-37 发现的「T053 的 FR 引用写错」同族。
    "cross_artifact_consistency": "T052 跨产物数字一致性（FR-021，报告层，尚未交付）",
}


# ---------------------------------------------------------------------------
# 判据：deliverable
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# ★★R-83 / R-89：门禁覆盖矩阵
# ---------------------------------------------------------------------------
#
# ## 为什么必须有这张矩阵
#
# **在 fail-closed 下，`not_checked` 不是中性的 —— 它【等于拒交】**
# （`deliverable` 要求每个逐产物项都 `pass`）。
#
# **★通用纪律（R-83）**：
# > **"某一项 `not_checked`"不是中性的 —— 在 fail-closed 下它【等于拒交】。
# > ⇒ "哪些产物类型支持哪些门禁"必须是一张【显式的、被断言的矩阵】，
# > 而不是散落在各个 `check()` 里的 if 分支。**
#
# **★R-87（一个恒为某值的项 = 一个恒不满足的合取项）** 是这条的近亲：
# 覆盖面散落在 if 分支里时，"某项永远不可能 pass"这件事**没有任何地方看得见**。
#
# **★R-89（`not_checked` 只应表示【判不了】，不应表示【没去看】）**：
# 矩阵里 `not_decidable` 一类里，若其实是"能正面判定但没去看"，**必须改判**。
#
# ## 理由类别（R-42：三者必须分得开）
#
# | 类别 | 含义 | 例 |
# |---|---|---|
# | `not_applicable`  | **概念不适用**：该产物类型**永远不会有**此概念 | `.svg` 无文档流的「节」 |
# | `not_implemented` | **判据未实现**：概念**有**，只是本判据还没写 | `.xlsx` 的 `chart_data_points`（★task-58 后 xlsx **只剩这一项**未实现；此前这里举的例子是"xlsx 的真表格判定"，**它已实现** —— 举例子也会变陈，故改举一个当前真的未实现的） |
# | `not_decidable`   | **判不了**：需额外输入 / 需多份产物 | 报告层项 |
#
# ⚠️ **`not_implemented` 的理由【不得写成"等某个任务交付"】**（R-79：
# 交付会让那句话变成假话，而它不会变红）。
#
# ⚠️ **本矩阵只列【与输入无关】的结构性缺口** ——
# "因输入缺失而 `not_checked`"（如 `count_semantics` 未给页数约束、
# `provenance` 未给 `materials/`）**不属覆盖缺口**，见 `INPUT_DEPENDENT_NOT_CHECKED`。
COVERAGE_NOT_APPLICABLE = "not_applicable"
COVERAGE_NOT_IMPLEMENTED = "not_implemented"
COVERAGE_NOT_DECIDABLE = "not_decidable"

#: kind → {逐产物检查项: 理由类别}。**只列结构性缺口。**
#:
#: ⚠️ 名字必须来自 `PER_ARTIFACT_CHECK_NAMES`（报告层项不在此矩阵内，
#: 它由 C-3.1 排除出单产物合取式，且由 `_report_level_results()` 单独保证出现）。
GATE_COVERAGE_MATRIX: dict[str, dict[str, str]] = {
    # pptx：**全部 11 项逐产物检查项都已实现且可达**（无结构性缺口）。
    "pptx": {},
    # docx：**task-39 后同样无结构性缺口**。
    # 修复前这里有 3 项（placeholder_text / repeated_slide / content_amount）
    # + chart_data_points 无图时的 1 项 = 4 项 ⇒ 这就是 R-83 的根因。
    "docx": {},
    # .svg（kind `"chart"`）：★★**task-62 把这张矩阵从 4 项削到 1 项** ——
    # 与 xlsx 完全同型（登记 view provider ⇒ 三项从"概念不适用"变成**真跑**）。
    #
    # ⚠️ **本文本此前写「矢量图形没有文档流的「节/页」概念 ⇒ 概念不适用」** ——
    #    那句话**对 `placeholder_text` 与 `repeated_slide` 是错的**，理由：
    #
    #    | 项 | task-62 实测 | 为什么它**必须**跑 |
    #    |---|---|---|
    #    | `placeholder_text` | **真跑 → pass** | ★`chart.render_svg()` 的 docstring **明确把占位符判定交给门禁**（「内容里出现占位符 —— 那由门禁拦截，本模块只负责画」）；而 `chart_content_gaps()` **只覆盖 `categories_missing`/`categories_short`，不含占位符** ⇒ 本门禁不跑 ⇒ **图里的占位符【没有任何东西】在查**。 |
    #    | `repeated_slide` | **真跑 → pass** | 判据**跑得动**且结论诚实（「产物只有 1 页，不存在页间重复的可能」）。单份 `.svg` 恒为 1 页 ⇒ 结论恒为空真，但那是**判据的结论**，不是"概念不存在"。 |
    #    | `content_amount` | **真跑 → `fail`** ⚠️ | ★见下方**未解决的判据缺陷**。 |
    #    | `real_table` | `not_checked`「概念不适用」 | ✅ **仍然正确**（`.svg` 没有表格/单元格概念）⇒ **保留在矩阵里**。 |
    #
    # ⚠️⚠️ **`content_amount` 对 `.svg` 是一个【已确认的判据缺陷】，不是"概念不适用"**：
    #    「≥1 段且 ≥120 字」是**散文/页**的计量单位，套在图表上**结构性不满足**
    #    ⇒ **任何合法图表都会被判 `fail`**（实测：3 类目 / 3 数据点的正常图表
    #    → `fail`「1/1 页内容量不足」）。
    #    ★这与 **task-58 修掉的 xlsx 缺陷是【同一个】C-3.2 单位错误**
    #      （"改用该产物类型自己的计量单位"）。
    #    **图表的"内容充分性"计量单位是【数据点】（`chart_data_points` 的 ≥3）**，
    #      而那个判据**已经对 `.svg` 真跑**（实测 `not_checked` 只因缺 `materials`）。
    #    ⇒ 正确处置是在 `content_amount.py` 里加 `kind == "chart"` 分支
    #      （与它已有的 `kind == "xlsx"` 分支同型）——
    #      **该文件不在 task-62 的写范围内**，故**未修**，由
    #      `tests/test_gates_chart_views.py::test_content_amount_still_misapplies_the_prose_unit_to_charts`
    #      显式钉住（**修好后该断言会变红**，提醒更新本段）。
    #    ⚠️ **不把它写进矩阵**：矩阵声明的是"**结构性不跑**"，
    #      而它**跑**（只是判据错）—— 写进去会让守卫报 `unexpectedly_ran`。
    #      ⇒ 这是"矩阵**管不了**判据错误"的边界，**必须靠上面那条断言兜住**。
    #
    # ★★★**修后裁定（开发者 2026-10-13）：上面那条缺陷已修。**
    #    `content_amount.check()` 现在有 `kind == "chart"` 分支，**判为「概念不适用」**
    #    （**不是**补一条"数据点 ≥3"判据 —— 那会与 `chart_data_points` 问**同一个问题**，
    #     是覆盖幻觉，R-32 家族；xlsx 的先例是"同一份证据、不同的问题"，这里连问题都相同）。
    #    依据：图表的"内容充分性"计量单位是**数据点**，而 `chart_data_points`
    #    （`MIN_CHART_DATA_POINTS` = 3）**已对 `.svg` 真跑** —— Lead 实测：给对材料后 **pass**。
    #    ⇒ 本项现在**结构性不跑**了，故**进入矩阵**（此时写进去才不再 `unexpectedly_ran`）。
    #    ⚠️ 上面"不把它写进矩阵"那段**是修前的正确判断**，保留作沿革；
    #       **修后以本条为准**（R-79：不更新就会变成假话）。
    #
    # ★★**同时改了 `is_deliverable()`**：声明为「概念不适用」的项**不再阻塞交付**。
    #    理由见该函数的**边界 4** —— 否则 `.svg` **永远**不可能 `deliverable=True`
    #    （`real_table` 恒为 `not_checked` ⇒ 恒不满足的合取项，R-87）。
    #    ⚠️ 豁免要求**矩阵声明 + 理由文本双满足**，缺一不可（防自证清白）。
    #    ⚠️ 只放过 `not_applicable`：`not_implemented` / `not_decidable` /
    #       缺输入导致的 `not_checked` **仍然阻塞**（宪法 6.5 不变）。
    "chart": {
        "real_table": COVERAGE_NOT_APPLICABLE,
        "content_amount": COVERAGE_NOT_APPLICABLE,
        # AC-18：矢量图没有「文档流末节」这个概念（xlsx 同理，见下）。
        "total_section_summary": COVERAGE_NOT_APPLICABLE,
    },
    # .xlsx：**概念【有】**（工作簿有工作表与表格）。★task-58 之后**只剩 1 项**未实现：
    # `chart_data_points`（见下方矩阵的逐项说明）。⚠️ 本注释此前写「只是本判据还没写」，
    # 那时 `.xlsx` 有 5 项未实现 —— **那 5 项里有 4 项已被 task-58 消掉**（3 项是"接线"、
    # 1 项是"补判据"）。**⇒ 注释里的"几项"是会过期的数字，矩阵才是实测的真相源。**
    # ⚠️ 与 `.svg` 是**两回事**（R-42），故理由类别不同。
    #
    # ★★task-39 实测：**这里原本有 9 项，修复后降到 5 项。**
    # 减掉的 4 项（`instruction_echo` / `template_residue` / `provenance` / `arithmetic`）
    # **不是"补齐了判据"，而是修了一个 fail-closed 的洞**：
    # `instruction_echo._ooxml_text()` 只列了 `xl/sharedStrings.xml`，
    # 而本仓库的 xlsx 写入器用的是 **`inlineStr`**（实测真实产物无 sharedStrings 部件）
    # ⇒ 文本抽取**恒返回空** ⇒ 四项一律 `not_checked`，
    # 而理由写成「产物**无可读文本字段**」—— **读起来像"产物真没文字"，
    # 实际是"抽取器没去看"**（R-89：`not_checked` 只应表示【判不了】，不应表示【没去看】）。
    # **⇒ 这条是 R-89 的第二个实例，而且是【缺口伪装成 fail-closed】的活标本。**
    #
    # ★★★task-58：**这里原本有 5 项，现在只剩 1 项。** 减掉的 4 项**原因各不相同**，
    # 不可混为一谈（R-42）—— 这正是本矩阵 `reason` 字段存在的意义：
    #   | 项 | 为什么现在会跑 | 是"补判据"还是"接线"？ |
    #   |---|---|---|
    #   | `placeholder_text` | Lead 在 `_VIEW_PROVIDERS` 里登记了 xlsx 的**产物侧** provider，并给 `SheetRoundTripView` 补了 `to_view()` | **接线**（R-107：判据早就能跑，只是没接上） |
    #   | `repeated_slide` | 同上 | **接线** |
    #   | `content_amount` | 同上 **+ 判据口径改为行/表**（裁定 C-3.2，task-58） | **接线 + 补判据** |
    #   | `real_table` | task-58 实现了 `inspect_xlsx()` / `_check_xlsx()` | **补判据** |
    #   | `chart_data_points` | task-59 实现了 `_check_xlsx()`；★**接线由 Lead 补完** | **接线** |
    # ⚠️ **这张矩阵【被 Lead 的交付变成了假话】而没有变红之前，是 R-79 的活标本** ——
    # 守卫（`test_coverage_matrix_matches_real_reports`）确实抓到了它，说明守卫是活的。
    # **⇒ 纪律：矩阵的每一格都必须是【实测出来的】，不是【当初写下的】。**
    #
    # ★★`chart_data_points` 这一格是 **R-111 的第二个活标本**（Lead 补完时记录）：
    #   gate-smith 在 task-59 里把 `_check_xlsx()` / `inspect_sheet_charts()` 都写好了
    #   （含 `_range_cells()` 那条"xlsx 图表数据在单元格里、不在 numCache 里"的正确认识），
    #   **但 `check()` 里没有 `.xlsx` 的分派分支** ⇒ 实测 detail 仍报「判据未实现」
    #   ⇒ **写完函数而不在入口分派，等于没写。**
    #   ⇒ 与 R-107（provider 没登记）、R-111（登记了但形状不匹配）**是同一族的第三种形态：
    #      【实现了但没接线】。**
    #   **⇒ 纪律：新判据交付时必须给【端到端证据】（真产物跑一次看 status），
    #      不是"函数写好了"或"单测调它通过了"。**
    # AC-18：工作簿是「工作表 + 表格」结构，没有「最后一节」的概念 ⇒ 概念不适用。
    "xlsx": {"total_section_summary": COVERAGE_NOT_APPLICABLE},
}

#: 允许因**外部输入缺失 / 环境**而 `not_checked` 的项 → **理由里必须出现的标记**。
#:
#: ## ★★自曝缺陷：本白名单的第一版**把断言变成了瞎的**
#
# 第一版是 `{name: "文字说明"}`，而 `assert_coverage_declared` 只按**名字**豁免。
# 而 `.xlsx` 的真实缺口恰好落在名单里：
# `instruction_echo` / `template_residue` / `provenance` / `arithmetic`
# 四项因 `instruction_echo._ooxml_text()` 漏读 `inlineStr` 而 `not_checked`，
# 理由写成「产物**无可读文本字段**」——
# **名字在名单里 ⇒ 被静默豁免 ⇒ 断言对真正的缺口视而不见。**
# **★负对照实测（NC34）**：撤回 xlsx 修复后，
# `test_coverage_matrix_matches_real_reports` **仍然全绿**。
#
# **★通用形式（新增纪律）**：
# > **"按名字豁免"的名单会把"名字"变成【免检通行证】——
# > 缺口只要落在名单里，无论理由多离谱都不会变红。**
# > ⇒ 豁免必须**按理由**（`marker` 必须真的出现在 detail 里），
# > 且名单只应收**与产物自身无关**的外部输入项。
#
# ⚠️ 因此 `instruction_echo` / `template_residue` **已被移出名单**：
# 它们的"读不出文本"是**关于产物**的（产物的文本本该读得到），
# **不属外部输入缺失** ⇒ 必须由矩阵正面声明，不得豁免。
INPUT_DEPENDENT_NOT_CHECKED: dict[str, str] = {
    "count_semantics": "页数约束",
    "provenance": "materials",
    "arithmetic": "materials",
    "render_readback": "LibreOffice",
    # ★task-62 补：`.svg` 走 `<desc>` 路径时**必须**有材料才能判
    # 「写出来的值对不对」（R-65 的修法）—— 缺材料 ⇒ `not_checked`，
    # 且 detail 里明写「本判据需要材料作为独立来源」。
    # ⚠️ **这是【输入相关】，不是【结构性缺口】** ⇒ 按本表登记，**不写进矩阵**
    #   （矩阵只列结构性缺口；写进去会把"缺输入"错报成"这类产物永远判不了"）。
    # ⚠️ 为什么现在才发现：`test_coverage_matrix_matches_real_reports` 的 `cases`
    #   **只覆盖 docx/pptx/xlsx，没有 `.svg`** ⇒ 这一格从未被守卫覆盖
    #   （R-99 家族：**结构多了一处，既有断言不会覆盖它，且仍然全绿**）。
    "chart_data_points": "材料",
}

#: 理由类别 → 该类别 detail 里**必须**出现的措辞（R-42/R-54：状态对、理由也要对）。
COVERAGE_REASON_MARKERS: dict[str, str] = {
    COVERAGE_NOT_APPLICABLE: "概念不适用",
    COVERAGE_NOT_IMPLEMENTED: "未实现",
    COVERAGE_NOT_DECIDABLE: "无法判定",
}


def coverage_gaps_for_kind(kind: str) -> dict[str, str]:
    """该产物类型**结构性**不跑的逐产物检查项（矩阵声明的副本）。"""
    return dict(GATE_COVERAGE_MATRIX.get(kind, {}))


def assert_coverage_declared(
    kind: str, checks: Sequence[Mapping[str, Any]]
) -> dict[str, list[str]]:
    """★断言：实际的 `not_checked` 逐产物集合 **恰好等于**矩阵声明的集合。

    返回 `{"undeclared": [...], "unexpectedly_ran": [...], "reason_mismatch": [...]}`，
    全空 = 通过。**由 `test_coverage_matrix_matches_real_reports` 调用**。

    ## 三类违规（各自对应一种真实失效）

    1. **`undeclared`** —— 出现了矩阵**没声明**的 `not_checked`
       ⇒ **有人新增了一条静默缺口**（R-83 的复发形态）。**这是最重要的一类。**
    2. **`unexpectedly_ran`** —— 矩阵声明它 `not_checked`，实际却跑起来了
       ⇒ 矩阵**过时了**（R-79：交付会让矩阵变成假话）。
    3. **`reason_mismatch`** —— 状态对但**理由类别不符**（R-42/R-54）：
       例如 `.xlsx` 的真表格被写成「概念不适用」（那会把"判据没实现"错报成
       "永远不会有"，是**反向的 R-54**）。

    ⚠️ **输入相关项**只有在**理由真的写了"输入缺失"**时才豁免（见
    `INPUT_DEPENDENT_NOT_CHECKED`）—— **不得只按名字豁免**（那会让名字变成免检通行证）。
    """
    per_artifact = set(PER_ARTIFACT_CHECK_NAMES)
    details = {
        str(check.get("name")): str(check.get("detail", ""))
        for check in checks
        if check.get("status") == "not_checked" and check.get("name") in per_artifact
    }
    actual_nc = set(details)

    # ★豁免必须**按理由**：detail 里真的出现该外部输入的名字，才算"输入问题"。
    #   ⚠️ 只按名字豁免会让本断言对真实缺口变瞎（见常量注释里的 NC34 实测）。
    input_related = {
        name
        for name in actual_nc
        if name in INPUT_DEPENDENT_NOT_CHECKED
        and name not in GATE_COVERAGE_MATRIX.get(kind, {})
        and INPUT_DEPENDENT_NOT_CHECKED[name] in details[name]
    }
    # ⚠️ 名字在名单里、理由却**不含**该标记 ⇒ 这**不是**输入问题，
    #   必须进入结构性比较（否则豁免就成了后门）。
    actual_structural = actual_nc - input_related
    declared = set(GATE_COVERAGE_MATRIX.get(kind, {}))

    undeclared = sorted(actual_structural - declared)
    unexpectedly_ran = sorted(declared - actual_nc)

    reason_mismatch: list[str] = []
    for check in checks:
        name = str(check.get("name"))
        if check.get("status") != "not_checked":
            continue
        expected_category = GATE_COVERAGE_MATRIX.get(kind, {}).get(name)
        if expected_category is None:
            continue
        marker = COVERAGE_REASON_MARKERS[expected_category]
        if marker not in str(check.get("detail", "")):
            reason_mismatch.append(
                f"{name}: 矩阵声明 {expected_category}（理由须含「{marker}」），"
                f"实际理由 {str(check.get('detail', ''))[:70]!r}"
            )

    return {
        "undeclared": undeclared,
        "unexpectedly_ran": unexpectedly_ran,
        "reason_mismatch": sorted(reason_mismatch),
    }


def is_excluded_from_conjunction(
    check: Mapping[str, Any],
    *,
    kind: str | None = None,
    include_report_level: bool = False,
) -> bool:
    """★★**排除规则的唯一实现**（R-99：判定的单一真相源）。

    回答一个问题：**在本入口 / 本产物类型下，这一项是否【不参与】交付合取式？**

    `is_deliverable()`（产物层）、`is_deliverable_for_report()`（报告层）与
    `dispatch.failing_checks()`（生产汇总）**都走它**。
    ⚠️ 此前这条规则只写在 `is_deliverable()` 里 ⇒ `failing_checks()`
    **不知道它**，会把已排除的项重新算成失败 ⇒ **裁定被第二处实现推翻**
    （这正是 C-3.1 当年"实现了却零个生产调用者"的 R-52 复发形态）。

    ## 两种排除（都是"恒为某值的项 = 恒不满足的合取项"，R-87）

    ### ① 报告层项 —— 仅当**本入口**不计入报告层时排除

    `cross_artifact_consistency`（FR-021）的判定对象是"多份产物之间"，
    在**单产物入口**上结构性恒为 `not_checked`。
    裁定 C-3.1（开发者 2026-10-12）：单产物入口排除它；**多产物入口仍必须 `pass`**。

    ### ② 「概念不适用」项 —— 裁定（开发者 2026-10-13）

    `.svg`（kind `"chart"`）的 `real_table` 判据结构上不适用
    （矢量图形没有表格/单元格/页概念）。实测：
    ```
    合法图表（3 类目 / 3 数据点）+ 材料齐全
      ⇒ content_amount not_checked(概念不适用) / real_table not_checked(概念不适用)
      ⇒ deliverable = False（永远）
    ```
    **⇒ 不排除它，`.svg` 就【永远不可能】deliverable=True**，
    而报告会看起来像一个正常工作的判定（R-87 的原始形态）。

    ## ★豁免为什么必须【矩阵声明 + 理由文本】双满足

    两个理由，都必须写下来（否则后人会把它"简化"回去）：

    1. **不能连 `not_implemented` 一起放过** —— 「判据没写」与
       「这个概念不存在」是**代价完全不同的两件事**（R-107 的判别标准），
       放过前者就是真的放宽标准、违反宪法 6.5。
    2. **★不能只按【理由文本】放过** —— 那是**自证清白**：任何判据只要在
       detail 里写一句"概念不适用"就能把自己从合取式里摘出去，
       而**没有第二个人核对过**。本仓库已有一次同型教训：
       `INPUT_DEPENDENT_NOT_CHECKED` 的第一版按**名字**豁免，
       结果 `.xlsx` 的真实缺口恰好落在名单里 ⇒ 断言变瞎（该常量注释里的 NC34 实测）。
    3. **★也不能只按【矩阵声明】放过** —— 矩阵可能过时（R-79），
       而理由文本是**这一份产物的现场证据**。

    **⇒ 两者同时成立才豁免。** 矩阵是**声明**（由 `assert_coverage_declared` +
    `test_coverage_matrix_matches_real_reports` 两道守卫看着，且每一格都必须是
    **实测出来的**）；理由文本是**现场证据**。

    ## ⚠️ 保守方向（与 `is_deliverable()` 的边界 3 一致）

    `kind` 缺省 / 名字未知 / 类型未知时 —— **什么都不排除**（宁可拦住，不可放过）。
    """
    name = str(check.get("name"))
    # ① 报告层项：仅在**本入口**不要求报告层时排除。
    #    ⚠️ 名字同时属于两个分层时**不排除**（保守；见边界 3）。
    if (
        not include_report_level
        and name in REPORT_LEVEL_CHECK_NAMES
        and name not in PER_ARTIFACT_CHECK_NAMES
    ):
        return True
    # ② 「概念不适用」项：矩阵声明 + 理由文本，缺一不可。
    if kind:
        declared = GATE_COVERAGE_MATRIX.get(kind, {})
        if (
            declared.get(name) == COVERAGE_NOT_APPLICABLE
            and COVERAGE_REASON_MARKERS[COVERAGE_NOT_APPLICABLE]
            in str(check.get("detail", ""))
        ):
            return True
    return False


def is_deliverable(
    checks: Sequence[Mapping[str, Any]],
    *,
    kind: str | None = None,
) -> bool:
    """产物层判据：**每个逐产物检查项**都是 `pass` 才可交付。

    - 空列表 → `False`（没有证据 ≠ 通过）
    - 任何逐产物项的 `not_checked` → `False`（宪法 6.5）
    - 任何逐产物项的 `fail` → `False`

    ★★裁定 C-3.1（开发者 2026-10-12）：**报告层项不参与单产物入口的合取式。**
    ★★裁定（开发者 2026-10-13）：**「概念不适用」项也不参与合取式**
      （`kind` 必须传入，且该项须被矩阵声明为 `not_applicable`）。

    ## 为什么（R-87 —— 一个恒为某值的检查项 = 一个恒不满足的合取项）

    本函数此前是 `all(status == "pass")`，**对报告里出现的每一项都要求 pass**。
    而 `cross_artifact_consistency`（FR-021）是**报告层**项，其判定对象是"多份产物之间"，
    在**单产物入口**上**恒为 `not_checked`**（R-38 的既定行为，且这是**正确**的）。

    ⇒ 后果（Lead 实测三份真实报告）：
    ```
    pptx: deliverable=False  not_checked=2 ['arithmetic','cross_artifact_consistency']
    docx: deliverable=False  not_checked=6
    xlsx: deliverable=False  not_checked=10
    ```
    **三者都是 False，且都含 `cross_artifact_consistency`。**
    **⇒ 「结构上无法交付」不是 docx 特有的，而是【所有产物】在单产物入口上的共性。**

    **★通用形式（R-87）**：
    > **一个【恒为某个值】的检查项，等价于一个【恒不满足的合取项】——
    > 它会静默地把整个合取式变成 `false`。**
    > **⇒ 凡"整体判定 = 所有项都满足"的设计，必须先检查：有没有【结构上不可能满足】的项？**
    > **⚠️ 若有，那个整体判定就【永远不可能是 true】，而它会看起来像一个正常工作的判定。**

    ## 修法：把**已有**的分层用进合取式（不新造分层）

    `PER_ARTIFACT_CHECK_NAMES` / `REPORT_LEVEL_CHECK_NAMES` 早就存在
    （见上方常量注释），但**此前没有被 `is_deliverable` 使用** ——
    与 `REPORT_LEVEL_CHECK_NAMES` 曾经"定义了却零使用"是**同一族**问题。

    ## ⚠️ 三条边界（不可越过）

    1. **报告层项仍必须【出现在报告里】** —— 它只是**不参与单产物入口的合取式**，
       **不是不存在**。由 `_report_level_results()` 保证，并由
       `test_report_level_item_still_appears_in_single_artifact_report` 锁死
       （否则"排除出判定"会悄悄变成"排除出报告" —— R-79 家族）。
    2. **多产物入口必须仍要求它 `pass`** —— 见 `is_deliverable_for_report()`。
       否则就是**真的放宽标准**。
    3. **不在本函数里静默丢弃未知名字**：`name` 不在两个分层里时**计入**判定
       （保守方向 —— 宁可拦住，不可放过）。
    4. **★「概念不适用」的豁免必须【矩阵声明 + 理由文本】双满足** ——
       不得只按理由文本（那是**自证清白**），也不得只按矩阵声明
       （矩阵可能过时，而理由文本是**这一份产物的现场证据**）。
       `kind` 缺省时**什么都不排除**（保守方向，与边界 3 一致）。
       ⚠️ **规则本体在 `is_excluded_from_conjunction()`，本函数不自己实现它** ——
       否则 `dispatch.failing_checks()` 会用另一套规则把裁定推翻（R-52/R-99）。
    """
    if not checks:
        return False
    # ★排除规则见 `is_excluded_from_conjunction()` —— **本函数不再自己实现它**
    #   （R-99：判定的单一真相源。`dispatch.failing_checks()` 与
    #    `is_deliverable_for_report()` 走的是**同一个**谓词，不会漂移）。
    scoped = [
        check for check in checks if not is_excluded_from_conjunction(check, kind=kind)
    ]
    if not scoped:
        return False
    return all(check.get("status") == "pass" for check in scoped)


def is_deliverable_for_report(
    checks: Sequence[Mapping[str, Any]],
    *,
    kind: str | None = None,
) -> bool:
    """**多产物/报告入口**的判据：**包含**报告层项在内，全部 `pass`。

    ★裁定 C-3.1 的边界 2：**报告层项在多产物入口上仍必须 `pass`** ——
    `is_deliverable()` 把报告层项排除出单产物合取式，
    **不得**被读成"报告层项从此不用管"。
    本函数就是那条"仍然要管"的落点，由
    `test_report_level_item_is_still_required_at_report_entry` 锁死。

    ⚠️ 但**「概念不适用」项在本入口上同样排除**（2026-10-13 裁定）：
    一份图表在任何入口上都没有"表格"这个概念 —— 排除它不是放宽标准，
    而是**不把"概念不存在"读成"判据失败"**。走 `is_excluded_from_conjunction()`
    的同一个谓词（`include_report_level=True`），不另写一套。
    """
    if not checks:
        return False
    scoped = [
        check
        for check in checks
        if not is_excluded_from_conjunction(
            check, kind=kind, include_report_level=True
        )
    ]
    if not scoped:
        return False
    return all(check.get("status") == "pass" for check in scoped)


# ---------------------------------------------------------------------------
# 未实现的检查项 → not_checked
# ---------------------------------------------------------------------------


def unimplemented_check_names() -> tuple[str, ...]:
    """契约要求但本仓库尚未实现的**逐产物**检查项（保序）。"""
    return tuple(
        name for name in PER_ARTIFACT_CHECK_NAMES if name not in IMPLEMENTED_CHECK_NAMES
    )


def _unimplemented_results() -> list[dict[str, Any]]:
    """为未实现的检查项补 `not_checked`（**这是 fail-closed 的关键一层**）。

    ⚠️ 删掉本函数 → 未实现的检查项会从报告里**消失**，报告看起来"全绿"，
    而实际上有 6 个检查项**从未运行**。负对照见
    `test_dropping_unimplemented_check_makes_it_deliverable`。

    `render_readback` 单独说明：它**已实现**（`gates/render.py`，Lead 交付），
    但需要 LibreOffice。故此处**不**把它列为"未实现"，而是尝试真实调用；
    环境缺 `soffice` 时它自己会返回 `not_checked`（那是**诚实**的能力报告，
    比在此硬编码"未实现"更准确）。
    """
    results: list[dict[str, Any]] = []
    for name in unimplemented_check_names():
        owner = _UNIMPLEMENTED_OWNERS.get(name, "尚未交付的任务")
        results.append(
            make_check_result(
                name,
                "not_checked",
                f"本汇总器尚未接入该检查项（{owner}）。按宪法 6.5 fail-closed 记为未检查，"
                "**不得视为通过** —— 否则报告会呈现为『全部检查通过』，"
                "而实际上本项从未运行",
            )
        )
    return results


def _report_level_results(
    artifacts: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """**报告层**检查项的结果。

    ## 历史（R-38 → T052，两个阶段必须分开看）

    **R-38（已修）**：`REPORT_LEVEL_CHECK_NAMES` 此前**定义了却零使用**
    ⇒ `cross_artifact_consistency`（FR-021）**从不进入报告**（报告只有 11 项，
    而契约要求 12 项）。**fail-open 推演**：11 项全 pass → `is_deliverable()`
    返回 `True`，**而 FR-021 从未运行**。
    ⇒ 修法：如实补一条 `not_checked`（"诚实地说没查"）。

    **T052（本次）**：`gates/crosscheck.py` 已交付 ⇒ 现在**能真的判了**。
    ⇒ 当调用方提供了**多份产物**时，本函数**真的调用 `crosscheck.check()`**，
    而不是一律记 `not_checked`。
    ⚠️ 只补"诚实地说没查"是不够的 —— 那让 FR-021 永远停在"未实现"。

    ## ★为什么不在这里重写分层

    `is_deliverable()`（`:354`）与 `is_deliverable_for_report()`（`:416`）
    **已经是**裁定 C-3.1 的分层落点，且 `dispatch.py` 已接通前者。
    ⇒ 本函数只负责**产出结论**，判定范围由那两个函数决定（**同一条规则一处实现**）。

    ## 单产物 / 无产物时仍然是 `not_checked`（**这不是"没去看"**）

    由 `crosscheck.check()` 给出**正面判定**：「本次共 N 份产物 ⇒ FR-021 的
    适用条件（多份产物）不成立 —— **本项不适用**」（R-89：
    `not_checked` 只表示【判不了】，而这里是"正面判定为不适用"，
    故理由必须把这句话写出来，否则读者会误读成"没查"）。
    """
    if artifacts is not None:
        from bonsai_office.gates import crosscheck

        sources = [
            {
                "id": str(item.get("id") or item.get("artifact_id") or f"产物{i}"),
                "kind": item.get("kind") or item.get("artifact_type"),
                "path": item.get("path") or item.get("absolute_path"),
                "content": item.get("content"),
                # ★`text` 必须透传：不传它 ⇒ 只给了文本的调用方会被判成"读不出来"
                #   ⇒ 恒 `not_checked` ⇒ 多产物入口**永远无法判定**（R-52 不可达）。
                #   我首版漏了这一行，`test_multi_artifact_entry_runs_crosscheck_for_real` 变红。
                "text": item.get("text"),
                # ★R-88：凡"这份产物"必须可指认
                "sha256": item.get("sha256"),
            }
            for i, item in enumerate(artifacts, start=1)
            if isinstance(item, Mapping)
        ]
        result = crosscheck.check(sources)
        # ⚠️ 只保留**报告层**项：`crosscheck` 只产出它自己那一项
        if result.get("name") in REPORT_LEVEL_CHECK_NAMES:
            return [result]
        return [
            make_check_result(
                name, "not_checked",
                f"报告层检查项「{name}」尚无实现（crosscheck 只交付了 "
                f"`cross_artifact_consistency`）",
            )
            for name in REPORT_LEVEL_CHECK_NAMES
        ]

    results: list[dict[str, Any]] = []
    for name in REPORT_LEVEL_CHECK_NAMES:
        results.append(
            make_check_result(
                name,
                "not_checked",
                "本项属**报告层**（需多份产物比对），单产物入口无法判定"
                "（FR-021 跨产物数字一致性）。按宪法 6.5 fail-closed 记为未检查，"
                "**不得视为通过** —— 否则报告会呈现为『全部检查通过』，"
                "而 FR-021 从未运行",
            )
        )
    return results


# ---------------------------------------------------------------------------
# 逐门禁适配
#
# 每个适配器签名统一为 `(ctx) -> CheckResult | list[CheckResult] | None`。
# 返回 None 表示"本次无法运行"（由调用方记 not_checked）。
# ---------------------------------------------------------------------------


#: ★task-39：计量单位（**只影响措辞**，不影响判据）。
#: pptx 的「页」是**版式单元**；docx 的「节」是 `read_doc_views()` 按 kind 分出的块。
#: **两者同名不同义** ⇒ detail 必须各用各的单位（R-54：理由必须与实际判据一致）。
UNIT_FOR_KIND: dict[str, str] = {"pptx": "页", "docx": "节"}

#: 「吃页面视图」的三项门禁（与 `run_pptx_text_gates` 跑的是同一组）。
PAGE_VIEW_CHECK_NAMES: tuple[str, ...] = (
    "placeholder_text",
    "repeated_slide",
    "content_amount",
)

#: ★★task-39：每种产物类型 → (产物侧回读, 内容侧渲染) 的**配对**函数。
#:
#: ⚠️ **为什么要显式配对，而不是靠鸭子类型**：
#: 首版 `_slides_from_content()` 一律 `import deck_to_render_views`（**pptx 的**），
#: 对 docx 也能"碰巧"work —— 因为 `deck_to_render_views` 内部只是
#: `return deck.to_views()`，而 `DocContent` 也有 `to_views()`。
#: **⇒ 配对关系被绕过**：将来 pptx 的 `to_views()` 改了，**docx 会跟着悄悄变**
#: （R-33/R-79 家族：**不对称的地方就是将来漂移的地方**）。
#:
#: 写入器自己声明了**两对**同型函数（见 `docx_writer.DocRoundTripView` 的
#: docstring：「转成 `normalize_slides()` / `content_amount.check()` 的输入项」）：
#:
#: | 产物 | 内容侧 | 产物侧 |
#: |---|---|---|
#: | pptx | `pptx_writer.deck_to_render_views` | `pptx_writer.read_deck_views` |
#: | docx | `docx_writer.doc_to_render_views`   | `docx_writer.read_doc_views` |
#: | xlsx | ★**仍未实现**（见下）              | `xlsx_writer.read_sheet_views` |
#:
#: ★**xlsx 产物侧已登记（R-107 修）**：`read_sheet_views()` **早就写好了、实测可用**，
#:   只是**从没被登记**过 ⇒ 后果是 `crosscheck`（FR-021）**读不出任何 xlsx**
#:   ⇒ 在 fail-closed 下**任何含 xlsx 的多产物运行都无法通过**。
#:   ⇒ 这是 R-52（"实现存在但不可达 = 尚未实现"）的一处实例。
#:   ⚠️ **光登记还不够**：`SheetRoundTripView` 还必须实现 `to_view()` ——
#:   否则视图被**原样透传**，`artifact_pages()` 认不得 `{"name","rows"}`（Lead 实测）。
#:
#: ★**xlsx 内容侧仍未实现**：`xlsx_writer` 没有 `sheet_to_render_views`（"预期视图"）。
#:   ⇒ xlsx **没有"内容侧"通路**（无法从 `SheetContent` 直接取视图）。
#:   **这是真缺口，不是快照陈旧** —— 由 `scripts/check_snapshot.py` 报为 `gap` 类。
#:
#: ★★★**上面这段注释曾经包含一句现在是假话的推断（R-79 的活标本，task-58 修）**：
#:
#:   原文写：「⇒ 所以 xlsx 的逐产物门禁（`content_amount` 等）**仍落 `not_checked`**」。
#:   **这句是错的** —— 它把"**没有内容侧通路**"错误地推断成
#:   "**产物侧门禁也跑不了**"。实测（task-58）：`_view_payload()` 走的是
#:   **产物侧** provider（`read_sheet_views` + `to_view()`），
#:   故 xlsx 的 `placeholder_text` / `repeated_slide` / `content_amount` 全都**真跑**。
#:   ⇒ 这正是 R-59（**不把推断当观测**）：那句"所以…仍落 not_checked"是**推断**，
#:     而它写在注释里、读起来像**观测**，且**没有任何断言会因此变红**。
#:   ⇒ 现在**由 `GATE_COVERAGE_MATRIX["xlsx"]`（实测得出）+ 它的守卫**兜住。
_VIEW_PROVIDERS: dict[str, dict[str, tuple[str, str]]] = {
    "pptx": {
        "artifact": ("bonsai_office.artifacts.pptx_writer", "read_deck_views"),
        "content": ("bonsai_office.artifacts.pptx_writer", "deck_to_render_views"),
    },
    "docx": {
        "artifact": ("bonsai_office.artifacts.docx_writer", "read_doc_views"),
        "content": ("bonsai_office.artifacts.docx_writer", "doc_to_render_views"),
    },
    "xlsx": {
        "artifact": ("bonsai_office.artifacts.xlsx_writer", "read_sheet_views"),
    },
    # ★★task-62：`.svg`（kind `"chart"`）**此前完全没有条目** ⇒ 后果链：
    #   `crosscheck._pages_for` → `_slides_from_artifact(path, kind="chart")`
    #   → `_load_view_provider("chart","artifact")` 返回 `None`
    #   → 记成「**读不出文本**」⇒ `cross_artifact_consistency` 落 `not_checked`
    #   ⇒ ★fail-closed 下 `deliverable = False`
    #   ⇒ **任何含图表的运行必然无法通过。**
    # ⚠️ **光登记还不够**（R-111）：`ChartRoundTripView` 必须实现 `to_view()` ——
    #   否则视图被**原样透传**，`artifact_pages()` 认不得它（与 xlsx 同一个坑）。
    # ⚠️ **两侧都登记**：产物侧给 `crosscheck` 用；内容侧让"内容对但写进文件丢了"
    #   这类缺陷仍可判（产物不可回读时的兜底）。
    "chart": {
        "artifact": ("bonsai_office.artifacts.chart", "read_chart_views"),
        "content": ("bonsai_office.artifacts.chart", "chart_to_render_views"),
    },
}


def _load_view_provider(kind: str, *, side: str) -> Any:
    """取某种产物在 `side` 侧（`artifact` / `content`）的视图提供者。

    R-89：`not_checked` 只应表示【判不了】，不应表示【没去看】。
    所以"这种类型没有配对函数"与"配对函数导入失败"必须**分得开** ——
    前者是"概念不适用"（如 `.svg` 无文档流节），后者是真实故障。
    """
    import importlib

    entry = _VIEW_PROVIDERS.get(kind, {}).get(side)
    if entry is None:
        return None
    module_name, attribute = entry
    try:
        return getattr(importlib.import_module(module_name), attribute)
    except Exception:  # noqa: BLE001 —— 导入失败 = 判不了，交上层记 not_checked
        return None


def _slides_from_artifact(
    path: Path, *, kind: str | None = None
) -> list[dict[str, Any]] | None:
    """**产物侧**的页面视图（优先）。**按 kind 选配对函数**（task-39）。

    不可读 / 无配对函数 / 导入失败 → `None`（交上层记 `not_checked`）。
    """
    if not path.exists():
        return None
    resolved = kind
    if resolved is None:
        resolved = {
            ".pptx": "pptx", ".docx": "docx", ".xlsx": "xlsx", ".svg": "chart",
        }.get(path.suffix.lower())
    provider = _load_view_provider(resolved or "", side="artifact")
    if provider is None:
        return None
    try:
        views = provider(path)
        out = [view.to_view() if hasattr(view, "to_view") else view for view in views]
        return out or None
    except Exception:  # noqa: BLE001 —— 不可读 = 不可判定，交上层记 not_checked
        return None


def _slides_from_content(
    content: Any, *, kind: str | None = None
) -> list[dict[str, Any]] | None:
    """**内容侧**的页面视图（兜底）。**按 kind 选配对函数**（task-39）。"""
    if content is None:
        return None
    provider = _load_view_provider(kind or "", side="content")
    if provider is None:
        return None
    try:
        views = provider(content)
        return list(views) if views else None
    except Exception:  # noqa: BLE001
        return None


def _structure_units(
    path: Any, *, kind: str | None, content: Any = None
) -> list[dict[str, Any]] | None:
    """给结构类门禁用的内容单元视图（产物回读优先，内容对象兜底）。

    ★**不另造第三套回读**：与 `run_page_text_gates()` 走**同一对** provider
    （`_slides_from_artifact` / `_slides_from_content`）—— 两处各写一套的话，
    将来一侧的 `to_view()` 改了，另一侧会静默读到旧形状（R-107 家族）。

    ⚠️ **`path` 必须在这里 `Path(...)` 一次**：`dispatch` 的真实调用点传的是
    **`str`**（`artifact_path=str(path)`），而 `_slides_from_artifact()` 第一行就是
    `path.exists()` ⇒ 传 str 会 `AttributeError: 'str' object has no attribute
    'exists'`。实测代价：4 条冒烟全被 `_safe_call` 吞成 `not_checked`
    ⇒ fail-closed ⇒ **四条全部拒交**（`deliverable 0/4`）。
    ★这正是「单测绿、真产物红」：单测直接传 `Path`，生产传 `str`，形状不同。
    `run_page_text_gates()` 早就做了这次转换（`Path(artifact_path)`），
    本函数上一版漏了 —— 与 R-107 家族同源（**同一个入口有两种入参形状**）。
    """
    resolved = Path(path) if path is not None else None
    units = (
        _slides_from_artifact(resolved, kind=kind) if resolved is not None else None
    )
    if units is None:
        units = _slides_from_content(content, kind=kind)
    return units


def run_page_text_gates(
    *,
    artifact_path: str | Path | None,
    kind: str | None = None,
    content: Any = None,
    materials: Any = None,
    materials_dir: str | Path | None = None,
    request: str | None = None,
) -> list[dict[str, Any]]:
    """跑"吃页面视图"的三个门禁：占位文本 / 节间重复 / 单节内容量。

    优先用**产物回读**的视图（能发现"内容对但写进文件丢了"）；
    产物不可读时才退回内容对象，并在 detail 里注明来源（可追溯）。

    ★task-39：**不再限定 pptx** —— `kind` 决定用哪一对配对函数
    （见 `_VIEW_PROVIDERS`）。docx 的 4 个"节"与 pptx 的"页"是**不同的计量单位**
    （同名不同义），故 detail 里由各门禁自己写明口径。

    ⚠️ `kind` 无配对函数（如 `.xlsx` / `.svg`）时返回三项 `not_checked`，
    **理由必须说清是"无此概念"还是"判据未实现"**（R-42 / R-54）。
    """
    path = Path(artifact_path) if artifact_path is not None else None
    resolved = kind
    if resolved is None and path is not None:
        resolved = {
            ".pptx": "pptx", ".docx": "docx", ".xlsx": "xlsx", ".svg": "chart",
        }.get(path.suffix.lower())
    slides = _slides_from_artifact(path, kind=resolved) if path is not None else None
    source = "产物回读"
    if slides is None:
        slides = _slides_from_content(content, kind=resolved)
        source = "内容对象（产物不可回读）"
    if slides is None:
        # ★R-54：理由必须让读者**分得清**"这种产物没有此概念"与"判据没实现"。
        #   ⚠️⚠️ **task-62 推翻了本文此前对 `.svg` 的判定。** 旧文本写：
        #     「`.svg` 是矢量图形，没有文档流的"节"概念 ⇒ **概念不适用**」
        #   —— 那句话**现在是假的**：task-62 给 `_VIEW_PROVIDERS` 登记了
        #   `chart` 的**两侧** provider，实测三项对 `.svg` **真跑**且结论诚实
        #   （`placeholder_text` → pass；`repeated_slide` → pass「只有 1 页」；
        #     `content_amount` → 见下方）。
        #   ⇒ **`.svg` 的"节/页"概念是存在的**（图表有标题与类目标签，
        #     都是可被占位/重复判据扫描的文本字段）。
        #   ⇒ 走到这里（`slides is None`）只能是**读不出**该 SVG
        #     （文件缺失 / XML 解析失败）—— 那是"**判不了**"，
        #     **既不是"概念不适用"，也不是"判据未实现"**（R-42 三者必须分清）。
        #   ★★**为什么这条必须修（不是措辞洁癖）**：`is_deliverable()` 现在
        #     按**理由文本**排除「概念不适用」项 —— 若这里仍写那句话，
        #     一份**读不出来的** `.svg` 会让三项被**静默放过**
        #     ⇒ 一个真实的"读不出"会被伪装成"概念不存在"，正是 R-89
        #     （`not_checked` 只应表示【判不了】，不应表示【没去看】）的复发形态。
        #     这是 R-79 的活标本：**别人的交付让这里的理由变假，而它不会变红。**
        #   ⚠️ `.xlsx` 仍走"判据未实现"：它的**内容对象侧**通路确实没接
        #     （`xlsx_writer` 没有 `sheet_to_render_views`）—— 与 `.svg` 不同，
        #     那边是**真的没实现**（R-107："没接线"与"没实现"是两件代价不同的事）。
        if resolved in ("xlsx", "unknown", None, ""):
            reason = (
                f"**判据未实现**：本入口尚未接入 {resolved or '该'} 类型的内容侧视图"
                "（**不是**「等某个任务交付」）。按宪法 6.5 fail-closed 记为未检查"
            )
        elif resolved == "chart":
            reason = (
                "读不出该 `.svg` 的文本视图（文件缺失 / XML 解析失败），无法判定"
                "（按宪法 6.5 fail-closed，不得视为通过）。"
                "⚠️ 本项对 `.svg` **不是「概念不适用」** —— task-62 已接入 provider，"
                "正常 `.svg` 上三项真跑；走到本分支只说明**这一份**读不出来"
            )
        else:
            reason = (
                "既无法回读产物、也没有可用的内容对象，无法判定"
                "（按宪法 6.5 fail-closed，不得视为通过）"
            )
        return [
            make_check_result(name, "not_checked", reason)
            for name in PAGE_VIEW_CHECK_NAMES
        ]

    results: list[dict[str, Any]] = []
    for module in (placeholder, repetition, content_amount):
        try:
            # ★task-39：`content_amount` 需要 kind 与产物路径 ——
            # docx 走裁定 C-3.2 的**不同口径**（见该模块 docstring），
            # 且它的 (b) 分支需要产物里的**真表格物证**。
            if module is content_amount:
                result = dict(
                    module.check(
                        slides,
                        kind=resolved,
                        artifact_path=path,
                        materials=_resolve_materials(materials, materials_dir),
                        request=request,
                    )
                )
            elif module is repetition:
                # ★D-6：节内重复判据只适用于散文产物（docx/pptx）；
                #   xlsx/chart 的结构性重复（行内标识/参数串）会误杀，
                #   由 repetition.check 内部按 kind 跳过（节间 Jaccard 照旧）。
                result = dict(
                    module.check(
                        slides,
                        unit=UNIT_FOR_KIND.get(resolved or "", "页"),
                        kind=resolved,
                    )
                )
            else:
                result = dict(module.check(slides, unit=UNIT_FOR_KIND.get(resolved or "", "页")))
            result["detail"] = f"[{source}] {result.get('detail', '')}"
            results.append(result)
        except Exception as error:  # noqa: BLE001 —— 门禁自身崩了也不能变 pass
            results.append(
                make_check_result(
                    module.CHECK_NAME,
                    "not_checked",
                    f"门禁执行异常（{type(error).__name__}: {error}）："
                    "无法判定，按 fail-closed 不得视为通过",
                )
            )
    return results


#: 旧名保留（task-39 起该函数不再限定 pptx，新代码请用 `run_page_text_gates`）。
run_pptx_text_gates = run_page_text_gates


def _safe_call(
    name: str, func: Callable[[], dict[str, Any]]
) -> dict[str, Any]:
    """调用一个门禁；异常一律转为该项的 `not_checked`（绝不 `pass`）。"""
    try:
        result = dict(func())
    except Exception as error:  # noqa: BLE001
        return make_check_result(
            name,
            "not_checked",
            f"门禁执行异常（{type(error).__name__}: {error}）："
            "无法判定，按 fail-closed 不得视为通过",
        )
    if result.get("name") != name:
        return make_check_result(
            name,
            "not_checked",
            f"门禁返回了意外的检查项名 {result.get('name')!r}（期望 {name!r}）："
            "无法判定，按 fail-closed 不得视为通过",
        )
    if result.get("status") not in ("pass", "fail", "not_checked"):
        return make_check_result(
            name,
            "not_checked",
            f"门禁返回了非法状态 {result.get('status')!r}：无法判定，按 fail-closed 处理",
        )
    return result


def _render_readback_result(
    artifact_path: str | Path | None, expected_pages: int | None = None
) -> dict[str, Any]:
    """渲染回读（`gates/render.py`，需 LibreOffice）。

    该模块由 Lead 并行交付；**未就绪时记 `not_checked` 而不是崩溃**
    —— 与本模块对它"已实现但可能环境不可用"的定位一致。

    ⚠️ **R-37**：`expected_pages` **不再往里传**。
    本函数此前把 `constraints["page_count"]`（**请求**要几页）当成"产物页数"传给
    `render.check`，而后者 docstring 写的是「产物的页数」—— **语义错位**：
    既让 render 报出"请求页数 ≠ 产物页数"（那是 `count_semantics` 的职责），
    又会在"渲染丢页数恰好等于请求页数差"时**假 pass**。
    现在页数基准由 `render` 自己从产物数，本函数**不再提供**任何页数。
    """
    try:
        from bonsai_office.gates import render as render_module
    except Exception as error:  # noqa: BLE001 —— 模块不存在/导入崩
        return make_check_result(
            "render_readback",
            "not_checked",
            f"渲染回读模块不可用（{type(error).__name__}: {error}）："
            "按 fail-closed 不得视为通过",
        )
    return _safe_call(
        "render_readback",
        lambda: render_module.check(artifact_path),
    )


# ---------------------------------------------------------------------------
# 数字溯源 / 算式求值（T038 / T039）—— **真实调用**，不是"名单接入"
#
# ⚠️ 这两个门禁的 `artifact` 与 `materials` 形态是**实测确定**的，不要凭直觉传：
#
# | 传入 | 结果 |
# |---|---|
# | `artifact=str(产物路径)` | ❌ **最危险**：单个字符串被当成「一整页正文」→ 扫的是**文件路径**里
# |                          | 没有数字 → 返回 `pass`（"未出现任何数字"）。**看起来全绿，实际什么都没查**。 |
# | `artifact=[(页码, 文本)]` | ❌ 返回 `None` → `not_checked`。这是 `artifact_pages()` 的**返回**类型，
# |                          | **不是**它接受的输入类型（Lead 转述的任务书写成了输入形态，实测不成立）。 |
# | `artifact=[Mapping]`     | ✅ 即写入器 `to_view()` 的形态（`kind`/`title`/`paragraphs`），逐页保留页码。 |
# | `artifact=[str]`         | ✅ 每项一页。 |
# | `materials={"文件名": 正文}` | ❌ 返回 `None` → `not_checked`（`materials_text` 只认 `text`/`content`/`body` 键）。 |
# | `materials=[{"name","text"}]` | ✅ |
# | `materials=str` / `[str]` | ✅ |
#
# 上表每一条都由 `tests/test_gates_report.py::test_materials_gate_input_forms_are_verified`
# 在真实模块上回放断言 —— 形态若漂移，测试立刻变红。
# ---------------------------------------------------------------------------


def _materials_pages(artifact_path: str | Path | None) -> list[Any] | None:
    """给 provenance/arithmetic 的**产物**输入（逐页）。

    pptx 走写入器**真实回读**（`to_view()` 形态，保留页码）；其它类型退化为
    "整份文本当一页"。都拿不到 → `None`（上层 fail-closed）。
    """
    path = Path(artifact_path) if artifact_path is not None else None
    if path is None or not path.exists():
        return None

    if path.suffix.lower() == ".pptx":
        try:
            from bonsai_office.artifacts.pptx_writer import read_deck_views

            views = read_deck_views(path)
        except Exception:  # noqa: BLE001 —— 回读失败 → 退化到文本提取
            views = None
        if views:
            pages = [view.to_view() for view in views]
            if pages:
                return pages

    # 非 pptx（或 pptx 回读失败）：用文本提取，整份当一页
    text = instruction_echo.extract_text_fields(path)
    if not text:
        return None
    joined = "\n".join(field for field in text if field.strip())
    return [joined] if joined.strip() else None


# ---------------------------------------------------------------------------
# 表格结构提取（task-28：让 `arithmetic` 能判「合计列填得对不对」）
# ---------------------------------------------------------------------------


def _iter_tables(content: Any) -> list[Any]:
    """从内容对象里取出全部 `TableContent`（**保留行列结构**）。

    ## 为什么必须走 `content` 而不是产物文本（task-28 的根因）

    `_materials_pages()` 给 `arithmetic` 的是**拍平后的文本** —— 实测真实 docx：
    ```
    '片区' / '单产' / '总产量'      ← 表头拆成 3 个独立行
    '东片区' / '[412]' / '[1280]'   ← 每格一行
    '合计' / '[2430]' / '[2430]'
    ```
    **行、列结构全丢** ⇒ `total_row` 的横向（同一行）与纵向（同一列）判据
    **都无法执行**。所以合计填错的产物会被判 `pass`（实测：
    `regress_docx3` 的单产列合计填了总产量的 2430，`arithmetic` 仍报
    「未发现明文算式，FR-019 无可核对项」）。

    `content` 是**适配器交回的对象**（`dispatch` 的 `content=` 入参），
    里面 `TableContent.rows/header` **结构完好**，且**在我的写范围内可达**。

    ⚠️ **只认 `TableContent`，不认文本** —— 用文本反推结构会重蹈
    `grid_fields()` 的覆辙（单元格内容本身可含 `" | "`，反解会静默改坏列数）。
    """
    if content is None:
        return []

    from bonsai_office.artifacts.content import TableContent

    found: list[Any] = []
    seen: set[int] = set()

    def visit(node: Any, depth: int = 0) -> None:
        if depth > 6 or node is None:
            return
        if isinstance(node, TableContent):
            if id(node) not in seen:
                seen.add(id(node))
                found.append(node)
            return
        # 只走"容器"的已知字段，避免把字符串/数字也当容器递归
        for attribute in ("table", "blocks", "slides"):
            child = getattr(node, attribute, None)
            if child is None:
                continue
            if isinstance(child, (list, tuple)):
                for item in child:
                    visit(item, depth + 1)
            else:
                visit(child, depth + 1)

    visit(content)
    return found


def _independent_totals(materials: Any) -> dict[int, float] | None:
    """从**材料**里解析「合计」值，作为**列合计的独立来源**（task-28 / Lead 裁决）。

    ## ⚠️ 为什么这里**故意**返回 `None`（而不是尽力猜）

    Lead 的裁决是明确的：
    > `independent_total` **由材料/请求解析得到**，**不得从产物自身取**（那是循环论证）。
    > **属材料解析，不是契约层能猜的** —— 若调用方拿不到 → **`not_checked` + 留痕**。

    而**「哪一列的合计」在材料里几乎无法确定性归属**。实测反例（model-smith 提供）：
        材料：「合计种植面积4440亩，总产量2622.6吨，加权平均亩产约0.5907吨」
    ⇒ 一句话里 **3 个数、3 种单位、彼此不是相加关系**，而且**没有列名**。
    材料里的「合计 2430 吨」到底对应产物的**哪一列**，从文本**推不出来** ——
    产物那列可能叫「总产量」「产量」「吨数」。

    **⇒ 宁可不判（`not_checked` + 留痕），也不猜列归属。** 猜错 = 误杀合法产物（R-55）。
    这**不是**未实现，而是**刻意的能力边界**：它保证"没法查"永远不会被读成"查过没问题"。

    ## 已知的真实代价（如实记录，勿当成已解决）

    实测真实产物 `regress_docx3/output/docx-01.docx` 的 **F2 形态**
    （单产列合计填了总产量列的 `2430`，应为 `810`）中，
    **材料只给了「合计2430吨」**（对应总产量列），**没给单产列的合计**
    ⇒ 纵向判据**无独立来源** ⇒ 该缺陷靠纵向判据**抓不到**。
    它只可能被表内自证（`_find_copied_total`，抓"抄别列"形态）抓住。
    **⇒ 这是本任务如实上报的能力空洞，不粉饰。**
    """
    return None


#: `_total_row_spec_payload()` **必须**搬运的全部键 —— 与契约 `$defs.TotalRowSpec.properties` 同名。
#:
#: ★★为什么这是一条**显式常量 + 断言**，而不是"记得加就行"（R-95 / R-99）：
#:
#: `total_row_spec` 有**四处**逐字段登记表：
#: ```
#: ① specs/.../model-output.schema.json  $defs.TotalRowSpec.properties   （契约）
#: ② model/schema.py                     TotalRowSpec（pydantic）
#: ③ artifacts/content.py                TotalRowSpecContent（dataclass）
#: ④ gates/report.py                     _total_row_spec_payload（本函数）  ← ★本常量守这里
#: ```
#: 2026-10-12 实测（R-99）：C-3.4 给契约加了 3 个字段后，
#: ①②③ 都跟上了，**④ 仍是 4 键** —— 而当时那条一致性断言叫
#: `test_three_registries_agree_on_field_names`，**它的覆盖范围明写着 ①②③**。
#:
#: **⇒ 通用纪律（R-99）**：
#: > **当一个"多处必须一致"的结构新增了一处时，【原有的断言不会自动覆盖新处】——
#: > 而它会继续变绿，让新增的缺口看起来不存在。**
#: > **⚠️ 判据：修完"某处不一致"后，必须回答"现在共有几处？断言覆盖了几处？"；
#: > 两者不等 ⇒ 剩下的处【没有任何断言守着】，它们的失败只会表现为【数据消失】。**
#:
#: **★本常量的存在就是为了让"④ 少一个键"变成一条【会红的断言】**，
#: 而不是"门禁永远看不到某个字段、⑧b 静默退回表头猜测"。
TOTAL_ROW_SPEC_PAYLOAD_KEYS: tuple[str, ...] = (
    "total_column_index",
    "addends",
    "total_row_index",
    "unit",
    "aggregation",
    "numerator_column_index",
    "denominator_column_index",
)


class RegistryFieldMissingError(AttributeError):
    """★★**登记表缺字段** —— 这是**程序缺陷**，不是"数据形态异常"。

    ## 为什么要专门造一个异常类型（Lead 裁定 (A)）

    修复前 `_total_row_spec_payload()` 的形态是：
    ```python
    try:
        return { ...4 个键... }
    except Exception:   # noqa: BLE001 —— "形态异常 ⇒ 视为没有可用声明，不崩"
        return None
    ```
    **⇒ 一个 `except` 里【同时】包着两类性质完全不同的失败：**

    | 失败性质 | 例 | 应然处置 |
    |---|---|---|
    | **数据形态异常** | `spec.addends` 是字符串 | 「没有可用声明」→ `None` **正确** |
    | **★程序写错** | `spec.aggregation` 不存在（③ 没搬字段） | **必须炸/必须红** |

    **★后果比"少一个键"严重得多**：`AttributeError` 被吞成 **`None`** ⇒
    **不是"少了 `aggregation`"，而是 `total_column_index`/`addends` 也一起消失** ⇒
    ⑧b 于是**退回表头猜测**。**那是把"代码缺陷"伪装成"模型没声明"，而且【它不会红】。**

    **★通用纪律**：
    > **一个 `except` 里【同时】包着"数据形态可能异常"与"程序可能写错"两类失败，
    > 就是把后者伪装成前者。**
    > **⚠️ 判据：`except` 的作用域必须【只】覆盖它声明要覆盖的那类失败**（R-42 家族）。

    继承 `AttributeError` 是为了**语义准确**（"取不到这个属性"），
    同时让它**不被 `except (TypeError, ValueError)` 捕获** ⇒ 一路抛到调用方 ⇒ 立刻可见。
    """


def _total_row_spec_payload(spec: Any) -> dict[str, Any] | None:
    """把 `TotalRowSpecContent` 转成**纯数据**（⑧a / R-50 的最后一处断点）。

    ## 为什么要有这一步（这是 R-50「登记了三处、接通了零处」的收尾）

    ```
    契约 TableBlock.properties 含 total_row_spec   ← 登记在册
    model/schema.py 有该字段                        ← 登记在册
    artifacts/content.py 承载该字段（task-34）      ← 登记在册
    gates/report.py 搬运它                          ← ★本函数（⑧a）
    gates/arithmetic.py 消费它                      ← ⑧b
    ```
    在 ⑧a 之前，`_tables_payload()` 只搬 `header`/`rows` ⇒ **spec 在这一层被静默丢弃**，
    与 `content.py` 此前那次静默丢弃（task-34）**是同一个缺陷换个位置**。

    ## 为什么用纯 dict（不直接把 `TotalRowSpecContent` 传下去）

    与 `header`/`rows` 同一理由：让 `arithmetic.check` **不 import 产物层** ——
    那道依赖会让门禁层与写入器层耦合（`gates` 只该读数据）。
    且 `_tables_payload` 已在函数内 import `TableContent`，这层桥由它统一负责。

    ## 拿不到 spec ⇒ 返回 `None`（**不是空 dict**）

    `None` 与 `{}` 必须区分：前者是"没有声明"，后者是"声明了但字段为空"。
    ⑧b 侧据此退回表头猜测（`None`）而不是判"声明无效"（`{}`）。

    ## ★★两类失败必须分开（Lead 裁定 (A)，见 `RegistryFieldMissingError`）

    - **数据形态异常**（`TypeError`/`ValueError`：字段在，但值不是整数…）
      ⇒ `None`，语义是"没有可用声明" —— **保持原行为，这是对的**。
    - **★登记表缺字段**（`AttributeError`：③ 根本没搬这个字段）
      ⇒ **抛 `RegistryFieldMissingError`，绝不静默变 `None`。**

    ⚠️ 旧形态的 `except Exception` 会把后者也吞掉，
    **而"整个 payload 变 None"的表现是"模型没声明"—— 一个不会红的伪装。**

    ## ⚠️ 字段是逐个取的，不是一个 `dict` 字面量

    这样每个字段的取值**各自**在 try 里，且 `AttributeError` 的**来源**可以精确报出
    （"③ 没搬 `aggregation`"而不是"payload 没了"）。
    """
    if spec is None:
        return None

    # ★第一步：先断言"登记表本身完整"（AttributeError 在这里抛，不被形态异常吞掉）
    for name in TOTAL_ROW_SPEC_PAYLOAD_KEYS:
        if not hasattr(spec, name):
            raise RegistryFieldMissingError(
                f"`total_row_spec` 的登记表缺字段 `{name}`："
                f"`{type(spec).__name__}` 上没有该属性。"
                f"⚠️ 这是**程序缺陷**（上游登记表没搬这个字段），"
                f"**不是**「模型没声明」—— 按裁定 (A) 必须【立刻可见】，"
                f"不得静默降级为 `None`（那会让 ⑧b 退回表头猜测，"
                f"把代码缺陷伪装成数据缺失）。"
                f"本对象实际有的字段：{sorted(vars(spec)) if hasattr(spec, '__dict__') else '（无 __dict__）'}"
            )

    # ★第二步：形态转换 —— 只捕"数据形态异常"这一类
    try:
        payload: dict[str, Any] = {
            "total_column_index": int(spec.total_column_index),
            "addends": [int(item) for item in spec.addends],
            "total_row_index": (
                None if spec.total_row_index is None else int(spec.total_row_index)
            ),
            "unit": None if spec.unit is None else str(spec.unit),
            # ★C-3.4 / task-45：口径与分子/分母下标（此前在这一层被静默丢弃）
            "aggregation": (
                None if spec.aggregation is None else str(spec.aggregation)
            ),
            "numerator_column_index": (
                None
                if spec.numerator_column_index is None
                else int(spec.numerator_column_index)
            ),
            "denominator_column_index": (
                None
                if spec.denominator_column_index is None
                else int(spec.denominator_column_index)
            ),
        }
    except (TypeError, ValueError):
        # ⚠️ 只捕形态异常 —— **不得**写 `except Exception`（那会把程序缺陷也吞掉）
        return None

    # ★第三步：自证 —— 搬出来的键必须**恰好**是契约的字段集
    if set(payload) != set(TOTAL_ROW_SPEC_PAYLOAD_KEYS):
        raise RegistryFieldMissingError(
            f"payload 键集合与常量不一致：{sorted(payload)} != "
            f"{sorted(TOTAL_ROW_SPEC_PAYLOAD_KEYS)}"
        )
    return payload


def _tables_payload(tables: list[Any]) -> list[dict[str, Any]]:
    """把 `TableContent` 列表转成**纯数据**（`arithmetic` 不依赖 content 模块）。

    用纯 `dict`/`list` 传参是为了让 `arithmetic.check` **不 import 产物层** ——
    那道依赖会让门禁层与写入器层耦合（`gates` 只该读数据）。

    ★⑧a：**`total_row_spec` 必须一起搬**（`None` = 产物没声明）。
    ⚠️ 不搬它 ⇒ ⑧b 永远读不到值 ⇒ R-52（"实现存在但不可达 = 尚未实现"）。
    """
    payload: list[dict[str, Any]] = []
    for table in tables:
        try:
            header = [str(cell) for cell in table.header]
            rows = [[str(cell) for cell in row] for row in table.rows]
        except Exception:  # noqa: BLE001 —— 形态异常 → 跳过该表，由上层如实报数
            continue
        if not header:
            continue
        # ⚠️ `getattr` 而非直接取属性：`TableContent` 是**别人的写范围**，
        # 若将来该字段被改名/移除，这里要**降级成"没有声明"**而不是抛错
        # （抛错会被 `_safe_call` 兜成 `not_checked`，让整个算术门禁静默失效）。
        spec = _total_row_spec_payload(getattr(table, "total_row_spec", None))
        payload.append({"header": header, "rows": rows, "total_row_spec": spec})
    return payload


#: 视为"材料文本"的后缀。二进制格式不读 —— 读进来是乱码，会污染数字索引。
_TEXT_SUFFIXES = frozenset(
    {".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".yaml", ".yml", ".rst", ".log"}
)

#: 单个材料文件的读取上限（防止把巨大文件读进内存）。超出则**跳过并记录**，
#: 不静默截断（宪法 6.3：不得静默截断）。
_MAX_MATERIAL_BYTES = 8 * 1024 * 1024


def _read_materials_dir(materials_dir: str | Path) -> list[dict[str, str]] | None:
    """把 `materials/` 目录读成 `[{"name","text"}]`（`materials_text` 认可的形态）。

    - `dispatch` 的真实调用点传的是 **`materials_dir`（Path）**，而
      `provenance`/`arithmetic` 需要的是**材料正文** —— 中间的这层桥由本函数提供。
      ⚠️ 这是本次集成发现的一处**接口落差**（已回报 Lead）：契约两侧形态不接，
      没有这一层，两个门禁在产品里会恒为 `not_checked`。
    - 只读文本类后缀；读不了的文件**跳过**（返回的结果里不含它），
      并在调用方的 detail 里体现数量，不假装读过。
    """
    directory = Path(materials_dir)
    if not directory.is_dir():
        return None

    entries: list[dict[str, str]] = []
    for item in sorted(directory.rglob("*")):
        if not item.is_file() or item.suffix.lower() not in _TEXT_SUFFIXES:
            continue
        try:
            if item.stat().st_size > _MAX_MATERIAL_BYTES:
                continue
            text = item.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        entries.append({"name": item.relative_to(directory).as_posix(), "text": text})
    return entries or None


def _resolve_materials(
    materials: Any, materials_dir: str | Path | None
) -> list[Any] | str | None:
    """得到门禁认可的**材料正文**形态；`None` = 拿不到（→ `not_checked`）。

    优先用显式传入的 `materials`（直接调用/测试用），否则从 `materials_dir` 读。
    """
    if materials is not None:
        from bonsai_office.gates import provenance as provenance_module

        if provenance_module.materials_text(materials) is not None:
            return materials
    if materials_dir is not None:
        return _read_materials_dir(materials_dir)
    return None


def _outline_scaffold_result(
    target: str | Path,
    target_kind: str | None,
    materials: Any,
    materials_dir: str | Path | None,
) -> dict[str, Any]:
    """`outline_scaffold` 的调用壳：把材料正文摊平后传下去（§4.4 法条豁免用）。

    ⚠️ `provenance` 模块在 `_resolve_materials()` 里是**函数内局部导入**的，
    这里同样局部导入 —— 模块级没有 `provenance_module` 这个名字（曾因此
    抛 `NameError` 被 `_safe_call` 转成 `not_checked`，被
    `test_chart_coverage_matrix_matches_measured_behaviour` 抓住）。
    """
    from bonsai_office.gates import provenance as provenance_module

    materials_text = ""
    resolved = _resolve_materials(materials, materials_dir)
    if resolved is not None:
        materials_text = provenance_module.materials_text(resolved) or ""
    return outline_scaffold.check(
        target, kind=target_kind, materials_text=materials_text
    )


def _external_ungrounded_from(route_decision: Any) -> Any:
    """从路由决策里取出 Needle 自报的"无据字段"（`RouteDecision.ungrounded`）。

    这是 Needle 最有价值的输出，直接喂给数字溯源门禁（见 `router.py` 字段注释）。
    拿不到就返回 `None`（门禁侧视为"没有外部信息"，不是"没有编造"）。
    """
    if route_decision is None:
        return None
    ungrounded = getattr(route_decision, "ungrounded", None)
    if ungrounded is None and isinstance(route_decision, Mapping):
        ungrounded = route_decision.get("ungrounded")
    if not ungrounded:
        return None
    return tuple(str(item) for item in ungrounded)


def materials_gates(
    *,
    artifact_path: str | Path | None,
    materials: Any = None,
    materials_dir: str | Path | None = None,
    route_decision: Any = None,
    content: Any = None,
    content_available: bool | None = None,
    number_table: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """**真实调用** `provenance` 与 `arithmetic`（T038 / T039）。

    两者的签名相同：`check(artifact, materials, external_ungrounded=None)`，
    且内部都用 `provenance.artifact_pages()` 归一化 —— 故此处传"可识别形态"，
    **不自己另造形态**。

    失败模式全部 fail-closed：拿不到产物文本或材料 → 门禁自己返回 `not_checked`。

    ## ★`content_available`（R-124 / 缺口 A，**显式声明，不在此处猜**）

    区分「宿主**拿不到**内容对象」与「拿到了、但产物**本来就没有**表格」——
    原先 `tables or None` 把两者抹成同一个 `None`（R-124）。

    ⚠️ **不能在此处按 `content is not None` 推导**：`check_artifact` 有**两个调用者**，
    对 `content=None` 的语义**完全不同**：
      ① `dispatch.dispatch_item()`（`dispatch.py:944`）—— **真的去拿了**，
         拿不到（`None`）**才是**"宿主拿不到"；
      ② `make_quality_report()`（本文件 `:1737`）—— 报告聚合步骤，
         它的入参**本来就不含 content**，`None` 只表示"这个入口不带它"。
    ⇒ 若按 `content is not None` 推导，会把 ② 全部误判成 fail-closed
      （实测：5 条既有 `.svg` 报告路径测试变红）。
    ⇒ 故**由调用者显式声明**；缺省 `None` = 未知 ⇒ `arithmetic` 维持旧行为（向后兼容）。
    """
    try:
        from bonsai_office.gates import arithmetic as arithmetic_module
        from bonsai_office.gates import provenance as provenance_module
    except Exception as error:  # noqa: BLE001 —— 模块缺失 → not_checked，不崩
        note = f"数字门禁模块不可用（{type(error).__name__}: {error}）"
        return [
            make_check_result(name, "not_checked", f"{note}：按 fail-closed 不得视为通过")
            for name in ("provenance", "arithmetic")
        ]

    pages = _materials_pages(artifact_path)
    resolved = _resolve_materials(materials, materials_dir)
    external = _external_ungrounded_from(route_decision)

    # task-28：表格**结构**只有内容对象里有（产物文本是拍平的）。
    # ⚠️ 只有 `arithmetic` 接受它；`provenance` 的签名没有这两个参数，
    # 故按模块分别供给（不靠"全塞进去被忽略"的名单法 —— 那是 R-40 的成因）。
    #
    # ★R-124（缺口 A）：**"宿主拿不到"与"产物没有表格"必须用不同表示。**
    # 原先这里是 `"tables": tables or None` —— `or None` 把两者抹成同一个 `None`，
    # 而 `arithmetic` 侧只能看到 `None`，无法区分：
    #   (a) 宿主拿不到内容对象（真正的 fail-closed 场景）
    #   (b) 拿到了、但产物本来就没有表格（**合法**的"没有该输入"）
    # ⚠️ **信号必须在 `_iter_tables()` 之前取**：`_iter_tables(None) -> []`
    #    与 `_tables_payload([]) -> []` 之后已经不可区分，事后再看是救不回来的。
    #
    # ★★**但信号不能在这里"猜"**（R-105：新判据的输入从哪来？）：
    # `check_artifact` 有**两个调用者**，对 `content=None` 的语义**完全不同**：
    #   ① `dispatch.dispatch_item()`（`:944`）—— **真的去拿了** content，
    #      拿不到（`None`）才是"宿主拿不到"；
    #   ② `make_quality_report()`（本文件 `:1737`）—— 报告聚合步骤，
    #      它的入参**本来就不含 content**，`None` 只表示"这个入口不带它"，
    #      **不是**"宿主拿不到"。
    # ⇒ 若在此处按 `content is not None` 推导，会把 ② 全部误判成 fail-closed
    #   （实测：5 条既有测试变红，全是 `.svg` 报告路径）。
    # ⇒ 故 `content_available` **必须由调用者显式声明**，缺省 `None` = 未知 ⇒ 旧行为。
    tables = _tables_payload(_iter_tables(content))
    independent = _independent_totals(resolved)
    # ★建议 1（plan.md §14.5）：宿主数字表透传给 provenance（表核对路径）。
    # 与 `content_available` 同一纪律（R-127）：**由调用者显式声明**，
    # 本函数不自己猜（`make_quality_report` 入口天然没有表，缺省 None = 旧行为）。
    extra_by_name: dict[str, dict[str, Any]] = {
        "arithmetic": {
            "tables": tables or None,
            "independent_totals": independent,
            "content_available": content_available,
        },
    }
    if number_table is not None:
        extra_by_name.setdefault("provenance", {})["number_table"] = number_table

    results: list[dict[str, Any]] = []
    for module in (provenance_module, arithmetic_module):
        extra = extra_by_name.get(module.CHECK_NAME, {})
        results.append(
            _safe_call(
                module.CHECK_NAME,
                lambda module=module, extra=extra: module.check(
                    pages, resolved, external, **extra
                ),
            )
        )
    return results


def chart_and_count_gates(
    *,
    artifact_path: str | Path | None,
    kind: str | None = None,
    constraints: Mapping[str, Any] | None = None,
    materials: Any = None,
    materials_dir: str | Path | None = None,
) -> list[dict[str, Any]]:
    """**真实调用** `chart_data_points` 与 `count_semantics`（T040 / T041）。

    两者签名不同，故与 `materials_gates()` 分开：
    - `chart_data_points.check(artifact_path=..., kind=...)`
    - `count_semantics.check(artifact_path=..., kind=..., constraints=...)`

    ## `materials`（task-26b-2 / R-65）

    `chart_data_points` 在 `.svg` + `<desc>` 路径上要判**数值是否与材料一致**
    ⇒ 必须拿到**材料正文**（独立来源）。这里用与 `materials_gates()` **同一个**
    `_resolve_materials()` 解析，保证两条路径口径一致（不出现两套材料形态）。
    **拿不到材料时该门禁自己返回 `not_checked`**，这里不做任何兜底。

    ⚠️ **`count_semantics` 必须收到 `constraints`** —— 它的判据是"产物页数是否
    满足请求的页数语义"。拿不到 `constraints` 时它自己返回 `not_checked`
    （区分了"请求本来就没提页数"=pass 与"没给我信息"=not_checked）。
    这里**不做任何解释/兜底**，把原始 `constraints` 直传，避免汇总器与门禁
    出现两套口径。

    失败模式全部 fail-closed：模块缺失或调用抛错 → `not_checked`（绝不 `pass`）。
    """
    try:
        from bonsai_office.gates import chart_data_points as chart_module
        from bonsai_office.gates import count_semantics as count_module
    except Exception as error:  # noqa: BLE001 —— 模块缺失 → not_checked，不崩
        note = f"图表/页数门禁模块不可用（{type(error).__name__}: {error}）"
        return [
            make_check_result(name, "not_checked", f"{note}：按 fail-closed 不得视为通过")
            for name in ("chart_data_points", "count_semantics")
        ]

    resolved_materials = _resolve_materials(materials, materials_dir)

    return [
        _safe_call(
            chart_module.CHECK_NAME,
            lambda: chart_module.check(
                artifact_path=artifact_path,
                kind=kind,
                materials=resolved_materials,
            ),
        ),
        _safe_call(
            count_module.CHECK_NAME,
            lambda: count_module.check(
                artifact_path=artifact_path, kind=kind, constraints=constraints
            ),
        ),
    ]


def check_artifact(
    artifact_path: str | Path | None = None,
    *,
    path: str | Path | None = None,
    kind: str | None = None,
    item: Any = None,
    request: str | None = None,
    constraints: Mapping[str, Any] | None = None,
    content: Any = None,
    content_available: bool | None = None,
    number_table: dict[str, Any] | None = None,
    workdir: str | Path | None = None,
    materials: Any = None,
    materials_dir: str | Path | None = None,
    route_decision: Any = None,
    expected_pages: int | None = None,
    **_ignored: Any,
) -> list[dict[str, Any]]:
    """**门禁汇总器主入口**（`dispatch.GATE_RUNNER_TABLE` 的第二顺位）。

    返回契约 `CheckResult` 的列表。dispatch 会逐条校验它。

    ⚠️ **R-37**：`expected_pages` **已无意义**（页数基准只取产物自身），
    但本函数**不会静默忽略它** —— 传了就抛 `TypeError`。
    理由：本缺陷的成因正是"参数还在、语义已变、无人察觉"。
    静默吞掉一个**看起来能控制页数**的入参，等于把同一个坑再挖一遍；
    宁可当场报错，也不要让调用方以为自己设定了页数基准。

    `materials` / `materials_dir` 二者其一即可：
    `dispatch` 的真实调用点只传 `materials_dir`（Path），而 `provenance`/`arithmetic`
    需要**材料正文** —— 桥接由 `_resolve_materials()` 完成。

    判定顺序无关（各检查项独立），但**结果集合完整**是硬要求：
    见模块 docstring 第一节。
    """
    if expected_pages is not None:
        raise TypeError(
            "check_artifact() 不再接受 expected_pages（R-37）："
            "渲染回读的页数基准**只取产物自身**（render.count_artifact_pages）。"
            "『请求页数 vs 产物页数』由 count_semantics 负责，不要在此重复。"
        )

    target = artifact_path if artifact_path is not None else path
    target_kind = kind
    if target_kind is None and item is not None:
        target_kind = getattr(item, "artifact_type", None)
    if target_kind is None and target is not None:
        target_kind = {
            ".pptx": "pptx", ".docx": "docx", ".xlsx": "xlsx", ".svg": "chart",
        }.get(Path(target).suffix.lower())
    target_kind = target_kind or "unknown"

    results: list[dict[str, Any]] = []

    # ① 三个"吃页面视图"的门禁（**task-39：不再限定 pptx**）
    #
    # ★R-83：此前这里是 `if target_kind == "pptx": ... else: 「只实现了 pptx 的判定」`
    #   —— 一个**集中式硬编码豁免点**，它使 docx 的这三项**结构性**恒为 `not_checked`，
    #   而在 fail-closed 下 `not_checked` **等于拒交**（不是中性的）。
    #
    # ★R-89：`not_checked` 只应表示【判不了】，不应表示【没去看】。
    #   现在按 kind 选**配对**的视图函数（见 `_VIEW_PROVIDERS`）；
    #   无配对函数时由 `run_page_text_gates` 给出**分得开**的理由
    #   （`.svg` = 概念不适用 / `.xlsx` = 判据未实现 —— R-42）。
    results.extend(
        run_page_text_gates(
            artifact_path=target,
            kind=target_kind,
            content=content,
            materials=materials,
            materials_dir=materials_dir,
            request=request,
        )
    )

    # ①b 请求结构要素（SPEC 007 AC-18）：请求点名「最后加一节合计」时，
    #     末节必须是真合计节，且里面的数不得是编的。
    #     ⚠️ 与 `content_amount` 问**不同的问题**：那一项管「这一节够不够厚」，
    #     本项管「这一节在不在、标题对不对、数有没有出处」。idx 46 就是活标本
    #     （三节全都达标、10/10 可溯源，但合计节根本不存在）。
    results.append(
        _safe_call(
            total_section.CHECK_NAME,
            lambda: total_section.check(
                _structure_units(target, kind=target_kind, content=content),
                kind=target_kind,
                request=request,
                materials=_resolve_materials(materials, materials_dir),
            ),
        )
    )

    # ② 真表格 / 真图形（FR-016）
    results.append(
        _safe_call(
            "real_table",
            # ★R-276（外部审查 B-7）：把 `request` / `constraints` 传下去。
            #   此前不传 ⇒ docx/pptx 在"无真表也无伪装文本"时**一律** not_checked，
            #   无法区分「本就无需表格」与「请求要了却没产出」。
            #   现在：请求要求表格 ⇒ 判 fail（R-276）；未要求 ⇒ 维持 not_checked（fail-closed）。
            lambda: real_table.check(
                artifact_path=target,
                kind=target_kind,
                request=request,
                constraints=constraints,
            ),
        )
    )

    # ③ 指令回声 / 模板残留（FR-020）
    results.append(
        _safe_call(
            "instruction_echo",
            lambda: instruction_echo.check_echo(target, request=request),
        )
    )
    results.append(
        _safe_call("template_residue", lambda: instruction_echo.check_residue(target))
    )
    # ③b 正文提纲标记（SPEC 009，第 14 项）—— **真实调用**，不是只上名单。
    #     材料正文传下去用于 §4.4 法条豁免；门禁自身不删改产物（AC-08）。
    results.append(
        _safe_call(
            "outline_scaffold",
            lambda: _outline_scaffold_result(
                target, target_kind, materials, materials_dir
            ),
        )
    )

    # ④ 渲染回读（FR-015；需 LibreOffice，缺环境时它自己 not_checked）
    #
    # ⚠️ **R-37**：这里**不再传** `constraints["page_count"]`。
    # 它是**请求**要几页，而 `render_readback` 的页数基准必须是**产物**页数 ——
    # 传错量的后果是"误报（抢了 count_semantics 的活）"+"凑巧相等时假 pass"。
    # 页数基准现由 `render.count_artifact_pages()` 从产物自身数。
    results.append(_render_readback_result(target))

    # ⑤ 数字溯源 / 算式求值（FR-014 / FR-018 / FR-019）—— **真实调用**（T038/T039）
    results.extend(
        materials_gates(
            artifact_path=target,
            materials=materials,
            materials_dir=materials_dir,
            route_decision=route_decision,
            content=content,
            # ★R-124：`check_artifact` 是**通用入口**（两个调用者语义不同），
            # 故此处**透传**调用者声明的信号，缺省 `None` = 未知 ⇒ 旧行为。
            content_available=content_available,
            # ★建议 1（plan.md §14.5）：宿主数字表透传（provenance 表核对路径）。
            # 显式形参（R-37），缺省 `None` = 无表 = 旧行为（R-55 向后兼容）。
            number_table=number_table,
        )
    )

    # ⑥ 图表数据点 / 页数语义（FR-012 / FR-011）—— **真实调用**（T040/T041）
    results.extend(
        chart_and_count_gates(
            artifact_path=target,
            kind=target_kind,
            constraints=constraints,
            materials=materials,
            materials_dir=materials_dir,
        )
    )

    # ⑦ 未实现的检查项：**必须**留下 not_checked（模块 docstring 第一节）
    results.extend(_unimplemented_results())

    # ⑦b **报告层**检查项（R-38）：同样必须留下 not_checked。
    # 此前这一层完全缺失 → 报告只有 11 项，FR-021 从未出现。
    results.extend(_report_level_results())

    # ⑧ 完整性自检：每个检查项恰好一次，且契约 12 项一个不少
    _assert_unique_names(results)
    missing = [n for n in ALL_CHECK_NAMES if n not in {r["name"] for r in results}]
    if missing:
        raise AssertionError(
            f"检查项缺失：{missing} —— 报告必须对**每一个**契约检查项给出结论"
            "（pass/fail/not_checked 三者之一），不允许静默缺失"
        )

    return results


#: `GATE_RUNNER_TABLE` 的第一顺位名。与 `check_artifact` 同一实现 ——
#: 两个名字都对外可用；不设"另一个是兼容壳"，避免两处行为漂移。
run_gates = check_artifact


def check_artifacts(
    artifacts: Sequence[Mapping[str, Any]],
    *,
    request: str | None = None,
    materials: Any = None,
    materials_dir: str | Path | None = None,
    constraints: Mapping[str, Any] | None = None,
    **_ignored: Any,
) -> dict[str, Any]:
    """**多产物入口**（T052 / FR-021 的落点）。

    ## ★它比 `check_artifact()` 多做的**唯一**一件事

    在逐产物检查之上**真的运行报告层判定**（`crosscheck.check()`），
    并把结论写进**每一份产物报告的 `checks`** 里 ——
    因为契约 `QualityReport` 的顶层 `additionalProperties: false`，
    **没有**"报告级 checks" 这个字段（`quality-report.schema.json` 实测：
    顶层只允许 version/workdir/started_at/finished_at/model/artifacts/
    deliverable/rejections）。⇒ 报告层结论**只能**通过 `artifacts[].checks` 承载。

    ⚠️ **这不违反 C-3.1**：C-3.1 说的是它**不参与单产物入口的合取式**，
    不是"它不能出现"。单产物入口的合取式由 `is_deliverable()` 负责，
    它**按名字**排除报告层项 —— 所以这里写进去**不会**把单产物判定钉死。

    ## ★`deliverable` 的算法（**复用**既有分层，不重写）

    ```
    deliverable = 至少一份产物 ∧ is_deliverable_for_report(所有产物的 checks 并集)
    ```
    `is_deliverable_for_report()`（`:416`）要求**含报告层项在内**全部 pass ——
    这正是裁定 C-3.1 的"边界 2"：多产物入口**必须**要求报告层项 pass，
    否则就是**真的放宽标准**。
    """
    reports: list[dict[str, Any]] = []
    all_checks: list[dict[str, Any]] = []
    for index, item in enumerate(artifacts, start=1):
        if not isinstance(item, Mapping):
            continue
        checks = check_artifact(
            path=item.get("path") or item.get("absolute_path"),
            kind=item.get("kind") or item.get("artifact_type"),
            request=request,
            constraints=constraints,
            content=item.get("content"),
            materials=materials,
            materials_dir=materials_dir,
            **_ignored,
        )
        # ★报告层项**只算一次**（多份产物共用同一个跨产物结论）：
        # 逐产物入口已给出一条 `not_checked`，此处用**真实结论**替换它。
        checks = [c for c in checks if c.get("name") not in REPORT_LEVEL_CHECK_NAMES]
        reports.append({"index": index, "item": item, "checks": checks})
        all_checks.extend(checks)

    report_level = run_report_level_gates(artifacts)
    all_checks.extend(report_level)

    for entry in reports:
        entry["checks"].extend(report_level)

    deliverable = bool(reports) and is_deliverable_for_report(all_checks)
    return {
        "artifacts": [
            {
                "id": str(
                    entry["item"].get("id")
                    or entry["item"].get("artifact_id")
                    or f"产物{entry['index']}"
                ),
                "checks": entry["checks"],
                # ⚠️ `kind` 必须传：否则「概念不适用」豁免失效（R-52 复发形态），
                #    `.svg` 会被 `real_table` 恒为 not_checked 卡死。
                "deliverable": is_deliverable(
                    entry["checks"],
                    kind=str(
                        entry["item"].get("kind")
                        or entry["item"].get("artifact_type")
                        or ""
                    )
                    or None,
                ),
            }
            for entry in reports
        ],
        "report_level_checks": report_level,
        "deliverable": deliverable,
    }


def _assert_unique_names(results: Sequence[Mapping[str, Any]]) -> None:
    """断言每个检查项名**至多出现一次**。

    ⚠️ 为什么需要这一层：契约 `ArtifactReport.checks` 是**数组**，同一个 `name`
    出现两条在 JSON Schema 层面**完全合法**，`dispatch._normalize_checks()` 也不会报错。
    但报告语义已经坏了 —— 读者看到 `render_readback: pass` 与
    `render_readback: not_checked` 并存，无从判断哪个算数。

    首版就真的这样了：`render_readback` 既被真实调用（pass），又被
    "未实现"兜底又记了一条（not_checked）。**这是"哪一层被删掉会测不出来"的
    一个实例**：删掉本函数，那个重复缺陷不会有任何测试变红，
    因为 schema 与 dispatch 都接受重复名。故此处**显式抛错**，
    并由 `test_each_check_name_appears_exactly_once` 锁死。
    """
    seen: set[str] = set()
    duplicates: list[str] = []
    for result in results:
        name = str(result.get("name"))
        if name in seen:
            duplicates.append(name)
        seen.add(name)
    if duplicates:
        raise AssertionError(
            f"检查项名重复出现：{sorted(set(duplicates))} —— "
            "同一个检查项在报告里出现两条会让读者无从判断哪条算数。"
            "请检查 IMPLEMENTED_CHECK_NAMES 与实际调用的门禁是否一致"
        )


# ---------------------------------------------------------------------------
# 报告组装
# ---------------------------------------------------------------------------


def artifact_report(
    *,
    checklist_item_id: str,
    kind: str,
    path: str,
    checks: Sequence[Mapping[str, Any]],
    absolute_path: str | Path,
) -> dict[str, Any]:
    """构造契约 `ArtifactReport`。

    复用 `dispatch.make_artifact_report()` —— **不另造一套**（它是 dispatch
    在真实调用点上用的构造器，两者一致才不会出现"报告形状有两份真相"）。
    """
    from bonsai_office.orchestration.dispatch import make_artifact_report

    return make_artifact_report(
        checklist_item_id=checklist_item_id,
        kind=kind,
        path=path,
        checks=checks,
        absolute_path=absolute_path,
    )


def run_report_level_gates(
    artifacts: Sequence[Mapping[str, Any]] | None = None,
    **kwargs: Any,
) -> list[dict[str, Any]]:
    """**多产物报告入口**的报告层判定（T052 / FR-021）。

    ## ★为什么它是"入口"而不是"另一个判据"

    裁定 C-3.1 把判定范围**按入口**切开：
    ```
    单产物入口：只要求【逐产物项】全 pass      → is_deliverable()
    多产物入口：报告层项【也】必须 pass         → is_deliverable_for_report()
    ```
    **本函数产出报告层的结论**，判定范围由上面两个函数决定 ——
    **本函数不重写任何合取式**（R-99：判据只能有一处实现）。

    ## ⚠️ 单产物调用时**不得**因此拒交（R-87 / R-83）

    单产物时 `crosscheck.check()` 返回 `not_checked`（正面判定"不适用"），
    而 `not_checked` 在 fail-closed 下 == 拒交。
    **⇒ 单产物入口必须用 `is_deliverable()`**（它排除报告层项），
    否则 `deliverable` 会被一个**结构上不可能满足**的项永久钉死 ——
    实测形态：pptx 2 项 / docx 6 项 / xlsx 10 项 `not_checked` ⇒ 三份**都** `false`。

    ## R-88：`sha256` 必须透传

    detail 里凡出现"这份产物"就必须可指认 ⇒ 调用方传的 `sha256` 一路带进 `crosscheck`。
    """
    del kwargs  # 兼容 `GATE_RUNNER_TABLE` 的调用约定
    return _report_level_results(artifacts)


def collect_rejections(
    artifacts: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """由产物报告汇总拒因（契约 `QualityReport.rejections`）。

    每个非 `pass` 的检查项产出一条，含**拒因（reason）与定位（location）**：
    契约要求 `rejections` 便于人工快速定位，故 `hits` 一律并入 `location`。
    """
    rejections: list[dict[str, Any]] = []
    for artifact in artifacts:
        for check in artifact.get("checks", []):
            status = check.get("status")
            if status == "pass":
                continue
            entry: dict[str, Any] = {
                "artifact_path": str(artifact.get("path", "")),
                "check": str(check.get("name", "")),
                "reason": str(check.get("detail") or f"{check.get('name')} 判定为 {status}"),
            }
            hits = check.get("hits")
            if hits:
                entry["location"] = "；".join(str(hit) for hit in hits)
            rejections.append(entry)
    return rejections


def assemble_report(
    *,
    workdir: str | Path,
    started_at: str,
    finished_at: str,
    artifacts: Sequence[Mapping[str, Any]],
    rejections: Sequence[Mapping[str, Any]] | None = None,
    model: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """组装契约 `QualityReport`。

    **复用 `cli.make_quality_report()`**（CLI 已验收的那条路径，写
    `output/quality-report.json` 用的就是它），再补上 `model` 字段。
    本函数只做"补字段 + 传参"，**不重新实现 deliverable 判据** ——
    两份实现迟早漂移（旧项目五处词表漂移就是前车之鉴）。
    """
    from bonsai_office.cli import make_quality_report

    collected = list(rejections) if rejections is not None else collect_rejections(artifacts)
    report = make_quality_report(
        workdir=Path(workdir),
        started_at=started_at,
        finished_at=finished_at,
        artifacts=artifacts,
        rejections=collected,
    )
    if model is not None:
        report["model"] = dict(model)
    return report
