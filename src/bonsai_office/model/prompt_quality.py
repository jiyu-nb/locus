"""提示词里的**质量附加要求**（纯文本，无上层依赖）。

## 为什么单独一个模块

这段文字原先只存在于 `scripts/collect_sample.py` —— 也就是说，
**训练标签是在带它的提示词下生成的，而推理时没有它**。属于 R-211 同族漂移。

把它放进 `model/` 是因为它**只是文本**：不依赖 planner、不依赖数字表、
不依赖任何上层模块。`model/runtime.py` 可以直接用它追加，
而需要 planner + numbers 的**构建器**放在 `orchestration/prompt_build.py`
（分层禁令：`model/` 不得 import `orchestration/`）。
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from bonsai_office.config import PROMPT_CONTENT_CHARS

__all__ = [
    "MAX_SLOTS",
    "QUALITY_ADDENDUM",
    "KIND_EXTENT",
    "KIND_TABLE",
    "append_quality_addendum",
    "request_total_section",
    "TOTAL_REQUEST_KEY",
    "page_count_from_entries",
]

#: 提示词里最多带多少个数字槽位。
#:
#: ★R-213 实测：素材数字数 p90=870、max=21970。给教师塞 500+ 个槽位会让它
#: 把每页都填满数字 ⇒ `render_readback=fail`（页面溢出，pptx 入库率仅 8%）。
#: 60 个足够覆盖"一张表 + 少量正文引用"的真实需要。
#:
#: ⚠️ 已知取舍：截断后模型若引用了表外数字，`provenance` 会判"无法溯源"
#: （表核对口径）。正确解法是让材料本身更聚焦，而不是无限放大表——
#: 见 `specs/002-prompt-unification/plan.md` 的后续项。
MAX_SLOTS = int(os.environ.get("BONSAI_MAX_SLOTS", "60"))

QUALITY_ADDENDUM = """
## 数据质量附加要求（本轮生成必须满足，否则整份作废）
1. **篇幅**：{extent}
2. **每个内容页/节的正文不少于 {min_chars} 字**（按汉字/字母/数字计，不含标点空白），必须是实质内容，不得用套话凑数。实测多数失败样本只差 1–5 个字，**请按目标写满**。
3. **{table_rule}**
4. **数字纪律（最容易失分，务必逐条照做）**：
   - 正文与表格里的数字，**只能照抄材料里逐字出现的数**，写成 `{{num:n1}}` 槽位；
   - **不要自己算**合计、占比、平均、差值 —— 你没有算对的保证；
     材料里若已有现成的合计数，直接照抄并引用它自己的槽位；
   - 只有在**材料给了分项、而请求明确要求合计**时，才用
     `{{calc:sum(n1,n2,n3),digits:2}}` 这种算式槽位，**不要**写算出来的结果。
4.1 表格与图表里的每个数值都必须能在材料里**逐字找到**，不得编造序列
   （实测：编造数字是 provenance 失败的主因，两份统计公报分别有 24 / 45 个表外数字）。
   ⚠️ 但**不要**因此把表格全删掉 —— 删掉后模型改用大段文字补足篇幅，
   反而撞上排版容量（`render_readback` 溢出 5/10，入库率掉到 0/10，实测）。
   正确做法：用材料里的指标做一张「指标 — 数值」两列表。
5. **图表硬规则**：`chart.series[].values` 必须是 **JSON 数字数组**（如 `[86.4, 72.6, 41.0]`），
   **不得写槽位字符串**（写 `"{{num:n16}}"` 会被契约直接拒绝）；
   每个 series 的 `values` **至少 3 个**，且个数必须与类别轴一致（2 个类别就 2 个值，不能 3 个）。
   图表里的数字同样**必须来自材料原文**。
6. **不得在正文里写任何算式**：像 `860+640`、`=SUM(A1:A5)`、`1,200×0.8` 这种写法
   会被质量门禁判为"疑似算式"并要求独立复算，写作方必须算对 —— 直接用材料里的结果数即可。
