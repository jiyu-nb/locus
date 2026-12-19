"""表格页：完全重复的行必须去掉（否则 `repeated_slide` 的页内判据会打掉整份产物）。

## 缺陷（2026-11-04，idx 59 实测）

补页层给 idx 59 补出的表格页里，模型给了**两行一模一样**的数据：

```
2026年9月16日 | 运河通航 | 通航日期 | 灵山县 | 马道枢纽
2026年9月16日 | 运河通航 | 通航日期 | 灵山县 | 马道枢纽
```

`repeated_slide` 有一条**页内**判据（同一页里 ≥20 字完全重复的段），表格行会被
逐行读成段落 ⇒ 整份产物 `repeated_slide` fail ⇒ 补出来的 4 个内容页白补。

判据：只去**完全一致**（归一化空白后）的行，不改任何单元格、不编造；
去重后不足 2 行则整页不可用（交给下一轮重写）。
"""
from __future__ import annotations

from bonsai_office.topup_expand import _table_block_or_none

_NUMS = {"2026", "9", "16", "10", "1"}


def _build(rows, header=("时间", "事件", "类别")):
    return {
        "title": "运河通航关键节点",
        "header": list(header),
        "rows": [list(r) for r in rows],
    }


def test_exact_duplicate_rows_are_dropped() -> None:
    block, note = _table_block_or_none(
        _build([
            ("2026年9月16日", "运河通航", "通航日期"),
            ("2026年9月16日", "运河通航", "通航日期"),
            ("2026年10月1日", "试运行", "运行"),
        ]),
        allowed_numbers=_NUMS, existing_titles=[], existing_texts=[],
    )
    assert block is not None
    assert len(block["table"]["rows"]) == 2
    assert "去掉 1 行" in note


def test_all_rows_identical_means_page_unusable() -> None:
    block, why = _table_block_or_none(
        _build([
            ("2026年9月16日", "运河通航", "通航日期"),
            ("2026年9月16日", "运河通航", "通航日期"),
        ]),
        allowed_numbers=_NUMS, existing_titles=[], existing_texts=[],
    )
    assert block is None
    assert "数据行不足" in why


def test_distinct_rows_are_kept_untouched() -> None:
    rows = [
        ("2026年9月16日", "运河通航", "通航日期"),
        ("2026年10月1日", "试运行", "运行"),
    ]
    block, note = _table_block_or_none(
        _build(rows), allowed_numbers=_NUMS, existing_titles=[], existing_texts=[],
    )
    assert block is not None
    assert block["table"]["rows"] == [list(r) for r in rows]
    assert note == ""
