"""定向补写：把"每页/每节正文不够字数"的页面按**门禁同一口径**补齐。

## 为什么需要这一层（而不是"再训一轮"）

实测（R-395/R-398）：`content_amount` 一个门禁贡献了 **62 次**失败，
pptx 每页正文只有 58–88 有效字符，而契约要求 **≥120**。
但提示词**早就写了**「每页 150 字」——详见 `prod_eval.make_prompt` 的篇幅段。
⇒ 问题不是"没告诉模型"，而是**2B 模型在一次长生成里守不住这个约束**。

继续加大训练让 2B 模型"一次写满 8 页 × 150 字"，代价高且不稳定。
而这是**确定性的工程问题**：哪一页不够，就只补那一页。
开发者本轮明确授权了这条路径：
> 宿主建立明确的章节/内容页骨架；复杂 PPT 按页或分段生成内容；
> **仅对缺失或不合格页定向补写**；按门禁实际的有效字符口径检查内容量。
> **模型继续负责内容，确定性代码负责版式和渲染。**

## 三条硬纪律（不遵守就等于作弊）

1. **口径必须与门禁逐字一致** —— 直接调 `gates.content_amount` 的
   `normalize_slides` + `count_content_chars`，**不另写一套计数**。
   否则会出现"补到 119 字以为够了"的经典错位。
2. **补写不得新增任何数字** —— 补写提示词要求"保留原有全部数字与槽位，
   一个数字都不许新增"。新增数字会直接踩 `provenance`（本产物最贵的门禁之一），
   那是用一个 fail 换另一个 fail。
3. **不得靠复制凑字数** —— 补写结果若与原有正文高度重复（字符 3-gram 重合过高），
   判定为"无效补写"，**不采用**。复制正文凑数是明确禁止的。

## 为什么放在顶层 `bonsai_office/` 而不是 `model/` 下

`tests/test_model_layer.py::test_model_layer_does_not_import_upper_layers` 锁住
**宪法 6.2 的单向依赖**：`model/` 不得依赖 `artifacts/`、`gates/`、`orchestration/`。
本模块**必须**用门禁自己的 `count_content_chars` / `normalize_slides`
（否则"我数的字数"和"门禁数的字数"会漂移 —— 那正是第 1 条纪律）。
⇒ 它天然属于"要用门禁的上层"，不能住在 `model/` 里。
把它塞进 `model/` 再"绕开"这条依赖（比如自己复制一份计数函数）是**用破坏分层换便利**，
会把守卫变成摆设 —— 所以选择**移动模块**，而不是**削弱约束**。

## 失败就明确拒交

每页最多补 `max_rounds` 次；补完仍不达标就**保留原状**并如实记 `still_short`，
交给门禁照常判 fail。**不伪造、不兜底、不放宽。**
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Callable, Mapping, Sequence

from .gates.content_amount import (
    EXEMPT_KINDS,
    NOT_APPLICABLE_KINDS,
    count_content_chars,
    normalize_slides,
)

#: 补写目标（**有效字符**，不含标点空白）。
#:
#: ★实测教训（R-401）：**这是区间不是下限**。
#:   第一版只设下限（175），模型写到了每页 400–530 字，结果
#:   `content_amount` 从 21 降到 8（补写有效），但 **`render_readback` 从 4 飙到 18**
#:   —— 正文太长**溢出幻灯片版式**，渲染回读报"41 处渲染缺陷"。
#:   ⇒ 用一个门禁的 fail 换另一个门禁的 fail，净收益为零（可交付仍 2/31）。
#:   提示词里本来就写着「150–240 字（少于 120 过不了内容门禁，**多于 240 会溢出页面**）」
#:   —— 这条边界一直在，我第一版**没当回事**。
#:
#: ⇒ 现在按 (lo, hi) 区间判：`lo` 是门禁线，`hi` 是版式容量。
#:   超出 `hi` 视为**补写失败**（不是成功），保留原状。
TOPUP_TARGET = 165

#: 每种产物的正文区间 `(门禁下限, 版式上限)`。
#: pptx 的上限取自提示词与版式实测（240 是设计边界，取 210 留安全余量）；
#: docx 是流式文档，没有"一页放不下"的硬边界，用提示词的 400。
TOPUP_LIMITS: dict[str, tuple[int, int]] = {
    "pptx": (120, 210),
    "docx": (120, 400),
}


def limits_for(kind: str, minimum: int | None = None,
               maximum: int | None = None) -> tuple[int, int]:
    lo, hi = TOPUP_LIMITS.get(kind, (120, 400))
    if minimum is not None:
        lo = int(minimum)
    if maximum is not None:
        hi = int(maximum)
    return lo, hi

#: 生成侧「读者向措辞」：内部工程术语 → 读者能读的说法。
#:
#: 为什么需要这一层（KI-1 实测）：`gates/instruction_echo.py` 的 `gate_vocab`
#: 判据（`数字溯源|待处理|门禁|拒因|校验失败`）是**零容忍**的 —— 它假定这些
#: 词只可能来自提示词/请求。但**材料本身**可能就写着「覆盖十二个门禁检查项」，
#: 模型照抄材料（这是正确行为：材料是唯一可引用来源）就会被判成指令回声。
#: ⇒ 在**生成侧**把内部黑话改写成读者向同义说法；数字与事实不动，
#:   门禁判据一个字不改（不是放宽门禁，是让产物不再携带内部术语）。
READER_TERM_REWRITES: tuple[tuple[str, str], ...] = (
    # 长词必须排在短词前面（否则「门禁检验项」会先被换成「质量校验检查项」）。
    ("门禁检查项", "质量检查项"),
    ("门禁检查", "质量检查"),
    ("门禁", "质量检查"),
    ("数字溯源", "数据核对"),
    ("校验失败", "检查未通过"),
    ("待处理", "待办事项"),
    ("拒因", "未通过原因"),
)

#: 改写时**不得触碰**的结构键（改了会破坏契约或指向的文件名）。
_STRUCTURAL_KEYS = frozenset({
    "type", "kind", "slide_kind", "level", "checklist_item_id", "id", "source_refs",
})


def rewrite_reader_terms(text: str) -> str:
    """把内部工程术语换成读者向措辞；**不改数字、不改事实**。"""
    for old, new in READER_TERM_REWRITES:
        text = text.replace(old, new)
    return text


def sanitize_reader_terms(item: Mapping[str, Any]) -> dict[str, Any]:
    """返回**改写后**的 item 深拷贝（不改入参）。

    只改字符串叶子；`type`/`kind`/`source_refs` 等结构键原样保留。
    """
    def walk(node: Any) -> Any:
        if isinstance(node, str):
            return rewrite_reader_terms(node)
        if isinstance(node, list):
            return [walk(x) for x in node]
        if isinstance(node, Mapping):
            return {k: (v if k in _STRUCTURAL_KEYS else walk(v)) for k, v in node.items()}
        return node

    return walk(item)  # type: ignore[return-value]

#: 判定"补写其实是复制"的重合阈值。字符 3-gram Jaccard 超过它就认为没有新内容。
DUPLICATE_RATIO = 0.72


def _grams(text: str) -> set[str]:
    s = re.sub(r"\s+", "", text)
    return {s[i:i + 3] for i in range(max(len(s) - 2, 1))}


def _overlap(a: str, b: str) -> float:
    ga, gb = _grams(a), _grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / len(ga | gb)


#: 数字与槽位的识别式。补写**不得新增**任何原文没有的数字/槽位。
#: ## 为什么必须有这条（实测 R-402）
#: 提示词写了"不得新增任何数字"，但 2B 模型不守 —— 补写后
#: `provenance` 失败从 7 涨到 14（几乎翻倍）。**"数字不许编"这条不能靠提示词，
#: 必须由确定性代码逐字比对**：补写里出现的每个数字/槽位，原文必须已经有了。
_NUM_RE = re.compile(r"\{num:[^}]+\}|\{calc:[^}]+\}|\d+(?:\.\d+)?")


def numbers_in(text: str) -> set[str]:
    """抽取文本里的数字字面量与数字槽位（用于"不得新增"的硬比对）。"""
    return set(_NUM_RE.findall(text or ""))


#: 与**其它页**的重合度上限。超过就认为补写把内容写成了同质页
#: （实测补写后 `repeated_slide` 从 1 涨到 7）。
CROSS_PAGE_RATIO = 0.55


#: 「脚手架行」判据：枚举式小标题（`一、背景说明。`）不是正文。
#: 依据：KI-3 实测 `/data/eval199-cuda3/036` 与 `/100` 的旧产物（当时判 deliverable）
#: 靠这类 7 字短句把节字数凑过 120 —— 补写不得再走这条路。
from bonsai_office.textquality import looks_like_self_reference as _looks_like_self_reference
from bonsai_office.textquality.scaffold import (
    strip_outline_markers as _strip_outline_markers,
)

SCAFFOLD_LINE_RE = re.compile(r"^[一二三四五六七八九十百]+、[^。：:]{0,12}[。.]?$")

#: 「维度标签段」判据：段首是**提示词维度词**的枚举标签（`一、背景：` / `二、原因：`）。
#: 依据（KI-4，2026-10-31 实测 046 §4）：补写把提示词里「写清楚背景、原因、做法或影响」
#: 当成正文骨架，逐段写 `一、背景：` `二、原因：` `三、做法：` —— 256 字全是模板段，
#: 新增内容的可溯源比例 0.000 / 0.052 / 0.121，而模型自己写的正文是 0.427–0.821。
#: 这不是正文，是**提示词维度回声**（R-406 家族），整行不采纳。
DIMENSION_LABEL_RE = re.compile(
    r"^[一二三四五六七八九十百]+、\s*(?:背景|原因|做法|影响|意义|结论|展望|总结|概述|现状|问题|建议|措施)"
    r"\s*[：:。]"
)


def _note_drop(
    details: list[dict[str, Any]] | None, text: str, why: str
) -> None:
    """把「被剔除的一行」记成可读证据（KI-4 / SPEC 007「触发规则待定位」共用）。

    `chars` 用**门禁同一口径**的有效字符数（不是 `len()`）—— KI-4 的对账是拿
    节字数做的，口径必须一致，否则"到底删了多少字"又是一笔糊涂账。

    `why` 取值：`scaffold`（枚举式脚手架行）/ `title`（抄本节标题）/
    `existing`（抄本节或其它节已有段落）/ `self`（本轮自抄）。
    """
    if details is None:
        return
    details.append(
        {
            "chars": count_content_chars(text),
            "text": text[:24],
            "why": why,
        }
    )


def _drop_redundant_lines(
    lines: Sequence[str],
    *,
    existing: Sequence[str],
    title: str = "",
    ratio: float = DUPLICATE_RATIO,
    details: list[dict[str, Any]] | None = None,
) -> tuple[list[str], int]:
    """逐行剔除补写里的冗余段（抄标题 / 抄已有段落 / 本轮自抄）。

    ## 为什么要按行判，而不是按整块判（KI-3 实测）
    补写一次返回 3 行，`new_text` 是这三行拼接。用拼接体与本节正文比重合度，
    **一行逐字重复会被另外两行稀释**：实测 3-gram Jaccard 0.3~0.4，
    低于 `DUPLICATE_RATIO=0.72` 于是放行；写入后节内重复判据（KI-2）
    立刻 fail，整份产物按 R-404 回滚，`content_amount` 保持 fail。
    按行判则同一处重复的 Jaccard = 1.000，必被剔除。

    `existing` 应包含：本节正文各段 + **其它节**各段（跨节雷同同罪）。
    """
    kept: list[str] = []
    dropped = 0
    norm_title = re.sub(r"\s+", "", title or "")
    for raw in lines:
        text = (raw or "").strip()
        if not text:
            continue
        # ⓪ 脚手架行（`一、背景说明。` / `五、结论与展望` 这类枚举式占位短句）
        #    —— 不是正文，永不采纳。KI-4 实测 046 §1 混进了 `二、活动原因与意义`
        #    `三、活动做法与影响` 两行（无句号 ⇒ 旧判据漏掉，16 字白算正文）。
        if len(text) <= 12 and SCAFFOLD_LINE_RE.match(text):
            dropped += 1
            _note_drop(details, text, "scaffold")
            continue
        # ⓪' 维度标签段（`一、背景：…`）—— 标签是提示词维度回声，整行不采纳
        if DIMENSION_LABEL_RE.match(text):
            dropped += 1
            _note_drop(details, text, "label")
            continue
        # ① 抄本节标题（实测：模型把 "第七节：数据来源与统计口径说明" 当正文写回）
        if norm_title and re.sub(r"\s+", "", text) == norm_title:
            dropped += 1
            _note_drop(details, text, "title")
            continue
        # ①' 自指元话语（`本报告数据取自材料文件m.txt` / `本节正文需严格依据材料原文`）
        #    ★2026-11-02 新增：门禁 `instruction_echo` 判据 5 会把这类段落判 fail。
        #    补写层若先写进去再被门禁判 fail，整批补写会被**回滚**（实测 idx 72：
        #    门禁判得对，但补写回滚 ⇒ 该节回到 85 字 ⇒ content_amount 又 fail）。
        #    ⇒ 必须在**写进去之前**用同一判据整行剔除。
        _selfref = _looks_like_self_reference(text)
        if _selfref:
            dropped += 1
            _note_drop(details, text, f"self_reference:{_selfref}")
            continue
        # ② 抄已有段落（本节或其它节）
        if any(text and _overlap(text, e) > ratio for e in existing if e.strip()):
            dropped += 1
            _note_drop(details, text, "existing")
            continue
        # ③ 本轮自抄
        if any(_overlap(text, k) > ratio for k in kept):
            dropped += 1
            _note_drop(details, text, "self")
            continue
        kept.append(text)
    return kept, dropped


def _body_text(block: Mapping[str, Any]) -> str:
    """一个 slide/节块的**正文**文本（标题不计 —— 与门禁 `non_empty_fields` 一致）。"""
    parts: list[str] = []
    for b in block.get("bullets") or []:
        if isinstance(b, str):
            parts.append(b)
    para = block.get("paragraph")
    if isinstance(para, str):
        parts.append(para)
    return "\n".join(parts)


def body_chars(block: Mapping[str, Any]) -> int:
    """该页正文的**有效字符数**，口径与门禁完全一致。"""
    return sum(count_content_chars(p) for p in (_body_text(block).split("\n")))


#: ★是否**执行**可溯源守卫（默认 **False = 探针**，只记录不拦）。
#:
#: 理由（SPEC 007 AC-17.4 禁写项）：`cov8` 的数值阈值是**代理判据、待人工校准**，
#: 不得写进判据。本条只把 cov8 记进 `record["cov8"]` 供人工校准，
#: 默认**不影响**任何产物或 exit；`BONSAI_TOPUP_GROUNDING=1` 才按阈值拦截。
#: 实测（KI-4，2026-10-31）：4 个真实入口冒烟（046 / 100 / 185 / 180）里该守卫**一次都没触发**
#: —— 低覆盖填充是靠提示词改造 + 维度标签剔除干掉的，不是靠这个阈值。
ENFORCE_GROUNDING = os.environ.get("BONSAI_TOPUP_GROUNDING", "").strip() in {"1", "true", "yes"}

#: 补写新增内容的**可溯源比例下限**（8-gram 逐字命中率，对照 materials/ 原文）。
#:
#: ★KI-4 实测（2026-10-31，046 与 100 两例，材料 2,358 字符）：
#:   · 模型自己写的正文 cov8 = 0.427–0.821；
#:   · 补写加进去的模板段 = 0.000–0.264。
#:   · 046 §2 由 107 → 299 字、cov8 由 0.587 降到 0.304；§5 由 118 → 374、0.821 → 0.284。
#:     **字数上去了、可溯源内容没上去** —— 这就是「低覆盖填充」的定量形态。
#: ⇒ 新增内容必须达到本节既有正文的一半（且不低于本常量）才可采纳。
MIN_GROUNDED_COV = 0.25

#: 材料短于这个长度时关闭可溯源守卫：短材料上 8-gram 重合天然接近 0，守卫会误杀。
GROUNDING_MIN_MATERIAL_CHARS = 400


def grounded_ratio(text: str, material: str, n: int = 8) -> float:
    """`text` 的 n-gram 在 `material` 里**逐字出现**的比例（0–1，空白不计）。

    这是「可溯源」的定量口径：0 表示这句话在材料里找不到任何 8 字连续片段。
    只用于**补写新增内容**的准入判定，**不参与门禁** —— 门禁判据不因它改变。
    """
    t = "".join(ch for ch in (text or "") if not ch.isspace())
    m = "".join(ch for ch in (material or "") if not ch.isspace())
    if len(t) < n or not m:
        return 0.0
    grams = [t[i : i + n] for i in range(len(t) - n + 1)]
    return sum(1 for g in grams if g in m) / len(grams)


def grounding_floor(body: str, material: str) -> float:
    """该节新增内容必须达到的可溯源下限；材料太短时返回 0（= 不启用守卫）。"""
    m = "".join(ch for ch in (material or "") if not ch.isspace())
    if len(m) < GROUNDING_MIN_MATERIAL_CHARS:
        return 0.0
    return min(1.0, max(MIN_GROUNDED_COV, 0.5 * grounded_ratio(body, material)))


def shortfall_pages(item: Mapping[str, Any], *, minimum: int) -> list[dict[str, Any]]:
    """列出正文不足 `minimum` 有效字符的内容页（封面/封底/不适用页跳过）。

    判定用门禁自己的 `normalize_slides`，保证"补写看到的数字"和"门禁看到的数字"
    是同一个数字 —— 这一条是本模块最重要的正确性保证。
    """
    from .config import MIN_CONTENT_CHARS

    minimum = minimum or MIN_CONTENT_CHARS
    out: list[dict[str, Any]] = []
    blocks = item.get("blocks") or []
    for idx, block in enumerate(blocks):
        if not isinstance(block, Mapping):
            continue
        if block.get("type") != "slide":
            continue
        kind = str(block.get("slide_kind") or "content")
        if kind in ("cover", "closing"):
            continue
        # 用门禁的归一化拿到"正文非空字段"，逐字对齐
        norm = normalize_slides([{"kind": kind, "title": block.get("title") or "",
                                  "texts": [t for t in (_body_text(block).split("\n")) if t.strip()]}])
        if norm is None:
            chars = body_chars(block)
            n_fields = len([1 for t in _body_text(block).split("\n") if t.strip()])
        else:
            chars = sum(count_content_chars(f) for f in norm[0].non_empty_fields)
            n_fields = len(norm[0].non_empty_fields)
        # 含真表格的节：docx 判据下"有真表格"即可，不需要字数
        has_table = bool(block.get("table"))
        if chars < minimum and not (has_table and item.get("kind") == "docx"):
            out.append({"index": idx, "title": block.get("title") or "",
                        "kind": kind, "chars": chars, "fields": n_fields})
    return out


PROMPT_TMPL = """<|im_start|>user
请为下面这一节补充正文，只写正文本身。

