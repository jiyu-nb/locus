"""docx 补表的「合数格」守卫：`+64,156` 这类把几个数捏成一格的写法不得进产物。"""

from __future__ import annotations

import json

from bonsai_office.topup_expand import _cell_looks_merged, _drop_merged_rows, add_docx_table_section


def test_merged_cell_detects_comma_joined_numbers():
    assert _cell_looks_merged("+64,156") is True
    assert _cell_looks_merged("64,156") is True
    assert _cell_looks_merged("1240、1185、1063") is True
    assert _cell_looks_merged("3.1/4.8/12.6") is True


def test_merged_cell_detects_leading_plus():
    assert _cell_looks_merged("+1240") is True
    assert _cell_looks_merged("＋2") is True


def test_plain_values_are_kept():
    for value in ["156 人次", "12.6 万条", "96.5%", "356 万元", "1.8 小时", ""]:
        assert _cell_looks_merged(value) is False, value


def test_drop_merged_rows_keeps_only_clean_rows():
    table = {
        "header": ["指标", "数值"],
        "rows": [
            ["培训人次", "+38,64,156"],
            ["内训场次", "9 场"],
            ["客户工单", "1063 个"],
        ],
    }
    cleaned, dropped = _drop_merged_rows(table)
    assert dropped == ["+38,64,156"]
    assert [row[0] for row in cleaned["rows"]] == ["内训场次", "客户工单"]


def test_section_rejects_table_when_every_row_is_merged():
    calls: list[str] = []

    def fake_generate(_prompt: str, _budget: int) -> str:
        calls.append("x")
        return json.dumps(
            {
                "title": "主要指标",
                "header": ["指标", "数值"],
                "rows": [["培训人次", "+38,64,156"], ["内训场次", "+2,4,9"]],
            },
            ensure_ascii=False,
        )

    material = "培训人次 38 人，64 人，156 人。内训场次 2 场，4 场，9 场。"
    item = {"type": "docx", "blocks": [{"type": "heading", "text": "一、总体情况"}]}
    new_item, stats = add_docx_table_section(
        item, generate_fn=fake_generate, material=material, max_rounds=1
    )
    assert stats["table_added"] is False
    assert stats["dropped_merged_cells"] == ["+38,64,156", "+2,4,9"]
    assert any("捏在一格" in reason for reason in stats["rejected"])
    assert new_item == item
    assert len(calls) == 1


def test_section_adds_table_when_a_clean_row_survives():
    def fake_generate(_prompt: str, _budget: int) -> str:
        return json.dumps(
            {
                "title": "主要指标",
                "header": ["指标", "数值"],
                "rows": [["培训人次", "+38,64,156"], ["内训场次", "9 场"], ["覆盖人次", "156 人次"]],
            },
            ensure_ascii=False,
        )

    material = (
        "三、培训体系搭建：开展内训 9 场，覆盖 156 人次，考核通过率 92%。"
        "一季度内训 2 场，二季度 4 场。"
    )
    item = {"type": "docx", "blocks": [{"type": "heading", "text": "一、总体情况"},
                                       {"type": "paragraph", "text": "正文"}]}
    new_item, stats = add_docx_table_section(
        item, generate_fn=fake_generate, material=material, max_rounds=1
    )
    assert stats["table_added"] is True
    tables = [b for b in new_item["blocks"] if b.get("type") == "table"]
    assert len(tables) == 1
    assert tables[0]["rows"] == [["内训场次", "9 场"], ["覆盖人次", "156 人次"]]
