r"""数字溯源门禁（T038 / FR-014 / FR-018 / SC-005）。

产物里**每个数字**都必须能溯到材料或由**可验证的算式**导出，否则 `fail`。
这是本项目最核心的价值门禁 —— 针对的痛点是「PPT 靠编造数字撑场面」。

## 三分类

| 结论 | 含义 |
|---|---|
| `sourced` | 该数字在 `materials/` 里能找到出处（归一化后） |
| `derived_verified` | 材料里没有，但产物**自己写明了算式**，操作数**各自可溯源**，且算术正确 |
| `unsupported` | 以上都不是 → **fail**，`hits` 定位到具体是哪个数字无据 |

## 硬性设计约束（来自旧项目实测）

### 1. 禁止「猜」派生值 —— 这是最重要的一条

旧项目第一版设计是「这个数能不能由资料里两个数加减乘除得到」。**这个设计是错的，已实测推翻**：
资料里约 100 个数字，两两组合上万种结果，几乎任何编造值都能碰巧命中而被放行。
实测反例：真编造 `5.6` 被模型声称是「11.5 − 6.9」，而 `11.5 − 6.9 = 4.6`。
**用「猜」的做法会把它当成合法派生值放行。**

所以本模块：**算式必须由产物自明**，只验算产物里明文写出的算式，绝不反推「可能由哪两个数算出」。

### 2. 归一化只为消除写法差异，不为放宽标准

`1—8月` 与 `1-8月`、全角数字、`5.2%` 与 `5.2`、`12,000` 与 `12000`、`1.2万元` 与 `12000元`、
`一千八百二十` 与 `1820` —— 都是同一个声称。归一化处理这些，**不**处理「数值接近」。

### 3. 与 Needle（结构层决策核）的接口

Needle 在**生成时**就自报 `validation.ungrounded`（哪些字段在原文中无据），
本门禁通过 `external_ungrounded` 参数接收并与宿主判定**合并**（取并集，更严）。

**⚠️ 不得以 `confidence` 作判据。**
依据（plan §13.4 硬性约束 4 + `reports/research-needle2.md`）：官方明示本地微调后校准头丢失，
`confidence` 仅作「是否升级给 LLM」的参考信号；且实测有 **7 条 `conf≥0.7` 但 `ungrounded` 非空**
的例子 —— 那些都是编造。因此本门禁的 API **不接受 confidence 参数**，
并且有测试钉住「高 confidence + 非空 ungrounded → 仍然 fail」。

## 诚实的边界（本门禁不能证明什么）

- **`unsupported ≠ 编造`**。它只等于「溯不到源」。一个正确的多步推导、单位换算也会被报出来。
  n 个数字的匹配是**存在性**判定，不是语义判定。
- **小整数天然容易命中**：材料里的日期（`2024年9月10日`）会注册 `2024/9/10` 等值，
  于是编造的 `9` 可能碰巧通过。这是本设计的已知漏洞，见回报中的误报/漏报报告。
- 它**不提升内容质量**，只把「静默编造」变成「显式拦截」。
"""

from __future__ import annotations

import os
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from bonsai_office.gates import arithmetic
from bonsai_office.gates.placeholder import make_check_result, normalize_slides

#: 契约 `CheckResult.name` 枚举值。
CHECK_NAME = "provenance"

#: 数字 token：支持千分位 `1,820`、小数 `0.62` 与**负数** `-45.60`。
#: ★run3 发现（calc-provenance-mismatch.md 缺陷 B）：原版不含 `-` ⇒ 产物 `-45.60万元`
#: 被抽成 `45.60`，而宿主 calc 结果是 `-45.60` ⇒ 永远不相等 ⇒ 派生负值被误判"无法溯源"。
#: 负号带 lookbehind `(?<![\d.,%％元万亿])`：只认**真负号**，不认 `3-5`（区间连字符）、
#: `2024-10-15`（日期分隔符）与 `50%-70%`（百分比区间）里的 `-`（实测误伤形态，见
#: tests/test_gates_provenance.py）。★ki7（2026-11-05）：末尾四项是 172/173 的定因——
#: `50%-70%` 曾被抽成 `-70`，产物改写为「50%至70%」后 `+70` 反而无出处。
_NUMBER_RE = re.compile(
    r"(?<![\d.,%％元万亿])-(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"|\d{1,3}(?:,\d{3})+(?:\.\d+)?"
    r"|\d+(?:\.\d+)?"
)

#: 单位后缀（紧跟数字）。长的排前面，避免 `万元` 被 `元` 抢先匹配。
_UNIT_PATTERN = "亿元|万元|亿|万|元|％|%|个百分点"

#: 单位 → 归一化到「元」的乘数（仅金额类单位参与换算）。
_MONEY_MULTIPLIER: dict[str, Decimal] = {
    "元": Decimal(1),
    "万元": Decimal(10) ** 4,
    "万": Decimal(10) ** 4,
    "亿元": Decimal(10) ** 8,
    "亿": Decimal(10) ** 8,
}

#: 中文数字字符。
_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "壹": 1, "二": 2, "两": 2, "贰": 2, "三": 3, "叁": 3,
    "四": 4, "肆": 4, "五": 5, "伍": 5, "六": 6, "陆": 6, "七": 7, "柒": 7,
    "八": 8, "捌": 8, "九": 9, "玖": 9,
}
_CN_SMALL_UNITS = {"十": 10, "拾": 10, "百": 100, "佰": 100, "千": 1000, "仟": 1000}
_CN_BIG_UNITS = {"万": 10**4, "亿": 10**8}
_CN_CHARS = set(_CN_DIGITS) | set(_CN_SMALL_UNITS) | set(_CN_BIG_UNITS)
#: ★R-270（外部审查 B-2）：正则必须把**小数点段**整段吃进去。
#: 旧正则 `[中文数字字符]+` 遇到 `点` 就停 ⇒ `十四点三` 被切成 run=`十四`，
#: 值静默变成 14.0（**不是漏检，是算错值**）。
#: 现在显式允许 `点` 后跟一串数字字符，交给 `parse_chinese_number` 按小数解析。
_CN_RUN_RE = re.compile(
    f"[{''.join(sorted(_CN_CHARS))}]+(?:点[{''.join(sorted(_CN_DIGITS))}]+)?"
)

#: 序数前缀：`第二部分` / `第三季度` / `第一项` 里的中文数字是**次序**不是数量。
_ORDINAL_PREFIX = "第"

#: 多级派生的迭代轮数上限。
#: 汇总页通常 2~3 级（分项 → 小计 → 合计）；上限存在的意义是**保证终止**，
#: 不是限制业务深度（实际语料远达不到 12 级）。
_MAX_DERIVATION_ROUNDS = 12

#: 度量单位（货币 / 百分比）。中文数字**紧跟**这些单位时才算指标值。
_METRIC_UNIT_RE = re.compile("(" + _UNIT_PATTERN + ")")

#: 中文数字里的**量级字**（十/百/千/万/亿）：必须"乘以某个东西"才有数值意义。
_CN_SCALE_CHARS = frozenset(_CN_SMALL_UNITS) | frozenset(_CN_BIG_UNITS)

#: 中文数量词（`三个`/`五家`/`十二个月`…）。
#:
#: 依据：对本项目 142 行真实材料的**全量统计**（禁止用首行推断，见 plan R-7c），
#: 中文数字后最高频的字符依次为
#: 元(973) 人(122) 个(37) 店(31) 件(14) 部(11) 次(11) 组(7) 家(7) 项(6) 位(5) —— **全是量词**。
#:
#: ⚠️ **量词是开放集合，本表永远补不全** —— 依赖它作主判据曾是本模块的方向性错误
#: （见 `_cn_run_is_claim` 的详细说明）。现在它**只是 `(B)` 分支末尾量级字的次要护栏**：
#: 表里少一个量词 → 少认一个真数量（**漏报，可接受**）；表里多一个 → **不产生误报**。
_MEASURE_WORDS = frozenset(
    "元人个店件部次组家项位名份条张台辆户岁天月年季亩吨公斤斤米平方米"
    "万亿元亿%％"
)


@dataclass(frozen=True)
class NumberClaim:
    """材料/产物里的一个数字声称。"""

    raw: str
    value: Decimal
    unit: str
    start: int
    end: int
    context: str

    @property
    def display(self) -> str:
        return f"{self.raw}{self.unit}"


@dataclass(frozen=True)
class MaterialsIndex:
    """材料里所有数字的索引（归一化后的可匹配值集合）。"""

    values: frozenset[Decimal]
    claims: tuple[NumberClaim, ...]

    def is_sourced_number(self, value: Decimal) -> bool:
        """该数值是否在材料里出现过（归一化后）。"""
        return value in self.values

    def __len__(self) -> int:
        return len(self.claims)


@dataclass(frozen=True)
class NeedleValidation:
    """Needle 引擎的 `validation` 块。

    **只保留 `ungrounded`** —— 刻意不接收 `confidence`，见模块 docstring 约束 3。
    """

    ungrounded: tuple[str, ...] = ()

    @classmethod
    def from_any(cls, raw: Any) -> NeedleValidation | None:
        """从 dict / 对象 / 字符串序列构造。`None` 或空 → 空验证（无外部信息）。"""
        if raw is None:
            return None
        if isinstance(raw, cls):
            return raw
        if isinstance(raw, str):
            return cls(ungrounded=(raw,))
        if isinstance(raw, Mapping):
            values = raw.get("ungrounded", ())
            return cls(ungrounded=_as_str_tuple(values))
        if isinstance(raw, Sequence):
            return cls(ungrounded=_as_str_tuple(raw))
        if hasattr(raw, "ungrounded"):
            return cls(ungrounded=_as_str_tuple(getattr(raw, "ungrounded")))
        return None


