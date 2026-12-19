"""单页内容量门禁（T037 / FR-013 / SC-005）。

判据（spec C-1）：非封面/封底页必须 **≥ `MIN_PARAGRAPHS` 段 且 ≥ `MIN_CONTENT_CHARS` 字**，
**双条件同时满足**才 `pass`。

## 为什么是"段数 + 字数"双条件

旧项目实测拒因 `内容不足（1 段 52 字）` 说明单看字数会放过"一坨没有结构的长文本"；
而旧项目曾把 `263 字` 判成「1 段」不足 —— 那是**段数统计错了**（把整段当一个字段），
不是判据错。C-1 因此明确采用双条件，本模块把"段"定义为**独立文本字段**
（段落 / 文本帧 / 表格单元格行），并把标题排除在正文量之外。

## ⓪ 分母守卫：**「全部豁免」≠「全部合格」**（plan.md R-29）

`checked == 0` —— 没有任何一页真正受过内容量判定 —— **一律 `fail`**，绝不 `pass`。

⚠️ 加上这条之前，本门禁有**真 fail-open**（2026-10-11 审计实证，Lead 独立复现并证实可交付）：

    {"kind": "cover",   "title": "2024年度总结"}  → pass
    {"kind": "closing", "title": "谢谢"}          → pass
    [cover, closing]（无任何内容页）              → pass
    detail: 「0 页内容量达标（≥1 段且 ≥120 字），2 页按页型豁免」
                    ↑ 「0 页达标」却 pass

一份**只有封面**的 pptx 因此能通过全部门禁 → 这正是宪法 6.3/6.5 要防的**空壳产物**。

**为什么不能简单地"把豁免页也算进分母"**：封面/封底**确实**不该受 120 字约束
（spec C-1 明写"非封面页"），照旧豁免它们；要禁的是"**一份产物里一页正文都没有**"。

## 页型豁免 vs 页型不适用（**两个概念，不可混用**）

| 概念 | 例 | 计入分母？ | 语义 |
|---|---|---|---|
| **豁免**（`EXEMPT_KINDS`） | `cover` / `closing` | 否 | "这一页**不需要**内容量下限"，但**整份产物仍需有内容页** |
| **不适用**（`NOT_APPLICABLE_KINDS`） | `preamble` | 否 | "这一节**根本不是**内容页"（docx 前置节：文档标题/引言） |

⚠️ 两者都让分母**减一**，若一份产物**所有页**都落进任一者，分母就归零 ——
于是"一页都没判"被误当成"每一页都合格"。**故必须由 ⓪ 号守卫兜住。**
反过来，把"不适用"页**当成普通内容页**去量也是错的（plan.md R-30）：
`preamble` 承载的是文档标题，**天然够不到 120 字**，量它必然误报。

## fail-closed

- 输入缺失 / 结构不可识别 → `not_checked`
- 页面**完全没有文本字段**（连空字段都没有）→ `not_checked`：这种页是"空壳页"，
  但既然连可数的字段都没有，判 `fail` 会掩盖"页面对象根本没解析出来"这一事实，
  故按宪法 6.5 记未检查 = 拒。
- **全部页都是豁免/不适用页（分母为 0）→ `fail`**（守卫 ⓪）。
- 有字段但内容为空/过短 → `fail`（这是**确定**的违规，不是缺输入）。

## 为什么这条"分母为 0"不算「空真」

同项目里 `chart_data_points`（无图表）、`arithmetic`（无算式）、`count_semantics`
（请求未提页数）都**有意**返回 `pass`，那是**空真** —— "这一类东西不存在，
所以这一类问题不存在"。本条**不同**：产物存在、页面存在，只是**没有任何一页承担内容**。
本门禁存在的目的就是抓空壳产物，对它而言"没有可判的页"是最彻底的违规。
"""

from __future__ import annotations

import re
from typing import Any

from bonsai_office.config import (
    MIN_CHART_DATA_POINTS,
    MIN_CONTENT_CHARS,
    MIN_PARAGRAPHS,
    MIN_TOTAL_EXEMPT_CHARS,
    XLSX_MIN_TABLE_COLUMNS,
    XLSX_MIN_TABLE_ROWS,
    PAGE_KINDS_WITHOUT_CONTENT_MINIMUM,
)
from bonsai_office.gates.placeholder import make_check_result, normalize_slides

#: 契约 `CheckResult.name` 枚举值。
CHECK_NAME = "content_amount"

#: 阈值（唯一来源 config）。
EXEMPT_KINDS: frozenset[str] = frozenset(PAGE_KINDS_WITHOUT_CONTENT_MINIMUM)

#: **不适用**的页型：这些节**根本不参与**内容量判定（既不计入分母，也不算豁免）。
#:
#: ⚠️ 与 `EXEMPT_KINDS` 是**两个概念**，不要合并：
#:   · 豁免 = "这一页不需要内容量下限"（`cover`/`closing`，spec C-1 明确裁定）
#:   · 不适用 = "这一节根本不是内容页"
#:
#: `preamble` 由 `artifacts/docx_writer.read_doc_views()` 产出，装的是
#: **文档标题/引言**（`DocContent.title` 写出的段落）。它必须是**契约内的 kind**
#: 才能被消费者识别 —— 故写入器侧把文档标题的 kind 定为 `cover`
#: （见 `docx_writer.PREAMBLE_KIND` 的注释：复用契约既有裁定，不另立一套）。
#: 这里保留 `preamble` 是为了**兼容历史产物/其它回读实现**：
#: 若某个回读器仍产出 `kind="preamble"`，本门禁应当把它当"不适用"而非"内容页"，
#: 否则会像 R-30 那样对短标题必然误报。
#:
#: ⚠️ **跨模块耦合（plan.md R-29/R-30，2026-10-11 Lead 指出，务必保留本常量）**：
#: `docx_writer.PREAMBLE_KIND` 目前是 **`"cover"`**，而 `"cover" ∈ EXEMPT_KINDS`
#: —— 于是 **docx 的文档标题节在门禁侧被当作"豁免页"**，而不是"不适用页"。
#: 后果：**docx 侧比 pptx 侧更容易把分母打光**（一份只有标题的 docx → checked==0）。
#: 正常场景无害（标题 + 足量正文 → `pass`；标题 + 不足正文 → `fail`），
#: 但**守卫 ⓪ 是这条链上唯一的兜底**。
#: 因此本常量不是"双保险"里的冗余项，而是**「若有人把 `PREAMBLE_KIND` 改回
#: `"preamble"`，门禁不会再对短标题误报」**的保险 —— **不要因为"当前无生产路径产出它"而删除**。
NOT_APPLICABLE_KINDS: frozenset[str] = frozenset({"preamble"})

