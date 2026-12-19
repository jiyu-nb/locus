"""请求拆解（T040）：自然语言办公请求 → 确定性执行清单。

## 本模块的定位

plan §13.7 有一条明确的**负结果**：旧项目把"请求解析"蒸馏给 45M 的 Needle，
结果 **0/20**。故解析层**保留确定性规则**，不交给模型。本模块因此是**纯函数**：
同样的输入必然得到同样的清单，无随机、无模型、无 I/O。

模型（含 Needle 路由）只能在两个地方出现，且都不改变本模块的拆解结果：

1. 当请求**没有任何可识别的产物类型词**时（真实评测池里占 51/142），
   由 `dispatch` 邀请路由器给出类型意见 —— 本模块只负责如实标注
   `intent` 与 `all_types_explicit=False`，不猜；
2. 路由器可用时，`dispatch` 会跳过 LLM 调用（见 `dispatch.py`）。

## 页数语义（FR-011）：四种，禁止模糊处理

| 中文措辞 | mode | 契约字段 |
|---|---|---|
| `8页` / `共8页` / `8页的` | `exact` | value |
| `至少8页` / `不少于8页` / `8页以上` | `at_least` | value |
| `不超过8页` / `最多8页` / `8页以内` / `控制在8页以内` | `at_most` | value |
| `8页左右` / `大约8页` / `8页上下` | `approximately` | value(+tolerance) |

`source_span` 保存**原文片段**（含位置信息），供人工核对解析是否正确 ——
这是"可追溯"要求在解析层的落地。注意 `第3页` 这类**序数**必须排除，
否则「第一页写标题，第二页写原则」会被误读成"大约 2 页"。

## 与真实评测池的对照（不是玩具样例）

`data/eval/office_eval.jsonl`（142 条真实中文办公请求）：

- 其中 **30 条**带金标注 `constraints.page_count`，本模块的解析结果与它**逐条一致**
  （由 `tests/test_orchestration.py` 自动比对，不是人工挑的）；
- 真实池里 `exact` 与 `at_least` 的出现次数均为 **0**（`grep` 核实：
  `至少`/`不少于`/`不低于`/`最少`/`以上` 全池 0 命中）。这两种语义**只能**用
  构造用例覆盖 —— 这一点在回报里如实说明，不假装有真实样例。
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from bonsai_office.orchestration.checklist import Checklist, ChecklistItem
from bonsai_office.orchestration.router import Router, get_router

#: 四种页数语义（契约 `CountConstraint.mode` 的枚举）。
PAGE_COUNT_MODES: tuple[str, ...] = ("exact", "at_least", "at_most", "approximately")

#: `mode=approximately` 而未给出 tolerance 时的判定容差。
#:
#: ⚠️ 这是**本模块引入的默认值**，契约没有规定。理由：「8页左右」若按容差 0 判定
#: 就等价于 exact，等于丢掉了"近似"语义（FR-011 要求四种语义都能兑现）。
#: 真实池里唯一一条近似请求（`eval-sup-cm9_006`「10页左右」）只标了
#: `{"mode":"approximately","value":10}`，没有 tolerance，故必须有个默认。
#: 取 1 是最保守的解读。**若开发者认为该默认值不当，改这一处即可**。
DEFAULT_APPROX_TOLERANCE = 1

#: 产物类型识别的关键词表（**确定性**，不用模型）。
#:
#: 只收"点名要什么文件/什么图形"的词。刻意的取舍：不收 `表格`（既可能指 xlsx，
#: 也可能指文档内嵌表格 —— 实测 `eval-agr6_001-*-002`「做成一张表」的金标注是
#: `docx`）、不收 `说明`/`简报`/`报告`（语气词，非类型词，实测会误判 `pptx` 任务）。
#: 代价：产物类型**未点名**时本模块不猜（真实池 142 条里 51 条属此情况），
#: 交给路由器/LLM。**宁可不猜，不猜错**（宪法 6.5）。
ARTIFACT_TYPE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "pptx": ("ppt", "幻灯片", "演示文稿"),
    "xlsx": ("excel", "xlsx", "电子表格", "工作表"),
    # 「图表」「对比图」由 SPEC 004 FR-P3-01 追加：普通口语里"做一张图表"
    # 就是 chart 请求。它们是**泛词** —— 需 FR-P3-05 的容器抑制配合，
    # 否则 `做一份 Word 文档，正文里放一张图表。` 会被拆成 chart+docx。
    "chart": ("柱状图", "柱形图", "饼图", "折线图", "图表", "对比图"),
    "docx": ("word", "docx", "文档"),
}

#: 类型识别的优先顺序：越靠前越具体。命中多个 → 取第一个，
#: 并如实记入 `intent`（人工可核对）。
_TYPE_PRIORITY: tuple[str, ...] = ("pptx", "xlsx", "chart", "docx")

#: 容器型产物：一份文档 / 幻灯片 / 表格**里面**放图（SPEC 004 FR-P3-05）。
_CONTAINER_TYPES: tuple[str, ...] = ("pptx", "docx", "xlsx")

#: `chart` 关键词里的**泛词** —— 既可能指独立成图，也可能只是容器内的附图。
#: 具体图形词（柱状图 / 柱形图 / 饼图 / 折线图）不在此列：命中即保留 chart，
#: 与本期之前的行为逐字一致（FR-P3-05 末句）。
_CHART_GENERIC_KEYWORDS: tuple[str, ...] = ("图表", "对比图")

#: 「独立成图」标记词：出现任一个时，泛词仍算独立 chart（FR-P3-05 原文的四词）。
_CHART_STANDALONE_MARKERS: tuple[str, ...] = ("单独", "独立", "另开", "另存")

# ---------------------------------------------------------------------------
# 页数语义
# ---------------------------------------------------------------------------

#: 序数前缀：`第3页` / `第三页` 不是页数约束。
_ORDINAL_PREFIX = r"(?<!第)"

#: 中文数字（用于 `页数控制在一页` 这类表述，真实池实测 4 例）。
_CN_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

#: 数字捕获组：阿拉伯数字，或中文数字（`十`/`十一`/`二十`/`两` 等，1..99）。
_NUM = r"(\d{1,3}|[一二两三四五六七八九十]{1,3})"


def _to_int(token: str | None) -> int | None:
    """把捕获到的数字（阿拉伯或中文）转为 int。"""
    if token is None:
        return None
    if token.isdigit():
        return int(token)
    if token == "十":
        return 10
    if "十" in token:
        head, _, tail = token.partition("十")
        tens = _CN_DIGITS.get(head, 1) if head else 1
        ones = _CN_DIGITS.get(tail, 0) if tail else 0
        return tens * 10 + ones
    return _CN_DIGITS.get(token)


#: 每种语义的措辞。顺序有意为之：先匹"至少/不超过"，再匹"左右"，最后才匹裸数字；
#: 跨模式之间由 `parse_page_count` 取**最左**起点决定胜负。
_PAGE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "at_least",
        re.compile(
            rf"(?:至少|最少|不少于|不低于|起码)\s*{_NUM}\s*页"
            rf"|{_NUM}\s*页\s*(?:以上|起)"
        ),
    ),
    (
        # `别超过` 必须进这一支：它是真实池里的说法（`幻灯片别超过6页`，实测 5 例，
        # 且**金标注漏标**）。若只靠裸数字兜底会判成 exact —— 那是**放宽**门禁，
        # 方向错误（宪法 6.5）。
        "at_most",
        re.compile(
            rf"(?:不超过|最多|至多|不多于|别超过|不要超过|不得超过|不应超过|不能超过)\s*{_NUM}\s*页"
            rf"|{_NUM}\s*页\s*(?:以内|以下|之内)"
            # 连同尾缀一起吃掉，否则 `控制在8页以内` 的 source_span 会被截成
            # `控制在8页`（真实池金标注是 `控制在6页以内`）
            rf"|(?:控制在|限制在|限在)\s*{_NUM}\s*页\s*(?:以内|以下|之内)?"
        ),
    ),
    (
        "approximately",
        re.compile(
            rf"(?:大约|约|大概|差不多)\s*{_NUM}\s*页"
            rf"|{_NUM}\s*页\s*(?:左右|上下|前后)"
        ),
    ),
    (
        "exact",
        # 序数与区间都不是"精确 N 页"，故排除。
        # ⚠️ 裸数字只认**阿拉伯数字**：中文的「一页纸就行」是"别写太长"的口语，
        # 不是页数规格（真实池 `eval-agr6_012-docx-029` / `eval-agr6_017-docx-040`），
        # 而「页数控制在一页」走上面的 at_most 支。带限定词的才认中文数字。
        re.compile(_ORDINAL_PREFIX + r"(\d{1,3})\s*页(?!\s*[-~～至]\s*\d)"),
    ),
)

#: `8-10页` 这类**区间**表达。契约没有区间语义，故不猜测归属，
#: 只如实记为 `approximately`（区间中点）并在 `source_span` 里保留原文。
_PAGE_RANGE_RE = re.compile(r"(\d{1,3})\s*[-~～至]\s*(\d{1,3})\s*页")

#: **限上语义的动词表**，用于「模式缺口」守卫。
#:
#: 若某处出现了这些动词却紧跟着一个未被任何模式匹配的 `N页`，说明措辞方式
#: 超出当前实现 —— 绝不能靠裸数字兜底成 `exact`（那会把上限悄悄放宽，
#: 正是宪法 6.5 禁止的 fail-open）。此时**不产出约束**并打印警告，
#: 让缺口保持可见、可被审计发现。
_UNMATCHED_LIMIT_VERB_RE = re.compile(r"(超过|多于|以上|不足|低于|少于)\s*(\d{1,3})\s*页")


def _first_group(match: re.Match[str], groups: Sequence[str] | None = None) -> int | None:
    """取第一个非 None 捕获组并转为 int（支持中文数字）。"""
    for index, group in enumerate(match.groups(), start=1):
        if group is not None:
            return _to_int(group)
    return None


def parse_page_count(text: str) -> dict[str, Any] | None:
    """解析页数语义。返回契约 `CountConstraint` 形状的 dict，或 `None`。

    含 `source_span`（原文片段），供人工核对。**不做任何猜测**：
    没有可识别的页数表述就返回 `None`（= 请求未提出该约束）。
    """
    if not text:
        return None

    # 区间（`8-10页`）先判：契约没有区间语义，若先跑 exact 会把 `10页` 误判成精确 10 页
    range_match = _PAGE_RANGE_RE.search(text)
    range_span: tuple[int, int] | None = (
        (range_match.start(), range_match.end()) if range_match else None
    )

    best: tuple[int, str, re.Match[str], int] | None = None
    for mode, pattern in _PAGE_PATTERNS:
        for match in pattern.finditer(text):
            value = _first_group(match)
            if value is None or value < 1:
                continue
            # 落在区间表达式内部 → 不是独立的页数表述，跳过
            if range_span and range_span[0] <= match.start() < range_span[1]:
                continue
            if best is None or match.start() < best[3]:
                best = (value, mode, match, match.start())
            break  # 每种模式只取第一处（最左）命中

    # 模式缺口守卫：出现限上/限下动词 + 数字，而该数字**另被其它模式认领**时，
    # 说明措辞超出当前实现 —— 一律不产出约束。
    #
    # ⚠️ 为什么必须拦：`篇幅不足20页` 里的 `20页` 会被 exact 支捕获成"精确 20 页"，
    # 那是把用户的**上限**读成了精确值，方向错误的 fail-open（宪法 6.5 禁止）。
    # 判据是这个动词**紧邻在数字之前**（`gap.start() < best.start()`）；
    # `不超过12页`（动词被 at_most 整体认领、起点更早）不会被误判。
    gap = _UNMATCHED_LIMIT_VERB_RE.search(text)
    if gap and (best is None or gap.start() < best[3]):
        print(
            f"⚠️ planner.parse_page_count：检测到未被识别的页数措辞 {gap.group(0)!r}，"
            "按 fail-closed 不产出页数约束（请扩充 _PAGE_PATTERNS 的措辞表）",
            file=sys.stderr,
        )
        return None

    if best is not None:
        value, mode, match, _ = best
        return {"mode": mode, "value": value, "source_span": text[match.start():match.end()]}

    if range_match:
        low, high = int(range_match.group(1)), int(range_match.group(2))
        return {
            "mode": "approximately",
            "value": round((low + high) / 2),
            "tolerance": max(1, round((high - low) / 2)),
            "source_span": range_match.group(0),
        }

    return None


def page_count_satisfied(
    constraint: dict[str, Any] | None, actual_pages: int
) -> tuple[bool, str]:
    """判定实际页数是否兑现了页数语义。返回 `(是否满足, 判定说明)`。

    这是 FR-011「四种语义都要正确**满足**」的判定侧；解析侧只负责 `mode`/`value`。
    说明文本直接用于质控报告的 `count_semantics` 检查项 detail。
    """
    if not constraint:
        return True, "请求未提出页数约束，不作判定"
    mode = constraint.get("mode")
    value = constraint.get("value")
    if mode not in PAGE_COUNT_MODES or not isinstance(value, int):
        # 约束本身不完整 → fail-closed：判为**不满足**，由上层记 not_checked/fail。
        return False, f"页数约束不完整，无法判定：{constraint!r}（fail-closed，宪法 6.5）"

    if mode == "exact":
        ok = actual_pages == value
        return ok, f"要求精确 {value} 页，实际 {actual_pages} 页"
    if mode == "at_least":
        ok = actual_pages >= value
        return ok, f"要求至少 {value} 页，实际 {actual_pages} 页"
    if mode == "at_most":
        ok = actual_pages <= value
        return ok, f"要求不超过 {value} 页，实际 {actual_pages} 页"

    tolerance = constraint.get("tolerance")
    if not isinstance(tolerance, int):
        tolerance = DEFAULT_APPROX_TOLERANCE
    ok = abs(actual_pages - value) <= tolerance
    return ok, f"要求约 {value} 页（容差 ±{tolerance}），实际 {actual_pages} 页"


# ---------------------------------------------------------------------------
# 字数 / 语言 / 其它约束
# ---------------------------------------------------------------------------

_WORD_MAX_RE = re.compile(
    r"(\d{2,6})\s*字\s*(?:以内|以下|之内)|(?:最多|不超过)\s*(\d{2,6})\s*字"
)
_WORD_MIN_RE = re.compile(r"(?:至少|最少|不少于|不低于)\s*(\d{2,6})\s*字")
_WORD_APPROX_RE = re.compile(r"(\d{2,6})\s*字\s*(?:左右|上下)")


def parse_word_count(text: str) -> dict[str, Any] | None:
    """解析字数约束。返回契约 `word_count`（仅 min/max 两个键）。"""
    if not text:
        return None
    result: dict[str, Any] = {}

    maximum = _WORD_MAX_RE.search(text)
    if maximum:
        result["max"] = _first_group(maximum)
    minimum = _WORD_MIN_RE.search(text)
    if minimum:
        result["min"] = _first_group(minimum)
    if "max" not in result and "min" not in result:
        approximate = _WORD_APPROX_RE.search(text)
        if approximate:
            # 近似字数没有契约字段可承载容差，按"上限"处理并在 report 里可回溯原文
            result["max"] = int(approximate.group(1)) + 50
    return result or None


_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def parse_language(text: str) -> str:
    """请求语言。含中日韩表意字符 → `zh`，否则 `en`。"""
    return "zh" if _CJK_RE.search(text or "") else "en"


#: 章节枚举的引导式：`第一，…` / `二是…` / `一、…` / `最后，…`。
_SECTION_ENUM_RE = re.compile(
    r"[；;。\n，,、]?\s*(?:第\s*[一二两三四五六七八九十\d]{1,2}\s*[，,、是:]"
    r"|[一二两三四五六七八九十\d]{1,2}\s*[、，,是:]"
    r"|最后[，,、:]?)\s*([^；;。\n]{2,24})"
)

#: 章节名末尾的动词/虚词，去掉后才是"章节名"。
_SECTION_TRAILING_RE = re.compile(r"(写|要|放|做|出|给出|列出|说明|是|的|吧|就行|即可|就行。)+$")


def parse_required_sections(text: str) -> list[str]:
    """抽取请求**逐条点名**的章节/页序（`第一，写背景` / `二是收益情况` / `最后，给结论`）。

    ⚠️ 覆盖率有限且**宁可漏、不可错**：只认引导式枚举，输出因此是"用户明确点出的
    条目序列"的字面子串。真实评测池 142 条中约 1/3 的请求含此类枚举，
    但抽取出的片段是**口语片段**（如 `把下面几个来源的数合到一张表里`），
    直接当"必须出现的章节"会误伤合格产物。故本函数的结果**只作人工核对线索**，
    不应当作硬门禁判据 —— 这一点在回报中列为待裁决项。
    """
    if not text:
        return []
    found: list[str] = []
    for match in _SECTION_ENUM_RE.finditer(text):
        clause = match.group(1).strip()
        clause = _SECTION_TRAILING_RE.sub("", clause).strip(" ，,、；;:：的了")
        if 2 <= len(clause) <= 18 and clause not in found:
            found.append(clause)
    return found


_MUST_INCLUDE_RE = re.compile(r"(?:必须|一定要|务必)[^；;。\n]{0,8}?包含\s*([^；;。\n]{2,40})")
_NUMBER_TOKEN_RE = re.compile(r"\d+(?:\.\d+)?")


def parse_must_include_numbers(text: str) -> list[str]:
    """抽取"必须出现的数字/指标"。

    ⚠️ 真实评测池里此类表述为 **0 例**（`必须包含`/`务必包含`全池无命中），
    故本函数**未经真实语料验证**，仅按契约 `must_include_numbers` 造了最小实现。
    如实标注，不假装它可用。
    """
    if not text:
        return []
    found: list[str] = []
    for match in _MUST_INCLUDE_RE.finditer(text):
        for token in _NUMBER_TOKEN_RE.findall(match.group(1)):
            if token not in found:
                found.append(token)
    return found


# ---------------------------------------------------------------------------
# 产物类型识别
# ---------------------------------------------------------------------------


def _suppress_embedded_chart(matched: list[str], lowered: str) -> list[str]:
    """FR-P3-05 最小防误路由：泛词只是文档/幻灯片内的附图时，不新增 `chart`。

    ## 规则（SPEC 004 §7.2 FR-P3-05，逐条实现）
    请求已点名 `pptx` / `docx` / `xlsx` 之一，且 `chart` 的命中**只**来自泛词
    （「图表」「对比图」），又没有「单独」「独立」「另开」「另存」等独立成图字样
    ⇒ 把 `chart` 从结果里去掉。

    ## 为什么是「抑制」而不是「重排优先级」
    `_TYPE_PRIORITY` 里 `chart` 排在 `docx` 之前。朴素加词后
    `做一份 Word 文档，正文里放一张图表。` 会同时命中 chart 与 docx；重排只能改顺序，
    仍会落成 `['chart','docx']` 两条产物 —— 而 FR-P3-05 要求的是**只有一条** `docx`
    （P3-3 的判据是 `== ['pptx']` / `== ['docx']`，长度必须为 1）。
    抑制是唯一能满足"不新增 chart"这个措辞的实现：命中从一开始就不发生。

    ## 边界（刻意保留，别当漏洞补）
    * **具体图形词**（柱状图/柱形图/饼图/折线图）不参与抑制：`把数字做成柱状图放进
      Word 文档` 仍是 `['chart','docx']`，与本期之前逐字一致（FR-P3-05 末句）。
    * **无容器类型**时不抑制：`把材料里的三个数字做成一张柱状对比图。` → `['chart']`。
    * 这是**最小**规则：不判断"图表"在句中是否真的指附图（那需要句法分析，且会引入
      新的误判面）。宁可只覆盖 spec 点名的三种句式。
    """
    if "chart" not in matched:
        return matched
    if not any(container in matched for container in _CONTAINER_TYPES):
        return matched
    specific = [
        kw for kw in ARTIFACT_TYPE_KEYWORDS["chart"] if kw not in _CHART_GENERIC_KEYWORDS
    ]
    if any(kw in lowered for kw in specific):
        return matched
    if any(marker in lowered for marker in _CHART_STANDALONE_MARKERS):
        return matched
    return [artifact_type for artifact_type in matched if artifact_type != "chart"]


def detect_artifact_types(text: str) -> list[str]:
    """从请求文本识别产物类型（确定性关键词，`_TYPE_PRIORITY` 定序）。

    返回**全部**命中的类型（可能多个 —— 真实池里 20/142 条属"一份请求多产物"，
    正是 FR-026 / SC-008 要求的多子任务形态）。返回空列表 = 未点名，不猜。

    ⚠️ **本函数是【兜底】，不是首选路径**（FR-028 / 契约 §1.1）。
    首选是用户在 `expect.json` 里**显式声明**类型；只有声明不存在时才退回本函数。
    **它不该被"加强"**：真实办公口语用「表」「表格」「汇总表」「台账」「说明」，
    而「表」既可指 `xlsx` 也可指 `docx` —— **继续加关键词就是特例名单（O4），
    加完仍会猜错**。实测根因见契约 §1.1。
    """
    if not text:
        return []
    lowered = text.lower()
    matched = [
        artifact_type
        for artifact_type in _TYPE_PRIORITY
        if any(keyword in lowered for keyword in ARTIFACT_TYPE_KEYWORDS[artifact_type])
    ]
    return _suppress_embedded_chart(matched, lowered)


# ---------------------------------------------------------------------------
# `expect.json` —— 显式声明产物类型（FR-028 / 契约 workdir-layout.md §1.1）
# ---------------------------------------------------------------------------

#: 可在 `expect.json` 里声明的产物类型。
#:
#: ★**从 `_TYPE_PRIORITY` 派生，不新造第六张登记表**（R-50 / R-95：
#: "两处登记表是否一致"才是判据 —— 单看任何一处都是对的）。
#: 实测五张登记表当前一致（`model/prompt.py:KIND_BLOCK_GUIDE`、
#: `_TYPE_PRIORITY`、`ARTIFACT_TYPE_KEYWORDS`、`GENERATOR_SPECS`、
#: `CONTENT_ADAPTER_TABLE` 的键集合相同），故派生即等价，
#: 且**将来任何一处增删类型都会自动跟上**。
DECLARABLE_ARTIFACT_TYPES: tuple[str, ...] = _TYPE_PRIORITY


class ExpectDeclarationError(ValueError):
    """`expect.json` 存在但**非法**（契约 §1.1 情形 ③）。

    ⚠️ 它**不是** `PlanError`（那个 → 退出码 3）。契约要求这种情形是
    **退出码 2（输入错误）**：用户明确声明了意图却写错了，
    静默改用猜测会产出**用户没要的产物且用户不知道**（宪法 6.5 fail-closed）。
    """


def parse_expect_declaration(raw: str) -> list[str]:
    """解析 `expect.json` 的**文本内容**，返回声明顺序的类型列表。

    **纯函数**（不碰文件系统）—— 读取与"退出码 2"的转换由 `cli.read_expect()` 负责，
    这样本函数可被直接单测，且 planner 保持"文本 → 清单"的职责边界。

    ## 契约 §1.1 的三类非法输入（**都显式报错，不得静默退回猜测**）

    1. **JSON 解析失败**
    2. **`artifacts` 缺失 / 不是数组 / 为空**
    3. **含未知类型**（不在 `DECLARABLE_ARTIFACT_TYPES` 里）

    ## 两条刻意保留的宽松之处（契约未列为非法 ⇒ 不自行加严）

    * **重复类型允许**（`["pptx","pptx"]` ⇒ 两个 pptx 条目）。
      "声明即意图，框架照办"（契约 §1.1 末节）—— 用户要两份幻灯片是合法意图。
    * **与请求文本不一致不校验**（契约明写）：类型是**声明的意图**，
      请求文本是**描述**，两者本来就允许不精确对应。
    """
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, ValueError) as error:
        raise ExpectDeclarationError(
            f"expect.json 不是合法 JSON：{error}。"
            f"（契约 §1.1 情形③：存在但非法 ⇒ 退出码 2，**不得**静默退回关键词猜测）"
        ) from error

    if not isinstance(payload, dict):
        raise ExpectDeclarationError(
            f"expect.json 顶层必须是对象，收到 {type(payload).__name__}：{payload!r}"
        )

    unknown_keys = set(payload) - {"artifacts"}
    if unknown_keys:
        # 契约只定义了 `artifacts` 一个字段。多写字段通常是拼错（如 `artifact`），
        # 静默忽略会让用户以为声明生效了 ⇒ 显式报错。
        raise ExpectDeclarationError(
            f"expect.json 出现契约之外的字段 {sorted(unknown_keys)}；"
            f"契约 §1.1 只定义 `artifacts`"
        )

    if "artifacts" not in payload:
        raise ExpectDeclarationError(
            "expect.json 缺少必填字段 `artifacts`（契约 §1.1 格式："
            '{"artifacts": ["pptx", "docx"]}）'
        )

    declared = payload["artifacts"]
    if isinstance(declared, (str, bytes)) or not isinstance(declared, Sequence):
        raise ExpectDeclarationError(
            f"expect.json 的 `artifacts` 必须是数组，收到 {type(declared).__name__}"
        )
    if not declared:
        raise ExpectDeclarationError(
            "expect.json 的 `artifacts` 为空数组 —— 没有声明任何产物类型，"
            "无法拆解出清单条目（契约 §1.1 情形③ ⇒ 退出码 2）"
        )

    result: list[str] = []
    for index, item in enumerate(declared, start=1):
        if not isinstance(item, str):
            raise ExpectDeclarationError(
                f"expect.json 的 `artifacts[{index - 1}]` 必须是字符串，"
                f"收到 {type(item).__name__}：{item!r}"
            )
        if item not in DECLARABLE_ARTIFACT_TYPES:
            raise ExpectDeclarationError(
                f"expect.json 的 `artifacts[{index - 1}]` = {item!r} 不是允许的产物类型；"
                f"允许值：{sorted(DECLARABLE_ARTIFACT_TYPES)}（契约 §1.1）"
            )
        result.append(item)
    return result


#: 各产物类型的**回退意图短语**：`intent_for()` 拿不到用户原话时用它。
#:
#: ## ⚠️ 这个字段**进入提示词**（原注释写「仅用于人工核对」，与行为不符 —— plan.md R-59）
#: `model/prompt.py` 的 `render_prompt()` 会把它渲染成
#: `，意图 = '图形（图表）'` 这样一行**喂给模型**。实测证明它是**真实控制变量**：
#: 只换 `intent`、其余不变，模型是否交出 `chart` 块会翻转。
#:
#: 故措辞要求：**贴近用户原话**，不要写机器味的类型标签。
#: 由 `tests/test_orchestration.py::test_intent_is_a_real_prompt_input` 钉住 ——
#: **行为漂移时该测试会变红，并把你指回本注释。**
#:
#: ## ⚠️ 已知局限（R-59 未修的部分，如实留痕）
#: `intent` 在 `planner.py` 里同时被用作**审核账本**（还会拼上
#: `；多产物请求的第 1/2 项`、`；类型由路由器（needle）推断` 等），
#: **这些记账文字同样进提示词**。真正干净的修法是把两者拆成两个字段，
#: 但 `checklist.schema.json` 的 `ChecklistItem` 是 `additionalProperties: false`，
#: 且 `tests/test_orchestration.py` 有一条断言 `"路由器" in intent` ——
#: **跨契约与两位 owner，属结构性后续项，本轮不做**（Lead 2026-10-12 裁决）。
_INTENT_PREFIX: dict[str, str] = {
    "pptx": "演示文稿（幻灯片）",
    "docx": "文档（Word）",
    "xlsx": "表格（Excel）",
    # chart 原为 `"图形（图表）"` —— 机器味措辞，且与用户实际说的「柱状图/饼图」脱节。
    # 改为中性短语；用户点名了具体图种时由 `intent_for()` 优先采用**用户原话**。
    "chart": "图表",
}


def intent_for(artifact_type: str, text: str = "") -> str:
    """该条目的**意图短语** —— 有用户关键字就用它，否则回退中性标签。

    ## 做了什么（R-59）
    类型判定**本来就是靠匹配用户原话**做的：
    ```python
    detect_artifact_types("帮我做一份柱状图…")  # 命中 ARTIFACT_TYPE_KEYWORDS['chart'] → ['柱状图']
    ```
    **⇒ 用户的原话在判定那一刻就在手边，然后被丢掉了**，再补上一个机器标签
    （`'柱状图'` → `'图形（图表）'`）。既然该字段**进提示词**（见下），
    就没有理由不用手边已有的原话。

    ## ⚠️⚠️ 机制**未被证实** —— 不要照抄"因为用了用户原话，所以模型听话"
    隔离实测（同请求、同材料，只换 `intent`，真实 CLI 全链）：
    ```
    '图形（图表）'（改前原值）→ 退出码 3      （3/3）
    '柱状图'      （改后）    → 退出码 1 + svg（A 段累计 6/6，A-B-A 可逆）
    ```
    **⇒ 效果是真的、可逆的。但"原因是用用户原话"这一解释【已被对抗构造削弱】**：
    ```
    '图'(1字)→拿不到    '图表'(2字)→拿得到     '柱状图'(3字)→拿得到   '图形图表'(4字)→拿不到
    '图形与图表'(5字)→拿不到   '图形（图表）'(6字)→拿不到   '图形化图表啊'(6字)→拿不到
    ```
    **与"用户原话"无关的 `'图表'`(2字)、`'图形表'`(3字) 同样成功** ⇒
    **真正起作用的更像该短语在提示词里的【表面形态】（如是否含全角括号/冗长标签），
    而不是【是否复述了用户的话】。**

    **⇒ 本函数的 docstring 只陈述【可复现的行为】，不陈述机制。**
    **⚠️ 样本量小（每档 2~3 次），"措辞"与"形态"在此样本下无法分离。**
    Lead 2026-10-12 裁决：不追加"分离三因素"的实验（那属另一个研究项目）。

    ## ⚠️ 只对 chart 生效，其余三个类型**刻意不动**
    `pptx`/`docx`/`xlsx` 的取值**仍进提示词且措辞未变**。
    **我没有证据表明它们有害**（隔离实证只做过 chart）→ **不做无证据的行为变更**。
    这是 Lead 2026-10-12 的裁决，也符合宪法 3.3（不得为"看起来更整齐"而改行为）。

    ## ⚠️ 覆盖面的如实说明
    评测集 142 条请求里，含 chart 关键字的只是一部分（实测约四成）——
    **拿不到关键字时回退到 `_INTENT_PREFIX['chart'] = "图表"`**。
    **⚠️ 回退值本身也能让模型交出 chart 块**（见上表：`'图表'` 2/2 成功）——
    故"回退"**不等于**"退化"，不要把它当成失败路径处理。
    """
    if artifact_type == "chart":
        lowered = (text or "").lower()
        for keyword in ARTIFACT_TYPE_KEYWORDS.get("chart", ()):
            if keyword in lowered:
                return keyword
    return _INTENT_PREFIX.get(artifact_type, artifact_type)


@dataclass(frozen=True)
class PlanResult:
    """拆解结果 + 供人工核对与留痕的元信息。"""

    checklist: Checklist
    #: 请求里**明确点名**的产物类型（空 = 未点名，需路由器/LLM 补）。
    explicit_types: tuple[str, ...]
    #: 页数解析结果（含 source_span），供 report 的 `count_semantics` 使用。
    page_count: dict[str, Any] | None
    #: 页数字段是否被路由器（Needle）覆盖过 —— `None` 表示未覆盖。
    page_count_overridden_by: str | None = None

    @property
    def all_types_explicit(self) -> bool:
        return bool(self.explicit_types)


def request_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_constraints(text: str, artifact_type: str) -> dict[str, Any]:
    """按产物类型组装契约 `Constraints`。

    页数只对**分页产物**（pptx）有意义：给 docx 记一条"不超过 10 页"是合理的
    （"一页纸"确有此意），但给 chart 记页数是错的。故 chart 不带页数约束。
    """
    constraints: dict[str, Any] = {}

    if artifact_type != "chart":
        page_count = parse_page_count(text)
        if page_count:
            constraints["page_count"] = page_count
    else:
        # 图表请求常与幻灯片同段出现（`第三页放柱状图`），其"页数"不属于图表本身
        pass

    word_count = parse_word_count(text)
    if word_count:
        constraints["word_count"] = word_count

    if artifact_type in ("pptx", "docx"):
        sections = parse_required_sections(text)
        if sections:
            constraints["required_sections"] = sections

    numbers = parse_must_include_numbers(text)
    if numbers:
        constraints["must_include_numbers"] = numbers

    constraints["language"] = parse_language(text)
    return constraints


def plan(
    request_text: str,
    *,
    request_sha: str | None = None,
    artifact_types: Sequence[str] | None = None,
    declared_types: Sequence[str] | None = None,
    router: Router | None = None,
    router_arguments: dict[str, Any] | None = None,
    allow_router_type_inference: bool = True,
) -> PlanResult:
    """把 `request.txt` 的文本确定性地拆解成清单。

    ## ★类型来源的优先级（FR-028 / 契约 workdir-layout.md §1.1）

    ```
    ① declared_types 非 None（= expect.json 存在且合法）
         ⇒ 【以它为准】：用它的**声明顺序**，且**不调用** detect_artifact_types，
           也**不采信**路由器的类型意见
    ② declared_types is None（= 没有 expect.json）
         ⇒ 退回关键词识别 + 路由器（**向后兼容**，行为与首版逐字一致）
    ```

    ⚠️ 情形③（`expect.json` 存在但**非法**）**不在这里处理** —— 它在更早的地方
    转成**退出码 2**（`cli.read_expect()`）。**绝不能**让它退化成
    "`declared_types=None` ⇒ 走情形②"，那正是契约禁止的**静默退回猜测**。

    参数：
      * `request_sha` —— 缺省时由 `request_text` 现算（UTF-8）；
      * `artifact_types` —— 路由器给出的类型意见，**优先于**关键词识别，
        但**低于** `declared_types`（用户声明是意图，路由器是猜测）；
      * `declared_types` —— `expect.json` 的**声明**。给出时它就是全部类型；
      * `router` —— 结构层决策核；**仅在类型未点名且无声明时**才被邀请给意见，
        且只接受 `is_trustworthy` 的意见（见 `dispatch.py`）；
      * `router_arguments` —— 路由器给出的参数（如 `{"pages": 8}`）。
        其中的 `pages` **可以覆盖** `source_span` 认定不确定的页数解析，
        覆盖动作会记入 `page_count_overridden_by` 留痕（plan §13.4 第 5 条）。
        ⚠️ 页数与类型是两件事，故**声明存在时它仍然生效**。

    绝不抛"拆解失败"以外的异常；**类型无法确定时返回空清单**（`items == []`
    会被 `Checklist.validate()` 拒绝，故此处显式抛错，由 CLI 转为退出码 3 ——
    即"引擎不可用/无法完成"，而不是静默产出一份空清单冒充成功）。
    """
    request_text = request_text or ""
    sha = request_sha or request_sha256(request_text)

    declared = list(declared_types) if declared_types is not None else None

    if declared is not None:
        # ★情形①：声明优先 —— **真的不调用**关键词识别（契约 §1.1）。
        #   必须"不调用"，而不是"调用了但丢弃结果"：后者会让 R-41 的
        #   前提断言（无声明时它**确实**被调用）变成空真。
        explicit: list[str] = []
        types: list[str] = list(declared)
    else:
        # ★情形②：向后兼容 —— 关键词识别 + 路由器
        explicit = detect_artifact_types(request_text)
        types = [t for t in (artifact_types or explicit) if t]

    inferred_from: str | None = None
    if not types and declared is None and allow_router_type_inference and router is not None:
        decision = router.route(request_text, None)
        # 只采信可信意见；路由器失败时按契约必然返回弃权（不抛异常）
        if decision.is_trustworthy and decision.artifact_type:
            types = [decision.artifact_type]
            inferred_from = decision.source

    if not types:
        raise PlanError(
            "无法从请求中确定任何产物类型："
            f"关键词识别与路由器均未给出意见（request 前 40 字：{request_text[:40]!r}）。"
            "按 FR-024 显式报错，不猜测（宪法 6.5 fail-closed）。"
        )

    if declared is not None:
        # ★契约 §1.1：**顺序即清单顺序** —— 声明顺序**不得**被 `_TYPE_PRIORITY` 重排。
        #   `["docx","pptx"]` 必须得到 docx-01 / pptx-02，而不是 pptx-01 / docx-02。
        #   重复类型也照办（"声明即意图"）。
        ordered_types = list(declared)
    else:
        # 去重并保持 _TYPE_PRIORITY 的稳定顺序（向后兼容：老路径行为逐字不变）
        ordered_types = [t for t in _TYPE_PRIORITY if t in set(types)]

    page_count = parse_page_count(request_text)
    overridden_by: str | None = None
    if router_arguments:
        pages = router_arguments.get("pages")
        if isinstance(pages, int) and not isinstance(pages, bool) and pages >= 1:
            # 路由器给出的页数是**结构层意见**；只在它与原文解析不一致时留痕。
            if page_count is None or page_count.get("value") != pages:
                page_count = {
                    "mode": (page_count or {}).get("mode", "exact"),
                    "value": pages,
                    "source_span": (page_count or {}).get("source_span", ""),
                }
                overridden_by = "router"
                if not page_count["source_span"]:
                    page_count.pop("source_span")

    checklist = Checklist(request_sha256=sha, items=[])
    for index, artifact_type in enumerate(ordered_types, start=1):
        constraints = build_constraints(request_text, artifact_type)
        if artifact_type != "chart" and page_count and "page_count" not in constraints:
            constraints["page_count"] = page_count
        # ⚠️ `intent` 是**真实提示词输入**（见 `intent_for` 的注释）——
        # 有用户原话时优先用原话；后面拼上的记账文字同样会进提示词（已知局限，见该注释）。
        intent_bits = [intent_for(artifact_type, request_text)]
        if len(ordered_types) > 1:
            intent_bits.append(f"多产物请求的第 {index}/{len(ordered_types)} 项")
        if inferred_from:
            intent_bits.append(f"类型由路由器（{inferred_from}）推断")
        elif declared is not None:
            # ★留痕：声明路径必须能从产物本身看出来源（FR-028 / 契约 §1.1）。
            #   `intent` 是**真实提示词输入**，故这句也会进提示词 —— 无副作用，
            #   且出问题时能一眼看出走的是"声明"而不是"猜"。
            intent_bits.append("类型由 expect.json 声明（FR-028）")
        elif not explicit:
            intent_bits.append("类型由调用方指定")
        checklist.add_item(
            ChecklistItem(
                id=f"{artifact_type}-{index:02d}",
                artifact_type=artifact_type,
                constraints=constraints,
                intent="；".join(intent_bits),
            )
        )

    return PlanResult(
        checklist=checklist,
        # ★声明路径下 `explicit` 为空（**真的没调用关键词识别**），
        #   但类型确实是"明确点名"的 —— 由用户在 `expect.json` 里点名。
        #   故此处填声明值：`all_types_explicit` 为 True 才符合事实
        #   （"不需要路由器/LLM 补"）。填空列表会让它谎报"未点名"。
        explicit_types=tuple(declared) if declared is not None else tuple(explicit),
        page_count=page_count,
        page_count_overridden_by=overridden_by,
    )


class PlanError(RuntimeError):
    """拆解失败（无法确定产物类型）。CLI 把它映射为退出码 3（运行时错误）。"""


def usable_router() -> Router:
    """取得当前路由器（`router.get_router()` 的薄封装，便于测试替身注入）。"""
    return get_router()


def parse_text_for_planning(row: Mapping[str, Any]) -> str:
    """从评测池一行取出**用于解析的完整请求文本**。

    ⚠️ 实测发现的契约问题（见回报"不确定项"）：评测池里 116/142 行同时有
    `request` 与 `request_context`，而金标注 `constraints.page_count` 是从
    **`request_context`**（含"你做成PPT，大概6页…"等完整语）抽出的，
    不是从 `request`（多为**用户原话的碎片**，如"第一页写方案依据和分红原则"）。
    只喂 `request` 会把解析率压到 9/30；喂完整语则 30/30 一致。

    故本函数是"用真实素材做解析器输入"的**正确定义**：`request` 为头部、
    `request_context` 为完整语，两者拼接后解析（顺序保持，去重）。
    """
    request = str(row.get("request") or "")
    context = str(row.get("request_context") or "")
    if context and context != request:
        if context.startswith(request) or request in context:
            return context
        return request + "\n" + context
    return request


def iter_page_count_constraints(items: Iterable[ChecklistItem]) -> list[dict[str, Any]]:
    """列出清单里所有页数约束（供质控报告与人工核对）。"""
    return [
        item.constraints["page_count"]
        for item in items
        if isinstance(item.constraints.get("page_count"), dict)
    ]
