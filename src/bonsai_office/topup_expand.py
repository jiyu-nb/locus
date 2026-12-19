"""整份 deck 的**页数扩写**：把只有封面（0 个内容页）的演示稿补成可交付的 deck。

## 为什么需要这一层（与 `topup.apply_topup` 的区别）

`apply_topup` 只处理**已存在但正文不够**的页；它的待补集合来自
`shortfall_pages()`，而那个函数**跳过 cover/closing**。

实测（`/data/selfref-arm/final6`，27 份 pptx 产物）：
**12 份只有 1 页**（就是封面），`content_amount` 的拒因原文是
「全产物没有任何可计数内容页（分母为 0）」——
待补集合为空，补写层被调起也零动作。这不是"补得不够"，是**页根本不存在**。

docx 侧没有这个问题（一篇 docx 至少有 6 节）；pptx 侧 2B 模型在一次长生成里
经常只吐出封面就停（`deck 1 页（cover/closing 跳过 1，正文页 0）`）。

## 本层做什么、不做什么

做：按**材料**逐页生成新的内容页（标题 + 一段正文），插在封底之前。
不做：
* **不改门禁判据**、不改阈值、不放宽任何一条（宪法 3.1）；
* **不新增数字** —— 候选页里每个数字/槽位都必须在材料或现有产物里已经出现
  （与 `topup` 同一条纪律，理由见 `topup._NUM_RE` 上方）；
* **不抄提示词**、**不自指元话语**（复用 `topup.looks_like_prompt_echo`
  与 `textquality.looks_like_self_reference`）；
* **不写同质页** —— 与任一现有内容页的字符 3-gram Jaccard 必须低于
  `topup.CROSS_PAGE_RATIO`（否则 `repeated_slide` 会替它判 fail）；
* **不写占位符**（复用 `gates.placeholder.find_markers`）。

字符口径一律走 `gates.content_amount.count_content_chars` —— 与门禁**同一份**
计数函数，不另写（`topup` 顶部纪律 1 同样适用）。

## 失败就明确留白

单页最多尝试 `max_rounds` 次；仍不合格就**不插入**，并把原因写进 `stats`。
宁可不加这一页，也不塞一页会被门禁判 fail 的内容 —— 那会让整份产物回滚。
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Mapping, Sequence

from .gates.content_amount import EXEMPT_KINDS, _facts_in, count_content_chars
from .gates.placeholder import find_markers
from .textquality import looks_like_self_reference
from .textquality.scaffold import strip_outline_markers
from .topup import (
    CROSS_PAGE_RATIO,
    _cn,
    _overlap,
    fit_bullets,
    looks_like_prompt_echo,
    numbers_in,
    token_budget,
)

__all__ = ["EXPAND_PROMPT_TMPL", "build_expand_prompt", "expand_deck", "parse_candidate"]

#: 候选页的目标字数（区间中点偏上；`fit_bullets` 会按整条取舍）。
EXPAND_TARGET = 165

#: 单页标题长度上限（与提示词/版式一致，超过会被写入器按版式压成两行）。
MAX_TITLE_CHARS = 30


#: 提示词里**不得出现阿拉伯数字**、不得出现判据元语言（R-406）。
EXPAND_PROMPT_TMPL = """<|im_start|>user
下面是一份汇报演示里已经写好的页面标题，以及可以使用的材料。

已有页面的标题：
{existing}

请再写一页新的内容页，只要这一页。

要求：
- 先给这一页写一个具体的小标题，指向材料里还没有被讲到的某个方面，
  与上面任何一页的标题都不重复，也不要直接照抄材料自己的标题；
- 再写 {n_lines} 条正文，每条 {per_line} 个字上下，用陈述句，像正式汇报那样行文；
- 每条都要写出材料里有的具体内容（机构、时间、事件或数据），条与条之间要有递进；
- 不得引入材料之外的事实，也不要照抄材料里的说明性文字。
{focus}
只输出一个 JSON 对象，形状如下（值换成你写的内容）：
{{"title": "小标题", "bullets": ["正文一", "正文二", "正文三"]}}

