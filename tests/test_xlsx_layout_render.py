from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook
from openpyxl.styles import Alignment
import pytest

from bonsai_office.artifacts.content import SheetContent, TableContent
from bonsai_office.artifacts.xlsx_writer import write_xlsx
from bonsai_office.gates.render import check


def _sample() -> SheetContent:
    return SheetContent(
        title="布局回归",
        blocks=(
            TableContent(
                caption="指标汇总",
                header=("指标名称", "数值", "说明"),
                rows=(("南大2020届毕业生平均薪酬", "17万元", "名校公布数据"),),
            ),
        ),
    )


def test_writer_layout_removes_actual_excel_text_overlap(tmp_path: Path) -> None:
    fixed_path = write_xlsx(_sample(), tmp_path / "fixed.xlsx")
    fixed = check(fixed_path)
    if fixed["status"] == "not_checked":
        pytest.skip("LibreOffice render probe unavailable")
    assert fixed["status"] == "pass", fixed
    assert fixed.get("hits") in (None, [])

    # Negative control: reproduce the old default-width, no-wrap formatting.
    workbook = load_workbook(fixed_path)
    worksheet = workbook.active
    for column in "ABC":
        worksheet.column_dimensions[column].width = 8.43
    for row in worksheet.iter_rows():
        for cell in row:
            cell.alignment = Alignment(wrap_text=False)
    old_path = tmp_path / "old-default-width.xlsx"
    workbook.save(old_path)
    old = check(old_path)
    if old["status"] == "not_checked":
        pytest.skip("LibreOffice render probe unavailable")
    assert old["status"] == "fail", old
    assert any("南大2020届毕业生平均薪酬" in hit for hit in old.get("hits", []))