#: 计入"字数"的字符：中日韩统一表意文字 + 拉丁字母 + 数字。
#: 标点、空白不计（旧项目 52 字的计数口径即"有效字符"）。
_CONTENT_CHAR_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")

#: AC-17.1 可溯源事实条件（SPEC 007）。三取一，任一命中即算：
#:   A) 材料里逐字出现的数字串（≥2 位数字）
#:   B) 书名号《》/引号「」“”内的专名，且该专名在材料里逐字出现
#:   C) 与材料共享 ≥12 字连续片段（去空白后逐字）
#: ⚠️ 这是**存在性**判据（≥1/节），不是覆盖率阈值 —— cov8 数值阈值禁止写进判据（AC-17.4）。
_FACT_DIGIT_RE = re.compile(
    r"\d[\d,，.]*\s*(?:万|亿|千|百|个|条|项|家|人|年|月|日|%|％)?"
)
_FACT_QUOTED_RE = re.compile(r'《([^》]{2,40})》|[“"「]([^”"」]{2,40})[”"」]')


def _nows(text: str) -> str:
    """去掉**所有空白**后的文本（跨行/全半角空格都不影响逐字比对）。"""
    return "".join(ch for ch in (text or "") if not ch.isspace())


def _shared_run(text: str, material: str, n: int = 12) -> bool:
    """是否与材料共享 ≥`n` 个连续字符（去空白后逐字）。"""
    t, m = _nows(text), _nows(material)
    if len(t) < n or len(m) < n:
        return False
    return any(t[i : i + n] in m for i in range(len(t) - n + 1))


def _facts_in(text: str, material: str) -> list[str]:
    """返回该节命中的可溯源事实（最多 3 条，便于 detail 人工核对）。"""
    m = _nows(material)
    out: list[str] = []
    for match in _FACT_DIGIT_RE.finditer(text or ""):
        token = match.group(0).strip()
        if len(re.sub(r"\D", "", token)) >= 2 and _nows(token) in m:
            out.append("num:" + token)
    for match in _FACT_QUOTED_RE.finditer(text or ""):
        name = (match.group(1) or match.group(2) or "").strip()
        if len(name) >= 2 and _nows(name) in m:
            out.append("name:" + name)
    if not out and _shared_run(text, material):
        out.append("run12")
    seen: set[str] = set()
    uniq: list[str] = []
    for item in out:
        if item not in seen:
            seen.add(item)
            uniq.append(item)
    return uniq[:3]


# ---------------------------------------------------------------------------
# ★AC-19（C 案，2026-11-05 主管批准）：合计算节免 120 字下限
# ---------------------------------------------------------------------------
#
# 判据（SPEC 007 AC-19 / D-25；v3.7 按主管 2026-11-07 裁定 B + 收窄 P2）：
# 标题含 {合计, 总计, 汇总, 小计, 共计} 的**合计算节**，免 `MIN_CONTENT_CHARS` 下限，
# 改为「**豁免后有效字符 ≥ `MIN_TOTAL_EXEMPT_CHARS`(60)** 且 （**≥1 个可溯源金额**
# 或 **显式缺项声明**）」。
#
# 五道守卫（缺一不可，逐条对应正文注释里的 ①…⑤）：
#   ① 每份产物**至多 1 个**合计算节可豁免；
#   ② 必须**真含**合计金额（AC-18.2(a) 同口径：逐字可溯源或由本节可溯源金额算出）
#      或显式缺项声明，二者皆无按叙述节判；
#   ③ 标题只是含「合计」二字、内容为叙述的 ⇒ 按叙述节判；
#   ④ **未请求不得自升**为合计算节（请求必须命中 AC-18 的 T1/T2 触发）；
#   ⑤ **豁免地板**：豁免后有效字符仍须 ≥ `MIN_TOTAL_EXEMPT_CHARS`(60)。
#
# ⚠️ 这是**实质放宽**（对 AC-17.1），不是「口径澄清」：批准前本函数不存在，
#   `gates/content_amount.py` 无节型感知豁免（SPEC 007 D-25 的代码现状记录）。
# ⚠️ `material_text is None`（拿不到材料）时**不放宽** —— 豁免要求「可溯源事实」，
#   没有材料就没法核事实，放宽等于凭标题放行（fail-closed）。
# ⚠️ **② 的「事实」是金额口径，不是 AC-17.1 的宽口径**（v3.7 P2 收窄）：
#   旧实现复用 `_facts_in()`（任意 ≥2 位数字 / 引号专名 / ≥12 字连续片段），
#   实测让 idx 175「技术指标汇总表」凭 `380` / `700` 这种**非金额数字**拿到整页豁免。
#   现改为 `total_section.audit_amounts()` —— 与 AC-18.2(a) **同一个函数**（R-50，防漂移）。
# ⚠️ **⑤ 地板**（v3.7 B）：35 有效字符的指标表不得整页免 120；60 取自 87（108 字，真实受益）
#   与 175（35 字，纯表格骨架）之间的实测分界。


