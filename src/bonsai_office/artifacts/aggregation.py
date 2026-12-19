"""宿主侧**确定性推导** `total_row_spec.aggregation`（C-3.4 落地 / task-55）。

## 为什么需要这个模块（问题的完整因果链）

开发者裁定 **C-3.4**：比率类列（亩产/单价/人均）的合计口径 = **比值的合计**
（`Σ分子列 / Σ分母列`），且该口径**必须显式声明**。链条上每一环都已就绪，**但判据永远不触发**：

```
① 契约：aggregation 字段已加，enum = ['sum','arithmetic','weighted','na']      ✅
   ★但 required = ['total_column_index','addends'] ⇒ aggregation【可选】
② 门禁 gates/arithmetic.py：加权判据（Σ分子/Σ分母）已实现，Lead 双向验证过      ✅
③ ★真实模型输出里 aggregation 出现【0】次：
     total_row_spec:{"total_column_index":2,"addends":[0,1]}   ← 没有 aggregation
④ ⇒ 真实产物上门禁只能落 not_checked（"看见了错的 1.43，却因无口径声明而判不了"）
```

**⇒ 裁定：`aggregation` 由【宿主】填，不问模型**（与既有裁定 `r20_arch`
「B：宿主组装骨架，模型只填文本」一致）。
**口径是【结构性属性】，不是文本内容** —— 它由表格自身的数字关系决定，
故可以由宿主从结构**确定性推导**，不需要（也不应该）问模型。

## ★★三条不可协商的规则

### 规则 1：**绝对不得循环论证**（本模块最容易犯、也最隐蔽的错误）

**推导时只准用【数据行】，绝对不准用【合计行】。**

```
若把合计行也算进推导 ⇒ 就变成"因为合计值长得像加权平均，所以口径是加权平均"，
然后门禁再拿这个口径去验那个合计值 ⇒ ★判据空转，永远 pass。
```

**⇒ 本模块的做法**：先用**门禁的** `_find_total_row()` 定位合计行，
再把它**从推导样本里剔除**，只在剩下的数据行上判关系。
**⇒ 合计行的值【从不参与】推导** —— 它只被门禁用来判对错。

**负对照（`tests/test_aggregation_derivation.py`）**：构造"合计行写错（1.43）但数据行比率成立"的表
⇒ 推导**仍须**得 `weighted` ⇒ 门禁**必须**判 `fail`。若推导变成"未声明"或门禁 `pass`，就是循环了。

### 规则 2：**不得用表头关键词表**（硬约束 O4）

**不准**靠"率/比/亩产/单价/人均"这类词判断 —— 那是**加特例名单**。
理由（三条，见 `reports/r91-host-total-row-design.md` §4）：
1. 「不可求和」不是结构可判定的性质，是**语义**性质（同一个「亩产」两种语义）；
2. 关键词是**开集**，永远列不全，且漏了会**静默按错误的默认行为处理**（fail-open）；
3. 关键词表把「判不了」**伪装成「判过了」**（这是最严重的）。

**⇒ 本模块只用【表格自身的数字结构】**：逐行验证 `value[合计列] ≈ value[j] / value[k]`。
**⇒ 表头只用于【生成人能读懂的理由文本】，不参与任何判断。**

### 规则 3：**复用门禁的识别方式，绝不另写一套**（R-79）

两套规则会**分叉**，而**分叉不会变红，只会让判据悄悄失效**。
⇒ 本模块**直接 import 门禁的实现**：
```
_find_total_row             ← 合计行的识别（"前 2 格含 合计/总计/小计"）
_close_at_written_precision ← 按写出的位数比对（不是 1e-9 相对容差）
parse_number                ← 数字解析（与门禁同一个解析器）
```
**⇒ 三者都只有【一份实现】**，结构上不可能分叉。
**⚠️ 代价（必须写明）**：这些是门禁的**私有**符号（下划线开头）。
若门禁侧改名/改签名，本模块**在 import 时立刻 ImportError**（响亮失败，不是静默失效）——
**这正是我们想要的失败模式**。
**⚠️ 建议（超出本任务写范围）**：门禁侧宜提供公开别名（如 `find_total_row`），
让这条依赖不必依赖私有名。**本任务不动 `gates/`。**

## 推导规则（照抄任务书 §1）

```
对合计列 c（total_column_index），只用【数据行】：
  ① 若存在【唯一一对】列 (j,k) 使每个数据行满足  value[c] ≈ value[j] / value[k]
     ⇒ aggregation = "weighted"，numerator=j，denominator=k
  ② 否则若每个数据行满足  value[c] ≈ Σ_{i∈addends} value[i]
     ⇒ aggregation = "sum"
  ③ 否则 ⇒ 【保持未声明】（不猜）⇒ 门禁落 not_checked（这是诚实的，不是失败）
```

## ★与门禁判据的对齐（为什么"每个数据行"必须取【严格】读法）

门禁 `_check_weighted_total` 的 Σ **只对能取到数值的行**求和（取不到的行 `skipped`）。
**⇒ 本模块要求【全部】数据行都能取到数值且满足关系** —— 这保证了
**我声明 `weighted` 的那些表上，门禁的 `skipped` 必为 0**
⇒ 门禁的 Σ 恰好就是我逐行验过的那些行 ⇒ **两边样本一致**。
（若我放宽到"多数行满足"，门禁会在一个**不同的**样本上求和，两边的期望值就对不上了。）
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Sequence

# ★★复用门禁的实现（规则 3）—— 见模块 docstring「规则 3」的代价说明。
#    ⚠️ 这三个都是门禁的**私有**符号，是**有意**这么做的：
#       R-79 要求"不得在宿主侧再写一套不同规则的识别"，而**直接 import 是唯一的强保证**。
#       门禁侧改名 ⇒ 本模块 import 即 ImportError（响亮），不会静默分叉。
from bonsai_office.gates.arithmetic import (
    _close_at_written_precision,
    _find_total_row,
    parse_number,
)

#: 推导所需的最少数据行数。
#:
#: ## ★为什么必须有这个下限（我加的，任务书没写 —— 理由见下）
#:
#: 规则①的措辞是"**每个**数据行满足 `value[c] ≈ value[j]/value[k]`"。
#: **只有 1 个数据行时，"每个"退化为"这一个"** —— 而任意一个数 `c` 都**总能**找到
#: 某个 `k` 使 `c ≈ j/k`（只要表里有别的数值列）。
#: ```
#: 反例：rows=[["东片区","412","1.55"]]，合计列 c=2
#:   ⇒ j=1,k=? 需 1.55 ≈ 412/k ⇒ k ≈ 265.8
#:   若表里恰有一列是 265.8（或能被舍入到 1.55 的值）⇒ 误判 weighted
#: ```
#: **⇒ 误判 `weighted` 的后果是双向的、且都很严重**：
#: ```
#: ① 门禁会用 Σ分子/Σ分母 当期望值 ⇒ 若该列其实是求和列，**正确产物被判 fail**（误杀，R-55）
#: ② 门禁会【跳过横向判据】（比率列不该相加）⇒ 真正的求和错误**不再被发现**（fail-open）
#: ```
#: ⇒ **1 行证据不足以承担这个后果。** 取 2 行：`c₁=j₁/k₁ ∧ c₂=j₂/k₂` 同时偶然成立
#: 的概率已经低得多，而真实办公表（本案实测 3+ 行）不受影响。
MIN_DATA_ROWS = 2

#: 推导结果里 `aggregation` 的来源标记。
SOURCE_WEIGHTED = "derived_weighted"
SOURCE_SUM = "derived_sum"
SOURCE_UNDECLARED = "undeclared"


@dataclass(frozen=True)
class AggregationDerivation:
    """一次推导的完整结果（**含理由与样本量** —— R-41：结论必须能追溯）。"""

    #: `"weighted"` / `"sum"` / `None`（未声明）。
    aggregation: str | None
    numerator_column_index: int | None
    denominator_column_index: int | None
    #: 人能读懂的理由（**成功也要写** —— R-41/R-62：成功不留痕会让"判过且对"看不出来）。
    reason: str
    #: 本次推导实际用了几个数据行（**样本量是结论强度的一部分**，R-94）。
    data_row_count: int
    #: 门禁识别出的合计行下标（`None` = 本表没有合计行）。
    total_row_index: int | None
    #: ①步里**全部**匹配的 (j,k) 对（用于暴露歧义 —— 不只看第一个）。
    candidate_pairs: tuple[tuple[int, int], ...] = ()
    #: 来源标记（`derived_weighted` / `derived_sum` / `undeclared`）。
    source: str = SOURCE_UNDECLARED

    @property
    def is_declared(self) -> bool:
        return self.aggregation is not None


def derive_aggregation(
    *,
    header: Sequence[str],
    rows: Sequence[Sequence[str]],
    total_column_index: int,
    addends: Sequence[int],
) -> AggregationDerivation:
    """从**表格的数字结构**推导合计口径。

    ## 参数
    - `header`：表头。**⚠️ 只用于生成理由文本，绝不参与判断**（规则 2）。
    - `rows`：全部行（**含**合计行 —— 本函数自己把它剔除，调用方不必预处理）。
    - `total_column_index`：合计列（来自 `total_row_spec`）。
    - `addends`：契约声明的加数列（用于规则②）。

    ## 返回
    永不抛异常、永不返回"猜的"值：推不出就是 `aggregation=None` + 理由。
    """
    width = len(header)
    total_row_index = _find_total_row(rows)

    def _undeclared(reason: str, *, pairs: tuple[tuple[int, int], ...] = ()) -> AggregationDerivation:
        return AggregationDerivation(
            aggregation=None,
            numerator_column_index=None,
            denominator_column_index=None,
            reason=reason,
            data_row_count=0 if total_row_index is None else len(rows) - 1,
            total_row_index=total_row_index,
            candidate_pairs=pairs,
        )

    # ---- 前提断言（R-41 升级：先断言前提成立，不要静默地什么都不做）----
    if not rows:
        return _undeclared("本表没有任何行 ⇒ 无数据可推导")
    if total_row_index is None:
        # ★★**本表没有合计行 ⇒ 不推导。**
        #
        # ## 为什么（这不是偷懒，是防止一处真实的【过度收紧】）
        #
        # 门禁 `_check_tables()` 在 `total_row_index is None` 时**直接 `continue`**
        # —— 纵向口径判据**根本不会运行**。而若此时仍声明 `aggregation = "weighted"`：
        # ```
        # ① 门禁把该表计入 undecided（"已声明 weighted，但本表没有「合计」行
        #    ⇒ 纵向口径判据无从比对"）
        # ② ★而 `undecided` 非空 ⇒ 最终 status = not_checked（不是 pass）
        # ③ ⇒ 一张【本来 pass】的表被降级成 not_checked ⇒ 整体 deliverable 可能翻成 False
        # ```
        # **⇒ 在"判据根本不会运行"的表上声明口径，只会制造噪声并收紧交付判据**（R-55）。
        # **⇒ 不推导。** 判据不适用时，诚实的动作是"什么都不声明"，而不是"声明一个用不上的口径"。
        return _undeclared(
            "本表没有「合计」行（门禁的纵向口径判据在本表不适用）"
            " ⇒ **不推导**，避免声明一个用不上的口径把 pass 降级成 not_checked"
        )
    if total_column_index < 0 or total_column_index >= width:
        return _undeclared(
            f"合计列下标 {total_column_index} 超出本表宽度 {width}（0..{width - 1}）"
            " ⇒ 声明与结构不符，不推导"
        )

    data_indices = [index for index in range(len(rows)) if index != total_row_index]
    data_count = len(data_indices)
    if data_count < MIN_DATA_ROWS:
        return _undeclared(
            f"数据行只有 {data_count} 行（< {MIN_DATA_ROWS}）⇒ **证据不足**，不推导"
            "（1 行的『每个数据行都满足』只是单次巧合，误判 weighted 会误杀正确产物）"
        )

    def _cell(row_index: int, column: int) -> str | None:
        row = rows[row_index]
        if column < 0 or column >= len(row):
            return None
        return row[column]

    # ------------------------------------------------------------------
    # 规则①：weighted —— 找【唯一一对】(j,k) 使每个数据行满足 c ≈ j/k
    # ------------------------------------------------------------------
    # ⚠️ 搜索空间**不含合计列自身**（`c` 不能当自己的分子/分母）。
    # ⚠️ **不使用 `addends`** —— 比率列不该相加，`addends` 对它无意义
    #    （契约明写：显式 weighted 时横向判据不再适用）。
    candidate_pairs: list[tuple[int, int]] = []
    for numerator in range(width):
        if numerator == total_column_index:
            continue
        for denominator in range(width):
            if denominator == total_column_index or denominator == numerator:
                continue
            if _ratio_holds_for_all(
                rows=rows,
                data_indices=data_indices,
                total_column=total_column_index,
                numerator=numerator,
                denominator=denominator,
                cell=_cell,
            ):
                candidate_pairs.append((numerator, denominator))

    pairs = tuple(candidate_pairs)
    if len(pairs) == 1:
        numerator, denominator = pairs[0]
        return AggregationDerivation(
            aggregation="weighted",
            numerator_column_index=numerator,
            denominator_column_index=denominator,
            reason=(
                f"结构推导：全部 {data_count} 个数据行都满足 "
                f"「{_name(header, total_column_index)}」≈ "
                f"「{_name(header, numerator)}」/「{_name(header, denominator)}」"
                f" ⇒ 口径 = `weighted`（Σ分子/Σ分母，非算术平均、非对已舍入比率的加权平均）"
            ),
            data_row_count=data_count,
            total_row_index=total_row_index,
            candidate_pairs=pairs,
            source=SOURCE_WEIGHTED,
        )

    # ---- 歧义：多对同时成立 ⇒ 不猜（R-55：猜错会误杀）----
    if len(pairs) > 1:
        shown = "、".join(
            f"「{_name(header, j)}」/「{_name(header, k)}」" for j, k in pairs[:3]
        )
        return _undeclared(
            f"结构推导**歧义**：有 {len(pairs)} 对列同时满足比率关系（{shown}"
            f"{'…' if len(pairs) > 3 else ''}）⇒ **不猜**"
            "（选错分子/分母会让门禁算出错的期望值，把合格产物判 fail —— R-55）",
            pairs=pairs,
        )

    # ------------------------------------------------------------------
    # 规则②：sum —— 每个数据行满足 c ≈ Σ_{i∈addends} value[i]
    # ------------------------------------------------------------------
    addend_list = [int(item) for item in addends]
    if not addend_list:
        return _undeclared(
            "结构推导：既无比率关系成立，`addends` 又为空 ⇒ 无从推导求和口径"
        )
    bad_addend = [c for c in addend_list if c < 0 or c >= width]
    if bad_addend:
        return _undeclared(
            f"结构推导：`addends` 含超出本表宽度 {width} 的下标 {bad_addend} ⇒ 不推导"
        )

    sum_ok = True
    for index in data_indices:
        expected = Decimal(0)
        for column in addend_list:
            value = parse_number(_cell(index, column))
            if value is None:
                sum_ok = False
                break
            expected += Decimal(str(value))
        if not sum_ok:
            break
        if not _close_at_written_precision(_cell(index, total_column_index), expected):
            sum_ok = False
            break

    if sum_ok:
        names = "、".join(f"「{_name(header, c)}」" for c in addend_list)
        return AggregationDerivation(
            aggregation="sum",
            numerator_column_index=None,
            denominator_column_index=None,
            reason=(
                f"结构推导：全部 {data_count} 个数据行都满足 "
                f"「{_name(header, total_column_index)}」≈ {names} 之和 ⇒ 口径 = `sum`"
            ),
            data_row_count=data_count,
            total_row_index=total_row_index,
            source=SOURCE_SUM,
        )

    # ------------------------------------------------------------------
    # 规则③：推不出 ⇒ 保持未声明（**不猜**）
    # ------------------------------------------------------------------
    return _undeclared(
        f"结构推导：{data_count} 个数据行既不满足任何比率关系"
        f"（c ≈ j/k），也不满足 `addends` 求和关系"
        " ⇒ **保持未声明**（门禁将落 `not_checked` + 「口径未声明」——"
        "这是诚实的，不是失败；**不得默认成 `sum`**）"
    )


def _ratio_holds_for_all(
    *,
    rows: Sequence[Sequence[str]],
    data_indices: Sequence[int],
    total_column: int,
    numerator: int,
    denominator: int,
    cell: object,
) -> bool:
    """★规则①的逐行判据：**全部**数据行都满足 `value[c] ≈ value[j] / value[k]`。

    ## ★两个"必须"（否则会与门禁的样本错位）

    1. **必须用门禁的 `_close_at_written_precision`** —— 它按**写出的位数**比对。
       写出来的比率几乎总是舍入过的（`640/412 = 1.5534 → 写成 1.55`），
       用 1e-9 相对容差会判"不相等" ⇒ **推导永远得不出 weighted**（判据仍然不触发）。
    2. **必须要求【每一行】都能取到数值** —— 门禁的 Σ 会跳过取不到值的行；
       若我这里跳过、门禁也跳过，**跳过的行可能不是同一批**（门禁按 num/den 取不到才跳，
       我若按别的条件跳）⇒ 两边样本不一致。
       **严格取"全部行"，保证门禁 `skipped == 0`、两边样本逐行相同。**

    ⚠️ 分母为 0 的行 ⇒ 比值无定义 ⇒ 本对**不成立**（门禁也会以"分母之和为 0"落 insufficient，
    两边都不判 ⇒ 一致）。
    """
    assert callable(cell)  # 形态自检：传进来的必须是取格函数
    for index in data_indices:
        raw_numerator = cell(index, numerator)
        raw_denominator = cell(index, denominator)
        value_numerator = parse_number(raw_numerator)
        value_denominator = parse_number(raw_denominator)
        if value_numerator is None or value_denominator is None:
            return False
        if value_denominator == 0:
            return False
        try:
            expected = Decimal(str(value_numerator)) / Decimal(str(value_denominator))
        except (InvalidOperation, ZeroDivisionError):
            return False
        if not _close_at_written_precision(cell(index, total_column), expected):
            return False
    return True


def _name(header: Sequence[str], column: int) -> str:
    """列名（**仅用于理由文本** —— 见规则 2：表头不参与判断）。"""
    if 0 <= column < len(header):
        return str(header[column])
    return f"第{column + 1}列"
