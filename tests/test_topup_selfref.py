"""生成侧清洗（`topup_selfref`）：自指元话语句子级删除。

## 防的是什么（全量 199 实测，不是假想）

只加门禁判据 ⇒ 37/41/72 三条可交付被判 fail。**门禁判得对**，但产品白丢三条。
这两类元话语都是**句子级**的，可以在写进产物之前确定性地摘掉：
* 041：`本报告数据取自材料文件"m.txt"，覆盖范围…` / `这些数字必须严格按照材料原文…`
* 037：`2026年工作打算部分在材料中未详细展开，但根据前述工作成效，可以推断…`

## 五类断言（每类都有反例，否则「全删」的实现也能通过）

1. **删对的**：只删命中的句子，其余句子**逐字不动**（含标点）。
2. **同段不许整段丢**：041 实测第 1 句元话语 + 第 2/3 句真内容 ⇒ 必须留两句。
3. **幂等**：删过的文本再跑一次不能继续变短（两遍流程否则互相蚕食）。
4. **结构键不动**：`type`/`id`/`level` 等不得被清洗改写。
5. **干净产物零改动**：这是最重要的一条 —— 191 条非元话语产物必须**逐字节不变**。
"""
from __future__ import annotations

import pytest

from bonsai_office.textquality import split_sentences
from bonsai_office.topup_selfref import strip_self_reference, strip_text


# ---------------------------------------------------------------------------
# 1. 删对的，其余逐字不动
# ---------------------------------------------------------------------------
def test_drops_only_the_offending_sentence():
    text = (
        "本报告数据取自材料文件m.txt，覆盖范围为涉外法律服务平台建设相关内容。"
        "材料中提到，“法通”网已收录涉外法律法规1800余部。"
    )
    new, dropped = strip_text(text)
    assert dropped == 1
    assert new == "材料中提到，“法通”网已收录涉外法律法规1800余部。"


def test_keeps_punctuation_of_surviving_sentences():
    """没命中的句子必须**逐字**保留 —— 丢标点就是改了没病的地方。"""
    text = "本节正文需严格依据材料原文进行撰写。甲。乙！丙？"
    new, dropped = strip_text(text)
    assert dropped == 1
    assert new == "甲。乙！丙？"


@pytest.mark.parametrize("text", [
    "各项数据均直接来源于材料原文，确保溯源准确无误。真内容一。",
    "材料中未提供具体数字，但可以推断该值为三百万元。真内容一。",
    "本节正文需基于材料中具体内容进行补充。真内容一。",
])
def test_four_kinds_all_get_dropped(text):
    new, dropped = strip_text(text)
    assert dropped == 1, (text, new)
    assert "真内容一。" in new


# ---------------------------------------------------------------------------
# 2. 同段不许整段丢（041 的形态）
# ---------------------------------------------------------------------------
def test_mixed_paragraph_keeps_the_good_sentences():
    text = (
        "本报告数据取自材料文件“m.txt”，覆盖范围为涉外法律服务平台建设相关内容。"
        "各项数据均直接来源于材料原文，确保溯源准确无误。"
        "材料中提到，“法通”网已收录涉外法律法规1800余部，收录187个国家的法律资源。"
    )
    new, dropped = strip_text(text)
    assert dropped == 2, new
    assert new.startswith("材料中提到"), new
    assert "1800余部" in new


# ---------------------------------------------------------------------------
# 3. 幂等
# ---------------------------------------------------------------------------
def test_idempotent():
    text = "本报告数据取自材料文件m.txt。真内容一。真内容二。"
    once, _ = strip_text(text)
    twice, dropped = strip_text(once)
    assert dropped == 0, twice
    assert once == twice


# ---------------------------------------------------------------------------
# 4. 结构键不动 / item 级清洗
# ---------------------------------------------------------------------------
def test_item_structure_is_preserved():
    item = {
        "kind": "docx",
        "title": "报告",
        "blocks": [
            {"type": "heading", "text": "一、背景", "level": 1},
            {"type": "paragraph", "text": "本报告数据取自材料文件m.txt。背景正文。"},
        ],
    }
    new, dropped = strip_self_reference(item)
    assert dropped == 1
    assert new["kind"] == "docx"
    assert new["blocks"][0] == {"type": "heading", "text": "一、背景", "level": 1}
    assert new["blocks"][1]["text"] == "背景正文。"
    # 入参不被修改
    assert item["blocks"][1]["text"].startswith("本报告数据取自")


