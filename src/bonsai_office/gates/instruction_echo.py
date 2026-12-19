r"""指令回声与模板残留门禁（FR-020 / plan.md R-6 与 R-9）。

本模块承载契约 `quality-report.schema.json#/$defs/CheckResult.name` 里的**两个**检查项：

| 检查项 | 语义 | 违约后果 |
|---|---|---|
| `instruction_echo` | 模型把**提示词/用户请求的原话**抄进产物正文 | 产物不可直接交付（读者看到的是写给模型看的话） |
| `template_residue` | 产物里残留**未填充的模板**（下划线空位、`XX年XX月`、`000-0000-0000`、`【】`…） | 同上（旧项目实测 BLOCKER） |

## 一、为什么是"回声"，以及它真实发作过

`plan.md` R-6 记录：**模型把提示词内容抄进产物**是实测缺陷，不是假想。
旧项目审计留有量化基线（`/data/minicpm-agent拉取/reports/DELIVERY.md:59`、
`experiments/needle_v4/EXPERIMENTS.md:119`）：

- **指令回声 5/18**（修复后 0/18）—— 真实发生。
- 具体形态（`EXPERIMENTS.md:165,185`）：`字数800字以内`、`要求：X页。资料：` **进了页面**；
  `clear_page_content` 的净化白名单里有 `左栏/右栏/只展示/不要制造/一个结论/来源只进`——
  这些**都是修复指令被写进正文**的实例。
- 反向陷阱（`sprint2_reject_attribution.md:62`）：只滤"指令回声"不够，**缺陷反馈回声**
  也要滤 —— 正文出现 `数字溯源`/`待处理` 等**门禁词汇**同样是回声。

`model/prompt.py` 的 `RULE_NO_ECHO` 正是对这条缺陷的明令：
"不得把本提示词的内容抄进输出，也不得把用户的请求原文、「已知材料」「输出清单」等
章节名或字段名当作正文内容。"

## 二、阈值怎么定的（实测，不是拍脑袋）

**关键区分**：产物与**材料**重合是**必须的**（模型就该引用材料里的数字），
所以回声检测**只比对"指令面"**（提示词脚手架 + 用户请求），**绝不比对材料**。

实测标定（45 份真实产物，`/data/tmp-pptx/` 下 verify/ 与 refac/ 的 pptx，
由 `pptx_writer.read_deck_views()` 回读）：

| 比对对象 | 干净产物上的最长公共连续串 | 结论 |
|---|---|---|
| 提示词脚手架（PREAMBLE + 硬性禁令 + 结构骨架） | **4 字** | 脚手架**几乎不会**偶然出现在正文里 |
| 用户请求（正文部分，不含标题） | **5 字** | 正文偶然抄请求的上限很低 |
| 用户请求（**标题**） | **8 字** | 标题**本来就该**呼应请求主题 → 故标题豁免 |
| 材料 | 14 字 | **高重合是正常的** → 材料**不参与**回声比对 |

由此定 `REQUEST_ECHO_MIN_CHARS = 12`：比"正文偶然重合上限 5"高 **7 字**，
比"标题合法重合 8"高 4 字（且标题另做豁免），又能覆盖真实回声形态
（`要求：6 页。资料：…` 这类整句 ≥12 字）。

标记类判据（提示词脚手架标记 + 指令语气短语，共 46 条）在同样 45 份干净产物上
**误报 0/45**（逐条实测，见 `tests/test_gates_echo.py` 的误报率测试）。

## 三、与 `gates/placeholder.py` 的边界（**已报告 Lead，未擅自改它**）

`placeholder.py` 已覆盖**方括号**模板占位符（`[您的姓名]`/`[公司名称]`，
由 `find_bracket_placeholders()` 判定）与字面占位词（`待补充`/`TBD`/`XXX`…）。

本模块的 `template_residue` **刻意不重复这些**，只补**它漏掉的那一类**——
"掩码/空位"形态。实测 `placeholder.py` 的覆盖缺口（对同一组字符串逐一试过）：

| 输入 | `placeholder.py` | 本模块 `template_residue` |
|---|---|---|
| `[您的姓名]` | ✅ 已抓 | 留给它（不重复报） |
| `XXX` / `TBD` / `待补充` | ✅ 已抓 | 留给它（不重复报） |
| `XX年XX月XX日` | ❌ **漏** | ✅ 本模块抓 |
| `2026年XX月` | ❌ **漏** | ✅ |
| `姓名：______` | ❌ **漏** | ✅ |
| `联系电话：000-0000-0000` | ❌ **漏** | ✅ |
| `＊＊＊` | ❌ **漏** | ✅ |
| `公司名称：【】` | ❌ **漏** | ✅ |
| `（此处填写）` | ❌ **漏** | ✅ |
| `联系人：某某` | ❌ **漏** | ✅ |

两处**判据不重叠**（互补），但报告层面可能同时出现 `placeholder_text=fail` 与
`template_residue=fail`——**这不是矛盾，是纵深防御**：它们的词表来源不同
（`config.PLACEHOLDER_PATTERNS` vs 本模块的掩码规则），任一被误删另一仍能拦住。

## 四、fail-closed

- 拿不到产物文本（文件不存在 / 无法解析 / 空文本）→ `not_checked`（宪法 6.5）。
- 空文本**绝不**返回 `pass`：空产物不是"没有回声"，是"无法判定"。
"""

from __future__ import annotations

import re
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from bonsai_office.gates.placeholder import make_check_result
from bonsai_office.model import prompt as _prompt
from bonsai_office.textquality import self_reference as _self_reference

