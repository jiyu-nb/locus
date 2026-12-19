"""宿主数字表（plan.md §14.2 / §14.1）—— 产物里每个业务数量的**唯一出处**。

## 这个模块解决什么

实测分桶（plan §14.0）：182 个无法溯源数字 = C 派生值未接线 150 (82%)
+ A 真编造 18 (10%) + B 零值单元格 9 (5%) + D 非业务数字 5 (3%)。

`§14.1` 的不变量：**模型输出里不允许出现自由数字字面量**，每个业务数量必须是
两个结构形态之一：

```jsonc
{"num": "n3"}                                                  // ① 引用宿主数字表
{"calc": {"op": "sum", "of": ["n1","n2","n3"], "digits": 2}}    // ② 引用宿主算的表达式
```

本模块提供①的表（`build_number_table`）与②的**宿主求值器**（`eval_calc`）。
**宿主在替换点计算 ② ⇒ 派生值对不对不再由模型负责 ⇒ C 桶结构性消失。**

## ★R-50：数字抽取只有一处实现

表的构建**复用 `gates.provenance.build_materials_index()`** —— 那是材料数字抽取的
唯一实现（含中文数字、千分位、单位后视、序数判据等）。
**本模块绝不重写正则或单位表**：两处抽取实现必然漂移，而漂移的表现是
"模型看到的数字"与"门禁核对用的数字"不一致 —— 那种缺陷不会报错，只会静默错配
（R-50 同族：判据是"两处是否一致"，单看任何一处都是对的）。

本模块只做**表构建**与**表达式求值**两件事。

## 与门禁的关系（§14.5，gate-smith 的范围）

门禁会**独立复算** calc 表达式（★R-123：门禁不算"因为宿主算过所以对"）。
故 `eval_calc` 的语义必须**确定且可复现**：同样的 slot + table 必然得到同样的值，
且**除零返回 `None` 而不是抛异常**（见 `eval_calc` 的 docstring）。
"""

from __future__ import annotations

import json
import re
from collections import deque
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Mapping, Sequence

from bonsai_office.gates import provenance as provenance_module

#: 数字表：`{"n1": {"value": "35.30", "display": "35.30万元", "origin": "materials"}}`。
#:
#: `value` / `display` 都是**字符串**：契约 §14.2 的形态是 JSON，
#: 而 JSON 数字（尤其大整数）经解析会丢精度，故一律用字符串承载。
NumberTable = dict[str, dict[str, str]]

#: 落盘文件名（`output/number-table.json`，供门禁与审计）。
NUMBER_TABLE_FILENAME = "number-table.json"

#: 契约 §14.2 里 `origin` 的取值。目前只有"来自材料"一种。
ORIGIN_MATERIALS = "materials"

#: `eval_calc` 支持的算子（plan §14.1 示例用 `sum`；任务书要求这四种）。
CALC_OPS: tuple[str, ...] = ("sum", "avg", "pct", "diff")

#: `digits` 的允许范围。负数位（如 `-2` = 取整到百位）**刻意不支持** ——
#: 契约没定义，而"猜一个语义"会让宿主与门禁算出不同结果（R-123 的前提被破坏）。
MIN_DIGITS = 0
MAX_DIGITS = 10