def _total_section_exemption(
    *,
    title: str,
    fields: list[str],
    chars: int,
    material_text: str | None,
    request: str | None,
    already_exempted: int,
) -> str | None:
    """该节能否按「合计算节」免 120 字下限。返回**豁免理由**，`None` = 不豁免。"""
    # ① 每份产物至多 1 个合计算节（否则模型可以把每节都叫「合计」逃过字数）
    if already_exempted >= 1:
        return None
    # ⑤ 豁免地板（v3.7 / B）：豁免只免 120 下限，不能变成「无下限」——
    #    35 有效字符的 3 行指标表（idx 175）不得整页免检。
    if chars < MIN_TOTAL_EXEMPT_CHARS:
        return None
    # 没有材料 ⇒ 无法核对「可溯源事实」⇒ 不放宽（fail-closed）
    if material_text is None:
        return None
    # 延迟导入：`gates.total_section` 反向 import 本模块的 `EXEMPT_KINDS`，
    # 模块级 import 会成环；函数内导入是唯一清白路径。
    from bonsai_office.gates import total_section as total_section_module

    # ④ 未请求不得自升：请求必须命中 AC-18 的 T1 / T2 触发词
    triggered, evidence = total_section_module.triggers(request)
    if not triggered:
        return None
    # ③ 标题不含合计同义词 ⇒ 就是普通叙述节（不因正文里写了「合计」二字而豁免）
    if not total_section_module.is_total_title(title):
        return None
    text = "\n".join(fields)
    # ②(b) 显式缺项声明：材料没给数时，写清「无法加总」是**合规**做法
    if total_section_module.has_missing_declaration(text):
        return f"缺项声明（请求触发词：{evidence}）"
    # ②(a) 真含合计金额：与 AC-18.2(a) **同一个审计函数**（v3.7 / P2 收窄）。
    #     ⚠️ 这里**不再**用 `_facts_in()` 的宽口径 —— 任意 ≥2 位数字 / 引号专名 /
    #     ≥12 字片段都不算「合计金额」，否则一张指标表也能换到豁免（idx 175 实证）。
    audit = total_section_module.audit_amounts(text, material_text)
    if audit.traceable or audit.derived:
        joined = "/".join((audit.traceable + audit.derived)[:3])
        return f"可溯源金额 {joined}（请求触发词：{evidence}）"
    return None


def _material_text(materials: Any) -> str | None:
    """材料正文；`None` = 拿不到材料（此时本条件**不执行**，不改变旧行为）。"""
    if materials is None:
        return None
    from bonsai_office.gates import provenance as provenance_module

    return provenance_module.materials_text(materials)


_UNKNOWN_INPUT = (
    "缺少可判定的幻灯片输入（None / 空序列 / 无法识别的结构），"
    "按宪法 6.5 fail-closed 视为未检查（not_checked），不得视为通过"
)


def count_content_chars(text: str) -> int:
    """统计一段文本的**有效字符数**（CJK / 拉丁字母 / 数字；标点与空白不计）。

    ★R-277（外部审查 B-4）：这个口径**故意不含标点与全角符号**，并且是**保留**的，
    不是漏改。理由与实测：

      · 实测真实语料里标点/全角字符约占 **9.5%**（81 条留出样本，比值中位数 1.095）。
        若把标点也算进"字数"，等于把及格线**实质性下调 9.5%** —— 那是降低产品标准。
      · 本判据要衡量的是**内容量**，标点不承载内容。

    审查提出的真实问题不是"口径错"，而是**口径没写清、且提示词给的目标与它不一致**：
    产物做 131 个字符（其中 119 个有效字符）⇒ 门禁判不足，而提示词只说"不少于 120 字"，
    作者（模型）无法知道 12 个标点不算数。⇒ 修法是
    ① 提示词目标抬到 `config.PROMPT_CONTENT_CHARS`(150) 留余量；
    ② detail 与提示词都**明写**"按汉字/字母/数字计，不含标点空白"。
    """
    return len(_CONTENT_CHAR_RE.findall(text))


# ---------------------------------------------------------------------------
# ★★task-39 / 裁定 C-3.2：docx 的判据（**与 pptx 不同口径**）
# ---------------------------------------------------------------------------
#
# ## 为什么不能直接套 pptx 的阈值
#
# **pptx 的"页"是版式单元**（一页必须自足，否则版面上就空着）；
# **docx 是流式文档**，"节"是 `read_doc_views()` 按 kind 分出的块。
# 两者**同名不同义** ⇒ 直接套用是"拿 pptx 的尺子量 docx"（R-55 误杀）。
# **实测**：真实 docx 的三个 content 节在 pptx 判据下 `fail`「3/3 页内容量不足」，
# 而同一份产物的 `provenance`（17 个数字全可溯源）与 `render_readback`（无越界无重叠）全 pass。
#
# ## 裁定 C-3.2 的判据（开发者 2026-10-12）
#
# > 一个 content 节**要么**表外正文 **≥ `MIN_PARAGRAPHS` 段 且 ≥ `MIN_CONTENT_CHARS` 字**，
# > **要么**含 **≥1 行真表格**。
# > 语义 =「这一节要么有正文，要么有真表格」。
#
# **★★ 为什么"有真表格"必须【单独判定存在性】，而不是把表格行算进字数**
#
# 视图里表格行是**被压平的管道文本**（`'东片区 | [412] | [1280]'`）。
# 若把它当正文数字数：
#   ① **假绿**：一张空表（`'合计 | |'`）也能凑够字数 → `pass`；
#   ② **不可预测**：字数取决于**单元格内容长度**，而非"有没有实质内容"。
# ⇒ 两个方向都错 —— 这正是 **R-19 家族（内容变形后参与判定）**：
#   **判据作用的【对象】不是我以为的对象**（R-76 家族，比阈值取值严重得多）。
#
# **⚠️ 本文档承诺的边界（不隐瞒）**：
# `real_table.inspect_docx()` 的 `total_tables` 是**全文档口径** ——
# 它证明"这份产物有 ≥1 个真 `<w:tbl>`"，**不能**证明"**这一节**里的管道行来自真表格"。
# 根因：视图类型（`DocRoundTripView` / `SlideContent.to_view()`）只带
# `kind/title/paragraphs`，**承载不了"这里有个真表格对象"这个结构事实**
# （`real_table.inspect_docx` 的 docstring 与 `docx_writer` 的注释都写明了这一点）。
# ⇒ 残留缺陷形态：**一份产物若"某节有真表格 + 另一节是纯文本伪装表格"**，
#   后者可能借前者的证据通过本节判定。
# **⚠️ 且 `real_table` 在"有真表格"时会跳过伪装检测（R-53 已知盲区）**，
#   所以这条残留缺口**当前无门禁兜底** —— 如实记录，不假装它不存在。
#: `docx_writer._xml_table_rows()` 的**精确**压平分隔符。
#: ⚠️ 必须与写入器逐字一致 —— 这是"这行来自真 `<w:tbl>`"在视图层唯一的痕迹。
_TABLE_ROW_SEPARATOR = " | "