#: 契约 `CheckResult.name` 枚举值。
CHECK_NAME_ECHO = "instruction_echo"
CHECK_NAME_RESIDUE = "template_residue"

# ---------------------------------------------------------------------------
# 一、指令回声：提示词脚手架标记
#
# 这些字符串**只可能出现在提示词里**，正常读者向正文不会出现。
# 它们**不是手抄后就算数** —— `tests/test_gates_echo.py::test_markers_really_come_from_prompt`
# 会把每条标记拿去 `prompt.render_prompt()` 的真实输出里做包含断言：
# 若 `model/prompt.py` 改了措辞，该测试立刻变红，标记不会悄悄失效（R-13 的"契约是双层的"教训）。
#
# 前半部分**直接来自 prompt.py 的常量**（宪法 3.1：单一真相源，不抄）；
# 后半部分是 `render_prompt()` 内联的章节标题（prompt.py 未导出为常量），
# 故在此再述一份，**并由上述测试绑定到真实提示词**。
# ---------------------------------------------------------------------------

#: 直接从 `model/prompt.py` 取，避免两份真相。整条禁令很长，故只取其中
#: **不会出现在正文里的特征片段**（下方 `_RULE_FRAGMENTS`）。
PROMPT_RULES: tuple[str, ...] = tuple(_prompt.HARD_RULES)

#: 从提示词脚手架里提取的**特征短语**（每条都是"只可能写给模型看"的话）。
RULE_FRAGMENT_MARKERS: tuple[str, ...] = (
    "禁止出现完整英文句子",
    "禁止占位符",
    "禁止编造",
    "禁止指令回声",
    "禁止输出推理过程",
    "不得把本提示词的内容抄进输出",
    "不得虚构材料中没有的信息",
    "不得输出思考链",
    "面向读者的成品文字",
    "代码块围栏",
    "只输出那一个 JSON 对象",
)

#: `PREAMBLE` 的特征短语。
PREAMBLE_MARKERS: tuple[str, ...] = (
    "你是中文办公文档内容生成器",
    "你只负责生成",
    "不负责排版",
)

#: `render_prompt()` 内联的章节标题与结构标记（prompt.py 未导出为常量）。
#: ⚠️ 这些**必须**与真实提示词一致 —— 由
#: `test_markers_really_come_from_prompt` 逐条绑定。
PROMPT_SECTION_MARKERS: tuple[str, ...] = (
    "## 硬性要求",
    "违反任意一条即视为不合格输出",
    "## 输出 JSON 的结构",
    "字段名必须逐字一致",
    "不得增删字段",
    "=== JSON 结构开始 ===",
    "=== JSON 结构结束 ===",
    "## 用户请求",
    "## 已知材料",
    "唯一可引用的信息来源",
    "## 输出清单",
    "id 原样照抄",
    "## 现在开始",
    "不要解释，不要代码块围栏，不要思考过程",
    "checklist_item_id",
    "[Start thinking]",
    "[/End thinking]",
    "<think>",
)

#: 提示词脚手架标记的全集（单一入口）。
PROMPT_SCAFFOLDING_MARKERS: tuple[str, ...] = (
    PREAMBLE_MARKERS + RULE_FRAGMENT_MARKERS + PROMPT_SECTION_MARKERS
)

# ---------------------------------------------------------------------------
# 二、指令回声：指令语气短语
#
# 来源是旧项目**实测的回声形态**（见模块 docstring 引用的三处记录），
# 加上本项目提示词点名禁止的"章节名/字段名当正文"。
# 这些形态的共同点：**正文里出现它们，就说明写的是"要求"而不是"成品"**。
# ---------------------------------------------------------------------------

