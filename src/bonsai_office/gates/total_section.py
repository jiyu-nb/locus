r"""请求结构要素门禁（检查项 `total_section_summary`，SPEC 007 AC-18 v1）。

## 职责

回答一个问题：**请求明写「最后加一节合计，把各项金额加总」时，产物最后一节是不是
真的合计节，而且里面的数不是编的？**

这是**结构合规**判据，不是内容量判据 —— 它与 `content_amount` 问的是不同问题：
`content_amount` 问「这一节够不够厚」，本项问「这一节在不在、标题对不对、数有没有出处」。
`idx 46` 就是活标本：三节全部达标、provenance 10/10 可溯源、deliverable=true，
但**产物里根本没有合计节**（请求的第一句要求就落空了）。

## 判据域（为什么只有「末节合计」一族）

199 条评测请求逐条正则实测（`reviews/.../ac18-gate/probe_struct_instr.py`）：

| 结构指令 | 命中 | 已有门禁 |
|---|---:|---|
| 末节合计（最后…加一节…合计 / 加总） | **8** | **无** |
| 做成表格 | 41 | `real_table` |
| 「6 节以上」 | 4 | `count_semantics` |
| 分为 N 节 / 一是二是 / 列出 / 注明来源 | 0 | — |

⇒ 只有「末节合计」是**有命中、可枚举、且没有别的东西在查**的一族。
把表格/页数也纳进来就是**覆盖幻觉**（R-32 族：同一个问题问两遍）。
⇒ AC-18 v1 **只收这一族**，判据域 = 8 条（7/23/46/60/72/87/175/191）。

## 判据

- **触发**（请求侧，二选一）：
  - T1 `(最后|末尾|结尾|再|另外)…(加|附|补)…(一节|一页|一部分)…(合计|汇总|总计|小计)`
  - T2 `(加总|加和|求和)`
  未触发 ⇒ `pass`（请求没提要求，无可判定项 = 空真）。
- **AC18.1**：**末内容单元**的标题含 `{合计, 总计, 汇总, 小计, 共计}` 之一。
- **AC18.2**：末内容单元正文满足其一：
  - (a) 含金额数值，且该数值**逐字出现在材料里**（去掉空白/逗号后子串比对）；
  - (b) 含**显式缺项声明**（`未提供|未给出|未列|没有…金额|数值|明细|数据`，或 `无法加总|合计|汇总`）。
- **禁止**：末内容单元出现材料里找不到的金额数值 ⇒ **编造合计** ⇒ `fail`。
  （(b) 与编造是两回事：声明「材料没给」可以，编一个数出来不行。）

「内容单元」= 排除 `cover` / `closing`（与 `content_amount` 的 `EXEMPT_KINDS` /
`NOT_APPLICABLE_KINDS` **同一份定义**，不另造一套）。pptx 的 `closing` 页有两种读法，
本模块取**严格侧**：不把封底算作「最后一节」—— 请求说的是「最后**加一节**」，
封底是收尾而不是新增的合计节（宽松侧会让 175 从「结论页」变成「未来展望与行业影响」，
判定不变，都是 fail；记在此处以备复核）。

## fail-closed（宪法 6.5）

- 产物视图读不出（不可读 / 空）⇒ `not_checked`，**绝不 pass**。
- 有金额但拿不到材料 ⇒ `not_checked`（**判不了**是否可溯源，不是"通过"）。
- 触发但产物一个内容单元都没有 ⇒ `fail`（请求要的那一节确实不存在）。
- `request` 缺省（直接调用门禁、无请求上下文）⇒ `pass` + 明细写明「空真」。
  与 `real_table` 的 R-292 口径一致：**没有请求就没有可判定的结构要求**。
  ⚠️ 生产路径上 `dispatch` 恒传 `request`，故真实运行不会走到这一支。
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from bonsai_office.gates.content_amount import EXEMPT_KINDS, NOT_APPLICABLE_KINDS
from bonsai_office.gates.placeholder import make_check_result

#: 契约 `CheckResult.name` 枚举值（SPEC 007 AC-18）。
CHECK_NAME = "total_section_summary"

#: 标题里的合计同义词。
TOTAL_WORDS: tuple[str, ...] = ("合计", "总计", "汇总", "小计", "共计")

#: 触发 T1：末节指令 + 合计词（同一句里同时出现，且顺序正确）。
_TRIGGER_SECTION = re.compile(
    r"(?:最后|末尾|结尾|再|另外)[^。；\n]{0,8}"
    r"(?:加|附|补)[^。；\n]{0,6}"
    r"(?:一节|一页|一部分)[^。；\n]{0,10}"
    r"(?:合计|汇总|总计|小计)"
)

#: 触发 T2：加总要素（不管「哪一节」，只要要求做加总就算）。
_TRIGGER_SUM = re.compile(r"(加总|加和|求和)")

#: 缺项声明：材料没给数 ⇒ 显式说出来（这是**合规**做法，不是缺陷）。
_DECLARATION = re.compile(
    r"(?:未提供|未给出|未列明|未列|没有|无)[^。；\n]{0,20}(?:金额|数值|明细|数据)"
    r"|无法(?:进行)?(?:加总|合计|汇总)"
)

#: 金额形态：`1,234.5 万元` / `126万元` / `9,9665元` 等。
_AMOUNT = re.compile(r"\d[\d,，.]*\s*(?:万元|亿元|元|万|亿)")

#: 单位 → 元的倍数（`元` 必须排在 `万元`/`亿元` **之后**，正则的交替是有序的）。
_UNIT_SCALE: tuple[tuple[str, float], ...] = (
    ("亿元", 100_000_000.0),
    ("万元", 10_000.0),
    ("亿", 100_000_000.0),
    ("万", 10_000.0),
    ("元", 1.0),
)

#: 判定单位随产物类型（与 `UNIT_FOR_KIND` 同口径，但不跨模块导入避免耦合）。
_UNIT = {"docx": "节", "pptx": "页"}


def triggers(request: str | None) -> tuple[bool, str]:
    """请求是否要求「末节合计」。返回 (触发, 证据片段)。"""
    if not request:
        return False, ""
    match = _TRIGGER_SECTION.search(request) or _TRIGGER_SUM.search(request)
    if match is None:
        return False, ""
    return True, match.group(0)


def is_total_title(title: str) -> bool:
    """标题是否含合计同义词（AC-18 / AC-19 共用同一张词表）。"""
    return any(word in (title or "") for word in TOTAL_WORDS)


def has_missing_declaration(text: str) -> bool:
    """是否含**显式缺项声明**（材料没给数 ⇒ 说出来）。

    ★AC-19（C 案）与 AC-18.2(b) 必须用**同一条**判据：一处判「可以免 120 字」，
    另一处判「合计节合规」，若各写一套正则，两条判据会独立漂移（R-50 家族）。
    """
    return bool(_DECLARATION.search(text or ""))


def _normalize(text: str) -> str:
    return re.sub(r"[\s,，]", "", text)


def _to_yuan(token: str) -> float | None:
    """把 `126万元` / `9,9665元` 解析成以「元」计的数值；解析不了 → `None`。"""
    cleaned = _normalize(token)
    for suffix, scale in _UNIT_SCALE:
        if cleaned.endswith(suffix):
            number = cleaned[: -len(suffix)]
            try:
                return float(number) * scale
            except ValueError:
                return None
    return None


def _is_verifiable_sum(token: str, traceable: Sequence[str]) -> bool:
    """`token` 是否等于**其余可溯源金额**之和（容差 0.5%，四舍五入留的余地）。

    ## 为什么必须有这一条

    「把各项金额加总」的产物里，**合计值本身通常不在材料里** ——
    材料给的是分项（`126万元 / 38万元 / 52万元`），合计 `216万元` 是**算出来的**。
    若判据只认「逐字出现在材料中」，一份**算对了的**合计会被判成**编造**
    —— 这正是 `tests/test_gates_docx.py` 里 `_GOOD_ROWS` 那段注释记的同一个坑：
    「表内派生值也会被 provenance 判成无出处，这不是判据的缺陷，而是它的定义」。

    故本项的口径是：**能逐字对上材料 或 能由本节可溯源金额算出**，两者皆可。
    两者都不满足 ⇒ 编造。
    """
    value = _to_yuan(token)
    if value is None:
        return False
    others = [v for v in (_to_yuan(item) for item in traceable) if v is not None]
    if not others:
        return False
    tolerance = max(1.0, value * 0.005)
    return abs(sum(others) - value) <= tolerance


class AmountAudit(NamedTuple):
    """一次金额审计的结果（AC18.2(a) 的**唯一实现**，AC-19 豁免复用同一份）。"""

    #: 正文里出现的全部金额形态 token（原序，含重复）。
    amounts: list[str]
    #: 逐字可在材料里命中的金额。
    traceable: list[str]
    #: 材料里没有、但能由本节 `traceable` 金额算出（合计值的常态）。
    derived: list[str]
    #: 材料里找不到、也算不出 ⇒ 编造。
    fabricated: list[str]
    #: 拿不到材料正文 ⇒ 判不了（fail-closed，不得当成「通过」）。
    undecidable: bool


def audit_amounts(body: str, material_text: str | None) -> AmountAudit:
    """审计一段正文里的金额：可溯源 / 派生 / 编造 三分（AC18.2(a)）。

    ## 为什么必须抽成一个函数

    AC-18.2(a)（合计节合规）与 **AC-19**（合计算节免 120 的前置条件）问的是
    **同一个问题**：「这一节里的金额是不是材料给的、或由材料给的数算出来的」。
    两处各写一套正则/比对，判据就会独立漂移（R-50 家族）——
    v3.7 起 AC-19 的「可溯源事实」直接复用本函数，不再用 AC-17.1 的宽口径
    （任意 ≥2 位数字 / 引号专名 / ≥12 字连续片段）：那会让「技术指标 380/700」
    这种**非金额数字**换到金额节的豁免（实测 idx 175 就是这么过的）。
    """
    amounts = list(_AMOUNT.findall(body or ""))
    if material_text is None:
        return AmountAudit(amounts, [], [], [], True)
    haystack = _normalize(material_text)
    traceable = [token for token in amounts if _normalize(token) in haystack]
    fabricated = [token for token in amounts if _normalize(token) not in haystack]
    derived = [token for token in fabricated if _is_verifiable_sum(token, traceable)]
    fabricated = [token for token in fabricated if token not in derived]
    return AmountAudit(amounts, traceable, derived, fabricated, False)


def _content_units(slides: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """内容单元 = 排除封面/封底/前置节（与 content_amount 同一份常量）。"""
    excluded = EXEMPT_KINDS | NOT_APPLICABLE_KINDS
    return [slide for slide in slides if str(slide.get("kind", "content")) not in excluded]


def _body_of(unit: Mapping[str, Any]) -> str:
    paragraphs = unit.get("paragraphs") or ()
    return "\n".join(str(p) for p in paragraphs)


def check(
    slides: Any,
    *,
    kind: str | None = None,
    request: str | None = None,
    materials: Any = None,
    **_ignored: Any,
) -> dict[str, Any]:
    """判定请求要求的结构要素是否兑现。返回契约 `CheckResult`。"""
    unit = _UNIT.get(kind or "", "节")

    # ① 概念不适用：xlsx / chart 没有「文档流末节」这个概念。
    if kind in ("xlsx", "chart"):
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"{kind} 没有文档流的「节/页」概念，本项概念不适用"
            "（「末节合计」是散文产物的结构要素）",
        )

    # ② 视图可读性：读不出 ⇒ 判不了（不是通过）。
    #   ★顺序刻意在触发判定**之前**：产物根本不存在时，「请求没提要求」
    #   不能被读成 pass —— 那是**没检查就放行**（fail-open）。
    #   现有守卫 test_missing_artifact_yields_not_checked_everywhere 正是钉这一条的
    #   （它不带 request，实测会红）。
    if not slides:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            "无法回读产物内容单元（产物不可读 / 无视图）⇒ 判不了末节是否为合计节，"
            "按宪法 6.5 不得视为通过",
        )

    triggered, evidence = triggers(request)
    if not triggered:
        return make_check_result(
            CHECK_NAME,
            "pass",
            "请求未提出「最后一节合计/加总」的结构要求 ⇒ 本项无可判定项（空真）；"
            f"触发判据：末节指令+合计词 或 {_TRIGGER_SUM.pattern}",
        )

    units = _content_units(slides)
    if not units:
        return make_check_result(
            CHECK_NAME,
            "fail",
            f"请求要求「最后加一{unit}合计」（触发片段 {evidence!r}），"
            f"但产物没有任何内容{unit}（全部是封面/封底/前置{unit}）⇒ 该{unit}确实不存在",
        )

    last = units[-1]
    verdict = _judge_unit(last, unit=unit, evidence=evidence, materials=materials)

    # ⑤ 封底兜底：合计节可能被写成 `closing` 页（真产物证据，不是假想）。
    #    `idx 175` 的 closing 页正文里就有「材料未提供各项金额，无法加总」
    #    ⇒ 2B 模型真的会把合计内容写进封底。若它同时把标题写成「合计」，
    #    无条件剔除 closing 会把**人读起来合格**的产物判 fail（假失败）。
    #    故：主判据（末内容节）不成立时，再看紧随其后的封底；它完整满足
    #    AC18.1+18.2 才改判通过 ⇒ 只能 fail→pass，不可能 pass→fail。
    #    详见 `_closing_fallback()` 的 docstring。
    fallback_note = _closing_fallback(
        slides, last, unit=unit, evidence=evidence, materials=materials
    )
    if verdict["status"] != "pass" and fallback_note is not None:
        return make_check_result(CHECK_NAME, "pass", fallback_note)
    return verdict


def _closing_fallback(
    slides: Sequence[Mapping[str, Any]],
    last_content: Mapping[str, Any],
    *,
    unit: str,
    evidence: str,
    materials: Any,
) -> str | None:
    """末内容节不成立时，看**它后面的封底**是不是就是那个合计节。

    ## 为什么需要（真产物证据，不是假想）

    `idx 175` 的 `closing` 页正文：

    ```
    技术已实现眼表薄膜的红外转化功能
    材料未提供各项金额，无法加总        ← 合计声明写在了封底页上
    ```

    ⇒ 2B 模型**真的会**把合计内容写进 `closing`。若它某次把标题也写成「合计」，
    而本项无条件剔除 `closing`，就会把**人读起来完全合格**的产物判 fail
    （假失败，交付级后果）。

    ## 为什么是「兜底」而不是「主判据」

    请求说的是「最后**加一节**合计」，默认形态是新增内容节 ⇒ 主判据仍是末内容单元。
    只有主判据不成立、且**紧随其后的豁免单元**完整满足 AC18.1+AC18.2 时才改判通过。
    ⇒ 只能 fail→pass，**不可能 pass→fail**（放宽，不是收紧），故不伤交付集合。

    ## 只认「排在末内容单元之后」的（按**对象身份**定位）

    封面、前置节（docx 的 `cover` 装文档标题）都在**前面**，它们标题里写「合计」
    当然不算兑现「最后一节」。用 `is` 逐位比对而不是 `list.index()`：
    `index()` 用 `==` 比 dict，两个空正文同标题的单元会被认成同一个（假通过）。
    """
    position = None
    for index, slide in enumerate(slides):
        if slide is last_content:
            position = index
            break
    if position is None:  # pragma: no cover —— 视图不是同一批对象时保守放弃
        return None

    for slide in list(slides)[position + 1:]:
        if str(slide.get("kind", "content")) not in (EXEMPT_KINDS | NOT_APPLICABLE_KINDS):
            continue
        retry = _judge_unit(slide, unit=unit, evidence=evidence, materials=materials)
        if retry["status"] != "pass":
            continue
        title = str(slide.get("title") or "（无标题）")
        detail = str(retry["detail"])
        # 把子判定的措辞换成「封底」口径，免得报告里两句话自相矛盾
        detail = detail.replace("末内容" + unit, "封底" + unit, 1)
        return f"合计{unit}写在封底{unit}「{title}」上，且满足 AC18.1+18.2：{detail}"
    return None


def _judge_unit(
    unit_slide: Mapping[str, Any],
    *,
    unit: str,
    evidence: str,
    materials: Any,
) -> dict[str, Any]:
    """对**一个**候选单元执行 AC18.1 + AC18.2（原判定逻辑原地搬来，未改判据）。"""
    title = str(unit_slide.get("title") or "")
    body = _body_of(unit_slide)
    position = f"末内容{unit}「{title or '（无标题）'}」"

    # ③ AC18.1：标题必须点明合计。
    if not any(word in title for word in TOTAL_WORDS):
        return make_check_result(
            CHECK_NAME,
            "fail",
            f"请求要求「最后加一{unit}合计」（触发片段 {evidence!r}），"
            f"但{position}的标题不含合计同义词 {'/'.join(TOTAL_WORDS)} ⇒ "
            "请求明确点名的结构要素没有兑现（AC18.1）",
            hits=[title] if title else None,
        )

    # ④ 金额可溯源 / 缺项声明 / 编造（AC18.2）。
    #    ★v3.7：三分审计抽到 `audit_amounts()`，AC-19 豁免复用同一份（R-50）。
    audit = audit_amounts(body, _materials_text(materials))
    amounts = audit.amounts
    traceable, derived, fabricated = audit.traceable, audit.derived, audit.fabricated

    if not audit.undecidable and fabricated:
        return make_check_result(
            CHECK_NAME,
            "fail",
            f"{position}出现材料中**找不到、也算不出**的金额 {fabricated[:3]}"
            f"（共 {len(fabricated)} 个）⇒ 编造合计，AC18.2 违约；"
            f"本节可溯源金额为 {traceable[:5] or '（无）'}",
            hits=fabricated[:5],
        )

    has_declaration = bool(_DECLARATION.search(body))
    if amounts and audit.undecidable:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"{position}含金额 {amounts[:3]}，但**拿不到材料正文** ⇒ "
            "无法核验这些数是否可溯源（判不了，按宪法 6.5 不得视为通过）",
        )
    if traceable or derived:
        parts = []
        if traceable:
            parts.append(f"{len(traceable)} 个金额逐字可溯源到材料（{traceable[:3]}）")
        if derived:
            parts.append(f"{len(derived)} 个合计值由本节可溯源金额算出（{derived[:3]}）")
        return make_check_result(
            CHECK_NAME,
            "pass",
            f"{position}标题含合计词，正文" + "、".join(parts)
            + ("；并含缺项声明" if has_declaration else ""),
        )
    if has_declaration:
        return make_check_result(
            CHECK_NAME,
            "pass",
            f"{position}标题含合计词，正文无金额但**显式声明了材料缺项**"
            "（「未提供各项金额，无法加总」形态）⇒ 合规：不编数、把缺数据说出来",
        )
    return make_check_result(
        CHECK_NAME,
        "fail",
        f"{position}标题含合计词，但正文既没有可溯源金额、也没有缺项声明 ⇒ "
        "合计节是空壳（AC18.2：要么给出得出来的数，要么说明材料没给）",
    )


def _materials_text(materials: Any) -> str | None:
    """材料正文（复用 provenance 的归一化，不另造一套解析）。"""
    from bonsai_office.gates import provenance as provenance_module

    return provenance_module.materials_text(materials)