_DOCX_UNIT = "节"
_PPTX_UNIT = "页"


def _is_table_row(field: str) -> bool:
    """该字段是不是**被压平的表格行**（表格形态）。

    ⚠️ **复用 `real_table._pipe_columns`，不新造分列判据**（R-50：两处取值必须一致）。
    ⚠️ **注意这不是"真表格"判据** —— 它只区分"这一行是表格形态"。
    "**有没有真表格**"由 `real_table.inspect_docx()` 作答（见 `_docx_table_evidence`）。

    ## ★★两个判据，第二个是必需的（实测发现的假绿路径）

    ① 该行含 `docx_writer` 的**精确分隔符** `" | "` ——
       见 `docx_writer._xml_table_rows()`：`" | ".join(c.strip() for c in cells)`。
       **N 列表格的任意一行都有 N-1 个 `" | "`**，与单元格是否为空**无关**。
    ② 或该行有 ≥3 个非空管道列（与 `real_table._looks_like_fake_table` 第 ② 条同口径）。

    **★为什么必须有 ①**：只留 ② 时，**稀疏表格行会漏判并漏进正文字数** ——
    实测构造：60 行 `["合计", "", ""]` 被压平为 `"合计 |  | "`，
    `_pipe_columns` 只数到 **1** 个非空列 ⇒ 判为"不是表格行" ⇒ 计入正文
    ⇒ 60 段 × 2 字 = **120 字 ≥ 120** ⇒ 该节被判「**按表外正文达标**」。
    **⇒ 一整节就是一张空表，却以"有正文"的姿态通过 —— 这正是裁定 (i) 要堵的假绿。**

    ## ⚠️ 本判据**不覆盖**的情形（R-51：必须报出判据没覆盖什么）

    **单列表格行**（`" | ".join` 只产生 0 个分隔符，如只有一列的 `"合计"`）
    **无法与普通段落区分** —— 视图层丢掉了"这行来自 `<w:tbl>`"这个结构事实
    （`DocRoundTripView` 只有 `kind/title/paragraphs`）。
    ⇒ 残留缺口：**一整节只有单列表格**时，它会被当成普通正文计数。
    影响有限（单列内容本来就接近正文），但**如实记录，不假装不存在**。
    """
    from bonsai_office.gates.real_table import _pipe_columns

    stripped = (field or "").strip()
    if not stripped:
        return False
    # ① 写入器的精确压平格式（与单元格是否为空无关）
    if _TABLE_ROW_SEPARATOR in stripped:
        return True
    # ② 紧凑管道形态（无空格分隔，如 markdown 的 `a|b|c`）
    return stripped.count("|") >= 2 and _pipe_columns(stripped) >= 3


def _docx_table_evidence(artifact_path: Any) -> int | None:
    """产物里真 `<w:tbl>` 的个数。`None` = **读不出**（不得当成 0）。

    ⚠️ R-41：`None`（判不了）与 `0`（真的没有）**必须分开** ——
    把"读不出"当 `0`，会把"无法判定"静默降级成"没有表格"，
    进而让本该 `not_checked` 的节变成 `fail`（凭空造结论）。
    """
    if artifact_path is None:
        return None
    from pathlib import Path

    from bonsai_office.gates import real_table

    try:
        info = real_table.inspect_docx(Path(artifact_path))
    except Exception:  # noqa: BLE001 —— 任何异常都按"读不出"处理（fail-closed）
        return None
    if not isinstance(info, dict):
        return None
    total = info.get("total_tables")
    return total if isinstance(total, int) else None


def _xlsx_sheet_evidence(artifact_path: Any) -> dict[str, Any] | None:
    """产物里逐工作表的结构物证。`None` = **读不出**（不得当成 0）。

    ★**R-50（复用已有实现）**：本函数**不自己解析 OOXML** —— 直接调
    `real_table.inspect_xlsx()`。理由：`content_amount` 的 xlsx 判据与
    `real_table` 的 xlsx 判据问的是**同一份结构事实**（"这张表是不是 ≥N 行 × ≥M 列"），
    若各写一套 `row`/`cell` 解析，两处会**独立漂移**，
    而漂移的那一侧不会变红（**本项目反复出现的"同一条规则两份复制"**）。

    ⚠️ R-41：`None`（判不了）与 `{}`（真的没有表）**必须分开** ——
    把"读不出"当"没有"，会把"无法判定"静默降级成 `fail`（凭空造结论）。
    """
    if artifact_path is None:
        return None
    from pathlib import Path

    from bonsai_office.gates import real_table

    try:
        info = real_table.inspect_xlsx(Path(artifact_path))
    except Exception:  # noqa: BLE001 —— 任何异常都按"读不出"处理（fail-closed）
        return None
    return info if isinstance(info, dict) else None