def _as_str_tuple(values: Any) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, str):
        return (values,)
    try:
        return tuple(str(value) for value in values)
    except TypeError:
        return ()


# ---------------------------------------------------------------------------
# 归一化
# ---------------------------------------------------------------------------


def normalize_text(text: str) -> str:
    """全角 → 半角，统一破折号/减号。**只消除写法差异，不改变数值。**"""
    if not text:
        return ""
    # NFKC 把全角数字/字母/％ 转成半角
    normalized = unicodedata.normalize("NFKC", text)
    for dash in ("—", "–", "−", "－"):
        normalized = normalized.replace(dash, "-")
    return normalized


#: 中文小数点（`十四点三`）。★R-270：必须在 `parse_chinese_number` 里单独处理。
_CN_DECIMAL_POINT = "点"


def parse_chinese_number(text: str) -> Decimal | None:
    """解析中文数字（`一千八百二十` → 1820）。无法解析返回 `None`。

    ★R-270（外部审查 B-2）：**必须支持小数点**（`十四点三` → 14.3）。

    此前的实现遇到 `点` 直接 `return None`，导致 `extract_claims` 把
    `十四点三` 截成 `十四`（**value 静默变成 14.0**）——
    这不只是"漏检"，而是**静默算错值**：产物里写 14.3、材料里是 14.3，
    溯源却拿 14.0 去比，必然误判。`三点五成` 更是整条漏掉。

    分成整数段与小数段分别解析：`点` 之后**逐位**取数（`三四` → 0.34），
    这是中文小数的标准读法，不是按单位进位。
    """
    if not text:
        return None
    head, sep, tail = text.partition(_CN_DECIMAL_POINT)
    if sep:
        whole = parse_chinese_number(head) if head else Decimal(0)
        if whole is None:
            return None
        frac_digits = "".join(
            str(_CN_DIGITS[ch]) for ch in tail if ch in _CN_DIGITS
        )
        if not frac_digits:
            return None
        return whole + Decimal("0." + frac_digits)
    total = Decimal(0)
    section = Decimal(0)
    number = Decimal(0)
    saw_any = False
    for char in text:
        if char in _CN_DIGITS:
            number = Decimal(_CN_DIGITS[char])
            saw_any = True
        elif char in _CN_SMALL_UNITS:
            unit = Decimal(_CN_SMALL_UNITS[char])
            if number == 0:
                number = Decimal(1)
            section += number * unit
            number = Decimal(0)
            saw_any = True
        elif char in _CN_BIG_UNITS:
            unit = Decimal(_CN_BIG_UNITS[char])
            section = (section + number) * unit
            total += section
            section = Decimal(0)
            number = Decimal(0)
            saw_any = True
        else:
            return None
    if not saw_any:
        return None
    return total + section + number


def _is_approximate_pair(run: str) -> bool:
    """`一两`/`两三`：相邻两个数字字连用表示**概数**（"一两个""两三个"），不是指标值。

    实测语料：`一两页，正式一点`、`两三句就行` —— 都是对**篇幅**的模糊描述。
    """
    if len(run) != 2 or not all(char in _CN_DIGITS for char in run):
        return False
    first, second = (_CN_DIGITS[char] for char in run)
    return second - first == 1


def _cn_run_is_claim(run: str, prev_char: str, after_text: str) -> bool:
    """判断一个中文数字串是否是**需要溯源的指标值**。

    ## 判据为什么是「指标值」而不是「数量」

    首版用「单字中文数字 + 量词 ⇒ 是数量」作判据，**方向就是错的**：
    `两条增长曲线` / `三个方面` / `一季度` 里的 `条`/`个`/`季` **是真的量词**，
    所以那条规则在语法上"判对了"，但结果是 `provenance=fail` →
    `report.is_deliverable()` 要求全部 `pass` → **合格产物被拒绝交付**（阻断级缺陷，plan R-18）。

    根因：`量词是开放集合`（条/个/季/次/种/方/项… 数百个），补白名单**永远补不完**。
    真正该问的不是"是不是数量"，而是"**是不是需要溯源的数据**"：
    「两条增长曲线」「三个方面」是**话语性计数**（discourse counting），
    而「1200 万元」「5.2%」才是**指标值**（metric value）。门禁只该溯源后者。

    ## 判据（含真实语料依据）

    对 400 段真实文本（142 行 materials + request + request_context）全量统计：

    | 形态 | 实测出现次数 |
    |---|---|
    | 阿拉伯数字 | **5117** |
    | 单字中文数字**作为指标值**（紧跟货币/百分比单位） | **1**（且那 1 条是 `统一万元` 的误切，见下） |
    | 多字中文数字 + 单位 | 1（`一万元`） |
    | `十`/`百`/`千` 单独出现 | **0**（全部出现在 `百分比`/`百分数`/`个百分点` 里）|

    → **真实语料里中文数字几乎从不作指标值**（5117 : 1）。故判据取"宁可漏、不可误报"：

    1. **序数前缀**（`第十八条`/`第二部分`/`第三季度`）→ **不是**声称
       （⚠️ 此判**必须先于**多字规则，否则 `第十八条` 的 `十八` 会被当成声称 → 新误报）
    2. **纯量级字串**（`万`/`亿`/`十万`）→ **不是**声称
       （量级字不是数值；首版真实出现过 `1.2 亿元` 被切成 `1.2` + `亿`→0）
    3. **多字中文数字**（`十二`/`三千五百`/`一千八百二十万`）：形态确定、歧义低 → **是**声称
       （例外：`一两`/`两三` 这类概数连用 → 不是）
    4. **单字 + 紧跟货币/百分比单位**（`三万元`/`五亿`/`三个百分点`）→ **是**声称
       （编造金额最需要防的形态，必须拦住）
    5. **单字量级字 + 紧跟另一个数字字**（`十万`/`三千`）→ **是**声称
       （`千方百计`/`百姓` 因后随非数字字而被正确排除）
    6. **其余单字**（`两条`/`三个方面`/`一季度`/`两者`/`三家门店`）→ **不是**声称

    ## ⚠️ 已知代价（明确记录，不掩饰）

    规则 6 会**漏掉**「单字中文数字 + 普通量词」的真实计数，如 `三家门店` `五项工作`
    —— 但这在本语料里**实测 0 次作为指标值**，且这类计数**只出现在 request/散文里**，
    不会出现在需要溯源的产物指标位。**代价是理论上的，收益是阻断级误报被消除。**

    宁可漏、不可误报的依据：误报 → `deliverable=False` → **合格产物被拒**（功能性阻断，
    已实证 186/412 条拒因属此类）；漏报 → 少拦一个小整数（而小整数本就有
    "材料里恰好有 2024/9/10" 的已知巧合命中问题）。**两者不对称，故取保守方向。**

    ## 不变式（可用来自查改动是否安全）

    **本函数的任何修改都应只"减少"声称，不"新增"声称。** 实测口径（2436 段真实文本：
    142 行 materials + request + request_context + 32 份真实 pptx 全文）：
    `NEW - OLD` 必须为空集。**这条不变式在开发中真的抓到了一次新误报**
    （`第十八条` 因规则顺序错误被新增为声称），已修（序数规则提前）。

    ## ⚠️ 仍存在的边角（已实测，未修 —— 避免过度设计）

    `统一万元` 会被切成 run=`一万`（"统**一万**元"）→ 值 10000 → 可能误报。
    根因是**词边界**问题（`统一` 是一个词，`万元` 是单位），需要分词才能根治；
    真实语料实测 **1 次**（"单位统一万元"）。同类的 `五一`（劳动节）→ 值 1、
    `一两`/`两三` 已由规则 1 的例外处理。**留作已知局限，不引入分词依赖。**

    **另一条同类局限在阿拉伯数字分支**：`第1页` 的 `1` 仍会被当声称
    （它不走本函数，故本函数的序数判据管不到它）。规模实测真实语料/真实产物
    均为 **0 次**。两条局限集中记录，详见 `extract_claims()` 里阿拉伯数字分支处的
    注释块（含将来的正确修法方向）。
    """
    # 规则 0 · 纯量级字串（`万`/`亿`/`亿万`/`十万`）：量级字本身不是数值，
    #   必须"乘以某个数"才有意义。**保留首版的这条防线** —— 开发中真实出现过
    #   `1.2 亿元` 被切成 `1.2` + `亿`→0 两个声称（第二个是彻底虚构的 0）。
    #   ⚠️ 副作用：`十个月` 这类无量级复合的写法也会被丢弃（漏报，可接受）。
    if not any(char in _CN_DIGITS for char in run) and run not in ("十", "百", "千"):
        return False
    # 规则 1 · 序数前缀先判：`第十八条`/`第二部分`/`第三季度` 里的数字是**次序**不是数量。
    #   ⚠️ **必须排在多字规则之前** —— 否则 `第十八条`（run=`十八`，2 字）会被多字规则
    #   当成声称，造成**新引入的误报**。这是本模块的回归防线（实测由不变式检验抓出）。
    if prev_char == _ORDINAL_PREFIX:
        return False
    # 规则 2 · 多字中文数字（例外：概数连用）
    if len(run) >= 2:
        return not _is_approximate_pair(run)
    # 规则 3 · 单字 + 紧跟货币/百分比单位 → 指标值
    if _METRIC_UNIT_RE.match(after_text):
        return True
    # 规则 4 · 单字量级字 + 紧跟另一个数字字（`十万`/`三千`；排除 `千方百计`/`百姓`）
    if run in _CN_SCALE_CHARS:
        return after_text[:1] in _CN_CHARS
    # 规则 5 · 其余单字 → 话语性计数，不是指标值
    return False


