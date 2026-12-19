"""合计节宿主兜底（`model/total_section.py`）：补节判据、文案、字数口径。

## 三个必须钉住的东西

1. **只在请求点名时才动手** —— 191 条不命中「加总」的请求，产物必须逐字节不变。
2. **文案不许编数** —— 材料没有金额就明说无法加总；有金额只能照录。
3. **字数必须够 `MIN_CONTENT_CHARS`（120 个**有效字符**）** ——
   第一版用 `len()` 判，实测补出来的节有效字符只有 **108** ⇒ `content_amount` fail
   ⇒ 该页进补写集合 ⇒ 补写把 5 页写得很像 ⇒ `repeated_slide` pass→fail ⇒
   整批回滚 ⇒ 原本补够的 4 页又变短（idx 191）。**一个 `len()` 的连锁退化。**
"""
from __future__ import annotations

import pytest

from bonsai_office.config import MIN_CONTENT_CHARS
from bonsai_office.gates.content_amount import count_content_chars
from bonsai_office.model import total_section


# ---------------------------------------------------------------------------
# 1. 触发判据：只在请求点名「加总」时动手
# ---------------------------------------------------------------------------
def _docx_item():
    return {
        "kind": "docx",
        "blocks": [
            {"type": "heading", "text": "一、背景", "level": 1},
            {"type": "paragraph", "text": "正文" * 80},
        ],
    }


def _pptx_item(*, closing_total: bool = False):
    blocks = [
        {"type": "slide", "slide_kind": "cover", "title": "封面"},
        {"type": "slide", "slide_kind": "content", "title": "一、背景", "paragraph": "正文"},
        {"type": "slide", "slide_kind": "content", "title": "二、展望", "paragraph": "正文"},
    ]
    if closing_total:
        blocks.append({"type": "slide", "slide_kind": "closing", "title": "合计"})
    else:
        blocks.append({"type": "slide", "slide_kind": "closing", "title": "谢谢"})
    return {"kind": "pptx", "blocks": blocks}


def test_docx_gets_a_total_section():
    new, info = total_section.ensure_total_section(
        _docx_item(), request="最后加一节合计，把各项金额加总。", materials_text="")
    assert info is not None
    headings = [b["text"] for b in new["blocks"] if b["type"] == "heading"]
    assert headings[-1] == total_section.TOTAL_TITLE


def test_pptx_total_page_goes_before_closing():
    new, info = total_section.ensure_total_section(
        _pptx_item(), request="最后一页加一页合计，把各项金额加总。", materials_text="")
    assert info is not None
    titles = [b.get("title") for b in new["blocks"]]
    assert titles[-1] == "谢谢", "封底必须留在最后"
    assert titles[-2] == total_section.TOTAL_TITLE


def test_no_request_no_change():
    item = _docx_item()
    new, info = total_section.ensure_total_section(item, request="写成一份报告。")
    assert info is None
    assert new == item


def test_already_has_total_section_is_untouched():
    item = _docx_item()
    item["blocks"].append({"type": "heading", "text": "合计", "level": 1})
    item["blocks"].append({"type": "paragraph", "text": "本节合计。"})
    new, info = total_section.ensure_total_section(
        item, request="最后加一节合计，把各项金额加总。")
    assert info is None, "已经有合计节就不能再补一节"
    assert new == item


def test_closing_page_that_is_the_total_is_not_doubled():
    """封底本身就是合计页时**不许再补** —— 两页合计比缺一页更糟。"""
    item = _pptx_item(closing_total=True)
    new, info = total_section.ensure_total_section(
        item, request="最后一页加一页合计，把各项金额加总。")
    assert info is None, "封底已是合计 ⇒ 不得再补一节"
    assert new == item


@pytest.mark.parametrize("kind", ["chart", "xlsx"])
def test_never_touches_chart_or_xlsx(kind):
    item = {"kind": kind, "blocks": [{"type": "slide", "title": "一"}]}
    new, info = total_section.ensure_total_section(
        item, request="最后加一节合计，把各项金额加总。")
    assert info is None
    assert new == item


# ---------------------------------------------------------------------------
# 2. 文案：不编数
# ---------------------------------------------------------------------------
def test_no_amounts_says_so_plainly():
    body = total_section.total_body("这份材料没有任何金额数据。")
    assert "无法加总" in body
    assert "未提供任何金额数据" in body


