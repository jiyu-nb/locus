"""表格页里的**裸年份单元格**必须拦下（它不是排版问题，是 provenance 的可溯源问题）。

## 缺陷（2026-11-04，idx 190 实测）

补页层补出的表格页把年份单独写成一格：

```
年份  | 总产值     | 备注
2019  | 4.5万亿元  | 两位数增长
2022  | 6.7万亿元  | 两位数增长
```

`provenance` 的日期豁免认的是"年份**连同**上下文/「年」字"的形态；**孤立四位数**
会被读成一个数据值 ⇒ 整份产物报「4 个数字无法溯源」（2019/2022/2023/2024）。

修法选的是**写法**而不是判据：重写这一页（提示词明确要求「年份要连同『年』字一起写」），
**不放宽 provenance**——孤立四位数在一份数据表里确实可能是真实数据值，判据不能自己猜。
"""
from __future__ import annotations

from bonsai_office.topup_expand import _table_block_or_none


def _table(rows, header=("年份", "总产值", "备注")):
    return {"title": "产业规模走势", "header": list(header), "rows": [list(r) for r in rows]}


def test_bare_year_cell_is_rejected() -> None:
    block, why = _table_block_or_none(
        _table([("2019", "4.5万亿元", "两位数增长"), ("2022", "6.7万亿元", "两位数增长")]),
        allowed_numbers={"2019", "2022", "4.5", "6.7"},
        existing_titles=[], existing_texts=[],
    )
    assert block is None
    assert "裸年份" in why and "2019年" in why


def test_year_with_suffix_is_fine() -> None:
    block, why = _table_block_or_none(
        _table([("2019年", "4.5万亿元", "两位数增长"), ("2022年", "6.7万亿元", "两位数增长")]),
        allowed_numbers={"2019年", "2019", "2022年", "2022", "4.5", "6.7"},
        existing_titles=[], existing_texts=[],
    )
    assert block is not None, why


def test_non_year_numbers_are_not_affected() -> None:
    """`4.5` / `120` 这类不是四位数年份的值不受本判据影响。"""
    block, why = _table_block_or_none(
        _table([("华东", "120", "增长"), ("华南", "80", "持平")],
               header=("区域", "项目数", "备注")),
        allowed_numbers={"120", "80"},
        existing_titles=[], existing_texts=[],
    )
    assert block is not None, why