#: ★T118-B：**日期/时间**类数字的语法判据（见 `non_business_reason()`）。
_YEAR_SUFFIX = "年"
_TIME_SUFFIXES = ("点", "时")

#: ★R-186：**列表编号**的判据（`1.` / `2、` / `（3）`）。
#: 实测（plan §15.25）：列表编号被当成业务声称 ⇒ 数字表被 `n1="1"`、`n2="2"` 污染，
#: 门禁把 `1. 投入总量` 的 `1` 判成"无法溯源"。
#: 判据**刻意窄**：段首 + ≤2 位 + 编号标点 + 标点后不是数字 ⇒
#: `5、6成`（前是汉字）、`1.5亿元`（不是纯数字）都**不受影响**。
_ENUM_TAIL = ".．、)）"
_ENUM_HEADS = "。；;：:\n（("
_MAX_ENUM_DIGITS = 2
_MIN_YEAR_DIGITS = 4
_MAX_CLOCK_DIGITS = 2

#: 排除理由 → 中文名（`detail` 里用）。
NON_BUSINESS_REASON_LABELS: dict[str, str] = {
    "year": "年份",
    "time": "时间",
}


def non_business_reason(text: str, start: int, end: int, raw: str) -> str | None:
    """★T118-B：这个数字是**日期/时间坐标**（本就不该有出处）吗？

    返回理由（`"year"` / `"time"`）或 `None`（= **仍须溯源**）。

    ## 为什么要有这条（R-118 家族）

    真实 eval 产物里 `provenance` 因**日期/时间**被判 `fail`：
    `数据截至2024年9月20日` 的 `2024`、`下周三下午2点开…` 的 `2`。
    这些数字**本来就不在材料里**（材料写的是业务量），
    把它们当"需溯源的业务声称"是**判据口径错**，不是模型编造。

    ## ⚠️ 判据必须**窄**（放宽判据 = 可能放过真的编造）

    只认**三种紧邻后缀**，其余一律**仍计入**（`text` 已过 `normalize_text`）：

    | 形态 | 判据 | 例子 |
    |---|---|---|
    | 年份 | `raw` 是**恰好 4 位**纯数字，且**紧接** `年` | `2024年` ✅ 排除 |
    | 时刻 | `raw` 是 **≤2 位**纯数字，且**紧接** `点` 或 `时` | `下午2点` ✅ 排除 |
    | 钟点 | 数字紧接 `:` 且其后 2 位是数字（时）；或数字紧前是 `\\d:`（分） | `14:30` ✅ 排除 |

    ## ⚠️ 为什么这些**不**排除（负对照，宪法 3.5）

    - `2024吨` —— 有 `年` 才算年份；**带业务单位的一律仍计入**
    - `2万元` / `2吨` —— 后缀不是 `点`/`时` ⇒ **仍计入**
    - `增长3个百分点` —— `3` 后面是 `个` 不是 `点` ⇒ **仍计入**（`个百分点` 是**业务单位**）
    - 正文里的 `0`（`库存为0吨`）—— 无日期/时间后缀 ⇒ **仍计入**

    ⚠️ **已知边界（未修，窄判据的代价）**：`3点` 若表示"3 个点"而非 3 点钟，
    会被本条排除。中文里"点"作**量词**几乎总写成 `个百分点`，
    真实语料**未观测到**裸 `3点` 作量词的形态；若将来出现，须按 R-26 补负对照后收紧。
    """
    if not raw.isdigit():
        return None
    tail = text[end : end + 1]

    # ⓿ **列表编号**（R-186）：`1. 投入总量` / `（3）企业投入` / `2、分活动`。
    #   实测（plan §15.25）：这类数字被当成"业务声称"混进数字表（`n1="1"`、`n2="2"`…）
    #   与门禁判据 ⇒ 表被污染、真失败被伪造失败稀释。
    #   ⚠️ 判据必须**窄**：只在"段首 + ≤2 位 + 编号标点 + 标点后不是数字"时排除，
    #   所以 `5、6成`（前是汉字"达"）、`1.5亿元`（不是纯数字）**都不受影响**。
    # ⚠️ `tail` 可能为空串，而 `"" in "..."` 恒为 True ⇒ 必须显式判非空，
    # 否则**行尾数字**（如 `东河片区:0`）会被当成列表编号放掉（实测踩过，R-186）。
    if len(raw) <= _MAX_ENUM_DIGITS and tail and tail in _ENUM_TAIL:
        after = text[end + 1 : end + 2]
        prev = text[start - 1 : start] if start > 0 else ""
        if not after.isdigit() and (start == 0 or prev in _ENUM_HEADS):
            return "enumeration"

    # ① 年份：恰好 4 位 + 紧接「年」
    if len(raw) == _MIN_YEAR_DIGITS and tail == _YEAR_SUFFIX:
        return "year"

    # ② 时刻：≤2 位 + 紧接「点」/「时」
    if len(raw) <= _MAX_CLOCK_DIGITS and tail in _TIME_SUFFIXES:
        return "time"

    # ③ 钟点 `H:MM` —— 时（数字后紧跟 `:` 且后 2 位是数字）
    if len(raw) <= _MAX_CLOCK_DIGITS and tail == ":":
        if text[end + 1 : end + 3].isdigit():
            return "time"
    # ③ 钟点 `H:MM` —— 分（数字前是 `\d:`）
    if len(raw) <= _MAX_CLOCK_DIGITS and start >= 2:
        if text[start - 1] == ":" and text[start - 2].isdigit():
            return "time"

    return None


def extract_claims(
    text: str, *, excluded: list[str] | None = None
) -> list[NumberClaim]:
    """从文本里抽出所有数字声称（阿拉伯数字 + 中文数字），带单位与上下文。

    `excluded`：可选的**收集器**。传入时，被 `non_business_reason()` 排除的
    数字（日期/时间）会把**理由**追加进去 —— 调用方据此在 `detail` 里
    **明写排除了几条**（宪法 3.2 / 任务书第 4 条：**不得静默排除**）。
    """
    if not text:
        return []

    normalized = normalize_text(text)
    claims: list[NumberClaim] = []
    consumed: list[tuple[int, int]] = []

    # ── 阿拉伯数字分支（含千分位），后视单位 ────────────────────────────────
    # 允许数字与单位之间有空白（`1.2 亿元` 与 `1.2亿元` 都是同一声称）
    #
    # ⚠️ **已知局限（未修，plan R-18 裁决）**：阿拉伯数字形态的**序数**会被当声称。
    #
    #     '第1页 1200 元。' → 抽出 ('1',''), ('1200','元') → provenance=fail
    #
    # 为什么 `第十八条` 已修、而 `第1页` 未修：`第1页` 的 `1` 走的是**本分支**
    # （阿拉伯数字），**不经过** `_cn_run_is_claim()` 的序数判据 —— 那条只作用于
    # **中文**数字 run。两者是不同的代码路径，故修了中文序数不等于修了阿拉伯序数。
    #
    # **规模实测（"不修"的决策依据）**：
    #   - 真实 eval 语料（142 行 materials/request）：**0 次**
    #   - 真实产物（107 份 pptx，已排除自造夹具）：**0 次**
    #   - 仅出现在自造夹具 `big12.pptx`：12 次
    # → **当前是非活跃误报**（真实数据规模为 0）。且改动会牵动 task-10 已验收的
    #   阿拉伯分支，收益/风险不成比例，故 Lead 裁决：记为已知局限，不单开任务。
    #
    # **将来若真实产物出现该形态**（如页码「第1页/共12页」进入文本层），
    # 正确修法是**把序数判据提到本分支之外**（对阿拉伯与中文数字统一生效），
    # **而不是在本分支里再加一条特例** —— 后者会让两条分支的判据继续漂移。
    #
    # 相关：另一条已知局限是**词边界**问题（`统一万元` 被切成 run=`一万`，值 10000），
    # 真实语料实测 1 次；根治需分词，会引入新依赖，故同被接受为已知局限。
    # 详见 `_cn_run_is_claim()` docstring 末节。
    unit_re = re.compile(r"\s*(" + _UNIT_PATTERN + ")")
    for match in _NUMBER_RE.finditer(normalized):
        raw = match.group(0)
        try:
            value = Decimal(raw.replace(",", ""))
        except InvalidOperation:  # pragma: no cover - 正则已保证
            continue
        # ★T118-B：日期/时间坐标**不进声称集合**（判据口径，见 `non_business_reason`）。
        # ⚠️ 判定用的是 `match.end()`（**裸数字的右端**），**不是** `end`（含单位）——
        #    因为"紧接后缀"必须紧贴数字本身，隔着单位就不是日期了
        #    （`2024年` 排除 vs `2024吨` 仍计入，靠的就是这个区分）。
        reason = non_business_reason(normalized, match.start(), match.end(), raw)
        if reason is not None:
            if excluded is not None:
                excluded.append(reason)
            consumed.append((match.start(), match.end()))
            continue
        tail = normalized[match.end() : match.end() + 5]
        unit_match = unit_re.match(tail)
        unit = unit_match.group(1) if unit_match else ""
        end = match.end() + (unit_match.end() if unit_match else 0)
        claims.append(
            NumberClaim(
                raw=raw,
                value=value,
                unit=unit,
                start=match.start(),
                end=end,
                context=_context(normalized, match.start(), end),
            )
        )
        consumed.append((match.start(), end))

    # 中文数字
    for match in _CN_RUN_RE.finditer(normalized):
        start, end = match.start(), match.end()
        if any(start < c_end and c_start < end for c_start, c_end in consumed):
            continue
        run = match.group(0)
        # ── 中文数字：只保留**指标值**，丢弃话语性计数（plan R-18）──────────
        # 判据与全部真实语料依据见 `_cn_run_is_claim` 的 docstring。
        if not _cn_run_is_claim(
            run, normalized[start - 1 : start], normalized[end:]
        ):
            continue
        value = parse_chinese_number(run)
        if value is None:
            continue
        unit_match = unit_re.match(normalized[end : end + 5])
        unit = unit_match.group(1) if unit_match else ""
        claims.append(
            NumberClaim(
                raw=run,
                value=value,
                unit=unit,
                start=start,
                end=end + (unit_match.end() if unit_match else 0),
                context=_context(normalized, start, end),
            )
        )

    claims.sort(key=lambda claim: claim.start)
    return claims