#: 指令语气短语。每条都对应一次真实观测或一条明令。
#:
#: ## 为什么有些旧项目形态**没有**收进来（诚实的覆盖缺口）
#:
#: 旧项目的净化白名单（`handover_v6_ppt_redesign.md:118`）列了
#: `左栏/右栏/只展示/不要制造/一个结论/来源只进`。它们是**真实发生过的**回声形态，
#: 但**裸词面匹配会误杀正当正文**——本文件的两条防误报测试当场证明了这一点：
#:
#: | 形态 | 正当正文（不得误报） | 收紧后的判据 |
#: |---|---|---|
#: | `左栏/右栏` | 「**左侧**栏列出结论，**右侧**栏展示数据来源」 | 只匹配**精确** `左栏`/`右栏`（`左侧`/`右侧` 是正常中文，不含 `左栏` 子串） |
#: | `只展示` | 「本次促销**只展示**在华东区域的门店」 | 只匹配**句首/子句首**的 `只展示`（指令是祈使句，正文里的"只展示"多在句中作状语） |
#:
#: 这是**有意的取舍**：零容忍门禁宁可放过模糊形态，也不能误杀正常产物。
#: 缺口如实记在这里，并作为回报里的"误报/漏报诚实报告"一部分。
INSTRUCTION_PHRASE_PATTERNS: tuple[tuple[str, str], ...] = (
    # —— 旧项目实测：任务参数被写进页面（EXPERIMENTS.md:165,185）——
    # 这些是"写给模型的参数"，正常读者向正文绝不会出现，属高置信度。
    ("page_limit_param", r"要求\s*[:：]?\s*\d+\s*页"),
    ("page_limit_param2", r"控制在\s*\d+\s*页"),
    ("page_limit_param3", r"\d+\s*页\s*(?:以内|左右|以下)"),
    ("word_limit_param", r"字数\s*\d+\s*字\s*(?:以内|左右|以下)"),
    ("material_param", r"(?:资料|材料)\s*[:：]\s*[/／]"),
    # —— 旧项目实测的"缺陷反馈回声"（sprint2_reject_attribution.md:62）——
    # 门禁词汇出现在读者向正文里必然是回声。
    ("gate_vocab", r"数字溯源|待处理|门禁|拒因|校验失败"),
    # —— 旧项目的版式指令回声（handover:118），收紧为精确词 + 句首祈使 ——
    ("column_instruction", r"左栏|右栏"),
    ("show_only_imperative", r"(?:^|[\n。；;])\s*只(?:展示|输出|写|保留|放)"),
    ("dont_do_imperative", r"(?:^|[\n。；;])\s*不要(?:制造|输出|添加|出现|写|放|使用)"),
    ("one_conclusion", r"一个结论"),
    ("source_gate", r"来源只进"),
    # —— 提示词点名的"把请求原文/章节名当正文"（RULE_NO_ECHO）——
    ("ask_to_write", r"请(?:帮我|你|给我)?(?:写|做|生成|制作|输出|起草)"),
    ("must_match", r"正文(?:数字)?必须"),
    # —— 臂 6 / S2：**槽位字面回声**（run5 实测 2 条，`eval-tot-tot-e-02`）——
    #
    # 形态：模型把提示词里的**槽位字面**照抄进产物正文。
    # run5 实测那 2 条就是 `{calc:...}`（提示词里的省略号占位被原样抄走）。
    #
    # ⚠️ 为什么落在**这里**而不是 `PROMPT_SCAFFOLDING_MARKERS`：
    #    后者是**字面串包含**匹配（`marker in field`），且被
    #    `tests/test_gates_echo.py::test_markers_really_come_from_prompt`
    #    钉住"必须真的出现在 render_prompt() 输出里" ⇒ 往那里加**正则**会直接变红。
    #    这里是 `(name, regex)` 组 + `re.search`，才是正则该在的地方。
    #
    # ⚠️ 为什么 `{num:` 那条是**字面 `id`** 而不是 `\d+`：
    #    ① 条目名 `num_id_copy` 点明对象是 idiom 里的字面 `id`
    #       （`model/prompt.py` 的残余参数化占位正是 `{num:id}`）；
    #    ② `\d+`+形态（写值如 `{num:494}`）已由**契约层**判非法拦截
    #       （`slot_marker_error` → "槽位形态非法"），不需要门禁重复兜；
    #       门禁这一层管的是"**照抄了提示词的写法**"，而那写法里是 `id`。
    #    ③ 原派工单写的是 `\{num:\s*\id\s*\}` —— `\i` **不是合法正则转义**，
    #       `re.compile` 抛 `re.error: bad escape \i`（我实测确认）。此处按 ①② 修正。
    # ★2026-10-16 修"活靶移走"（eval-curator P0 实测，R-79 家族）：v3.1 把提示词
    #    的教学字面从 `{calc:...}` 改成参数化 `{calc:op(id,id...),digits:n}`（**有意**，
    #    不可照样抄写），旧判据 `\{calc:\s*\.\.\.\s*\}` 随即打空 —— 模型照抄
    #    **新**字面时门禁漏网（实测命中 []）。故补新字面判据；旧判据保留
    #    （防御深度：有人回退提示词或模型仍抄到旧字面时，两条都接住）。
    #    ⚠️ "判据必须命中当前提示词的实际输出"由
    #    test_slot_literal_patterns_track_the_prompt（tests/test_gates_echo.py）
    #    机械钉住 —— "判据与提示词分离"的整类缺陷靠那条断言防复发。
    ("slot_literal_calc_copy", r"\{calc:\s*\.\.\.\s*\}"),
    ("slot_literal_calc_param_copy", r"\{calc:\s*op\("),
    ("slot_literal_num_id_copy", r"\{num:\s*id\s*\}"),
)

#: 用户请求与正文的**回声最小连续长度**（归一化后计）。依据见模块 docstring 的标定表。
REQUEST_ECHO_MIN_CHARS: int = 12

#: 标题**豁免**请求回声比对的理由：标题本来就该呼应请求主题
#: （实测干净产物标题与请求合法重合达 8 字）。
#: 但**提示词脚手架标记**不豁免标题 —— 标题里出现"禁止占位符"必是回声。
#: ⚠️ 该豁免**只**适用于 `find_request_echo`（长公共串），
#: **不**适用于 `find_whole_request_copy`（整段回抄）—— 否则会豁免掉
#: Lead 实证的真实缺陷（title 逐字回抄整段请求）。见该函数 docstring。

#: 「字段值 ≈ 整段请求」的长度比值阈值。
#:
#: 标定依据（Lead 实证 + 本地实测）：
#: - 合法短标题 `2024年度合作社分红方案`（13 字）/ 请求 98 字 = **0.13** → 不判
#: - 缺陷形态：字段 == 整段请求 → 比值 **1.00** → 判
#: 0.80 落在两者之间且远离双方，留足安全边际。与 `config.REPETITION_THRESHOLD`
#: 取值一致（同为"近乎整段"的判据），便于记忆。
WHOLE_REQUEST_COPY_RATIO: float = 0.80

#: 整段回抄判据的**适用下限**：请求短于此长度时不适用。
#: 请求本身很短（例如就一句标题）时，"字段等于请求"是**合理**的（用户就是这么要求的），
#: 比值判据无从区分，故必须设下限，避免把正常短请求场景误杀。
WHOLE_REQUEST_COPY_MIN_REQUEST_CHARS: int = 40