材料原文：
{material}
<|im_end|>
<|im_start|>assistant
<|thought_end|>
"""


def build_expand_prompt(
    *, existing_titles: Sequence[str], material: str,
    n_lines: int = 4, per_line: int = 70,
    focus: str | None = None,
) -> str:
    """拼「再写一页」的提示词。

    ⚠️ 与 `build_topup_prompt` 同样的两条禁令：**不出现阿拉伯数字**（会被抄进
    正文 ⇒ 触发"新增数字"）、**不出现判据元语言**（会被抄进正文 ⇒
    `instruction_echo` 从 3 涨到 17）。

    `focus` 是**宿主指定**的一段还没被讲到的材料。为什么需要它：模型在
    "再写一页"时会反复写同一个题目（实测 idx 62 连续六页标题全同 ⇒ 全被判
    "标题与已有页重复"），而只把标题列表给它看并不能纠正。把"这一段还没写到"
    作为宿主裁定的事实告诉它，题目自然就分散开了 —— 内容仍由模型写。
    """
    # ★W1：本函数可能被直接调用（测试/扩展），入口再洗一次（幂等）。
    from bonsai_office.materials_clean import strip_for_prompt

    material = strip_for_prompt(material or "")
    listed = "\n".join(f"- {t}" for t in existing_titles if str(t).strip()) or "- （暂无）"
    focus_text = (
        f"\n这一部分材料还没有被任何一页讲到，请围绕它写：\n{focus.strip()}\n"
        if focus and focus.strip() else ""
    )
    return EXPAND_PROMPT_TMPL.format(
        existing=listed,
        n_lines=_cn(n_lines),
        per_line=_cn(per_line),
        focus=focus_text,
        material=material[:6000],
    )


def material_chunks(material: str, *, size: int = 420, floor: int = 90) -> list[str]:
    """把材料切成按顺序的若干段（供「这一段还没讲到」聚焦用）。

    确定性规则：先按空行/换行切，再按句末标点把长段切到 `size` 左右；
    短于 `floor` 的碎片丢掉（多半是标题行/栏目名，围绕它写不出正文）。
    """
    # ★W1：先剥离骨架，再切块 —— 否则「还没讲到」的聚焦块可能整块是页脚。
    from bonsai_office.materials_clean import strip_for_prompt

    material = strip_for_prompt(material or "")
    raw_parts = [p.strip() for p in re.split(r"\n\s*\n|\n", material) if p.strip()]
    chunks: list[str] = []
    for part in raw_parts:
        if len(part) <= size:
            if len(part) >= floor:
                chunks.append(part)
            continue
        sentences = re.split(r"(?<=[。！？；])", part)
        buf = ""
        for sent in sentences:
            if not sent:
                continue
            if len(buf) + len(sent) > size and len(buf) >= floor:
                chunks.append(buf)
                buf = sent
            else:
                buf += sent
        if len(buf) >= floor:
            chunks.append(buf)
    return chunks


#: 模型偶尔会在 JSON 外面包一层 ```json 代码块。
_FENCE_RE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")

#: 裸年份（四位数、无「年」、无其它字符）。见 `_table_block_or_none` 里的说明。
_BARE_YEAR_RE = re.compile(r"(?:19|20)\d{2}")


#: 表格页提示词。与正文页同一个禁令集：无阿拉伯数字、无判据元语言。
TABLE_PROMPT_TMPL = """<|im_start|>user
下面是一份材料原文。请为汇报演示写一页表格页。

要求：
- 先给这一页写一个具体的小标题；
- 再给出一张表格：表头写成若干列名，然后写四到六行数据（行数不能少）；
- 表格里的数字只能来自材料原文，照原文的写法抄，不要自己计算，也不要编造；
- 单元格要短，不要写整句话；每一格都要有内容，不要留空；
- 年份要连同「年」字一起写（写「2019年」而不是「2019」），金额要连同单位一起写。

只输出一个 JSON 对象，形状如下（值换成你写的内容）：
{{"title": "小标题", "header": ["列名一", "列名二"], "rows": [["值一", "值二"], ["值三", "值四"]]}}

材料原文：
{material}
<|im_end|>
<|im_start|>assistant
<|thought_end|>
"""


def build_table_prompt(*, material: str) -> str:
    """拼「写一页表格」的提示词。"""
    # ★W1：表格页 prompt 同样只看清洗后的材料。
    from bonsai_office.materials_clean import strip_for_prompt

    return TABLE_PROMPT_TMPL.format(material=strip_for_prompt(material or "")[:6000])


def parse_table_candidate(text: str) -> dict[str, Any] | None:
    """解析表格页候选（JSON 对象）。形状不对返回 `None`。"""
    raw = _FENCE_RE.sub("", (text or "").strip())
    if not raw.startswith("{"):
        return None
    try:
        obj = json.loads(raw)
    except Exception:  # noqa: BLE001 —— 形状不合就是不可用，不猜
        return None
    if not isinstance(obj, Mapping):
        return None
    header = obj.get("header")
    rows = obj.get("rows")
    if not isinstance(header, Sequence) or isinstance(header, str):
        return None
    if not isinstance(rows, Sequence) or isinstance(rows, str):
        return None
    return {"title": str(obj.get("title") or "").strip(), "header": list(header), "rows": list(rows)}


#: docx 表格节的提示词。与 `TABLE_PROMPT_TMPL`（pptx 表格页）**同一套判据**，
#: 区别只在措辞：这边产出的是书面报告里的一节，不是演示页，故不提"页"。
#: 同样遵守 R-406：提示词里不出现阿拉伯数字，也不出现门禁的元语言。
DOCX_TABLE_PROMPT_TMPL = """<|im_start|>user
下面是一份材料原文。请为一份书面报告补写一小节「主要指标」，其中只有一张两列的表格。

要求：
- 先给这一节写一个小标题，不超过十五个字；
- 表头固定两列：第一列叫「指标」，写指标名称；第二列叫「数值」；
- 写三到六行数据；**材料里有几个能直接照抄的数就写几行**，宁可只写三行，
  也**绝不许**为了凑行数去计算、做差、求和或编造；
- 指标名称不超过十个字，不要把整句话塞进单元格；
- 数值照抄材料原文的数字与单位，不要自己计算，也不要编造；
- **一格只写一个数**：同一个指标有多个期次（如一季度/二季度/三季度）时**分成多行写**，
  每行一格；**绝不要**把几个数字用逗号或顿号串在同一个格子里
  （`64,156` 会被读成一个新数字，含义就变了）；