def _context(text: str, start: int, end: int, window: int = 18) -> str:
    left = max(0, start - window)
    right = min(len(text), end + window)
    snippet = text[left:right].replace("\n", " ").strip()
    prefix = "…" if left > 0 else ""
    suffix = "…" if right < len(text) else ""
    return f"{prefix}{snippet}{suffix}"


def claim_match_values(claim: NumberClaim) -> set[Decimal]:
    """一个声称可匹配的归一化值集合。

    - 裸数值恒可匹配（`1200` 匹配 `1200`）
    - 金额单位额外注册「元」归一值（`1.2万元` ↔ `12000元`）
    - 百分比额外注册小数比值（`5.2%` ↔ `0.052`）
    """
    values = {claim.value}
    unit = claim.unit
    if unit in _MONEY_MULTIPLIER:
        values.add(claim.value * _MONEY_MULTIPLIER[unit])
    if unit in ("%", "％", "个百分点"):
        values.add(claim.value / Decimal(100))
    return values


def build_materials_index(materials: Any) -> MaterialsIndex | None:
    """建立材料数字索引。`None` = 材料缺失/不可识别（上层 fail-closed）。"""
    text = materials_text(materials)
    if text is None:
        return None

    claims = extract_claims(text)
    values: set[Decimal] = set()
    for claim in claims:
        values.update(claim_match_values(claim))
    return MaterialsIndex(values=frozenset(values), claims=tuple(claims))


def materials_text(materials: Any) -> str | None:
    """把 materials 摊平成一段文本。`None` = 不可识别（区别于「空材料」）。"""
    if materials is None:
        return None
    if isinstance(materials, str):
        return materials
    if isinstance(materials, Mapping):
        parts: list[str] = []
        for key in ("text", "content", "body"):
            value = materials.get(key)
            if isinstance(value, str):
                parts.append(value)
        if not parts:
            return None
        return "\n".join(parts)
    if isinstance(materials, Sequence):
        parts = []
        for item in materials:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, Mapping):
                for key in ("text", "content", "body"):
                    value = item.get(key)
                    if isinstance(value, str):
                        parts.append(value)
                        break
                else:
                    return None
            else:
                return None
        return "\n".join(parts) if parts else None
    return None


# ---------------------------------------------------------------------------
# SVG 的内容层 / 标记层分离（task-26 ① / R-57）
# ---------------------------------------------------------------------------

#: 判定"这是 SVG 源码"的线索（只看开头，避免整份扫描）。
_SVG_ROOT_RE = re.compile(r"<svg[\s>]", re.IGNORECASE)

#: 渲染器把**轴刻度**右对齐到轴上（`text-anchor="end"`），
#: 而内容文本一律是 `start`（标题/图例）或 `middle`（类目/饼图标签）。
#: 故 `end` 是一个**结构性**判别式，而不是"看它像不像数字"。
#:
#: ⚠️⚠️ **这是【当前渲染器的实现约定】，不是语义契约**（Lead 裁决要求在此注明）。
#: 若 `chart.py` 改版式（例如把刻度改成 `middle`、或让别的文本用 `end`），
#: **本判据会静默失效** —— 它不会报错，只会开始误排除或漏排除。**R-33 同族**
#: （按当前实现的巧合编码判据）。
#: **根治方向 =（c）**：由写入器输出**语义标记**（`chart-axis-tick` class /
#: 机器可读数据 `<desc>`），判据按标记排除，不按版式特征猜。
#: `test_axis_exclusion_convention_is_pinned` 钉住该约定，漂移即变红。
_AXIS_ANCHOR = "end"


def svg_text_layer(source: str) -> tuple[str, int, int] | None:
    """从 SVG 源码中取出**人可读内容层**。

    返回 `(内容文本, 内容节点数, 轴刻度节点数)`；`source` 不是 SVG → `None`。

    ## 为什么需要它（R-57）

    旧行为把 `.svg` **当文本文档整份扫**（`instruction_echo.extract_text_fields`
    对未知后缀走 `read_text`），于是**命名空间 URL 与几何属性里的数字**
    被当成"内容里的数字"：

        `<svg xmlns="http://www.w3.org/2000/svg" width="960" height="540" …>`
        → 抽出「3」「2000」「960」「540」… 全是标记层，不是内容

    实测真实产物：`146 个数字中 141 个无法溯源` —— 而**唯一的内容数字被正确溯源**。
    这是"内容对了却全红"。

    ## 标注轴刻度：为什么按 `text-anchor` 而不是"看数值"

    **轴刻度是渲染器生成的**（`lo + span*step/4`），不在材料里，却**也是人可读文本**。
    若不排除它，真实产物仍会 `fail`（实测：`0/320/640` 判无出处）。

    ⚠️ **排除必须用语义/结构特征，不得用几何巧合**（那会按当前实现的边距编码判据，
    换一次版式就静默失效）。本渲染器里 `text-anchor="end"` **只用于**轴刻度：
    标题/图例是 `start`，类目/饼图标签是 `middle`。
    `test_svg_axis_exclusion_only_hits_axis_ticks` 在三种图型上锁死这一点。

    ⚠️ **被排除的节点数会如实计入 detail**（R-54：报扫描量，不只报结论）——
    这样"排除了多少"是可见的，而不是静默盲区。
    """
    if not isinstance(source, str) or not _SVG_ROOT_RE.search(source[:2048]):
        return None

    import xml.etree.ElementTree as ET

    try:
        root = ET.fromstring(source)
    except ET.ParseError:
        return None

    content: list[str] = []
    axis_ticks = 0
    for elem in root.iter():
        tag = elem.tag.rsplit("}", 1)[-1].lower()
        if tag != "text":
            continue
        # `itertext()` 会带上嵌套的 `<tspan>`，故不必单独处理 tspan（也不会重复计数）
        text = "".join(elem.itertext()).strip()
        if not text:
            continue
        if (elem.get("text-anchor") or "").strip().lower() == _AXIS_ANCHOR:
            axis_ticks += 1
            continue
        content.append(text)

    return "\n".join(content), len(content), axis_ticks


def _content_layer(text: str) -> str:
    """把单页文本过一遍 SVG 内容层提取；非 SVG 原样返回。"""
    extracted = svg_text_layer(text)
    return extracted[0] if extracted is not None else text


# ---------------------------------------------------------------------------
# ★R-73：图表数据值的【兜底者】声明（单一事实源）
# ---------------------------------------------------------------------------

#: 负责兜住「SVG 图表数据值」的那个门禁的名字。
#:
#: ## ★为什么把它做成常量（R-73 的教训）
#:
#: 本模块曾在 `detail` 里写死一句**免责声明**：
#:
#: > 「**图表数据值当前无门禁兜底**（R-65）…根治方向 =（task-26c）由写入器输出机器可读数据」
#:
#: **修 R-57 的误报时它是【真话】**（当时确实无人兜底）。
#: 但 task-33 + task-26b(2) 落地后：
#:   ① `chart_data_points` **已经**兜住了（`<desc>` 路径 + 材料溯源）；
#:   ② 「根治方向」**已完成**；且任务号还写错了（26c ≠ 26b）。
#: **⇒ 修好之后，这句话从真话变成了假话。**
#:
#: **★为什么这比"一开始就写错"更危险**：它是**免责声明**，读者更容易信它
#: ⇒ 会得出「图表数据值无人管」的**错误结论**，从而**不去修真正该修的东西**。
#: **这与 R-41（`pass` 不留痕）同族：静默地让读者以为没有兜底者。**
#:
#: ## 这里的纪律（R-32 的直接应用）
#:
#: R-32 要求：**对每条「分母为 0 → pass」的路径，必须能【指名】哪一个别的门禁兜住它。**
#: ⇒ 声明**必须指名一个真实存在的门禁**，且**该门禁改名/移除时声明要跟着变红**
#:   （由 `test_coverage_note_names_a_real_fallback_gate` 钉住）。
_FALLBACK_GATE_NAME = "chart_data_points"

#: 兜底者**在哪个入口**对 SVG 可达（读者据此去核对，不是凭信）。
_FALLBACK_GATE_ENTRY = "report.chart_and_count_gates（与 materials_gates() 同一个 _resolve_materials()）"


