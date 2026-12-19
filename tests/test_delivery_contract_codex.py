import json

import pytest

from bonsai_office.model import schema
from bonsai_office.model.delivery import delivery_contract_problem


def _out(kind, blocks):
    return schema.loads_model_output(json.dumps({
        "items": [{
            "checklist_item_id": "x",
            "kind": kind,
            "title": "t",
            "blocks": blocks,
        }]
    }))


def _slide(slide_kind, **kwargs):
    return {"type": "slide", "slide_kind": slide_kind, "title": slide_kind, **kwargs}


def _table():
    return {"type": "table", "header": ["项目", "数值"], "rows": [["收入", "1"]]}


def test_pptx_one_page_is_rejected():
    out = _out("pptx", [_slide("cover")])
    assert "1 页" in (delivery_contract_problem(out, kind="pptx") or "")


def test_pptx_two_pages_with_content_is_ok():
    out = _out("pptx", [_slide("cover"), _slide("content", paragraph="正文内容")])
    assert delivery_contract_problem(out, kind="pptx") is None


def test_pptx_one_content_page_is_not_enough():
    out = _out("pptx", [_slide("content", paragraph="正文内容")])
    assert "1 页" in (delivery_contract_problem(out, kind="pptx") or "")


def test_pptx_wants_table_requires_slide_table():
    out = _out("pptx", [_slide("cover"), _slide("content", paragraph="正文内容")])
    assert "没有 table 块" in (delivery_contract_problem(out, kind="pptx", wants_table=True) or "")


def test_pptx_table_slide_satisfies_table_intent():
    out = _out("pptx", [_slide("cover"), _slide("table", table=_table())])
    assert delivery_contract_problem(out, kind="pptx", wants_table=True) is None


def test_docx_wants_table_requires_table_block():
    out = _out("docx", [{"type": "paragraph", "text": "正文"}])
    assert "没有 table 块" in (delivery_contract_problem(out, kind="docx", wants_table=True) or "")


def test_docx_with_table_passes():
    out = _out("docx", [{"type": "paragraph", "text": "正文"}, _table()])
    assert delivery_contract_problem(out, kind="docx", wants_table=True) is None


def test_table_not_requested_does_not_force_table():
    out = _out("docx", [{"type": "paragraph", "text": "正文"}])
    assert delivery_contract_problem(out, kind="docx", wants_table=False) is None


def test_empty_items_is_rejected():
    out = schema.loads_model_output('{"items": []}')
    assert "items 为空" in (delivery_contract_problem(out, kind="pptx") or "")


def test_chart_does_not_get_table_requirement():
    out = _out("chart", [{
        "type": "chart", "chart_type": "bar", "categories": ["a", "b", "c"],
        "series": [{"name": "s", "values": [1, 2, 3]}],
    }])
    assert delivery_contract_problem(out, kind="chart", wants_table=True) is None
