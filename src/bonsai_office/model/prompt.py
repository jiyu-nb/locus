"""提示构造（T015）—— 把「请求 + 材料 + 清单」渲染成模型可用的中文提示。

## 设计依据：全部来自实测，不是凭空规定

本模块的每条禁令都对应一次**真实观测到的模型缺陷**
（`reports/quality/model-comparison.md`，10 任务 × 2 模型）：

| 实测缺陷 | 观测 | 本模块的对策 |
|---|---|---|
| **未填充的方括号模板** | 邮件类任务上 Bonsai 18 处、Ling 12 处：`[您的姓名]`、`[公司名称]`、`[插入链接]` | `RULE_NO_BRACKET_PLACEHOLDER` |
| **整段英文** | Bonsai 在 `email_apology` 输出 11 句英文，目标用户为中文办公场景 | `RULE_CHINESE_ONLY` |
| **编造信息** | Ling 编造电话 `XXX-XXXX-XXXX`；虚构收件人「张总」 | `RULE_NO_FABRICATION` |
| **指令回声** | FR-020 明令禁止（把用户要求原话写进正文） | `RULE_NO_ECHO` |
| **推理链泄漏** | Ling 的 GGUF 无内置 chat template，raw prompt 下 **10/10** 泄漏 `[Start thinking]` | `RULE_NO_THINKING` + runtime 强制施加模板 |

**为什么这几条必须写进提示词，而不是只靠门禁拦**：门禁是**事后**拦截
（拦下来该条目就 rejected，用户拿不到东西）。提示词是**事前**降低发生率。
两者都要有：提示词降低概率，门禁保证下限。旧项目的教训是只做前者或只做后者都不够。

## 与 schema 的防漂移

`OUTPUT_SKELETON` 里的 JSON 骨架在 **import 时就被 `schema.validate_model_output`
校验**。若有人改了契约而没改提示词（或反过来），本模块**当场导入失败** ——
而不是等模型吐出不合契约的 JSON 才在运行时发现。这是刻意的 fail-fast。

## 本模块不接触推理引擎

纯字符串拼装，无 I/O、无模型依赖，因此可以完全离线单测（宪法 6.4
「能被确定性代码完成的事不得交给模型」—— 提示拼装就是这种确定性的事）。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from bonsai_office.config import MIN_CONTENT_CHARS, PROMPT_CONTENT_CHARS
from bonsai_office.model import prompt_quality, schema

__all__ = [
    "PREAMBLE",
    "HARD_RULES",
    "RULE_CHINESE_ONLY",
    "RULE_NO_BRACKET_PLACEHOLDER",
    "RULE_NO_FABRICATION",
    "RULE_NO_ECHO",
    "RULE_NO_THINKING",
    "RULE_JSON_ONLY",
    "RULE_NUMBERS_VIA_SLOTS",
    "OUTPUT_SKELETON",
    "SKELETON_PAYLOADS",
    "request_total_section",
    "skeleton_for",
    "skeleton_kinds",
    "BLOCK_CATALOGUE",
    "KIND_BLOCK_GUIDE",
    "PromptTooLargeError",
    "render_prompt",
    "render_retry_prompt",
]

#: 角色设定。明确「只做内容生成」——版式由确定性代码决定（plan §2.2）。
PREAMBLE = (
    "你是中文办公文档内容生成器。你只负责生成**内容**（标题、段落、要点、表格数据、图表数据），"
    "不负责排版。全部输出必须是**一个 JSON 对象**。"
)

#: 单条硬性禁令的模板。所有禁令都必须**可被测试断言**（宪法 3.5）。
RULE_CHINESE_ONLY = (
    "语言：全文使用简体中文。禁止出现完整英文句子（`PPT`、`KPI`、`API` 等专有名词与缩写除外）。"
)
RULE_NO_BRACKET_PLACEHOLDER = (
    "禁止占位符：正文里**不得保留任何方括号占位符**，例如 `[您的姓名]`、`[公司名称]`、"
    "`[插入链接]`、`[具体日期]`。信息不足时，要么用已知信息写出具体内容，"
    "要么**整句省略**——绝不允许留下待填模板。"
)
RULE_NO_FABRICATION = (
    "禁止编造：不得虚构材料中没有的信息，包括人名、职位、公司名、电话、地址、邮箱、"
    "网址、日期与数字。材料没给的数字一律不得出现在正文中，也不得用 `XXX`、`某某` 之类代称顶替。"
)
RULE_NO_ECHO = (
    "禁止指令回声：不得把本提示词的内容抄进输出，也不得把用户的请求原文、"
    "「已知材料」「输出清单」等章节名或字段名当作正文内容。正文只写**面向读者的成品文字**。"
)
#: ⚠️ **历史留痕（勿删）：这里曾定义 `RULE_NO_SELF_REFERENCE` 并加进 `HARD_RULES`。**
#:
#: 2026-11-02 全量 199 实测（`/data/selfref-arm/full199`）**跌破 AC-4 下限**：
#: deliverable 119 → **109**（下限 111），T→F 16 条，其中
#: idx 2/40/42 是新 `arithmetic` 失败、29/36/45/101 是新 `content_amount` 失败 ——
#: 与元话语无关，纯粹是「提示词多一句话 ⇒ 整批生成漂移」。
#:
#: ⇒ **提示词层抑制已撤回**，改为只在门禁层抓（`gates/instruction_echo.py`
#: 判据 5）。代价是 3 篇原本可交付的产物（37/41/72）被判 fail —— 这是**诚实计账**：
#: 用户能直接看到「本报告数据取自材料文件m.txt」就是产品缺陷，不该算通过。
#:
#: **不要再把它加回 `HARD_RULES`** —— 零余量下改提示词 = 整批不可归因。
RULE_NO_THINKING = (
    "禁止输出推理过程：不得输出思考链、分析步骤或 `[Start thinking]`、`[/End thinking]`、"
    "`<think>` 之类的标记。直接给出最终 JSON。"
)
RULE_JSON_ONLY = (
    "输出格式：只输出那一个 JSON 对象本身。禁止输出任何解释、前言、后记、"
    "Markdown 代码块围栏（```），禁止在 JSON 前后添加任何字符。"
)

#: R-9：`table`/`chart` 幻灯片必须带引导正文（开发者裁定）。
#:
#: **为什么是「必须带正文」而不是「必须凑够 120 字」**：
#: `gates/content_amount.py` 对页面的正文长度有下限（`config.MIN_CONTENT_CHARS = 120`），
#: 豁免集**只有** `{cover, closing}`（`config.PAGE_KINDS_WITHOUT_CONTENT_MINIMUM`）。
#: 于是 `table`/`chart` 页会**必然**被 `content_amount` 门禁拒绝 ——
#: 除非模型主动补一段正文。这是一条**下游门禁的必然要求**，不是风格偏好。
#:
#: 措辞刻意落在**理由**上（数据来自哪里、口径是什么、结论是什么），
#: 而不是「写满 120 字」：直接给字数指标会诱导模型**灌水凑字**
#: （重复句、空话），而门禁 `gates/repetition.py`（`config.REPETITION_THRESHOLD = 0.80`）
#: 恰好在打击这类文本 —— 两条约束会互相打架。说清「为什么需要这段文字」，
#: 模型才可能写出既有实质又够长的内容。
RULE_TABLE_CHART_SLIDE_NEEDS_BODY = (
    "表格页与图表页必须带说明段落：`slide_kind` 为 `table` 或 `chart` 的幻灯片，"
    "必须在 `paragraph` 字段写一段完整正文，说明**这批数据的来源、统计口径与结论**"
    "（例如数据取自哪份材料、覆盖范围是什么、能看出什么）。"
    "原因：下游内容门禁要求每页有实质正文，表格页/图表页不在豁免之列；"
    "只放表格或图表而没有说明文字的页面会被直接判为内容不足。"
    "这段文字要写**有信息量的话**，不要为凑长度重复同一句或写空泛套话。"
)

#: 硬性禁令的**顺序即优先级**，会被逐条渲染进提示词。
HARD_RULES: tuple[str, ...] = (
    RULE_CHINESE_ONLY,
    RULE_NO_BRACKET_PLACEHOLDER,
    RULE_NO_FABRICATION,
    RULE_NO_ECHO,
    RULE_NO_THINKING,
    RULE_JSON_ONLY,
    RULE_TABLE_CHART_SLIDE_NEEDS_BODY,
)

#: 内容块目录（从 `schema.BLOCK_TYPES` 派生，**不手抄**，避免与契约漂移）。
BLOCK_CATALOGUE: tuple[str, ...] = schema.BLOCK_TYPES

#: `kind` → 该 kind 的条目**允许**使用的块类型。
#:
#: **为什么需要这张表**：契约本身只规定 `blocks` 是「内容块序列」，
#: 没有把块类型和 `kind` 绑起来 —— 但这不意味着随便配都行。
#: 实测就踩到了：让模型自由发挥时，它给 `kind=docx` 的条目塞了一个
#: `slide` 块，而 `artifacts/content.py:doc_from_item` 会**显式拒绝**
#: （`docx 条目第 5 个 block 是 'slide'，与产物类型不符`）—— 条目直接被拒。
#: 故在此**事前**告知模型，降低发生率；**事后**仍有产物层的显式校验兜底。
#:
#: 映射的**依据是产物层的实际接受规则**（读代码确认，不是推测）：
#:
#: * `pptx` → `slide`：`content.deck_from_item` 要求每个 block 都是 `slide`。
#: * `docx` → `heading`/`paragraph`/`bullets`/`table`/`chart`：
#:   `content.doc_from_item` 接受这五种，遇到 `slide` 直接抛 `ValueError`。
#: * `chart` → `chart`：`chart.render_svg` 要的是单一图表数据。
#: * `xlsx` → `table`：**推断**（宪法 3.2 标注）—— `xlsx_writer.py` 尚未交付
#:   （plan §4 列了它，`artifacts/` 下只有 `chart.py`/`content.py`/`pptx_writer.py`），
#:   故此处按「表格数据进表格产物」给指引；写入器落地后应复核本条。
KIND_BLOCK_GUIDE: dict[str, tuple[str, ...]] = {
    "pptx": ("slide",),
    "docx": ("heading", "paragraph", "bullets", "table", "chart"),
    "chart": ("chart",),
    "xlsx": ("table",),
}


def _build_skeleton(payload: Mapping[str, Any]) -> str:
    """渲染给模型看的 JSON 骨架。

    骨架用的是**契约本身接受**的实例（`_SKELETON_PAYLOADS` 里的各份），
    并在 import 时校验通过 —— 见模块 docstring「与 schema 的防漂移」。
    """
    return json.dumps(payload, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# 分 kind 的骨架（task-16 实测修复）
# ---------------------------------------------------------------------------
#
# ## 为什么必须按 kind 分派（这是实测出来的，不是设计洁癖）
#
# 首版只有**一份** docx 味的骨架，把六种块**全列了一遍**当 few-shot 示范。
# 于是 `kind_hint="pptx"` 时，提示词里虽然有一句文字说「`kind` = 'pptx' →
# `type` 只能是 `slide`」，但**一个反例示范压过一句正例文字**：
#
#   实测（本机，Ling IQ2_M，约束解码开启，同一提示词连跑 3 次，逐字相同）：
#     seq = ['slide', 'heading', 'paragraph', 'heading', 'paragraph']
#   → `deck_from_item` 抛「pptx 条目的第 2 个 block 类型是 'heading'，应为 'slide'」
#   → CLI 退出码 3。
#
# 这与 R-9 同源：**加文字没用，甚至有害；示范的形状才决定输出形状**。
# 换成 pptx 专用骨架后同一请求实测 `['slide'] * 6` 全对。
#
# ## 为什么契约一格都不拦（属于 R-20 家族）
#
# `Item` 没有把 `blocks` 的块类型与 `kind` 绑起来（契约里 `blocks.items`
# 只是 `$ref: Block`），所以 `heading` 出现在 `kind=pptx` 的条目里**契约完全放行**，
# 只有产物层拒绝。故这里是"契约允许但产物层拒绝"的又一例 —— 已回报 Lead。
#
# ## 每份骨架仍是**合法契约实例**（import 时校验，见文末）

_SKELETON_NOTES = "<你对不确定处的说明；不得写入产物正文。没有则填空字符串>"

#: 给模型的「id 占位符」提示。**故意带方括号**：这是骨架里的**元语言**，
#: 不是要给用户的正文 —— 它在 `checklist_item_id` 位置上，模型会替换成真实 id。
#: （硬性禁令 `RULE_NO_BRACKET_PLACEHOLDER` 管的是**正文**，不管骨架的占位说明。）
_ID_PLACEHOLDER = "<必须是清单里给出的 id 之一>"

#: pptx 骨架：**只含 `slide` 块**。
#:
#: 覆盖四种必须覆盖的页型，因为它们在产物层与门禁层各有硬要求：
#:   * `cover` —— 封面，不受 `content_amount` 最小字数约束（`config` 豁免集）。
#:   * `content` —— 正文页，必须 ≥1 段且 ≥120 有效字
#:     （`config.MIN_PARAGRAPHS` / `MIN_CONTENT_CHARS`），故示范里 `bullets` 给两条。
#:   * `table` —— 表格页，**必须带 `paragraph`**：`table`/`chart` 页**不在**豁免集里，
#:     只放表格会被 `content_amount` 判 fail（RULE_TABLE_CHART_SLIDE_NEEDS_BODY 的理由）。
#:   * `chart` —— 图表页，同理必须带 `paragraph`；`series[].values` 至少 3 个点
#:     （契约 `minItems: 3`，源自 `config.MIN_CHART_DATA_POINTS`）。
#:
#: 注意 `table`/`chart` 以**嵌套的完整块对象**给出（含各自的 `type`），与契约一致；
#: 且**不同页**分别给 table 与 chart —— 同一页同时给两者会被 `schema.py`
#: 的 `_reject_unrenderable_combinations` 直接拒绝（版式只支持其一）。
#:
#: ## ⚠️⚠️ 本骨架的措辞与【契约的变体式 oneOf】是**配套改动，拆开单独实施会劣化**（task-35）
#:
#: 两处改动（记作 ① 与 ②）治的是**同一个缺陷 R-70**（声明 table 页却不给 table 块），
#: 但机制不同、**必须同时存在**：
#:
#:   * **① 骨架措辞**（本文件）：table/chart 页的 `paragraph` 占位符
#:     从**命令式**（`"<这段必须写：说明表格数据的来源…>"`）改为**中性占位**
#:     （`"<表格页说明段落（…）>"`）—— 不再把模型的注意力**引向散文**。
#:   * **② 契约变体式 `oneOf`**（`specs/001-office-agent/contracts/model-output.schema.json`）：
#:     声明 `slide_kind="table"` 的页**必须**给出 `table` 块（解码期强制）。
#:
#: **★实测（每臂 3 次真实 CLI，同一请求与材料）**：
#: ```
#:   臂         table 页真表格   <a:tbl>   chart 部件   页数   总字数   门禁 real_table
#:   基线            0/3          0          0         6     362      fail
#:   仅 ①            0/3          0          0         5 ★   276 ★    fail
#:   仅 ②            3/3          1          0         7     485      pass
#:   ①+②             3/3          1        ★1         6     365      pass
#: ```
#: **⇒ 只回退 ①（保留 ②）：表格 3/3 但 chart 页消失、页型序列改变 —— 内容被置换。**
#: **⇒ 只回退 ②（保留 ①）：回到 0/3，且页数 6→5、字数 −24%、`template_residue` 与
#: `provenance` 双双劣化、拒因数 5→6 —— 比基线【更差】。**
#: **⇒ 拆开任一处都会得到比基线更差的产物。这正是本注释存在的原因：
#:    注释不会变红，断言会 —— 故另配机械断言
#:    `tests/test_model_layer.py::test_candidate_1_and_2_are_paired_and_cannot_be_reverted_alone`。**
_PPTX_SKELETON_PAYLOAD: dict[str, Any] = {
    "items": [
        {
            "checklist_item_id": _ID_PLACEHOLDER,
            "kind": "pptx",
            "title": "<演示文稿标题，非空>",
            "blocks": [
                {
                    "type": "slide",
                    "slide_kind": "cover",
                    "title": "<封面标题>",
                    "bullets": ["<副标题或汇报人>"],
                },
                {
                    "type": "slide",
                    "slide_kind": "content",
                    "title": "<页标题>",
                    "bullets": ["<要点一>", "<要点二>"],
                },
                {
                    "type": "slide",
                    "slide_kind": "table",
                    "title": "<表格页标题>",
                    # ★★ 本占位符的措辞与契约的变体式 oneOf 是【配套改动】，见下方长注释。
                    "paragraph": "<表格页说明段落（数据来源、统计口径与结论）>",
                    "table": {
                        "type": "table",
                        "header": ["<列名>", "<合计列名>"],
                        "rows": [["<单元格>", "<合计>"]],
                        "total_row_spec": {
                            "total_column_index": 1,
                            "addends": [0],
                        },
                    },
                },
                {
                    "type": "slide",
                    "slide_kind": "chart",
                    "title": "<图表页标题>",
                    "paragraph": "<图表页说明段落（数据来源、统计口径与结论）>",
                    "chart": {
                        "type": "chart",
                        "chart_type": "bar",
                        "title": "<图标题>",
                        "categories": ["<类目一>", "<类目二>", "<类目三>"],
                        "series": [{"name": "<系列名>", "values": [1, 2, 3]}],
                    },
                },
                {
                    "type": "slide",
                    "slide_kind": "closing",
                    "title": "<结论页标题>",
                    "bullets": ["<结论要点>"],
                },
            ],
        }
    ],
    "notes": _SKELETON_NOTES,
}

#: docx 骨架：**不含 `slide`**，且**表格与图表必须分节**。
#:
#: 两条都来自 `content.doc_from_item` 的真实约束（**不是猜的**，是拿本骨架
#: 直接喂该函数测出来的）：
#:
#:   1. 遇到 `slide` 直接抛 `ValueError`（见 `KIND_BLOCK_GUIDE` 的注释）。
#:   2. **同一节不能同时有 table 与 chart** —— docx 把它折进 `SlideContent`，
#:      而后者各只有一个槽位，且 `body_fields` 把表格固定渲染在图表之前
#:      （与输入顺序无关）→ 顺序被静默销毁，故产物层**显式拒绝**要求拆节。
#:      ⚠️ 本骨架初稿把 table 与 chart 放在同一节，实测报错：
#:        「docx 条目第 5 个 block 是 chart，但同一节已有一个 table…请拆成两节。」
#:      这与 R-31 同源：**契约合法 ≠ 产物层接受**，示范错了模型就必然抄错。
#:      修法就是加一个 `heading` 把它拆成两节（正是错误信息给出的建议）。
_DOCX_SKELETON_PAYLOAD: dict[str, Any] = {
    "items": [
        {
            "checklist_item_id": _ID_PLACEHOLDER,
            "kind": "docx",
            "title": "<文档标题，非空>",
            "blocks": [
                {"type": "heading", "text": "<小标题一>", "level": 1},
                {
                    "type": "paragraph",
                    "text": "<正文段落>",
                    "source_refs": ["<对应的材料文件名>"],
                },
                {"type": "bullets", "items": ["<要点一>", "<要点二>"]},
                # —— 表格单独一节（本节不放 chart）——
                {"type": "heading", "text": "<小标题二>", "level": 1},
                {
                    "type": "table",
                    "header": ["<列名>", "<合计列名>"],
                    "rows": [["<单元格>", "<合计>"]],
                    "total_row_spec": {"total_column_index": 1, "addends": [0]},
                },
                # —— 图表另起一节（与表格不同节，否则产物层拒收）——
                {"type": "heading", "text": "<小标题三>", "level": 1},
                {
                    "type": "chart",
                    "chart_type": "bar",
                    "title": "<图标题>",
                    "categories": ["<类目一>", "<类目二>", "<类目三>"],
                    "series": [{"name": "<系列名>", "values": [1, 2, 3]}],
                },
            ],
        }
    ],
    "notes": _SKELETON_NOTES,
}

#: 没有 kind 提示时用的**中性**骨架。
#:
#: ⚠️ 这份**逐字保留修复前的原样**（六种块全列一遍），理由有两条：
#:   1. **行为不回退**：不传 `kind_hint` 的调用方可能一次要多种产物，此时无从分派；
#:      换掉它会让这些调用方看到不同的示范 —— 那是一次未经测量的行为变更。
#:   2. **它是负对照的基准**：只有这份与修复前逐字一致，才能通过"把分派指回它"
#:      精确复现修复前的行为（见 `tests/test_model_layer.py` 的 NC 测试与
#:      `reports/` 里的端到端负对照）。若它被改动过，负对照就不再是负对照。
#:
#: 注意它**声明 `kind: "docx"`** —— 这正是当初的缺陷来源：pptx 请求也照抄这份，
#: 于是抄出 `heading` 块。故真实链路（`item_to_content`）**总是**传 `kind_hint`，
#: 走不到这里。**此份不得用于任何具体的单产物 kind。**
_SKELETON_PAYLOAD: dict[str, Any] = {
    "items": [
        {
            "checklist_item_id": _ID_PLACEHOLDER,
            "kind": "docx",
            "title": "<产物标题，非空>",
            "blocks": [
                {"type": "heading", "text": "<小标题>", "level": 1},
                {
                    "type": "paragraph",
                    "text": "<正文段落>",
                    "source_refs": ["<对应的材料文件名>"],
                },
                {"type": "bullets", "items": ["<要点一>", "<要点二>"]},
                {
                    "type": "table",
                    "header": ["<列名>"],
                    "rows": [["<单元格>"]],
                },
                {
                    "type": "chart",
                    "chart_type": "bar",
                    "title": "<图标题>",
                    "categories": ["<类目一>", "<类目二>", "<类目三>"],
                    "series": [{"name": "<系列名>", "values": [1, 2, 3]}],
                },
                {
                    "type": "slide",
                    "slide_kind": "content",
                    "title": "<页标题>",
                    "bullets": ["<要点>"],
                },
            ],
        }
    ],
    "notes": _SKELETON_NOTES,
}

#: chart 骨架（T025 §1b）。**只有**一个 `chart` 块 —— 契约 `KIND_BLOCK_GUIDE["chart"]`
#: 与 `chart_from_item` 都只接受单一 chart 块（多个会被静默丢弃，故产物层显式拒绝）。
#:
#: ## ★★ 两条字段的占位规则【方向相反】—— 勿"统一风格"（Lead 要求显著标注）
#:
#: ```
#: ⚠️ 系列名必须用【占位符】—— 模型会照抄具体值；
#: ⚠️ 类目名必须用【真实名】—— 实测模型不照抄。
#: ⇒ 两类字段行为方向相反，勿"统一风格"！
#: ```
#:
#: | 字段 | 本骨架采用 | 实测依据（各 2 次**逐次相同**） |
#: |---|---|---|
#: | `series[].name`（**度量**） | **占位符** `<系列名（度量）>` | 示范 `"销量"` → 产出 **`"销量"`**（照抄，与材料"产量"不符）<br>示范 `"销售额"` → 产出 **`"销售额"`**（照抄）<br>示范 `"亩产量"` → 产出 `"产量（吨）"` ✅<br>示范 `<系列名（度量）>` → 产出 `"产量（吨）"` ✅ **从材料推导** |
#: | `categories`（**类目**） | **真实业务实体名** `["华东","华南","华北"]` | 材料是"东片区/西片区/南片区" → 产出**也是**"东片区/西片区/南片区"<br>**⇒ 模型【不】照抄类目，类目从材料来，不泄漏** |
#:
#: **⇒ 机制：模型对示范里的"具体值"是【照抄】，对"占位符"才【推导】。**
#: 故凡是**必须由材料决定**的字段（度量名）→ 用占位符；
#: 凡是**用来教"这个位置该放什么种类的东西"**的字段（类目）→ 用真实名。
#:
#: ⚠️⚠️ **这是 R-61（散文永不报错）的防治对象**：这条不对称是**实测**出来的，
#: 若只留在报告/对话里，下次有人"统一风格"（把类目也改成占位符，
#: 或把系列名改成真名）就会**改错方向**且**没有任何测试会红**。
#: ⇒ 故**配套断言**（不是注释）：
#: `tests/test_model_layer.py::test_chart_skeleton_series_name_is_a_placeholder_not_a_real_metric`
#: —— 它**同时**断言"系列名是占位符"**与**"类目不是占位符"，
#: **任一方向被改错都会立刻变红**（负对照已实测）。
#:
#: ⚠️ 历史（task-21）曾建议"两处都用真实值，靠真值对比教出区别" ——
#: **那个建议对 `series` 是错的**（会让度量名泄漏），已按实测推翻；
#: 但"**不要用对称占位符**（如 `<类目一>` vs `<系列名>`）"这半条**仍然成立**：
#: 对称占位符教不出"哪个是类目、哪个是度量"。**现在的写法是不对称的**：
#: 类目给具体实体名、系列名给**带语义标注**的占位符 `<系列名（度量）>`。
#:
#: ## 为什么这份骨架必须示范**二维结构**（★本任务的核心，不是"有个 chart 块"就够）
#:
#: 实测缺陷 R-56（pptx-smith 发现、Lead 复现）：模型会把图表数据**压平** ——
#: ```
#: categories = ['东片区','西片区','南片区']         ← 类目是对的
#: series     = 东片区[412,412,412] / 西片区[398,398,398] / 南片区[355,355,355]
#:              ★每个系列把一个值【重复 3 次】→ 图上画出 9 根柱子，语义只有 3 个
#: ```
#: **★12 项门禁对"正确图"与"压平图"逐项判定完全相同**（实测 `<rect>` 4 vs 13，判定一致）。
#: 故"产出了 chart 块"只是必要条件，**形状对了也还可能是语义错的图**。
#:
#: ## 因而示范刻意做两件事
#:
#:   1. **`categories` 是【类目】（业务实体），`series[].name` 是【度量】** ——
#:      **两者用什么形式的值，见上方"方向相反"一节**（系列名 = 占位符、
#:      类目 = 真实实体名），那里有实测依据。
#:      ⚠️ **但"不要用对称占位符"这半条仍然成立**：`<类目一>` vs `<系列名>` 这类
#:      **纯对称**占位符教不出区别（模型无从知道哪个填类目、哪个填度量）——
#:      task-21 实测：模型对**示范**比对**规则句**敏感。
#:      现在的写法是**不对称**的：类目给具体实体名、系列名给**带语义标注**的
#:      `<系列名（度量）>`（"度量"二字就是标注）。
#:   2. **`len(series[i].values) == len(categories)`**，且**不是**"每个 series 装全部值" ——
#:      后者正是压平形态。此判据由 `tests/test_model_layer.py` 的
#:      `test_chart_skeleton_demonstrates_two_dimensional_structure` 机械守卫。
#:
#: ⚠️ **本示范【不】能覆盖的盲区（已知，必须留痕）**：
#: 若模型的 series 名既不是类目名、值又各有分布（如 `甲[412,398,355]`），
#: 则**既躲过"系列名∩类目名==空"、也躲过"值不全相同"** —— 见测试里
#: `test_chart_flattening_blind_spot_is_documented`。该盲区**在本层无法可靠判定**
#: （"数据该不该有分布"是业务语义，不是结构），须由图表门禁结合材料判定。
_CHART_SKELETON_PAYLOAD: dict[str, Any] = {
    "items": [
        {
            "checklist_item_id": _ID_PLACEHOLDER,
            "kind": "chart",
            "title": "<图表标题，非空>",
            "blocks": [
                {
                    "type": "chart",
                    "chart_type": "bar",
                    "title": "<图表标题>",
                    # ★类目 = 业务实体名（横轴刻度），与下面的 series 名是**不同维度**
                    "categories": ["华东", "华南", "华北"],
                    # ★series 名 = **度量**（"在量什么"），不是类目名。
                    #   values 的长度必须 == len(categories)（每个类目一个值）。
                    #
                    # ⚠️⚠️ 这里刻意用**占位符**而不是真实度量名（如"销量"）——
                    #   我实测过真实度量名，它会被模型**照抄进产物**：
                    #     示范 "销量"   + 材料是「产量」→ 产出 series 名 = **"销量"**（照抄示范）
                    #     示范 "销售额" + 材料是「产量」→ 产出 series 名 = **"销售额"**（照抄）
                    #     示范 "亩产量"              → 产出 "产量（吨）" ✅（该词未被照抄）
                    #     示范 "<系列名（度量）>"    → 产出 "产量（吨）" ✅ 从材料推导
                    #   ⇒ **具体度量名会泄漏成产物的系列名**，与材料不符
                    #     （R-56 同族：图上系列名是错的）。故用占位符，
                    #     让模型**自己按材料推导**度量名。
                    #   ⚠️ 这与 Lead 的建议（示范用"销量"）不同，我有上述实测证据，
                    #     已按「不留未经验证的改动」原则如实上报。
                    #
                    # ⚠️ 但**类目**用真实业务实体名（华东/华南/华北）是对的：
                    #   实测模型**没有**照抄它们（材料是"东片区/西片区/南片区"，
                    #   产出也是"东片区/西片区/南片区"）—— 类目从材料来，不泄漏。
                    #   而写占位类目则教不出"类目 ≠ 序号"（见上方说明）。
                    "series": [{"name": "<系列名（度量）>", "values": [412, 398, 355]}],
                }
            ],
        }
    ],
    "notes": _SKELETON_NOTES,
}

#: xlsx 骨架（T053 交付 `content.xlsx_from_item` + `artifacts/xlsx_writer.py` 后补）。
#:
#: ## 为什么此刻才补 —— 这是三态判据【逼出来】的，不是"顺手补齐"
#:
#: T053 之前 xlsx 是**合法 defer**（适配器未登记、`xlsx_writer.py` 不存在）。
#: 交付后 `CONTENT_ADAPTER_TABLE["xlsx"]` **已登记且可解析** ⇒ 三态判据进入**态①**
#: （该有骨架却没有）⇒ `test_every_guide_kind_has_a_skeleton_unless_deferred`
#: **当场变红**（实测报出：`xlsx: 适配器 … 已交付且可解析，但 SKELETON_PAYLOADS 里没有 'xlsx'`）。
#: **⇒ 本条正是那条守卫的设计用途：让"产物层已就绪但模型层没跟上"变成响亮失败。**
#: ⚠️ **不得靠放宽守卫来消红** —— 那会把"未就绪伪装成已支持"（R-42）。
#: `content.xlsx_from_item` 的报错原文也指向这里：
#: 「请修 `model/prompt.py` 的骨架，而不是放宽本守卫」。
#:
#: ## 形状由**产物层裁定**，不是我猜的
#:
#: `xlsx_from_item` **只接受 `table` 块**，其余块类型（heading/paragraph/bullets/
#: chart/slide）**响亮拒绝**（契约 `$defs` 里没有 `SheetBlock`）。
#: ⇒ 本骨架**只放 `table` 块**，与 `KIND_BLOCK_GUIDE["xlsx"] == ("table",)` 一致。
#: ⚠️ 若这里示范 heading/paragraph，模型会照抄 ⇒ 产物层必拒 ⇒ **整条 xlsx 失败**
#: （这正是 R-48「抄错骨架」的形态）。
#:
#: ## 占位符规则与 pptx/docx 相同
#:
#: `header`/`rows` 一律用 `<…>` 占位符 —— 模型对占位符**推导**、对具体值**照抄**
#: （见本文件顶部「两条字段的占位规则方向相反」一节）。
#: `total_row_spec` 的示范**必须自洽**：`total_column_index=2` 指向第 3 列，
#: `addends=[0,1]` 恰好是它的前两列 —— 否则模型会困惑于"示范自身违反它要教的规则"
#: （task-21 实测 3 的教训，见 `_TOTAL_ROW_SPEC_KINDS` 下方长注释）。
_XLSX_SKELETON_PAYLOAD: dict[str, Any] = {
    "items": [
        {
            "checklist_item_id": _ID_PLACEHOLDER,
            "kind": "xlsx",
            "title": "<工作簿标题，非空>",
            "blocks": [
                {
                    "type": "table",
                    "header": ["<列名一>", "<列名二>", "<合计列名>"],
                    "rows": [["<单元格>", "<单元格>", "<合计>"]],
                    "total_row_spec": {"total_column_index": 2, "addends": [0, 1]},
                },
            ],
        }
    ],
    "notes": _SKELETON_NOTES,
}

#: `kind` → 骨架载荷。**只登记有把握的 kind**。
#:
#: ## ⚠️ 「哪些 kind 该有骨架」是**机械判据**，不是注释说了算（T025）
#:
#: 判据 = **产物层能不能接住这个 kind**，权威依据是
#: `orchestration.dispatch.CONTENT_ADAPTER_TABLE` 里**有没有登记**该 kind、
#: 且登记项能否 import 解析（**"模型交回的 Item 能否变成产物"的接点**）。
#:
#: | kind | 登记 | 骨架 | 判定 |
#: |---|---|---|---|
#: | pptx / docx | 有 | 有 | ✅ |
#: | **chart** | **有**（`content.chart_from_item`） | **有** | ✅ |
#: | **xlsx** | **有**（`content.xlsx_from_item`，T053 交付） | **有** | ✅ |
#:
#: **★四类产物现在【全部】有专用骨架 —— 但这不是"补全"的结果，是守卫逐次逼出来的**：
#:   - `chart`：适配器交付后由 T025 的态①判据逼出（当时 xlsx 仍是合法 defer）
#:   - `xlsx`：T053 交付适配器与 `xlsx_writer.py` 后，**同一条守卫再次变红**逼出
#: **⇒ 判据始终是机械的**：`CONTENT_ADAPTER_TABLE` 里**有没有登记**该 kind、
#: 且登记项**能否 import 解析**（"模型交回的 Item 能否变成产物"的接点）。
#: 该判据由 `tests/test_model_layer.py::test_every_guide_kind_has_a_skeleton_unless_deferred`
#: 机械守卫（三态：该有→变红 / 合法 defer→不红 / 都有→过）。
#:
#: ⚠️ **历史留痕（勿删）**：在 T053 之前，本节曾写明 xlsx 是**合法 defer**，
#: 理由是"`artifacts/xlsx_writer.py` 不存在、`content.py` 里没有 `xlsx_from_item`"。
#: 那些理由**当时是真的、现在已不成立** —— 该 defer 已由产物层交付而**自动终止**。
#: **⇒ 这就是"机械判据"的价值：条件一变，守卫自己变红，不依赖谁记得来改注释。**
#:
#: ⚠️ **不要**在这里按 `KIND_BLOCK_GUIDE` 的键盲目补齐 —— 那份表里的键是**推断**值
#: （该处已标注）。补骨架的**唯一**合法理由是该 kind 的适配器**已登记且可解析**。
SKELETON_PAYLOADS: dict[str, dict[str, Any]] = {
    "pptx": _PPTX_SKELETON_PAYLOAD,
    "docx": _DOCX_SKELETON_PAYLOAD,
    "chart": _CHART_SKELETON_PAYLOAD,
    "xlsx": _XLSX_SKELETON_PAYLOAD,
}

#: 哪些 kind 的提示词里**提到** `total_row_spec`（T021 / plan R-36）。
#:
#: 只有真的会产出表格的 kind 才提 —— 对纯文本产物提"合计列"是噪声。
#: **`xlsx` 现在【在其中】**：它的适配器已交付、骨架已登记，且它是**纯表格产物**
#: （`KIND_BLOCK_GUIDE["xlsx"] == ("table",)`）—— `total_row_spec` 对它是**最相关**的。
#: ⚠️ 历史：xlsx 曾因"骨架未登记"被排除（当时的理由是"不应提示一个说不清形状的字段"）。
#: 该理由随骨架登记而消失。
_TOTAL_ROW_SPEC_KINDS: frozenset[str] = frozenset({"pptx", "docx", "xlsx"})

#: 请求要求「把各项金额加总」的触发词（SPEC 007 AC-18 生成侧）。
#: 真实池 199 条里只有 8 条命中（docx 5 / pptx 3），其余 191 条提示词逐字节不变。
#:
#: ★2026-11-01：常量**已挪到** `model/prompt_quality.py`（质量附加要求第 11 条
#: 与这里必须同一判定）。本处保留同名引用，旧调用方与单测不受影响。
TOTAL_REQUEST_KEY = prompt_quality.TOTAL_REQUEST_KEY

#: 同源再导出：`runtime.generate` 走 `prompt_mod.request_total_section(...)`，
#: 与实际实现（`prompt_quality`）是**同一个函数对象**，不是第二份判定。
request_total_section = prompt_quality.request_total_section

#: ⚠️⚠️ **本字段的归属：模型声明、宿主只做确定性校正**（2026-10-31 KI-4 复核更正）
#:
#: 旧措辞曾写「宿主写入，不是模型填写」—— **该结论已被真实 e2e 推翻**：
#: 模型**确实会填** `total_row_spec`，而且会填错（实测
#: `{total_column_index: 2, addends: [0, 1]}`，第 0 列是「片区」纯文本列；
#: 详见 `gates/arithmetic.py` 的 `no_reported_rows` / `addend_blocked` 注释）。
#: 宿主侧此前是**纯透传**（`artifacts/content.py` 的 `_total_row_spec_from`），
#: **没有**任何宿主写入者；现在宿主只做一件事：把「整列取不到数值」的
#: `addends` 剔除并留痕（`_correct_total_row_spec_addends`），**不代填语义**。
#: 下面的 T021 实测记录保留为历史证据，但不得再据此说"宿主写入"。
#:
#: task-21 要求"如实报告模型是否真能填对 `total_row_spec`"。**全部实测如下**：
#:
#: 【实测 1：模型从不填它】8 种提示配置（可选/必填 × 示范有/无 × 规则句有/无）
#:   × 3 次 = **24 次，命中 0 次**。配置含：
#:     - 骨架示范里**给出**该字段（few-shot）
#:     - 提示词里加**明确的规则句**（"含合计行必须给出 total_row_spec…"）
#:     - 契约里把它设成**必填**（内存扩契约后重编译 GBNF）
#:   → **"不是填不对，是根本没机会填"**（Lead 要求保留此措辞）：
#:     pptx 路径上模型常声明 `slide_kind="table"` 却**不给** `table` 字段
#:     （契约里 `SlideBlock.table` 是**可选**），`total_row_spec` 嵌在 `table` 里，
#:     自然无处出现。故它连"填错"的机会都没有。
#:
#: 【实测 2：设成必填**有害**】把它设为必填后，模型**整块丢掉表格** ——
#:   docx 路径实测：TableBlock 从 1 个变 **0 个**（3/3 次）。
#:   → 施加压力换来的是"内容消失"，不是"字段被填对"。故**必须保持可选**。
#:
#: 【实测 3：示范该字段**本身无害**（我一度误判）】受控 A/B/C，各 2 次：
#:     A 原样（1 列占位表）        → TableBlock 1、1
#:     B 3 列占位表、**不含**字段  → TableBlock 1、1
#:     C 3 列占位表、**含**字段    → TableBlock 1、1
#:   → 隔离出"有没有该字段"这一个变量后，**看不到差别**。
#:   ⚠️ 我先前判"示范有害"是**错的**：那一版示范 `header` 只有 1 列却写
#:   `total_column_index=1` —— **示范自身违反了它要教的规则**（引用了不存在的列）。
#:   模型的困惑来自"示范不自洽"，不是来自该字段。**这正是 R-44 的另一面：
#:   装置自身有毛病时，会把装置的问题读成被测对象的行为。**
#:
#: 【结论】契约提供字段、**宿主**（编排层）从**独立来源**推导后写入，
#:   判定逻辑见 `model/total_row.py`；提示词只负责**说明形状**，
#:   使模型在"顺手会填"时填对，而**不依赖**它填。
#:   ⚠️ 当前 `gates/` **尚未**消费该字段（task-21 写入范围明确不改 `gates/`），
#:   故 F2 形态的产物**现在仍会通过全门禁** —— 接线是后续任务，勿误报为已修好。


def skeleton_for(kind: str | None) -> str:
    """取得某 `kind` 的骨架文本；未登记的 kind 回落到中性骨架。

    `kind=None` 也回落 —— 调用方没说是哪类产物时，不猜。
    """
    payload = SKELETON_PAYLOADS.get(kind or "", _SKELETON_PAYLOAD)
    return _build_skeleton(payload)


def skeleton_kinds() -> tuple[str, ...]:
    """已登记专用骨架的 kind（供测试遍历断言"每个 kind 都有自己的示范"）。"""
    return tuple(sorted(SKELETON_PAYLOADS))


#: 每份骨架必须**当场就是合法契约实例**，否则本模块导入即失败（fail-fast，防契约漂移）。
#: ⚠️ 校验的是**每一份**，不只是中性那份 —— 分 kind 后很容易漏校验某一分支，
#: 那样模型照着抄会必然违约（最冤枉的一类失败）。
_SKELETON_ENTRIES: tuple[tuple[str, dict[str, Any]], ...] = (
    ("中性", _SKELETON_PAYLOAD),
    *((kind, payload) for kind, payload in sorted(SKELETON_PAYLOADS.items())),
)

for _label, _payload in _SKELETON_ENTRIES:
    try:
        schema.validate_model_output(_payload)
    except schema.SchemaContractError as exc:  # pragma: no cover - 仅契约漂移时触发
        raise RuntimeError(
            f"prompt 的「{_label}」骨架不再是合法契约实例 —— 说明契约与提示词已漂移："
            f"{exc}"
        ) from exc

#: 兼容既有调用方（`render_prompt` 在无 kind_hint 时用它）。等价于中性骨架。
OUTPUT_SKELETON: str = _build_skeleton(_SKELETON_PAYLOAD)


class PromptTooLargeError(ValueError):
    """提示词超出调用方给的上限。

    **刻意不做静默截断**（宪法 6.3：不得静默截断）。材料过长时应由调用方
    决定「换更小的模型上下文」还是「先摘录材料」，而不是本模块偷偷砍掉内容 ——
    被砍掉的材料会变成「模型没看见但用户以为它看见了」，是最难查的一类缺陷。
    """


# ---------------------------------------------------------------------------
# 入参归一化（只做只读适配，不 import 编排层/材料层，保持依赖单向 宪法 6.2）
# ---------------------------------------------------------------------------


def _field(obj: Any, name: str, default: Any = None) -> Any:
    """同时接受 Mapping 与带属性的对象（清单条目既可能是 dataclass 也可能是 dict）。"""
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _normalize_materials(materials: Any) -> list[tuple[str, str]]:
    """把材料归一化成 `[(文件名, 正文)]`，保序。

    接受：`Mapping[str, str]`、`[文件名, ...]`、`[(文件名, 正文), ...]`。
    **不做内容修改**：材料原样进提示词（方括号占位符若在材料里，由门禁去管）。
    """
    if materials is None:
        return []
    if isinstance(materials, Mapping):
        return [(str(k), str(v)) for k, v in materials.items()]

    out: list[tuple[str, str]] = []
    for entry in materials:
        if isinstance(entry, (str, bytes)):
            out.append((str(entry), ""))
        elif isinstance(entry, Mapping):
            name = entry.get("name") or entry.get("filename") or entry.get("path") or ""
            text = entry.get("text") or entry.get("content") or ""
            out.append((str(name), str(text)))
        elif isinstance(entry, Sequence) and len(entry) == 2:
            out.append((str(entry[0]), str(entry[1])))
        else:
            raise TypeError(f"无法识别的材料形态：{type(entry).__name__}")
    return out


def _normalize_checklist(checklist: Any) -> list[dict[str, Any]]:
    """归一化清单条目为 `[{id, artifact_type, constraints, intent}, ...]`。"""
    if checklist is None:
        return []
    items: list[dict[str, Any]] = []
    for raw in checklist:
        constraints = _field(raw, "constraints", {}) or {}
        if not isinstance(constraints, Mapping):
            constraints = dict(constraints) if constraints else {}
        items.append(
            {
                "id": str(_field(raw, "id", "")),
                "artifact_type": str(_field(raw, "artifact_type", "")),
                "intent": str(_field(raw, "intent", "") or ""),
                "constraints": dict(constraints),
            }
        )
    return items


def _render_materials(materials: Sequence[tuple[str, str]]) -> str:
    if not materials:
        return "（无材料。凡材料未提供的事实一律不得写入正文。）"
    chunks: list[str] = []
    for name, text in materials:
        body = text.strip() if text.strip() else "（本材料无可提取正文）"
        chunks.append(f"<材料 文件名=\"{name}\">\n{body}\n</材料>")
    return "\n\n".join(chunks)


def _render_checklist(items: Sequence[Mapping[str, Any]]) -> str:
    if not items:
        return "（无清单条目。请输出 {\"items\": [], \"notes\": \"无清单条目\"}。）"
    lines: list[str] = []
    for entry in items:
        constraint_text = json.dumps(entry["constraints"], ensure_ascii=False)
        lines.append(
            f"- checklist_item_id = {entry['id']!r}，kind = {entry['artifact_type']!r}，"
            f"约束 = {constraint_text}"
            + (f"，意图 = {entry['intent']!r}" if entry["intent"] else "")
        )
    return "\n".join(lines)


#: 「篇幅」要求的派生参数（T116/T117，plan §15.17）。
#:
#: ## 为什么需要派生（这不是"锦上添花"，是补一个真实的口径缝）
#:
#: `constraints.page_count` 把请求原样带给模型，`at_most 10` 的语义是
#: **"不超过 10 页"** —— 模型做 1 页**完全合规**。实测（真 llama.cpp + GBNF，
#: 12 个不同提示词）：pptx 有 6/12 份 deck **只有 1 个内容页**，docx 有 9/12 份
#: **只有 1–3 节**；而 `count_semantics` 全部**通过**（1 ≤ 10）。
#: 于是唯一拦住它们的是 `content_amount`，报的却是"页内容量不足" ——
#: **症状是字数，病因是页数**。
#:
#: ⇒ 这里把 `at_most N` 派生成一个**下限**，让模型有明确目标。
#: 比率 0.8 的理由：`10 页以内`的常见业务含义是"做到接近 10 页但别超"，
#: 不是"1 页也行"。取 0.8 而不是 1.0，是给模型留出"内容装不满 10 页时
#: 不必凑页"的余地（凑页会催生空话，反而伤 `provenance` 与 `placeholder_text`）。
EXTENT_MIN_RATIO = 0.8

#: 无论请求说几页，内容页/节的下限。1 页的 deck 在业务上从不是"合格产物"。
EXTENT_FLOOR = 3

#: 与 `contracts/model-output.schema.json` 的 `blocks.maxItems` 对齐（R-184）。
EXTENT_CAP = 24

#: 每种产物"一页"的门禁判据（来自 `gates/content_amount`，写在这里是为了
#: **让模型读到与门禁同源的数字**，而不是各写一份阈值）。
EXTENT_UNIT = {
    "pptx": ("个内容页", "正文（paragraph 与 bullets 合计）", "封面 cover 与封底 closing 不计入"),
    "docx": ("个小节", "表外正文", "含 ≥1 行真表格的小节也算达标"),
}


def _derive_extent_target(page_count: Mapping[str, Any] | None) -> dict[str, int] | None:
    """把契约的 `CountConstraint` 派生成 `{min, max}` 页数目标。

    返回 `None` 表示"请求没提页数" ⇒ 提示词不加这一节（**向后兼容**：
    无页数请求的提示词与旧版本逐字节相同）。
    """
    if not isinstance(page_count, Mapping):
        return None
    value = page_count.get("value")
    mode = page_count.get("mode")
    if not isinstance(value, int) or value < 1:
        return None
    if mode == "exact":
        low = high = value
    elif mode == "at_most":
        low, high = max(EXTENT_FLOOR, -(-int(value * EXTENT_MIN_RATIO * 100) // 100)), value
        low = min(low, high)
    elif mode == "at_least":
        low, high = value, value
    else:
        return None
    return {"min": min(low, EXTENT_CAP), "max": min(high, EXTENT_CAP)}


#: 「一页/一节的 JSON 大概要多少 token」的实测估计（T117 的配套）。
#:
#: ## 为什么预算必须跟着篇幅走（这不是优化，是正确性）
#:
#: 生产默认 `runtime.DEFAULT_N_PREDICT = 2500` **固定不变**。
#: 一旦提示词要求"至少 8 个内容页、每页 ≥120 字"，2500 就一定不够：
#: 实测（真 llama.cpp + GBNF，12 个不同提示词）加上篇幅要求后
#: 契约通过率从 **83% 掉到 58%** —— 5 条全是**截断**（JSON 没闭合）。
#: ⇒ "要求更多"却不"给更多预算"等于**保证失败**，而且失败形态是截断
#: （报错信息完全指不到真因）。
#:
#: 260 的来历：一页 slide 至少 `{"type","slide_kind","title","paragraph"}`
#: 四个键 + 120 字正文（中文约 1 token/字）+ 结构标点，实测 200–260。
#: 取 300 留余量（模型常多写）。docx 一节同理取 320。
EXTENT_TOKENS_PER_UNIT = {"pptx": 300, "docx": 320}

#: 提示词本身 + `{"items":[...]}` 外壳的固定开销。
EXTENT_TOKENS_BASE = 400

#: 单次生成的 token 硬上限（`DEFAULT_CTX = 8192` 减去提示词占用后的安全值）。
EXTENT_TOKENS_CAP = 7000


def derive_n_predict(kind_hint: str | None,
                     checklist_items: Sequence[Mapping[str, Any]]) -> int | None:
    """按派生出的篇幅目标算出该给多少 token 预算。`None` = 请求没提页数。

    与 `_render_extent_requirement` **共用** `_derive_extent_target` ——
    "说要做几页"和"给多少预算"必须是同一个数字推出来的，否则两者会漂移。
    """
    if kind_hint not in EXTENT_TOKENS_PER_UNIT:
        return None
    entry = next((e for e in checklist_items if e.get("artifact_type") == kind_hint),
                 checklist_items[0] if checklist_items else None)
    if entry is None:
        return None
    target = _derive_extent_target((entry.get("constraints") or {}).get("page_count"))
    if target is None:
        return None
    units = target["min"] + (2 if kind_hint == "pptx" else 0)  # 封面 + 封底
    budget = EXTENT_TOKENS_BASE + EXTENT_TOKENS_PER_UNIT[kind_hint] * units
    return min(EXTENT_TOKENS_CAP, budget)


def _render_extent_requirement(kind_hint: str | None,
                               checklist_items: Sequence[Mapping[str, Any]]) -> str | None:
    """生成「篇幅要求（硬性）」一节；**请求未提页数时返回 `None`**。

    ⚠️ 只对 `pptx`/`docx` 生效：`xlsx`/`chart` 没有"页"这个概念，
    对它们提页数要求会让模型把一句话拆成多张表（实测过这种退化）。
    """
    if kind_hint not in EXTENT_UNIT:
        return None
    entry = next((e for e in checklist_items if e.get("artifact_type") == kind_hint),
                 checklist_items[0] if checklist_items else None)
    if entry is None:
        return None
    target = _derive_extent_target((entry.get("constraints") or {}).get("page_count"))
    if target is None:
        return None

    unit, body_word, note = EXTENT_UNIT[kind_hint]
    low, high = target["min"], target["max"]
    span = (f"**至少 {low} {unit}**" if low == high
            else f"**至少 {low} {unit}、至多 {high} {unit}**")
    # ⚠️ pptx 的封面/封底**不计入**内容页 ⇒ blocks 总数要比内容页数多出这两页。
    # 首版写成"blocks 不得少于 {low}"，与同一段里的 note（封面封底不计入）
    # 自相矛盾：照那句话做出来只有 low-2 个内容页，仍会被门禁拒。
    blocks_floor = low + 2 if kind_hint == "pptx" else low
    return (
        "## 篇幅要求（硬性，会被质量门禁逐页/逐节核对）\n"
        f"本产物必须有 {span}。\n"
        f"- `{kind_hint}` 的 `blocks` 条数不得少于 {blocks_floor}（{note}）；\n"
        # ★R-277（审查 B-4）：数字从**唯一来源**注入，不再写死 120。
        #   门禁线是 `MIN_CONTENT_CHARS`(120)，提示词目标是 `PROMPT_CONTENT_CHARS`(150)。
        f"- 每个内容页/节的 {body_word} **不少于 {PROMPT_CONTENT_CHARS} 字**"
        f"（按汉字/字母/数字计，不含标点空白）—— 门禁硬阈值是 {MIN_CONTENT_CHARS} 字，"
        "但只写到阈值附近极易差几个字被判「内容量不足」，**请按目标写满**；\n"
        "- 宁可**多写**也要让每一页/节都有实质内容；**禁止**用套话凑够字数。\n"
    )


#: 「数字只能用槽位」这条约束的正文（§14.1 不变式 / §14.3）。
#:
#: ⚠️ **它只在有数字表时进提示词**（见 `_render_number_table`）——
#: 没有表就没有可引用的 id，"只能用槽位"会变成一条**无法遵守**的禁令，
#: 而本项目的实测反复证明：**模型无法遵守的硬性要求会让它丢掉别的内容**
#: 来腾注意力（`_TOTAL_ROW_SPEC_KINDS` 上方那组 24/24 实测）。
#: ⇒ 约束的作用域必须与它的可满足性一致。
#:
#: ⚠️ **刻意不放进 `HARD_RULES`**（这是一个判断，不是疏忽）：
#: `HARD_RULES` 是**无条件**进提示词的清单，而
#: `tests/test_model_layer.py::test_prompt_contains_every_hard_rule` 断言
#: 每一条都出现在 `render_prompt("写一份通知。", {}, [])` 的结果里 ——
#: 那条调用**没有**数字表。若把本约束放进去，那条断言会（正确地）变红。
#: ⇒ 本约束属于**条件性**要求（有表才有意义），由 `_render_number_table` 挂载。
RULE_NUMBERS_VIA_SLOTS = (
    "正文里**每一个业务数字都必须用槽位引用**，不得自己写数字字面量、"
    "也不得自己算：\n"
    "  * 引用材料里的单个值 ⇒ `{num:id}`；\n"
    "  * 需要合计/平均/占比/差值 ⇒ `{calc:op(id,id...),digits:n}` "
    "（`op` 只能是 `sum`/`avg`/`pct`/`diff`），**由宿主替你算**。\n"
    "  ★★**凡是要合计/平均/占比/差值的地方，一律写成 `{calc:op(id,id...),digits:n}` "
    "交给宿主算**，"
    "例如 `{calc:sum(n11,n12),digits:2}`。\n"
    "     ⚠️ **不要自己把结果算出来写成数字** —— 你算的数字宿主无法核对，"
    "会被判为「无法溯源」而不合格；写出 calc 槽位才是唯一正确的做法。\n"
    "  ★**该有合计的地方必须由你主动写出 `{calc:op(id,id...),digits:n}`** —— 宿主只会算你声明的表达式，"
    "你不写，那里就永远不会出现合计值。\n"
    "  ⚠️ 年份/日期/编号（如 `2026年`、`第3号`）**照常写数字字面量**，不要用槽位。"
)


def _render_number_table(number_table: Any) -> str | None:
    """数字表 → 提示词里的一节（§14.3）。**空表/无表 ⇒ `None`**（不加这一节）。

    ## 注入什么、为什么

    模型要能引用 `n1`，就必须知道 `n1` **是什么**。故本节把
    `id → display（origin）` 逐条列出 —— 这正是"ID → 含义"。

    ⚠️ **不给模型 `value` 之外的算术能力**：`display` 是材料原文形态
    （如 `35.30万元`），模型照它理解语义；**值本身由宿主替换**
    （§14.4：写入器只做纯文本替换，不做算术）。

    ## 为什么无表时**静默不加**（而不是报错）

    无表是**合法的旧路径**（§14.5）——没有材料数字时表为空。报错会把整条旧路径打断。
    ⚠️ 代价如实记录（2026-10-16 S1 后更新，R-79：原注释所述机制已不可达）：
    模型**不知道**"这次没有表"，可能仍尝试写 `{num:n1}`。
    **S1 之后**：无表档的文法**不含白名单**（仍含 abort 防御族）⇒
    `{num:…}`/`{calc:…}` 形态**在解码阶段即不可生成**——上述"由 runtime 的
    未知 id 校验事后拦"的机制对无表档已不可达（那条校验对**有表**档仍有效：
    白名单外的 id 文法先挡，其余残余由校验兜）。无表档仍挡住全部真实缺陷
    形态（F1 写值 / I2 op 越界 / I3 括号不配平，判据 =
    /data/tmp-orch/s1_grammar_verdicts.py 四方向，实测）；对**真实文档散文**
    零误伤（占比{约}三成 / 集合{1,2} / 编号 { } / y = f{ x } 等实测全 accept）。
    ★已知残余（实测证伪"零误伤"的两族，run5 全量扫描均零可达；**只记录不修**——
    放宽 abort 族会放回 `{ num:494}`，威胁刚达成的不变式②）：
    · `{   n` 族（花括号+空白+部分关键字 n）：判据「{ 后跟空白再跟 n 且其后
      不是 u」全量扫描命中 0
    · 相邻花括号（如 `{{` / `{{ }}` / `x{{y`）：判据「两个相邻的 {」命中 0
    共同根因：abort 族为挡 `{ num:494}` 必须排除 { / } / 空白 ⇒ 上述合法散文
    被一并关掉 = "为不变式②付的代价"。可复测基线
    /data/tmp-orch/legal-corpus.txt（1872 条）。证据链见 plan §14.20.7。
    """
    if not isinstance(number_table, Mapping) or not number_table:
        return None

    lines: list[str] = []
    for slot_id in number_table:
        entry = number_table[slot_id]
        if not isinstance(entry, Mapping):
            continue
        display = entry.get("display")
        if not isinstance(display, str) or not display.strip():
            # 没有可读 display 的条目**不进提示词** —— 列出 `n7=?` 只会
            # 让模型以为它可用，然后引用出一个宿主替换不出来的槽位。
            continue
        origin = entry.get("origin")
        suffix = f"（{origin}）" if isinstance(origin, str) and origin else ""
        lines.append(f"{slot_id}={display}{suffix}")
    if not lines:
        return None

    # ⚠️ 措辞**逐字**采用 plan §14.3 的示范（Lead 冻结），包括那个
    # `合计{calc:sum(n1,n2),digits:2}万元 → 53.90万元` 的换算示范 ——
    # 它是"声明表达式 ⇒ 宿主算出结果"这条因果的**唯一**展示，
    # 删掉它模型就只看到文法、看不到"这是替我算数"的用途。
    single = _display_of(number_table, "n1")
    return (
        "## 可用数字槽位（正文里的业务数字只能从这里引用）\n"
        "可用数字槽位：" + "，".join(lines) + "\n"
        "引用方式：合计{calc:sum(n1,n2),digits:2}万元 → 输出替换后为 53.90万元\n"
        "单个值：{num:n1} → " + single + "\n"
        "年份/日期/编号用字面量，不要用槽位。\n\n"
        + RULE_NUMBERS_VIA_SLOTS
    )


def _display_of(number_table: Mapping[str, Any], slot_id: str) -> str:
    """取某个 id 的 `display`；没有就回落到 §14.3 示范里的原文。

    ⚠️ 回落的 `35.30万元` 是**示范文本**，不是被引用的真实值 ——
    它只出现在"单个值：{num:n1} → …"这一行的**教学**位置。
    调用方保证只在表非空时走到这里；`n1` 存在时**一定**用真实 `display`
    （`n1` 是 `build_number_table` 的第一个 id，故实际几乎总走真实分支）。
    """
    entry = number_table.get(slot_id)
    if isinstance(entry, Mapping):
        display = entry.get("display")
        if isinstance(display, str) and display.strip():
            return display
    return "35.30万元"


# ---------------------------------------------------------------------------
# 主渲染函数
# ---------------------------------------------------------------------------


def render_prompt(
    request: str,
    materials: Any = None,
    checklist: Any = None,
    *,
    kind_hint: str | None = None,
    max_chars: int | None = None,
    number_table: Any = None,
) -> str:
    """把「请求 + 材料 + 清单」渲染成完整提示词。

    Args:
        request: 用户请求原文（工作目录里的 `request.txt` 内容）。
        materials: 材料，见 `_normalize_materials`。
        checklist: 清单条目，见 `_normalize_checklist`。
        kind_hint: 只生成某一类产物时的提示（如 `"pptx"`），用于单条目调用路径。
        max_chars: 提示词字符上限。超出抛 `PromptTooLargeError`（**不截断**）。
        number_table: 宿主数字表（§14.2）。**空/`None` ⇒ 不注入这一节**，
            提示词与旧版本逐字节相同（§14.5 向后兼容）。

    Returns:
        完整提示词字符串。

    Raises:
        PromptTooLargeError: 渲染结果超过 `max_chars`。
        TypeError: 材料/清单形态无法识别。
    """
    if not isinstance(request, str):
        raise TypeError(f"request 必须是字符串，收到 {type(request).__name__}")

    material_list = _normalize_materials(materials)
    checklist_items = _normalize_checklist(checklist)

    rules = "\n".join(f"{i}. {rule}" for i, rule in enumerate(HARD_RULES, start=1))

    # 骨架按 kind 选：`kind_hint` 是**单一产物**路径的信号（真实链路由
    # `item_to_content` 每次传一条清单条目并给出 kind_hint）。
    #
    # ⚠️ 这里曾是全项目最后一个端到端阻断点：首版无论什么 kind 都用同一份
    # docx 味骨架（六种块全列一遍），模型照抄示范 → pptx 条目里出现 `heading`
    # → 产物层拒绝。详情见 `SKELETON_PAYLOADS` 上方的大段说明。
    #
    # fail-closed：`kind_hint` 给了但该 kind **没有**专用骨架时，不能悄悄回落到
    # 别的 kind 的骨架（那正是本缺陷的成因）。故显式记一条说明进提示词，
    # 让模型与复盘者都能看出"这次没有针对性示范"。
    active_skeleton = skeleton_for(kind_hint)
    skeleton_note = ""
    if kind_hint and kind_hint not in SKELETON_PAYLOADS:
        skeleton_note = (
            f"⚠️ 本次没有 `{kind_hint}` 的专用结构示范（该产物的写入器或块形状尚未确定），"
            "上面的结构示例**不是**本次的目标形状，只作字段名参考；"
            "请严格按下方「不同 kind 只能用对应的块类型」一节选择块类型。\n"
        )

    sections: list[str] = [
        PREAMBLE,
        "## 硬性要求（违反任意一条即视为不合格输出）\n" + rules,
        "## 输出 JSON 的结构（字段名必须逐字一致，不得增删字段）\n"
        "下面用 `=== JSON 结构开始 ===` / `=== JSON 结构结束 ===` 两个标记夹住结构示例。"
        "**这两个标记只是给你看的，不要出现在你的输出里**；"
        "用标记而不是 ``` 围栏，是因为硬性要求里禁止输出代码块围栏 —— "
        "示范里若自己用围栏，会诱导模型照抄围栏。\n"
        + skeleton_note
        + "=== JSON 结构开始 ===\n" + active_skeleton + "\n=== JSON 结构结束 ===\n"
        "说明：`blocks` 里每个对象的 `type` 只能是以下之一："
        + "、".join(f"`{t}`" for t in BLOCK_CATALOGUE)
        + "。每个块只用它自己 `type` 对应的字段。\n"
        "**不同 `kind` 只能用对应的块类型**（用错会被下游直接拒绝）：\n"
        + "\n".join(
            f"- `kind` = {kind!r} → `type` 只能是 "
            + "、".join(f"`{t}`" for t in types)
            for kind, types in KIND_BLOCK_GUIDE.items()
        ),
        "## 用户请求\n" + request.strip(),
        "## 已知材料（唯一可引用的信息来源）\n" + _render_materials(material_list),
        "## 输出清单（必须为每个 id 产出一个 `items` 元素，id 原样照抄）\n"
        + _render_checklist(checklist_items),
    ]

    # ---- 篇幅要求（T117）----
    # ⚠️ 必须排在「输出清单」**之后**：它引用的是清单条目里的 `page_count`，
    # 先出现会变成一条没有依据的要求。无页数请求 ⇒ `None` ⇒ 本节不出现。
    extent_section = _render_extent_requirement(kind_hint, checklist_items)
    if extent_section is not None:
        sections.append(extent_section)

    # ---- 数字表（§14.3）----
    # ⚠️ **位置在「已知材料」之后**：这一节说的是"怎么引用材料里的数字"，
    # 紧跟在材料后面，语义连贯；放到材料**之前**会让模型先看到一堆 id，
    # 还不知道它们指什么。
    # ⚠️ 无表 ⇒ `number_section is None` ⇒ 这一节**完全不出现**，
    # 提示词与旧版本逐字节相同（§14.5："无表 ⇒ 行为与现状完全一致"）。
    number_section = _render_number_table(number_table)
    if number_section is not None:
        sections.append(number_section)

    if kind_hint:
        # ⚠️ 这一句是**载荷**，不是装饰 —— 但它的作用域比初判**窄**。全部实测：
        #
        # 【实测 1】只改这一句（控制变量：`KIND_BLOCK_GUIDE` 里有无 `pptx` 项），
        # 请求"精确 3 页"，各 3 次，结果**逐次完全相同**：
        #     有句 → 页数 3、3、3
        #     无句 → 页数 4、4、4
        #   故它确实影响**页数**。我一度判定它只是"一句冗余提示"并删短它，
        #   实测页数当场偏离要求 —— 删它是错的，已恢复。这是宪法 3.1
        #   「自我声明不是证据」的又一例：我以为该句无用，实测说它决定页数。
        #
        # 【实测 2】**块类型由骨架决定，与这句话无关**。把骨架换回 docx 味后，
        # `heading`/`paragraph` 就出现（修复前的退出码 3）；换成 pptx 专用骨架后
        # 无论有没有这句话都是全 `slide`。这是"示范的形状压过文字"。
        #   → 两个机制**各管一个属性**，缺一不可，不要合并或删减任一处。
        #
        # 【⚠️ 已知未解决的代价，如实记录】这句话**额外**让模型在压缩页数时
        # **丢掉嵌套的数据字段**：请求 3 页时
        #     有句 → 页数 3 但声明 `slide_kind=table` 的页**没有** `table` 字段
        #     无句 → 页数 4 但**有**真 `table` 字段
        #   → `real_table` 门禁会抓这个（FR-016），即当前端到端的 2 项拒因之一。
        #   我试过两种修法，**都实测无效**，故**没有**采用（不留未经验证的改动）：
        #     a. 加一句「声明 table/chart 就必须给出同名数据字段」→ 0/3 仍然丢字段
        #     b. 把骨架缩短到与请求页数一致（自适应）→ 3 页请求有效，但**8 页请求
        #        反而退化**（三页/六页骨架都只给 6 页且丢字段）→ **不泛化，已放弃**
        #   **诚实结论**：这是**模型能力**问题（内容正确性），不是提示词能可靠修好的。
        #   正是 plan.md R-6/R-20 记录的边界：约束解码保证**结构**，从不保证**内容**。
        #   已作为 task-21 的输入上报 Lead（路线 B 骨架化的真正价值就在这里）。
        allowed = KIND_BLOCK_GUIDE.get(kind_hint)
        section = f"## 本次只生成这一类产物\n`kind` 固定填 {kind_hint!r}。"
        if allowed:
            listed = "、".join(f"`{t}`" for t in allowed)
            section += (
                f"\n上面的结构示例里，`blocks` 的每个 `type` 都必须是 {listed}，"
                f"**不得**出现其它类型的块；`blocks` 的**条数**必须与请求要求的页数一致。"
            )
        if kind_hint == "pptx":
            # ★T117b：这两条是**契约里已有、但 GBNF 表达不了**的跨字段约束
            # （`schema.SlideBlock` 的 D-1/D-2，`_GBNF_KNOWN_UNENFORCED` 记录在案：
            # `allOf/if/then` 编译进 GBNF 需要"按 slide_kind 枚举允许的字段子集"）。
            # 实测：加上篇幅要求后模型开始往一页里同时塞 table 和 chart，
            # 5/12 因此被契约拒绝（错误是 `同一页不得同时包含 table 与 chart`）。
            # ⇒ 语法管不到的地方只能靠提示词，且必须**逐条**写清，不能指望它自己悟。
            section += (
                "\n★**一页只能有 `table` 或 `chart` 中的一种**，不得同时给出这两个字段"
                "（版式只支持其一，会被契约直接拒绝）。需要两样就拆成两页。"
                "\n★`cover` / `section` / `closing` 三种页型**没有正文区**，"
                "不得包含 `table` 或 `chart`（同样会被契约拒绝）。"
            )
        if kind_hint in _TOTAL_ROW_SPEC_KINDS:
            # ⚠️ 这一句是**可选**字段的说明，措辞刻意**不用**"必须" —— 理由见
            # `_TOTAL_ROW_SPEC_KINDS` 上方的实测记录（模型 24/24 从不填它，
            # 且改成必填会让模型整块丢掉表格）。这里只教**形状**与**含义**，
            # 不施加会挤掉内容的压力。
            section += (
                "\n表格若含合计列，可在该表格里给 `total_row_spec`（**可选项**）："
                "`total_column_index` 是合计列的列下标，"
                "`addends` 是**相加得到该列**的其余列下标（都在同一行内横向相加）。"
                "⚠️ 下标必须**数准你实际写出的表格**（第 1 列是 0），"
                "**不要照抄示例里的数字** —— 声明与表格不符时，该表格的合计会被判为错误。"
            )
            if prompt_quality.request_total_section(request):
                # ★AC-18 生成侧（B 案）：请求要求「加总」时，**先判断能不能加**。
                # 实测（`da88a15` 全量 199，`把各项金额加总` 一族 8 条只有 1 条可交付）：
                # docx idx 23 / 72 / 87 的死因都是模型在**没有数值列**的表上硬填
                # `total_row_spec`（`addends` 指向名称列 / 含合计列自身）⇒ `arithmetic`
                # 判「声明与产物不符」⇒ exit 1。门禁是对的，缺的是「没有就别声明」。
                section += (
                    "\n⚠️ **本次请求要求「合计 / 加总」**："
                    "先看材料里到底有没有可相加的**数值**（名称、指标名、日期、序号都不算）。"
                    "有，才按上面的形状声明 `total_row_spec`；"
                    "**没有就不要给 `total_row_spec`**，也不要编造合计数字或合计行，"
                    "改为在**最后一节**（pptx 为最后一页）写一段结论，标题含「合计」，"
                    "并明确说明「材料未提供各项金额，无法加总」。"
                )
        # ⚠️⚠️ **chart 这里【故意不加任何说明句】—— 我加过，实测有害，已撤除。**
        #
        # 全部实测（同一 workdir、同一请求、贪心解码，逐次相同）。
        # ⚠️ 第一版这张表我写错了：探针只看 `blocks[0]`，而无骨架时 `blocks[0]`
        #   是 `heading` 不是 chart 块 —— **装置有毛病被读成被测对象的行为**（R-44 家族）。
        #   下面是**扫所有块**重测后的正确版本：
        #
        #   | 配置 | 块类型 | chart 块 `title` | `categories` |
        #   |---|---|---|---|
        #   | 无 chart 骨架（修复前） | **5 块**（heading,paragraph,bullets,table,chart） | 有 ✅ | 有 ✅ |
        #   | **有骨架 + 无说明句（= 现在）** | **1 块（chart）** | **有 ✅** | **有 ✅** |
        #   | 有骨架 + 我那句"必须给 categories" | 1 块（chart） | **★无** | 有 ✅ |
        #
        # ⇒ **无骨架的真正问题是"块类型脏"**（混进 heading/paragraph/bullets/table）——
        #   这正是 **R-48**（模型照抄别的 kind 的形状）。这才是本任务要治的。
        #
        # ⇒ **而我那句说明句是【有害】的**：它**置换掉了 chart 块的 `title`**
        #   （SVG 顶部图标题消失，2040 B → 2037 B）。
        #   ★这与 task-21 记录的"必填性会【置换】内容，而不是【补全】内容"**同族**：
        #     本模型在提示词上加压时，会**丢掉别的东西**来腾出注意力。
        #
        # ⇒ 而且它**不需要**：有骨架时 `categories` **本来就保留**（上表第二行）。
        #   我最初的归因**变量没隔离干净** —— 把**示范的毛病**（具体度量名被照抄）
        #   读成了**说明句的作用**。
        #
        # ⇒ 我还试过 5 种"把 title 要求一起写进去"的措辞（含把 title/categories
        #   并列、写明"会印在图上"等）—— **全部仍然丢掉 title**。故结论是
        #   "chart 的提示词里不加句"最优，而不是"换个说法就行"。
        #
        # ⇒ **不留未经验证的改动**：说明句已**完全撤除**，只保留示范。
        #   若将来有人要加回来说明句，请先跑上表那三行的受控 A/B。
        sections.append(section)

    sections.append(
        "## 现在开始\n"
        "只输出那一个 JSON 对象。不要解释，不要代码块围栏，不要思考过程。"
    )

    prompt = "\n\n".join(sections)

    if max_chars is not None and len(prompt) > max_chars:
        raise PromptTooLargeError(
            f"提示词 {len(prompt)} 字符，超过上限 {max_chars}。"
            "按宪法 6.3 不做静默截断 —— 请由调用方减少材料或增大上下文。"
        )
    return prompt


def render_retry_prompt(base_prompt: str, error: str) -> str:
    """构造**重试**用的提示词：把上次的校验失败原因明确回灌给模型。

    **为什么重试必须换提示词**：本项目的解码参数是 `--temp 0`（贪心），
    同提示词必然得到**逐字节相同**的输出 —— 「重试」会退化成纯粹的浪费时间。
    故重试时附上具体错误，让模型有机会改正。这是契约「校验失败即重试」的
    有效落点，也是对 `plan.md` §7 的实现。

    Args:
        base_prompt: 首次调用用的提示词。
        error: 上次输出的校验失败原因（`SchemaContractError` 的文本）。

    Returns:
        重试提示词。
    """
    if not isinstance(base_prompt, str) or not base_prompt.strip():
        raise ValueError("base_prompt 不得为空")
    if not isinstance(error, str) or not error.strip():
        raise ValueError("error 不得为空")

    block = (
        "\n\n## 上一次的输出不合格，请修正后重新输出\n"
        "上次输出的 JSON 校验失败，原因如下：\n"
        + error.strip()
        + "\n\n请重新输出**完整**的 JSON 对象（不是补丁、不是片段、不是解释）。"
        "特别注意：字段名必须与上面给出的结构逐字一致；"
        "不得出现方括号占位符；不得出现英文句子；不得抄写提示词内容。"
    )

    # ★R-241：**重试说明必须落在用户轮里**。
    #   自 R-224 起，生产提示词是 MiniCPM5 的原生对话格式，末尾固定是
    #       `<|im_start|>assistant\n<|thought_end|>`
    #   （`prompt_quality.CHAT_ASSISTANT_OPEN`，注意它前面**已经含** `<|im_end|>`）。
    #   旧实现直接 `base_prompt + block` ⇒ 说明被追加到 assistant 轮**之后**，
    #   等于把"你上次错了"塞进模型自己的回答里 ⇒ 模型看到的是一段被截断的回答，
    #   而不是一条新的指令。重试因此几乎必然无效（也解释了历史上"重试没救回几条"）。
    #   ⇒ 认出这个后缀就把它拆下来，说明插在用户轮正文之后、assistant 前缀之前。
    from bonsai_office.model.prompt_quality import CHAT_ASSISTANT_OPEN

    if base_prompt.endswith(CHAT_ASSISTANT_OPEN):
        head = base_prompt[: -len(CHAT_ASSISTANT_OPEN)]
        return head + block + CHAT_ASSISTANT_OPEN
    return base_prompt + block


def iter_rule_texts() -> Iterable[str]:
    """逐条产出禁令原文，供测试遍历断言（避免测试里手抄一份规则副本）。"""
    return iter(HARD_RULES)