# ---------------------------------------------------------------------------
# 三、模板残留：掩码/空位形态（**只补 placeholder.py 的缺口**，见 docstring 第三节）
# ---------------------------------------------------------------------------

#: 掩码字符集：`X`/`x`/`Ｘ`。
#:
#: ⚠️ **判据必须要求"真的有一个掩码字符"**。首版 `cjk_date_mask` 允许全数字组合，
#: 结果在真实产物上把**合法日期** `2026 年 12 月 31 日` 判成模板残留 ——
#: 45 份干净产物里 **14 份误报**，是负对照当场抓出来的（plan.md R-13 的教训）。
#: 故下面每条"日期/月份"类规则都形如 `(?:掩码|数字)` 且**至少一个位置必须是掩码**，
#: 由 `_has_mask_char()` 事后校验。
_MASK_RE = re.compile(r"[XxＸ]")

#: 掩码/空位形态。**每条规则都必须要求出现真实掩码字符**（见 `_MASK_RE` 说明）。
_RESIDUE_PATTERNS: tuple[tuple[str, str], ...] = (
    # 下划线空位：`姓名：______`、`日期：____年__月__日`
    ("underscore_blank", r"_{3,}"),
    # 星号掩码：`＊＊＊`
    ("star_mask", r"[＊\*]{3,}"),
    # 中文日期掩码：`XX年XX月XX日`、`2026年XX月`、`XX月XX日`
    # 由 `_has_mask_char` 保证至少一个分量是掩码（否则 `2026 年 12 月 31 日` 会误报）
    ("cjk_date_mask",
     r"(?:[XxＸ]{1,4}|\d{1,4})\s*年\s*(?:[XxＸ]{1,4}|\d{1,2})\s*月"
     r"(?:\s*(?:[XxＸ]{1,4}|\d{1,2})\s*日)?"),
    ("cjk_month_mask", r"(?:[XxＸ]{1,4}|\d{1,2})\s*月\s*(?:[XxＸ]{1,4}|\d{1,2})\s*日"),
    # 电话掩码：`000-0000-0000`、`XXX-XXXX-XXXX`。
    # 每个分量都是"至少 3 个 0"或"至少 2 个 X" —— 真实号码不会如此规整。
    ("phone_mask", r"\b(?:0{3,}|[XxＸ]{2,})[-–—](?:0{3,}|[XxＸ]{2,})"
                   r"(?:[-–—](?:0{3,}|[XxＸ]{2,}))*"),
    # 邮箱掩码：`xxx@xxx.com`。要求**两侧都有掩码**（只打码一半可能是笔误，不判）。
    ("email_mask", r"[A-Za-z0-9._%+-]*[Xx]{2,}[A-Za-z0-9._%+-]*@[Xx]{2,}\.[A-Za-z]{2,}"),
    # 空容器：`【】`、`（）`、`〔〕`（**不含** `[]` —— 那是 Markdown 链接语法，会误报）
    ("empty_container", r"【\s*】|（\s*）|\(\s*\)|〔\s*〕|［\s*］"),
    # "请在此填写"类显式待填指令
    ("fill_here", r"此处(?:填写|填入|补充)|请(?:在此|于此处)?填写|待填(?:写|入)"),
    # 人名/公司名掩码（`XXX` 裸字面量由 placeholder.py 负责，此处只补它没有的形态）
    ("name_mask", r"某某(?:先生|女士|经理|总)?|[XxＸ]{2,}(?:公司|先生|女士|经理)"),
)

#: 需要"至少一个掩码字符"才成立的规则名（防止把合法日期/数字判成残留）。
_REQUIRE_MASK_CHAR: frozenset[str] = frozenset(
    {"cjk_date_mask", "cjk_month_mask"}
)


# ---------------------------------------------------------------------------
# 文本提取（惰性 import 产物层，避免 gates → artifacts 的模块级耦合）
# ---------------------------------------------------------------------------

#: 归一化保留的字符（CJK / 字母 / 数字）。标点空白一律丢弃，
#: 使"格式差异"无法掩盖回声（全角/半角、换行、空格都不影响判定）。
_KEEP_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")

_UNREADABLE = (
    "无法读取产物文本（产物不存在 / 不可解析 / 无文本），"
    "按宪法 6.5 fail-closed 视为未检查（not_checked），不得视为通过"
)


def normalize_text(text: str) -> str:
    """归一化：只保留 CJK/字母/数字。用于回声比对（格式差异不构成豁免）。"""
    return "".join(_KEEP_RE.findall(text or ""))


