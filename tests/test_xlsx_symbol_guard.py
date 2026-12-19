"""xlsx 符号格守卫回归：表格里「纯符号格」≥2 ⇒ 明确拒绝（不产出垃圾表）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from bonsai_office.artifacts.content import SheetContent, TableContent
from bonsai_office.artifacts.xlsx_writer import (
    XlsxWriteError,
    count_symbol_only_cells,
    render_sheet,
)


def test_count_symbol_only_cells() -> None:
    assert count_symbol_only_cells((("营业收入", "+", "+"),)) == 2
    assert count_symbol_only_cells((("营业收入", "2860", "3120"),)) == 0
    # `-` / `—` 是常见的「无数据」标注，不算垃圾格
    assert count_symbol_only_cells((("营业收入", "-", "—"),)) == 0


def test_render_sheet_refuses_symbol_only_table(tmp_path: Path) -> None:
    table = TableContent(
        header=("指标名称", "一季度", "二季度"),
        rows=(("营业收入", "+", "+"), ("营业成本", ">", ">")),
    )
    sheet = SheetContent(title="数据", blocks=(table,))
    with pytest.raises(XlsxWriteError) as error:
        render_sheet(sheet, tmp_path / "bad.xlsx")
    assert "只有符号" in str(error.value)
    assert not (tmp_path / "bad.xlsx").exists(), "拒绝时不得留下半成品"


def test_render_sheet_still_writes_normal_table(tmp_path: Path) -> None:
    table = TableContent(
        header=("季度", "营业收入", "营业成本"),
        rows=(("一季度", "2860", "1740"), ("二季度", "3120", "1905")),
    )
    sheet = SheetContent(title="数据", blocks=(table,))
    result = render_sheet(sheet, tmp_path / "ok.xlsx")
    assert result.path.exists()
    assert result.numeric_cells == 4
