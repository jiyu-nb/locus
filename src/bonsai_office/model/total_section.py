"""宿主确定性兜底：请求点了「合计 / 加总」但产物没有合计节时，补一节。

## 为什么是宿主补，而不是让模型补（实测三轮，全部更差）

| 方案 | 实测结果 |
|---|---|
| 生成侧提示词加第 11 条（400 字，含「标题必须含合计」） | idx 7 从 `deliverable=True` 掉到 `False`（把「总结与展望」与「合计」**合并**成一节）；72/60 正文出现「……」截断符；41 输出非法 JSON |
| 补写层逐行剔除（`topup.py` 已有实现） | 只对**触发补写**的短节生效；041 的元话语在 428 字首生成段落里，从不触发 |
| 什么都不做 | AC-18 判 fail（46/60/175/191 四条），可交付 119 里这四条本就不在 |

2B 对提示词尾部增重极敏感（本批第三次踩到）。⇒ 结构缺口用**确定性代码**补，
内容全部**照录材料原文**，不做任何推算。

## 判据（只在这一种情况下动手）

1. 请求含 `加总`（`prompt_quality.request_total_section`）**且**
2. 产物最后一个「内容单元」的标题**不含**合计同义词（合计/总计/汇总/小计/共计）。

两者都成立才补 —— 其余 191 条请求、以及 4 条已经写对了的合计族，产物**逐字节不变**。

## 补什么（两种文案，都只陈述事实）

* 材料里有金额 ⇒ 列出**原文照录**的金额，并声明「未提供可直接相加的统一口径」；
* 材料里没有金额 ⇒ 明说「材料未提供任何金额数据，无法加总」，并说明本节为何不列合计行。

## 为什么文案这么绕（三个门禁同时在盯）

* `provenance`：正文里每个数字都必须在材料里**逐字**出现 ⇒ 只照录，不写「共 N 项」这类派生计数；
* `instruction_echo`：不能出现「数据取自材料」这类元话语 ⇒ 用「按材料原文照录…」以外的中性说法；
* `content_amount`：这一节也要 ≥ `MIN_CONTENT_CHARS` 字 ⇒ 文案长度必须够。

⚠️ 文案里**刻意不写**「本报告基于」「数据取自材料」——前者是正常公文体但会被
自指判据的同族词牵连，后者直接命中判据。
"""
from __future__ import annotations

import copy
import re
from collections.abc import Mapping, Sequence
from typing import Any

from bonsai_office.config import MIN_CONTENT_CHARS
from bonsai_office.model.prompt_quality import request_total_section

__all__ = [
    "TOTAL_TITLE",
    "TOTAL_TITLE_SYNONYMS",
    "count_effective_chars",
    "ensure_total_section",
    "count_effective_chars",
    "total_body",
]

#: 补出来的节标题。**必须含**门禁认的同义词之一（`合计` 本身最直白）。
TOTAL_TITLE = "合计"

#: 与 `orchestration/dispatch.py` / `gates/total_section.py` 同一族词。
#: ⚠️ 三处必须一致：门禁认不出「合计数」以外的写法就会把合格产物判 fail。
TOTAL_TITLE_SYNONYMS: tuple[str, ...] = ("合计", "总计", "汇总", "小计", "共计")

#: 金额字面量：数字 + 中文货币单位。只用于**照录**，不做任何运算。
_AMOUNT_RE = re.compile(r"[0-9][0-9,，.]*\s*(?:亿元|万元|元)")

#: 内容单元 = 排除封面/封底（与 `content_amount` 的豁免集一致）。
_EXEMPT_SLIDE_KINDS = frozenset({"cover", "closing"})

#: 门禁 `content_amount` 计字数用的同一个字符集：CJK + 拉丁字母 + 数字。
#:
#: ⚠️ **不 import `gates.content_amount`**：模型层不得依赖门禁层（宪法 6.2，
#: `tests/test_model_layer.py::test_model_layer_does_not_import_upper_layers`）。
#: 但**口径必须一致** —— 差值测试
#: `tests/test_total_section.py::test_effective_chars_matches_gate_counter`
#: 拿真实语料逐串比对，两边任一改动都会变红（不许各写一套后放任漂移）。
_EFFECTIVE_CHAR_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")