def _ooxml_text(path: Path) -> list[str]:
    """从 OOXML（docx/xlsx/pptx）里抽纯文本**字段列表**（不依赖各写入器）。

    只读文本节点（`<w:t>`/`<a:t>`/`<t>`），因此"把内容藏进不渲染的属性里"骗不过。

    ## ★★task-39 实测修复：xlsx 的文本此前**一个都读不到**

    `wanted` 里只列了 `xl/sharedStrings.xml`，而 **xlsx 的字符串有两种存储方式**：
    ```
    ① sharedStrings 表：字符串去重后集中存放，单元格用 t="s" + <v>索引</v> 引用
    ② ★inlineStr：字符串直接内联在单元格里 <c t="inlineStr"><is><t>片区</t></is></c>
    ```
    **本仓库的 xlsx 写入器用的是 ②** —— 实测真实产物 `xlsx-01.xlsx`：
    **无 `xl/sharedStrings.xml` 部件**，`xl/worksheets/sheet1.xml` 里全是 `t="inlineStr"`。
    **⇒ 修复前 `extract_text_fields(xlsx)` 恒返回 `[]`。**

    **后果（这正是 R-83 / R-89 家族）**：`instruction_echo` / `template_residue` /
    `provenance` / `arithmetic` 四项拿到空文本 ⇒ 一律 `not_checked`，
    而理由写成「产物**无可读文本字段**」—— **读起来像"这份产物真的没文字"，
    实际是"我们的抽取器没去看"**。
    **★R-89：`not_checked` 只应表示【判不了】，不应表示【没去看】。**
    而 `xl/worksheets/*.xml` 是**可以正面读**的 ⇒ 必须去读。

    ⚠️ 只补**部件名**，不改文本节点判据 ——
    `tag.rsplit('}')[-1] == "t"` 对 `sharedStrings` 的 `<t>` 与 inline 的 `<is><t>`
    **同样成立**，无需分支（少一个分支就少一处将来会漂移的不对称）。
    """
    from lxml import etree  # 惰性：仅真正需要读文件时才引入

    fields: list[str] = []
    wanted = (
        "word/document.xml",
        "xl/sharedStrings.xml",
    )
    with zipfile.ZipFile(path) as archive:
        names = [
            n for n in archive.namelist()
            if n in wanted
            # ★task-39：xlsx 的 inlineStr 在 worksheet 部件里 —— 必须扫。
            #   （只列 sharedStrings 会漏掉所有 inline 字符串，实测恒空。）
            or re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)
            or re.fullmatch(r"ppt/slides/slide\d+\.xml", n)
            or re.fullmatch(r"word/(?:header|footer)\d+\.xml", n)
        ]
        names.sort()
        for name in names:
            try:
                root = etree.fromstring(archive.read(name))
            except Exception:  # noqa: BLE001 —— 单个 part 坏掉不该毁掉整次扫描
                continue
            for node in root.iter():
                if not isinstance(node.tag, str):
                    continue
                if node.tag.rsplit("}", 1)[-1] == "t" and node.text and node.text.strip():
                    fields.append(node.text)
    return fields


def extract_text_fields(artifact: Any, kind: str | None = None) -> list[str] | None:
    """把产物变成**文本字段列表**。返回 `None` 表示无法读取（上层转 `not_checked`）。

    输入形态（按 dispatch 的真实调用点）：
      * `str`/`Path` 指向 `.pptx` → 走 `pptx_writer.read_deck_views()`（产物侧真相）；
      * 指向 `.docx`/`.xlsx` → 走本模块的通用 OOXML 文本抽取；
      * 其它后缀 → 按纯文本读（chart 的 `.svg` 等）。
    """
    path = Path(artifact)
    if not path.exists() or not path.is_file():
        return None

    try:
        if path.suffix.lower() == ".pptx":
            # 惰性 import：gates 不在模块级依赖产物层（同 dispatch 的延迟导入思路）
            from bonsai_office.artifacts.pptx_writer import read_deck_views

            views = read_deck_views(path)
            fields: list[str] = []
            for view in views:
                if view.title.strip():
                    fields.append(view.title)
                fields.extend(f for f in view.paragraphs if f.strip())
            return fields

        if path.suffix.lower() in (".docx", ".xlsx"):
            return _ooxml_text(path)

        return [path.read_text(encoding="utf-8", errors="replace")]
    except Exception:  # noqa: BLE001 —— 不可解析 = 不可判定，交由上层 not_checked
        return None


def _common_runs(text: str, source: str, min_chars: int) -> list[str]:
    """`text` 与 `source` 中所有**长度 ≥ `min_chars` 的极大公共连续子串**（去重保序）。

    算法：先用 `min_chars` 的 n-gram 集合筛出 `source` 里所有**可能命中**的起点
    （O(n) 判等，避免 O(n·m) 的 DP —— 产物与提示词都可上万字符，DP 会让门禁慢到不可用），
    再对每个命中起点向**右**贪心扩展到最长，然后取**极大串**（剔除被更长串包含的）。

    返回的是 `source` 的片段（报告里要能指出"抄的是请求的哪一句"）。
    """
    if (
        not text
        or not source
        or min_chars <= 0
        or len(text) < min_chars
        or len(source) < min_chars
    ):
        return []

    windows = {text[i : i + min_chars] for i in range(len(text) - min_chars + 1)}
    if not windows:
        return []

    runs: list[str] = []
    for i in range(len(source) - min_chars + 1):
        if source[i : i + min_chars] not in windows:
            continue
        end = i + min_chars
        while end < len(source) and source[i : end + 1] in text:
            end += 1
        runs.append(source[i:end])

    # 取极大串：被另一条更长串包含的直接丢弃（同一段回声只报一次）。
    maximal = [
        run for run in runs
        if not any(run != other and run in other for other in runs)
    ]
    return list(dict.fromkeys(maximal))


def find_prompt_scaffolding_echo(fields: Sequence[str]) -> list[str]:
    """产物字段中出现的**提示词脚手架原文**（去重保序）。"""
    hits: list[str] = []
    for field in fields:
        for marker in PROMPT_SCAFFOLDING_MARKERS:
            if marker and marker in field:
                hits.append(marker)
    return list(dict.fromkeys(hits))


def find_instruction_phrases(fields: Sequence[str]) -> list[str]:
    """产物字段中出现的**指令语气短语**命中原文（去重保序）。"""
    hits: list[str] = []
    for field in fields:
        for _name, pattern in INSTRUCTION_PHRASE_PATTERNS:
            match = re.search(pattern, field)
            if match:
                hits.append(match.group(0).strip())
    return list(dict.fromkeys(hits))


