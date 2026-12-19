"""task-39：`placeholder_text` 的单位措辞（pptx=页 / docx=节）。"""

from __future__ import annotations

from bonsai_office.gates import placeholder as PL


def _clean_slides() -> list[dict]:
    return [
        {"kind": "content", "title": "第一章 产量", "paragraphs": ["东片区完成四百一十二产。"]},
        {"kind": "content", "title": "第二章 成本", "paragraphs": ["成本较去年下降三个百分点。"]},
    ]


def test_pptx_detail_says_page() -> None:
    detail = PL.check(_clean_slides(), unit="页")["detail"]
    assert "扫描 2 页" in detail, detail
    assert "节" not in detail, detail


def test_docx_detail_says_section() -> None:
    """★同名不同义：docx 的「节」不是 pptx 的「页」，措辞必须各用各的（R-54）。"""
    detail = PL.check(_clean_slides(), unit="节")["detail"]
    assert "扫描 2 节" in detail, detail
    assert "页" not in detail, detail


def test_hit_location_uses_the_same_unit() -> None:
    """命中项的定位也必须用对应单位（不能理由说节、命中说页）。"""
    slides = [{"kind": "content", "title": "标题", "paragraphs": ["这里有待填内容：XX公司"]}]
    result = PL.check(slides, unit="节")
    assert result["status"] == "fail", result["detail"]
    assert any("第1节" in hit for hit in result.get("hits", [])), result.get("hits")