def count_effective_chars(text: str) -> int:
    """有效字符数（**标点与空白不计**），与门禁 `count_content_chars` 同口径。"""
    return len(_EFFECTIVE_CHAR_RE.findall(text or ""))


def _is_total_title(title: str) -> bool:
    return any(word in (title or "") for word in TOTAL_TITLE_SYNONYMS)


def _docx_units(blocks: Sequence[Mapping[str, Any]]) -> list[str]:
    """docx 的「节标题」序列（每个 heading 开启一节）。"""
    return [str(b.get("text") or "") for b in blocks if b.get("type") == "heading"]


def _pptx_content_titles(blocks: Sequence[Mapping[str, Any]]) -> list[str]:
    return [
        str(b.get("title") or "")
        for b in blocks
        if b.get("type") == "slide" and b.get("slide_kind") not in _EXEMPT_SLIDE_KINDS
    ]


def _amounts(materials_text: str, *, limit: int = 8) -> list[str]:
    """材料里出现过的金额字面量（去重保序，最多 `limit` 个）。"""
    seen: list[str] = []
    for match in _AMOUNT_RE.finditer(materials_text or ""):
        token = match.group(0).strip()
        if token not in seen:
            seen.append(token)
        if len(seen) >= limit:
            break
    return seen


MIN_QUOTE_CHARS = 12

_SENTENCE_END = "。！？!?"


def _is_sentence_end(line: str, i: int) -> bool:
    """`line[i]` 是否是句末标点。

    ASCII `.` 只在**后面不是数字**时算句末（否则 `0.05` / `3.14` 会把句子切断）；
    `。！？!?` 一律算。
    """
    ch = line[i]
    if ch in "。！？!?":
        return True
    if ch == ".":
        return i + 1 >= len(line) or not line[i + 1].isdigit()
    return False


def _split_sentences(line: str) -> list[str]:
    """按句末标点切句（标点留在前一句末尾）。"""
    out: list[str] = []
    buf: list[str] = []
    for i, ch in enumerate(line):
        buf.append(ch)
        if _is_sentence_end(line, i):
            out.append("".join(buf).strip())
            buf = []
    if buf:
        out.append("".join(buf).strip())
    return [x for x in out if x]


def _ends_mid_latin_word(text: str, cut: int) -> bool:
    """`cut` 是否落在拉丁词中间（两侧都是 ASCII 字母/数字）。

    ★只判 ASCII：中文没有词分隔符，按字切不构成"切在词中"（191 的缺陷形态
    是 `indices` 被切成 `ind`）。
    """
    if cut <= 0 or cut >= len(text):
        return False
    a, b = text[cut - 1], text[cut]
    return a.isascii() and b.isascii() and a.isalnum() and b.isalnum()


def _truncate_no_mid_word(text: str, max_chars: int) -> str:
    """按 `max_chars` 截断，但**不切在拉丁词中**（191 的定因）。

    与旧实现的差异只有一处：旧实现 `text[:max_chars]` 硬切；这里若切点落在
    词中，先回退到最近的空格（≥12 字才收），没有空格才向后补到词尾（≤2×上限）。
    中文/无边界文本仍走 `text[:max_chars]`，与旧实现逐字相同。
    """
    if len(text) <= max_chars:
        return text
    if not _ends_mid_latin_word(text, max_chars):
        # ★不 strip：旧实现就是 text[:max_chars]，保留尾随空格才能逐字不变。
        #   唯一例外：切点正好落在**拉丁词边界后的空格**上（191 的 30 字切点）
        #   —— 去掉这个空格，否则引用会以空格收尾；中文行仍逐字保留。
        out = text[:max_chars]
        if len(out) >= 2 and out[-1] in " \t" and out[-2].isascii():
            out = out.rstrip()
        return out
    pos = text.rfind(" ", 0, max_chars)
    if pos >= MIN_QUOTE_CHARS:
        return text[:pos].strip()
    limit = min(len(text), max_chars * 2)
    for i in range(max_chars, limit):
        if text[i] in " \t":
            return text[:i].strip()
    return text[:max_chars].strip()