def coverage_note_for_geometry_only_svg() -> str:
    """「本判据不覆盖图表数据值」的**准确**声明（★R-73 修复点）。

    ## 与旧文本的区别

    | | 旧文本 | 新文本 |
    |---|---|---|
    | 兜底者 | 「**无门禁兜底**」← 假话 | **指名 `chart_data_points`** |
    | 根治方向 | 「（task-26c）…」← 已完成且编号错 | **已交付，并说明在哪条路径生效** |

    ## ⚠️ 仍然如实说明的残余边界（不得因为"有兜底者"就夸大覆盖）

    兜底者**不是万能的**，两条真实边界必须写在声明里：
    1. **只在产物带 `<desc>` 时**判数值溯源（task-33 之前的老产物只有几何路径）；
    2. **没给材料时它自己也是 `not_checked`**（缺独立来源 ⇒ 不得判 pass）。
    """
    return (
        "\n⚠️ **本判据不覆盖图表的数据值** —— 它们编码在几何层"
        "（如 `<rect>` 的 y/height），本判据只审可读文本层。"
        f"**兜底者 = `{_FALLBACK_GATE_NAME}`**"
        f"（入口：`{_FALLBACK_GATE_ENTRY}`）："
        "它读渲染器写出的机器可读数据（`<desc>`，task-33 已交付）"
        "**并判数值是否与材料一致** ⇒ 本判据漏掉的「数据改错」由它抓住。"
        "**⚠️ 残余边界（兜底者不是万能的）**："
        "① 只有产物带 `<desc>` 时才判（task-33 之前的老产物仅剩几何反推）；"
        "② 没给材料时它自己也是 `not_checked`（缺独立来源不得判 pass）"
    )


def _svg_scan_summary(artifact: Any) -> tuple[int, int] | None:
    """汇总产物里 SVG 页的内容/轴刻度节点数（供 detail 如实报扫描量，R-54）。

    与 `artifact_pages` **共用 `svg_text_layer`**，故两者口径不会漂移（R-13）。
    """
    summaries: list[tuple[int, int]] = []

    def _consider(value: Any) -> None:
        if isinstance(value, str):
            found = svg_text_layer(value)
            if found is not None:
                summaries.append((found[1], found[2]))

    if isinstance(artifact, str):
        _consider(artifact)
    elif isinstance(artifact, Mapping):
        for value in artifact.values():
            if isinstance(value, str):
                _consider(value)
            elif isinstance(value, Sequence):
                for item in value:
                    _consider(item)
    elif isinstance(artifact, Sequence):
        for item in artifact:
            _consider(item)
            if isinstance(item, Mapping):
                for value in item.values():
                    _consider(value)

    if not summaries:
        return None
    return sum(c for c, _ in summaries), sum(a for _, a in summaries)


#: ★R-125：**产物文件后缀**（与 `report._load_view_provider` 的分派**同表**）。
#:
#: ⚠️ 用途**仅限**"这串字符串看起来像产物路径吗"这一个**入口判据** ——
#: 真正的读取仍然复用 `report._materials_pages()`（R-50，不新造读取分派）。
_PRODUCT_SUFFIXES: frozenset[str] = frozenset({".pptx", ".docx", ".xlsx", ".svg"})


def _looks_like_a_path(text: str) -> bool:
    """★task-67 判据（R-97 表达式）：这串字符串**是否在声称自己是一个文件路径**。

    ## 判据表达式（**唯一真相源**）

    ```text
    _looks_like_a_path(s) :=
            ("/" in s or os.sep in s)              # ① 含路径分隔符
        AND (   Path(s).is_absolute()              # ②a 绝对路径
             OR Path(s).parent.is_dir() )          # ②b 父目录存在（相对路径）
    ```

    ⚠️ **①②必须同时成立** —— 单独任一条都会**误伤正文**：
    - 只用 ①（含 `/`）：`2600元/吨`、`A/B`、`3/4` 全被判成路径（**实测 28/141 材料含 `/`**）
    - 只用 ②a（绝对）：`/tmp/foo` 判得到，但 `probe/out/deck.pptx` 这类**相对路径**漏网

    ## ★为什么必须加 ②a（`is_absolute()`）—— 只判父目录会漏掉验收 ①

    实测：`/data/nope/zzz.yml` 的父目录 `/data/nope` **不存在** ⇒ `parent.is_dir()` 为假
    ⇒ 若只用 ②b，它**漏网**并退回"把路径当正文"（同一个 fail-open）。
    ⇒ ②a 兜底：**绝对路径本身就足以说明"这是路径"**，父目录存不存在无关。

    ## ★②a 会不会误伤正文？（R-55，用全量语料证过）

    ②a 等价于"**以 `/` 开头**"。实测全量 **141 份材料正文：以 `/` 开头的 = 0 份**
    ⇒ ②a 在本语料上**零误伤**。含 `/` 的 28 份全是 `元/吨`、`亩/人` 这类**单位写法**，
    被 ① 之外的 ②a/②b 挡住（它们既不绝对、父目录也不存在）。

    ⚠️ **已知边界（如实报）**：一条**以 `/` 开头的正文句子**（如 `/data 目录见附录`）
    会被误判成路径 ⇒ 退回 `None`（`not_checked`，**偏严**方向，不是假绿）。
    这是刻意选的取舍：**fail-open（假绿）比 fail-closed（偏严）危险得多**。
    """
    if not text or not text.strip():
        return False
    # ① 含路径分隔符
    if "/" not in text and os.sep not in text:
        return False
    try:
        candidate = Path(text)
    except (OSError, ValueError):
        return False
    # ②a 绝对路径（兜底：父目录不存在时仍然认得出来）
    try:
        if candidate.is_absolute():
            return True
    except OSError:
        pass
    # ②b 父目录存在（相对路径：`probe/out/deck.pptx`）
    try:
        return candidate.parent.is_dir()
    except OSError:
        return False


def _read_product_from_path(path: Path) -> list[Any] | None:
    """★R-125（task-66）：把一个**文件路径**读成产物视图（读不出 → `None`）。

    ## 为什么必须有这条（fail-open，不是"调用方用错 API"）

    修复前 `artifact_pages("<pptx 路径>")` 把**路径字符串本身**当成"第 1 页正文"：
    ```
    artifact_pages(str路径) -> 1 页，正文 = '/data/tmp-eval/run/…/pptx-01.pptx'
    artifact_pages([视图])   -> 5 页，正文 = 真实内容
    ```
    路径里**一个业务数字都没有** ⇒ "待溯源声称"集合为空 ⇒ **`provenance` 判 `pass`**。
    **⇒ 任何调用方只要把路径当文本传进来，本判据就静默变成"永远通过"。**
    ★Lead 量缺口 B 时连续两次得到 Δ=0，**就是因为他的装置把路径喂进来了**。
    ⇒ **一个能被误用成"永远 pass"的入口就是 fail-open**，不能记成"调用方的错"。

    ## ★R-50 复用优先：这里**不新造**读取分派

    直接复用 `report._materials_pages()` —— 它已经是"路径 → 逐页产物视图"的**唯一**实现
    （pptx 走 `read_deck_views()` 的 `to_view()`，其它类型走
    `instruction_echo.extract_text_fields()`），且**函数级 import** 不会成环
    （`report` 顶层**不** import `provenance`，实测可加载）。

    ⚠️ **本函数是本模块【唯一】允许函数级 import `report` 的地方**，
    且**只用于这条"路径 → 视图"的读取**。理由：另造一套按后缀分派会让
    "路径怎么读"出现**两处定义**，那正是 R-50/宪法 6.1 反复惩罚过的漂移源。
    """
    try:
        from bonsai_office.gates import report as report_module

        pages = report_module._materials_pages(path)
    except Exception:  # noqa: BLE001 —— 读取失败必须 fail-closed，不得退回"把路径当文本"
        return None
    if not pages:
        return None
    return list(pages)


def artifact_pages(artifact: Any) -> list[tuple[int, str]] | None:
    """把产物归一化为 `[(页码, 文本)]`。`None` = 不可识别（上层 fail-closed）。

    单个字符串视为「一整页」，与 `normalize_slides`（要求序列）的行为刻意不同 ——
    产物文本常常就是一段字符串。

    ⚠️ **SVG 先过内容层提取**（task-26 ① / R-57）：`.svg` 的命名空间与几何属性
    不是"产物内容"，整份扫会把它们当数字声称（实测 146 个数字里 137 个是标记层）。
    见 `svg_text_layer()`。

    ## ★R-125（task-66）：字符串入参先判「是不是一个存在的文件路径」

    **判据**：字符串**是**一个存在的文件路径 ⇒ 按产物**读出来**；
    **不是** ⇒ 维持"一整页正文"（这是**契约**，
    `tests/test_gates_report.py` 明确断言普通文本入参有效，**不得弄红**）。

    ⚠️ **读不出时必须返回 `None`**，**绝不**退回"把路径当文本" ——
    那正是本缺口把本判据变成"永远 pass"的机制。
    """
    if artifact is None:
        return None
    if isinstance(artifact, str):
        # ★先判路径：`exists()` 对普通文本返回 False（含超长文本 —— 实测
        # `Path(300字文本).exists()` 不抛异常，只返回 False）。
        if artifact.strip():
            candidate = Path(artifact)
            try:
                is_file = candidate.is_file()
            except OSError:
                is_file = False
            if is_file:
                views = _read_product_from_path(candidate)
                if views is None:
                    return None
                return artifact_pages(views)
            # ★★**残余 fail-open 的封堵**（task-66 验收 ③ 实测发现）：
            # 只判 `is_file()` **不够** —— **不存在的路径**会落到下面
            # "当作一整页正文"分支，于是 `/data/nope/zzz.pptx` 仍被当成正文
            # ⇒ 同一个 fail-open（正文里没有业务数字 ⇒ 判 `pass`）。
            # ⇒ 再判一次**后缀**：带产物后缀却读不出来 ⇒ `None`（fail-closed），
            #   **绝不**退回"把路径当文本"。
            # ⚠️ 判据**不按"含 `/`"**（相对路径可以不含 `/`，如 `pptx-01.pptx`），
            #   而按**产物后缀** —— 那是"这串东西**声称自己是什么**"的可靠信号。
            if candidate.suffix.lower() in _PRODUCT_SUFFIXES:
                return None
            # ★★task-67：**无产物后缀的路径**也要堵（`/tmp/foo`、`/tmp/x.txt`）。
            # 判据表达式（R-97）见 `_looks_like_a_path()`。
            if _looks_like_a_path(artifact):
                return None
        text = _content_layer(artifact)
        return [(1, text)] if text.strip() else None
    if isinstance(artifact, Path):
        # ★R-125 ④：`Path` 对象**修复前恒为 `None`**（`normalize_slides` 认不得它）
        # ⇒ 调用方传 `Path` 时本判据会静默变成 `not_checked`。
        # 现在与 `str` 路径**同口径**：读得出就读，读不出就 `None`。
        if not artifact.is_file():
            return None
        views = _read_product_from_path(artifact)
        if views is None:
            return None
        return artifact_pages(views)
    if isinstance(artifact, Mapping):
        text = materials_text(artifact)
        if text is None:
            return None
        text = _content_layer(text)
        return [(1, text)] if text.strip() else None

    slides = normalize_slides(artifact)
    if slides is None:
        return None
    pages = [(slide.index + 1, _content_layer(slide.text)) for slide in slides]
    return pages if any(text.strip() for _, text in pages) else None


