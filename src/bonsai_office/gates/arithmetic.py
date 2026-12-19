r"""确定性算式求值（T039 / FR-019）。

识别产物里**明文写出的算式**（如 `120 + 340 + 500 = 960`），用确定性代码重算，
并与产物声明的结果比对。不符即 `fail`。

## 两条核心设计约束

### 1. 操作数必须各自可溯源（防「用编造的数洗白」）

这是本模块存在的第一理由。若只看「算式算得对」，那么一个**操作数本身是编造**的
算式可以通过 —— 例如材料里只有 `20`，产物写 `20 + 30 = 50`，算术正确，
但 `30` 是凭空来的。旧项目的做法（`office/provenance.py`）与我们的做法一致：
**算式通过的前提是每个操作数各自可溯源**，而不是算式自洽。

因此 `check()` 会对每个操作数调用 T038（`provenance`）的溯源判定。
依赖方向：`provenance` → `arithmetic`（模块级，取算式解析器）；
`arithmetic.check()` → `provenance`（**函数级**，破循环导入，见 `check()` 内注释）。

### 2. 禁止「猜」派生值（旧项目实测教训）

旧项目第一版设计是「这个数能不能由资料里两个数加减乘除得到」。**这个设计是错的**：
资料里约 100 个数字，两两组合上万种结果，几乎任何编造值都能碰巧命中。
实测反例：真编造 `5.6` 被声称是 `11.5 − 6.9`，而 `11.5−6.9 = 4.6` ——
「猜」的做法会把它当合法派生值放行。

所以：**算式必须由产物自明**（必须写出可求值的明确算式），本模块只验算明文算式，
绝不反推「可能由哪两个数算出」。

## 安全

**不使用 `eval()` / `exec()`**。自己实现 tokenizer + 递归下降求值器，
只支持 `+ - × ÷` 四则与括号外的线性表达式，绝不执行任意代码。

## 容差

`REL_TOLERANCE = 1e-9`（相对误差）。依据：办公产物里的数字显示精度通常 ≤2 位小数，
而 `1e-9` 远小于任何有意义的四舍五入差异，仅用于吸收**除法产生的无限小数**
（如 `1/3`）在 `Decimal` 下的表示差异。它**不是**用来放过「算错了」的：
`11.5−6.9=5.6` 的相对误差约 0.22，远超容差，仍会被拒。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Sequence

from bonsai_office.gates.placeholder import make_check_result

# ⚠️ **模块级** import（不是函数级）：`total_row` 只依赖标准库，
# **不反向依赖 `gates/`**，故无循环风险（与 `provenance` 的关系不同 —— 那是双向的）。
# 我第一版把它写在 `_check_tables()` 里，于是**同模块的 `_find_copied_total()` 看不见它**
# ⇒ `NameError: name 'parse_number' is not defined`。
# ⚠️ **这个缺陷是被"fail-closed"兜住的**（`_safe_call` 转成 `not_checked`），
# 不是被测试抓到的 —— 提醒：fail-closed 会让**代码错误**看起来像**能力边界**。
from bonsai_office.model.total_row import (
    judge_total_row_vertical,
    parse_number,
)

#: 契约 `CheckResult.name` 枚举值。
CHECK_NAME = "arithmetic"

#: 相对容差。见模块 docstring「容差」一节。
REL_TOLERANCE = Decimal("1e-9")

#: 绝对容差下限。防止两数都接近 0 时相对误差失效（0.0000001 vs 0 的比值无意义）。
ABS_TOLERANCE = Decimal("1e-12")

#: 算式 token 化。数字允许千分位；运算符含全角/数学符号变体。
_TOKEN_RE = re.compile(
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"|(?P<op>[+\-−–×*÷/])"
    r"|(?P<eq>=|＝)"
)

_NUM = "num"
_OP = "op"
_EQ = "eq"

#: 归一化运算符到内部表示。
_OP_NORMALIZE = {
    "+": "+",
    "-": "-",
    "−": "-",  # U+2212 minus
    "–": "-",  # en dash
    "*": "*",
    "×": "*",
    "÷": "/",
    "/": "/",
}


@dataclass(frozen=True)
class Token:
    kind: str
    text: str
    start: int
    end: int
    value: Decimal | None = None


@dataclass(frozen=True)
class Equation:
    """产物里明文写出的一条算式（或一份操作数声明）。

    - `kind == "comparison"`：一侧是算式、另一侧是声明的结果 → 可比对。
    - `kind == "declaration"`：只写出算式、没写结果（如 `合计 = 120 + 340 + 500`）
      → **没有可比的声明结果**，但操作数仍需各自可溯源。
    """

    raw: str
    kind: str
    operands: tuple[Decimal, ...] = ()
    declared_result: Decimal | None = None
    computed: Decimal | None = None
    error: str | None = None

    @property
    def verified(self) -> bool | None:
        """比对结论。`None` = 无可比结果（declaration）或算式有错。"""
        if self.error is not None or self.declared_result is None or self.computed is None:
            return None
        return _close(self.computed, self.declared_result)


def _close(left: Decimal, right: Decimal) -> bool:
    """在容差内相等。"""
    diff = abs(left - right)
    if diff <= ABS_TOLERANCE:
        return True
    scale = max(abs(left), abs(right))
    if scale == 0:
        return diff <= ABS_TOLERANCE
    return (diff / scale) <= REL_TOLERANCE


def tokenize(text: str) -> list[Token]:
    """把文本切成 数字 / 运算符 / 等号 三类 token（其它字符直接跳过）。"""
    tokens: list[Token] = []
    for match in _TOKEN_RE.finditer(text):
        if match.group("num") is not None:
            raw = match.group("num")
            tokens.append(
                Token(_NUM, raw, match.start(), match.end(), Decimal(raw.replace(",", "")))
            )
        elif match.group("op") is not None:
            tokens.append(Token(_OP, _OP_NORMALIZE[match.group("op")], match.start(), match.end()))
        else:
            tokens.append(Token(_EQ, match.group("eq"), match.start(), match.end()))
    return tokens


def _blank_between(text: str, left_end: int, right_start: int) -> bool:
    """两个 token 之间只隔空白（或百分号）→ 视为同一个算式的一部分。

    非空白字符（如 `亩`、`合计` 里的汉字）会**打断**算式，避免把无关文本粘进来。

    `%`/`％` 视为**透明**：`11.5% - 6.9% = 5.6%` 是合法算式，若把 `%` 当打断字符，
    旧项目那个「11.5−6.9=5.6」的真编造案例就会**整条算式都解析不出来** → 漏报。
    """
    separator = text[left_end:right_start]
    return separator.strip(" \t\r\n%％\u3000") == ""


def _collect_run(
    text: str, tokens: Sequence[Token], index: int, step: int
) -> list[Token]:
    """从 `index` 出发按 `step` 方向收集连续 token（只允许空白间隔）。

    **遇到 `=` 立即停止** —— 等号是算式边界。否则链式写法
    `合计 = 120 + 340 + 500 = 960` 里，第一个 `=` 的右侧 run 会把
    第二个 `=` 一并吞进来，导致整条算式解析失败。
    """
    run: list[Token] = []
    current = index
    while 0 <= current < len(tokens):
        token = tokens[current]
        if token.kind == _EQ and run:
            break
        if run:
            # 与上一个已收集的 token 之间必须只有空白
            if step < 0:
                prev, nxt = token, run[-1]
            else:
                prev, nxt = run[-1], token
            if not _blank_between(text, prev.end, nxt.start):
                break
        run.append(token)
        current += step
    if step < 0:
        run.reverse()
    return run


def _run_is_expression(run: Sequence[Token]) -> bool:
    """`num (op num)*` 交替形态，且以数字开头/结尾。"""
    if not run:
        return False
    if run[0].kind != _NUM or run[-1].kind != _NUM:
        return False
    expected = _NUM
    for token in run:
        if token.kind != expected:
            return False
        expected = _OP if expected == _NUM else _NUM
    return True


def evaluate(tokens: Sequence[Token]) -> tuple[Decimal | None, str | None]:
    """递归下降求值。返回 `(值, 错误原因)`；出错时值为 `None`。

    只支持 `num (op num)*`（四则 + 左结合，`* /` 优先于 `+ -`）。
    **不使用 `eval()`**。
    """
    if not tokens:
        return None, "空算式"
    if not _run_is_expression(tokens):
        return None, "算式格式非法（应为 数字 (运算符 数字)*）"

    numbers: list[Decimal] = []
    operators: list[str] = []
    for index, token in enumerate(tokens):
        if index % 2 == 0:
            if token.value is None:
                return None, f"操作数无法解析: {token.text!r}"
            numbers.append(token.value)
        else:
            operators.append(token.text)

    # 第一遍：乘除（左结合）
    folded_numbers: list[Decimal] = [numbers[0]]
    folded_operators: list[str] = []
    for operator, operand in zip(operators, numbers[1:]):
        if operator in ("*", "/"):
            left = folded_numbers.pop()
            if operator == "/":
                if operand == 0:
                    return None, "除零（除数为 0）"
                folded_numbers.append(left / operand)
            else:
                folded_numbers.append(left * operand)
        else:
            folded_operators.append(operator)
            folded_numbers.append(operand)

    # 第二遍：加减（左结合）
    try:
        total = folded_numbers[0]
        for operator, operand in zip(folded_operators, folded_numbers[1:]):
            total = total + operand if operator == "+" else total - operand
    except (InvalidOperation, ArithmeticError) as exc:  # pragma: no cover - 防御
        return None, f"求值失败: {exc}"
    return total, None


def _describe(run: Sequence[Token]) -> str:
    return " ".join(token.text for token in run)


def parse_equations(text: str) -> list[Equation]:
    """从文本里抽出所有明文算式。

    对每个 `=` 分别取左右两侧的 token 串（`=` 是硬边界，故链式写法
    `合计 = 120 + 340 + 500 = 960` 会产生两条记录，各自独立可判定）：

    - 两侧都是算式 → `comparison`（右值作为声明结果）
    - 一侧是算式、另一侧是**单个数字** → `comparison`（算式 vs 声明结果）
    - 一侧是算式、另一侧**没有数字**（如 `合计 =`）→ `declaration`
      （无声明结果可比，但操作数仍需各自可溯源）
    - 两侧都不是算式 → 跳过（避免把 `1-8月` 这类范围当算式）
    """
    if not text:
        return []
    tokens = tokenize(text)
    equations: list[Equation] = []

    for index, token in enumerate(tokens):
        if token.kind != _EQ:
            continue

        left = _collect_run(text, tokens, index - 1, -1)
        right = _collect_run(text, tokens, index + 1, +1)
        left_ok = _run_is_expression(left)
        right_ok = _run_is_expression(right)
        if not left_ok and not right_ok:
            continue

        left_value, left_error = evaluate(left) if left_ok else (None, None)
        right_value, right_error = evaluate(right) if right_ok else (None, None)
        error = left_error or right_error

        left_is_expr = left_ok and len(left) > 1
        right_is_expr = right_ok and len(right) > 1

        raw_start = left[0].start if left_ok else token.start
        raw_end = right[-1].end if right_ok else token.end

        if left_is_expr and right_is_expr:
            operands = tuple(t.value for t in left if t.kind == _NUM) + tuple(
                t.value for t in right[:-1] if t.kind == _NUM
            )
            equations.append(
                Equation(
                    raw=text[raw_start:raw_end],
                    kind="comparison",
                    operands=operands,
                    declared_result=right_value,
                    computed=left_value,
                    error=error,
                )
            )
            continue

        expr_tokens = left if left_is_expr else (right if right_is_expr else None)
        if expr_tokens is None:
            continue
        other_tokens = right if left_is_expr else left
        expr_value = left_value if left_is_expr else right_value

        operands = tuple(t.value for t in expr_tokens if t.kind == _NUM)

        if len(other_tokens) == 1 and other_tokens[0].kind == _NUM:
            equations.append(
                Equation(
                    raw=text[raw_start:raw_end],
                    kind="comparison",
                    operands=operands,
                    declared_result=other_tokens[0].value,
                    computed=expr_value,
                    error=error,
                )
            )
        else:
            # 没有可比的声明结果（如 `合计 = 120 + 340 + 500`）
            equations.append(
                Equation(
                    raw=text[raw_start:raw_end],
                    kind="declaration",
                    operands=operands,
                    error=error,
                )
            )

    return equations


def parse_declarations(text: str) -> list[Equation]:
    """只写出操作数、没写结果的声明（如 `合计 = 120 + 340 + 500`）。

    这类形态没有可比的声明结果，但**操作数仍需各自可溯源** —— 否则产物可以
    写一个「算式」把编造的数伪装成有来源。

    链式写法 `合计 = 120 + 340 + 500 = 960` 会同时产生一条 declaration 和一条
    覆盖同样操作数的 comparison；后者已足够判定，故此处**去掉被覆盖的 declaration**，
    避免同一条算式产生重复 hits。
    """
    equations = parse_equations(text)
    comparison_operands = {
        frozenset(equation.operands)
        for equation in equations
        if equation.kind == "comparison"
    }
    return [
        equation
        for equation in equations
        if equation.kind == "declaration"
        and frozenset(equation.operands) not in comparison_operands
    ]


# ---------------------------------------------------------------------------
# ★R-121：自然语言声明形态的合计（task-65）
# ---------------------------------------------------------------------------
#
# ## 为什么要有这一族（R-121：把"没发现 X"当成了"X 不存在"）
#
# `parse_equations()` 的 docstring 明说 **`=` 是硬边界** —— 它只认**数学等式形态**。
# 但模型实际写的是**自然语言声明形态**。★实测（同一组数字，只换写法）：
#
#     386.4 + 158.3 = 544.7                      -> 1 条 ✅
#     合计为544.7万元（来源A386.4万+来源B158.3万）  -> 0 条 ❌
#
# ⇒ 全轮 55 个 pptx 只解析出 3 条算式，而实际存在**明明写明了加数却算错**的合计
#   （`eval-tot-tot-c-04`：5 条写明加数的合计，**5 条全错**）。
#   **gate 说"未发现明文算式" ⇒ 判 pass ⇒ 错了 5 处的产物全门禁通过。**
#
# ## ⚠️ 判据必须**窄**（放宽判据 = 可能放过真的编造 / 误拒合法产物）
#
# 识别形态**只有一种**：`合计|总计|小计|总和|共计 [为是＝=:：]? X 单位（…加数链…）`
# —— **必须有「合计」类关键词 + 声明值 + 括号内加数链**，三者缺一不可。

#: 「合计」类关键词（与 `_TOTAL_KEYWORDS` 同族，但这里用于**文本**而非表头）。
_CLAIM_TOTAL_KW = r"(?:合计|总计|小计|总和|共计)"
#: 数字（含千分位与小数的简单形态）。
_CLAIM_NUM = r"\d[\d,]*(?:\.\d+)?"
#: 数字与运算符之间的**填充**（单位 / 标签 / 空格，如 `万`、`来源B`、`华南`）。
#: ⚠️ 刻意**不含**运算符、两种括号与句读 —— 那些是链的**边界**。
_CLAIM_GAP = r"[^\d()（）+\-－＝=，。；;、]{0,8}"

#: ★声明形态：`合计：2360 家（华东 860+华南 640+华北 520+西南 380）`
#:
#: ⚠️ **分隔符集合必须含全角冒号 `：`** —— 这是 Lead 已踩过的坑：
#:   模型真实写法是 `目标门店数合计：2360 家（…）`，漏了 `：` ⇒ **0 命中**。
#: ⚠️ **括号必须两种都认**（`（）` 与 `()`）—— 同上，写法不统一。
_CLAIM_RE = re.compile(
    _CLAIM_TOTAL_KW
    + r"\s*(?:为|是|＝|=|[:：])?\s*(" + _CLAIM_NUM + r")\s*"
    + r"[万亿万元吨亩%个件人户家台份公里]*"
    + r"\s*[(（]\s*([^()（）]*)\s*[)）]"
)

#: ★加数链的一节：`+华南 640`（±填充）。
#:
#: ⚠️ **运算符只认 `+`/`＋`，刻意【不】认 `-`** —— `1-8月` / `2020-2024` 是
#:   **区间**的常见写法，把 `-` 当加数链的运算符会把区间读成减法（plan 已登记该陷阱）。
#:   **代价（已知边界）**：`合计为100万元（120-20）` 这类**减法声明**识别不到 ⇒
#:   不进入判定（偏保守方向：漏判而非误判）。
_CLAIM_SEG_RE = re.compile(r"(" + _CLAIM_GAP + r")\s*([+＋])\s*(" + _CLAIM_GAP + r")\s*(" + _CLAIM_NUM + r")")

#: `_CLAIM_NUM` 的独立匹配（用于取链首操作数）。
_CLAIM_HEAD_RE = re.compile(_CLAIM_NUM)

#: ★Part 2 的**窄信号**：两个数字之间由 `+` 相连（如 `860+华南 640`）。
#:
#: ⚠️ **刻意不把 `-` 当信号**（同上的区间陷阱）。
_SUSPECT_PLUS_RE = re.compile(
    r"\d[^()（）+\-－＝=，。；;、]{0,10}[+＋][^()（）+\-－＝=，。；;、]{0,10}\d"
)

#: ★R-121 纪律①：凡输出"未发现 X"的判据，**必须同时给出它的识别形态**。
RECOGNITION_FORMS = (
    "① `a op b = c`（数学等式形态）；"
    "② `合计|总计|小计 [为是＝=:：]? X 单位（…a + b [+ c …]…）`（自然语言声明形态）"
)


def _parse_addend_chain(inner: str) -> tuple[Decimal, ...] | None:
    """从括号内区域解析出一个**连续**的加数链，返回操作数；解析不出返回 `None`。

    ## ★必须**连续**（原型在这里有一个会静默丢加数的 bug）

    ⚠️ **实测**：原型用「反复 `search` + 丢弃中间段」的写法，
    在 `华东 860+华南 640+华北 520+西南 380` 上**丢掉了 `520`**：
    第二次 `search` 从 `+华北` 起找不到数字，便**跳到** `520+西南 380`，
    而此时 `operands` 已非空 ⇒ 按原型的写法只 append 了 `b`（380），`a`（520）被丢弃。

    后果**双向**都危险：
    - `computed` 会**算错**（1880 而非 2400）⇒ hits 里的"重算 = …"是**假证据**；
    - 一份**算对的**产物可能因这一步被误判（R-55 误杀）。

    ⇒ 本实现要求**每一节都从上一次的结束位置紧接继续**（`_CLAIM_SEG_RE.match(inner, pos)`），
      中间不允许跳过任何字符 —— 这样"丢加数"在结构上不可能发生。
    """
    head = _CLAIM_HEAD_RE.search(inner)
    if head is None:
        return None

    values = [Decimal(head.group(0).replace(",", ""))]
    pos = head.end()
    while True:
        segment = _CLAIM_SEG_RE.match(inner, pos)
        if segment is None:
            break
        values.append(Decimal(segment.group(4).replace(",", "")))
        pos = segment.end()

    # 单个数不是"加数链"（`合计为5个（含税+运费）` 这类必须落到 0 条）
    if len(values) < 2:
        return None
    return tuple(values)


def parse_claim_equations(text: str) -> list[Equation]:
    """识别**自然语言声明形态**的合计，产出 `comparison` 算式（R-121 / task-65）。

    识别形态：`_CLAIM_RE`（**合计类关键词 + 声明值 + 括号内加数链**）。
    产出 `Equation(kind="comparison", declared_result=声明值, computed=加数链之和, operands=…)`
    ⇒ `Equation.verified` **自动生效**，`check()` 的防线 1（算错）/ 防线 2（操作数溯源）
    **无需任何改动**即可对这类声明生效。

    ⚠️ 这是刻意的：新增识别形态**不得**新开一条判定通路 ——
    否则两条通路的判据会漂移（本仓库反复惩罚过这个形态）。
    """
    if not text:
        return []
    equations: list[Equation] = []
    for match in _CLAIM_RE.finditer(text):
        declared_raw, inner = match.group(1), match.group(2)
        operands = _parse_addend_chain(inner)
        if operands is None:
            continue
        computed = sum(operands, Decimal(0))
        equations.append(
            Equation(
                raw=match.group(0),
                kind="comparison",
                operands=operands,
                declared_result=Decimal(declared_raw.replace(",", "")),
                computed=computed,
            )
        )
    return equations


# ---------------------------------------------------------------------------
# 表格「合计」判据（task-28）
# ---------------------------------------------------------------------------

#: 「合计」类关键词。用于在**表头**里找合计**列**、在**行首**找合计**行**。
_TOTAL_KEYWORDS = ("合计", "总计", "小计")


def _find_total_column(header: Sequence[str]) -> int | None:
    """找「合计**列**」的下标（表头里含合计类关键词的那一列）。

    ⚠️ 横向判据的**入口**：`区域|销量|金额|合计` 这类表，每行末尾是**行内小计**。
    这是 **Lead 的 task-28 验收标准 1 原文形态**：
    `华南 | 386.4 | 158.3 | 合计=274.9`（应为 544.7）。
    """
    for column, cell in enumerate(header):
        if any(keyword in str(cell) for keyword in _TOTAL_KEYWORDS):
            return column
    return None


def _check_horizontal_totals(
    *, header: Sequence[str], rows: Sequence[Sequence[str]], total_column: int
) -> tuple[list[str], str]:
    """★横向判据：**合计列**每行的值是否等于该行其余数值之和（抓 Lead 的 F2）。

    返回 `(hits, verdict)`，`verdict` ∈ `{"fail", "ok", "insufficient"}`。
    **⚠️ `insufficient` 绝不能当成 `ok`** —— 它是"没法查"（R-54 同族）。

    ## 为什么横向**可以**做而纵向不行（关键区别）

    纵向（列合计）的"应为什么"在产物里**没有** —— 一个错的列合计，
    究竟是"抄错了"还是"该列不可加"，产物自己说不清（见 `_find_copied_total`）。

    横向**不同**：`合计` 列写在**同一行**里，而「该行其余数值列之和」是
    **同一行内的确定性事实**。判据不需要任何外部来源：
    `行内合计列 vs 该行其余数值列之和` 是**同一条数据行内部的等式**。

    ⚠️ 但仍**不能**对每行无条件判 fail —— 否则会误杀「该行有不可加列」
    （如利润率、亩产）。故仍用**表内自证**。

    ## 判据（表内自证，不依赖 `total_row_spec`）

    1. 取"合计列有值、且其余列**至少 2 个**数值"的行作为**候选行**
    2. 若**多数**候选行满足 `合计 == 其余数值列之和` ⇒ 本表「合计」语义
       已被证实是**行内求和**（自证）
    3. 则对**违反**该等式的行判 `fail`，理由精确到行/写的值/应为值

    ⚠️ 为什么是"**多数**行自证"而非"任意一行"：单行相符可能是巧合。
    ⚠️ 候选行 <2 ⇒ **`insufficient`**（不是我第一版的静默 `pass`）。
    """
    if not (0 <= total_column < len(header)):
        return [], "insufficient"

    candidates: list[tuple[int, float, float]] = []  # (行号, 写的值, 其余列之和)
    for row_index, row in enumerate(rows):
        if total_column >= len(row):
            continue
        reported = parse_number(row[total_column])
        if reported is None:
            continue
        numbers = [
            parse_number(cell)
            for column, cell in enumerate(row)
            if column != total_column
        ]
        numbers = [value for value in numbers if value is not None]
        # 至少 2 个数值列才构成"求和"的证据；只有 1 个则恒真（自证力弱）
        if len(numbers) < 2:
            continue
        candidates.append((row_index, reported, float(sum(numbers))))

    if len(candidates) < 2:
        # 候选行不足 ⇒ 无法自证 ⇒ **既不判 fail，也不许当 pass**。
        return [], "insufficient"

    agreeing = [item for item in candidates if _close(item[1], item[2])]
    # ★自证门槛：**多数**候选行相符才认定"本表合计=行内求和"。
    if len(agreeing) * 2 <= len(candidates):
        # 多数行都不符 ⇒ "合计列"很可能不是行内求和（如总计/加权），不判 fail。
        return [], "insufficient"

    name = header[total_column]
    hits: list[str] = []
    for row_index, reported, expected in candidates:
        if not _close(reported, expected):
            hits.append(
                f"第{row_index + 1}行「{name}」列：行内合计写 {reported:g}，"
                f"而该行其余数值列之和为 {expected:g} —— **行内合计算错**"
                f"（本表 {len(agreeing)}/{len(candidates)} 行的合计已自证是行内求和）"
            )
    return hits, ("fail" if hits else "ok")


def _spec_total_column_index(
    spec: Mapping[str, Any] | None,
    *,
    column_count: int | None = None,
) -> tuple[int | None, str]:
    """从 spec 取并校验 `total_column_index`。返回 `(下标, 拒绝理由)`。

    ★★为什么抽成独立函数（C-3.4 / task-45）：
    `weighted` 口径的**合计列**来自 `total_column_index`，**与 `addends` 无关**。
    而 `_spec_addends_verdict()` 在 `addends` 非法时会**整体**返回 `None` ——
    若 `weighted` 复用它，就会**因为一个与它无关的字段而丢掉可用的口径判据**。
    ⇒ 两个维度各自校验自己的字段（R-42 家族：不相干的失败不得互相传染）。

    ⚠️ 越界检查必须在这里做：越界的 `total_column_index` 会让下游
    「排除合计列」那一步**排除错对象**，静默改变结论。
    """
    if not isinstance(spec, Mapping):
        return None, ""
    try:
        total_column = int(spec.get("total_column_index"))
    except (TypeError, ValueError):
        return None, "`total_row_spec.total_column_index` 不是整数"
    if total_column < 0:
        return None, (
            f"`total_row_spec.total_column_index` = {total_column} 为负（列下标 0 起）"
        )
    if column_count is not None and total_column >= column_count:
        return None, (
            f"`total_row_spec.total_column_index` = {total_column} "
            f"超出本表宽度 {column_count}（列下标 0..{column_count - 1}）"
            f" ⇒ **声明与产物结构不符**，非产物缺陷"
        )
    return total_column, ""


def _spec_addends_verdict(
    spec: Mapping[str, Any] | None,
    *,
    column_count: int | None = None,
) -> tuple[tuple[int, list[int]] | None, str]:
    """从 `total_row_spec` 里取出 `(合计列下标, 加数列下标)`；不可用 → `None`。

    ## 为什么先做一次校验（不直接信 spec）

    spec 是**宿主写的**（契约明写「由宿主从独立来源推导后写入，不是让模型填的」），
    但**宿主也可能写错**。越界的下标必须在这里挡掉，否则：
    - `total_column_index` 越界 → 取到 `None`，静默变成"该表没合计"；
    - `addends` 越界 → 求和时拿到 `None`，**把错值算成合法值**（更危险）。

    ⇒ 越界一律返回 `None`（= "没有可用声明"），退回表头猜测路径。
    """
    if not isinstance(spec, Mapping):
        # `None`（没声明）与"声明了但形态不对"必须区分：
        # 前者是**正常的老产物**（契约里该字段可选），后者是**声明本身有问题**。
        if spec is None:
            return None, ""
        return None, f"`total_row_spec` 不是对象（收到 {type(spec).__name__}）"
    total_column, total_reason = _spec_total_column_index(spec, column_count=column_count)
    if total_reason:
        return None, total_reason
    assert total_column is not None  # 无理由 ⇒ 必有下标
    raw_addends = spec.get("addends")
    if not isinstance(raw_addends, (list, tuple)) or not raw_addends:
        return None, "`total_row_spec.addends` 不是非空序列（契约 minItems=1）"
    addends: list[int] = []
    for item in raw_addends:
        try:
            column = int(item)
        except (TypeError, ValueError):
            return None, "`total_row_spec.addends` 含非整数项（列下标 0 起）"
        if column < 0:
            return None, f"`total_row_spec.addends` 含负下标 {column}（列下标 0 起）"
        addends.append(column)
    if total_column in addends:
        # 契约明写 addends「不含合计列自身」；出现即声明自相矛盾
        return None, (
            f"`total_row_spec.addends` 含合计列自身（第{total_column + 1}列）——"
            "契约明写「不含合计列自身」，声明自相矛盾"
        )
    if column_count is not None:
        out_of_range = [c for c in addends if c >= column_count]
        if out_of_range:
            return None, (
                f"`total_row_spec.addends` 含超出本表宽度 {column_count} 的下标 "
                f"{out_of_range}（列下标 0..{column_count - 1}）"
                f" ⇒ **声明与产物结构不符**，非产物缺陷"
            )
    return (total_column, addends), ""


def _check_horizontal_totals_with_spec(
    *,
    header: Sequence[str],
    rows: Sequence[Sequence[str]],
    total_column: int,
    addends: Sequence[int],
) -> tuple[list[str], str, int, str]:
    """★⑧b 横向判据（**声明驱动**）：`row[合计列] == sum(row[a] for a in addends)`。

    返回 `(hits, verdict, 自证行数, 理由)`，
    `verdict` ∈ `{"fail", "ok", "insufficient", "spec_suspect", "declaration_unusable"}`。

    ⚠️ **第四项"理由"不可省**（R-54）：`insufficient` 有**多种成因** ——
    "行数不够"与"声明的加数列取不到值"排查方向完全不同，必须让读者能区分。

    ## ★为什么这条比 `_check_horizontal_totals` 强（实测的能力增益）

    老判据的等式是「合计 == **该行其余所有数值列**之和」——
    它把 `addends` 猜成"除了合计列之外的全部列"。

    **实测反例**（表里有**不可加列**）：
    ```
    header = [片区, 面积, 产量, 亩产, 合计]
    rows   = [东片区, 100, 600, 6.0,  700]     ← 合计 = 面积+产量，不含亩产
             [西片区, 200, 800, 4.0, 1000]
             [南片区, 150, 450, 3.0,  600]
    ```
    - **老判据**：每行"其余数值列之和"都含 `亩产` ⇒ 全部不符 ⇒ **只能 `insufficient`**
      —— 于是**把第 2 行合计改成 1234 它也抓不到**（实测）。
    - **本判据**：`addends=[1,2]` 明确"由哪几列相加" ⇒ **`fail` 并精确报出应为何值**。

    ⇒ **`addends` 把"猜哪些列相加"变成"声明哪些列相加"** ——
    这消掉了老判据的一处**结构性猜测**（R-33 家族：猜的东西会静默失效）。

    ## ⚠️ 自证门槛：spec 本身也可能是错的

    `total_row_spec` 由**模型声明**、宿主只做**确定性校正**（剔除整列取不到数值的
    `addends`，见 `artifacts/content.py::_correct_total_row_spec_addends`）——
    **两边都可能写错**。若声明与数据**系统性不符**
    （一行都不成立），两种可能**无法从产物区分**：
      (a) 产物每行合计都写错；(b) 宿主的 `addends` 声明错了。
    ⇒ 沿用 task-28 的自证纪律：**多数候选行相符**才认定声明可信，
      **一行都不符** ⇒ `spec_suspect`（→ `not_checked` + **区分理由**，R-54）。
    **⇒ 这样"spec 写错"不会被误判成产物 `fail`（R-55）。**
    """
    if not (0 <= total_column < len(header)):
        return [], "insufficient", 0, ""
    for column in addends:
        if column >= len(header):
            return [], "insufficient", 0, ""

    candidates: list[tuple[int, float, float]] = []
    #: ★R-54：**必须记下"为什么取不到候选行"** —— 状态对、理由错也是缺陷。
    # 实测真实 e2e：模型自己填了 `total_row_spec`，但填成
    # `{total_column_index: 2, addends: [0, 1]}`，而**第 0 列是「片区」（文本）**
    # ⇒ 每行的加数都取不到数值 ⇒ 0 个候选行。
    # 若此时只报"自证行不足"，读者会去找"是不是行数太少"，
    # 而真正的原因是**声明的加数列含非数值列** —— 两个完全不同的排查方向。
    no_reported_rows = 0        # 合计列在本行取不到数值的行数
    addend_blocked = 0          # 合计列有值，但**加数列**取不到数值的行数
    blocked_columns: list[int] = []

    for row_index, row in enumerate(rows):
        if total_column >= len(row):
            no_reported_rows += 1
            continue
        reported = parse_number(row[total_column])
        if reported is None:
            no_reported_rows += 1
            continue
        terms: list[float] = []
        usable = True
        for column in addends:
            if column >= len(row):
                usable = False
                blocked_columns.append(column)
                break
            value = parse_number(row[column])
            if value is None:
                # 加数列在本行取不到数值（空单元格，或**该列本身是文本列**）
                usable = False
                blocked_columns.append(column)
                break
            terms.append(value)
        if not usable or not terms:
            addend_blocked += 1
            continue
        candidates.append((row_index, reported, float(sum(terms))))

    if len(candidates) < 2:
        # 候选行不足 ⇒ 声明无法自证 ⇒ 不判 fail，也不许当 pass。
        # ★但必须让读者能**区分**是"行数少"还是"声明取不到值"（R-54）。
        if addend_blocked and not candidates:
            blocked = sorted(set(blocked_columns))
            names = [
                header[c] if c < len(header) else f"第{c + 1}列" for c in blocked
            ]
            return [], "declaration_unusable", 0, (
                f"`total_row_spec.addends` 声明的加数列 {names} 在**全部 "
                f"{addend_blocked} 行都取不到数值**（如该列是文本列，或单元格为空）"
                f" ⇒ **声明与产物内容不符**（非产物缺陷）："
                f"按此声明**无法构成任何一行等式**，本判据对这张表**不适用**"
            )
        if addend_blocked and candidates:
            blocked = sorted(set(blocked_columns))
            names = [
                header[c] if c < len(header) else f"第{c + 1}列" for c in blocked
            ]
            return [], "insufficient", len(candidates), (
                f"仅 {len(candidates)} 行可按声明构成等式（需 ≥2 行自证）；"
                f"另有 {addend_blocked} 行因加数列 {names} 取不到数值而被排除"
            )
        return [], "insufficient", 0, (
            f"仅 {len(candidates)} 行可作证据（需 ≥2 行自证）——"
            f"合计列在本表 {no_reported_rows} 行取不到数值"
        )

    agreeing = [item for item in candidates if _close(item[1], item[2])]
    if not agreeing:
        # ★一行都不符 ⇒ 更可能是**声明本身错了**，不是产物每行都错
        return [], "spec_suspect", 0, ""
    if len(agreeing) * 2 <= len(candidates):
        # 少数行相符 ⇒ 不足以确认语义（可能是巧合），不判 fail
        return [], "insufficient", len(agreeing), (
            f"仅 {len(agreeing)}/{len(candidates)} 行符合声明（需**多数**行相符才认定声明成立）"
        )

    name = (
        header[total_column] if total_column < len(header) else f"第{total_column + 1}列"
    )
    addend_names = [
        header[column] if column < len(header) else f"第{column + 1}列"
        for column in addends
    ]
    hits: list[str] = []
    for row_index, reported, expected in candidates:
        if not _close(reported, expected):
            hits.append(
                f"第{row_index + 1}行「{name}」列：行内合计写 {reported:g}，"
                f"而 `total_row_spec.addends` 声明的 {addend_names} 之和为 {expected:g}"
                f" —— **行内合计算错**"
                f"（本表 {len(agreeing)}/{len(candidates)} 行已自证该声明成立）"
            )
    return hits, ("fail" if hits else "ok"), len(agreeing), ""


# ---------------------------------------------------------------------------
# ★★C-3.4 / task-45：`aggregation` 口径（纵向/比率维度）
# ---------------------------------------------------------------------------
#
# ## 为什么这是一条**新维度**，而不是给横向判据加个开关
#
# 横向判据（`addends`）问的是「**这一行**的合计 = 这几列相加吗」；
# 口径判据问的是「**这一列**的合计该用什么算法」。
# 两者**判据不同、失败语义不同**，故 Lead 裁定**按维度拆分**：
#
# ```
# 横向维度（addends）：缺省 aggregation 时【仍然判】
#   —— addends 是【模型自己声明的语义】（"合计 = 这几列相加"），
#      模型声明了却不相加 ⇒ 错。**该判定与口径无关** ⇒ 不因缺省而失效。
#      ★这是有意【不削弱】既有防线。
# 纵向/比率维度（weighted 等）：必须有【显式的 aggregation 声明】才判
#   —— 缺省 ⇒ not_checked + "口径未声明"（新维度 fail-closed，不猜）
# ★当 aggregation 显式 = "weighted" 时，横向判据【不再适用】（比率列本就不该相加）
#   ⇒ 横向检查必须【跳过并说明】，不得用 sum 的期望值去判比率列（那是误杀，R-55）
# ```
#
# ## ★★`weighted` 的精确算法（R-93 —— 实现错了会「以正确的姿态给出错误的期望值」）
#
# ```
# weighted：total[total_column_index] == Σ(row[numerator_column_index])
#                                      / Σ(row[denominator_column_index])
# ⇒ ★两个下标都【横向求和】后相除（"比值的合计"），**精确、不受比率列舍入影响**
# ```
# **★不是**"对已舍入的比率做加权平均"（`Σ(比率×权重)/Σ权重`）—— 两者在数学上等价，
# **但在经过舍入的数据上不相等**，而办公文档里的数值几乎总是舍入过的。
# 实测（R-93：面积 412/398/350、亩产 1.55/1.44/1.32、产量 640/575/462）：
# ```
#   ① 算术平均 (1.55+1.44+1.32)/3        = 1.4367   ← 模型写的 1.43（错口径）
#   ② 比值的合计 Σ产量/Σ面积 = 1677/1160  = 1.4457   ← ★C-3.4 认定的正确值
#   ③ Σ(亩产×面积)/Σ面积                  = 1.4429   ← ★第三个数，两个都不是
# ```
# 根因可精确指认：`Σ(亩产×面积) = 1673.7 ≠ Σ产量 = 1677`（亩产列被舍入到 2 位）。

#: 契约 `$defs.TotalRowSpec.properties.aggregation.enum` 的完整取值。
#:
#: ⚠️ 必须与磁盘契约逐字一致（`test_aggregation_enum_matches_contract` 直接从契约读出来比对）。
AGGREGATION_VALUES: tuple[str, ...] = ("sum", "arithmetic", "weighted", "na")

#: `aggregation` **未声明**时追加到理由里的说明。
#:
#: ★契约明文（C-3.4）：缺省时的行为**按维度拆分**，**不是**"缺省 = sum"：
#: 横向（`addends`）仍判（它是模型自己声明的语义，与口径无关），
#: 纵向/比率维度不判 ⇒ `not_checked` + 本说明。
#:
#: ⚠️ **不得默认成 `sum`** —— 对比率列按 sum 判会算出错的期望值（**误杀**，R-55）。
_UNDECLARED_NOTE = (
    "（契约 C-3.4：缺省时的行为**按维度拆分** —— 横向 `addends` 判据仍照常执行，"
    "纵向/比率维度不判。⚠️ **不得默认成 `sum`**：对比率列按 sum 判会算出错的期望值，"
    "把合格产物判 fail）"
)


def _aggregation_declaration(
    spec: Mapping[str, Any] | None,
    *,
    column_count: int | None = None,
) -> tuple[str | None, int | None, int | None, str]:
    """解析并校验口径声明。返回 `(aggregation, 分子列, 分母列, 拒绝理由)`。

    - `aggregation is None` ⇒ **未声明**（合法，老产物就是这样）⇒ 理由为空串
    - 理由非空 ⇒ 声明**不可用**（取值非法 / 下标越界 / `weighted` 缺下标…）
      ⇒ 上层落 `not_checked` 并**报出理由**（R-54：不得只说"没法查"）

    ## ⚠️ 为什么 `weighted` 缺下标必须【拒绝】而不是"猜"

    `weighted` 需要两个下标才能算出期望值。若缺一个：
    - 猜成"其余列"⇒ 期望值**几乎必然错** ⇒ 把合格产物判 `fail`（**误杀**，R-55）
    - 退回 `sum` ⇒ 对比率列按求和判 ⇒ 同样误杀
    ⇒ **唯一正确的处置是 `not_checked` + 「口径声明不完整」**（fail-closed，不猜）。
    """
    if not isinstance(spec, Mapping):
        return None, None, None, ""
    raw = spec.get("aggregation")
    if raw is None:
        # ★未声明：合法。**不得**在这里补一个默认值（"缺省 = sum"已被契约明文取代）
        return None, None, None, ""
    if not isinstance(raw, str) or raw not in AGGREGATION_VALUES:
        return (
            None, None, None,
            f"`total_row_spec.aggregation` 取值非法（收到 {raw!r}）——"
            f"契约 enum 为 {list(AGGREGATION_VALUES)}"
            f" ⇒ **声明与契约不符**（非产物缺陷）",
        )
    aggregation = raw

    def _index(key: str) -> tuple[int | None, str]:
        value = spec.get(key)
        if value is None:
            return None, ""
        try:
            column = int(value)
        except (TypeError, ValueError):
            return None, f"`total_row_spec.{key}` 不是整数（收到 {value!r}）"
        if column < 0:
            return None, f"`total_row_spec.{key}` = {column} 为负（列下标 0 起）"
        if column_count is not None and column >= column_count:
            return None, (
                f"`total_row_spec.{key}` = {column} 超出本表宽度 {column_count}"
                f"（列下标 0..{column_count - 1}） ⇒ **声明与产物结构不符**，非产物缺陷"
            )
        return column, ""

    numerator, numerator_reason = _index("numerator_column_index")
    denominator, denominator_reason = _index("denominator_column_index")
    if numerator_reason:
        return None, None, None, numerator_reason
    if denominator_reason:
        return None, None, None, denominator_reason

    if aggregation == "weighted":
        missing = []
        if numerator is None:
            missing.append("numerator_column_index")
        if denominator is None:
            missing.append("denominator_column_index")
        if missing:
            return None, None, None, (
                f"`total_row_spec.aggregation = \"weighted\"` 但缺少 "
                f"{missing} ⇒ **口径声明不完整**：无法算出期望值。"
                f"⚠️ 本判据**不猜**（猜错会把合格产物判 fail —— R-55 误杀），"
                f"按宪法 6.5 fail-closed 记 `not_checked`"
            )
    return aggregation, numerator, denominator, ""


def _decimals_of(raw: object) -> int:
    """`raw` 里**写出来的**小数位数（无小数点 ⇒ 0）。

    ⚠️ 只认小数点后的数字，不认千分位逗号。
    """
    match = re.search(r"\.(\d+)", str(raw or ""))
    return len(match.group(1)) if match else 0


def _close_at_written_precision(raw_written: object, expected: Decimal) -> bool:
    """按**写出的位数**比对（不是 `_close` 的 1e-9 相对容差）。

    ## ★为什么必须这样比（否则会把合格产物判 fail）

    写出来的合计通常是**舍入过**的：
    ```
    Σ产量/Σ面积 = 1677/1160 = 1.4456896...  →  文档里写 "1.4457"
    差值 = 0.0000104 —— 而 `_close` 的相对容差是 1e-9 ⇒ ★判不相等 ⇒ 误杀
    ```
    ⇒ 正确做法：**把期望值舍入到"写出来的那个位数"再比**。
    这既接受合法的舍入，又**不会**把 1.4429（错口径）当成 1.4457。

    ⚠️ 写出的位数**为 0**（如写成 "1"）时退化为整数比对 —— 那也是对的：
    写成整数的合计就该等于四舍五入到整数的值。
    """
    written = parse_number(raw_written)
    if written is None:
        return False
    digits = _decimals_of(raw_written)
    quantum = Decimal(1).scaleb(-digits)
    try:
        rounded = expected.quantize(quantum)
    except InvalidOperation:  # 位数过大等极端情形 ⇒ 退回直接比
        return _close(Decimal(str(written)), expected)
    return Decimal(str(written)) == rounded


def _check_weighted_total(
    *,
    header: Sequence[str],
    rows: Sequence[Sequence[str]],
    total_row_index: int,
    total_column: int,
    numerator: int,
    denominator: int,
) -> tuple[list[str], str, str]:
    """★纵向/比率判据：`total[合计列] == Σ(分子列) / Σ(分母列)`（两个下标都**横向求和**）。

    返回 `(hits, verdict, reason)`，`verdict ∈ {"fail", "ok", "insufficient"}`。

    ⚠️ 求和**只取数据行**（排除合计行自身）—— 否则合计行的值会把自己算进加数。
    """
    total_row = rows[total_row_index]
    data_indices = [i for i in range(len(rows)) if i != total_row_index]

    numerator_values: list[Decimal] = []
    denominator_values: list[Decimal] = []
    skipped = 0
    for index in data_indices:
        row = rows[index]
        raw_num = row[numerator] if numerator < len(row) else None
        raw_den = row[denominator] if denominator < len(row) else None
        num = parse_number(raw_num)
        den = parse_number(raw_den)
        if num is None or den is None:
            skipped += 1
            continue
        numerator_values.append(Decimal(str(num)))
        denominator_values.append(Decimal(str(den)))

    def _name(column: int) -> str:
        return header[column] if column < len(header) else f"第{column + 1}列"

    if not numerator_values:
        return [], "insufficient", (
            f"`aggregation = \"weighted\"` 声明的分子列「{_name(numerator)}」/ "
            f"分母列「{_name(denominator)}」在**全部 {len(data_indices)} 个数据行"
            f"都取不到数值** ⇒ **声明与产物内容不符**（非产物缺陷）"
        )

    total_numerator = sum(numerator_values)
    total_denominator = sum(denominator_values)
    if total_denominator == 0:
        return [], "insufficient", (
            f"`aggregation = \"weighted\"` 的分母列「{_name(denominator)}」"
            f"数据行之和为 0 ⇒ 比值无定义（0 不能作分母）"
        )

    expected = total_numerator / total_denominator
    raw_written = total_row[total_column] if total_column < len(total_row) else None
    written = parse_number(raw_written)

    scanned_note = f"按 {len(numerator_values)} 个数据行求和"
    if skipped:
        scanned_note += f"（另有 {skipped} 行因缺值被排除）"

    if written is None:
        return [], "insufficient", (
            f"`aggregation = \"weighted\"`：合计格 {raw_written!r} 里取不到数值 "
            f"（期望值 Σ「{_name(numerator)}」/Σ「{_name(denominator)}」"
            f" = {total_numerator:g}/{total_denominator:g} = {expected}）"
        )

    if _close_at_written_precision(raw_written, expected):
        return [], "ok", scanned_note

    # ★失败理由必须**同时给出**两个数，并点名口径（R-54/R-77：读者要能判断"谁错"）
    return (
        [
            f"第{total_row_index + 1}行「{_name(total_column)}」列："
            f"合计写 {raw_written}，而按 `aggregation = \"weighted\"` 口径"
            f"（Σ「{_name(numerator)}」/ Σ「{_name(denominator)}」）应为 "
            f"{total_numerator:g}/{total_denominator:g} = {expected}"
            f"（舍入到写出的 {_decimals_of(raw_written)} 位为 "
            f"{expected.quantize(Decimal(1).scaleb(-_decimals_of(raw_written)))}）"
            f" —— **比率类列的合计口径错**"
            f"（{scanned_note}；⚠️ 这**不是**算术平均，也**不是**对已舍入比率的加权平均 —— R-93）"
        ],
        "fail",
        scanned_note,
    )


def _find_total_row(rows: Sequence[Sequence[str]]) -> int | None:
    """找「合计**行**」的下标（该行有单元格含合计类关键词）。

    ⚠️ 只在**行首附近**找（前 2 格）—— 实测真实产物里合计行是
    `['合计', '2430', '2430']`；若在整行任意位置找，一张普通数据行里
    出现「合计」二字（如备注列）会被误认成合计行。
    """
    for index, row in enumerate(rows):
        for cell in list(row)[:2]:
            if any(keyword in str(cell) for keyword in _TOTAL_KEYWORDS):
                return index
    return None


def _find_copied_total(
    *,
    header: Sequence[str],
    rows: Sequence[Sequence[str]],
    total_row_index: int,
    sums: dict[int, float],
) -> tuple[int, int, float, float] | None:
    """★抓「合计填了**别列**的值」（F2）—— **确定性**，不需要独立来源。

    返回 `(列A, 列B, 产物写的值, A列数据行之和)`；无证据 → `None`。

    ## 判据（三条同时成立）

    设合计行为 `T`，数据行之和为 `S[c]`：
    1. `T[a] != S[a]` —— a 列的合计**不满足求和**（可能是错的，也可能不可加）
    2. `T[a] == T[b]` —— a 列的合计格**恰好等于** b 列的合计格
    3. `T[b] == S[b]` 且 b 列有 ≥2 个数据行 —— b 列**已证明是求和语义**
       （即这张表的「合计」就是「各数据行之和」，不是别的含义）

    ⇒ 在**同一张表**里，b 列的合计已被证实是「求和」；而 a 列的合计**不等于**
    自己的和，**却等于** b 列那个已被证实正确的和 ⇒ **a 列的合计是从 b 列抄来的**。

    ## 为什么它不是"猜 addends"（与横向判据的区别）

    横向判据 `judge_total_row` 需要**外部声明** `addends`（哪几列相加才有意义），
    那必须来自 `total_row_spec`。本判据**不需要**任何外部声明 —— 它用
    **表内自证**：先用 b 列证明「本表的合计=求和」，再用 `T[a] == T[b] != S[a]`
    证明 a 列那一格来自 b 列。**两条都是同一张表里的等式，不是阈值猜测。**

    ## ⚠️ 已知边界（如实记录，勿当成已解决）

    - 它抓的是「**抄**」这一形态（`T[a] == T[b]`）。若合计填的是**表外**的值
      （如 F2 原文 `274.9` 抄自**别的表**），本判据**抓不到** —— 那需要
      `total_row_spec`（`addends`）或独立来源。
    - 若 b 列**只有 1 个数据行**，`T[b] == S[b]` 恒真（合计=唯一那行），
      自证力弱 ⇒ 要求 b 列 **≥2 个数据行**（见下）。

    ## ★合法聚合值豁免（**必须保留**，理由已用对抗构造证实）

    `T[a] == T[b]` **本身不足以**证明"抄" —— 它可以**巧合地**成立。
    对抗构造（我实测到的真例，**不是设想**）：
    ```
    header = ["区域","峰值","总量"]
    rows   = [["东","100","100"], ["西","200","100"], ["合计","200","200"]]
    ```
    「峰值」列的合计写 `200` —— 那是 `max(100,200)`，**对"峰值"列完全合法**
    （峰值列的合计本就该是**最大值**，不是求和），而它**恰好**等于「总量」列的合计。
    旧版判据在此**误报 fail**（我自己构造出来打自己的脸）。

    ⇒ **豁免**：若 `T[a]` 恰等于该列数据行的 **max 或 min**（合法聚合语义），
    **不下"抄"的结论**（降级为 `not_checked`，**绝不** `pass`）。
    **这不会放过实测的真 F2**：`单产`列数据 `412/398`，合计 `2430` ——
    `max=412`、`min=398`，`2430` **两者都不是** ⇒ 仍判 `fail`。

    ## ⚠️ 豁免留下的**残余空洞**（如实记录，勿当成已解决）

    若一个**真被抄错**的值**恰好等于**该列 own max/min，本判据会放它走
    （降级 `not_checked`，**不会**误报 `pass`）。
    我用对抗构造**没能**找到"既真被抄、又恰好等于 max/min"的形态，
    **但有限样本不构成证明**（R-51/R-52 精神）⇒ 记为已知空洞，**不是**已解决。
    """
    if not (0 <= total_row_index < len(rows)):
        return None
    total_row = rows[total_row_index]
    data_row_indices = [i for i in range(len(rows)) if i != total_row_index]
    if len(data_row_indices) < 2:
        return None

    def _cell(row: Sequence[str], column: int) -> float | None:
        if not (0 <= column < len(row)):
            return None
        return parse_number(row[column])

    # 候选 b 列：合计自洽（T[b] == S[b]）且数据行 ≥2 个有效数值
    proven: list[tuple[int, float]] = []
    for column, column_sum in sums.items():
        reported = _cell(total_row, column)
        if reported is None or not _close(reported, column_sum):
            continue
        valid = sum(1 for i in data_row_indices if _cell(rows[i], column) is not None)
        if valid >= 2:
            proven.append((column, reported))
    if not proven:
        return None

    # 候选 a 列：合计不自洽，且恰好等于某个已自证列的合计
    for column in sorted(sums):
        reported = _cell(total_row, column)
        if reported is None or _close(reported, sums[column]):
            continue

        # ★合法聚合值豁免（对抗构造证实必需，见 docstring）：
        # 若 a 列的合计恰等于该列 own max/min，则它可能是**合法的聚合语义**
        # （峰值列的合计=max、最低值列的合计=min），**不得**下"抄"的结论。
        own = [
            value
            for value in (_cell(rows[i], column) for i in data_row_indices)
            if value is not None
        ]
        if own and any(_close(reported, value) for value in (max(own), min(own))):
            continue

        for other, other_total in proven:
            if other != column and _close(reported, other_total):
                return (column, other, reported, sums[column])
    return None


def _check_tables(
    tables: Any, independent_totals: Any, content_available: bool | None = None
) -> dict[str, Any]:
    """对**结构完好**的表格跑「合计」判据。返回内部结果（不直接是 `CheckResult`）。

    返回 `{"status", "detail", "hits", "note", "scanned"}`：
    - `status` ∈ `{"none", "ok", "fail", "not_checked"}`
    - `note`：追加到 `check()` 最终 detail 的**扫描量留痕**（R-54）
    - `scanned`：真正读到结构的表格数（供 R-41 断言"字段真的被读到了"）

    ⚠️ **`status == "none"` 表示"没有表格可判"** —— 这是**合法**的
    （契约里表格可选；实测评测集 74 行中含 'table' 的 **0 行**，
    **用散文写合计完全合法**）。故 `none` **不得**导致 `fail`，也不该
    盖掉文本算式判据的结论。

    ## ★`content_available`（R-124 修复，缺口 A）

    **"宿主拿不到输入" != "没有该输入"** —— 二者原先被 `report.py` 的
    `tables or None` 抹平成**同一个 `None`**（R-124）。

    本参数把这个区分**显式**带下来：

    | `content_available` | `tables` 为空时的含义 | 本判据的处置 |
    |---|---|---|
    | `None`（缺省） | **未知**（旧调用方 / 测试） | 维持旧行为 ⇒ `none`（**向后兼容**）|
    | `False` | 宿主**拿不到**内容对象 | **`not_checked`** + 留痕（宪法 6.5 fail-closed）|
    | `True` | 宿主拿到了，产物**确实没有表格** | `none`（合法的"没有该输入"）|

    ⚠️ **信号必须在调用 `_iter_tables()` 之前取** ——
    `_iter_tables(None) -> []` 与 `_tables_payload([]) -> []`
    在 `report.py` **内部已经不可区分**，事后再看 `tables` 是救不回来的。
    """
    outcome: dict[str, Any] = {
        "status": "none", "detail": "", "hits": [], "note": "", "scanned": 0,
        "spec_used": 0,
    }
    if not isinstance(tables, Sequence) or isinstance(tables, (str, bytes)) or not tables:
        if content_available is False:
            # ★宿主拿不到内容对象 ⇒ 表格侧**判不了**，不是"查过了没问题"。
            # 这正是 R-124：`None` 表示"没有"还是"不知道"？两者必须用不同表示。
            outcome["status"] = "not_checked"
            outcome["detail"] = (
                "宿主未提供内容对象（`content_available = False`）"
                "⇒ 表格结构不可得，表格侧合计判据**无法执行**。"
                "按宪法 6.5 fail-closed 视为未检查（not_checked），**不得视为通过**。"
                "⚠️ 这与「产物确实没有表格」（`content_available = True` + 空 `tables`，"
                "是**合法**的空真）是**两件不同的事** —— R-124。"
            )
        return outcome

    totals_map: dict[int, float] = {}
    if isinstance(independent_totals, Mapping):
        for key, value in independent_totals.items():
            try:
                totals_map[int(key)] = float(value)
            except (TypeError, ValueError):
                continue

    scanned = 0
    hits: list[str] = []
    verified = 0            # 已**确定性验证**的列数（自证相符 或 独立来源相符）
    undecided: list[str] = []
    no_total_row: list[str] = []
    #: ★⑧b 留痕：有几张表**真的用上了** `total_row_spec`（R-53：非充分豁免必须留痕）
    spec_used_tables = 0
    #: ★被**拒绝**的声明（越界/自相矛盾/形态不对）—— 必须带**区分性理由**留痕
    spec_rejected_tables: list[str] = []
    #: ★★C-3.4：因 `aggregation = "weighted"` 而**跳过横向判据**的表（R-55 留痕）
    #:
    #: ⚠️ 必须留痕：否则读者看到"这张表没报横向问题"会以为"横向查过且没问题"，
    #: 而实际是**横向判据对本表不适用**（R-53：非充分豁免必须留痕）。
    skipped_weighted_tables: list[str] = []
    #: ★★C-3.4：**纵向口径判据**的确定性证据数（`weighted` 判 ok 的表）
    weighted_verified = 0

    for table_index, table in enumerate(tables, start=1):
        if not isinstance(table, Mapping):
            continue
        header = list(table.get("header") or [])
        raw_rows = table.get("rows") or []
        rows = [list(row) for row in raw_rows if isinstance(row, (list, tuple))]
        if not header or not rows:
            continue
        scanned += 1
        label = f"表{table_index}"

        def _name(column: int, _header: list[str] = header) -> str:
            return _header[column] if column < len(_header) else f"第{column + 1}列"

        # ★★横向判据**先做**：它抓的是 Lead 的 task-28 验收标准 1 原文形态
        # （`华南|386.4|158.3|合计=274.9`，应为 544.7）。
        # ⚠️ 它**不依赖**「合计行」—— 那张表的合计在**列**里（每行末尾是行内小计），
        # 而我第一版只实现了纵向 ⇒ **漏掉了 Lead 的原例**（见 EVIDENCE.md 自我纠正）。
        #
        # ★⑧b：**优先用 `total_row_spec` 的声明**（`total_column_index` + `addends`），
        # 拿不到声明才退回"表头猜列 + 其余所有数值列"。
        # ⇒ 声明路径消掉两处猜测，且**能判老判据只能 `insufficient` 的表**
        #   （含不可加列时，老判据的等式对每行都不成立）。
        spec_pair, spec_rejected = _spec_addends_verdict(
            table.get("total_row_spec"), column_count=len(header)
        )
        if spec_rejected:
            # ★三态可区分（Lead 裁决）：声明被拒**不得静默退回猜测** ——
            # 读者必须能看出"这次没用上声明，且**为什么**"。
            spec_rejected_tables.append(f"{label}：{spec_rejected}")

        # ★★C-3.4 / task-45：口径声明（**纵向/比率维度**）
        aggregation, agg_numerator, agg_denominator, agg_reason = _aggregation_declaration(
            table.get("total_row_spec"), column_count=len(header)
        )
        if agg_reason:
            spec_rejected_tables.append(f"{label}：{agg_reason}")

        horizontal_verdict = "n/a"
        horizontal_reason = ""
        spec_used = False
        if spec_pair is not None and aggregation == "weighted":
            # ★★当 `aggregation` 显式 = `weighted` 时，**横向判据不再适用**
            #   （比率类列本就不该相加）⇒ 必须【跳过并说明】。
            #   ⚠️ 若仍用 sum 的期望值去判比率列，会把合格产物判 fail —— **误杀（R-55）**。
            spec_total_column, spec_addends = spec_pair
            total_column = spec_total_column
            spec_used = True
            horizontal_verdict = "skipped_weighted"
            horizontal_reason = (
                f"`total_row_spec.aggregation = \"weighted\"` ⇒ "
                f"**横向（`addends`）判据对本表不适用**："
                f"比率类列本就不该相加，用 sum 的期望值去判它是**误杀**（R-55）"
                f"；本表的比率列合计由**纵向口径判据**（Σ分子/Σ分母）负责"
            )
            skipped_weighted_tables.append(f"{label}：{horizontal_reason}")
        elif aggregation == "weighted" and spec_pair is None:
            # ★★`weighted` 但 `addends` 非法 ⇒ 仍**必须**拿到合计列
            #   （`weighted` 的合计列来自 `total_column_index`，**与 `addends` 无关**）。
            #   ⚠️ 若在这里退回 `_find_total_column(header)` 的**猜测**路径，
            #   口径判据会判**猜出来的那一列** —— 那是"用猜测伪装成声明"（R-33 家族）。
            weighted_total, weighted_reason = _spec_total_column_index(
                table.get("total_row_spec"), column_count=len(header)
            )
            if weighted_total is not None:
                total_column = weighted_total
                spec_used = True
                horizontal_verdict = "skipped_weighted"
                horizontal_reason = (
                    "`aggregation = \"weighted\"` ⇒ 横向（`addends`）判据不适用（R-55）"
                )
                skipped_weighted_tables.append(f"{label}：{horizontal_reason}")
            else:
                total_column = _find_total_column(header)
                if weighted_reason:
                    undecided.append(
                        f"{label}：`aggregation = \"weighted\"` 但合计列不可用 —— "
                        f"{weighted_reason}"
                    )
        elif spec_pair is not None:
            spec_total_column, spec_addends = spec_pair
            total_column = spec_total_column
            (
                horizontal_hits, horizontal_verdict, _spec_agreeing,
                horizontal_reason,
            ) = _check_horizontal_totals_with_spec(
                header=header,
                rows=rows,
                total_column=spec_total_column,
                addends=spec_addends,
            )
            spec_used = True
            hits.extend(f"{label} · {item}" for item in horizontal_hits)
            if horizontal_verdict == "declaration_unusable":
                # ★R-54：**声明与产物内容不符** ⇒ 报出成因，不得只说"没法查"
                undecided.append(f"{label}：{horizontal_reason}")
            elif horizontal_verdict == "insufficient" and horizontal_reason:
                undecided.append(f"{label}：{horizontal_reason}")
            if horizontal_verdict == "spec_suspect":
                # ★区分理由（R-54）：这是"**声明**可疑"，不是"产物没合计列"
                undecided.append(
                    f"{label}：`total_row_spec` 声明「第{spec_total_column + 1}列 = "
                    f"{[f'第{c + 1}列' for c in spec_addends]} 之和」，"
                    f"但**没有任何一行成立** ⇒ 更可能是**宿主写的声明错了**"
                    f"（而非产物每行都错）⇒ 不判 fail（R-55）"
                )
        else:
            total_column = _find_total_column(header)
            if total_column is not None:
                horizontal_hits, horizontal_verdict = _check_horizontal_totals(
                    header=header, rows=rows, total_column=total_column
                )
                hits.extend(f"{label} · {item}" for item in horizontal_hits)
        if spec_used:
            spec_used_tables += 1

        total_row_index = _find_total_row(rows)
        if total_row_index is None:
            # 没有合计**行** ⇒ **纵向**判据不适用（不是缺陷，也不是"没法查"）。
            # ⚠️ 但横向的结论必须保住：fail 已进 `hits`；`insufficient` 要留痕。
            no_total_row.append(label)
            if horizontal_verdict == "insufficient":
                # ⚠️ 声明路径已在上面写过**具体成因**（R-54）⇒ 此处不得再补
                # 一句笼统的"自证行不足"，否则读者会看到两个理由、且先看到的
                # 那个是**猜路径的措辞**（这正是我在真实 e2e 上核出的缺陷）。
                if not (spec_used and horizontal_reason):
                    undecided.append(
                        f"{label}：有「合计」列但**自证行不足**"
                        f"（无法确认该列语义是行内求和）"
                    )
            elif horizontal_verdict == "ok":
                # ★task-28 遗留缺陷（我在 ⑧b 期间核出）：
                # 此前只处理 `insufficient`，**把 `ok` 丢掉了** ⇒ `verified` 不增
                # ⇒ 最终 detail 写成「共 **0** 列/行经校验相符」**却报 `pass`** ——
                # `pass` 与「0 项经校验」自相矛盾，读者无从判断"到底查没查"
                # （R-41 家族：`pass` 不留痕；R-62：成功不留痕）。
                # ⇒ 横向**确实**逐行验过，必须计入 `verified`。
                verified += 1
            elif horizontal_verdict == "spec_suspect":
                # 声明可疑已在上面留痕（`undecided`），此处不重复
                pass
            # ★★C-3.4：**纵向口径维度**在没有合计行时也无从比对 ⇒ 必须留痕
            #   （不得静默略过 —— 那会让"口径判据从未运行"看起来像"跑了没问题"，R-41）
            if aggregation == "weighted":
                undecided.append(
                    f"{label}：`aggregation = \"weighted\"` 已声明，但**本表没有"
                    f"「合计」行** ⇒ 纵向口径判据**无从比对**（不是产物缺陷）"
                )
            elif aggregation is None:
                # ⚠️⚠️ 2026-10-12 Lead 修（同 1359 处，gate-smith 未完成）：
                #   **本表没有「合计」行 ⇒ 纵向维度没有主体。**
                #   对"不存在的东西"记 `not_checked` 是 R-89 的违规形态
                #   （`not_checked` 应表示【判不了】，不表示【没有这个东西】），
                #   且在 fail-closed 下 == 拒交（R-83）⇒ 合格产物被拒（R-55）。
                #   ★实测：这是 `test_horizontal_total_correct_passes` 等
                #   4 个既有反向对照变红的**直接原因**（它们只做行内合计、
                #   不声明 `total_row_spec`，也不含合计行）。
                #   ⇒ **未声明口径 + 无合计行** ⇒ 不记 undecided（交回横向判据）。
                pass
            continue
        total_row = rows[total_row_index]
        data_indices = [i for i in range(len(rows)) if i != total_row_index]

        # 各数值列的数据行之和
        # ⚠️ **排除**「合计列」：它是**输出**列（行内小计），不是加数。
        # 把输出列当加数去校验它的"列合计"是无意义的，只会制造假 `undecided`。
        sums: dict[int, float] = {}
        for column in range(len(total_row)):
            if column == total_column:
                continue
            present = [
                parse_number(rows[i][column])
                for i in data_indices
                if 0 <= column < len(rows[i])
            ]
            present = [value for value in present if value is not None]
            if present:
                sums[column] = float(sum(present))
        if horizontal_verdict == "ok":
            # 横向已自证该列每一行都对 ⇒ 计入 verified（确定性证据）
            verified += 1
        if not sums:
            undecided.append(f"{label}：有「合计」行，但各列都取不到数值")
            continue

        # 表内自证：抓「合计抄了别列的值」（F2）。**先算**，因为它是 fail 级证据。
        copied = _find_copied_total(
            header=header, rows=rows, total_row_index=total_row_index, sums=sums
        )

        # ★★★C-3.4 / task-45：**纵向口径维度**的判定
        #
        # ⚠️ 它与下面的逐列循环判的是**不同的东西**：
        #   逐列循环：每个数值列的「列合计 == 该列数据行之和吗」（表内自证，猜列型）
        #   本判据：**声明的**合计列该用什么口径算（`weighted` = Σ分子/Σ分母）
        #
        # ★Lead 裁定（按维度拆分）：
        #   横向（addends）缺省时**仍判**（模型自己声明的语义，与口径无关）
        #   纵向（weighted）**必须有显式声明才判**，缺省 ⇒ not_checked + "口径未声明"
        if aggregation == "weighted":
            # 合计列**必须**来自声明（不得用 `_find_total_column` 的猜测 ——
            # 那会让口径判据去判一个猜出来的列，R-33 家族）
            spec_total, spec_total_reason = _spec_total_column_index(
                table.get("total_row_spec"), column_count=len(header)
            )
            if agg_numerator is None or agg_denominator is None:
                # ★「口径声明不完整」：**不猜**（猜错会把合格产物判 fail，R-55）
                undecided.append(
                    f"{label}：**口径声明不完整** —— "
                    f"{agg_reason or '`weighted` 缺少分子/分母列下标'}"
                )
            elif spec_total is None:
                undecided.append(
                    f"{label}：`aggregation = \"weighted\"` 但**合计列不可用** —— "
                    f"{spec_total_reason or '`total_column_index` 取不到有效下标'}"
                )
            else:
                total_column = spec_total
                w_hits, w_verdict, w_reason = _check_weighted_total(
                    header=header,
                    rows=rows,
                    total_row_index=total_row_index,
                    total_column=spec_total,
                    numerator=agg_numerator,
                    denominator=agg_denominator,
                )
                hits.extend(f"{label} · {item}" for item in w_hits)
                if w_verdict == "ok":
                    weighted_verified += 1
                elif w_verdict == "insufficient":
                    undecided.append(f"{label}：{w_reason}")
        elif aggregation == "arithmetic":
            # ⚠️ **不实现**：契约自己明写该取值「当前无实测用例，为评分类列预留」，
            #   而"算术平均"在**哪一列上取平均**（合计列自身？还是 `addends`？）
            #   契约**没有定义** ⇒ 实现它就是在猜（R-33：判据钉在一个巧合上）。
            #   **猜错会把合格产物判 fail（R-55）** ⇒ 如实说"判不了"。
            undecided.append(
                f"{label}：`aggregation = \"arithmetic\"`（算术平均）已声明，但"
                f"**本判据尚未定义其期望值的来源** —— 契约明写该取值"
                f"「⚠️ 当前无实测用例，为评分类列预留（勿当成已验证的能力）」"
                f"⇒ 不猜（猜错会把合格产物判 fail，R-55）"
            )
        elif aggregation == "na":
            # 契约：`na` = 该列**不应有合计**；有此声明时门禁不得因该列缺合计而判 fail。
            undecided.append(
                f"{label}：`aggregation = \"na\"`（该列**不应有合计**）⇒ 本判据对该列不适用"
            )
        else:
            # ★缺省（未声明）：**按维度拆分** —— 横向已照常判过（上面），
            #   纵向/比率维度**不判**（不得默认成 `sum`，那会误杀比率列）。
            #
            # ⚠️⚠️ 2026-10-12 Lead 修（gate-smith 未完成处，8 个测试变红）：
            #   **只有「声明了合计列」的表，才存在"口径未声明"这个待判对象。**
            #   一张**根本没声明** `total_row_spec` 的表，纵向维度**没有主体** ——
            #   此时记一条 `not_checked` 不是"判不了"，而是**对不存在的东西说判不了**，
            #   那正是 **R-89 的违规形态**（`not_checked` 应表示【判不了】，不表示【没去看】，
            #   更不该表示【压根没有这个东西】）。
            #
            #   ★后果（R-83：fail-closed 下 `not_checked` == 拒交）：
            #   任何**未声明口径**的普通表（含只做横向行内合计的合法表）
            #   都会被整体判 `not_checked` ⇒ **合格产物被拒交**（R-55 过度收紧）。
            #   实测：`tests/test_gates_arithmetic.py` 8 个既有反向对照因此变红。
            #
            #   ⇒ 判据：**有声明**（`total_row_spec` 且合计列可取到）才记"口径未声明"；
            #      **无声明** ⇒ 交回既有的「表头猜测 + 横向」路径，不追加 undecided。
            _spec_for_agg = table.get("total_row_spec")
            _declared_total, _ = _spec_total_column_index(
                _spec_for_agg, column_count=len(header)
            )
            if _spec_for_agg and _declared_total is not None:
                undecided.append(
                    f"{label}：**口径未声明**（`total_row_spec.aggregation` 缺失）{_UNDECLARED_NOTE}"
                )
            # else: 未声明合计列 ⇒ 纵向维度**无主体**，不记 undecided（见上）

        # ★逐列判定：**每列**归入且仅归入一类 —— fail / verified / undecided。
        for column in sorted(sums):
            column_sum = sums[column]
            reported = (
                parse_number(total_row[column]) if column < len(total_row) else None
            )

            # ① 独立来源（材料/请求）给出该列合计 → 纵向判据
            independent = totals_map.get(column)
            if independent is not None:
                verdict = judge_total_row_vertical(
                    rows=rows,
                    total_row_index=total_row_index,
                    total_column_index=column,
                    independent_total=independent,
                )
                if verdict.status == "fail":
                    hits.append(
                        f"{label} · 第{total_row_index + 1}行「{_name(column)}」列："
                        f"{verdict.detail}"
                    )
                elif verdict.status == "ok":
                    verified += 1
                else:
                    undecided.append(f"{label}「{_name(column)}」列：{verdict.detail}")
                continue

            # ② 无独立来源 → 表内自证
            if copied is not None and copied[0] == column:
                _, other, written, expected = copied
                hits.append(
                    f"{label} · 第{total_row_index + 1}行「{_name(column)}」列：合计写 "
                    f"{written:g}，而该列 {len(data_indices)} 个数据行之和为 {expected:g}；"
                    f"{written:g} 与「{_name(other)}」列的合计**逐字相同**，"
                    f"而「{_name(other)}」列的合计与其数据行之和相符 —— "
                    f"**合计填了别列的值**（应为 {expected:g}）"
                )
                continue

            if reported is not None and _close(reported, column_sum):
                # 该列合计 == 自己的数据行之和 ⇒ **自证可加且填对**。
                # ⚠️ 这是确定性证据（不是"没发现问题"），故计入 verified。
                verified += 1
                continue

            # 合计既不等于自己的和、也无「抄别列」证据 ⇒ **真的没法判**
            # （可能本就是加权平均这类不可加列）。**不得猜**（R-55）。
            if reported is None:
                undecided.append(
                    f"{label}「{_name(column)}」列：合计格 "
                    f"{total_row[column]!r} 里取不到数值"
                )
            else:
                undecided.append(
                    f"{label}「{_name(column)}」列：合计写 {reported:g}，"
                    f"该列 {len(data_indices)} 个数据行之和为 {column_sum:g}，"
                    f"但无独立来源可证明该列「可加」"
                )

    outcome["scanned"] = scanned
    outcome["spec_used"] = spec_used_tables
    outcome["weighted_verified"] = weighted_verified
    if scanned == 0:
        return outcome

    # ★C-3.4：口径判据的"ok"也是**确定性证据**（`Σ分子/Σ分母` 与写出的值在写出位数上相等）
    #   ⇒ 必须计入 `verified`，否则会出现"判过且对"却报「0 列经校验相符」（R-41 家族）
    verified += weighted_verified

    note_parts = [f"读取 {scanned} 张表格结构（含行列）"]
    if no_total_row:
        note_parts.append(
            f"其中 {len(no_total_row)} 张无「合计」行（本判据不适用，非缺陷）"
        )
    # ★★C-3.4 留痕（R-53：**非充分豁免必须留痕**）
    if skipped_weighted_tables:
        note_parts.append(
            f"★其中 {len(skipped_weighted_tables)} 张因 `aggregation = \"weighted\"` "
            f"而**跳过横向判据**（比率列不该相加，用 sum 的期望值判它是误杀 —— R-55）"
            f"，改由**纵向口径判据**（Σ分子/Σ分母）负责"
        )
    if weighted_verified:
        note_parts.append(
            f"★其中 {weighted_verified} 张的比率列合计经**口径判据**"
            f"（`aggregation = \"weighted\"`：Σ分子/Σ分母）**确定性校验相符**"
        )
    # ★⑧b 留痕（R-53：**非充分豁免必须留痕**）
    # 必须让读者能区分"用声明判的"与"猜着判的" —— 两者的证据强度不同：
    #   声明路径：等式是**契约规定的**，且消掉了"哪些列相加"的猜测
    #   猜测路径：等式是"其余所有数值列之和"，含不可加列时只能 insufficient
    if spec_used_tables:
        note_parts.append(
            f"其中 {spec_used_tables} 张使用了 `total_row_spec` 的**声明**"
            f"（`total_column_index` + `addends`，非表头猜测）"
        )
    else:
        note_parts.append(
            "**0 张**带可用 `total_row_spec` 声明 ⇒ 本次全部走**表头猜测**路径"
            "（`_find_total_column` 从表头文本找「合计」列，且把 addends 猜成"
            "「其余所有数值列」——含不可加列时只能 insufficient）"
        )
    if spec_rejected_tables:
        note_parts.append(
            f"★另有 {len(spec_rejected_tables)} 张的 `total_row_spec` **声明被拒**"
            f"（**声明与产物结构/形态不符，非产物缺陷**）："
            + "；".join(spec_rejected_tables[:2])
            + ("…" if len(spec_rejected_tables) > 2 else "")
        )

    if hits:
        outcome["status"] = "fail"
        outcome["hits"] = hits
        outcome["detail"] = f"{len(hits)} 处表格合计错误"
    elif undecided or spec_rejected_tables:
        # ⚠️ **必须** not_checked 而不是 pass：这些列**没被查过**。
        # 报 pass 会让读者把「加权平均不可加」与「合计填错了」看成一回事（R-54 同族）。
        outcome["status"] = "not_checked"
        # ★R-53 留痕：`not_checked` 里也要报"哪些**已经**验过" ——
        # 否则读者只看到"没法查"，看不到"横向那部分其实是查过且对的"。
        verified_note = (
            f"；另有 {verified} 个列/行**已确定性校验相符**"
            + (
                f"（其中横向合计用了 `total_row_spec` 的声明）"
                if spec_used_tables
                else ""
            )
            if verified
            else ""
        )
        if spec_rejected_tables and not undecided:
            outcome["detail"] = (
                f"{scanned} 张表格中，{len(spec_rejected_tables)} 张的 "
                f"`total_row_spec` **声明被拒**："
                + "；".join(spec_rejected_tables[:3])
                + verified_note
                + "。⚠️ 这是「**声明与产物结构/形态不符**」——"
                "**不是产物缺陷**，而是宿主写的声明有问题（或老产物声明了非法下标）。"
                "已退回表头猜测路径判定；若该路径也判不了，则如实记 `not_checked`"
            )
            outcome["note"] = "；" + "，".join(note_parts)
            return outcome
        outcome["detail"] = (
            f"{scanned} 张表格中，{len(undecided)} 个列合计**无法确定性判定**："
            + "；".join(undecided[:3])
            + ("…" if len(undecided) > 3 else "")
            + verified_note
            + "。⚠️ 这**不是**「查过没问题」，而是「没法查」——"
            "要区分「该列本就不可加」（如加权平均亩产）与「合计填错了」，"
            "必须有**独立来源**（材料/请求里的该列合计，且能确定性归属到列）；"
            "产物自身的值不可用作独立来源（循环论证）"
        )
    else:
        outcome["status"] = "ok"
        outcome["detail"] = (
            f"{scanned} 张表格的合计共 {verified} 列/行经校验相符（表内自证）"
            + (
                f"；横向合计依据 `total_row_spec` 的**声明**"
                f"（`total_column_index` + `addends`），非表头猜测"
                if spec_used_tables
                else ""
            )
        )
    outcome["note"] = "；" + "，".join(note_parts)
    return outcome


def _merge(
    name: str,
    text_status: str,
    text_detail: str,
    text_hits: list[str],
    table_results: Mapping[str, Any],
) -> dict[str, Any]:
    """合并**文本算式**与**表格合计**两组判据的结果（task-28）。

    ## 合并规则（取最严，且**不得**让一格掩盖另一格）

    | 文本侧 | 表格侧 | 结果 |
    |---|---|---|
    | fail | 任意 | **fail**（列出两边 hits）|
    | pass / not_checked | **fail** | **fail** ← ★关键：文本侧空真不得盖掉表格侧的缺陷 |
    | pass | not_checked | **not_checked**（表格侧"没法查"不是"查过没问题"）|
    | pass | ok | pass |
    | not_checked | not_checked | not_checked |

    ⚠️ **为什么表格侧 fail 必须压过文本侧 pass**（本任务的核心动机）：
    实测真实产物 —— 单产列合计填了总产量列的 `2430`，而文本侧
    「未发现明文算式」判 `pass` ⇒ **合计填错却全门禁通过**。
    若让 `pass` 优先，本任务就等于没做。
    """
    table_status = str(table_results.get("status") or "none")
    note = str(table_results.get("note") or "")

    if table_status == "none":
        # ⚠️ 必须把 `text_hits` 一起传下去 —— 我第一版漏了它，导致 6 条既有
        # 测试变红（`hits` 是契约字段，`fail` 时**必须**带证据）。
        # 这正是 R-25 要求的"核对变红的原因"：红的原因是我漏传 hits，不是判据坏了。
        return make_check_result(
            name, text_status, text_detail, list(text_hits) or None
        )

    if text_status == "fail" or table_status == "fail":
        hits = list(text_hits) + list(table_results.get("hits") or [])
        if text_status == "fail" and table_status == "fail":
            detail = f"{text_detail}；另有{table_results.get('detail')}"
        elif table_status == "fail":
            detail = f"{table_results.get('detail')}（文本算式侧：{text_detail}）"
        else:
            detail = text_detail
        return make_check_result(name, "fail", detail + note, hits)

    if table_status == "ok" and text_status == "pass":
        return make_check_result(
            name, "pass", f"{text_detail}；{table_results.get('detail')}" + note
        )

    if table_status == "not_checked" or text_status == "not_checked":
        parts = []
        if text_status == "not_checked":
            parts.append(text_detail)
        if table_status == "not_checked":
            parts.append(str(table_results.get("detail")))
        if table_status == "ok":
            parts.append(str(table_results.get("detail")))
        return make_check_result(name, "not_checked", "；".join(parts) + note)

    # 表格 ok 而文本 not_checked 已在上面处理；其余组合取文本侧
    return make_check_result(name, text_status, text_detail + note)


# ---------------------------------------------------------------------------
# 门禁入口
# ---------------------------------------------------------------------------


def check(
    artifact: Any,
    materials: Any,
    external_ungrounded: Any = None,
    *,
    tables: Any = None,
    independent_totals: Any = None,
    content_available: bool | None = None,
) -> dict[str, Any]:
    """跑确定性算式门禁，返回契约 `CheckResult`（name=`arithmetic`）。

    - 产物文本缺失 → `not_checked`
    - 有算式但材料缺失 → `not_checked`（无法判断操作数是否可溯源，fail-closed）
    - 无算式 → `pass`（FR-019 对无运算的产物是空真的）
    - 算式算错 / 除零 / 操作数不可溯源 → `fail`

    ## `tables` / `independent_totals`（task-28 新增，**均可选**）

    `artifact` 的文本是**拍平**过的（实测真实 docx：表头与每个单元格各占一行），
    **行列结构全丢** ⇒ 「合计列填得对不对」这类判据**无法执行**。
    `tables` 提供**结构完好**的表格（`[{"header": [...], "rows": [[...], ...]}]`，
    由 `report._tables_payload()` 从内容对象取出）。

    ## ★缺口 A（task-66）：**旧 docstring 与代码相反**（R-103 同族）—— 已改正

    **旧 docstring 承诺**（**已删除，因为它不是事实**）：
    > 「它们来自宿主，宿主拿不到时必须走 `not_checked` + 留痕，
    >   **不得**让"没给结构"看起来像"查过了没问题"（R-54 同族）」

    **实测**：
    ```
    不传 tables（tables=None）    -> status = pass        ← 正是旧 docstring 禁止的方向
    传 tables 但载荷坏           -> status = not_checked
    ```

    ### ★为什么**不按旧承诺改**（先测影响面，R-55 防过度收紧）

    `report.py` 里 `tables = _tables_payload(_iter_tables(content))` 之后是
    `tables or None` ⇒ `tables=None` **同时**表示两件不同的事：
    **(a)** 宿主拿不到（真正的 fail-closed 场景）；**(b)** 产物**本来就没有表格**
    （`_iter_tables()` 返回空 —— 这是**合法的"没有该输入"**，不是"没检查"）。

    实测影响面（55 个 pptx）：**把 `tables=None` 判成 `not_checked` ⇒
    48/55 = 87% 的产物由 `pass` 翻成 `not_checked`**，
    而 `not_checked` 在 fail-closed 口径下**等于拒交**（R-83）
    ⇒ **87% 的正常产物会被拒交**。这是**过度收紧**，不是修缺陷。

    ### ★R-124 已修（Lead 改 `report.py` + 本文件）：区分 (a) 与 (b)

    上面那段是 **task-66 的中间状态**（当时只改了 docstring，因为 `report.py`
    不在 gate-smith 的写入范围）。**现在缺口 A 已按开发者裁定修复**：

    新增 `content_available: bool | None = None` 参数，把"宿主是否拿到内容对象"
    这个信号**显式**传下来（**必须在 `_iter_tables()` 之前取**，理由见 `_check_tables`）：

    ```
    content_available = False  ⇒ 宿主拿不到 ⇒ 表格侧 not_checked（fail-closed）★
    content_available = True   ⇒ 拿到了但没表格 ⇒ none（合法的"没有该输入"）
    content_available = None   ⇒ 未知（旧调用方）⇒ 维持旧行为，向后兼容
    ```

    **⇒ 这样既堵住了 (a)，又不会把 (b) 误判成拒交** ——
    原先那 87% 的过度收紧**不会发生**，因为真实评测运行里 `content` 是**给得到的**，
    传下来的是 `True`，`tables` 为空仍走合法的 `none`。
    """
    table_results = _check_tables(tables, independent_totals, content_available)

    # 函数级 import：`provenance` 在模块级 import 本模块（取算式解析器），
    # 若此处也写模块级 import 会形成循环。函数级 import 是标准做法且只付一次代价。
    from bonsai_office.gates import provenance

    pages = provenance.artifact_pages(artifact)
    if pages is None:
        # ⚠️ 表格判据可能已经有结论（它不依赖文本页）—— 不能因为文本缺失就丢掉。
        # 实测场景：产物里"用户会读到的表格"是唯一载体时，`pages` 仍可能为 None。
        if table_results["status"] == "fail":
            return make_check_result(
                CHECK_NAME,
                "fail",
                table_results["detail"] + table_results["note"],
                table_results["hits"],
            )
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            "缺少可判定的产物文本（None / 空 / 结构不可识别），"
            "按宪法 6.5 fail-closed 视为未检查（not_checked），不得视为通过"
            + table_results["note"],
        )

    equations: list[tuple[int, Equation]] = []
    for page_number, text in pages:
        for equation in (
            parse_equations(text)
            + parse_declarations(text)
            + parse_claim_equations(text)
        ):
            equations.append((page_number, equation))

    if not equations:
        # 无明文算式 ⇒ 文本侧空真。**但表格侧可能仍有结论** —— 两者是
        # 同一条检查项（`arithmetic` / FR-019）下的**两组判据**，必须合并，
        # 不能因为文本侧空真就把表格侧的结果丢掉（那正是本任务要修的盲区）。
        #
        # ★★R-121（task-65）：**"未发现"必须同时给出「识别形态」，且必须标注【空真】**。
        # 修复前这里只写「未发现明文算式」——读者会把它读成"产物里没有算式"，
        # 而实际是"**我们的识别形态覆盖不到它出现的方式**"。
        # 实测代价：`eval-tot-tot-c-04` 有 5 条写明加数的合计、**5 条全错**，
        # 而本判据正是用「未发现明文算式」判了 `pass`（R-121 最贵的一次）。
        #
        # ★还要再加一层 fail-closed（纪律②）：**若文本里存在疑似算式结构
        # 却一条都解析不出** ⇒ 无法区分"真没有"与"形态之外" ⇒ 判 `not_checked`。
        # 信号取**窄**：只在【两个数字由 `+` 相连】时触发
        # （**绝不用 `-`** —— `1-8月`/`2020-2024` 是区间，见 `_SUSPECT_PLUS_RE`）。
        suspect_pages = [
            n for n, text in pages if _SUSPECT_PLUS_RE.search(text or "")
        ]
        empty_note = (
            f"扫描 {len(pages)} 页，未发现明文算式 —— 本判据的识别形态为："
            f"{RECOGNITION_FORMS}。⚠️ 本次为【空真】："
            "**只说明没有命中上述形态，不等于产物里没有算式**"
            "（R-121：把「没发现」读成「不存在」是本判据的历史缺陷）"
        )
        if suspect_pages:
            return _merge(
                CHECK_NAME,
                "not_checked",
                f"扫描 {len(pages)} 页，**未解析出任何算式**，但第 "
                f"{'、'.join(str(n) for n in suspect_pages)} 页的文本里存在"
                f"【疑似算式结构】（两个数字由 `+` 相连，如 `860+640`）"
                f"⇒ 无法区分「真的没有算式」与「写法在本判据的识别形态之外」，"
                f"按宪法 6.5 fail-closed 视为未检查（not_checked），"
                f"**不得视为通过**。本判据的识别形态为：{RECOGNITION_FORMS}",
                [],
                table_results,
            )
        return _merge(
            CHECK_NAME,
            "pass",
            empty_note,
            [],
            table_results,
        )

    index = provenance.build_materials_index(materials)
    if index is None:
        return _merge(
            CHECK_NAME,
            "not_checked",
            f"发现 {len(equations)} 条明文算式，但缺少 materials（无法判断操作数是否可溯源），"
            "按宪法 6.5 fail-closed 视为未检查（not_checked），不得视为通过",
            [],
            table_results,
        )

    hits: list[str] = []
    unsourced_operand_hits: list[str] = []
    checked = 0

    for page_number, equation in equations:
        location = f"第{page_number}页 · 算式「{equation.raw.strip()}」"

        if equation.error is not None:
            hits.append(f"{location} · {equation.error}")
            continue

        # 防线 1：算错了
        if equation.kind == "comparison":
            checked += 1
            if equation.verified is False:
                hits.append(
                    f"{location} · 算术不符：重算 = {equation.computed}，"
                    f"产物声明 = {equation.declared_result}"
                )
                continue

        # 防线 2：操作数必须各自可溯源（防用编造的数洗白）
        bad_operands = [
            operand for operand in equation.operands if not index.is_sourced_number(operand)
        ]
        if bad_operands:
            rendered = "、".join(str(value) for value in bad_operands)
            unsourced_operand_hits.append(f"{location} · 操作数无出处：{rendered}")

    hits.extend(unsourced_operand_hits)

    if hits:
        return _merge(
            CHECK_NAME,
            "fail",
            f"{len(hits)} 条算式未通过（算错 {len(hits) - len(unsourced_operand_hits)} 条、"
            f"操作数无出处 {len(unsourced_operand_hits)} 条）",
            hits,
            table_results,
        )

    return _merge(
        CHECK_NAME,
        "pass",
        f"{len(equations)} 条明文算式全部通过"
        f"（其中 {checked} 条做了结果比对，操作数均已溯源）",
        [],
        table_results,
    )