def build_number_table(materials: Any) -> NumberTable:
    """材料 → 数字表（契约 §14.2）。**没有材料数字时返回空对象**（不报错）。

    ## ID 规则

    `n1`、`n2`…**按材料里出现的顺序**递增（`build_materials_index` 的 `claims`
    已按出现位置排列，故顺序是确定的、可复现的）。

    ## 重复值**不合并**（刻意的）

    同一个数值在材料里出现两次 ⇒ 两个 ID。理由：
    * 契约 §14.2 未要求去重；
    * 保留重复能让"材料里出现几次"这一事实不被抹掉（审计需要）；
    * 若将来要求去重，那是契约变更，不该由本模块私自决定（R-55 防过度收紧）。

    ## `display` 的格式规则（任务书第 1 条）

    **照抄材料原文形态，不做算术、不改格式** ——
    直接用 `NumberClaim.display`（= `raw + unit`，如 `"35.30" + "万元"` ⇒ `"35.30万元"`；
    纯数 `"286" + ""` ⇒ `"286"`）。
    ⚠️ **不重新格式化**：若把 `86.40` 归一成 `86.4`，产物就不再"照抄原文"，
    而请求里"保留两位小数"这类要求正是靠原形态满足的。

    ## `value` 的形态

    `str(claim.value)` —— 归一化后的 `Decimal` 字符串（如 `"35.30"`）。
    货币单位**不做换算**：`"35.30万元"` 的 `value` 是 `"35.30"` 而非 `"353000.00"`，
    因为 `display` 已带单位，模型与门禁都按 `display` 对齐。
    （`claim_match_values()` 另注册的"元"归一值属于**门禁的匹配口径**，
    不是表的值 —— 混进来会让同一个 ID 有两个值。）

    ## ★表 = 材料声称集合，**不再叠加第二层过滤**（R-50）

    `extract_claims()` **内部已经**用 `non_business_reason()` 排除了年份/时刻
    （`2024年` 的 `2024`、`下午2点` 的 `2`）。故本函数**不得**再逐条调
    `non_business_reason()` 过滤一遍 —— 那是**同一判据的第二份实现**，
    两处一旦漂移，"模型看到的数字"与"门禁核对用的数字"就会静默错配（R-50 同族）。
    本函数只做"声称 → 表条目"的搬运。

    ## ⚠️ 已知局限（如实留痕，**未修**）

    `extract_claims` 的日期判据**很窄**（plan R-118 / T118-B）：只有
    「4 位数字 + `年`」与「≤2 位数字 + `点`/`时`」被排除。
    **月/日不进判据** ⇒ `10月15日` 的 `10`、`15` **仍会被抽成声称**、仍入表。

    实测（本机，`eval-agr6_023` 材料）：
    ```
    2026年10月15日公示 → claims = [10, 15]（2026 已被内部排除）
    ```
    **危害**：表里出现 `n9: display="10"`，模型可能把它当业务量引用
    （"错槽"）。**我没有加启发式去过滤它**，因为：
    1. 判据不可靠 —— 裸 `10` 既可能是"10月"也可能是真正的业务量
       （"10吨"），加规则会**误伤真业务量**（R-55 防过度收紧）；
    2. 契约 §14.1 只说 D 桶不受约束，**没说**必须从表里剔除；
    3. 真实的错槽会被 `provenance` 门禁抓到（数字不在材料业务值里 ⇒ fail），
       **不是静默错误**。
    ⇒ 维持"表 = 声称集合"这条**可预测**的规则，并把局限登记在这里与回报里。

    ★**风险指向（Lead 裁定 2026-10-15 第 4 条，给下一个读代码的人）**：
    **模型若引用日期数字当业务量，属可见失败（`provenance` fail），
    不应在表构建侧预防。** 即：看到 `n9: "10"` 被误用，正确的修法是
    让门禁抓住它（它会 fail —— 因为该数字不是业务量），
    **不是**在这里加"排除月份"的启发式规则（那会误伤真业务量 `10吨`）。
    """
    index = provenance_module.build_materials_index(materials)
    if index is None:
        # 材料缺失/不可识别 ⇒ 空表（任务书第 3 条：不得报错）
        return {}

    table: NumberTable = {}
    for claim in index.claims:
        slot_id = f"n{len(table) + 1}"
        table[slot_id] = {
            "value": str(claim.value),
            "display": claim.display,
            "origin": ORIGIN_MATERIALS,
        }
    return table


def materials_text_from_dir(materials_dir: Any) -> str | None:
    """把 `materials/` 目录读成一段文本（`None` = 无材料/读不到）。

    ★**复用模型层的读取器**（`model.runtime.read_material_texts`），不自己实现
    后缀策略 —— 那个函数的 docstring 明写它的后缀/大小上限**刻意与
    `gates/report.py::_read_materials_dir` 保持一致**，两处不一致会造成
    "模型看得见材料、门禁看不见"的错配。故这里直接调它，避免第三套策略。

    读取器返回 `{}`（目录不存在/没有可读文本）⇒ 这里返回 `None`。
    调用方据此得到**空表**并退回现状路径（任务书第 3 条）。
    """
    if materials_dir is None:
        return None
    # 延迟导入：`orchestration` → `model` 是**向下**依赖，合法；
    # 反向（model → orchestration）被 `tests/test_model_layer.py` 的源码扫描禁止。
    from bonsai_office.model import runtime as runtime_module

    # ★W1：合计节是**生成侧**消费者 —— 只给它清洗后的材料视图；
    #   门禁（provenance / arithmetic）仍读 raw 目录。
    from bonsai_office.materials_clean import strip_for_prompt

    texts = runtime_module.read_material_texts(materials_dir)
    if not texts:
        return None
    return "\n".join(strip_for_prompt(texts[key]) for key in sorted(texts))


def number_table_payload(materials: Any) -> dict[str, Any]:
    """把表包成**随请求下发的附件形态**（契约 §14.2 的 `{"number_table": {...}}`）。"""
    return {"number_table": build_number_table(materials)}