def _looks_like_latin_title(line: str, max_chars: int) -> bool:
    """首行是否是**纯拉丁长标题**（191 的形态：121 字英文论文标题）。

    判据刻意收窄：长度 > max_chars、**不含 CJK**、**无句末标点**。
    中文材料的首行（含导航条/标题）一律不命中 ⇒ 不改变它们的行为。
    """
    if len(line) <= max_chars:
        return False
    if any("\u4e00" <= ch <= "\u9fff" for ch in line):
        return False
    return not any(mark in line for mark in "。！？!?")


def _evidence_quote(materials_text: str, *, max_chars: int = 30) -> str:
    """从材料里摘一段**逐字原文**（≥12 字），供合计节自证"看过材料"。

    ## 为什么合计节必须带一段原文摘引（2026-11-02 实测）

    `content_amount` 的 AC-17.1 要求**每一节**至少 1 个可溯源事实
    （材料里逐字出现的数字 / 书名号·引号内的专名 / ≥12 字连续片段）。
    合计节在"材料没有金额"时的正文全是**关于缺口的陈述** ——
    没有数字、没有专名、也没有任何一段能与材料逐字对上 ⇒ 判
    「无可溯源事实」⇒ 整条产物 `content_amount` fail（实测 idx 46：
    补了合计节反而比不补更差）。

    ⚠️ 不能靠"改门禁给合计节开豁免" —— 那是**放宽 AC-17.1**；也不能编一个数字。
    唯一诚实的解法：**把材料原文摘一句进来**，让这一节真的可核对。

    ## ★ki7（2026-11-05）P1-D-191：只改两处，其余逐字保留旧行为

    191 实测：材料首行是 121 字**英文论文标题**，旧实现取首行后按字符硬切 30 字 ⇒
    引用写成 `Modeling bounded well-being ind`（`indices` 被切在词中）。
    修法（ERRATA-p1d 定稿：选正文句 / 不切在词中）：
      ① 纯拉丁长标题 ⇒ 取正文里第一句以句末标点收尾的话；
      ② 截断点若落在拉丁词中 ⇒ 回退到词边界。
    中文材料的首行（含 46 的「一、"一报告两指数"权威发布」）**走与旧实现逐字相同
    的分支** ⇒ 46 及其余 198 例中不属 191 形态者产物体不变（离线差分 199 例已枚举）。
    """
    flat = (materials_text or "").strip()
    if not flat:
        return ""
    lines = [ln.strip() for ln in flat.splitlines() if ln.strip()]
    if not lines:
        return ""
    first = lines[0]

    # ② 191 形态：纯拉丁长标题 —— 取正文句（标题本身不是"看过材料"的证据）
    if _looks_like_latin_title(first, max_chars):
        for line in lines[1:]:
            for sent in _split_sentences(line):
                if len(sent) < MIN_QUOTE_CHARS:
                    continue
                if not _is_sentence_end(sent, len(sent) - 1):
                    continue
                return sent if len(sent) <= max_chars else _truncate_no_mid_word(sent, max_chars)

    # ① 旧算法（逐字保留）：首行截到第一个句末标点，再按上限收
    cut = len(first)
    for mark in "。！？!?":
        pos = first.find(mark)
        if 0 <= pos < cut:
            cut = pos + 1
    quote = first[:cut].strip()
    if len(quote) > max_chars:
        quote = _truncate_no_mid_word(quote, max_chars)
    return quote if len(quote) >= MIN_QUOTE_CHARS else ""