#: 五、自指元话语（作者向读者交代「我是怎么写的」）。
#:
#: ★与上面两组的区别：上面抓**照抄提示词**，本组抓**模型自己生成的元话语**：
#: `本报告数据取自材料文件m.txt` / `各项数据均直接来源于材料原文，确保溯源准确`
#: / `本节正文需严格依据材料原文进行撰写` / `材料中未详细展开，但可以推断…`。
#:
#: ## 为什么必须收（实测证据，全量 199）
#:
#: 13 篇产物命中，其中 **3 篇原本是可交付的**（37/41/72）——
#: 用户打开 docx 就能看到「本报告数据取自材料文件"m.txt"」。
#: 旧门禁判 pass，因为它的三条判据都假设「元话语来自提示词」。
#:
#: ## 判据本体在 `textquality/self_reference.py`（不在这里）
#:
#: 生成侧补写层必须用**同一份**判据在写入前剔除，否则会出现
#: 「补写补够了字数 → 新判据判 fail → 补写回滚 → 又变短」的死循环（实测 idx 72）。
#: ⇒ 本模块只再导出，**不另存一份正则**。
SELF_REFERENCE_PATTERNS = _self_reference.SELF_REFERENCE_PATTERNS


def find_self_reference(fields: Sequence[str]) -> list[str]:
    """产物字段中出现的**自指元话语**命中原文（去重保序）。

    与 `find_instruction_phrases` 同样按**整字段 `re.search`** 判 ——
    「材料中未详细展开，可以推断」被句号切成两句就漏判了。

    ⚠️ 编译的是**本模块的** `SELF_REFERENCE_PATTERNS`（值来自中立模块），
    不是直接调中立模块的检测函数 —— 否则
    `test_defect_lock_without_patterns_*` 的 monkeypatch 打在 `echo` 上不会生效，
    「拆掉判据必须变红」这条断言就成了空话（判据仍在中立模块里跑）。
    单一事实源靠"值只存一份"保证，不靠在哪个模块里执行。
    """
    hits: list[str] = []
    for field in fields:
        if not field:
            continue
        for _name, pattern in SELF_REFERENCE_PATTERNS:
            match = re.search(pattern, field)
            if match:
                hits.append(match.group(0).strip())
    return list(dict.fromkeys(hits))


def find_request_echo(
    body_fields: Sequence[str],
    request: str,
    *,
    min_chars: int = REQUEST_ECHO_MIN_CHARS,
) -> list[str]:
    """正文（**不含标题**）与用户请求的**长公共连续串**。

    只比对请求、不比对材料：材料重合是**必须的**（模型就该引用材料数字），
    比对材料会把正常产物 100% 误杀（实测干净产物与材料重合 14 字）。
    """
    if not request:
        return []
    text = normalize_text("\n".join(body_fields))
    source = normalize_text(request)
    return _common_runs(text, source, min_chars)


def find_whole_request_copy(
    fields: Sequence[str],
    request: str,
    *,
    ratio: float = WHOLE_REQUEST_COPY_RATIO,
    min_request_chars: int = WHOLE_REQUEST_COPY_MIN_REQUEST_CHARS,
) -> list[str]:
    """找出「**把整段请求当成字段值**」的字段（去重保序）。

    ## 为什么需要这一条（不能只靠"长公共串"）

    这是 Lead 实证的真实缺陷形态（plan R-6 的确切样本，来自我们自己的模型层）：
    `make_docx` 的 `title` 是 `required`，但金标注里 **351 个 docx 答案含 title 的 = 0**
    —— **零监督**。模型学出了"该填这个参数"的倾向，却因为没教过填什么，
    就**把整段请求逐字回抄**：

        title 长度 = 请求长度 = 192 字，相似度 1.000（逐字）
        validation.ungrounded = []      ← 引擎认为"有据"（确实来自原文）

    **引擎信号在这里是盲区**：`ungrounded` 判的是"该值是否来自原文"，
    不判"该值是否应该作为该字段的值"。所以只能由本门禁补。

    ## 为什么不能用"长公共串"判据（会被标题豁免掉）

    "标题呼应请求主题"是**正常**的（用户就要求封面写某个短语），实测合法重合达 12 字。
    故「长公共串」判据**必须**豁免标题 —— 于是它也**豁免掉了上面那个真实缺陷**。
    两条判据因此必须分开：

    | 判据 | 判什么 | 对标题 |
    |---|---|---|
    | `find_request_echo` | 正文抄了请求的**长片段** | **豁免**（标题本就该呼应主题） |
    | `find_whole_request_copy`（本函数） | 字段**几乎就是整段请求** | **不豁免**（标题回抄整段请求就是缺陷） |

    ## 判据：长度比值，而不是子串包含

    用 **`len(字段) / len(请求) ≥ ratio`** 且字段是请求的子串。
    - 合法短标题：`2024年度合作社分红方案`（13 字）/ 请求 98 字 = 0.13 → **不判**
    - 缺陷：字段 == 整段请求（比值 1.0）→ **判**

    单纯"是否来自请求"会把所有合法标题误杀（用户本来就在请求里写了那个标题）。
    `min_request_chars` 是必要的下限：请求本身很短（例如就一句标题）时，
    字段等于请求是**合理**的，比值判据无从区分，故不适用。
    """
    if not request:
        return []
    source = normalize_text(request)
    if len(source) < min_request_chars:
        return []

    # 判据用「字段与请求的**最长公共连续串**」而非「字段是请求的子串」：
    # 实际缺陷常带装饰（`标题：<整段请求>`、引号包裹、模型自己加的前后缀），
    # 要求"逐字子串"会漏检这些形态（实测：带 `标题：` 前缀的会漏检）。
    # 用公共串后，"字段≈整段请求"的实质被抓到，而装饰不干扰判定。
    floor = int(len(source) * ratio)
    hits: list[str] = []
    for field in fields:
        value = normalize_text(field)
        if not value:
            continue
        runs = _common_runs(value, source, floor) if floor > 0 else []
        if not runs:
            continue
        longest = max(len(run) for run in runs)
        if longest >= floor:
            hits.append(field)
    return list(dict.fromkeys(hits))