def _check_xlsx_amount(artifact_path: Any) -> dict[str, Any]:
    """xlsx 的内容量判据（**行 / 表** 计量单位；裁定 C-3.2 / T058）。

    ## ★为什么不能套用 120 字

    旧口径是「≥`MIN_PARAGRAPHS` 段 且 ≥`MIN_CONTENT_CHARS` 字」——
    那是**散文 / 页**的单位。电子表格的计量单位是**行 / 表**。
    实测：本项目真实基线 `baseline-xlsx-01.xlsx`（4 行 × 4 列）
    经视图读出的全部文本只有 **50 个字符** < 120
    ⇒ 一份**完全正常**的 xlsx 被判 `fail`（「1/1 页内容量不足」）。

    ⚠️ **我（gate-smith）复核时发现 Lead 的原话需要修正**：
    Lead 说「**任何** xlsx 必然 fail」，实测**不是**字面事实 ——
    10 行 × 4 列的工作簿能读出 168 字符，**会 `pass`**。
    准确的说法是：**该阈值与表格的行列数无关**（它数的是字符），
    于是"行数少但完全合规"的表被判 fail，而"行数多"的表靠**行数**偶然通过
    —— **判据量与它声称要量的东西不是同一个量**。这仍然是缺陷，且修法不变。
    实测表（`tests/test_gates_real_table_xlsx.py` 有对应断言）：
    3行×4列 → 56 字 → fail；10行×4列 → 168 字 → pass；30行×4列 → 568 字 → pass。

    ## 判据

    逐工作表：`非空行数 ≥ XLSX_MIN_TABLE_ROWS` **且** `最大列数 ≥ XLSX_MIN_TABLE_COLUMNS`
    ⇒ 该表达标。**≥1 张表达标** ⇒ `pass`；一张都不达标 ⇒ `fail`。

    ⚠️ 与 `real_table` 的 xlsx 判据**共用同一份结构事实**（`inspect_xlsx`）
    与**同一组阈值常量**，但**问的不是同一个问题**：
    `content_amount` 问「量够不够」（⓪ 号分母守卫：一张都不达标 = 空壳 ⇒ `fail`），
    `real_table` 问「是不是真表格对象」（无网格且无伪装 ⇒ `not_checked`）。
    两者可以同时拒绝同一份产物（defense in depth），但**理由不同**（R-42）。
    """
    info = _xlsx_sheet_evidence(artifact_path)
    if info is None:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            "无法读取 xlsx 的工作表结构（产物缺失 / 不是合法 zip / OOXML 解析失败）："
            "内容量判据需要**行 × 列**结构，读不出即判不了。"
            "按宪法 6.5 fail-closed 不得视为通过",
        )

    sheets = info.get("sheets") or []
    if not sheets:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            "xlsx 内没有任何工作表 part，无法判定内容量（fail-closed）",
        )

    hits: list[str] = []
    ok: list[str] = []
    for sheet in sheets:
        rows = sheet.get("nonempty_rows", 0)
        columns = sheet.get("max_columns", 0)
        if rows >= XLSX_MIN_TABLE_ROWS and columns >= XLSX_MIN_TABLE_COLUMNS:
            ok.append(str(sheet.get("name", "?")))
            continue
        hits.append(
            f"工作表「{sheet.get('name', '?')}」· 内容量不足"
            f"（非空 {rows} 行 × {columns} 列，要求 ≥{XLSX_MIN_TABLE_ROWS} 行且"
            f" ≥{XLSX_MIN_TABLE_COLUMNS} 列）"
        )

    scanned = (
        f"扫描 {len(sheets)} 张工作表 / "
        f"{sum(int(s.get('cells', 0)) for s in sheets)} 个单元格"
    )
    if not ok:
        # ⓪ 号分母守卫的同一条纪律：**一张表都不达标 = 空壳**，绝不 pass。
        return make_check_result(
            CHECK_NAME,
            "fail",
            f"{scanned}，{len(sheets)} 张工作表**全部**未达 xlsx 内容量判据"
            f"（要求 ≥{XLSX_MIN_TABLE_ROWS} 行 × ≥{XLSX_MIN_TABLE_COLUMNS} 列；"
            "计量单位是**行 / 表**，不是页/段的字数 —— 裁定 C-3.2）",
            hits,
        )

    return make_check_result(
        CHECK_NAME,
        "pass",
        f"{scanned}，{len(ok)} 张工作表内容量达标"
        f"（要求 ≥{XLSX_MIN_TABLE_ROWS} 行 × ≥{XLSX_MIN_TABLE_COLUMNS} 列，"
        "计量单位是**行 / 表**，不是页/段的字数 —— 裁定 C-3.2）"
        + (f"；未达标：{len(hits)} 张" if hits else ""),
    )


def _check_chart_amount() -> dict[str, Any]:
    """图表的"内容量"：**概念不适用**（裁定 C-3.2 的延伸，开发者 2026-10-13）。

    ## ★为什么是「概念不适用」而不是「补一条数据点判据」

    本检查项的计量单位是**散文 / 页**（`≥MIN_PARAGRAPHS` 段 且
    `≥MIN_CONTENT_CHARS` 字）。图表**没有段落、没有字数**这个概念 ——
    实测一份 3 类目 / 3 数据点的**完全合法**图表（`render_svg()` 产物，
    2285 字节）经视图读出 4 个 `<text>` 节点（标题 + 3 个类目标签），
    被判 `fail`「1/1 页内容量不足」⇒ **任何合法图表都结构性 fail**。

    ★这与 task-58 修掉的 xlsx 缺陷**同源**（"改用该产物类型自己的计量单位"，
    C-3.2），但**处置不同**，理由必须写清（R-42 —— 同名不等于同因）：

    | | xlsx | chart |
    |---|---|---|
    | 有无数值可计的"量"？ | **有** —— 行 × 列 | **有** —— 数据点 |
    | 那个量是否已被别的门禁量过？ | **没有** | **★有** —— `chart_data_points`（`MIN_CHART_DATA_POINTS` = 3，且**已对 `.svg` 真跑**，实测 pass） |
    | ⇒ 处置 | **补自有判据**（行/表） | **判为概念不适用** |

    ⇒ **若这里也补一条「数据点 ≥3」，就是两个门禁问同一个问题** ——
    那不是 defense in depth，是**覆盖幻觉**（R-32 家族：同一份产物上的
    多个门禁并不因为数量多而更安全，判据重复只会让报告看起来更严密）。
    **图表的"内容充分性"由 `chart_data_points` 独占负责。**

    ⚠️ 本分支**不检查** `artifact_path` 是否存在：本项对图表恒为"判不了"，
    与产物内容无关（若产物缺失，`render_readback` 等项会负责报出来）。
    """
    return make_check_result(
        CHECK_NAME,
        "not_checked",
        "图表（`.svg`）没有「段落 / 字数」概念 —— 本检查项的计量单位是**散文 / 页**"
        "（要求 ≥1 段且 ≥120 字），对图表**概念不适用**（**不是**「判不了」，"
        "也**不是**「未实现」）。"
        "★图表的**内容充分性**由 `chart_data_points` 负责"
        f"（数据点 ≥{MIN_CHART_DATA_POINTS}，已对 `.svg` 真跑）—— "
        "在此处再量一遍只会造成覆盖幻觉（R-32 家族）。裁定 C-3.2 延伸 / task-62。",
    )