# ---------------------------------------------------------------------------
# 5. 干净产物零改动（191 条非元话语产物必须逐字节不变）
# ---------------------------------------------------------------------------
CLEAN = [
    "本报告基于一份涵盖党政党网时政人事的综合性材料撰写。",
    "材料中提到，2026年10月10日“法通”网正式上线运行。",
    "2024年全国供应链促进指数为0.66，同比上升0.03。",
    "材料中未提及2027年的规划安排。",
    "该数据来源于材料测试结果，试样在300℃下保温2小时。",
]


@pytest.mark.parametrize("text", CLEAN)
def test_clean_text_is_byte_identical(text):
    new, dropped = strip_text(text)
    assert dropped == 0
    assert new == text


def test_clean_item_is_identical():
    item = {"kind": "docx", "blocks": [
        {"type": "heading", "text": "一、背景", "level": 1},
        {"type": "paragraph", "text": CLEAN[1]},
    ]}
    new, dropped = strip_self_reference(item)
    assert dropped == 0
    assert new == item


# ---------------------------------------------------------------------------
# 6. split_sentences 的性质
# ---------------------------------------------------------------------------
def test_split_sentences_roundtrip():
    text = "甲。乙！丙？丁；戊\n己"
    parts = split_sentences(text)
    assert "".join(parts) == text, parts


def test_empty_is_clean():
    assert strip_text("") == ("", 0)
    assert strip_self_reference({"kind": "docx"})[1] == 0


# ---------------------------------------------------------------------------
# 7. ⑤ 报告自指：**只摘主语，不删句**（2026-11-02 全量实测）
# ---------------------------------------------------------------------------
def test_report_subject_rewrites_without_dropping_the_sentence():
    """`本报告的数据取自《X》` → `数据取自《X》`：出处全部保留。

    为什么不能删整句：idx 91「问题五：数据来源与统计口径说明」实测 138 个有效
    字符，整句删掉只剩 96 ⇒ 跌破 `MIN_CONTENT_CHARS=120` ⇒ `content_amount`
    判 fail。门禁判得对，是「删」这个处置错了。
    """
    text = "本报告的数据取自《中国区域金融运行报告（2023）》。覆盖范围为2022年各区域。"
    new, dropped = strip_text(text)
    assert dropped == 0
    assert new == "数据取自《中国区域金融运行报告（2023）》。覆盖范围为2022年各区域。"


def test_report_subject_never_invents_wording():
    """原文的动词形态必须原样保留 —— 不许统一换成「来源于」。

    第一版把整句换成「数据来源于X」，遇到原文「来源为」就产出
    「数据来源于为X」这种病句（本测试就是那个 bug 的回归钉）。
    """
    new, _ = strip_text("本报告的数据来源为材料文件m.txt。")
    assert "来源于为" not in new
    new2, _ = strip_text("本报告的数据全部来源于国家统计局。")
    assert new2 == "数据全部来源于国家统计局。"


def test_report_subject_hit_by_line_judge_would_be_wrong():
    """`looks_like_self_reference` **不认** ⑤。

    它供补写层做**整行剔除**用；若把 ⑤ 也算进去，写好的
    「数据来源与统计口径说明」整行会被丢掉。
    """
    from bonsai_office.textquality import looks_like_self_reference

    assert looks_like_self_reference("本报告的数据取自《X》。") == ""
    # 但门禁侧 ⑤ 必须命中（用户真的能在产物里看到「本报告」）
    from bonsai_office.gates.instruction_echo import find_self_reference

    assert find_self_reference(["本报告的数据取自《X》。"])


def test_report_subject_is_idempotent():
    text = "本报告的数据取自《X》。正文一。"
    once, _ = strip_text(text)
    twice, _ = strip_text(once)
    assert once == twice