7. **表格里不得用破折号/斜杠占位**（`——`、`—`、`/`）：空着就少写一行，
   写不了就换个能写的列；"单独成格的破折号"会被占位符门禁按零容忍直接拒。
8. **数字照抄原样**：材料写 `1,234.5` 就写 `1,234.5`，不要改写成 `1234.5`；
   材料写 `86.4万元` 就保留单位，不要换算成 `864000`。
8.1 **指标值一律用槽位 `{{num:…}}` / `{{calc:…}}`**，不要手写数字；
   **次序、分点、泛指**用中文数字（写「三个方面」而不是「3个方面」，写「第一」而不是「第1」）。
   ⚠️ **本条第 8 条不冲突的前提**：第 8 条约束的是**槽位求值后的呈现**（`1,234.5` 原样保留，
   不改写、不换算），本条约束的是**你怎么写源文本**（写槽位，不写死数字）。
   ★R-271（外部审查 B-2）：旧文案写的是「正文与表格里**不得出现任何**裸阿拉伯数字」，
   与第 8 条「数字照抄原样」**正面冲突** —— 模型要么违反第 8 条、要么违反第 8.1 条。
   且当时 `provenance` 解析不了中文小数（`十四点三` 被读成 14.0），
   照第 8.1 条做反而**必然失分**。现在两处都已修（见 `provenance.parse_chinese_number`）。