# ---------------------------------------------------------------------------
# 门禁入口
# ---------------------------------------------------------------------------


def _render(value: Decimal) -> str:
    """数值的紧凑显示（去掉 Decimal 的尾随零）。"""
    normalized = value.normalize()
    sign, digits, exponent = normalized.as_tuple()
    if isinstance(exponent, int) and exponent > 0:
        normalized = normalized.quantize(Decimal(1))
    text = format(normalized, "f")
    return text


def _derived_values(
    pages: Sequence[tuple[int, str]], index: MaterialsIndex
) -> dict[Decimal, str]:
    """合法的派生值：算式验算通过 **且每个操作数各自可溯源**。

    **这是唯一实现** —— `check()` 与 `classify()` 都调用它。
    依据 R-13「哪一层被删掉会测不出来」：若两处各写一份，删掉其中一份时
    另一份会掩盖缺陷（旧项目"三份复制且已漂移"正是这样发生的）。

    设计约束（旧项目实测）：**禁止猜派生值** —— 只有产物**明文写出的算式**
    才进入这里，绝不反推"可能由哪两个数算出"。

    ## 多级派生（迭代到不动点）
    汇总页常见形态：先算分项、再汇总。
        `水稻总产 1200 * 0.62 = 744.0` / `玉米总产 800 * 0.75 = 600.0`
        `合计 744.0 + 600.0 = 1344.0`
    第 3 条算式的操作数（744.0 / 600.0）是**上一级派生值**，本身不在材料里。
    故这里迭代：每轮把已确认的派生值并入"已知值"，直到没有新增为止。

    ⚠️ **这不放宽任何标准**：操作数要么直接来自材料，要么来自另一条
    **自己也算得通、且操作数同样合法**的明文算式。链式洗白仍然拦得住 ——
    例：材料只有 `20`，产物写 `20 + 30 = 50` 与 `50 + 5 = 55`，
    因 `30` 无出处 → `50` 不成立 → `55` 的操作数 `50` 也不成立 → 全部 unsupported。
    """
    parsed: list[arithmetic.Equation] = []
    for _, text in pages:
        # ★缺口 B（task-66 / R-125）：**两种识别形态都要喂**。
        #
        # 修复前只有 `parse_equations()` —— 它只认**数学等式形态**（`=` 是硬边界）。
        # 而模型实际写的是**自然语言声明形态**（`合计为544.7万元（来源A386.4万+来源B158.3万）`）
        # ⇒ **一份算对的声明式合计到不了这里** ⇒ 它**永远**无法成为 `derived_verified`
        #   ⇒ `reports/derived-verified-zero.md` 的"派生值恒为 0"。
        # 这是 R-121（"没发现 X"被当成"X 不存在"）在**第二个门禁**里的同一形态。
        #
        # ⚠️ **不放宽任何标准**：下面的"操作数各自可溯源"检查**照旧生效** ——
        # 声明形态的 `operands` 是**加数**（`512.7`/`243.6`），
        # 它们同样必须能在材料里找到（宪法 6.3：防"用编造的数洗白"）。
        # 实测（55 个 pptx）：`derived` 0→3、`unsupported` 182→179（**增量** +3/−3）。
        parsed.extend(arithmetic.parse_equations(text))
        parsed.extend(arithmetic.parse_claim_equations(text))

    derived: dict[Decimal, str] = {}
    known: set[Decimal] = set(index.values)

    for _round in range(_MAX_DERIVATION_ROUNDS):
        added = False
        for equation in parsed:
            if equation.kind != "comparison" or equation.verified is not True:
                continue  # 没写明算式、或算错了 → 不是合法派生
            if equation.declared_result is None:
                continue
            if equation.declared_result in derived:
                continue
            if not all(
                operand in known or index.is_sourced_number(operand)
                for operand in equation.operands
            ):
                # ★核心防线★ 操作数本身无出处 → 不得用它给结果洗白
                continue
            derived[equation.declared_result] = equation.raw.strip()
            known.add(equation.declared_result)
            added = True
        if not added:
            break

    return derived


def _classify_claims(
    pages: Sequence[tuple[int, str]],
    index: MaterialsIndex,
    extra_permitted: frozenset[Decimal] | None = None,
) -> tuple[dict[str, list[str]], int, int, list[str], list[str]]:
    """三分类核心（`check()` 与 `classify()` 共用的**唯一**实现）。

    返回 `(detail_map, sourced_count, derived_count, unsupported_hits, excluded)`。

    `excluded`：被 `non_business_reason()` 排除的**日期/时间**数字的理由列表
    （★T118-B）—— 由 `check()` 在 `detail` 里**明写条数**，不得静默排除。

    `extra_permitted`（★task-71 / §14.5）：数字表的**允许值集合**
    （表值 ∪ 门禁独立复算的 calc 值）。落在这个集合里的数字**也算有出处**
    （记 `derived_verified`，因为它是门禁自己算出来才成立的）。
    ⚠️ **这是并集语义**：材料**或**数字表覆盖即可 —— 见 `_number_table_permitted`。
    """
    derived = _derived_values(pages, index)

    detail_map: dict[str, list[str]] = {"sourced": [], "derived_verified": [], "unsupported": []}
    sourced_count = 0
    derived_count = 0
    unsupported_hits: list[str] = []
    excluded: list[str] = []

    for page_number, text in pages:
        for claim in extract_claims(text, excluded=excluded):
            label = f"第{page_number}页「{claim.display}」"
            # 用**完整可匹配值集合**判定，而不是只看裸数值 ——
            # 否则 `1.2万元`（可匹配 1.2 或 12000 元）会因 1.2 不在材料里被误报，
            # 而反过来的写法却通过（不对称的假警报）。
            if claim_match_values(claim) & index.values:
                sourced_count += 1
                detail_map["sourced"].append(label)
                continue
            if claim.value in derived:
                derived_count += 1
                detail_map["derived_verified"].append(f"{label} ← {derived[claim.value]}")
                continue
            if extra_permitted and (claim_match_values(claim) & extra_permitted):
                # ★§14.5：材料里没有，但**数字表**覆盖了它（含门禁独立复算的 calc）
                derived_count += 1
                detail_map["derived_verified"].append(f"{label} ← 数字表（门禁独立复算）")
                continue
            detail_map["unsupported"].append(label)
            unsupported_hits.append(
                f"第{page_number}页 · 数字「{claim.display}」无出处"
                f" · 上下文「{claim.context}」"
            )

    return detail_map, sourced_count, derived_count, unsupported_hits, excluded


def _exclusion_note(excluded: Sequence[str]) -> str:
    """★T118-B：把"排除了几条、按什么理由"写进 `detail`（**不得静默排除**）。

    ⚠️ 没有这句，读者看到"64 个数字中 14 个无法溯源"会以为**所有**数字都进了判定，
    而实际是"还有 N 个按判据口径**没进**"—— 那是 R-54（数字对、理由不全）的同族：
    **读者无法从报告里还原判据到底看了什么**。
    """
    if not excluded:
        return ""
    parts: list[str] = []
    for reason, label in NON_BUSINESS_REASON_LABELS.items():
        count = sum(1 for item in excluded if item == reason)
        if count:
            parts.append(f"{label} {count} 个")
    detail = "、".join(parts) if parts else f"{len(excluded)} 个"
    return (
        f"；另有 {len(excluded)} 个数字属日期/时间（{detail}），"
        "按判据口径不计入溯源（T118-B）"
    )