- 数字前面**不要加** `+`、`约`、`~` 等符号，照抄原样即可；
- **每一格的数值必须能在材料原文里一字不差地找到**（含单位）；找不到的整行不要写；
- 年份要连同「年」字一起写（只写四位数字不算年份），金额要连同单位一起写；
- 提示里的这些要求**不是**可以抄进表格的内容，表格里只准出现材料原文的数字。

只输出一个 JSON 对象，形状如下（值换成你写的内容）：
{{"title": "小标题", "header": ["指标", "数值"], "rows": [["指标名一", "值一"], ["指标名二", "值二"]]}}

材料原文：
{material}
<|im_end|>
<|im_start|>assistant
<|thought_end|>
"""


def build_docx_table_prompt(*, material: str) -> str:
    """拼「补一节表格」的提示词（只看清洗后的材料，与 `build_table_prompt` 同口径）。"""
    from bonsai_office.materials_clean import strip_for_prompt

    return DOCX_TABLE_PROMPT_TMPL.format(material=strip_for_prompt(material or "")[:6000])


#: 末节是这些词开头时，表格**插在它之前** —— 请求里的"最后一节合计/结论"
#: 是**位置语义**，把表格追加到末尾会把它顶掉，反而制造一处新失败。
_DOCX_TAIL_HEADING_RE = re.compile(
    r"^[\s（(]*[一二三四五六七八九十0-9]+[、.．)）]?\s*"
    r"(合计|总计|小计|结论|总结|结语|展望|下一步|附)"
)


def _docx_block_text(block: Mapping[str, Any]) -> str:
    """块的可比对文本（用于"与已有内容雷同"的预筛）。"""
    parts = [str(block.get("text") or ""), str(block.get("title") or "")]
    parts.extend(str(x) for x in (block.get("items") or []) if str(x).strip())
    for row in block.get("rows") or []:
        if isinstance(row, (list, tuple)):
            parts.extend(str(c) for c in row)
    if isinstance(block.get("header"), (list, tuple)):
        parts.extend(str(c) for c in block["header"])
    return "\n".join(p for p in parts if p.strip())


def _normalize_docx_candidate(parsed: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    """把模型给的表格候选**收成规整形状**，只做取舍、不改写任何一格文字。

    实测（idx 1，CUDA）：模型会给出七列、其中五列全空、行也长短不齐的表
    （`{"header": ["序号", "特点一", …七列], "rows": [["1", "长句", "", "", …]]}`）。
    这是"形状不合"，不是"内容虚构" —— 直接整张丢掉等于让这一节永远补不上。
    故在这里做三件确定性的事：

      1. 丢掉**整行全空**的行；
      2. 去掉每行**尾部的空单元格**（空格不是内容）；
      3. 表头比数据实际宽度更宽 ⇒ 只保留**有数据的前 w 列**（w = 最宽的行）。

    仍然不一致（某行真的比表头还宽、或有的行更短）⇒ 原样返回，交给
    `_table_block_or_none` 拒掉并重试 —— 那种不一致说明模型没按两列写。
    """
    if not parsed:
        return parsed
    header = [str(c).strip() for c in parsed.get("header") or []]
    rows: list[list[str]] = []
    for row in parsed.get("rows") or []:
        cells = [str(c).strip() for c in (row or [])]
        while cells and not cells[-1]:
            cells.pop()
        if cells:
            rows.append(cells)
    if not rows or not header:
        return parsed
    width = max(len(row) for row in rows)
    if len(header) > width:
        header = header[:width]
    return {"title": parsed.get("title"), "header": header, "rows": rows}


#: 一格里有多个数字被逗号/顿号/斜杠串起来 ⇒ 这不是「一个值」，是「几个值捏在一起」。
#: 实测（job 20261114-005632）：材料写「培训人次 38 / 64 / 156」（三季各一），
#: 模型写成 `+64,156` —— 读者会读成「六万四千一百五十六」，**数字的含义被改写**。
_MERGED_NUMBERS_RE = re.compile(r"\d[\d.]*\s*[,，、/／]\s*\d")
#: 数字前的正号：模型拿它当「累计」标记，却会让 `arithmetic` 的疑似算式信号
#: （`_SUSPECT_PLUS_RE`，能跨表格行边界命中「12.6\n内训场次\t+2」）触发 fail-closed
#: ⇒ 整份产物从「全部通过」变成 not_checked，deliverable=false。
_LEADING_PLUS_RE = re.compile(r"^\s*[+＋]")


def _cell_looks_merged(cell: str) -> bool:
    """这一格是不是「把几个数捏成一个」（含义被改写，不能算照抄）。"""
    text = (cell or "").strip()
    if not text:
        return False
    return bool(_MERGED_NUMBERS_RE.search(text) or _LEADING_PLUS_RE.match(text))


def _drop_merged_rows(table: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """丢掉**数值列里把多个数捏在一起**的行；返回 (新表, 被丢的格子原文)。

    纪律：仍然只做**整行取舍**，绝不改写单元格文字（与 `_table_block_or_none` 同一条）。
    丢光就交给上层判「这张表不要」，换下一轮。
    """
    kept: list[list[str]] = []
    dropped: list[str] = []
    for row in table.get("rows") or []:
        cells = [str(c) for c in row]
        value_cell = cells[-1] if cells else ""
        if _cell_looks_merged(value_cell):
            dropped.append(value_cell.strip())
            continue
        kept.append(cells)
    return {"header": list(table.get("header") or []), "rows": kept}, dropped


def _docx_table_insert_index(blocks: Sequence[Mapping[str, Any]]) -> int:
    """表格节的插入位置：默认末尾；末节是合计/结论类则插在它**之前**。"""
    last_heading = None
    for i, block in enumerate(blocks):
        if block.get("type") == "heading":
            last_heading = i
    if last_heading is None:
        return len(blocks)
    text = str(blocks[last_heading].get("text") or "").strip()
    if _DOCX_TAIL_HEADING_RE.match(text):
        return last_heading
    return len(blocks)


def add_docx_table_section(
    item: Mapping[str, Any],
    *,
    generate_fn: Callable[[str, int], str],
    material: str,
    max_rounds: int = 2,
    hi: int = 210,
    fact_material: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """**请求要表格、产物却没有 table 块**时，补一节 `heading` + `table`（KI-7）。

    为什么必须走"生成侧补写"而不是改提示词：`model/prompt.py` 的 R-6/R-20
    记录过两次实测 —— 把表格写成**硬性要求**，模型会**整块丢掉表格**；
    骨架里本来就有 `table` 块，模型照样不抄。这是**内容正确性**的边界，
    提示词管不到，只能在产物成型前由宿主补一**节**，再由门禁原样裁决。

    纪律（与 pptx 的 `expand_deck(want_table=True)` 逐条对齐）：

      1. **不改门禁判据**：补完照跑同一套门禁，`real_table` 自己判；
      2. **不得新增数字**：单元格逐个比对 `numbers_in(material) | numbers_in(item)`，
         多一个数字就整张表不要（`_table_block_or_none` 的既有判据）；
      3. **不改写单元格**：只做整行/整列取舍，留下的字**原样**；
      4. 已有 `table` 块 ⇒ 直接返回原对象（`enabled=False`），不做第二次；
      5. **补出来的这一节必须自证可溯源**（AC-17.1）：用门禁**同一个** `_facts_in`
         判一次，命不中材料里的数字 / 专名 / ≥12 字共享片段就不要 —— 否则
         "补上了表格"会把 `content_amount` 从 pass 变成 fail（实测 idx 56：
         表格全是「政府网站」这类短名，字数达标但无可溯源事实）⇒ 净收益为负。
         `fact_material` 传**未清洗**原文（门禁口径）；缺省退回 `material`。

    返回 `(新 item, stats)`；`stats` 的每次拒绝原因都可读，由 dispatch 落进 run.log。
    """
    doc: dict[str, Any] = json.loads(json.dumps(item))
    blocks: list[dict[str, Any]] = [
        b for b in (doc.get("blocks") or []) if isinstance(b, Mapping)
    ]
    stats: dict[str, Any] = {
        "enabled": True, "table_added": False, "rounds": 0, "rejected": [],
    }

    if any(b.get("type") == "table" for b in blocks):
        stats.update({"enabled": False, "why": "产物已有 table 块"})
        return item, stats
    if not material.strip():
        stats.update({"enabled": False, "why": "材料为空"})
        return item, stats

    allowed_numbers = numbers_in(material) | numbers_in(json.dumps(doc, ensure_ascii=False))
    existing_titles = [
        str(b.get("text") or "") for b in blocks if b.get("type") == "heading"
    ]
    existing_texts = [_docx_block_text(b) for b in blocks]

    for round_index in range(max(1, int(max_rounds))):
        stats["rounds"] = round_index + 1
        try:
            raw = generate_fn(build_docx_table_prompt(material=material), token_budget(hi))
        except Exception as exc:  # noqa: BLE001 —— 补表是增强失败，不是产物失败
            stats["error"] = f"{type(exc).__name__}: {exc}"[:160]
            break
        candidate = _normalize_docx_candidate(parse_table_candidate(raw))
        # ★顺序要紧：先丢掉「把几个数捏成一格」的行，再交给形状/数字校验。
        #   反过来的话，`+64,156` 会把 64 与 156 当成两个独立数字、把带 + 的格子
        #   送进算术信号，整张表被判「新增数字」而永远补不上（实测 job ...005632）。
        if candidate:
            cleaned, merged = _drop_merged_rows(
                {"header": candidate.get("header") or [],
                 "rows": candidate.get("rows") or []}
            )
            if merged:
                stats.setdefault("dropped_merged_cells", []).extend(merged)
            candidate = {"title": candidate.get("title"),
                         "header": cleaned["header"], "rows": cleaned["rows"]}
            if not cleaned["rows"]:
                stats["rejected"].append(
                    "数值列把多个数捏在一格（如 " + "、".join(merged[:3]) + "），整表不要"
                )
                continue
        slide, why = _table_block_or_none(
            candidate,
            allowed_numbers=allowed_numbers,
            existing_titles=existing_titles,
            existing_texts=existing_texts,
        )
        if slide is None:
            stats["rejected"].append(why)
            continue
        title = str(slide["title"])
        table = slide["table"]
        # ★这一节必须真的是「指标 / 数值」表，而且数值可溯源。
        #
        #   两条实测反例（/data/ki7d-r7-6，CUDA）：
        #     · idx 56：`[[地方统计机构, 官方网站], [国家统计局, 数据发布库]]`
        #       —— 第二列是**文字**，不是数值；这样的表读者拿不到任何数字。
        #     · idx 74：`[[营业收入, 0.00亿], …]` —— 三行全写 0.00，材料里没有这个数。
        #   两者都能过 `real_table`（有 `<w:tbl>` 就算真表格），但**不是**请求要的东西。
        #   故判据收在**数值列**上：数值格必须含数字，且至少一格能与材料逐字对上
        #   （`_facts_in` 是门禁 `content_amount` 的同一份实现，AC-17.1 口径）。
        _value_cells = [
            str(row[-1]) for row in table["rows"] if len(row) >= 2
        ]
        _numeric = [c for c in _value_cells if any(ch.isdigit() for ch in c)]
        if _numeric:
            # 有数字就必须**可溯源**（AC-17.1，门禁同一份 `_facts_in`）。
            # 反例 idx 74：三行全写 `0.00亿`，材料里没有这个数 —— 那是编的。
            if not _facts_in("\n".join(_numeric),
                             fact_material if fact_material is not None else material):
                stats["rejected"].append(
                    "该节无可溯源事实（AC-17.1：数值列没有能与材料逐字对上的数字）"
                )
                continue
        else:
            # 第二列一个数字都没有 ⇒ 这不是「指标/数值」表，而是「项目/说明」表。
            #   实测 idx 56 给出 `[[地方统计机构, 官方网站], …]`，表头却写着「数值」——
            #   内容不算错，**表头是假的**。改表头（不是改单元格）让表格如实说话，
            #   比整张丢掉更能兑现请求里的「该有的表格要有」。
            header = list(table["header"])
            if len(header) >= 2:
                header[-1] = "说明"
                table = {"header": header, "rows": table["rows"]}
                stats["relabelled"] = True
        section = [
            {"type": "heading", "text": title, "level": 1},
            {
                "type": "table",
                "header": list(table["header"]),
                "rows": [list(row) for row in table["rows"]],
            },
        ]
        at = _docx_table_insert_index(blocks)
        blocks[at:at] = section
        doc["blocks"] = blocks
        stats.update({
            "table_added": True,
            "title": title,
            "rows": len(table["rows"]),
            "columns": len(table["header"]),
            "insert_index": at,
        })
        return doc, stats

    return item, stats


def parse_candidate(text: str, *, material: str = "") -> tuple[str, list[str]]:
    """把模型输出解析成 `(标题, 正文行)`。

    优先按 JSON 对象解析（提示词要求的形状）；解析不出来就退回
    `topup._parse_lines` 的思路：第一行当标题，其余当正文 —— 2B 模型
    经常不守 JSON 形状，硬要求 JSON 会把可用产出整条丢掉。
    """
    raw = _FENCE_RE.sub("", (text or "").strip())
    if not raw:
        return "", []
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
        except Exception:  # noqa: BLE001 —— 形状不合就退回到逐行解析
            obj = None
        if isinstance(obj, Mapping):
            title = str(obj.get("title") or "").strip()
            body = obj.get("bullets") or obj.get("paragraph") or obj.get("lines") or []
            if isinstance(body, str):
                body = [body]
            if isinstance(body, Sequence):
                lines = [str(x).strip() for x in body if str(x).strip()]
                if title or lines:
                    return _normalized(title, lines, material)
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if not lines:
        return "", []
    # 首行常写成 `标题：xxx` / `# xxx` / `一、xxx`
    head = re.sub(r"^(?:#+\s*|标题[:：]\s*|[一二三四五六七八九十]+、\s*)", "", lines[0]).strip()
    return _normalized(head, lines[1:], material)


def _normalized(title: str, lines: list[str], material: str) -> tuple[str, list[str]]:
    """去掉提纲标记（SPEC 009 §5.5：**先规范化再测量**）。

    补页文本是模型文本，与正文同源同风险。`_parse_lines()` 只挡得住**行首**
    的「第X段：」，挡不住句中/拼接后可见的形态（§1.2 的 4 处就是这样漏的）。
    这里用与门禁同一份判据整条清理；材料里原样出现的法条式「第一条：」不删。
    """
    clean_title = strip_outline_markers(title, materials_text=material)
    clean_lines = [
        cleaned
        for cleaned in (
            strip_outline_markers(line, materials_text=material) for line in lines
        )
        if cleaned.strip()
    ]
    return clean_title, clean_lines


def _content_blocks(blocks: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [
        b for b in blocks
        if isinstance(b, Mapping) and str(b.get("slide_kind") or "content") not in EXEMPT_KINDS
    ]


def _block_text(block: Mapping[str, Any]) -> str:
    parts = [str(block.get("title") or "")]
    para = block.get("paragraph")
    if isinstance(para, str) and para.strip():
        parts.append(para)
    for item in block.get("bullets") or []:
        if isinstance(item, str) and item.strip():
            parts.append(item)
    return "\n".join(parts)


def _title_repeated(title: str, existing: Sequence[str]) -> bool:
    """标题是否与已有页**重复**（逐字相同，或 3-gram 重合 ≥ 0.9）。

    ⚠️ 阈值不能取 0.6：中文小标题普遍只有 5–10 字，3-gram 本来就少，
    「规模增长分析」与「规模增长情况」会算到 0.6+，但它们**不是重复页**。
    实测（idx 62/80/142/172）0.6 会把每一页新标题都判重复 ⇒ 补页全灭。
    「页与页是否雷同」由 `repeated_slide`（整页 token Jaccard ≥ 0.80）裁决，
    这里只挡"标题一模一样"这种确定性重复。
    """
    for old in existing:
        if not old.strip():
            continue
        if title == old:
            return True
        if _overlap(title, old) >= 0.9:
            return True
    return False


#: 只有这些符号的单元格 = "没有值"（占位判据「单独成格的破折号」会拒整份产物）。
_EMPTY_CELL_CHARS = "—-–－/／"


def _cell_text(cell: Any) -> str:
    """单元格规范化：去空白；**纯破折号/斜杠视为空**（模型用它表示"没有这一项"）。

    ★为什么必须在这里挡（idx 62 实测）：模型在表格里用 `—` 表示缺值，
    `placeholder_text` 的「单独成格的破折号」是**位置判据**（不是词表），
    会把它判成占位 ⇒ 整份产物拒交（该条其余三项全 pass）。
    把 `—` 当空之后，这一行自然落进"不完整的行 ⇒ 整行不要"，
    **既不编造也不留占位**。
    """
    text = str(cell or "").strip()
    if text and all(ch in _EMPTY_CELL_CHARS or ch.isspace() for ch in text):
        return ""
    return text


def _table_block_or_none(
    parsed: Mapping[str, Any] | None,
    *,
    allowed_numbers: set[str],
    existing_titles: Sequence[str],
    existing_texts: Sequence[str],
) -> tuple[dict[str, Any] | None, str]:
    """校验表格页候选；不合格返回 `(None, 原因)`。

    ⚠️ **不改写任何单元格**：宿主只做**取舍**（删整行/整列），留下的每一格
    文字一律原样。改写单元格等于我替它写内容（与 `fit_bullets` 不截断同一条纪律）。

    处理顺序（每一步都在真环境里对应一个实测缺陷）：

    1. **整行全空**：模型多打的尾行 ⇒ 去掉（否则"存在空单元格"退掉整页，
       idx 59 两轮都是这个原因 ⇒ `real_table` 永远补不上）。
    2. **覆盖不足一半的列**：模型自己没打算填的列（5 列里 2 列各只有 1 格有值）
       ⇒ 整列剪掉。
    3. **仍带空格的行**：这一行本身不完整 ⇒ 整行不要（**不是**把格子填掉）。
    4. **完全重复的行**：`repeated_slide` 有页内判据（同一页 ≥20 字完全重复），
       表格行会被逐行读成段落 ⇒ 只去逐字相同的行。
    5. **裸年份单元格**（`2019` 单独一格）：`provenance` 的日期豁免认的是带「年」
       的形态，孤立四位数会被读成数据值 ⇒ 这一页重写（idx 190 实测 4 个数字无出处）。
    """
    if not parsed:
        return None, "表格页形状不可解析"
    title = str(parsed.get("title") or "")
    header = [str(c).strip() for c in parsed.get("header") or []]
    rows = [[_cell_text(c) for c in row] for row in parsed.get("rows") or []]
    if not title or len(title) > MAX_TITLE_CHARS:
        return None, "标题缺失或过长"
    if _title_repeated(title, existing_titles):
        return None, "标题与已有页重复"
    if len(header) < 2:
        return None, f"表头列数不足（{len(header)}）"
    for row in rows:
        if len(row) != len(header):
            return None, "数据行与表头列数不一致"

    # 1) 整行全空 = 排版噪声
    rows = [row for row in rows if any(row)]
    if not rows:
        return None, "表格没有任何数据行"

    # 2) 覆盖不足一半的列剪掉（列内每一格文字原样保留）
    floor = max(2, (len(rows) + 1) // 2)
    keep_cols = [
        i for i in range(len(header))
        if sum(1 for row in rows if row[i]) >= floor
    ]
    if len(keep_cols) < 2:
        # 没有两列是"基本填满"的：这一张表本身就撑不起一个表头，重写
        return None, f"只有 {len(keep_cols)} 列的数据是完整的（至少需要两列）"
    if len(keep_cols) < len(header):
        header = [header[i] for i in keep_cols]
        rows = [[row[i] for i in keep_cols] for row in rows]

    # 3) 仍带空格的行整行不要
    complete = [row for row in rows if all(row)]
    dropped_rows = len(rows) - len(complete)
    rows = complete
    if len(rows) < 2:
        return None, f"数据行不足（去掉不完整的行后 {len(rows)}）"

    # 3') 跨行重复的**长单元格**（≥20 字）也去掉：`repeated_slide` 的页内判据把
    #     每个单元格都当一段，两个单元格字面相同（≥20 字）就命中。
    seen_cells: set[str] = set()
    deduped_rows: list[list[str]] = []
    dropped_cells = 0
    for row in rows:
        keep = True
        for cell in row:
            norm = "".join(ch.lower() for ch in cell if ch.isalnum())
            if len(norm) >= 20 and norm in seen_cells:
                keep = False
                dropped_cells += 1
                break
        if keep:
            for cell in row:
                norm = "".join(ch.lower() for ch in cell if ch.isalnum())
                if len(norm) >= 20:
                    seen_cells.add(norm)
            deduped_rows.append(row)
    rows = deduped_rows
    if len(rows) < 2:
        return None, f"数据行不足（去掉重复单元格的行后 {len(rows)}）"

    # 4) 完全重复的行
    deduped: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()
    for row in rows:
        key = tuple(row)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)
    dropped_dup = len(rows) - len(deduped)
    rows = deduped
    if len(rows) < 2:
        return None, f"数据行不足（去掉重复行后 {len(rows)}）"

    # 5) 裸年份
    bare_years = [
        cell for row in rows for cell in row if _BARE_YEAR_RE.fullmatch(cell)
    ]
    if bare_years:
        return None, f"裸年份单元格（{bare_years[0]}，应写成「{bare_years[0]}年」）"

    body_text = " ".join([title, *header, *(cell for row in rows for cell in row)])
    if looks_like_prompt_echo(body_text):
        return None, "抄了提示词的元语言"
    if looks_like_self_reference(body_text):
        return None, "自指元话语"
    marks = find_markers(body_text)
    if marks:
        return None, f"占位标记：{marks[0]}"
    extra = numbers_in(body_text) - allowed_numbers
    if extra:
        return None, f"新增数字：{sorted(extra)[:3]}"
    worst = max((_overlap(body_text, t) for t in existing_texts), default=0.0)
    if worst >= CROSS_PAGE_RATIO:
        return None, f"与已有页雷同（{worst:.2f}）"

    notes = []
    if dropped_rows:
        notes.append(f"去掉 {dropped_rows} 行不完整")
    if dropped_cells:
        notes.append(f"去掉 {dropped_cells} 行重复单元格")
    if dropped_dup:
        notes.append(f"去掉 {dropped_dup} 行重复")
    note = f"（{'; '.join(notes)}）" if notes else ""
    return {
        "type": "slide",
        "slide_kind": "table",
        "title": title,
        "table": {"header": header, "rows": rows},
    }, note


def _pick_chunk(
    chunks: Sequence[str], state: dict[str, int], existing_texts: Sequence[str]
) -> str | None:
    """挑一段**还没被现有正文覆盖**的材料；都覆盖了就按顺序轮转。

    覆盖判据用 `topup._overlap`（字符 3-gram Jaccard）与同一个 `CROSS_PAGE_RATIO`
    阈值 —— 已有一页与这段材料重合到"雷同"的程度，说明这段讲过了。
    """
    if not chunks:
        return None
    start = int(state.get("next", 0))
    for offset in range(len(chunks)):
        idx = (start + offset) % len(chunks)
        chunk = chunks[idx]
        if max((_overlap(chunk, t) for t in existing_texts), default=0.0) < CROSS_PAGE_RATIO:
            state["next"] = idx + 1
            return chunk
    chunk = chunks[start % len(chunks)]
    state["next"] = start + 1
    return chunk


def expand_deck(
    item: Mapping[str, Any],
    *,
    generate_fn: Callable[[str, int], str],
    material: str,
    min_content_pages: int,
    max_content_pages: int | None = None,
    lo: int = 120,
    hi: int = 210,
    max_rounds: int = 2,
    max_new: int = 10,
    target: int = EXPAND_TARGET,
    want_table: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """给 deck 补**新内容页**，直到内容页数达到 `min_content_pages`。

    返回 `(新 item, stats)`。`stats` 里的每条拒绝原因都是可读的，
    由 dispatch 落进 `run.log`（诊断必须能从日志读出来，R-407）。
    """
    deck: dict[str, Any] = json.loads(json.dumps(item))   # 深拷贝，不改入参
    blocks: list[dict[str, Any]] = [
        b for b in (deck.get("blocks") or []) if isinstance(b, Mapping)
    ]
    stats: dict[str, Any] = {
        "enabled": True,
        "requested": 0, "added": 0, "rejected": 0,
        "content_before": 0, "content_after": 0,
        "records": [],
    }

    content = _content_blocks(blocks)
    stats["content_before"] = len(content)
    need = max(int(min_content_pages) - len(content), 0)
    if max_content_pages is not None:
        room = max(int(max_content_pages) - len(content), 0)
        need = min(need, room)
    need = min(need, max(int(max_new), 0))
    stats["requested"] = need
    if not material.strip():
        stats["content_after"] = len(content)
        return deck, stats
    if need <= 0 and not want_table:
        stats["content_after"] = len(content)
        return deck, stats

    allowed_numbers = numbers_in(material) | numbers_in(json.dumps(deck, ensure_ascii=False))
    existing_texts = [_block_text(b) for b in content]
    existing_titles = [str(b.get("title") or "") for b in blocks]
    # 材料切块：用来给每一页指定"还没讲到的一段"，避免模型反复写同一个题目。
    chunks = material_chunks(material)
    chunk_state = {"next": 0}

    # ---- 表格页（请求要表格时）------------------------------------------
    # `real_table` 判的是"真表格对象"，纯文字页永远补不上这一项。
    # 实测 idx 80：补了正文页 ⇒ `content_amount` 过了，`real_table` 仍 fail。
    has_table_block = any(isinstance(b.get("table"), Mapping) for b in blocks)
    stats["table_added"] = False
    if want_table and not has_table_block and (max_content_pages is None or need > 0):
        for _round in range(max_rounds):
            try:
                raw = generate_fn(build_table_prompt(material=material), token_budget(hi))
            except Exception as exc:  # noqa: BLE001
                stats["table_error"] = f"{type(exc).__name__}: {exc}"[:120]
                break
            block, why = _table_block_or_none(
                parse_table_candidate(raw),
                allowed_numbers=allowed_numbers,
                existing_titles=existing_titles,
                existing_texts=existing_texts,
            )
            if block is not None:
                blocks.append(block)
                existing_texts.append(_block_text(block))
                existing_titles.append(str(block["title"]))
                stats["table_added"] = True
                stats["table_title"] = block["title"]
                if why:
                    stats["table_note"] = why
                content = _content_blocks(blocks)
                need = max(need - 1, 0)
                break
            stats["table_rejected"] = why

    for _slot in range(need):
        candidate: dict[str, Any] | None = None
        record: dict[str, Any] = {"rounds": 0}
        for _round in range(max_rounds):
            stats["rounds_used"] = int(stats.get("rounds_used", 0)) + 1
            record["rounds"] = int(record["rounds"]) + 1
            # 四段 × 七十（再一轮八十五）：三段常被"截断尾条"吃到不足 120
            # （实测 idx 142/172：取 2/3 条 ⇒ 79 字 / 取 3/3 条 ⇒ 116 字）。
            # 产出多由 `fit_bullets` 按整条取舍，不会溢出 —— 宁可多要，不要不够。
            focus = _pick_chunk(chunks, chunk_state, existing_texts)
            prompt = build_expand_prompt(
                existing_titles=existing_titles, material=material,
                n_lines=4, per_line=70 if _round == 0 else 85,
                focus=focus,
            )
            try:
                raw = generate_fn(prompt, token_budget(hi))
            except Exception as exc:  # noqa: BLE001 —— 生成失败是增强失败，不是产物失败
                record["error"] = f"{type(exc).__name__}: {exc}"[:120]
                break
            title, lines = parse_candidate(raw, material=material)
            # 每一轮的拒绝原因都留痕：只留最后一轮会让"这一页为什么没成"
            # 变成一个读不出来的问题（第一轮可能已经指出真正的原因）。
            def _reject(why: str) -> None:
                record["rejected"] = why
                record.setdefault("tried", []).append(why)

            if not title or not lines:
                _reject("空产出或形状不可解析")
                continue
            if looks_like_prompt_echo("\n".join([title, *lines])):
                _reject("抄了提示词的元语言")
                continue
            if _title_repeated(title, existing_titles):
                _reject("标题与已有页重复")
                continue
            if len(title) > MAX_TITLE_CHARS:
                _reject(f"标题过长（{len(title)} 字）")
                continue
            picked, chars, note = fit_bullets(lines, lo, hi)
            if chars < lo:
                _reject(f"正文不足：{note}")
                continue
            body = "".join(picked) if picked else ""
            hit = looks_like_self_reference(body)
            if hit:
                _reject(f"自指元话语：{hit}")
                continue
            marks = find_markers(body) or find_markers(title)
            if marks:
                _reject(f"占位标记：{marks[0]}")
                continue
            extra = numbers_in(title + body) - allowed_numbers
            if extra:
                _reject(f"新增数字：{sorted(extra)[:3]}")
                continue
            worst = max((_overlap(body, t) for t in existing_texts), default=0.0)
            if worst >= CROSS_PAGE_RATIO:
                _reject(f"与已有页雷同（{worst:.2f} ≥ {CROSS_PAGE_RATIO}）")
                continue
            candidate = {
                "type": "slide",
                "slide_kind": "content",
                "title": title,
                "paragraph": body,
            }
            record["chars"] = chars
            record["note"] = note
            break

        if candidate is None:
            stats["rejected"] += 1
            stats["records"].append(record)
            continue
        blocks.append(candidate)          # 先追加，最后再统一挪到封底前
        content = _content_blocks(blocks)
        existing_texts.append(_block_text(candidate))
        existing_titles.append(str(candidate["title"]))
        stats["added"] += 1
        stats["records"].append(record)

    # 封底必须在最后一页：新页插在 closing 之前，保证"封底在末"这一版式事实。
    closing = [b for b in blocks if str(b.get("slide_kind") or "") == "closing"]
    if closing:
        body_blocks = [b for b in blocks if str(b.get("slide_kind") or "") != "closing"]
        blocks = body_blocks + closing
    deck["blocks"] = blocks
    stats["content_after"] = len(_content_blocks(blocks))
    return deck, stats