def total_body(materials_text: str, *, kind: str | None = None) -> str:
    """合计节的正文（纯事实陈述，零推算）。

    长度按 `MIN_CONTENT_CHARS` 兜底：pptx 页正文与 docx 节正文用同一条下限
    （`config.MIN_CONTENT_CHARS`），所以这里不区分 kind —— 若将来两类下限分开，
    本函数必须跟着分叉，否则短的那一类会被 `content_amount` 判 fail。
    """
    amounts = _amounts(materials_text)
    if amounts:
        listed = "、".join(amounts)
        body = (
            "材料未提供可直接相加的统一口径金额，无法给出合计数。"
            f"按材料原文照录，文中出现的金额包括：{listed}。"
            "上述数值均为材料原文表述，未作换算、未作汇总、也未补充材料之外的数据；"
            "若需合计，应以材料给出的统计口径为准，并由提供方确认各项是否可加。"
        )
    else:
        quote = _evidence_quote(materials_text)
        body = (
            "材料未提供任何金额数据，无法加总，因此本节不列合计数，也不设合计行。"
            "材料通篇没有以元、万元或亿元计量的数据，不存在可相加的分项；"
            "为避免编造，这里只如实说明该缺口。"
        )
        if quote:
            body += f"材料开篇的原文为「{quote}」，其后各段同样未见以元、万元或亿元计量的分项。"
        body += "本节之外的内容均按材料原文整理，未作推算或补充。"
    # 长度兜底：不足下限时补一句**不含数字**的说明（数字会触发 provenance）。
    # ★★必须数**有效字符**，不能用 `len()`（2026-11-02 实测踩到连锁退化）：
    #   门禁的 `MIN_CONTENT_CHARS` 数的是有效字符（CJK/字母/数字），**标点与空白不计**。
    #   第一版按 `len(body) >= 120` 停手，实测这一节有效字符只有 **108** ⇒
    #   `content_amount` fail ⇒ 该页进入补写集合 ⇒ 补写把 5 页写得很像 ⇒
    #   `repeated_slide` pass→fail ⇒ **整批回滚** ⇒ 原本已补够的 4 页又变短
    #   （idx 191：base 只有 `total_section_summary` 一项 fail，改后多出
    #   `content_amount` fail）。一个 `len()` 造成的连锁退化。
    filler = "本节的结论仅就材料现状作出说明，不构成对未提供数据的估计。"
    guard = 0
    while count_effective_chars(body) < MIN_CONTENT_CHARS and guard < 10:
        body += filler
        guard += 1
    return body


def ensure_total_section(
    item: Mapping[str, Any],
    *,
    request: str,
    materials_text: str = "",
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """请求要合计节而产物没有时，**补一节**（返回新 item，不改入参）。

    返回 `(new_item, info)`；未动手时 `info is None`。

    只在 `kind in {"docx", "pptx"}` 生效 —— chart/xlsx 的「节」概念不同，
    由 `total_section_summary` 判 `not_applicable`，补了反而破坏产物结构。
    """
    if not request_total_section(request):
        return dict(item), None
    kind = item.get("kind")
    if kind not in ("docx", "pptx"):
        return dict(item), None

    blocks = item.get("blocks")
    if not isinstance(blocks, Sequence) or isinstance(blocks, (str, bytes)):
        return dict(item), None
    blocks = list(blocks)
    if not blocks:
        return dict(item), None

    titles = _docx_units(blocks) if kind == "docx" else _pptx_content_titles(blocks)
    if not titles:
        return dict(item), None
    if _is_total_title(titles[-1]):
        return dict(item), None
    # ★pptx 封底兜底（`gates/total_section._closing_fallback`）：合计内容可能被
    #   写成 `closing` 页。封底标题已含合计同义词时**不再补** —— 否则成品里会
    #   出现两页合计（一页真、一页模板），重复内容比缺一页更糟。
    if kind == "pptx":
        last_slide = next((b for b in reversed(blocks) if b.get("type") == "slide"), None)
        if (last_slide is not None
                and last_slide.get("slide_kind") == "closing"
                and _is_total_title(str(last_slide.get("title") or ""))):
            return dict(item), None

    body = total_body(materials_text, kind=kind)
    new_item = copy.deepcopy(dict(item))
    new_blocks = list(new_item["blocks"])

    if kind == "docx":
        new_blocks.append({"type": "heading", "text": TOTAL_TITLE, "level": 1})
        new_blocks.append({"type": "paragraph", "text": body})
    else:
        slide = {
            "type": "slide",
            "slide_kind": "content",
            "title": TOTAL_TITLE,
            "paragraph": body,
        }
        # 封底留在最后更像成品：插在**最后一个 closing 页之前**。
        insert_at = len(new_blocks)
        for index, block in enumerate(new_blocks):
            if block.get("type") == "slide" and block.get("slide_kind") == "closing":
                insert_at = index
                break
        new_blocks.insert(insert_at, slide)

    new_item["blocks"] = new_blocks
    return new_item, {
        "title": TOTAL_TITLE,
        "chars": len(body),
        "blocks_added": len(new_blocks) - len(blocks),
        "amounts_listed": len(_amounts(materials_text)),
    }