9. 不得出现任何方括号占位符（如 `[姓名]`），不得复述用户请求原文。
10. 只输出 JSON 对象本身，不要任何解释性文字、不要代码围栏。
"""

#: ⚠️ **历史留痕（勿删）：这里曾有一条 `TOTAL_SECTION_CLAUSE`（第 11 条），
#: 把「最后一节必须是合计节、标题必须含合计、不得用结论代替」写进提示词末尾。
#: 2026-11-02 定向冒烟 7 条实测**更差**：idx 7 从 deliverable=True 掉到 False
#: （模型把「总结与展望」与「合计」合并成一节），72/60 正文出现「……」截断符，
#: 41 输出非法 JSON。⇒ 已撤回，合计节缺口改由宿主确定性兜底
#: （`bonsai_office/model/total_section.py`），提示词保持 a424228 逐字节不变。
#: **不要再把它加回提示词** —— 2B 对提示词尾部增重极敏感。

KIND_EXTENT = {
    # ★上下界都是**实测**来的（plan §15.24）：
    #   下界 = `config.PROMPT_CONTENT_CHARS`（150，**高于**门禁线 `MIN_CONTENT_CHARS`=120，
    #   留 30 字工程余量）；★R-277（审查 B-4）：此处曾写死「140 过不了内容门禁」，
    #   而门禁线其实是 120 ⇒ **三处提示词给了三个不同的数字**，模型只能猜。
    #   上界是**排版容量**——超过它就溢出页面，`render_readback` 会报
    #   "框超出页面 / 文本重叠"（统计公报类材料实测 7 处缺陷，全部是这一条）。
    "pptx": ("内容页（封面/封底之外）**至少 8 页**；"
             "每页正文 **{min_chars}–240 字**（少于 120 过不了内容门禁，多于 240 会溢出页面）；"
             "表格不超过 **6 列 × 8 行**"),
    "docx": "正文**至少 6 节**，每节都要有小标题与正文（每节 **{min_chars}–400 字**）",
    # chart 只有 1 个块，篇幅靠类目/系列数撑；`chart_data_points` 门禁要求足量数据点
    "chart": "**至少 6 个类目**；每个类目的数值必须能在材料里逐字找到；"
             "至少 1 个系列（多系列则每个系列类目数一致）",
    # xlsx 每个 table 块 → 一个工作表；非 table 块会被硬拒
    "xlsx": "**至少 2 张表**（每张表一个工作表）；每张表 header + **≥3 行**数据；"
            "只能有 table 块，不要写 heading/paragraph",
}

KIND_TABLE = {
    "pptx": "至少有一页是**带真表格**的页（`table` 字段要有 header 与 ≥2 行数据）",
    "docx": "至少要有一张**真表格**（`table` 字段要有 header 与 ≥2 行数据）",
    "chart": "图表必须是 `chart` 块，含 `chart_type`(bar/line/pie)、`categories`、`series`",
    "xlsx": "全部用 `table` 块（header + rows），不要混入其它块类型",
}


def _valid_page_count(page_count: Any) -> bool:
    """页数约束形状校验；不合法时保持 pptx 的默认篇幅文案（fail-closed）。"""
    return (
        isinstance(page_count, Mapping)
        and page_count.get("mode") in {"exact", "at_most", "at_least", "approximately"}
        and isinstance(page_count.get("value"), int)
        and not isinstance(page_count.get("value"), bool)
        and page_count["value"] > 0
    )


def page_count_from_entries(entries: Any) -> dict[str, Any] | None:
    """从清单条目的 ``constraints`` 中取第一个合法的 ``page_count``。

    这个 helper 放在 ``model/`` 而不是 ``orchestration/``，是为了让
    ``runtime.generate`` 也能在不 import planner 的前提下拿到同一份约束；
    ``prompt_build`` 则在 planner 生成的条目上调用它。两边使用同一提取规则，
    避免构建器与运行时各写一套而产生提示词漂移。
    """
    if isinstance(entries, Mapping):
        entries = [entries]
    if not entries or isinstance(entries, (str, bytes)):
        return None
    for entry in entries:
        if isinstance(entry, Mapping):
            constraints = entry.get("constraints")
        else:
            constraints = getattr(entry, "constraints", None)
        if not isinstance(constraints, Mapping):
            continue
        candidate = constraints.get("page_count")
        if _valid_page_count(candidate):
            return dict(candidate)
    return None


def _page_count_extent(page_count: Mapping[str, Any]) -> str:
    """把页数语义写成明确的生成指令；总数含封面/封底，与门禁回读口径一致。

    只写“不超过 N 页”会让模型把 N 页当成上限后只写 1 页（实测），所以同时给出
    正文页下限：总页数预算先扣掉最多 2 页封面/封底，剩余就是正文页目标。
    `at_most` 保留默认的 8 页正文上限，避免“最多 10 页”被误解成“只写 1 页”。
    """
    mode = str(page_count.get("mode"))
    value = int(page_count["value"])
    cover_pages = min(2, max(0, value - 1))
    content_pages = max(1, value - cover_pages)
    if mode == "exact":
        phrase = f"精确 {value} 页；封面/封底最多 {cover_pages} 页，计入总页数；正文至少 {content_pages} 页"
    elif mode == "at_most":
        # “最多 10 页”仍应写满 8 页正文（默认质量目标）；小页数才相应下调。
        content_pages = max(1, min(8, value - cover_pages))
        phrase = f"不超过 {value} 页；封面/封底最多 {cover_pages} 页，计入总页数；正文至少 {content_pages} 页"
    elif mode == "at_least":
        phrase = f"至少 {value} 页；封面/封底最多 {cover_pages} 页，计入总页数；正文至少 {content_pages} 页"
    else:
        tolerance = page_count.get("tolerance")
        if not isinstance(tolerance, int) or isinstance(tolerance, bool):
            tolerance = 1
        phrase = (f"约 {value} 页、允许 ±{tolerance} 页；封面/封底最多 {cover_pages} 页，"
                  f"计入总页数；正文至少 {content_pages} 页")
    return (
        "总页数必须满足请求中的页数约束（"
        + phrase
        + "）；"
        + f"每页正文 **{PROMPT_CONTENT_CHARS}–240 字**"
        + "（少于 120 过不了内容门禁，多于 240 会溢出页面）；"
        + "表格不超过 **6 列 × 8 行**"
    )


#: 请求要求「把各项金额加总」的**唯一**触发词。
#:
#: 真实池 199 条里只有 8 条命中（docx 5 / pptx 3），其余 191 条提示词逐字节不变。
#: 这个常量从 `model/prompt.py` 挪到这里，因为**生成侧条件说明**与
#: **质量附加要求第 11 条**必须用同一个判定 —— 两处各写一份就是 R-211 同族漂移。
TOTAL_REQUEST_KEY = "加总"


def request_total_section(request: str | None) -> bool:
    """用户请求是否**明确点名**「合计 / 加总」这一结构要素。

    ⚠️ 刻意只认 `加总` 一个字面词（与 8 条真实请求逐条核对过）：
    把「合计」「汇总」「总计」也算进来会**改变其余 191 条提示词**（请求里
    「合计产量」这类叙述性用词会误触发），整批输入就变了，历史臂无法归因。
    """
    return TOTAL_REQUEST_KEY in (request or "")


def append_quality_addendum(
    text: str,
    kind: str | None,
    *,
    page_count: Any = None,
) -> str:
    """把质量附加要求接到提示词尾部。`kind` 决定篇幅与表格规则。

    （2026-11-02：曾有一个 ``total_request`` 形参用于追加「合计节」条款，
    实测更差已撤回，见 `TOTAL_SECTION_CLAUSE` 处的历史留痕。）

    ``page_count`` 来自 planner 的 ``constraints.page_count``（或运行时清单条目），
    只对 pptx 生效。有明确页数约束时**不再**使用“至少 8 页”的默认文案，
    否则提示词会与用户的“最多/精确/约 N 页”直接冲突。
    """
    key = (kind or "docx").strip().lower()
    # ★R-277（审查 B-4）：字数目标从**唯一来源**注入。
    #   此前 `QUALITY_ADDENDUM` 写 120、`KIND_EXTENT` 的 pptx 写「少于 140 过不了门禁」、
    #   docx 写「140–400」—— 三处三个数字，模型只能猜。
    #   ⚠️ `KIND_EXTENT` 的字符串里也带 `{min_chars}`，故先对 extent 再做一次 format。
    if key == "pptx" and _valid_page_count(page_count):
        _extent = _page_count_extent(page_count)
    else:
        _extent = KIND_EXTENT.get(key, KIND_EXTENT["docx"]).format(
            min_chars=PROMPT_CONTENT_CHARS
        )
    return text + QUALITY_ADDENDUM.format(
        extent=_extent,
        table_rule=KIND_TABLE.get(key, KIND_TABLE["docx"]),
        min_chars=PROMPT_CONTENT_CHARS,
    )


# ===========================================================================
# ★R-224 · MiniCPM5-2B 的原生对话格式（训练 / 推理 / 评测必须一致）
# ===========================================================================
#
# MiniCPM5-2B 是**思考型对话模型**。同一个 docx 任务，喂法不同结果天差地别
# （2026-10-23 在 H100 上实测，基座模型、同一提示词、同一 grammar）：
#
# | 喂法                                   | 模型行为                                | docx 可构建 |
# |----------------------------------------|-----------------------------------------|------------|
# | 裸文本（本项目历史一直这么用）           | 当续写任务 → 复读提示词 / 段内无限循环    | **0/7**    |
# | 只加 `<|im_start|>` 对话格式            | 进入思考模式 → 英文推理数千 token 不落笔  | 0/5        |
# | 对话格式 + `<|thought_end|>`            | 跳过思考直接作答                          | **5/5**    |
#
# 用对格式后 1,586 token 自然收尾；旧格式要 4,800 token 还不能停。
# ⇒ 历史归因的「欠训练 / 容量不足 / 需要重复惩罚」全部是**误诊**。
CHAT_USER_OPEN = "<|im_start|>user\n"
CHAT_ASSISTANT_OPEN = "<|im_end|>\n<|im_start|>assistant\n<|thought_end|>"


def wrap_chat(text: str) -> str:
    """把纯提示词正文包成 MiniCPM5 自带的对话格式（含跳过思考的 thought_end）。"""
    return f"{CHAT_USER_OPEN}{text}{CHAT_ASSISTANT_OPEN}"