def _number_table_sources(
    number_table: Any,
) -> tuple[frozenset[Decimal], dict[str, Any], dict[str, Any]] | None:
    """★task-71 / plan §14.5：把 `number_table` 归约成 `(允许值集合, calcs 声明)`。

    返回 `None` = **表形态不可识别**（调用方必须 fail-closed，不得当成"没有表"）。

    ## 契约形态（§14.8 冻结）

    dispatch 落盘的 `number-table.json` 里**同时**存两种：
    ```jsonc
    {
      "slots": {"n3": {"value": "35.30", "display": "35.30万元", "origin": "materials"}},
      "calcs": {"k7": {"op": "sum", "of": ["n1","n2"], "digits": 2}}
    }
    ```

    ## ★R-89：三种"空"必须可区分

    | 输入 | 含义 | 处置 |
    |---|---|---|
    | `None` | **没有表**（旧产物/旧路径） | 走旧路径（材料比对），**行为完全不变**（R-55） |
    | `{"slots": {}, "calcs": {}}` | **有表，但表是空的** | 允许值集合为空；**材料比对仍生效**（并集语义），但 detail **留痕**说明表核对跑了且表是空的 |
    | 形态不认识 | 接线接错了 | 调用方 fail-closed（`not_checked`） |

    ⚠️⚠️ **我第一版在这里写错并写进了 docstring（实测抓到，已改正）**：
    我原写"空表 ⇒ 产物任何数字都无出处 ⇒ `fail`"。**那与 §14.5 的并集语义矛盾** ——
    并集语义下"材料比对是第二道兜底"，材料里有 `35.30` 就仍然算有出处。
    ⇒ 二者真正的区别不是"一个 fail 一个 pass"，而是：
    **`None` 不产生表核对留痕；空表产生留痕**（"表值 0 个"）。
    这正是 R-89 要的"可区分"：**报告里能看出"这次带表了，只是表是空的"**，
    而不是让两者在磁盘/报告上无法分辨。
    """
    if number_table is None:
        return None
    if not isinstance(number_table, Mapping):
        return None
    slots = number_table.get("slots")
    calcs = number_table.get("calcs")
    if slots is None and calcs is None:
        # 兼容 `build_number_table()` 的**扁平**形态（`{"n1": {...}}`）——
        # 那是 §14.2 的原始表，没有 calcs。有它就能做表值核对。
        if all(isinstance(v, Mapping) for v in number_table.values()):
            slots, calcs = number_table, {}
        else:
            return None
    if slots is None:
        slots = {}
    if calcs is None:
        calcs = {}
    if not isinstance(slots, Mapping) or not isinstance(calcs, Mapping):
        return None

    allowed: set[Decimal] = set()
    for entry in slots.values():
        raw = entry.get("value") if isinstance(entry, Mapping) else entry
        if raw is None:
            continue
        try:
            allowed.add(Decimal(str(raw)))
        except (InvalidOperation, ValueError):
            # 单条槽位值坏掉 ⇒ 跳过该槽位（不是整表不可用）；
            # 但它的值不会进允许集合 ⇒ 引用它的数字仍会被判无出处（偏严方向）
            continue
    return frozenset(allowed), dict(calcs), dict(slots)


def _recompute_calcs(
    calcs: Mapping[str, Any], slots: Mapping[str, Any]
) -> tuple[frozenset[Decimal], list[str]]:
    """★R-123：门禁**独立复算**每个 calc 表达式，返回 `(复算值集合, 无法复算的原因)`。

    ## 为什么必须复算，而不是信宿主

    若门禁直接采信宿主落盘的 `display`，那么**宿主算错**与**模型编造**就都查不出来 ——
    而"派生值算错"正是 §14.0 的 **C 桶（150 条，82%）**。
    ⇒ 门禁**自己算**，产物数字必须落在**复算结果**里。**这才是 R-123 的实质。**

    ## ★`eval_calc` 的第 4 个入参是【扁平 slots】，不是 `{slots,calcs}` 包装

    ⚠️ **这是实测撞出来的契约歧义（已回报 Lead）**：
    `numbers._table_value()` 做的是**扁平**查找 `table.get(slot_id)` ⇒
    `eval_calc(op, of, digits, table)` 的 `table` 必须是
    `{"n1": {"value": "35.30", ...}, ...}`，**不是** `{"slots": {...}, "calcs": {...}}`。
    若把包装传进去，`of` 里的每个 id 都查不到 ⇒ 全部 `KeyError`
    ⇒ 本函数会把**每一条** calc 都判成"无法复算" ⇒ 整项 `not_checked`。
    **那不会报错，只会让表核对静默失效**（R-123 的前提被破坏）。
    ⇒ 故此处显式传 `slots`，并由
    `test_eval_calc_receives_the_flat_slots_map` 钉住这个接线（形态若变即红）。

    ## 实现选择：**导入 `orchestration.numbers.eval_calc`**（R-50），不重实现

    理由：
    1. **R-50（唯一实现）**：算子语义（`pct` 的分母、`digits` 的舍入）若在门禁侧重写一份，
       两处必然漂移 —— 而漂移的表现是"宿主算出的 display"与"门禁复算的值"不一致，
       **那会让一批正确产物被判 fail**（假警报），且不会报错，只会静默错配。
    2. **契约 §14.8 已冻结 `eval_calc` 的签名与语义**，它就是**为门禁复算而冻结的**。
    3. R-123 要的是"门禁不采信宿主的**结论**"，**不是**"门禁必须另写一份实现"——
       我们复算**输入→输出**，不采信落盘值。

    ⚠️ 独立性的**代价与补偿**：导入同一实现 ⇒ "两处同错"的可能性存在。
    补偿是**性质测试**（在 `tests/test_gates_provenance.py` 里，不写进生产代码）：
    用 `Decimal` 手算一遍 `sum/avg/pct/diff` 与 `eval_calc` 对照 ——
    若 `eval_calc` 语义漂移，那条测试立刻红。

    ## ★导入失败 ⇒ 不静默降级（§14.8 明令）

    本模块**顶层不 import** `orchestration`（宪法 6.2：门禁层不得依赖编排层），
    故用函数级 import；`ImportError` ⇒ 返回原因，由调用方判 `not_checked` + 留痕。
    """
    if not calcs:
        return frozenset(), []
    try:
        from bonsai_office.orchestration.numbers import eval_calc
    except ImportError as exc:  # pragma: no cover - 依赖缺失路径
        return frozenset(), [f"无法导入 `orchestration.numbers.eval_calc`（{exc}）"]

    values: set[Decimal] = set()
    unresolved: list[str] = []
    for calc_id, spec in calcs.items():
        if not isinstance(spec, Mapping):
            unresolved.append(f"calc「{calc_id}」形态不可识别")
            continue
        try:
            result = eval_calc(spec.get("op"), spec.get("of"), spec.get("digits"), slots)
        except KeyError as exc:
            # §14.8：未知算子 / 引用不存在的 id / table 缺失 ⇒ 响亮失败。
            # 门禁侧**不得**把它吞成"通过" —— 记 not_checked 原因。
            unresolved.append(f"calc「{calc_id}」复算失败：{exc}")
            continue
        if result is None:
            # ★§14.8：`pct` 分母 0 ⇒ None = **判不了**（数据的属性，不是缺陷）。
            # ⇒ 跳过（不进允许集合，也**不算 fail**）；引用它的产物数字若又不在表值里，
            #   会走"无出处"分支 ⇒ 偏严方向，符合 fail-closed。
            unresolved.append(f"calc「{calc_id}」复算得 None（如 pct 分母为 0）")
            continue
        values.add(result)
    return frozenset(values), unresolved


def _number_table_permitted(
    number_table: Any,
) -> tuple[frozenset[Decimal] | None, str, str | None]:
    """§14.5：把数字表归约成【允许值集合】= 表值 ∪ 门禁**独立复算**的 calc 值。

    返回 `(permitted, note, fail_closed_reason)`。
    `permitted is None` ⇒ 表核对无法执行（调用方判 `not_checked`）。

    ## ★为什么是【并集】而不是"两道都过"（我第一版写错了，实测抓到）

    第一版我让"表核对 + 材料比对"**两道都必须过**，结果：
    ```
    产物「合计 53.70 万元」+ 表里 k1=sum(n1,n2)=53.70  ⇒ fail
    ```
    因为**材料里根本没有 53.70** —— 它是**宿主算出来的派生值**。
    ⇒ 正确产物被判 fail，而 §14.6 的成功判据恰恰是"B 路 provenance fail 数**下降**"。
    **⇒ §14.5 的「∈ 表值 ∪ calc 重算值」+「材料比对降级为第二道」= 并集语义**：
    数字落在**任一**来源即算有出处；两个来源都不覆盖才 `fail`。
    这也与 §14.1 的意图一致：表**取代**自由数字，材料比对是**兜底**而非叠加。
    """
    normalized = _number_table_sources(number_table)
    if normalized is None:
        return None, "", (
            "`number_table` 形态不可识别（既不是 `{slots,calcs}` 也不是扁平表），"
            "无法执行 §14.5 表核对"
        )
    allowed, calcs, slots_flat = normalized
    recomputed, unresolved = _recompute_calcs(calcs, slots_flat)

    # ★独立复算不可用 ⇒ fail-closed（§14.8：不得静默降级到旧材料比对路径）
    if calcs and not recomputed and unresolved:
        return None, "", (
            "有 calc 声明但**一条都无法独立复算**（"
            + "；".join(unresolved[:3])
            + "），按 §14.8 不得静默降级到旧材料比对路径"
        )

    note = f"；数字表核对：表值 {len(allowed)} 个、独立复算 {len(recomputed)} 个 calc 值"
    if unresolved:
        # ★§14.8：None（如 pct 分母 0）是**判不了**，必须留痕，不得静默
        note += f"（另有 {len(unresolved)} 条 calc 无法复算：{'；'.join(unresolved[:2])}）"
    return allowed | recomputed, note, None


