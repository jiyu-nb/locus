r"""占位文本门禁（T035 / FR-012 / SC-005）。

**零容忍**：任意页面任意一个文本字段命中占位标记即 `fail`。

## 词表来源

词表**不在本模块定义**，唯一来源是 `bonsai_office.config.PLACEHOLDER_PATTERNS`
（宪法 3.1：阈值与判据只有一处真相）。本模块把它以 `PLACEHOLDER_MARKERS`
再导出，供其它门禁/host 复用 —— 旧项目正是因为 docx/pdf/pptx/excel/GUI
**五处各存一份词表且真实漂移**，才出现「同一个占位符被 excel 门拦下、被
docx/pdf/pptx 门放过」的 BLOCKER（实测记录：
`/data/minicpm-agent拉取/reports/reports/audit_pass_c_correctness_20260916.md` §B2）。

## 匹配判据（两级）

1. **无歧义标记**（`待补充`/`待定`/`...`/`……`/`字段|内容`/`TODO`/`Lorem ipsum` …）
   → 子串命中即拒。这些字符串在正常中文办公正文里没有合法语义。
2. **通用字段名**（`标题`/`正文`，以及 `字段|内容` 拆出的 `字段`/`内容`）
   → **仅当整个字段（去掉首尾装饰性标点空白后）等于该词**才判占位。
   理由：`标题`/`正文` 在正常正文里合法出现（如「本报告的正文部分……」），
   子串匹配会误杀；而旧项目漏检的真实形态恰恰是「字段名原地留白」——
   文本帧/单元格里就孤零零一个 `标题`、`正文`（实测：
   `/data/minicpm-agent拉取/reports/reports/office_focus_round4.md` 记模型把
   形状示例里的 `字段`/`内容` 原样抄进产物）。整字段匹配两者都覆盖。

省略号按**正则**处理而非字面量：`\.{3,}` 覆盖 `...`、`…+` 覆盖 `……`
（顺带覆盖单字符 `…`，旧词表漏过这一形态）。

## 本模块同时承载三个 PPT 门禁的共用小工具

`normalize_slides()` / `make_check_result()` 放在这里，**不新建 `gates/_common.py`**，
原因是本任务的写入范围被严格限定为三个 gate 文件。抽成独立模块是更干净的做法，
但需要先放宽写入范围（见回报中的"待确认项"）。
**判据**：旧项目审计把「质量规则常量三份复制且已漂移」列为最该重构的一项
（`audit_pass_a_redundancy_20260916.md` §1），因此宁可借用模块也不复制一份。
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from bonsai_office.config import BRACKET_PLACEHOLDER_HINTS, PLACEHOLDER_PATTERNS

#: 契约 `quality-report.schema.json#/$defs/CheckResult.name` 的枚举值。
CHECK_NAME = "placeholder_text"

#: 共享词表（唯一来源 config.PLACEHOLDER_PATTERNS）。其它模块请 import 这一份。
PLACEHOLDER_MARKERS: tuple[str, ...] = tuple(PLACEHOLDER_PATTERNS)

#: 省略号标记：字面量之外还要覆盖更短/更长的同形形态，故用正则。
ELLIPSIS_MARKERS: tuple[str, ...] = ("...", "……")
_ELLIPSIS_RE = re.compile(r"\.{3,}|…+")

#: 通用字段名：仅"整字段相等"才判占位。含 `字段|内容` 拆出的两半。
GENERIC_FIELD_LABELS: frozenset[str] = frozenset(
    {"标题", "正文"}
    | {part for marker in PLACEHOLDER_PATTERNS if "|" in marker for part in marker.split("|")}
)

#: 走子串匹配的标记。
#:
#: 排除两类：
#: - 省略号（已由 `_ELLIPSIS_RE` 接管，避免两套判据打架）
#: - `标题`/`正文` 本身（它们是**整字段**判据，见 GENERIC_FIELD_LABELS；
#:   若在此做子串匹配，「本报告的正文部分…」这类正常句子会被误杀）
#: 注意 `字段|内容` **保留**子串匹配（它带 `|`，正常正文里不会出现）。
SUBSTRING_MARKERS: tuple[str, ...] = tuple(
    marker
    for marker in PLACEHOLDER_MARKERS
    if marker not in ELLIPSIS_MARKERS and marker not in GENERIC_FIELD_LABELS
)

#: 判定"整字段是否就是某个通用字段名"时，允许出现的首尾装饰性字符。
#: 例：`标题：`、`正文 -`、`「标题」` 都应判为占位。
_DECORATIONS = " \t\r\n\u3000:：.。、,，;；!！?？-—_~·'\"`()（）[]【】<>《》「」『』"

# ---------------------------------------------------------------------------
# 方括号模板占位符
#
# ⚠️ 实测来源（2026-10-11，`reports/quality/model-comparison.md`）：
# 两个候选模型在邮件类任务上大量输出**未填充模板**（`[合作方名称]` / `[您的姓名]` /
# `[插入链接]`），而原词表**完全漏检** —— BLOCKER 级漏检，产物不可交付。
#
# **为什么不能简单加进子串词表**：方括号是 Markdown 链接（`[文字](url)`）
# 与引用标记（`[1]`）的正常语法，裸搜会大量误报。故须带上下文判定。
# ---------------------------------------------------------------------------

#: 匹配 `[...]` 内的内容（不跨行，长度有界，避免吞掉整段）。
_BRACKET_RE = re.compile(r"\[([^\]\n]{2,40})\]")

#: 纯数字/符号/日期的方括号是引用标记或区间，不是占位符。
_BRACKET_BENIGN_RE = re.compile(r"[\d\s,;.\-–—/]+")


def find_bracket_placeholders(field: str) -> list[str]:
    """返回字段中**方括号模板占位符**的原文（去重，保序）。

    判定规则（必须同时满足）：
      1. 形如 `[内容]`，内容长度 2–40 且不跨行；
      2. **不是** Markdown 链接 —— 方括号紧随 `(`；
      3. **不是**纯数字/符号（`[1]`、`[2026-01]`）；
      4. 内容含中文，**或**含提示词（`您的`/`名称`/`具体`/`填写`/`插入`/`如` 等）。

    规则 4 的「含中文」是有意放宽：中文办公场景下，方括号里出现中文
    几乎必然是待填字段（纯中文方括号在正常行文中没有合法用途）。
    """
    if not field:
        return []

    found: list[str] = []
    for m in _BRACKET_RE.finditer(field):
        inner = m.group(1)
        if field[m.end():m.end() + 1] == "(":          # Markdown 链接
            continue
        if _BRACKET_BENIGN_RE.fullmatch(inner):        # [1] / [2026-01]
            continue
        has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in inner)
        if has_cjk or any(h in inner for h in BRACKET_PLACEHOLDER_HINTS):
            found.append(m.group(0))

    return list(dict.fromkeys(found))

_UNKNOWN_INPUT = (
    "缺少可判定的幻灯片输入（None / 空序列 / 无法识别的结构），"
    "按宪法 6.5 fail-closed 视为未检查（not_checked），不得视为通过"
)


# ---------------------------------------------------------------------------
# 跨门禁共用小工具（见模块 docstring 的说明）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SlideText:
    """一个页面的归一化文本视图。

    - `fields` 是**正文**文本字段（段落 / 文本帧 / 表格单元格），保留字段粒度是
      为了让 hits 能定位到具体字段。
    - `title` 单独存放：占位/重复度门禁要**连标题一起扫**（`标题` 正是典型占位形态，
      且标题重复也是重复页），但内容量门禁算的是"正文量"，标题不计入。

    `all_fields` 因此是占位/重复度用的全集，`non_empty_fields` 是正文非空字段。
    """

    index: int
    kind: str
    fields: tuple[str, ...]
    title: str = ""

    @property
    def non_empty_fields(self) -> tuple[str, ...]:
        """正文非空字段（标题不计入）。"""
        return tuple(f for f in self.fields if f.strip())

    @property
    def all_fields(self) -> tuple[str, ...]:
        """页面上全部文本字段（标题 + 正文非空字段），供占位/重复度门禁扫描。"""
        prefix = (self.title,) if self.title.strip() else ()
        return prefix + self.non_empty_fields

    @property
    def text(self) -> str:
        return "\n".join(self.all_fields)


def split_fields(text: str) -> tuple[str, ...]:
    """把一个文本块按行切成字段（页面内换行 = 段落/文本帧边界）。"""
    return tuple(text.splitlines())


def _normalize_slide(item: Any, index: int) -> SlideText | None:
    """归一化单个页面。**返回 None 表示结构无法识别**（上层据此 fail-closed）。"""
    if isinstance(item, str):
        return SlideText(index=index, kind="body", fields=split_fields(item))

    if isinstance(item, Mapping):
        raw_kind = item.get("kind", item.get("page_kind", "body"))
        kind = raw_kind if isinstance(raw_kind, str) and raw_kind else "body"

        raw_title = item.get("title")
        title = raw_title if isinstance(raw_title, str) else ""

        for key in ("paragraphs", "fields", "texts", "body_paragraphs"):
            value = item.get(key)
            if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
                if not all(isinstance(element, str) for element in value):
                    # 出现嵌套/非字符串元素 = 结构不可识别，不猜。
                    return None
                return SlideText(index=index, kind=kind, fields=tuple(value), title=title)

        for key in ("text", "body", "content"):
            value = item.get(key)
            if isinstance(value, str):
                return SlideText(
                    index=index, kind=kind, fields=split_fields(value), title=title
                )

        # 只有标题、没有正文键：封面/封底就是这种形态 —— 它是**可识别**的页面
        # （空 fields + 有 title），不是"结构不可识别"。
        if title.strip():
            return SlideText(index=index, kind=kind, fields=(), title=title)

        return None

    return None


def normalize_slides(slides: Any) -> list[SlideText] | None:
    """把多种"页面序列"输入归一化为 `list[SlideText]`。

    接受：`Sequence[str]`（每项是一页的全部文本）、
    `Sequence[Mapping]`（键 `kind`/`title`/`text`/`paragraphs`/`texts`/`fields`）、
    以及**单个 `Mapping`**（视为只有一页）。
    返回 `None` 表示**输入缺失或结构不可识别** —— 调用方必须转为 `not_checked`。

    ⚠️ 单个 Mapping 必须显式包成 `[mapping]`：否则 `list(mapping)` 会迭代出**字典的键**
    （`["kind", "title", "text"]`），每个键被当成一页文本 —— 真实内容**根本没被扫描**，
    占位文本门禁会对一个全是 `待补充` 的页面返回 `pass`。这是 fail-open，必须避免。
    """
    if slides is None or isinstance(slides, (str, bytes)):
        return None
    if isinstance(slides, Mapping):
        slides = [slides]
    try:
        items = list(slides)
    except TypeError:
        return None
    if not items:
        return None

    normalized: list[SlideText] = []
    for index, item in enumerate(items):
        slide = _normalize_slide(item, index)
        if slide is None:
            return None
        normalized.append(slide)
    return normalized


def make_check_result(
    name: str,
    status: str,
    detail: str,
    hits: Sequence[str] | None = None,
) -> dict[str, Any]:
    """构造符合契约 `CheckResult` 的普通 dict。

    契约 `additionalProperties: false`，因此**只允许** name/status/detail/hits 四个键；
    返回 dict（而非 dataclass）是为了让 report.py 能直接序列化成 JSON。
    """
    if status not in ("pass", "fail", "not_checked"):
        raise ValueError(f"非法的 CheckResult.status: {status!r}")
    result: dict[str, Any] = {"name": name, "status": status, "detail": detail}
    if hits:
        result["hits"] = list(hits)
    return result


# ---------------------------------------------------------------------------
# 占位文本判定
# ---------------------------------------------------------------------------


def _strip_decorations(field: str) -> str:
    return field.strip().strip(_DECORATIONS).strip()


# ---------------------------------------------------------------------------
# 「单独成格的破折号」占位（R-36）
#
# ⚠️ 实测来源（gate-smith 对抗性审计 + Lead 独立复现，plan.md R-36）：
# 一份**真实表格**的 9 个单元格**全是 `—`**，而材料明写
# 「华南386.4 华东512.7 华北274.9」—— 数据**完全缺失**，
# 但 11 项门禁**全部 pass → 可交付**。原词表四项（`PLACEHOLDER_MARKERS` /
# `SUBSTRING_MARKERS` / `BRACKET_PLACEHOLDER_HINTS` / `PLACEHOLDER_PATTERNS`）
# 含 `—` 的项各为 **0** → 该缺陷对门禁**不可见**。
#
# **为什么本条不能加进占位词表**：
# 词表走**子串**匹配，而破折号在真实材料里是**合法**的 ——
# 评测集材料中 23 处破折号里有 **22 处是 `——`**，它是中文的**标签分隔符**
# （如「3月直营销售额——华东1280.5」「2月加盟销售额——华东610.2」）。
# 若按子串匹配 `—`，正常正文会被**大面积误杀**（Lead 明确要求：
# 「正文里的破折号必须不误伤」）。
#
# 因此本条是**位置判据**，不是词表项：**只有当一个单元格除了破折号类字符
# 再无别的内容时**才判占位（即「单独成格」）。
#   · `销售额——华东1280.5` → 不是纯破折号格 → **安全**
#   · `2024年——增长之年`   → 不是纯破折号格 → **安全**
#   · `华东 | —`            → 破折号**独自占满一格** → **判占位**
# ---------------------------------------------------------------------------

#: 破折号类字符（**有意排除 ASCII `-`**）。
#:
#: 排除 `-` 是遵循「**宁可漏、不误杀**」：`-` 在表格里可能是负号、
#: 区间连接符或手工列表符号，判据无法与"占位"区分。
#: `ー`（片假名长音符 U+30FC）也排除 —— 它是日文正字，不是破折号。
_DASH_CHARS: frozenset[str] = frozenset("‒–—―−－─━﹘﹣")

#: 表格单元格分隔符。与 `artifacts/content.py::grid_fields()`、
#: `pptx_writer.py`、`docx_writer.py` 保持**同一约定**（四处都是 `" | "`）。
_TABLE_CELL_SEP = " | "

#: 判为「表格行」所需的最少单元格数。
#:
#: 取 **2** 而非 1：**单个孤立的 `—` 字段**无法区分「数据被破折号顶掉的表格格」
#: 与「版面装饰性破折号」，按**宁可漏、不误杀**不判。
#: （真实产物语料中此类样本为 0，故该取舍不损失可观测的召回。）
_MIN_TABLE_CELLS = 2


def _is_dash_only_cell(cell: str) -> bool:
    """单元格去掉空白后**只含**破折号类字符（且至少含一个）→ True。"""
    stripped = cell.strip()
    if not stripped:
        return False
    if not any(ch in _DASH_CHARS for ch in stripped):
        return False
    return all(ch in _DASH_CHARS or ch.isspace() for ch in stripped)


def find_dash_placeholder_cells(field: str) -> list[str]:
    """返回字段中**单独成格的破折号**（去重、保序）。空列表 = 干净。

    判定规则（必须同时满足）：
      1. 字段能按 `" | "` 拆成 **≥2 个**单元格（即**看起来是表格行**）；
      2. 至少一个单元格去掉空白后**只含**破折号类字符。

    ⚠️ 只判「**只含**」，**不判「包含」** —— 这是防过度收紧的关键：
    正文 `2024年——增长之年` 与材料 `销售额——华东1280.5` 都**含**破折号，
    但都**不是**纯破折号格，故一律不受影响。
    """
    if not field or _TABLE_CELL_SEP not in field:
        return []
    cells = field.split(_TABLE_CELL_SEP)
    if len(cells) < _MIN_TABLE_CELLS:
        return []
    return list(dict.fromkeys(c.strip() for c in cells if _is_dash_only_cell(c)))


#: 省略号紧邻数字时的判定窗口（前后各取这么多字符）。
_NUMERIC_ELLIPSIS_WINDOW = 12

#: 判定「省略号是数值省略」的特征：前方是数字（含小数点/百分号），
#: 或后方紧跟 `×`/`%`/数字（如 `1234... × 100%`）。
_NUM_BEFORE_RE = re.compile(r"[\d.]\s*$")
_NUM_AFTER_RE = re.compile(r"^\s*(?:[×xX%]|\d)")


def _is_numeric_ellipsis(field: str, match: "re.Match[str]") -> bool:
    """判断该省略号是否为**数学计算中的数值省略**（如 `0.17857... × 100%`）。

    是则**不算**占位符 —— 否则合格的数学推导会被门禁误拒。

    ⚠️ 仅对 ASCII 三点省略号 `...` 生效。中文省略号 `……`/`…` 即使前面有数字
    （`金额约 1234……`）在中文办公语境下也**仍是省略/待补语义**，不得豁免。
    """
    if "…" in match.group(0):
        return False

    before = field[max(0, match.start() - _NUMERIC_ELLIPSIS_WINDOW):match.start()]
    after = field[match.end():match.end() + _NUMERIC_ELLIPSIS_WINDOW]
    if _NUM_BEFORE_RE.search(before):
        return True
    # 前方无数字但后方是 `×`/`%`/数字，且同行内出现过数字 → 也判为数值场景
    if _NUM_AFTER_RE.search(after):
        line_start = field.rfind("\n", 0, match.start()) + 1
        line_end = field.find("\n", match.end())
        line = field[line_start:line_end if line_end >= 0 else len(field)]
        if any(ch.isdigit() for ch in line):
            return True
    return False


#: 「句中的省略号」需要其后再有多少**非空白字符**才算"话还没说完但仍在写"。
#:
#: 取 10：一条完整的后续分句至少这么长；低于它的多是"……"后面跟一个孤零零的
#: 标点或空壳（那仍然该判占位）。
_RHETORICAL_TAIL_MIN = 10


def _is_rhetorical_ellipsis(field: str, match: "re.Match[str]") -> bool:
    """判断省略号是否是**中文行文里的省略号**（列举/引述的压缩），不是占位符。

    ★为什么必须区分（真环境实测，2026-11-04）：idx 44 / 79 的 docx 里
    「有的渡口、旧址展陈陈旧、修缮不到位……对此，于都县人民检察院集中对县域内…」
    是**标准的公文行文**（用省略号压缩列举，后面接着写完），旧判据对 `…+`
    零容忍 ⇒ 这两份产物各被判 `placeholder_text` fail ⇒ 整份拒交。
    这不是"放宽零容忍"：占位的本质是**该有内容的地方没有内容**，
    而句中的省略号后面**就是内容**。

    判据（只用可枚举的位置事实）：
      * 省略号**之后**仍有 ≥ `_RHETORICAL_TAIL_MIN` 个非空白字符 ⇒ 行文省略；
      * 省略号在字段**末尾**（后面没内容）⇒ 仍是占位/截断，**照旧拒**；
      * 整字段只有一个省略号 ⇒ 照旧拒（第一条已覆盖）。
    """
    tail = field[match.end():]
    return sum(1 for ch in tail if not ch.isspace()) >= _RHETORICAL_TAIL_MIN


def find_markers(field: str) -> list[str]:
    """返回单个字段命中的占位标记（去重、保持词表顺序）。空列表 = 干净。"""
    if not field or not field.strip():
        return []

    lowered = field.lower()
    stripped = _strip_decorations(field)
    found: list[str] = []

    # 1) 省略号（正则，覆盖 ... / …… / … ）
    #    ⚠️ 须排除**数学计算中的省略号**：实测（`reports/quality/model-comparison.md`）发现
    #    模型算环比增长率时写 `0.17857... × 100%`，原实现误判为占位符
    #    （Ling 的 data_growth 任务 3 处命中**全是此类误报**）。
    #    这是真实的误报，产品会把合格的数学推导误拒。
    #    ★另有**行文省略**（2026-11-04）：句中省略号后面还接着写内容，属正常公文体，
    #    不得判占位（idx 44/79 实测；判据见 `_is_rhetorical_ellipsis`）。
    ellipsis = _ELLIPSIS_RE.search(field)
    if (
        ellipsis
        and not _is_numeric_ellipsis(field, ellipsis)
        and not _is_rhetorical_ellipsis(field, ellipsis)
    ):
        found.append(ellipsis.group(0))

    # 2) 通用字段名：整字段相等
    if stripped in GENERIC_FIELD_LABELS:
        found.append(stripped)

    # 3) 无歧义标记：子串命中
    for marker in SUBSTRING_MARKERS:
        if marker.lower() in lowered:
            found.append(marker)

    # 4) 方括号模板占位符（实测新增类型，见本模块顶部说明）
    found.extend(find_bracket_placeholders(field))

    # 5) 单独成格的破折号（R-36；**位置判据**，非词表项 —— 理由见该函数上方）
    found.extend(find_dash_placeholder_cells(field))

    return list(dict.fromkeys(found))


def _preview(field: str, limit: int = 40) -> str:
    flat = " ".join(field.split())
    return flat if len(flat) <= limit else flat[:limit] + "…"


def check(slides: Any, *, unit: str = "页") -> dict[str, Any]:
    """扫描整个产物，返回契约 `CheckResult`（name=`placeholder_text`）。

    ★task-39：`unit` 只影响**措辞**（pptx="页" / docx="节"）——
    两者是**同名不同义**的计量单位（pptx 的页=版式单元，docx 的节=按 kind 分出的块），
    故 detail 必须用各自的单位，不得统一写成"页"（R-54：理由与实际判据一致）。

    - 输入缺失/不可识别 → `not_checked`（fail-closed，宪法 6.5）
    - 全部页面都没有可扫描文本 → `not_checked`（空壳 deck 不得被判通过）
    - 命中任何占位标记 → `fail`，hits 逐条给出「第N页 / 标记 / 字段片段」
    - 否则 → `pass`
    """
    normalized = normalize_slides(slides)
    if normalized is None:
        return make_check_result(CHECK_NAME, "not_checked", _UNKNOWN_INPUT)

    scanned = 0
    hits: list[str] = []
    dash_hit_count = 0
    for slide in normalized:
        for field in slide.all_fields:
            scanned += 1
            for marker in find_markers(field):
                # 分类**按标记本身**判定（而非事后字符串匹配）：
                # 只含破折号类字符的标记必然来自 R-36 的位置判据。
                if marker and all(ch in _DASH_CHARS or ch.isspace() for ch in marker):
                    dash_hit_count += 1
                hits.append(
                    f"第{slide.index + 1}{unit} · 标记「{marker}」 · 字段「{_preview(field)}」"
                )

    if scanned == 0:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"全部{unit}均无可扫描文本字段，无法判定占位文本（fail-closed，不得视为通过）",
        )

    if hits:
        # ⚠️ 措辞如实性：命中来自**两类**判据 —— 共享词表（20 项）与
        # R-36 的「单独成格的破折号」（**位置判据**，不是词表项）。
        # 只说"词表共 N 项"会让读者以为破折号也在词表里（gate-smith 的
        # R-25 教训：detail 必须描述**实际发生了什么**）。
        if dash_hit_count:
            detail = (
                f"命中占位文本 {len(hits)} 处（零容忍，FR-012；"
                f"其中「单独成格的破折号」{dash_hit_count} 处"
                f"〔位置判据，非词表项〕，词表命中 {len(hits) - dash_hit_count} 处，"
                f"词表共 {len(PLACEHOLDER_MARKERS)} 项）"
            )
        else:
            detail = (
                f"命中占位文本 {len(hits)} 处（零容忍，FR-012；"
                f"词表共 {len(PLACEHOLDER_MARKERS)} 项）"
            )
        return make_check_result(CHECK_NAME, "fail", detail, hits)

    return make_check_result(
        CHECK_NAME,
        "pass",
        f"扫描 {len(normalized)} {unit} / {scanned} 个文本字段，未命中占位标记（词表 {len(PLACEHOLDER_MARKERS)} 项）",
    )