def test_amounts_are_quoted_verbatim():
    body = total_section.total_body("全年收入 1.2亿元，支出 8000万元，利润 300万元。")
    assert "1.2亿元" in body
    assert "8000万元" in body
    assert "无法给出合计数" in body


def test_body_never_invents_a_sum():
    """材料里 3 个数，正文**不许**出现它们的和（1.2 亿 + 8000 万 + 300 万 = 2.03 亿）。

    ⚠️ 只断言**和的字面量**，不断言 `2亿` —— 后者是 `1.2亿元` 的子串，
    那样的断言会假红（我第一版就是这么写的，已改）。
    """
    body = total_section.total_body("全年收入 1.2亿元，支出 8000万元，利润 300万元。")
    for fake in ("2.03亿", "20300万", "203,000,000"):
        assert fake not in body
    # 三个原值必须都在（照录）
    for real in ("1.2亿元", "8000万元", "300万元"):
        assert real in body


# ---------------------------------------------------------------------------
# 3. 字数：必须按**有效字符**达到 MIN_CONTENT_CHARS
# ---------------------------------------------------------------------------
def test_body_meets_min_content_chars_by_effective_count():
    for materials in ("", "全年收入 1.2亿元，支出 8000万元。"):
        body = total_section.total_body(materials)
        assert count_content_chars(body) >= MIN_CONTENT_CHARS, (
            f"补出来的节会被 content_amount 判 fail：{count_content_chars(body)} < "
            f"{MIN_CONTENT_CHARS}")


def test_len_would_have_passed_while_effective_count_failed():
    """把那个 `len()` 缺陷钉死：正文里标点很多，`len()` 够而有效字符不够。"""
    body = "，。；：、！？" * 20
    assert len(body) >= MIN_CONTENT_CHARS
    assert count_content_chars(body) == 0, "这组断言的前提：标点不计入有效字符"


def test_effective_chars_matches_gate_counter():
    """本地计数与门禁计数**必须逐串相同**（不许各写一套后放任漂移）。

    模型层不能 import 门禁层（宪法 6.2），所以只能各存一份实现 ——
    这条测试就是那份"只能靠测试保证的一致"。
    """
    samples = [
        "",
        "材料未提供任何金额数据，无法加总。",
        "全年收入1.2亿元，支出8000万元。",
        "ABC 123 中文，标点：不、计。",
        "（括号）【方括号】《书名》",
        total_section.total_body(""),
        total_section.total_body("收入 3.4亿元。"),
    ]
    for sample in samples:
        assert total_section.count_effective_chars(sample) == count_content_chars(sample), (
            sample[:40])


# ---------------------------------------------------------------------------
# ★ki7（2026-11-05）P1-D-191：引文不许切在词中
#   191 实测：材料首行是 121 字论文标题（无句末标点），旧实现取首行后按字符
#   硬切 30 字 ⇒ `Modeling bounded well-being ind`（indices 被切在词中）。
#   修法（ERRATA-p1d 定稿）：优先取正文句 / 以词或子句边界收尾。
# ---------------------------------------------------------------------------
_TITLE_191 = (
    "Modeling bounded well-being indices using Bayesian double generalized beta "
    "regression with spatial and temporal borrowing"
)
_BODY_191 = (
    "Health and well-being indices are widely used to assess population health "
    "outcomes and inform policy decisions. Individual-level assessment of "
    "well-being can be used to develop community-level indices."
)


def test_evidence_quote_skips_a_long_title_and_takes_a_body_sentence():
    quote = total_section._evidence_quote(_TITLE_191 + "\n\n" + _BODY_191)
    assert quote == "Health and well-being indices", repr(quote)
    assert not quote.startswith("Modeling"), repr(quote)


def test_evidence_quote_never_ends_inside_a_latin_word():
    line = "alpha beta gamma delta epsilon zeta eta theta"
    quote = total_section._evidence_quote(line, max_chars=18)
    assert quote.split()[-1] in line.split(), repr(quote)
    assert len(quote) <= 18, repr(quote)


def test_evidence_quote_short_first_line_is_unchanged():
    # 46 的形态：首行 15 字短标题 ⇒ 与旧实现逐字相同（46 不受本次修复影响）
    got = total_section._evidence_quote("一、“一报告两指数”权威发布\n正文若干")
    assert got == "一、“一报告两指数”权威发布", repr(got)


def test_evidence_quote_still_empty_when_nothing_usable():
    assert total_section._evidence_quote("") == ""
    assert total_section._evidence_quote("太短") == ""