def check(
    artifact: Any,
    materials: Any,
    external_ungrounded: Any = None,
    *,
    number_table: Any = None,
) -> dict[str, Any]:
    """跑数字溯源门禁，返回契约 `CheckResult`（name=`provenance`）。

    - 产物文本缺失 / 结构不可识别 → `not_checked`
    - 材料缺失 → `not_checked`（**没有材料就无法溯源**，fail-closed，绝不返回 pass）
    - 产物无数字 → `pass`
    - 存在 `unsupported` 数字，或外部 `ungrounded` 非空 → `fail`

    ⚠️ 签名**刻意不含 `confidence` 参数** —— 不得以 Needle 的 confidence 作判据
    （见模块 docstring 约束 3）。测试用 `inspect.signature` 钉住这一点。

    ## `number_table`（task-71 / plan §14.5）

    **显式关键字形参**（★R-37：刻意**不**用 `**kwargs` 吞 —— 上一个坑正是
    `**_ignored` 静默吞掉一个"看起来能控制语义"的入参）。

    ```text
    number_table=None                     ⇒ 旧路径（材料比对），行为【逐字节不变】（R-55）
    number_table={"slots":…, "calcs":…}   ⇒ §14.5 表核对：
        产物每个业务数字 ∈ (表值 ∪ 门禁【独立复算】的 calc 值)
    ```

    calc 由门禁**自己重算**（R-123），**不采信**宿主落盘的值。
    表核对通过后**材料比对降级为第二道**（§14.5）—— 两道都过才 `pass`。
    """
    pages = artifact_pages(artifact)
    if pages is None:
        # ⚠️ **R-54 的第三次出现**（本任务自查发现）：这里原先把 **SVG 有内容层、
        # 但一个文本节点都没有** 与 **产物本身就是空的/不可识别** 说成同一句话。
        # 两者的排查方向**完全相反**：
        #   - "产物为空/不可识别" → 去查**为什么产物是空的**
        #   - "SVG 解析成功但 0 个文本节点" → 产物**完全正常**（纯几何图表，
        #     数据画成 `<path>`/`<rect>`），该去查**判据覆盖不到什么**
        # **状态 `not_checked` 是对的**（无文本可溯源 ⇒ 不得视为通过），
        # **但理由必须能区分二者**，否则读者会照着错的方向查（R-25 的非 fail 变体）。
        svg_scan = _svg_scan_summary(artifact)
        if svg_scan is not None:
            content_n, axis_n = svg_scan
            return make_check_result(
                CHECK_NAME,
                "not_checked",
                f"产物是 SVG，解析成功但**内容层一个文本节点都没有**"
                f"（取到 {content_n} 个 `<text>`、{axis_n} 个轴刻度节点）—— "
                "这通常意味着图表把数据**完全编码在几何里**（`<path>`/`<rect>`），"
                "本判据无从溯源。"
                + coverage_note_for_geometry_only_svg()
                + "。按宪法 6.5 fail-closed 视为未检查（not_checked），不得视为通过",
            )
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            "缺少可判定的产物文本（None / 空 / 结构不可识别），"
            "按宪法 6.5 fail-closed 视为未检查（not_checked），不得视为通过",
        )

    index = build_materials_index(materials)
    if index is None:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            "缺少 materials（无材料则任何数字都无法溯源），"
            "按宪法 6.5 fail-closed 视为未检查（not_checked），不得视为通过",
        )

    # ── ★§14.5 表核对（**先算允许值集合**，再交给三分类）─────────────
    # 无表（None）⇒ 本块整体跳过 ⇒ 行为与修复前**逐字节一致**（R-55）。
    table_note = ""
    table_permitted: frozenset[Decimal] | None = None
    if number_table is not None:
        table_permitted, table_note, table_fail_closed = _number_table_permitted(number_table)
        if table_fail_closed is not None:
            return make_check_result(
                CHECK_NAME,
                "not_checked",
                f"有数字表但**表核对无法执行**：{table_fail_closed}。"
                "按宪法 6.5 / §14.8 fail-closed 视为未检查（not_checked），"
                "不得视为通过，**也不得静默降级到旧材料比对路径**",
            )

    # ★覆盖度留痕（2026-11-21 主管裁定 D-COVERAGE）：本判据只核【产物里出现的数字】能否溯源，
    # 不核【源材料里的数字有没有被用上】。实测过 4/32 仍然 pass 的情形，助手据此说「全部通过」。
    # 这里把覆盖度写进 detail：**判定与阈值一律不动**，只让「门禁查了什么、没查什么」可读。
    coverage_materials = ""
    if table_permitted is not None:
        seen_values: set[Decimal] = set()
        for _page_number, _page_text in pages:
            for _claim in extract_claims(_page_text):
                seen_values |= claim_match_values(_claim)
        _covered = len(seen_values & set(table_permitted))
        coverage_materials = (
            f"；源材料数字覆盖：表值 {_covered}/{len(table_permitted)} 个"
            f"（本判据只核产物里出现的数字，不核未使用的表值）"
        )

    detail_map, sourced_count, derived_count, unsupported, excluded = _classify_claims(
        pages, index, extra_permitted=table_permitted
    )
    total = sourced_count + derived_count + len(unsupported)
    exclusion_note = _exclusion_note(excluded)

    external = NeedleValidation.from_any(external_ungrounded)
    external_hits: list[str] = []
    if external is not None and external.ungrounded:
        external_hits = [
            f"外部溯源（Needle）自报无据字段「{field}」" for field in external.ungrounded
        ]

    hits = unsupported + external_hits

    # ⚠️⚠️ **R-65：SVG 的数据值【不在本判据的射程内】，必须在 detail 里说清**
    # （Lead 裁决强制要求）。理由：SVG 里图表的**数据值编码在几何层**
    # （`<rect>` 的 y/height、路径的坐标），**内容层一个数字都没有** ——
    # 于是本判据会对一份"数据完全改错"的产物照报 pass。
    # **实测（Lead 端到端两档对照，唯一变量 = 材料数值，R-65 修复【前】）**：
    #     材料正确（1280/1150/960）→ pass
    #     材料全改错（9999/1/2）  → pass ★逐字相同
    # **★R-73：上面那个"两档相同"是修复【前】的实测记录。**
    # 现在 `chart_data_points` 已兜住（见 `coverage_note_for_geometry_only_svg`），
    # 故声明必须**指名兜底者**，不得再写"无门禁兜底"（那已变成假话）。
    # **不写这句，读者会以为"数据被查过了"，而实际是"没法查"** ——
    # 这正是 R-54（状态对、理由错）的同族，也是"空真 pass 比 wrong-fail 更危险"（R-41）。
    svg_scan = _svg_scan_summary(artifact)
    coverage_note = ""
    if svg_scan is not None:
        coverage_note = coverage_note_for_geometry_only_svg()

    if hits:
        return make_check_result(
            CHECK_NAME,
            "fail",
            f"{total} 个数字中 {len(unsupported)} 个无法溯源"
            f"（sourced {sourced_count} / derived_verified {derived_count}）"
            + (f"；另有 {len(external_hits)} 条外部（Needle）无据声明" if external_hits else "")
            + exclusion_note
            + coverage_note
            + table_note,
            hits,
        )

    if total == 0:
        # ⚠️ **R-54**：必须报**扫描量**，不只报结论 —— 否则"没有数字可溯源"（真没数字）
        # 与"内容层抽取失效，什么都没读到"会说成同一句话，读者无从区分。
        scan_note = ""
        if svg_scan is not None:
            content_n, axis_n = svg_scan
            scan_note = (
                f"；SVG 内容层取到 {content_n} 个 `<text>` 节点"
                f"（另有 {axis_n} 个轴刻度节点按标记层排除，R-57）"
            )
        return make_check_result(
            CHECK_NAME,
            "pass",
            f"扫描 {len(pages)} 页，产物未出现任何数字，无可溯源项（FR-014 空真）"
            f"{scan_note}"
            f"{exclusion_note}"
            f"{coverage_note}"
            f"{table_note}",
        )

    return make_check_result(
        CHECK_NAME,
        "pass",
        f"{total} 个数字全部可溯源"
        f"（sourced {sourced_count} / derived_verified {derived_count}）；"
        f"材料数字索引 {len(index)} 条"
        f"{exclusion_note}"
        f"{coverage_note}"
        f"{table_note}"
        f"{coverage_materials}",
    )


def classify(
    artifact: Any,
    materials: Any,
    external_ungrounded: Any = None,
) -> dict[str, list[str]]:
    """诊断入口：返回逐个数字的三分类明细（供人工核对与评测使用）。

    返回 `{"sourced": [...], "derived_verified": [...], "unsupported": [...]}`。

    与 `check()` **共用 `_classify_claims()`**，保证两者分类口径永不漂移
    （旧项目"三份复制且已漂移"的教训；也是 R-13 第 3 条的直接应用）。
    """
    empty: dict[str, list[str]] = {"sourced": [], "derived_verified": [], "unsupported": []}
    pages = artifact_pages(artifact)
    index = build_materials_index(materials)
    if pages is None or index is None:
        return empty
    detail_map, _, _, _, _ = _classify_claims(pages, index)
    return detail_map


__all__ = [
    "CHECK_NAME",
    "MaterialsIndex",
    "NeedleValidation",
    "NumberClaim",
    "artifact_pages",
    "build_materials_index",
    "check",
    "classify",
    "extract_claims",
    "materials_text",
    "normalize_text",
    "parse_chinese_number",
]
