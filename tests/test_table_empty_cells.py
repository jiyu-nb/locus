"""表格页的**整行/整列全空**是排版噪声（去掉），数据中间的空格仍拒（内容缺失）。

## 缺陷（2026-11-04，idx 59 实测）

补页层两轮生成的表格页都被判「存在空单元格」⇒ `real_table` 永远补不上：

```
条目 pptx-01：表格页未采纳（存在空单元格）
```

真实原因是模型多打了一条**整行空**的尾行。整行全空 / 整列全空不携带任何信息，
是排版噪声；把它们当成"内容缺失"退掉整页，等于让一个多打的空行否决整张表。
"""
from __future__ import annotations

from bonsai_office.topup_expand import _table_block_or_none

_NUMS = {"2026", "9", "16", "10", "1"}


def _t(header, rows):
    return {"title": "运河通航节点", "header": list(header), "rows": [list(r) for r in rows]}


def test_empty_trailing_row_is_dropped_not_fatal() -> None:
    block, why = _table_block_or_none(
        _t(["时间", "事件", "类别"], [
            ("2026年9月16日", "运河通航", "通航"),
            ("2026年10月1日", "试运行", "运行"),
            ("", "", ""),
        ]),
        allowed_numbers=_NUMS, existing_titles=[], existing_texts=[],
    )
    assert block is not None, why
    assert len(block["table"]["rows"]) == 2


def test_all_empty_column_is_dropped() -> None:
    block, why = _table_block_or_none(
        _t(["时间", "事件", "备注"], [
            ("2026年9月16日", "运河通航", ""),
            ("2026年10月1日", "试运行", ""),
        ]),
        allowed_numbers=_NUMS, existing_titles=[], existing_texts=[],
    )
    assert block is not None, why
    assert block["table"]["header"] == ["时间", "事件"]
    assert block["table"]["rows"][0] == ["2026年9月16日", "运河通航"]


def test_empty_cell_inside_data_still_rejected() -> None:
    """夹在数据中间的空格子仍然是"该有值的地方没有值"，照旧拒。

    这里拒的**方式**是"那一列基本没填 ⇒ 剪掉 ⇒ 只剩一列 ⇒ 撑不起表头"，
    结论与"拒"一致；判据不因为剪列而放宽（一列的表不是表）。
    """
    block, why = _table_block_or_none(
        _t(["时间", "事件"], [("2026年9月16日", ""), ("2026年10月1日", "运行")]),
        allowed_numbers=_NUMS, existing_titles=[], existing_texts=[],
    )
    assert block is None
    assert "至少需要两列" in why or "空单元格" in why


def test_sparse_column_with_enough_other_rows_keeps_page() -> None:
    """三行里两行填满 ⇒ 剪列后仍可成表（这一页能用，不是"内容缺失"）。"""
    block, why = _table_block_or_none(
        _t(["时间", "事件", "备注"], [
            ("2026年9月16日", "运河通航", ""),
            ("2026年10月1日", "试运行", ""),
            ("2026年9月16日", "交工验收", "灵山县"),
        ]),
        allowed_numbers=_NUMS, existing_titles=[], existing_texts=[],
    )
    assert block is not None, why
    assert block["table"]["header"] == ["时间", "事件"]
    assert len(block["table"]["rows"]) == 3      # 备注列被剪掉，三行都完整


def test_dropping_columns_cannot_leave_a_one_column_table() -> None:
    block, why = _table_block_or_none(
        _t(["时间", "备注"], [("2026年9月16日", ""), ("2026年10月1日", "")]),
        allowed_numbers=_NUMS, existing_titles=[], existing_texts=[],
    )
    assert block is None
    assert "至少需要两列" in why or "表头列数不足" in why
