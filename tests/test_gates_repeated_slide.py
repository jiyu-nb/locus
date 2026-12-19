"""task-39：`repeated_slide` 的单位措辞与"空 token 集合"的**确定理由**（R-54）。"""

from __future__ import annotations

from bonsai_office.gates import repetition as RP


def test_unit_wording_is_page_for_pptx() -> None:
    slides = [{"kind": "content", "title": "a", "paragraphs": ["甲 乙 丙"]},
              {"kind": "content", "title": "b", "paragraphs": ["丁 戊 己"]}]
    detail = RP.check(slides, unit="页")["detail"]
    assert "对页" in detail and "节" not in detail, detail


def test_unit_wording_is_section_for_docx() -> None:
    views = [{"kind": "content", "title": "a", "paragraphs": ["甲 乙 丙"]},
             {"kind": "content", "title": "b", "paragraphs": ["丁 戊 己"]}]
    detail = RP.check(views, unit="节")["detail"]
    assert "对节" in detail, detail
    assert "页" not in detail, detail


def test_empty_token_set_reason_distinguishes_no_text_from_untokenized() -> None:
    """★R-54：理由必须**确定** —— 区分"这节没有文本"与"分词口径没覆盖"。

    ⚠️ 修复前只有一句「token 集合为空，无定义（0/0）」：
    **状态对，但读者无法判断该去修产物还是修判据**（R-42 家族）。
    """
    # (a) 该节**根本没有文本**
    no_text = RP.check(
        [{"kind": "content", "title": "", "paragraphs": [""]},
         {"kind": "content", "title": "b", "paragraphs": ["甲 乙 丙"]}],
        unit="节",
    )
    assert no_text["status"] == "not_checked"
    assert "没有任何文本" in no_text["detail"], no_text["detail"]
    assert "确定可判的产物侧事实" in no_text["detail"]

    # (b) 该节**有文本但分词后无 token**
    untokenized = RP.check(
        [{"kind": "content", "title": "", "paragraphs": ["--- | ---"]},
         {"kind": "content", "title": "b", "paragraphs": ["甲 乙 丙"]}],
        unit="节",
    )
    assert untokenized["status"] == "not_checked"
    assert "有文本但分词后无 token" in untokenized["detail"], untokenized["detail"]
    assert "判据侧缺口" in untokenized["detail"]


def test_empty_token_set_reason_reports_scanned_volume() -> None:
    """★R-54：detail 必须报**扫描量**。"""
    result = RP.check(
        [{"kind": "content", "title": "", "paragraphs": [""]},
         {"kind": "content", "title": "b", "paragraphs": ["甲 乙 丙"]}],
        unit="节",
    )
    assert "扫描 2 节" in result["detail"], result["detail"]
