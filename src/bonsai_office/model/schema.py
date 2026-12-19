"""模型输出的结构化契约（T012）—— `contracts/model-output.schema.json` 的 pydantic 镜像。

## 这个文件的唯一职责

把 `specs/001-office-agent/contracts/model-output.schema.json` **逐字段翻译**成
pydantic 模型。它是「模型层 → 产物层」的接口定义，**不得自由发挥字段名**：
契约就是接口，改了这里等于改了层间协议。

字段对应关系（契约 `$defs` → 本模块类）：

| 契约 | 本模块 |
|---|---|
| `ModelOutput` | `ModelOutput` |
| `Item` | `Item` |
| `Block`（`oneOf` 6 种） | `Block`（`type` 判别联合） |
| `HeadingBlock` / `ParagraphBlock` / `BulletsBlock` | 同名 |
| `TableBlock` / `ChartBlock` / `SlideBlock` | 同名 |
| 内联的 `series` 对象（`ChartBlock.series.items`） | `ChartSeries` |

## 三个刻意的严格性选择（都为了让实现与契约**逐条等价**）

1. **`extra="forbid"`** —— 对应契约每层的 `"additionalProperties": false`。
   模型多吐一个字段即校验失败，**不静默丢弃**（宪法 6.3：不得静默截断）。
2. **`type` 用判别联合（discriminated union）** —— 对应契约 `Block` 的 `oneOf`。
   判别键就是契约里每个块的 `"type": {"const": ...}`，未知 `type` 直接拒绝。
3. **数字用 `BeforeValidator` 而不是 pydantic `strict`** —— 因为 JSON Schema 的
   `integer` 定义是「**数学整数**」，即 `1.0` **是**合法整数，而 pydantic `strict`
   会把 `1.0` 拒掉。反过来 JSON Schema 的 `number` 接受 `1`（整数是数字），
   而 pydantic `strict` 的 `float` 会拒掉 `1`。两者都必须按**契约**而非按
   pydantic 默认偏好来判，见 `JsonInt` / `JsonNumber`。

   **布尔值不是数字**：JSON Schema 里 `true` 既不是 `integer` 也不是 `number`，
   故两个校验器都显式拒绝 `bool`（Python 里 `isinstance(True, int)` 为真，是个陷阱）。

   另拒 `NaN` / `Infinity`：它们不是合法 JSON，但 `json.loads` 默认会接受。

## 为什么在此处就拦，而不是留给门禁

门禁（`gates/`）判的是**产物质量**（占位符、溯源、重复度）。本模块判的是
**结构合法性**——模型有没有按协议说话。两者不可互相替代：结构都不对的输出，
拿去跑门禁只会得到「未检查」，而宪法 6.5 要求未检查不得视为通过。

## 与 `artifacts/content.py` 的分工

本模块只做**校验**，不做归一化。归一化成写入器视图是 `content.py` 的职责
（见该模块 docstring）。本模块**不 import** `artifacts/`，保持依赖单向
（宪法 6.2：模型层不得依赖产物层）。
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Iterator, Literal, Union

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    model_validator,
)

__all__ = [
    "ModelOutput",
    "Item",
    "Block",
    "HeadingBlock",
    "ParagraphBlock",
    "BulletsBlock",
    "TableBlock",
    "TotalRowSpec",
    "ChartBlock",
    "ChartSeries",
    "SlideBlock",
    "SchemaContractError",
    "loads_model_output",
    "validate_model_output",
    "BLOCK_TYPES",
    # ---- 数字槽位（§14.8 / §14.9.6，task-69）----
    "NumericSlot",
    "NumericCalc",
    "CALC_OPS",
    "MIN_DIGITS",
    "MAX_DIGITS",
    "SLOT_TEXT_RE",
    "render_slot",
    "parse_slot",
    "slot_marker_error",
    "slot_references",
    "unknown_slot_ids",
    "check_slots",
    "iter_texts",
]


class SchemaContractError(ValueError):
    """模型输出**不符合** `model-output.schema.json`。

    调用方（`runtime.py`）据此决定「重试一次」还是「显式失败」。
    本异常**必须向上传播**——契约明确禁止用正则从自由文本抽取兜底。
    """


# ---------------------------------------------------------------------------
# 契约等价的标量类型
# ---------------------------------------------------------------------------


def _reject_bool(value: Any, kind: str) -> None:
    """JSON 里布尔不是数字。Python 的 `bool` 是 `int` 子类，必须显式挡掉。"""
    if isinstance(value, bool):
        raise ValueError(f"布尔值不是合法 JSON {kind}")


def _json_number(value: Any) -> float:
    """对应契约 `"type": "number"`：接受 JSON 数字（含整数写法），拒绝字符串与布尔。"""
    _reject_bool(value, "number")
    if isinstance(value, int):
        return float(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("NaN / Infinity 不是合法 JSON 数字")
        return value
    raise ValueError(f"必须是 JSON 数字，收到 {type(value).__name__}")


def _json_int(value: Any) -> int:
    """对应契约 `"type": "integer"`：JSON Schema 认 `1.0` 为整数，故此处也认。"""
    _reject_bool(value, "integer")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("NaN / Infinity 不是合法 JSON 整数")
        if not value.is_integer():
            raise ValueError(f"{value} 不是整数")
        return int(value)
    raise ValueError(f"必须是 JSON 整数，收到 {type(value).__name__}")


#: 契约意义上的 JSON 数字 / 整数。
JsonNumber = Annotated[float, BeforeValidator(_json_number)]
JsonInt = Annotated[int, BeforeValidator(_json_int)]

#: 所有契约对象都带 `"additionalProperties": false`。
_STRICT = ConfigDict(extra="forbid")


class _ContractModel(BaseModel):
    """契约模型的公共基类：`additionalProperties: false` 的唯一落点。

    ⚠️ 刻意**不设** `strict=True`：严格性由上面的 `JsonNumber` / `JsonInt`
    显式表达，以便与 JSON Schema 的语义逐条对齐（见模块 docstring 第 3 条）。
    """

    model_config = _STRICT


# ---------------------------------------------------------------------------
# 数字槽位（plan §14.8 冻结文法 / §14.9.6，task-69）
# ---------------------------------------------------------------------------
#
# ## 为什么要槽位（不是让模型自由写数字）
#
# plan §14.1 的不变式：**模型输出里不允许出现自由数字字面量**。实测 182 个
# 不可溯源数字里 82%（150 条）是「模型自己算的派生值」——模型算术不可靠
# （R-93：`Σ比值/3` 与 `Σ分子/Σ分母` 在**已舍入**数据上差 0.0028）。
# ⇒ 模型只准**引用**材料里的数字（`{num:n3}`）或**声明**一个派生表达式
# （`{calc:sum(n1,n2),digits:2}`），**值由宿主算**（`numbers.eval_calc`）。
#
# ## 文法（§14.8，唯一真相源）
#
#     slot := "{num:" id "}"
#           | "{calc:" op "(" id ("," id)* ")" ("," "digits" ":" int)? "}"
#     op   := "sum" | "avg" | "pct" | "diff"
#     id   := [A-Za-z_][A-Za-z0-9_]*
#
# ⚠️ **JSON 形态是本模块的内部表示**，进写入器的是**文本形态**（§14.8）。
# 两者由本模块的 `render_slot` / `parse_slot` 一对一互转（往返恒等有测试钉住）。
#
# ## ⚠️ 与本文件其余部分的**刻意不同**：这里的严格性是【模型层】的
#
# **契约 `$defs` 里没有 `NumericSlot`，这是 Lead 的裁定（2026-10-15），不是遗漏。**
#
# 裁定理由（字段形态 = **文本形态**，维持 §14.8）：进写入器的是文本形态槽位，
# 而契约**表达不了文本形态** —— GBNF 编译器不支持 `pattern` 关键字
# （实测：落入 `unknown` ⇒ `UnsupportedSchemaError`）。硬往 `$defs` 里放一个
# 槽位对象定义，就是放一个**管不住真实产出**的装饰。
#
# ⇒ 本轮的严格性由 pydantic + 文本扫描承担（见 `check_slots`）。
#
# ## 两个**互相独立**的缺陷（本轮已实测确认修复状态）
#
# ① **契约条目若不被引用则不可达**（R-52）：只往 `$defs` 加一个**没人 `$ref`**
#    的条目，编译出的 GBNF **字节完全相同**（实测 12,728 字符）—— 它不约束任何东西。
#    ⚠️ **本轮契约里没有 `NumericSlot`（见上），故 ① 当前不适用**；
#    但它是一条**必须继续遵守的纪律**：将来要放槽位定义，**必须让它真的被 `$ref` 到**。
#
# ② **审计曾报假 `enforced`**（R-116）—— ★**gate-smith 已修复**（本轮实测）：
#    字段改名为 `compiled_in`（`enforced` 保留为兼容别名），
#    可达性判据改为**从根出发 + `$ref` 传递闭包**。
#    复现验证：往 `$defs` 加一个没人 `$ref` 的 `NumericSlot`，
#    `compiled_in` **不再新增任何关键字**（14 → 14）⇒ 假 enforced 消失。
#
# ⚠️ **不要把 ① 说成 ②**：① 是"约束不到产出"，② 是"审计以为约束到了"。
# 修 ① 靠"让条目真的被引用"，修 ② 靠"让审计从根算可达性"——
# 两件事的修复面完全不同。Lead 的裁定是：**先修审计（②），契约后补**，
# 现在 ② 已修完，契约补入的前提条件**已具备**（但仍需字段形态裁定，见上）。

#: 合法算子（§14.8 的 `op`）。**与 `numbers.CALC_OPS` 必须一致** ——
#: 由 `tests/test_model_slot.py` 的对接测试钉住（R-79：不钉就会静默漂移）。
CALC_OPS: tuple[str, ...] = ("sum", "avg", "pct", "diff")

#: `digits` 的闭区间（§14.8 的 `int`；上界来自 `numbers.MAX_DIGITS`）。
MIN_DIGITS = 0
MAX_DIGITS = 10

#: 槽位 id 的形态（§14.8 的 `id`）。
_SLOT_ID_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

#: 文本形态槽位的完整正则（§14.8 文法）。
#:
#: ⚠️ **刻意与 `orchestration/numbers.py::SLOT_TEXT_RE` 各写一份，但用测试钉死**：
#: 模型层**不得** import 编排层（宪法 6.2 / `test_model_layer_does_not_import_upper_layers`），
#: 所以物理上无法共用一份。R-50 的教训是「两份实现会静默漂移」⇒ 用
#: `tests/test_model_slot.py` 的双向语料断言把两者钉在一起。
#: **推荐后续**（需 orch-smith 改他的文件）：让他 import 本模块，彻底消掉重复。
SLOT_TEXT_RE = re.compile(
    r"\{\s*(?:num\s*:\s*(?P<num>[A-Za-z_][A-Za-z0-9_]*)\s*"
    r"|calc\s*:\s*(?P<op>[a-z]+)\s*\(\s*(?P<ids>[A-Za-z_][A-Za-z0-9_]*"
    r"(?:\s*,\s*[A-Za-z_][A-Za-z0-9_]*)*)\s*\)\s*"
    r"(?:,\s*digits\s*:\s*(?P<digits>\d+)\s*)?)\}"
)

#: 「看起来想写槽位」的开头。用于把**拼错的槽位**与**普通文本**分开。
#:
#: ★判据是「`{` 后紧跟 `num`/`calc` 关键字」，不是「文本里有花括号」——
#: 后者会误伤合法散文（例如产物里写「占比{约}三成」）。见 `slot_marker_error`。
_SLOT_MARKER_START_RE = re.compile(r"\{\s*(?:num|calc)\b")


class NumericCalc(_ContractModel):
    """`{"op": ..., "of": [...], "digits": ...}` —— **派生值表达式**（§14.8）。

    ⚠️ `of` 是**槽位 id 的引用列表**，不是数值列表 —— 值由宿主从材料表里取。
    这样「模型引用了材料里不存在的东西」当场可见（`unknown_id`），
    而不是变成一次静默的算错。
    """

    op: Literal["sum", "avg", "pct", "diff"]
    of: Annotated[list[str], Field(min_length=1)]
    #: 量化位数。`None` = **不量化**（宿主原样返回 `Decimal`，§14.8）。
    digits: Annotated[JsonInt, Field(ge=MIN_DIGITS, le=MAX_DIGITS)] | None = None

    @model_validator(mode="after")
    def _ids_are_well_formed(self) -> "NumericCalc":
        for slot_id in self.of:
            if not _SLOT_ID_RE.fullmatch(slot_id):
                raise ValueError(f"槽位 id {slot_id!r} 不符合 §14.8 的 id 文法")
        return self


class NumericSlot(_ContractModel):
    """**恰好一个**数字槽位：`{"num": id}` 或 `{"calc": {...}}`（§14.8）。

    ## 为什么两个字段都可选、却必须恰好填一个

    契约把它表达成 `oneOf [{num}, {calc}]`（互斥且穷尽）。pydantic 侧用
    「两个都可选 + `model_validator` 断言恰好一个」表达同一件事 ——
    这与 `Block` 用判别联合的理由相同（见模块 docstring 第 2 条）：
    **必须拒绝「两个都填」和「两个都不填」**，不能靠"取第一个非空"兜底
    （那会把模型的结构性错误静默当成合法输出）。

    ⚠️ `calc` 是**一等成员**，不是可选装饰（§14.9.6 硬要求①）：
    C 桶 150 条不可溯源数字全靠它 —— 模型**主动**用
    `{calc:sum(n1,n2),digits:2}` 声明「这里要一个合计」，宿主才算得出。
    若模型不写它，宿主**没有**别的来源能知道"这个位置本该是合计"。
    """

    num: str | None = None
    calc: NumericCalc | None = None

    @model_validator(mode="after")
    def _exactly_one_variant(self) -> "NumericSlot":
        filled = [name for name in ("num", "calc") if getattr(self, name) is not None]
        if len(filled) != 1:
            raise ValueError(
                f"NumericSlot 必须恰好填 num / calc 之一，实填 {filled or '一个都没有'}"
                "（§14.8 的 oneOf：两个都填或都不填都是结构错误，不得静默取其一）"
            )
        if self.num is not None and not _SLOT_ID_RE.fullmatch(self.num):
            raise ValueError(f"槽位 id {self.num!r} 不符合 §14.8 的 id 文法")
        return self


def render_slot(slot: Any) -> str:
    """JSON 槽位对象 → **文本形态**（§14.8）。与 `parse_slot` 严格互逆。

    ## 为什么由**模型层**提供（§14.9.6 裁定）

    JSON 形态是模型层的内部表示 ⇒ **序列化归模型层**。编排层（dispatch 的
    `collect_calcs_from_content`）拿到模型原始产出后直接复用本函数，
    避免"宿主序列化出的形态、收集器认不出"的静默错配（R-50）。

    ## 与 `numbers.render_slot` 的**判据差异**（如实记录）

    `numbers.render_slot` 对非法输入返回 `""`（它要回答"是不是槽位"，
    调用方据此原样保留文本）。本函数**抛 `SchemaContractError`** ——
    模型层的职责是**判定合法性**，静默返回 `""` 会让一个拼错的槽位
    被当成普通文本留在产物里（fail-open，宪法 6.5）。
    ⇒ 两者在**合法**输入上必须逐字节一致（有对接测试钉住）；
    非法输入上**刻意**不同，差异本身就是本函数的价值。

    Raises:
        SchemaContractError: 不是合法槽位（未知算子 / 空 `of` / 非法 id /
            `digits` 越界 / 两个变体都填或都不填）。
    """
    if isinstance(slot, NumericSlot):
        model = slot
    else:
        try:
            model = NumericSlot.model_validate(slot)
        except ValidationError as exc:
            raise SchemaContractError(f"不是合法槽位，无法序列化：{exc}") from exc

    if model.num is not None:
        return f"{{num:{model.num}}}"
    calc = model.calc
    assert calc is not None  # `_exactly_one_variant` 已保证
    text = f"{{calc:{calc.op}({','.join(calc.of)})"
    if calc.digits is not None:
        text += f",digits:{calc.digits}"
    return text + "}"


def parse_slot(text: str) -> NumericSlot | None:
    r"""文本形态 → `NumericSlot`。**不是合法槽位 ⇒ `None`**（不抛异常）。

    ## 为什么「不是槽位」返回 `None` 而不是报错

    本函数要回答的问题是**「这段文本是一个槽位吗」** —— 答案可以是"不是"
    （普通散文、年份字面量都是合法的非槽位文本）。"想写槽位但写错了"
    是**另一个**问题，由 `slot_marker_error` 回答（它才知道该报错）。

    ## ★与 `numbers.parse_slot_text` 的判定关系（2026-10-16 Lead 亲核复写）

    历史注释曾声称"本函数严格性高于 numbers（numbers 的 op 是 `[a-z]+`，
    非法 op/digits 能穿进 calcs 表）"——**该声称今日已假**（R-79：numbers 侧
    收紧后没回来改这段）：`numbers.SLOT_TEXT_RE` 的 op 组实测已是
    `sum|avg|pct|diff`（numbers.py:398），`parse_slot_text("{calc:foo(n1)}")`
    返回 `None`。

    **今日实测的真实关系**：两处正则**字面**不一致——本函数的 op 组仍是
    `[a-z]+`（schema.py:235）、`numbers` 已是枚举——但**判定结果一致**：
    本函数正则只做"先接住"，真正的界在 pydantic 校验（`op` 走 `Literal`、
    `digits` 走 `ge/le`，:374 的 `except ValidationError` 兜掉）。

        numbers.parse_slot_text("{calc:foo(n1)}")          → None
        numbers.parse_slot_text("{calc:sum(n1),digits:99}") → None
        slot_marker_error("{calc:foo(n1)}")                → 槽位形态非法
        slot_marker_error("{calc:sum(n1),digits:99}")      → 槽位形态非法

    ⇒ "正则接受的比文法允许的宽"这道收口**已在两处各自成立**
    （本函数靠 pydantic，numbers 靠枚举正则 + pydantic）。S1 之后文法层
    在**解码阶段**就挡住同一批形态（op 越界 / digits 0..10 上界，实测）。
    ⚠️ 残余不一致（**一致性收益，非安全收益**，S3 可收）：本函数 op 组
    `[a-z]+` 单独使用会捕到非法算子（schema 内无"单独使用正则下结论"
    的路径，故今日无可观测差异）；digits 正则两侧均无上界，全靠 pydantic
    的 `le` 与 S1 文法层。
    """
    match = SLOT_TEXT_RE.fullmatch(text.strip())
    if match is None:
        return None
    try:
        if match.group("num") is not None:
            return NumericSlot(num=match.group("num"))
        calc: dict[str, Any] = {
            "op": match.group("op"),
            "of": [part.strip() for part in match.group("ids").split(",")],
        }
        digits = match.group("digits")
        if digits is not None:
            calc["digits"] = int(digits)
        return NumericSlot(calc=calc)
    except ValidationError:
        # 形态像槽位但**不合法**（未知算子 / 越界 digits）⇒ 不是槽位。
        return None


def slot_marker_error(text: str) -> str | None:
    """文本里有没有**想写槽位但写错了**的地方？有 ⇒ 返回原因，无 ⇒ `None`。

    ★判据：只认「`{` 后紧跟 `num`/`calc` 关键字」的开头，**不**认普通花括号。
    理由（R-55 防过度收紧）：产物正文里出现 `{` 完全可能是正常散文
    （「占比{约}三成」），把"有花括号"当违规会**误杀**。
    而 `{num` / `{calc` 开头**只可能是**槽位 —— 若不是合法槽位就是模型写错了。

    ⚠️ 这仍然是一种**近似**：若产物正文真要写「格式为 {num:id}」这种说明文字，
    会被判违规。当前可接受，因为：① 提示词明令禁止指令回声（`RULE_NO_ECHO`）；
    ② GBNF 已把结构限死，正文里出现该字样的概率极低。
    **如实留痕**：这是本设计的已知边界，不是"想清楚了它不可能发生"。
    """
    for marker in _SLOT_MARKER_START_RE.finditer(text):
        start = marker.start()
        end = text.find("}", start)
        if end < 0:
            return f"槽位标记未闭合：{text[start:start + 40]!r}"
        candidate = text[start : end + 1]
        if parse_slot(candidate) is None:
            return f"槽位形态非法：{candidate!r}"
    return None


def iter_texts(value: Any) -> Iterator[str]:
    """递归产出任意嵌套结构里的**所有字符串**（不含 Mapping 的键）。

    用于对模型产出做全量文本扫描（槽位合法性 / 未知 id）。只走
    `Mapping` / `Sequence` / `str`，深度与节点数都有上界 ——
    模型产出是**不受信输入**，不设上界会让一个病态深层嵌套把栈打爆。

    ★**pydantic 模型也接受**（`model_dump()` 后继续走）：
    `runtime` 传进来的正是 `loads_model_output()` 的 `ModelOutput` 对象，
    而它不是 `Mapping` —— 不处理它会让扫描**静默产出零个文本**，
    于是所有槽位校验都"通过"。那是 fail-open（R-116：装置与被测对象
    一起说同一个谎）。故这里显式处理，并且有测试钉住。
    """
    stack: list[tuple[Any, int]] = [(value, 0)]
    nodes = 0
    while stack:
        current, depth = stack.pop()
        nodes += 1
        if nodes > _MAX_SCAN_NODES or depth > _MAX_SCAN_DEPTH:
            raise SchemaContractError(
                f"模型产出嵌套过深/过大（深度>{_MAX_SCAN_DEPTH} 或 节点>{_MAX_SCAN_NODES}），"
                "拒绝扫描（fail-closed，不静默跳过校验）"
            )
        if isinstance(current, str):
            yield current
        elif isinstance(current, BaseModel):
            stack.append((current.model_dump(mode="json"), depth + 1))
        elif isinstance(current, Mapping):
            stack.extend((item, depth + 1) for item in current.values())
        elif isinstance(current, Sequence) and not isinstance(current, (bytes, bytearray)):
            stack.extend((item, depth + 1) for item in current)


#: 文本扫描的上界（与 `numbers.collect_calcs_from_content` 的同类守卫对齐）。
_MAX_SCAN_DEPTH = 12
_MAX_SCAN_NODES = 20_000


def slot_references(value: Any) -> list[tuple[str, NumericSlot]]:
    """产出里所有**合法**槽位：`[(原文, 槽位对象), ...]`（按出现顺序）。

    非法形态不在这里报错（由 `slot_marker_error` 负责），保证两个职责分开：
    「收集」与「判定」混在一起时，一个职责的 bug 会伪装成另一个职责的结论。
    """
    found: list[tuple[str, NumericSlot]] = []
    for text in iter_texts(value):
        for match in SLOT_TEXT_RE.finditer(text):
            slot = parse_slot(match.group(0))
            if slot is not None:
                found.append((match.group(0), slot))
    return found


def unknown_slot_ids(value: Any, valid_ids: Any) -> list[str]:
    """产出里引用了**不在数字表里**的 id ⇒ 返回它们（去重、保序）。

    ★这是「模型编造数字」的**结构性拦截**（§14.1）：编造的数字无处可写 ——
    它必须引用一个 id，而 id 由宿主按材料生成。引用不存在的 id ⇒ 拒绝重试。
    """
    known = set(valid_ids)
    missing: list[str] = []
    for _text, slot in slot_references(value):
        referenced = [slot.num] if slot.num is not None else list(slot.calc.of)
        for slot_id in referenced:
            if slot_id not in known and slot_id not in missing:
                missing.append(slot_id)
    return missing


def check_slots(value: Any, number_table: Any) -> list[str]:
    """校验产出里所有槽位。返回**问题清单**（空 = 通过）。

    两个独立判据，分开报（混在一起会让"形态错"与"引用错"互相掩盖）：

    1. **形态**：`{num`/`{calc` 开头的片段必须是合法槽位（`slot_marker_error`）。
    2. **引用**：槽位引用的每个 id 必须在数字表里（`unknown_slot_ids`）。

    ## ★旧格式（纯字面量）必须仍然合法

    本函数**只**在文本里出现槽位标记时才有话说。一段不含 `{num`/`{calc`
    的文本 ⇒ 零问题 ⇒ 通过。这是 Lead 明确要求的向后兼容：
    "旧格式（纯字面量文本）合法并存"。

    ⚠️ 刻意**不**要求"有表就必须用槽位"（那会让所有旧产物变非法，
    且与"纯字面量合法"直接矛盾）。防**过度收紧**（R-55）：本函数判的是
    "你写的东西**对不对**"，不是"你有没有用我推荐的东西"。

    ## 无表时

    `number_table` 为空 ⇒ 合法 id 集合为空 ⇒ **任何**槽位引用都是未知 id
    ⇒ 报错。这是对的（fail-closed）：没有表，宿主替换不出任何槽位，
    产物里会留下字面量 `{num:n1}` 这种东西。

    Args:
        value: 待校验的结构（`Item` 的 Mapping、`ModelOutput`、或任意嵌套结构）。
        number_table: §14.2 的数字表 `{id: {"value","display","origin"}}`。

    Returns:
        问题描述列表（中文，供回灌给模型的重试提示词直接用）。
    """
    problems: list[str] = []
    for text in iter_texts(value):
        marker_error = slot_marker_error(text)
        if marker_error is not None:
            problems.append(f"{marker_error}（原文片段：{text[:80]!r}）")
    valid_ids = set(number_table) if isinstance(number_table, Mapping) else set()
    missing = unknown_slot_ids(value, valid_ids)
    if missing:
        problems.append(
            f"槽位引用了数字表里不存在的 id：{missing}"
            + (f"；本次可用 id：{sorted(valid_ids)}" if valid_ids else "；本次**没有**数字表")
        )
    return problems


# ---------------------------------------------------------------------------
# 内容块（契约 $defs/Block 的 oneOf 六个分支）
# ---------------------------------------------------------------------------


class HeadingBlock(_ContractModel):
    """契约 `HeadingBlock`。"""

    type: Literal["heading"]
    text: Annotated[str, Field(min_length=1)]
    level: Annotated[JsonInt, Field(ge=1, le=6)]


class ParagraphBlock(_ContractModel):
    """契约 `ParagraphBlock`。`source_refs` 供溯源门禁核对。"""

    type: Literal["paragraph"]
    text: Annotated[str, Field(min_length=1)]
    source_refs: list[str] | None = None


class BulletsBlock(_ContractModel):
    """契约 `BulletsBlock`。"""

    type: Literal["bullets"]
    items: Annotated[list[Annotated[str, Field(min_length=1)]], Field(min_length=1)]


class TotalRowSpec(_ContractModel):
    """契约 `TotalRowSpec` —— 「合计列 ← 哪几列相加」的显式声明（T021 / plan R-36 修复）。

    背景：`constraints.requires_total_row` 是个**布尔**，只说「要不要有合计行」，
    **说不出「哪一列是合计、由哪几列相加得出」**，于是 F2 产物把合计列填成别处的值
    （`华南|386.4|158.3|合计=274.9`，应 544.7 —— 274.9 是**华北直营**的值）
    却**全门禁通过**。

    ⚠️ **`addends` 的语义是「同行横向」相加**（列下标），判据是
    `row[total_column_index] == sum(row[a] for a in addends)`。这条判据
    **不需要独立来源**也不与自身循环 —— 见 `model/total_row.py` 的实测说明。
    `total_row_index` 是**可选**的纵向合计行下标；纵向判定**必须**有独立来源
    才能区分「该列不可加」与「合计填错」，故它不做必填。

    ⚠️ **本字段由宿主（编排层）从独立来源推导后写入，不是让模型填的**：
    实测模型在 8 种提示配置 × 3 次 = 24 次里**从未**填出该字段；
    且把它设成**必填**会让模型**整块丢掉表格**（TableBlock 从 1 个变 0 个）。
    故本类在 `TableBlock` 里是**可选**字段 —— 老产物（不含该字段）仍然合法。
    """

    total_column_index: Annotated[JsonInt, Field(ge=0)]
    addends: Annotated[list[Annotated[JsonInt, Field(ge=0)]], Field(min_length=1)]
    total_row_index: Annotated[JsonInt, Field(ge=0)] | None = None
    unit: str | None = None

    #: **该合计列的口径**（C-3.4 / R-84，task-42 新增）。`None` = **未声明**。
    #:
    #: ⚠️ **`weighted` 的精确算法是「`Σ分子列 / Σ分母列`」，
    #: 不是「对已舍入的比率做加权平均」** —— 两者在数学上等价，
    #: 但在**经过舍入的数据**上**不相等**，而办公文档里的数值几乎总是舍入过的。
    #:
    #: 实测（R-93，面积 412/398/350、亩产 1.55/1.44/1.32、产量 640/575/462）：
    #: ```
    #:   ① 算术平均 (1.55+1.44+1.32)/3       = 1.4367   ← 模型写的 1.43（错口径）
    #:   ② Σ产量/Σ面积 = 1677/1160           = 1.4457   ← ★C-3.4 认定的正确值
    #:   ③ Σ(亩产×面积)/Σ面积                = 1.4429   ← ★第三个数，两个都不是
    #: ```
    #: 根因：亩产列被舍入到 2 位（`640/412 = 1.553398` 写成 `1.55`）
    #: ⇒ `Σ(亩产×面积) = 1673.7 ≠ Σ产量 = 1677`。
    #: **⇒ 本字段的语义是 ②**（两个下标各自横向求和后相除），精确、不受比率列舍入影响。
    #:
    #: ⚠️ **缺省行为按维度拆分**（契约 description 有完整版，此处是镜像）：
    #: 横向维度（`addends`）**仍然判定**（它是模型自己的声明，与口径无关）；
    #: 纵向/比率维度**不判定，落 `not_checked` + 「口径未声明」**，**不得默认成 `sum`**。
    #: 显式 `weighted` 时**横向判据不再适用**（比率列不该相加）。
    #: **★这取代了旧文档的「缺省 = sum」。**
    aggregation: Literal["sum", "arithmetic", "weighted", "na"] | None = None

    #: **仅 `aggregation == "weighted"` 时有意义**：分子列下标，语义是**横向求和**。
    #: R-84 里它是「产量」列 ⇒ `Σ产量 = 1677`。
    #: ⚠️ 缺省时门禁必须落 `not_checked` + 「口径声明不完整」，**不得猜**。
    numerator_column_index: Annotated[JsonInt, Field(ge=0)] | None = None

    #: **仅 `aggregation == "weighted"` 时有意义**：分母列下标，语义同上。
    #: R-84 里它是「面积」列 ⇒ `Σ面积 = 1160`，故合计 = `1677/1160 = 1.4457`。
    #: ⚠️ 缺省时门禁必须落 `not_checked` + 「口径声明不完整」，**不得猜**。
    denominator_column_index: Annotated[JsonInt, Field(ge=0)] | None = None


class TableBlock(_ContractModel):
    """契约 `TableBlock`。

    注意 `header` 的条目在契约里是**裸 string**（无 `minLength`），
    而 `BulletsBlock.items` 有条目级 `minLength: 1` —— 两者不可混为一谈，
    故本类不与 `BulletsBlock` 共用字段类型。
    """

    type: Literal["table"]
    header: Annotated[list[str], Field(min_length=1)]
    rows: list[list[str]]
    caption: str | None = None
    total_row_spec: TotalRowSpec | None = None


class ChartSeries(_ContractModel):
    """契约 `ChartBlock.series.items`（内联对象，故单独建模）。

    `values` 的 `minItems: 3` 直接来自契约，其依据是 spec C-1
    「图表至少 3 个数据点才能成图」（唯一来源：`config.MIN_CHART_DATA_POINTS`，
    此处不重复定义阈值，只表达契约的结构要求）。
    """

    name: str
    values: Annotated[list[JsonNumber], Field(min_length=3)]


class ChartBlock(_ContractModel):
    """契约 `ChartBlock`。"""

    type: Literal["chart"]
    chart_type: Literal["bar", "line", "pie"]
    title: str | None = None
    categories: list[str] | None = None
    series: Annotated[list[ChartSeries], Field(min_length=1)]


class SlideBlock(_ContractModel):
    """契约 `SlideBlock`。

    `slide_kind` 是**模型建议**，`plan.md` §2.2 与契约注释都明确
    「版式由确定性代码最终裁定」，故此处只做枚举校验，不做版式裁决。
    `table` / `chart` 嵌套的是完整块对象（含各自的 `type`），与契约一致。
    """

    type: Literal["slide"]
    slide_kind: Literal["cover", "section", "content", "table", "chart", "closing"]
    title: Annotated[str, Field(min_length=1)]
    bullets: list[Annotated[str, Field(min_length=1)]] | None = None
    paragraph: str | None = None
    table: TableBlock | None = None
    chart: ChartBlock | None = None
    speaker_notes: str | None = None

    @model_validator(mode="after")
    def _reject_unrenderable_combinations(self) -> "SlideBlock":
        """拒绝**写入器无法忠实呈现**的字段组合（fail-closed，宪法 6.5）。

        这两条约束来自 `pptx-smith` 实测发现的**静默丢弃**缺陷：写入器遇到这些
        组合时不报错，而是**悄悄丢掉模型输出**，产物看似正常但少了内容 ——
        属最危险的一类缺陷。

        **处置（Lead 裁决 2026-10-11）**：不在写入器里改版式（那是版式决策，
        会影响所有已有产物的观感），而是**在契约层直接拒绝**，使「静默」无处发生。
        原先记录的 `xfail(strict=True)` 因此转为「契约已禁止的组合」。
        """
        # D-1：同页同时给 table 与 chart —— 版式只支持其一。
        if self.table is not None and self.chart is not None:
            raise ValueError(
                "同一页不得同时包含 table 与 chart：版式只支持其一，"
                "另一者会被静默丢弃。请拆成两页。"
            )
        # D-2：cover/section/closing 无正文区，塞表格/图表会被静默丢弃。
        if self.slide_kind in ("cover", "section", "closing") and (
            self.table is not None or self.chart is not None
        ):
            raise ValueError(
                f"{self.slide_kind} 页型没有正文区，不得包含 table 或 chart"
                "（会被静默丢弃）。请改用 content/table/chart 页型。"
            )
        return self


#: 契约 `Block` = 六个分支的 `oneOf`，判别键是每个分支的 `type` 常量。
Block = Annotated[
    Union[
        HeadingBlock,
        ParagraphBlock,
        BulletsBlock,
        TableBlock,
        ChartBlock,
        SlideBlock,
    ],
    Field(discriminator="type"),
]

#: 契约 `kind` 枚举（模型可选的产物类型）。
BLOCK_TYPES: tuple[str, ...] = (
    "heading",
    "paragraph",
    "bullets",
    "table",
    "chart",
    "slide",
)


class Item(_ContractModel):
    """契约 `Item`：一个清单条目对应的一份产物内容。"""

    checklist_item_id: str
    kind: Literal["docx", "pptx", "xlsx", "chart"]
    title: Annotated[str, Field(min_length=1)]
    blocks: list[Block]

    @model_validator(mode="after")
    def _reject_multiple_chart_blocks(self) -> "Item":
        """`kind=chart` 的条目**必须恰好一个 `chart` 块**（★R-326，fail-closed）。

        ## 为什么必须在这里拦，而不是靠文法

        `prod_eval.schema_for_kind("chart")` 早就给 `blocks` 加了
        `{"minItems": 1, "maxItems": 1}`。但**在 H100 那个 xgrammar 版本上它不生效**：
        用 `GrammarMatcher.accept_token` 逐 token 回放，**两个 chart 块的字符串
        也被全部接受**。

        ## ★R-341 更正（外部独立审查 P1-7）：这是**版本相关**，不是普遍缺陷

        原注释写成「实测证明 xgrammar 静默忽略了它」，属于**过度推广**。
        审查指出：同一份反例在 xgrammar **0.2.8** 上会被拒绝。
        我在隔离环境把两个版本跑成矩阵后确认（`scripts/grammar_version_matrix.py`）：

        | xgrammar | 四类金标签 | `two_chart_blocks` |
        |---|---|---|
        | **0.1.18**（H100） | 32/32 accept | **8/8 accept** ← 违反契约 |
        | **0.2.8**（开发机） | 32/32 accept | **0/8 accept** ← 符合契约 |

        ⇒ 结论必须收窄为：**`maxItems` 在 0.1.18 上不被施加，在 0.2.8 上被施加。**
        ⇒ 因此本校验（契约层后置检查）在 0.1.18 上**必需**；
           在 0.2.8 上是**冗余但正确的兜底**（保留，不依赖文法）。
        ⇒ 与既有的 `if/then` 被静默忽略（R-236）仍是同一族，但**不是同一版本范围**。

        ## 后果（修复前）

        基座留出集 110 条 chart 里，**5 条**模型产出 2/9/3/6 个 chart 块
        ⇒ 构建期 `chart_from_item` 抛 `ValueError`
        ⇒ 该条**不可构建**（5/110 = 4.5pp 的可构建率白丢）。

        ## 为什么加在这里是安全的（零误伤）

        实测训练集 1263 条 + 留出集 110 条 chart 金标签，
        **每一条都恰好 1 个 chart 块、且唯一的块类型就是 `chart`**
        （分布 `{1: 1263}` / `{1: 110}`）⇒ 该约束与金标签**完全一致**。

        ## 与 `SlideBlock._reject_unrenderable_combinations` 同一处置原则

        写入器（`chart.render_svg`）只画一张图，多余的块会被**静默丢弃** ——
        内容凭空消失，比报错更危险。所以**在契约层直接拒绝**，
        使其变成"契约错误"从而触发**带说明的重试**，而不是运行期崩溃。
        """
        if self.kind != "chart":
            return self
        # ★只数 **chart 块**，不约束其他块 —— 与 `artifacts.content.chart_from_item`
        #   的既有语义严格对齐（它只取 charts[0]，其他块本就被忽略）。
        #   ⇒ 本校验是"把 chart_from_item 的两条运行期守卫**前移到契约层**"，
        #     不引入任何新语义，因此不会误伤既有形状。
        charts = [b for b in self.blocks if getattr(b, "type", None) == "chart"]
        if len(charts) != 1:
            types = [getattr(b, "type", type(b).__name__) for b in self.blocks]
            raise ValueError(
                "kind=chart 的条目必须**恰好包含一个** chart 块，"
                f"实际有 {len(charts)} 个（全部块：{types}）。"
                "渲染器只画一张图，多余的 chart 块会被静默丢弃（内容凭空消失）。"
                "请把额外图表拆成独立的清单条目。"
            )
        return self


class ModelOutput(_ContractModel):
    """契约 `ModelOutput` —— 模型层对外的**唯一**返回类型。

    `notes` 只用于模型自述不确定处，契约明确**不得写入产物正文**
    （FR-020 禁止指令回声），故消费方不得把 `notes` 拼进产物。
    """

    items: list[Item]
    notes: str | None = None


_VALIDATOR = TypeAdapter(ModelOutput)


def validate_model_output(payload: Any) -> ModelOutput:
    """校验一个已解析的 Python 对象。失败抛 `SchemaContractError`。"""
    try:
        return _VALIDATOR.validate_python(payload)
    except ValidationError as exc:
        raise SchemaContractError(f"模型输出不符合契约：{exc}") from exc


def loads_model_output(text: str) -> ModelOutput:
    """从**整段文本**解析并校验。

    严格要求 `text` **整体**就是一个 JSON 对象：前后不得有多余字符。
    这是契约「禁止用正则从自由文本抽取」的落点——本函数**不做**任何
    「找第一个 `{`、找最后一个 `}`」之类的容错。

    Raises:
        SchemaContractError: 非 JSON、或 JSON 但不合契约。
    """
    if not isinstance(text, str):
        raise SchemaContractError(f"模型输出必须是字符串，收到 {type(text).__name__}")
    stripped = text.strip()
    if not stripped:
        raise SchemaContractError("模型输出为空")

    # `parse_constant` 拦截 NaN / Infinity：它们在 Python 的 json 里默认可解析，
    # 但不是合法 JSON，契约的 `number` 不接受。
    def _reject_constant(name: str) -> Any:
        raise SchemaContractError(f"模型输出含非 JSON 常量 {name}")

    try:
        payload = json.loads(stripped, parse_constant=_reject_constant)
    except SchemaContractError:
        raise
    except json.JSONDecodeError as exc:
        raise SchemaContractError(f"模型输出不是合法 JSON：{exc}") from exc
    return validate_model_output(payload)