# ---------------------------------------------------------------------------
# 四、模板残留
# ---------------------------------------------------------------------------


def find_template_residue(fields: Sequence[str]) -> list[str]:
    """产物字段中的**未填充模板残留**原文（去重保序）。

    `_REQUIRE_MASK_CHAR` 里的规则要求命中文本**至少含一个掩码字符**
    （`X`/`x`/`Ｘ`），否则合法日期 `2026 年 12 月 31 日` 会被误判 ——
    这正是首版在真实产物上 14/45 误报的原因。
    """
    hits: list[str] = []
    for field in fields:
        for name, pattern in _RESIDUE_PATTERNS:
            for match in re.finditer(pattern, field):
                text = match.group(0).strip()
                if name in _REQUIRE_MASK_CHAR and not _MASK_RE.search(text):
                    continue
                hits.append(text)
    return list(dict.fromkeys(hits))


# ---------------------------------------------------------------------------
# 五、两个检查项的主入口
# ---------------------------------------------------------------------------


def _load_fields(artifact: Any) -> tuple[list[str], list[str], dict[str, Any] | None]:
    """读取产物 → `(全部字段, 正文字段, 错误结果)`。

    第三条非 None 时，调用方应直接返回它（`not_checked`）。
    """
    if artifact is None:
        return [], [], make_check_result(CHECK_NAME_ECHO, "not_checked", "未提供产物路径")
    fields = extract_text_fields(artifact)
    if fields is None:
        return [], [], make_check_result(CHECK_NAME_ECHO, "not_checked", _UNREADABLE)
    body = [f for f in fields if f.strip()]
    if not body:
        return [], [], make_check_result(
            CHECK_NAME_ECHO,
            "not_checked",
            "产物无可读文本字段，无法判定是否存在回声（fail-closed，不得视为通过）",
        )
    return fields, body, None


def check_echo(
    artifact: Any = None,
    *,
    request: str | None = None,
    fields: Sequence[str] | None = None,
    **_ignored: Any,
) -> dict[str, Any]:
    """检查项 `instruction_echo` 的主入口（dispatch 会带 `artifact_path`/`request` 调它）。

    三类判据（任一命中即 `fail`，零容忍 —— 回声是"写给模型看的话"泄露给读者）：
      1. **提示词脚手架原文**（含标题）；
      2. **指令语气短语**（含标题）；
      3. **整段请求被当成字段值**（`find_whole_request_copy`，**不豁免标题**
         —— 这正是 Lead 实证的 title 逐字回抄缺陷）；
      4. **正文与用户请求的长公共串**（≥ `REQUEST_ECHO_MIN_CHARS`，**豁免标题**）；
      5. **自指元话语**（`find_self_reference`，**不豁免标题**）。
         1–4 的前提都是「元话语来自提示词或请求」；判据 5 补的是
         **模型自己生成的**那一类（`本报告数据取自材料文件m.txt`）。

    判据 3 与 4 是**互补**的，不能只留一个：
    - 只留 4 → 标题被豁免 → title 逐字回抄漏检（实测 pass，真实漏洞）
    - 只留 3 → 正文抄请求长片段但未达 80% 时漏检

    `fields` 可直接给已抽取的文本（测试/非文件场景）；给了就不读磁盘。
    该路径下**没有标题概念**，故判据 4 退化为"全部字段都参与"——
    调用方若要精确的标题豁免，应传产物路径。
    """
    title_fields: list[str] = []
    if fields is not None:
        body = [f for f in fields if f and f.strip()]
        if not body:
            return make_check_result(
                CHECK_NAME_ECHO,
                "not_checked",
                "传入的文本字段为空，无法判定是否存在回声（fail-closed）",
            )
        all_fields = list(body)
    else:
        all_fields, body, error = _load_fields(artifact)
        if error is not None:
            return make_check_result(
                CHECK_NAME_ECHO, error["status"], error["detail"], error.get("hits")
            )
        title_fields = _title_fields(artifact)

    hits: list[str] = []

    for marker in find_prompt_scaffolding_echo(all_fields):
        hits.append(f"提示词原文泄露：{marker!r}")

    for phrase in find_instruction_phrases(all_fields):
        hits.append(f"指令语气残留：{phrase!r}")

    # 判据 5：自指元话语（**不豁免标题** —— 标题写「数据取自m.txt」同样是泄露）
    for phrase in find_self_reference(all_fields):
        hits.append(f"自指元话语：{phrase!r}")

    if request:
        # 判据 3：整段请求被当成字段值（**不豁免标题** —— 标题回抄整段请求就是缺陷）
        for field in find_whole_request_copy(all_fields, request):
            hits.append(
                f"整段请求被当作字段值（{len(normalize_text(field))} 字，"
                f"≈ 请求全文）：{normalize_text(field)[:40]!r}…"
            )

        # 判据 4：正文抄了请求的长片段（**豁免标题** —— 标题本就该呼应请求主题）
        body_only = [f for f in body if f not in title_fields]
        for run in find_request_echo(body_only, request):
            hits.append(f"与用户请求长回声（{len(run)} 字）：{run!r}")

    if hits:
        return make_check_result(
            CHECK_NAME_ECHO,
            "fail",
            f"命中指令回声 {len(hits)} 处（零容忍，FR-020 / plan R-6）："
            "产物把提示词或请求的指令性文字当成了正文",
            hits,
        )

    # ★★R-54：`pass` 的 detail **必须逐条说明哪些判据真的跑了** ——
    # 不得笼统写"未命中请求长回声"，因为判据 3/4 **需要 `request`**，
    # 而 `request` 缺失时它们**根本没运行**。
    #
    # ⚠️ 这是我在 T054 写 docx 负对照时**自己发现的缺陷**：
    # 此前无论有没有 `request`，detail 都写着
    # 「未命中提示词原文 / 指令语气 / **请求长回声**」——
    # 而 `request` 为假值时 `if request:` 那两个分支**整段跳过**。
    # **⇒ 状态对（产物侧两条判据确实跑了且干净）、理由错**（宣称查过一条没跑的判据）。
    # 这正是本项目反复出现的 R-54 形态：**读者会以为「请求回声查过了、没问题」。**
    #
    # ⚠️ 为什么**不改状态**（不改成 `not_checked`）：
    # 判据 1（提示词脚手架）与判据 2（指令语气）**不依赖 `request`**，
    # 它们确实运行了且是确定性结论。把它们一起降级成"判不了"是**过度收紧**
    # （R-89：`not_checked` 只应表示【判不了】，不应表示【另一条判据没输入】）。
    # ⇒ 正确处置是**如实分层说明**：哪两条跑了、哪两条因缺输入没跑。
    if request:
        criteria_note = (
            "未命中提示词原文 / 指令语气 / 自指元话语 / 请求长回声"
            f"（脚手架标记 {len(PROMPT_SCAFFOLDING_MARKERS)} 条，"
            f"指令短语 {len(INSTRUCTION_PHRASE_PATTERNS)} 条，"
            f"自指元话语 {len(SELF_REFERENCE_PATTERNS)} 条，"
            f"回声阈值 ≥{REQUEST_ECHO_MIN_CHARS} 字）"
        )
    else:
        criteria_note = (
            "未命中提示词原文 / 指令语气 / 自指元话语"
            f"（脚手架标记 {len(PROMPT_SCAFFOLDING_MARKERS)} 条，"
            f"指令短语 {len(INSTRUCTION_PHRASE_PATTERNS)} 条，"
            f"自指元话语 {len(SELF_REFERENCE_PATTERNS)} 条）"
            "。⚠️ **判据 3（整段请求回抄）与判据 4（与请求的长公共串）"
            "本次【未运行】** —— 调用方未提供 `request` ⇒ 没有可比对的请求原文。"
            "本 `pass` **只覆盖产物侧的判据 1、2、5**（判据 5 也不依赖 `request`），"
            "**不得**被读成「与用户请求的回声也查过了」"
        )
    return make_check_result(
        CHECK_NAME_ECHO,
        "pass",
        f"扫描 {len(body)} 个文本字段，{criteria_note}",
    )