def check(
    slides: Any,
    *,
    kind: str | None = None,
    artifact_path: Any = None,
    materials: Any = None,
    request: str | None = None,
) -> dict[str, Any]:
    """扫描整个产物，返回契约 `CheckResult`（name=`content_amount`）。

    - `kind` 决定**计量单位与判据口径**：
      `"docx"` 走裁定 C-3.2（节/表外正文字数，见上）；
      `"xlsx"` 走**行 / 表**口径（裁定 C-3.2 的"改用该产物类型自己的计量单位"）；
      `"chart"` 走**概念不适用**（图表无段落/字数；充分性由 `chart_data_points` 负责，
      见 `_check_chart_amount()`）；
      其余走 pptx 口径（页/段的字数）。
    - `kind="docx"` 时需 `artifact_path` 提供**真表格物证**（`real_table.inspect_docx`）。
    - `kind="xlsx"` 时需 `artifact_path` 提供**行 × 列结构**（`real_table.inspect_xlsx`）。
    - `kind="chart"` 时**不看** `artifact_path`（本项对图表恒判不了，与产物内容无关）。
    - `materials`：AC-17.1 的「可溯源事实条件」输入（材料正文）。**`None` = 未提供材料
      ⇒ 本条件不执行**（保持旧行为；`dispatch` 真实入口会传 `materials_dir`，故生产路径必执行）。
    - `request`：**AC-19（C 案）**的「是否请求合计节」输入。`None` = 未提供请求
      ⇒ 合计算节豁免**不生效**（守卫④：未请求不得自升为合计算节）。

    ⚠️ xlsx 与 chart 两个分支**都在 `normalize_slides()` 之前**返回 ——
    xlsx 的判据完全基于产物的**行 × 列结构**，chart 的判据是"这个计量单位不存在"，
    两者都与页面视图的"段/字"无关。若仍走视图路径，
    就等于把散文阈值套回电子表格 / 矢量图形（本任务要修的正是在这一点）。
    """
    if kind == "chart":
        return _check_chart_amount()
    if kind == "xlsx":
        return _check_xlsx_amount(artifact_path)

    normalized = normalize_slides(slides)
    if normalized is None:
        return make_check_result(CHECK_NAME, "not_checked", _UNKNOWN_INPUT)
    material_text = _material_text(materials)

    unparsed: list[int] = []
    hits: list[str] = []
    checked = 0
    exempt_seen = 0
    not_applicable_seen = 0
    # ★task-39 / 裁定 C-3.2（docx 专用）
    is_docx = kind == "docx"
    unit = _DOCX_UNIT if is_docx else _PPTX_UNIT
    table_evidence = _docx_table_evidence(artifact_path) if is_docx else None
    docx_by_body = 0
    docx_by_table = 0
    # ★AC-19：合计算节豁免的计数与证据（detail 必须能自证「哪一节、凭什么」）
    total_exempt_by_kind = 0
    total_exempt_notes: list[str] = []
    docx_undecidable: list[int] = []
    total_table_rows = 0

    # ★R-278（外部审查 B-5）：**豁免页型的数量必须有上限**，否则模型可以自填 `closing`
    #   把任意短内容页豁免掉。实测（同一份 4 页 deck，只改第 5 页的自填 kind）：
    #     第5页标 `closing` → **pass**（"3 页内容量达标，2 页按页型豁免"）
    #     第5页标 `content` → **fail**（"1/4 页内容量不足"）
    #   —— 内容完全相同，差别只在**模型自己填的字段**。这是漏洞，不是误报。
    #
    # ⚠️ **为什么按"数量"而不是"位置"**：既有契约（`tests/test_gates_pptx.py::
    #   test_closing_page_plus_real_content_still_passes`）明确锁住"豁免页型不看位置"
    #   —— 那条测试**故意**把 `closing` 放在第 1 页，防止实现只对 `cover` 特判。
    #   我最初写成"cover 必须第 1 页、closing 必须最后 1 页"，**打破了这条契约**（测试变红）。
    #   ⇒ 改为数量上限：每种豁免页型**至多生效 1 个**，多出来的按内容页计。
    #   这既保住"声明即豁免"的语义，又堵住"批量标 closing 逃过字数要求"。
    _exempt_quota: dict[str, int] = {k: 1 for k in EXEMPT_KINDS}
    _demoted: list[int] = []

    for slide in normalized:
        is_exempt = slide.kind in EXEMPT_KINDS
        if is_exempt:
            left = _exempt_quota.get(slide.kind, 0)
            if left <= 0:
                # 超额的自称豁免 ⇒ 降级为内容页（该判就判）
                is_exempt = False
                _demoted.append(slide.index + 1)
            else:
                _exempt_quota[slide.kind] = left - 1
        is_not_applicable = slide.kind in NOT_APPLICABLE_KINDS
        if not slide.fields and not slide.title.strip():
            unparsed.append(slide.index + 1)
            continue
        if is_not_applicable:
            # 「不适用」≠「豁免」：这一节根本不是内容页，不进分母也不算豁免
            # （但仍受下面的 ⓪ 号守卫保护）。
            not_applicable_seen += 1
            continue
        if is_exempt:
            exempt_seen += 1
            continue

        checked += 1

        if is_docx:
            # ---- 裁定 C-3.2：表格行【不进】正文计数（裁定 (i)）----
            body_fields = [f for f in slide.non_empty_fields if not _is_table_row(f)]
            table_rows = len(slide.non_empty_fields) - len(body_fields)
            total_table_rows += table_rows
            paragraphs = len(body_fields)
            chars = sum(count_content_chars(field) for field in body_fields)

            if paragraphs >= MIN_PARAGRAPHS and chars >= MIN_CONTENT_CHARS:
                # ★AC-17.1（SPEC 007）：字数达标只是第一条件；还须**每节 ≥1 个可溯源事实**。
                #   0 事实的节即使字数达标也判 fail，detail 写明「无可溯源事实」。
                if material_text is not None and not _facts_in(
                    "\n".join(body_fields), material_text
                ):
                    hits.append(
                        f"第{slide.index + 1}节（{slide.kind}）· 无可溯源事实"
                        f"（表外正文 {paragraphs} 段 **{chars} 个有效字符**，字数达标；"
                        "但材料中找不到可逐字核对的数字 / 专名 / ≥12 字连续片段）"
                    )
                    continue
                docx_by_body += 1
                continue
            # ★AC-19（C）：合计算节免 120 字下限（≥1 可溯源事实 或 显式缺项声明）
            _exempt_reason = _total_section_exemption(
                title=slide.title,
                fields=body_fields,
                material_text=material_text,
                request=request,
                already_exempted=total_exempt_by_kind,
                chars=chars,
            )
            if _exempt_reason is not None:
                total_exempt_by_kind += 1
                total_exempt_notes.append(
                    f"第{slide.index + 1}节（{_exempt_reason}）"
                )
                continue
            # (b) 「含 ≥1 行真表格」——**必须有正面物证**（R-41/R-89）
            if table_rows and table_evidence:
                # ★AC-17.1：真表格路径同样要求「每节 ≥1 个可溯源事实」——
                #   表格行也算该节的正文证据（数字通常来自 materials/）。
                if material_text is not None and not _facts_in(
                    "\n".join(slide.non_empty_fields), material_text
                ):
                    hits.append(
                        f"第{slide.index + 1}节（{slide.kind}）· 无可溯源事实"
                        "（含 ≥1 行真表格，但材料中找不到可逐字核对的数字 / 专名 / "
                        "≥12 字连续片段）"
                    )
                    continue
                docx_by_table += 1
                continue
            if table_rows and table_evidence is None:
                # ⚠️ 有表格形态的行，但**读不出**产物里有没有真表格
                # ⇒ 判不了 (b) ⇒ 按 fail-closed 记 not_checked（**不得凭空判 fail**）
                docx_undecidable.append(slide.index + 1)
                continue
            hits.append(
                f"第{slide.index + 1}节（{slide.kind}）· 内容不足"
                f"（表外正文 {paragraphs} 段 **{chars} 个有效字符**，要求 ≥{MIN_PARAGRAPHS} 段且"
                f" ≥{MIN_CONTENT_CHARS} 个；或含 ≥1 行真表格；"
                f"本节的表格形态行 {table_rows} 行）"
            )
            continue

        paragraphs = len(slide.non_empty_fields)
        chars = sum(count_content_chars(field) for field in slide.non_empty_fields)

        if paragraphs < MIN_PARAGRAPHS or chars < MIN_CONTENT_CHARS:
            # ★AC-19（C）：合计算节免 120 字下限（与 docx 同一判据、同一守卫）
            _exempt_reason = _total_section_exemption(
                title=slide.title,
                fields=list(slide.non_empty_fields),
                material_text=material_text,
                request=request,
                already_exempted=total_exempt_by_kind,
                chars=chars,
            )
            if _exempt_reason is not None:
                total_exempt_by_kind += 1
                total_exempt_notes.append(
                    f"第{slide.index + 1}页（{_exempt_reason}）"
                )
                continue
            hits.append(
                f"第{slide.index + 1}页（{slide.kind}）· 内容不足"
                f"（{paragraphs} 段 **{chars} 个有效字符**，要求 ≥{MIN_PARAGRAPHS} 段且 ≥{MIN_CONTENT_CHARS} 个）"
            )

    # ⚠️ **这是第二道防线，不是重复代码**（plan.md R-27，2026-10-11 审计确认）。
    #
    # 同一不变量「认不出 → not_checked，绝不当成空内容扫过」在**两层**各实现一次：
    #
    #   | 层 | 位置 | 作用 |
    #   |---|---|---|
    #   | ① 归一化 | `placeholder._normalize_slide` | 不可识别输入 → 返回 **None** |
    #   | ② 本分支 | 这里 → `unparsed` | 已归一化出的**空对象** → `not_checked` |
    #
    # **两层都不可被单独删除而不改变行为**：
    #   · 删②：①返回 None 时整体转 not_checked 的路径仍在，但**空对象**（若①将来
    #     因改动而产出）会被当成"合法的空页"走进 `hits` → 语义从 not_checked 变成 fail。
    #   · 删①（改成返回空对象）：**实测全量 819 条既有测试仍全绿** —— 因为②把行为兜住了。
    #     → 这正是为什么必须有一条**直接断言①返回值**的测试
    #       （`tests/test_gates_pptx.py::test_unrecognizable_input_yields_none_not_empty_object`）。
    #
    # **为什么两层要分开**（不是疏忽的重复）：①判"这个输入我认得吗"（结构问题），
    # ②判"这页归一化出来是空的吗"（内容问题）。二者判据不同、失败语义也不同
    # （①的 not_checked 表示"没检查"，②的 not_checked 表示"检查了但这些页无法计数"）。
    if unparsed:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"以下{unit}没有任何可数的文本字段（{unit}对象可能未解析出来），"
            f"按宪法 6.5 fail-closed 不得视为通过：第 {', '.join(map(str, unparsed))} {unit}",
        )

    # ---- ⓪ 分母守卫：全部豁免 ≠ 全部合格（plan.md R-29）-------------------
    #
    # `checked == 0` 意味着**没有任何一页受过内容量判定**：
    # 要么整份产物只有封面/封底（豁免页），要么只有 preamble（不适用页）。
    # 此时若返回 `pass`，就是"一页都没判"被当成"每一页都合格" —— 真 fail-open。
    #
    # ⚠️ 这条守卫**必须**放在 `hits` 之后、`pass` 之前，且**不可**用
    # 「把豁免页算进分母」来替代：那样会让封面/封底也吃 120 字门槛，
    # 违反 spec C-1「非封面页」的明确裁定（会把合格 PPT 也毙掉）。
    #
    # ⚠️ 顺序要点：`unparsed` 分支在前 —— 若页面连文本字段都没有，
    # 那是"页面对象可能没解析出来"，语义是 `not_checked`（没检查），
    # 不该被这条守卫改写成 `fail`（检查了且违规）。二者不可互换。
    if checked == 0:
        detail_parts = [
            f"全产物没有任何可计数内容{unit}（分母为 0）："
            f"每一{unit}要么是封面/封底等豁免{unit}型，要么是不参与判定的{unit}"
        ]
        if exempt_seen:
            detail_parts.append(
                f"{exempt_seen} {unit}按{unit}型豁免（{'、'.join(sorted(EXEMPT_KINDS))}）"
            )
        if not_applicable_seen:
            detail_parts.append(
                f"{not_applicable_seen} {unit}不适用（{'、'.join(sorted(NOT_APPLICABLE_KINDS))}）"
            )
        if _demoted:
            detail_parts.append(
                f"⚠️ 第 {', '.join(map(str, _demoted))} {unit}自称封面/封底但**位置或数量不合法**"
                f"（每份产物最多 1 个 cover、1 个 closing），"
                f"已按内容{unit}计（R-278）"
            )
        detail_parts.append(
            "「全部豁免」不等于「全部合格」——按宪法 6.3/6.5 fail-closed 判 fail，"
            f"产物必须至少有 1 {unit}承担 ≥{MIN_PARAGRAPHS} 段且 ≥{MIN_CONTENT_CHARS} 字的正文"
        )
        return make_check_result(CHECK_NAME, "fail", "；".join(detail_parts))

    # ★task-39 / 裁定 C-3.2：有节**依赖 (b)** 却读不出真表格物证 ⇒ 判不了，不是 fail。
    #   ⚠️ 必须放在 `hits` **之前** —— 否则"读不出"会被 `hits` 吞成 fail（凭空造结论，R-41）。
    if docx_undecidable:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"以下{unit}的表外正文不足，需按「含 ≥1 行真表格」豁免，"
            "但**无法读取产物的表格物证**（`real_table.inspect_docx()` 返回不可用）⇒ "
            "**判不了**该节是表格节还是空壳节："
            f"第 {', '.join(map(str, docx_undecidable))} {unit}。"
            "按宪法 6.5 fail-closed 记为未检查，**不得视为通过**"
            "（⚠️ 也**不得**当成 fail —— 那是凭空造结论）",
        )

    if hits:
        if is_docx:
            # ★AC-17.1：detail 必须**分报两种拒因**——「字数/表格不足」与「无可溯源事实」
            #   是两条不同的判据，合成一句会让读者以为只是字数问题（不可诊断）。
            n_unfacted = sum(1 for h in hits if "无可溯源事实" in h)
            detail_docx = (
                f"{len(hits)}/{checked} {unit}内容不足"
                f"（要求表外正文 ≥{MIN_PARAGRAPHS} 段且 ≥{MIN_CONTENT_CHARS} 字，"
                f"或含 ≥1 行真表格；封面/封底豁免："
                f"{'、'.join(sorted(EXEMPT_KINDS))}）"
            )
            if n_unfacted:
                detail_docx += (
                    f"；其中 **{n_unfacted} {unit}字数/表格已达标但「无可溯源事实」**"
                    "（AC-17.1：每节须 ≥1 个可逐字核对的事实 —— 材料里的数字串 / "
                    "书名号或引号内专名 / 与材料共享 ≥12 字连续片段）"
                )
            if total_exempt_by_kind:
                # ★v3.7：豁免证据在 **fail** 分支也要落（旧实现只在 pass 分支渲染 ⇒
                #   用 quality-report 字符串扫描判「0 触发」会假阴性）。
                detail_docx += (
                    f"；另其中 {total_exempt_by_kind} {unit}按**合计算节豁免**"
                    f"（AC-19：{'; '.join(total_exempt_notes)}）"
                )
            return make_check_result(CHECK_NAME, "fail", detail_docx, hits)
        detail_pptx = (
            f"{len(hits)}/{checked} 页内容量不足"
            f"（要求 ≥{MIN_PARAGRAPHS} 段且 ≥{MIN_CONTENT_CHARS} 字，封面/封底豁免："
            f"{'、'.join(sorted(EXEMPT_KINDS))}）"
        )
        if total_exempt_by_kind:
            # ★v3.7：同 docx —— fail 分支也要能看见豁免证据。
            detail_pptx += (
                f"；另其中 {total_exempt_by_kind} 页按**合计算节豁免**"
                f"（AC-19：{'; '.join(total_exempt_notes)}）"
            )
        return make_check_result(CHECK_NAME, "fail", detail_pptx, hits)

    if is_docx:
        # ★R-54：detail 必须**分报**（裁定 (i) 要求「正文 N 字 + 表格 M 行」），
        #   且必须写清**计数口径**（表格行不进正文字数）与**物证来源**。
        pass_parts = [
            f"{checked} {unit}内容量达标（要求表外正文 ≥{MIN_PARAGRAPHS} 段且"
            f" ≥{MIN_CONTENT_CHARS} 字，或含 ≥1 行真表格）"
        ]
        if docx_by_body:
            pass_parts.append(f"其中 {docx_by_body} {unit}按表外正文达标")
        if total_exempt_by_kind:
            _notes = "; ".join(total_exempt_notes)
            pass_parts.append(
                f"其中 {total_exempt_by_kind} 节按**合计算节豁免**"
                f"（AC-19：豁免后有效字符 ≥{MIN_TOTAL_EXEMPT_CHARS}，且 ≥1 可溯源金额"
                f"或显式缺项声明；{_notes}）"
            )
        if docx_by_table:
            pass_parts.append(
                f"其中 {docx_by_table} {unit}按「含真表格」达标"
                f"（物证：产物含 {table_evidence} 个 `<w:tbl>`，"
                f"经 `real_table.inspect_docx()` 读取）"
            )
        pass_parts.append(
            f"⚠️ 计数口径：**表格行不进正文字数**（本节共 {total_table_rows} 行表格形态行，"
            "未计入正文字数）—— 否则一张空表也能凑够字数（R-19 家族）"
        )
        if exempt_seen:
            pass_parts.append(f"{exempt_seen} {unit}按{unit}型豁免")
        if not_applicable_seen:
            pass_parts.append(f"{not_applicable_seen} {unit}不适用（不参与判定）")
        return make_check_result(CHECK_NAME, "pass", "，".join(pass_parts))

    pass_parts = [f"{checked} 页内容量达标（≥{MIN_PARAGRAPHS} 段且 ≥{MIN_CONTENT_CHARS} 字）"]
    if total_exempt_by_kind:
        _notes = "; ".join(total_exempt_notes)
        pass_parts.append(
            f"其中 {total_exempt_by_kind} 页按**合计算节豁免**"
            f"（AC-19：豁免后有效字符 ≥{MIN_TOTAL_EXEMPT_CHARS}，且 ≥1 可溯源金额"
            f"或显式缺项声明；{_notes}）"
        )
    if exempt_seen:
        pass_parts.append(f"{exempt_seen} 页按页型豁免")
    if not_applicable_seen:
        pass_parts.append(f"{not_applicable_seen} 页不适用（不参与判定）")
    return make_check_result(CHECK_NAME, "pass", "，".join(pass_parts))