def write_number_table(output_dir: Any, table: NumberTable) -> Path | None:
    """把表落盘到 `output/number-table.json`（供门禁与审计）。

    ## ★空表**不落盘** —— 依据 §14.5 的向后兼容要求

    §14.5 明写"**无表**（旧路径/旧产物）⇒ 行为与现状**完全一致**"。
    若空表也写文件，则"没有材料数字"的运行会在 `output/` 里多出一个
    `number-table.json` —— 那就**不是**"与现状完全一致"了，
    且会让既有"output/ 内容"断言无谓变红（实测踩到：
    `test_no_artifact_message_still_appears_when_truly_nothing_produced`）。
    ⇒ 判据：**有表才写**（调用方 `if number_table:`），空表什么都不留。

    ⚠️ 代价（如实留痕）：磁盘上无法区分"这次没有材料数字"与"这次忘了建表"。
    接受这个代价，因为区分它的正确手段是 `run.log` 写明表规模
    （R-89 要的是"判不了要说出来"，不是"必须留一个文件"）。

    返回写入路径；`output_dir` 不可写时返回 `None`（不打断管线 ——
    落盘失败不该让整轮失败）。
    """
    path = Path(output_dir) / NUMBER_TABLE_FILENAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # 表里全是字符串 ⇒ JSON 往返无精度损失（见 `NumberTable` 的注释）
        path.write_text(
            json.dumps(table, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
            encoding="utf-8",
        )
    except OSError:
        return None
    return path


# ---------------------------------------------------------------------------
# ② calc 形态的宿主求值（§14.1）
# ---------------------------------------------------------------------------


def eval_calc(
    op: str,
    of: Sequence[str],
    digits: int | None,
    table: Mapping[str, Any],
) -> Decimal | None:
    """按数字表求值一个 calc 表达式（**§14.8 冻结签名**）。`None` = 判不了。

    ## 语义（★这是门禁独立复算的**唯一口径**，R-123）

    | op | 语义 |
    |---|---|
    | `sum` | `Σ of` |
    | `avg` | `Σ of / len(of)` |
    | `pct` | `of[0] / of[1] × 100`（**百分数值**：`50` 表示 50%） |
    | `diff` | `of[0] - of[1]` |

    `digits is None` ⇒ 结果**原样**返回（不量化）；
    `digits: int` ⇒ `quantize(Decimal(1).scaleb(-digits))`，**`ROUND_HALF_UP`（四舍五入）**。

    ★选 `ROUND_HALF_UP` 而非 Python 默认的 `ROUND_HALF_EVEN`（银行家舍入）：
    中文办公/财务语境的"保留两位小数"指四舍五入。银行家舍入会让 `0.125 → 0.12`
    而用户期望 `0.13` —— 那是**用户可见的错**。

    ## ★响亮失败：`KeyError`（§14.8 明写"不许静默返回 0"）

    下列情形**必须抛 `KeyError`**，不得返回 0、不得返回 `None`：

    * `op` 不在 `CALC_OPS` 里（未知算子 = 契约违例，不是"判不了"）
    * `of` 引用的 id 不在 `table` 里
    * `table` 为 `None`（无表却来求值 = 调用方接错线）

    ## ★除零 ⇒ `None`，**不抛异常炸管线**（§14.8 / 任务书硬要求②）

    `pct` 分母为 0 是**数据的属性，不是程序的缺陷** ——
    真实材料里出现 `0` 完全正常（B 桶：零值单元格）。
    此时"算不出来"是**正确结论**，由上层记 `not_checked`（宪法 6.5 fail-closed）。
    ⇒ 除零与"参数形态非法"**是两类事**，处置方式刻意不同：
    **前者返回 `None`（判不了），后者抛 `KeyError`（契约违例）**。

    ⚠️ 调用方**必须**区分 `None` 与 `Decimal(0)`：前者是"判不了"（⇒ `not_checked`），
    后者是"算出来是零"（⇒ `pass`）。二者混淆会让门禁把"没算"当成"算对了"。

    ## 其余非法输入（`of` 空 / `digits` 越界）⇒ `None`

    这些是**形态问题**且没有"响亮失败"的契约要求，按"判不了"处理更安全
    （抛异常会让一条坏槽位炸掉整轮产物，而记 `not_checked` 只让该项不过）。
    """
    if not isinstance(table, Mapping):
        # §14.8：table 缺失 ⇒ KeyError（不许静默返回 0）
        raise KeyError(f"number_table 缺失（收到 {type(table).__name__}），无法求值 op={op!r}")
    if op not in CALC_OPS:
        # 未知算子 = 契约违例，不是"判不了" ⇒ 响亮失败
        raise KeyError(f"未知 calc 算子 {op!r}；允许：{list(CALC_OPS)}")

    ids = list(of) if isinstance(of, Sequence) and not isinstance(of, (str, bytes)) else []
    if not ids:
        return None

    values: list[Decimal] = []
    for slot_id in ids:
        if not isinstance(slot_id, str) or slot_id not in table:
            # §14.8：引用的 id 不在表里 ⇒ KeyError（不许静默返回 0）
            raise KeyError(
                f"calc 引用了数字表里不存在的 id {slot_id!r}（表内 id：{sorted(table)}）"
            )
        value = _table_value(table, slot_id)
        if value is None:
            return None
        values.append(value)

    if op == "pct":
        if len(values) != 2:
            return None
        denominator = values[1]
        if denominator == 0:
            # ★§14.8：分母 0 ⇒ None（上层判 not_checked），不抛异常
            return None
        try:
            result = values[0] / denominator * Decimal(100)
        except (InvalidOperation, ZeroDivisionError, ArithmeticError):
            return None
    elif op == "sum":
        result = sum(values, Decimal(0))
    elif op == "avg":
        result = sum(values, Decimal(0)) / Decimal(len(values))
    else:  # diff：§14.8 定义为 of[0] - of[1]
        if len(values) != 2:
            return None
        result = values[0] - values[1]

    if not result.is_finite():
        return None
    if digits is None:
        return result
    if isinstance(digits, bool) or not isinstance(digits, int):
        return None
    if not (MIN_DIGITS <= digits <= MAX_DIGITS):
        return None
    try:
        return result.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None


def _table_value(table: Any, slot_id: Any) -> Decimal | None:
    """从表里取一个 ID 的数值。取不到/不是合法十进制 ⇒ `None`。"""
    if not isinstance(slot_id, str) or not isinstance(table, Mapping):
        return None
    entry = table.get(slot_id)
    if not isinstance(entry, Mapping):
        return None
    raw = entry.get("value")
    if not isinstance(raw, str):
        return None
    try:
        value = Decimal(raw)
    except (InvalidOperation, ValueError):
        return None
    return value if value.is_finite() else None


def _resolve_digits(raw: Any) -> int | None:
    """校验 `digits`。缺省 = 2（契约 §14.1 的示例形态）。非法 ⇒ `None`。"""
    if raw is None:
        return 2
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    if not (MIN_DIGITS <= raw <= MAX_DIGITS):
        return None
    return raw


def format_calc_result(value: Decimal | None, digits: int = 2) -> str | None:
    """把 `eval_calc` 的结果格式化成**定长小数位**字符串（供替换/核对）。

    `None` ⇒ `None`（"判不了"不得被格式化成一个数字 —— 那正是 R-89 要防的）。
    """
    if value is None:
        return None
    quantum = Decimal(1).scaleb(-digits)
    return str(value.quantize(quantum, rounding=ROUND_HALF_UP))


# ---------------------------------------------------------------------------
# 槽位序列化：JSON 对象 → 文本形态（§14.8）
# ---------------------------------------------------------------------------

#: 文本形态槽位的正则（§14.8 文法）：
#: `{num: id}` | `{calc: op(id, id, ...)}` | `{calc: op(id, id), digits: int}`
#:
#: ⚠️ 这个正则**同时是写入器替换的判据**（pptx-smith 用它扫产物文本）。
#: 两处若各写一份，会出现"宿主序列化出的形态写入器认不出"的静默错配（R-50 同族）。
#:
#: ## ★`op` 是**枚举**，不再是 `[a-z]+`（Lead 派单收紧，model-smith 实测发现）
#:
#: 原写法 `[a-z]+` 比 §14.8 声明的文法**宽**，实测能穿过：
#:
#:     parse_slot_text("{calc:foo(n1)}")             → op='foo'   ← 未知算子
#: collect_calcs("{calc:foo(n1)}")                   → {'k1': {...}} ← 进了 calcs 表
#:
#: 后果：`calcs` 里出现 `eval_calc` 算不了的算子 ⇒ 门禁复算时抛 `KeyError`
#: ⇒ 那条被判"无法复算" ⇒ **表核对静默降级**。故收成枚举，与
#: `model.schema.CALC_OPS` / `model.schema.SLOT_TEXT_RE` 同等严格
#: （`tests/test_model_slot.py::test_model_never_accepts_what_the_collector_rejects`
#: 钉住 `model ⊆ orch` 这个单向不变式）。
#:
#: ## ★★`digits` **刻意不**在正则里限位数 —— 实测会造出**反向**漂移
#:
#: 直觉做法是把 `digits` 写成 `[0-9]{1,2}|10`（或 `\d{1,2}`）。**那样是错的**，
#: 实测（本机，model-smith 的 pydantic 会做类型强制转换）：
#:
#:     model.parse_slot("{calc:sum(n1),digits:007}")  → 收，digits=7   （前导零）
#:     model.parse_slot("{calc:sum(n1),digits:٠٠٧}")  → 收，digits=7   （unicode 数字）
#:
#: 而 `[0-9]{1,2}` **拒**这两种（`007` 是 3 个字符；`٠٠٧` 不是 ASCII 数字）
#: ⇒ 变成「模型收、编排层拒」⇒ **违反 `model ⊆ orch`**（模型会产出宿主收集不到的
#: 表达式 ⇒ `calcs` 恒空 ⇒ 门禁安静地"独立复算 0 个值"）。
#: **这正是收紧动作本身最可能引入的新缺陷。**
#:
#: ⇒ 判据分两段：**正则负责"形态"**（`digits` 仍是 `\d+`，故 unicode 数字与前导零
#: 都能进），**范围检查在 `parse_slot_text()` 里用 `int()` 之后做**（`007`→7、
#: `٠٠٧`→7，落在 `[MIN_DIGITS, MAX_DIGITS]` 内则收）。这样与 model 层**逐例对齐**。
SLOT_TEXT_RE = re.compile(
    r"\{\s*(?:num\s*:\s*(?P<num>[A-Za-z_][A-Za-z0-9_]*)\s*"
    r"|calc\s*:\s*(?P<op>sum|avg|pct|diff)\s*\(\s*(?P<ids>[A-Za-z_][A-Za-z0-9_]*"
    r"(?:\s*,\s*[A-Za-z_][A-Za-z0-9_]*)*)\s*\)\s*"
    r"(?:,\s*digits\s*:\s*(?P<digits>\d+)\s*)?)\}"
)


#: 槽位 id 的形态（与 `SLOT_TEXT_RE` 一致）。
_ID_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def render_slot(slot: Any) -> str:
    """把**模型层产出的 JSON 槽位对象**序列化成**文本形态**（§14.8）。

    ## 为什么必须有这一层

    §14.8 冻结："进 pptx_writer 的是**文本形态**槽位，不是 JSON 对象"。
    模型层 schema 里的 `{"num": "n3"}` 是**内部表示**，必须先被序列化。
    **这一步归编排层**（本模块），因为：
    * 产物层（pptx_writer）只做**纯文本替换**，它不该理解 JSON 结构；
    * 模型层不 import 编排层（源码扫描禁止），故它也不能自己调这里。

    ## 形态（与 `SLOT_TEXT_RE` 严格互逆）

    ```python
    render_slot({"num": "n3"})                                      # '{num:n3}'
    render_slot({"calc": {"op": "sum", "of": ["n1","n2"], "digits": 2}})
    # '{calc:sum(n1,n2),digits:2}'
    render_slot({"calc": {"op": "avg", "of": ["n1"]}})               # '{calc:avg(n1)}'
    ```

    ## 不是槽位 ⇒ 返回空串（不是抛异常）

    `slot` 为 `None` / 非 Mapping / 两个键都没有 ⇒ 返回 `""`。
    调用方据此**原样保留**原文本（例如请求里合法的年份字面量）。
    ⚠️ **不返回原文的占位符**：让"不是槽位"与"是槽位"在文本上可区分 ——
    否则一个拼错的槽位会被静默当成普通文本留在产物里（那是 fail-open）。
    真正的非法槽位（形态对但引用不存在的 id）由 `eval_calc` 抛 `KeyError` 抓。
    """
    if not isinstance(slot, Mapping):
        return ""
    if "num" in slot:
        num = slot["num"]
        if not isinstance(num, str) or not _ID_RE.fullmatch(num):
            return ""
        return f"{{num:{num}}}"
    calc = slot.get("calc")
    if not isinstance(calc, Mapping):
        return ""
    op = calc.get("op")
    of = calc.get("of")
    if not isinstance(op, str) or op not in CALC_OPS:
        return ""
    if isinstance(of, (str, bytes)) or not isinstance(of, Sequence) or not of:
        return ""
    ids: list[str] = []
    for slot_id in of:
        if not isinstance(slot_id, str) or not _ID_RE.fullmatch(slot_id):
            return ""
        ids.append(slot_id)
    text = f"{{calc:{op}({','.join(ids)})"
    digits = calc.get("digits")
    if digits is not None:
        if isinstance(digits, bool) or not isinstance(digits, int):
            return ""
        if not (MIN_DIGITS <= digits <= MAX_DIGITS):
            return ""
        text += f",digits:{digits}"
    return text + "}"


def parse_slot_text(text: str) -> dict[str, Any] | None:
    """文本形态 → 结构化槽位（`render_slot` 的逆）。不是槽位 ⇒ `None`。

    ★**测试与写入器共用的逆函数**：有了它才能断言
    "序列化 → 反序列化"是恒等的（往返测试），而不是只测单向输出。

    ## ★收口在这里而不是正则里（`digits` 范围）

    `SLOT_TEXT_RE` 的 `op` 组已是枚举（正则收口），但 `digits` 的范围**必须**
    在 `int()` 之后判 —— 因为 model 层接受 `digits:007` / `digits:٠٠٧`
    （pydantic 强制转换 ⇒ 7），若在正则里限位数就会造出"模型收、编排层拒"
    的反向漂移（详见 `SLOT_TEXT_RE` 的注释）。

    越界（`digits:99` / `digits:11`）⇒ 返回 `None`（**不是**抛异常）：
    与 model 层 `parse_slot()` 的"不是合法槽位 ⇒ `None`"语义**逐例对齐**，
    也让 `collect_calcs()` 自然把它排除在 `calcs` 之外。
    """
    match = SLOT_TEXT_RE.fullmatch(text.strip())
    if match is None:
        return None
    if match.group("num") is not None:
        return {"num": match.group("num")}
    calc: dict[str, Any] = {
        "op": match.group("op"),
        "of": [part.strip() for part in match.group("ids").split(",")],
    }
    digits = match.group("digits")
    if digits is not None:
        try:
            value = int(digits)
        except ValueError:
            # `\d+` 匹配 unicode 数字，但 `int()` 理论上仍可能拒某些形态
            return None
        if not (MIN_DIGITS <= value <= MAX_DIGITS):
            return None
        calc["digits"] = value
    return {"calc": calc}


def render_slots_in_text(text: str, table: Mapping[str, Any]) -> str:
    """把一段文本里**所有** calc 槽位替换成**宿主算出的数值**。

    `{num:id}` 替换成该 id 的 `display`（照抄材料原文形态）；
    `{calc:...}` 替换成 `eval_calc` 的结果（按 `digits` 量化）。

    ## ★判不了（`eval_calc` 返回 `None`）时**保持槽位文本原样**

    刻意**不**替换成 `""` 或 `0`：那会让"没算出来"看起来像一个正常数字
    （R-89 / fail-open）。保持原样 ⇒ 产物里留着 `{calc:pct(n1,n2)}`，
    门禁与人工都能一眼看出"这个数没算出来"，且 `provenance` 会判它不可溯源 ⇒ fail。

    ## 引用不存在的 id ⇒ `KeyError` 冒泡（§14.8 响亮失败）

    不在这里吞掉 —— 由调用方（dispatch）转成条目级失败。
    """
    def _replace(match: "re.Match[str]") -> str:
        raw = match.group(0)
        slot = parse_slot_text(raw)
        if slot is None:
            return raw
        if "num" in slot:
            entry = table.get(slot["num"]) if isinstance(table, Mapping) else None
            if isinstance(entry, Mapping) and isinstance(entry.get("display"), str):
                return entry["display"]
            return raw  # 判不了 ⇒ 留原样（见 docstring）
        calc = slot["calc"]
        value = eval_calc(calc["op"], calc["of"], calc.get("digits"), table)
        if value is None:
            return raw  # 判不了 ⇒ 留原样
        digits = calc.get("digits")
        return str(value) if digits is None else format_calc_result(value, digits)

    return SLOT_TEXT_RE.sub(_replace, text)


# ---------------------------------------------------------------------------
# `calcs` 收集（Lead 裁定 2026-10-15：模型产 calc 槽位 → dispatch 收集落盘）
# ---------------------------------------------------------------------------


def collect_calcs(text: str) -> dict[str, dict[str, Any]]:
    """从文本里收集**所有** calc 槽位，按 §14.8 形态返回 `{"k1": {...}, ...}`。

    ## 为什么需要它（R-123 的前提）

    门禁要**独立复算**派生值（C 桶 150 条 / 82% 的解法），而复算需要知道
    "产物里那个数本该等于什么"。那个"本该"就是 calc 表达式。
    ⇒ 表里必须同时落盘 `slots`（材料值）与 `calcs`（派生表达式）。
    没有 `calcs`，`_recompute_calcs()` 无输入 ⇒ **派生值复算整条是死的**
    （实测：E2E 报告里 `独立复算 0 个 calc 值`）。

    ## 编号规则：`k1`、`k2`… 按**首次出现顺序**，重复表达式**复用同一编号**

    ★为什么重复要复用（与 `build_number_table` 对重复值给不同 ID 的做法**相反**）：

    * 表里 `n1`/`n2` 是**不同的位置**（材料里两处提到 `412`），位置本身有意义；
    * 但 `calcs` 是**表达式**，`{calc:sum(n1,n2)}` 出现两次表达的是**同一件事**。
      给它两个编号（`k1`/`k2`）会让门禁复算两遍同一个值 —— 无害但冗余；
      而**危害在于**：门禁若按"每条 calc 都要在产物里找到对应数字"来判，
      重复编号会要求产物里出现两次该值，从而**误判 fail**。
    ⇒ 去重（按表达式规范化后的键），让"几条不同的派生值"成为可数的事实。

    ## 只收集**形态合法**的 calc；`{num:...}` 与普通文本忽略

    `{num:n3}` 是**引用**（值已在 `slots` 里），不是派生值 ⇒ 不进 `calcs`。
    非法形态（未知 op / 空 `of`）由 `parse_slot_text` 过滤掉 ——
    **不在这里报错**：`calcs` 是"表里有什么"的登记，不是校验器
    （校验归 model 层 runtime，Lead 裁定 2 明确划界）。
    """
    calcs: dict[str, dict[str, Any]] = {}
    seen: dict[str, str] = {}  # 规范化表达式 → 已分配的 calc id（去重）
    for match in SLOT_TEXT_RE.finditer(text):
        slot = parse_slot_text(match.group(0))
        if slot is None or "calc" not in slot:
            continue
        calc = slot["calc"]
        key = json.dumps(calc, sort_keys=True, ensure_ascii=False)
        if key in seen:
            continue
        calc_id = f"k{len(calcs) + 1}"
        seen[key] = calc_id
        calcs[calc_id] = calc
    return calcs


def build_table_document(
    table: NumberTable, calcs: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """把 `slots` 与 `calcs` 包成 `number-table.json` 的落盘形态（§14.8 / §14.9.1）。

    ```jsonc
    {
      "slots": {"n1": {"value": "86.40", "display": "86.40万元", "origin": "materials"}},
      "calcs": {"k1": {"op": "sum", "of": ["n1","n2"], "digits": 2}}
    }
    ```

    ⚠️⚠️ **这个包装不得直喂 `eval_calc`**（§14.9.1）：`eval_calc` 的第 4 参是
    **扁平 slots map**。把包装传进去 ⇒ `of` 里每个 id 都查不到 ⇒ 全 `KeyError`
    ⇒ 门禁把每条 calc 判成"无法复算" ⇒ 表核对**静默失效**成 `not_checked`。
    **那不会报错，最危险。** 调用方必须显式传 `doc["slots"]`。

    `calcs` 缺省为空对象（不是 `None`）：§14.9.1 要求"有表但表是空的"与
    "没有表"在报告里**可区分**（R-89）。
    """
    return {"slots": dict(table), "calcs": dict(calcs or {})}


def read_number_table_document(path: Any) -> dict[str, Any] | None:
    """读回 `number-table.json`（`None` = 文件不存在/读不动/JSON 坏）。

    ★判据是"**读不到**"而不是"读到空的就报错"：表是**增强**，
    读不回来时应退回"无表"路径（§14.5 向后兼容），而不是让整轮失败。
    ⚠️ 但"读到了、形态不认识"**必须**让调用方 fail-closed（不是这里判）——
    这里只负责"能不能拿到一个 dict"。
    """
    try:
        raw = Path(path).read_text(encoding="utf-8")
        doc = json.loads(raw)
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def write_table_document(
    output_dir: Any, table: NumberTable, calcs: Mapping[str, Any] | None = None
) -> Path | None:
    """把 `{slots, calcs}` 落盘到 `output/number-table.json`（§14.8 形态）。

    空表**不落盘**（同 `write_number_table()`：§14.5"无表 ⇒ 行为与现状完全一致"）。
    ⚠️ 但**有 slots 无 calcs** 要落盘 —— 那正是"这次带表了，只是没有派生值"，
    门禁据此留痕（R-89）。
    """
    if not table and not calcs:
        return None
    path = Path(output_dir) / NUMBER_TABLE_FILENAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = build_table_document(table, calcs)
        path.write_text(
            json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
            encoding="utf-8",
        )
    except OSError:
        return None
    return path


def collect_calcs_from_content(content: Any) -> dict[str, dict[str, Any]]:
    """从**模型层产出的内容对象**里收集 calc 槽位（Lead 裁定 2：dispatch 收集落盘）。

    ## ★为什么是"走结构"而不是"扫文本"（两处都做，但入口不同）

    模型层产出的内容对象里，calc 槽位可能是：
    * **JSON 对象**（schema 内部表示）：`{"calc": {"op": "sum", "of": ["n1","n2"]}}`
    * **文本形态**（已序列化）：`"{calc:sum(n1,n2),digits:2}"`

    两者都要收 —— 但**判据只有一套**：任何候选都先经
    `render_slot()` → `parse_slot_text()` 往返规范化。
    `render_slot` 是形态的**唯一权威**（§14.8 归我），故这里**不是第二套解析器**
    （R-50）：非法形态被 `render_slot` 拒 ⇒ 不进 `calcs`，我不另写一套校验规则。

    ## 遍历策略：递归走 Mapping / Sequence，深度与宽度都有上限

    上限（`_MAX_WALK_DEPTH` / `_MAX_WALK_NODES`）是**防御性的**：
    模型输出理论上可能极深或极大，而本函数在**每条产物**上跑一次。
    超限 ⇒ 停止遍历（已收的保留），**不报错** —— 少收几条 calc 只会让门禁
    多判 `not_checked`（偏严方向），不会让产物假绿。

    ## 收集失败不得打断管线

    本函数**不抛异常**（`render_slot` 内部已把所有非法形态收敛为空串）。
    调用方无须 try/except，但也不该假定"收到的一定完整"。
    """
    calcs: dict[str, dict[str, Any]] = {}
    seen: dict[str, str] = {}
    # ★FIFO（`deque` + `popleft`）而**不是**栈：编号 `k1/k2/...` 必须按
    # **首次出现的自然顺序**。用 LIFO 栈时，兄弟节点的访问顺序会反转 ⇒
    # 同一个输入两次跑得到不同的 `k` 编号 ⇒ 报告不可复现、测试会飘。
    queue: deque[tuple[Any, int]] = deque([(content, 0)])
    nodes = 0
    while queue:
        node, depth = queue.popleft()
        nodes += 1
        if nodes > _MAX_WALK_NODES or depth > _MAX_WALK_DEPTH:
            break
        if isinstance(node, Mapping):
            _absorb_slot(node, calcs, seen)
            queue.extend((value, depth + 1) for value in node.values())
        elif isinstance(node, Sequence) and not isinstance(node, (str, bytes)):
            queue.extend((value, depth + 1) for value in node)
        elif isinstance(node, str):
            # 文本形态（已序列化的槽位）—— 同一个 `SLOT_TEXT_RE` 判据
            # ★先修复模型写坏的方言（`>=n1` → `{num:n1}`）：不修的话
            #   ① calcs 收不到任何派生表达式（实测「独立复算 0 个 calc 值」）；
            #   ② 产物里的合计值因此「无出处」，provenance 判 fail。
            #   修的是**我们自己的槽位语法**，不是内容（详见 artifacts/slots.py）。
            node = _repair_mangled(node)
            for match in SLOT_TEXT_RE.finditer(node):
                slot = parse_slot_text(match.group(0))
                if slot is not None and "calc" in slot:
                    _absorb_calc(slot["calc"], calcs, seen)
    return calcs


def _repair_mangled(text: str) -> str:
    """把 `>=n1` / `>=calc:...` 修回合法槽位文法；延迟 import 避免循环依赖。"""
    try:
        from bonsai_office.artifacts.slots import repair_mangled_slots

        return repair_mangled_slots(text)
    except Exception:  # pragma: no cover - 修复失败不影响主链（原文保持）
        return text


def _absorb_slot(
    node: Mapping[str, Any],
    calcs: dict[str, dict[str, Any]],
    seen: dict[str, str],
) -> None:
    """节点**本身**是不是一个槽位对象？是则吸收（否则什么都不做）。"""
    if "calc" in node:
        slot = parse_slot_text(render_slot({"calc": node["calc"]}))
        if slot is not None:
            _absorb_calc(slot["calc"], calcs, seen)


def _absorb_calc(
    calc: Mapping[str, Any],
    calcs: dict[str, dict[str, Any]],
    seen: dict[str, str],
) -> None:
    """把一个（已规范化的）calc 表达式登记进 `calcs`，重复表达式复用编号。"""
    key = json.dumps(calc, sort_keys=True, ensure_ascii=False)
    if key in seen:
        return
    seen[key] = f"k{len(calcs) + 1}"
    calcs[seen[key]] = dict(calc)


#: 遍历上限（见 `collect_calcs_from_content` 的说明）。
_MAX_WALK_DEPTH = 12
_MAX_WALK_NODES = 20_000