def _title_fields(artifact: Any) -> list[str]:
    """取产物的标题字段（仅 pptx 有标题概念）。失败返回空列表。"""
    path = Path(artifact)
    if path.suffix.lower() != ".pptx" or not path.exists():
        return []
    try:
        from bonsai_office.artifacts.pptx_writer import read_deck_views

        return [v.title for v in read_deck_views(path) if v.title.strip()]
    except Exception:  # noqa: BLE001
        return []


def check_residue(
    artifact: Any = None,
    *,
    fields: Sequence[str] | None = None,
    **_ignored: Any,
) -> dict[str, Any]:
    """检查项 `template_residue` 的主入口：未填充模板残留。

    **边界**：方括号占位符（`[您的姓名]`）与字面占位词（`TBD`/`待补充`）由
    `gates/placeholder.py`（检查项 `placeholder_text`）负责，本函数**刻意不重复**；
    这里只判它漏掉的"掩码/空位"形态（见模块 docstring 第三节的对照表）。
    """
    if fields is not None:
        body = [f for f in fields if f and f.strip()]
        if not body:
            return make_check_result(
                CHECK_NAME_RESIDUE,
                "not_checked",
                "传入的文本字段为空，无法判定是否存在模板残留（fail-closed）",
            )
    else:
        if artifact is None:
            return make_check_result(CHECK_NAME_RESIDUE, "not_checked", "未提供产物路径")
        extracted = extract_text_fields(artifact)
        if extracted is None:
            return make_check_result(CHECK_NAME_RESIDUE, "not_checked", _UNREADABLE)
        body = [f for f in extracted if f.strip()]
        if not body:
            return make_check_result(
                CHECK_NAME_RESIDUE,
                "not_checked",
                "产物无可读文本字段，无法判定模板残留（fail-closed，不得视为通过）",
            )

    hits = find_template_residue(body)
    if hits:
        return make_check_result(
            CHECK_NAME_RESIDUE,
            "fail",
            f"命中未填充模板残留 {len(hits)} 处（零容忍，FR-020）："
            "掩码字符/空位未替换为真实内容",
            hits,
        )

    return make_check_result(
        CHECK_NAME_RESIDUE,
        "pass",
        f"扫描 {len(body)} 个文本字段，未命中掩码/空位残留"
        f"（掩码规则 {len(_RESIDUE_PATTERNS)} 条；"
        "方括号占位符与字面占位词由 placeholder_text 检查项负责）",
    )