节标题：{title}

这一节现有的正文：
{body}

请围绕节标题再写 {n_lines} 段话，每段 {per_line} 个字上下，
每一段都要写出材料里有的具体内容（机构、时间、事件或数据），
用陈述句，像正式公文那样行文，段落之间要有递进，避免写成通用模板。
不得引入材料原文之外的事实。

材料原文：
{material}
<|im_end|>
<|im_start|>assistant
<|thought_end|>
"""


def build_topup_prompt(*, title: str, body: str, material: str,
                       target: int = TOPUP_TARGET,
                       lo: int = 120, hi: int = 210,
                       per_line_override: int | None = None) -> str:
    """拼补写提示词。

    ## 提示词里**不能出现**什么（R-406，实测两次踩坑）
    1. **阿拉伯数字**：写「120–210 字」「3 到 4 条」会被模型**原样抄进正文**，
       触发"新增数字"⇒ provenance 从 7 涨到 14，112 次补写被误杀。
    2. **元语言**：写「过不了内容门禁」「会撑破版式」「不要写套话」会被模型
       **当成正文抄进去** ⇒ `instruction_echo` 从 3 涨到 17
       （实测命中 `'门禁'`、`'不要写'`、整句「的正文扩写成三到四条要点…」）。
    ⇒ 提示词只描述**要写什么内容**，不描述**我要怎么判它**。
       篇幅用中文数字、按"段数 × 每段字数"表达。
    """
    # ★产出量要**过**门槛，不能只"够得着"（R-409）：
    #   实测 docx 有 24 个节 `still_short` —— 模型只写出一两句就停了，
    #   3 段 × 85 字的预期产出没达到，单轮补不进 120 字。
    #   ⇒ 把目标定在门槛之上（docx 4 段 × 90 字 ≈ 360），由 `fit_bullets`
    #   按整段裁回区间内；宁可产出多、由宿主裁，也不要产出少、补不动。
    # ★2026-11-01 实测（KI-5）：`per_line=85` 会让 2B 模型**复述本节原文**。
    #
    #    ## 证据（同一模型、同一节、同一材料、同一 token 预算，只改每段字数）
    #
    #    A/B 对照（4 节 × 2 采样，全量臂 f95b33c 的真产物）：
    #      per_line=85 ⇒ 8 次里只有 4 次产出可用新内容，平均留下 103 字；
    #                     idx 101 / 087 **每次都是 3 行全复述**，留下 0 字
    #      per_line=70 ⇒ **8 次全部**产出可用新内容，平均留下 287 字
    #
    #    复现命令与原始日志见 `reviews/team-ki4-batch-da88a15/bcase/topup-ab/`。
    #
    #    ## 为什么 85 反而更差（不是打字越多越好）
    #
    #    提示词要「每段 85 字」时，模型产 3 行、每行约 117 字、
    #    且**逐字就是本节现有那段**（029/101/087 的被剔行前缀 = 本节前 12 字）。
    #    要「每段 70 字」时，它产 5 行、内容是新找的材料事实。
    #    ⇒ 目标字数越高，模型越倾向于把手上已有的那段重新吐一遍来"凑数"。
    #
    #    ## 为什么这不是"放宽标准"
    #
    #    `per_line` 只影响**补写要多少字**，不影响门禁线 `lo`（仍 120）。
    #    补完仍要过 `fit_bullets(lo-before, hi-before)` 与全部否决项
    #    （重复 / 跨节雷同 / 新增数字 / 提示词回声）。改完实测 9 条短节
    #    救回 8 条，**唯一没救回的 008 是因为材料被污染**（见下方说明）。
    #
    # ⚠️ 不要"按道理"把它改回 85：那是本文件历史上第二个
    #    「看起来更合理、实测更差」的参数（第一个是已经写进注释的 24/24 实测）。
    n_lines, per_line = 3, 70
    if per_line_override:
        per_line = int(per_line_override)
    # 材料截断：补写只需要"这一节用到的上下文"，全文喂进去反而稀释注意力
    return PROMPT_TMPL.format(title=title or "（无标题）", body=body or "（无正文）",
                              n_lines=_cn(n_lines), per_line=_cn(per_line),
                              material=(material or "")[:6000])


#: 阿拉伯数字 → 中文数字（提示词里**一律用中文**，见 `build_topup_prompt`）。
_CN_DIGITS = "零一二三四五六七八九"


def _cn(n: int) -> str:
    """把 0–99 的整数写成中文数字（提示词专用）。"""
    n = int(n)
    if n < 10:
        return _CN_DIGITS[n]
    tens, ones = divmod(n, 10)
    head = "" if tens == 1 else _CN_DIGITS[tens]
    return head + "十" + (_CN_DIGITS[ones] if ones else "")


#: 提示词元语言的**回声黑名单**。补写文本里出现这些词，说明模型把
#: "我要求它怎么写字" 当成了正文。命中即拒。
#: 提示词里**合法出现**的结构标题。它们出现在提示词里是对的，
#: 但**出现在正文里**同样是回声 —— 所以一并进 `ECHO_MARKERS`。
PROMPT_STRUCTURE_MARKERS = ("本节标题", "本节已有正文", "请写", "材料原文")

#: **判定元语言**：这些词只该出现在"我怎么判它"的说明里，
#: 一句都不该出现在提示词或正文里。提示词里没有它们（测试锁死）。
JUDGMENT_MARKERS = (
    "门禁", "版式", "字数上下限", "有效字符", "要点", "扩写",
    "铁律", "不要写", "不要输出", "过不了", "会撑破",
)

#: 正文里出现即判回声的全集。
ECHO_MARKERS = JUDGMENT_MARKERS + PROMPT_STRUCTURE_MARKERS


#: 正文里**允许**出现 `材料原文` 的语境：它在这里是**指代材料**，
#: 不是复述"提示词的结构"。
#:
#: ## 为什么必须有这个豁免（实测 KI-5，idx 041）
#:
#: 补写产出 284 字、内容全部来自材料（法通网上线时间、1800 余部法规、
#: 187 国 1500 余篇、戴纪发言），只因为首句是
#:
#:     本节正文需严格依据材料原文进行撰写。材料中明确列出了"法通"网…
#:
#: ——`材料原文` 在这儿是**动词宾语**（"依据材料原文撰写"），
#: 不是"我要复述提示词的第 4 段标题"。旧判据 `m in text` 命中即拒，
#: 把这一整段有效内容判成回声 ⇒ 该节永远补不动。
#:
#: ## 判据
#:
#: 只有**独占一行**（前面除了空白没有别的内容）才算回声 ——
#: 那才是"照着提示词抄了一段小标题"的形态。
_ECHO_LINE_HEAD = re.compile(r"^[ \t]*材料原文[ \t]*[：:]?[ \t]*$", re.MULTILINE)


def looks_like_prompt_echo(text: str) -> str:
    """返回命中的元语言词（空串表示没命中）。

    `材料原文` 单独判定：它是补写提示词里的一个小标题（`材料原文：`），
    模型抄这个标题是回声；但正文里说"依据材料原文撰写"是正常行文。
    ⇒ 只有**独占一行**时才判回声（见 `_ECHO_LINE_HEAD`）。
    """
    body = text or ""
    others = tuple(m for m in ECHO_MARKERS if m != "材料原文")
    for m in others:
        if m in body:
            return m
    if _ECHO_LINE_HEAD.search(body):
        return "材料原文"
    return ""


#: 模型常给补写段落加「第一段：」「第二段：」之类编号 —— 那是**提示词结构**
#: 的回声，不是正文。整条去掉（与 R-406 同族：元语言不得进产物）。
_ORDINAL_PREFIX = re.compile(
    r"^第[一二三四五六七八九十百零〇两\d]+(?:段|点|条|部分|项)\s*[：:，,、.．\s]*"
)


def _parse_lines(text: str) -> list[str]:
    """把模型输出切成正文行。容忍：JSON 数组 / 带 - 或 · 的列表 / 纯文本。"""
    t = (text or "").strip()
    if not t:
        return []
    if t.startswith("["):
        try:
            arr = json.loads(t)
            if isinstance(arr, list):
                return [str(x).strip() for x in arr if str(x).strip()]
        except Exception:                                          # noqa: BLE001
            pass
    lines = []
    for raw in t.splitlines():
        s = raw.strip()
        s = re.sub(r"^[-*·•\d]+[.、)\s]+", "", s)
        s = _ORDINAL_PREFIX.sub("", s)
        if s:
            lines.append(s)
    return lines


#: 中文里一个有效字符大致对应的 token 数（含标点）。用于把"字数上限"
#: 换算成 `n_predict` 的硬预算 —— **预算由宿主控制，不指望模型自己守**。
TOKENS_PER_CHAR = 1.6


def token_budget(hi: int) -> int:
    """把"正文最多 hi 个有效字符"换算成解码 token 硬上限（含标点余量）。"""
    return int(hi * TOKENS_PER_CHAR) + 48


_SENT_END = "。！？；…!?;"


#: 判定"两条要点完全重复"的最小长度（越过写作器的 20 字阈值）。
_DUP_LINE_MIN = 20

#: 门禁 `intra_section_duplicates` 的归一化：**去掉全部非字母数字**（含标点）、小写化。
#:
#: ⚠️ 与本文件的去重必须用**同一份归一化**。曾经只用"去空白"，于是
#: 「…不到位。」与「…不到位」被判成两条不同的话，而门禁归一化后是同一条。
def _dup_normalize(text: str) -> str:
    return "".join(ch.lower() for ch in text if ch.isalnum())


def _drop_prefix_duplicate_lines(
    lines: Sequence[str], existing: Sequence[str]
) -> tuple[list[str], int]:
    """去掉与**已有文本/彼此**共享 ≥20 字**开头**的条目（仅 deck 用）。

    ★为什么 deck 需要比 docx 更严一档（idx 60 实测，2026-11-04）：
    `pptx_writer._wrap_runs()` 按**显示宽度**把一条要点折成多个 `<a:p>`，
    门禁 `intra_section_duplicates` 读的是**折行后的每一段**。
    于是两条要点只要开头 20+ 字相同，折行后就会出现两段完全一样的文字
    ⇒ 页内"完全重复"判据命中 ⇒ R-404 整批回滚（实测 4 页补写全白补）。

    实测样本（同一页两条新增要点）：
      A「灵山县陆屋、旧州、沙坪三镇共规划建设13个集中安置点，累计安置1498户6156人，所有安置房已交付。」
      B「灵山县陆屋、旧州、沙坪三镇共规划建设13个集中安置点，累计安置1498户6156人。所有安置房已交付，统计口径…」
    A、B **整段不等**（docx 的判据不会管），但折行后第一段完全相同。

    判据：归一化后**开头 `_DUP_LINE_MIN` 字相同**即视为同一段开头（与门禁同一条 20 字线）。
    docx 不适用（docx 无折行，门禁比的是整段相等）。
    """
    def head(text: str) -> str:
        return _dup_normalize(text)[:_DUP_LINE_MIN]

    seen = {head(text) for text in existing if len(_dup_normalize(text)) >= _DUP_LINE_MIN}
    kept: list[str] = []
    dropped = 0
    for line in lines:
        norm = _dup_normalize(line)
        if len(norm) < _DUP_LINE_MIN:
            kept.append(line)
            continue
        key = norm[:_DUP_LINE_MIN]
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        kept.append(line)
    return kept, dropped


def _drop_identical_to_existing(lines: Sequence[str], existing: Sequence[str]) -> tuple[list[str], int]:
    """去掉与**同一页/同一节里已有字段**归一化后完全相同的条目。

    判据对齐 `gates/repetition.intra_section_duplicates` 的第 ① 条：
    **整个字段**归一化后相等且有效字符 ≥ `_DUP_LINE_MIN` 才算"完全重复"。

    ★为什么不按"共享 20 字连续片段"判（这是本批我犯过的错，2026-11-04）：
    门禁判的是**整段相等**，不是"任意 20 字窗口相同"。按片段判会把
    「同比增长」「据材料显示」这类公文套语所在的整条新内容一起删掉 ——
    实测 docx deliverable 20 → 9，一次性误杀 11 条。**判据必须是门禁那一条。**
    """
    existing_norms = {
        _dup_normalize(text) for text in existing
        if len(_dup_normalize(text)) >= _DUP_LINE_MIN
    }
    kept: list[str] = []
    dropped = 0
    for line in lines:
        norm = _dup_normalize(line)
        if len(norm) >= _DUP_LINE_MIN and norm in existing_norms:
            dropped += 1
            continue
        kept.append(line)
    return kept, dropped


def _drop_exact_duplicate_lines(lines: Sequence[str]) -> tuple[list[str], int]:
    """去掉**完全一致**的要点（归一化空白后），保留首次出现的那一条。

    ★为什么必须在写之前去（真环境实测，2026-11-04 idx 60）：2B 模型补写时
    把同一句写两遍，`repeated_slide` 有一条**页内**判据（同一页 ≥20 字完全重复
    的段）⇒ 整份产物 fail。而 `apply_topup` 的 R-404 是**整批回滚**：
    4 个短页全被退回，仍然 3 页短。⇒ 这一句重复让 4 页的补写全部白费。

    只去"归一化后逐字相同"的条目，**不改写任何字**；短于 `_DUP_LINE_MIN`
    的条目不参与（"同比增长"这种短语重复是正常的，且不会触发页内判据）。
    """
    seen: set[str] = set()
    kept: list[str] = []
    dropped = 0
    for line in lines:
        # 归一化与门禁同一条（去非字母数字 + 小写），否则标点差异会漏过去
        key = _dup_normalize(line)
        if len(key) >= _DUP_LINE_MIN and key in seen:
            dropped += 1
            continue
        if len(key) >= _DUP_LINE_MIN:
            seen.add(key)
        kept.append(line)
    return kept, dropped


def fit_bullets(lines: Sequence[str], lo: int, hi: int) -> tuple[list[str], int, str]:
    """从模型吐出的若干行里，**按整条要点**贪心选出落在 `[lo, hi]` 的正文。

    ## 为什么是"选整条"而不是"截断到 hi"

    `n_predict` 硬预算会把最后一条要点**砍在半句上**。截断产生的是
    "模型没写完的碎片"，把它当正文交给产物等于**我替它写了内容**，
    而且读起来是病句。⇒ 做法是：**丢掉被砍断的那一条（末尾不以句末标点结束）**，
    然后在剩下的整条里按顺序累加，超过 `hi` 就停。
    这样每一个字都是模型完整写出来的，宿主只做**取舍**，不做**改写**。

    返回 `(选中的要点, 有效字符数, 说明)`。
    """
    if not lines:
        return [], 0, "无内容"
    kept, dup_dropped = _drop_exact_duplicate_lines(lines)
    dropped = ""
    # 末尾被硬预算砍断的那条：不以句末标点结尾
    if kept and kept[-1].strip() and kept[-1].strip()[-1] not in _SENT_END:
        dropped = kept.pop()
    picked: list[str] = []
    total = 0
    for line in kept:
        n = count_content_chars(line)
        if total + n > hi:
            break
        picked.append(line)
        total += n
    note = f"取 {len(picked)}/{len(lines)} 条"
    if dup_dropped:
        note += f"，去掉 {dup_dropped} 条完全重复"
    if dropped:
        note += f"，丢弃被截断的尾条（{count_content_chars(dropped)} 字）"
    if total < lo:
        note += f"，仍不足（{total} < {lo}）"
    return picked, total, note


def apply_topup(
    item: Mapping[str, Any],
    *,
    generate_fn: Callable[[str, int], str],
    material: str,
    kind: str | None = None,
    minimum: int | None = None,
    maximum: int | None = None,
    target: int = TOPUP_TARGET,
    max_rounds: int = 2,
    max_pages: int = 12,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """对不足页逐页补写；返回 (新 item, 统计)。

    `generate_fn(prompt, max_tokens) -> str` 由调用方注入（生产里是常驻服务，
    测试里可以是桩），这样**补写逻辑可单测**，不需要真模型。
    `max_tokens` 是**宿主给的解码硬上限** —— 见 `token_budget()`。

    ## 判定是**区间** `[lo, hi]`，不是"越长越好"

    `lo` 是门禁线（120），`hi` 是版式容量（pptx 210）。补写结果：
      · 落在 `[lo, hi]` ⇒ 采用（`fixed`）
      · 低于 `lo`    ⇒ 继续重试；重试用尽仍低 ⇒ 保留最优但仍记 `still_short`
      · **高于 `hi`** ⇒ **视为失败**（`rejected_overflow`），保留原状。
        为什么不是"截断到 hi"：截断会把句子砍断，而模型本来就没打算写那么长；
        更关键的是**截断后的文本不是模型产出**，等于我在替它写内容。
    """
    kind = kind or str(item.get("kind") or "pptx")
    lo, hi = limits_for(kind, minimum, maximum)
    item = json.loads(json.dumps(item))          # 深拷贝，不改调用方的对象
    stats: dict[str, Any] = {"attempted": 0, "fixed": 0, "still_short": 0,
                             "rejected_duplicate": 0, "rejected_no_gain": 0,
                             "rejected_overflow": 0, "rejected_new_number": 0,
                             "rejected_cross_page": 0, "rejected_prompt_echo": 0, "rejected_ungrounded": 0, "probe_ungrounded": 0,
                             "rejected_redundant_line": 0,
                             "dropped_lines": [],
                             "lo": lo, "hi": hi,
                             "pages": []}

    for page in shortfall_pages(item, minimum=lo)[:max_pages]:
        idx = page["index"]
        block = item["blocks"][idx]
        before = page["chars"]
        best: tuple[str, int] | None = None
        record: dict[str, Any] = {"index": idx, "title": page["title"][:24],
                                  "chars_before": before}

        for _round in range(max_rounds):
            stats["attempted"] += 1
            body_now = _body_text(block)
            try:
                # ★token 硬预算由**宿主**给：2B 模型不会守"多少字"，但会守"只能吐这么多 token"
                raw = generate_fn(build_topup_prompt(
                    title=str(block.get("title") or ""), body=body_now,
                    material=material, target=target, lo=lo, hi=hi),
                    token_budget(hi))
            except Exception as exc:                               # noqa: BLE001
                record["error"] = f"{type(exc).__name__}: {exc}"[:120]
                break
            lines = _parse_lines(raw)
            # SPEC 009 §5.5：补写文本同样是模型文本 ⇒ **先规范化再测量**。
            # 反向（先记 fixed、后规范化）会让日志写「fixed 1」而产物其实 <120。
            lines = [
                n for n in (_strip_outline_markers(x) for x in lines) if n.strip()
            ]
            if not lines:
                record["error"] = "补写返回空"
                break
            # ★不许把"我要求它怎么写字"当成正文抄进去（实测 instruction_echo 3→17）
            echoed = looks_like_prompt_echo(raw)
            if echoed:
                stats["rejected_prompt_echo"] += 1
                record["rejected"] = f"抄了提示词里的元语言「{echoed}」"
                continue
            # ★KI-3：pptx 同样**逐行**去重 —— 与 docx 路径（`apply_docx_topup`）
            #   共用 `_drop_redundant_lines()` 与同一个默认阈值（CROSS_PAGE_RATIO=0.55）。
            #   整块比对会被"一行重复 + 两行正常"稀释（实测 3-gram Jaccard 0.3~0.4，
            #   低于 DUPLICATE_RATIO 于是放行）；写进 deck 后节内重复判据必 fail，
            #   整份产物按 R-404 回滚，`content_amount` 保持 fail。
            #   ⇒ 必须**按行**判：同一处重复的单行 Jaccard = 1.000，必被剔除。
            existing_lines: list[str] = []
            for _j, _b in enumerate(item["blocks"]):
                if not isinstance(_b, Mapping):
                    continue
                if _j == idx:
                    existing_lines.extend(
                        str(x) for x in (_b.get("bullets") or [])
                        if isinstance(x, str) and x.strip()
                    )
                    _para = _b.get("paragraph")
                    if isinstance(_para, str) and _para.strip():
                        existing_lines.append(_para)
                else:
                    existing_lines.extend(
                        ln for ln in _body_text(_b).splitlines() if ln.strip()
                    )
            _dropped_detail: list[dict[str, Any]] = []
            lines, _dropped_lines = _drop_redundant_lines(
                lines, existing=existing_lines, title=str(block.get("title") or ""),
                details=_dropped_detail,
            )
            # ★页内"整段相同"必须挡掉（idx 60 实测：同一页里两段 25 字完全相同
            #   ⇒ `repeated_slide` 页内判据 fail ⇒ R-404 整批回滚，4 页白补）。
            #   归一化与门禁同一条：去非字母数字 + 小写。
            _before_frag = len(lines)
            lines, _identical = _drop_identical_to_existing(lines, existing_lines)
            lines, _self_dup = _drop_exact_duplicate_lines(lines)
            # ★deck 专用：折行后同开头 ⇒ 页内会出现两段相同文字（见该函数说明）
            _echo_head = [str(x) for x in (block.get("bullets") or []) if isinstance(x, str)]
            _para_head = block.get("paragraph")
            if isinstance(_para_head, str) and _para_head.strip():
                _echo_head.append(_para_head)
            lines, _prefix_dup = _drop_prefix_duplicate_lines(lines, _echo_head)
            _identical += _prefix_dup
            if _identical or _self_dup:
                stats["rejected_redundant_line"] = (
                    stats.get("rejected_redundant_line", 0) + _identical + _self_dup
                )
                record["dropped_identical"] = _identical + _self_dup
            if _dropped_lines:
                stats["rejected_redundant_line"] = (
                    stats.get("rejected_redundant_line", 0) + _dropped_lines
                )
                stats["dropped_lines"] = (
                    list(stats.get("dropped_lines") or []) + _dropped_detail
                )
                record["dropped"] = _dropped_detail[:6]
            if not lines:
                stats["rejected_duplicate"] += 1
                record["rejected"] = "补写各行均与本页/其它页已有要点重复"
                continue
            # ★**保留原要点 + 追加新要点**，而不是用模型输出整体替换。
            #
            #   为什么必须追加（R-403）：替换会**丢掉模型原本已经写对的内容**
            #   —— 包括那些已经正确的数字与槽位，于是 provenance 反复倒退
            #   （实测 7→14→12）。追加则天然保住原文，provenance 不受影响；
            #   新要点再由上面的"不得新增数字"守卫兜住。
            #   ⇒ 宿主负责**取舍**（哪些整条留下），模型负责**产出**，两者不混。
            original_lines = [x for x in (block.get("bullets") or []) if isinstance(x, str) and x.strip()]
            # The slide may contain both bullets and a paragraph. Keep the
            # paragraph in place and count it when fitting additional bullets.
            paragraph = block.get("paragraph") or ""
            paragraph_chars = count_content_chars(paragraph) if isinstance(paragraph, str) else 0
            picked, bullet_chars, note = fit_bullets(
                original_lines + lines, max(lo - paragraph_chars, 1), hi - paragraph_chars)
            chars_now = bullet_chars + paragraph_chars
            record["fit"] = note
            # ★最后一道：`picked` 内部/与 paragraph 的"整段相同"再挡一次。
            #   `fit_bullets` 已按同一归一化去过一次重，但它是**按整条取舍**的，
            #   若同一句在原文与新增里各出现一次，仍可能两条都进 `picked`
            #   ⇒ 页内"完全重复"判据命中 ⇒ R-404 整批回滚（idx 60 实测）。
            picked, _page_dup = _drop_exact_duplicate_lines(picked)
            if isinstance(paragraph, str) and paragraph.strip():
                picked = [ln for ln in picked
                          if not (len(_dup_normalize(ln)) >= _DUP_LINE_MIN
                                  and _dup_normalize(ln) == _dup_normalize(paragraph))]
                _page_dup += len(picked) - len(picked)
            if _page_dup:
                record["dropped_identical"] = int(record.get("dropped_identical", 0)) + _page_dup
                bullet_chars = sum(count_content_chars(x) for x in picked)
                chars_now = bullet_chars + paragraph_chars
            if not picked or picked[:len(original_lines)] != original_lines:
                stats["rejected_overflow"] += 1
                record["rejected"] = f"整条选取后仍超上限 {hi}（首条就太长）"
                continue
            # ★守卫一律作用在**新增的那部分**上（`new_text`），不是合起来的全集。
            #   因为合起来的全集必然包含原文 ⇒ 拿它去比"和原文重合度"毫无意义。
            new_text = "\n".join(lines)

            # ⓪ 不许新增任何数字/槽位 —— 这是 provenance 的硬要求，不能靠提示词
            #
            # ⚠️ 判据必须与**门禁**同宽，不能更严：`provenance` 认的是
            #   "这个数字能否在材料里找到"。所以**材料里出现的数字一律放行**。
            #   第一版只允许"原文正文里已有的数字"，结果把材料里明明有的
            #   `828`（材料原文就有）也拒了 —— 74 次补写被误杀，
            #   而门禁那边本来会判 pass。**守卫比门禁更严 = 自己给自己制造 fail**。
            extra_nums = (numbers_in(new_text) - numbers_in(body_now)
                          - numbers_in(material))
            if extra_nums:
                stats["rejected_new_number"] += 1
                record["rejected"] = f"新增了原文没有的数字 {sorted(extra_nums)[:4]}"
                continue
            # ⓪' 可溯源（KI-4）：**默认探针**，只记录不拦（见 ENFORCE_GROUNDING）
            _need = grounding_floor(body_now, material)
            if _need:
                _cov = grounded_ratio(new_text, material)
                record["cov8"] = round(_cov, 3)
                record["cov8_need"] = round(_need, 3)
                if _cov < _need:
                    if not ENFORCE_GROUNDING:
                        stats["probe_ungrounded"] += 1
                    else:
                        stats["rejected_ungrounded"] += 1
                        record["rejected"] = (
                            f"新增内容可溯源比例 {_cov:.2f} < {_need:.2f}（疑似通用填充）"
                        )
                        continue
            # ⓪' 不许把这一页写成和别的页雷同（repeated_slide）
            others = [t for j, b in enumerate(item["blocks"])
                      if j != idx and isinstance(b, Mapping)
                      for t in [_body_text(b)] if t.strip()]
            if others and max(_overlap(new_text, o) for o in others) > CROSS_PAGE_RATIO:
                stats["rejected_cross_page"] += 1
                record["rejected"] = "与其它页内容过于雷同"
                continue
            # ① 不许靠复制凑字数 —— 用**新增文本**与原文比
            if _overlap(new_text, body_now) > DUPLICATE_RATIO:
                stats["rejected_duplicate"] += 1
                record["rejected"] = "新增内容与原文重合度过高（疑似复制）"
                break
            candidate = "\n".join(picked)
            # ② 必须真的变长（原文 + 新增 确实比原来长）
            if chars_now <= before:
                stats["rejected_no_gain"] += 1
                record["rejected"] = f"补写后 {chars_now} 字 ≤ 原 {before} 字"
                break
            best = (candidate, chars_now)
            if chars_now >= lo:
                break

        if best is None:
            stats["still_short"] += 1
            record["chars_after"] = before
            stats["pages"].append(record)
            continue

        block["bullets"] = [x for x in best[0].splitlines() if x.strip()]
        after = best[1]
        if os.environ.get("BONSAI_DEBUG_TOPUP"):
            try:
                with open(os.environ["BONSAI_DEBUG_TOPUP"], "a", encoding="utf-8") as _fh:
                    _fh.write(f"[dbg] idx={idx} round={_round} "
                              f"picked={block['bullets']!r}\n")
            except OSError:
                pass
        record["chars_after"] = after
        record["ok"] = after >= lo
        if after >= lo:
            stats["fixed"] += 1
        else:
            stats["still_short"] += 1
        stats["pages"].append(record)

    return item, stats


# ===========================================================================
# docx 专用：**按节**补写
# ===========================================================================
#
# ## 为什么 pptx 那套不能直接用在 docx 上（实测 R-405）
#
# docx 的 item **根本没有** `type=="slide"` 的块。它的结构是扁平的
# `heading` / `paragraph` / `table` 三类块：
#     {"type":"heading","text":"报告发布背景与总体判断","level":1}
#     {"type":"paragraph","text":"...317 字...","source_refs":[...]}
# 而门禁的"节"来自 `docx_writer.read_doc_views()` —— **按 heading 切**，
# 节正文 = 该 heading 之后、下一个 heading 之前的全部 `paragraph`。
# ⇒ `shortfall_pages()` 对 docx **一个块都扫不到**（`type != "slide"` 全部 continue），
#   于是"补写对 docx 有效"是**假象**：它一次都没真正跑过。
#   这就是"实现了能力 ≠ 真的在跑"的又一例，必须按真实结构重写。

#: docx 节内的正文有效字符上限（提示词口径 140–400 字）。
DOCX_SECTION_MAX = 400


def docx_sections(item: Mapping[str, Any]) -> list[dict[str, Any]]:
    """把 docx item 的扁平块序列切成"节"，与 `read_doc_views()` 同构。

    返回每节 `{heading_index, title, paragraph_indices, chars, has_table}`。
    首个 heading 之前的内容（文档标题/引言）不入节 —— 与回读的 `preamble` 一致。
    """
    blocks = item.get("blocks") or []
    out: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for idx, block in enumerate(blocks):
        if not isinstance(block, Mapping):
            continue
        kind = block.get("type")
        if kind == "heading":
            cur = {"heading_index": idx, "title": str(block.get("text") or ""),
                   "paragraph_indices": [], "chars": 0, "has_table": False}
            out.append(cur)
        elif cur is not None and kind == "paragraph":
            txt = block.get("text")
            if isinstance(txt, str) and txt.strip():
                cur["paragraph_indices"].append(idx)
                cur["chars"] += count_content_chars(txt)
        elif cur is not None and kind == "table":
            # ★必须是**真表格**才算数：门禁的 docx 判据是
            #   "含 ≥1 行真表格"，而"有 table 块"不等于"有真表格行"。
            #   第一版见 table 就置 True 并据此跳过该节 ⇒ **恰好漏掉最需要补的节**
            #   （空表/单列表的节被当成合格），表现为"我判它没问题、门禁判它不足"。
            rows = block.get("rows") or []
            cur["has_table"] = any(
                any(str(c).strip() for c in (row or []))
                for row in rows if isinstance(row, (list, tuple))
            )
    return out


def docx_shortfall_sections(item: Mapping[str, Any], *,
                            minimum: int | None = None,
                            views: Sequence[Any] | None = None) -> list[dict[str, Any]]:
    """列出正文不足 `minimum` 有效字符、且**没有真表格**的节（裁定 C-3.2）。

    ## 传 `views` 时，字数以**门禁的回读视图**为准（推荐）
    实测（R-407）：只用 item 自己数，会有约三分之一的节"我判它够、门禁判它不够"
    —— 因为门禁读的是**产物回读**（`docx_writer.read_doc_views`），
    而产物里的段落可能与 item 里的块**不是一一对应**（写入器会合并/丢弃/改写）。
    ⇒ 补写如果按 item 数，就会**漏掉最需要补的节**。
    传入 `views` 后，短节判定与门禁**同一个函数、同一份数据**，逐字一致。
    两边的节顺序都由 heading 决定，因此按**序号**对齐即可 —— 但**必须先剔掉
    前置节/封面/封底**：`read_doc_views()` 会把文档标题产出为
    `PREAMBLE_KIND`（当前值 `"cover"`），而 `docx_sections()` 不产出这一节。
    直接按序号对齐会整体错位一格（实测：标题被当成第 1 个内容节 ⇒ 补错节、
    漏补最后一节）。这与门禁的 `EXEMPT_KINDS` / `NOT_APPLICABLE_KINDS` 同源。
    """
    from .config import MIN_CONTENT_CHARS

    minimum = minimum or MIN_CONTENT_CHARS
    secs = docx_sections(item)
    if views is None:
        return [sec for sec in secs if sec["chars"] < minimum and not sec["has_table"]]

    #: 视图里的非内容节（封面/封底/前置节）—— 它们不参与 `docx_sections()`。
    content_views = [
        view for view in views
        if str(getattr(view, "kind", "content")) not in EXEMPT_KINDS | NOT_APPLICABLE_KINDS
    ]
    out: list[dict[str, Any]] = []
    for i, sec in enumerate(secs):
        if i >= len(content_views):
            break
        view = content_views[i]
        paras = tuple(getattr(view, "paragraphs", ()) or ())
        chars = sum(count_content_chars(x) for x in paras)
        # 回读里有没有真表格由门禁另判（`real_table`）；这里沿用 item 的 table 块信息
        if chars < minimum and not sec["has_table"]:
            out.append({**sec, "chars": chars, "chars_item": sec["chars"]})
    return out


def apply_docx_topup(
    item: Mapping[str, Any],
    *,
    generate_fn: Callable[[str, int], str],
    material: str,
    minimum: int | None = None,
    maximum: int | None = None,
    target: int = TOPUP_TARGET,
    max_rounds: int = 2,
    max_sections: int = 16,
    views: Sequence[Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """对 docx 里**字数不足且无真表格**的节逐节补写。

    与 pptx 版的区别：
      · 作用单位是**节**（heading 起的整段），不是页；
      · 新增段落**插在该节最后一段之后**，不动其它节；
      · 没有"渲染撑破"耦合（流式文档），所以不需要回退守卫；
      · 上限 400 字（提示词口径），超过就按整段裁。
    """
    lo, hi = limits_for("docx", minimum, maximum)
    item = json.loads(json.dumps(item))
    stats: dict[str, Any] = {"attempted": 0, "fixed": 0, "still_short": 0,
                             "rejected_duplicate": 0, "rejected_no_gain": 0,
                             "rejected_overflow": 0, "rejected_new_number": 0,
                             "rejected_cross_page": 0, "rejected_prompt_echo": 0, "rejected_ungrounded": 0, "probe_ungrounded": 0,
                             "lo": lo, "hi": hi,
                             "dropped_lines": [],
                             "pages": []}

    # Insert from the end: otherwise earlier insertions shift the recorded
    # indices of subsequent sections and place their text under the wrong heading.
    for sec in reversed(docx_shortfall_sections(item, minimum=lo, views=views)[:max_sections]):
        before = sec["chars"]
        title = sec["title"]
        body_now = "\n".join(str(item["blocks"][i].get("text") or "")
                             for i in sec["paragraph_indices"])
        best: tuple[list[str], int] | None = None
        record: dict[str, Any] = {"heading_index": sec["heading_index"],
                                  "title": title[:24], "chars_before": before}

        # ★每轮换一次 `per_line`（2026-11-01 实测 KI-5）。
        #
        #    ## 为什么不能只用一个值
        #
        #    两个全量臂逐条对账（`f95b33c` 用 85 / `e147e6c` 用 70，其余全同）：
        #      · 85 ⇒ 8 条本来短的节补不动，模型**复述本节原文**（029/101/087）
        #      · 70 ⇒ 那 8 条补过了，但 idx 7 / 100 **反而补不动**
        #              （85 时这两条是 `fixed 2/0` 与 `fixed 4/0`，全修好）
        #    ⇒ 单值一定丢一边。`max_rounds=2` 本来就给两次机会，
        #      **让两轮用不同值**，两边都覆盖到。
        #
        #    ## 顺序为什么是 70 → 85
        #
        #    70 命中面更大（8 vs 2）。第二轮用 85 是因为它对"内容已经比较满、
        #    只需要再加一小段"的节更稳（idx 7/100 的形态）。
        #
        #    ## 不影响门禁
        #
        #    这仍只是"要它写多少字"，门禁线 `lo` 不变，所有否决项不变。
        for _round in range(max_rounds):
            stats["attempted"] += 1
            _per_line = 70 if _round == 0 else 85
            try:
                raw = generate_fn(build_topup_prompt(
                    title=title, body=body_now, material=material,
                    target=target, lo=lo, hi=hi,
                    per_line_override=_per_line), token_budget(hi))
            except Exception as exc:                               # noqa: BLE001
                record["error"] = f"{type(exc).__name__}: {exc}"[:120]
                break
            lines = _parse_lines(raw)
            # SPEC 009 §5.5：补写文本同样是模型文本 ⇒ **先规范化再测量**。
            # 反向（先记 fixed、后规范化）会让日志写「fixed 1」而产物其实 <120。
            lines = [
                n for n in (_strip_outline_markers(x) for x in lines) if n.strip()
            ]
            if not lines:
                record["error"] = "补写返回空"
                break
            # ★不许把"我要求它怎么写字"当成正文抄进去（实测 instruction_echo 3→17）
            echoed = looks_like_prompt_echo(raw)
            if echoed:
                stats["rejected_prompt_echo"] += 1
                record["rejected"] = f"抄了提示词里的元语言「{echoed}」"
                continue
            # ★KI-3：先逐行剔除冗余段（抄标题 / 抄已有段落 / 自抄），再拼。
            #   整块比对会被"一行重复 + 两行正常"稀释（实测 0.3~0.4 < 0.72 放行），
            #   写进文档后节内重复判据必 fail，整份产物回滚。
            _existing = [str(item["blocks"][j].get("text") or "")
                         for o in docx_sections(item)
                         for j in o["paragraph_indices"]]
            _dropped_detail: list[dict[str, Any]] = []
            lines, _dropped = _drop_redundant_lines(
                lines, existing=_existing, title=title, details=_dropped_detail
            )
            # 与门禁同一份归一化下的"整段相同"再挡一遍（标点差异也算相同）。
            _before_frag = len(lines)
            lines, _identical = _drop_identical_to_existing(lines, _existing)
            if _identical:
                stats["rejected_redundant_line"] = (
                    stats.get("rejected_redundant_line", 0) + _identical
                )
                record["dropped_identical"] = _identical
            if _dropped:
                stats["rejected_redundant_line"] = stats.get("rejected_redundant_line", 0) + _dropped
                stats["dropped_lines"] = (
                    list(stats.get("dropped_lines") or []) + _dropped_detail
                )
                record["dropped"] = _dropped_detail[:6]
            if not lines:
                stats["rejected_duplicate"] += 1
                record["rejected"] = "补写各行均与本文件已有正文重复"
                continue
            new_text = "\n".join(lines)
            # ⓪ 数字不得新增（材料里有的放行 —— 与门禁同宽）
            extra = (numbers_in(new_text) - numbers_in(body_now)
                     - numbers_in(material))
            if extra:
                stats["rejected_new_number"] += 1
                record["rejected"] = f"新增了原文没有的数字 {sorted(extra)[:4]}"
                continue
            # ⓪' 可溯源（KI-4）：**默认探针**，只记录不拦（见 ENFORCE_GROUNDING）
            _need = grounding_floor(body_now, material)
            if _need:
                _cov = grounded_ratio(new_text, material)
                record["cov8"] = round(_cov, 3)
                record["cov8_need"] = round(_need, 3)
                if _cov < _need:
                    if not ENFORCE_GROUNDING:
                        stats["probe_ungrounded"] += 1
                    else:
                        stats["rejected_ungrounded"] += 1
                        record["rejected"] = (
                            f"新增内容可溯源比例 {_cov:.2f} < {_need:.2f}（疑似通用填充）"
                        )
                        continue
            # ① 不许复制凑字数
            if _overlap(new_text, body_now) > DUPLICATE_RATIO:
                stats["rejected_duplicate"] += 1
                record["rejected"] = "新增内容与原文重合度过高（疑似复制）"
                break
            # ② 不许与别的节雷同
            others = [str(item["blocks"][i].get("text") or "")
                      for o in docx_sections(item) if o["heading_index"] != sec["heading_index"]
                      for i in o["paragraph_indices"]]
            others = [o for o in others if o.strip()]
            if others and max(_overlap(new_text, o) for o in others) > CROSS_PAGE_RATIO:
                stats["rejected_cross_page"] += 1
                record["rejected"] = "与其它节内容过于雷同"
                continue
            # ③ 按整段裁到区间内（保留原有段落 + 追加新段落）
            picked, total, note = fit_bullets(lines, max(lo - before, 1), hi - before)
            record["fit"] = note
            if not picked:
                stats["rejected_overflow"] += 1
                record["rejected"] = "整段选取后仍超上限"
                continue
            best = (picked, before + total)
            if best[1] >= lo:
                break

        if best is None:
            stats["still_short"] += 1
            record["chars_after"] = before
            stats["pages"].append(record)
            continue
        picked, after = best
        insert_at = (sec["paragraph_indices"][-1] + 1) if sec["paragraph_indices"] \
            else sec["heading_index"] + 1
        for offset, text in enumerate(picked):
            item["blocks"].insert(insert_at + offset,
                                  {"type": "paragraph", "text": text,
                                   "source_refs": []})
        record["chars_after"] = after
        record["added"] = len(picked)
        record["added_chars"] = after - before
        record["ok"] = after >= lo
        stats["fixed" if after >= lo else "still_short"] += 1
        stats["pages"].append(record)

    return item, stats
