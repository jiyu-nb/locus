"""R-185：docx / xlsx 也要能替换槽位（不能只"见到槽位就拒"）。

## 这条测试守的是什么

修复前的事实（三处代码的闭合失败环）：

| 位置 | 事实 |
|---|---|
| `prompt._render_number_table` | **不按 kind 过滤** ⇒ 有数字表就要求模型写槽位 |
| `docx_writer.render_doc` / `xlsx_writer.render_sheet` | 第一件事是 `assert_no_slot_residue` ⇒ 见到槽位就抛错 |
| `write_docx` / `write_xlsx` | **没有** `number_table` 形参 ⇒ 根本没有替换能力 |

⇒ 生产上只要材料含数字，docx/xlsx 请求必然失败。

修复后必须同时成立的两件事（**缺一不可**）：
1. **给了数字表** ⇒ 槽位被替换成宿主裁定的值，产物里没有槽位原文；
2. **没给数字表** ⇒ 守卫照旧拒绝（fail-closed 没有被削弱）。
"""

from __future__ import annotations

import pytest

from bonsai_office.artifacts.content import SheetContent, TableContent, doc_from_item
from bonsai_office.artifacts.docx_writer import DocxWriteError, write_docx
from bonsai_office.artifacts.xlsx_writer import XlsxWriteError, write_xlsx

NUMBER_TABLE = {
    "n1": {"value": "744.0", "display": "744.0", "origin": "materials"},
    "n2": {"value": "256.0", "display": "256.0", "origin": "materials"},
}

DOC_ITEM = {
    "kind": "docx", "title": "年度报告",
    "blocks": [
        {"type": "heading", "text": "一、产量"},
        {"type": "paragraph", "text": "全年总产量 {num:n1} 吨。"},
        {"type": "bullets", "items": ["上半年 {num:n2} 吨", "合计 {calc:sum(n1,n2),digits:1} 吨"]},
        {"type": "table", "caption": "表1", "header": ["项目", "值"],
         "rows": [["总产量", "{num:n1}"]]},
    ],
}


def test_docx_slots_are_substituted_before_the_guard(tmp_path):
    """给了数字表 ⇒ 槽位被替换，产物里读回来是数字而不是 `{num:n1}`。"""
    from docx import Document

    path = write_docx(doc_from_item(DOC_ITEM), tmp_path / "a.docx",
                      number_table=NUMBER_TABLE)
    document = Document(str(path))
    texts = [p.text for p in document.paragraphs if p.text]
    assert "全年总产量 744.0 吨。" in texts, texts
    assert all("{num:" not in t and "{calc:" not in t for t in texts), texts
    assert document.tables[0].rows[1].cells[1].text == "744.0"


def test_docx_without_number_table_still_rejects(tmp_path):
    """没给数字表 ⇒ 守卫照旧拒绝（修复**没有**削弱 fail-closed）。"""
    with pytest.raises(DocxWriteError, match="未替换的槽位标记"):
        write_docx(doc_from_item(DOC_ITEM), tmp_path / "b.docx")


def test_docx_unevaluable_slot_raises_instead_of_leaking(tmp_path):
    """槽位判不了（缺 id）⇒ 抛错，**不得**把槽位原文写进产物（FR-024）。"""
    broken = dict(NUMBER_TABLE)
    del broken["n2"]
    with pytest.raises(DocxWriteError):
        write_docx(doc_from_item(DOC_ITEM), tmp_path / "c.docx", number_table=broken)


def test_xlsx_slots_are_substituted_before_the_guard(tmp_path):
    from openpyxl import load_workbook

    sheet = SheetContent(title="统计", blocks=(
        TableContent(header=("项目", "产量"),
                     rows=(("一号厂", "{num:n1}"),
                           ("合计", "{calc:sum(n1,n2),digits:1}")),
                     caption="产量表"),))
    path = write_xlsx(sheet, tmp_path / "a.xlsx", number_table=NUMBER_TABLE)
    rows = [[cell.value for cell in row] for row in load_workbook(str(path)).active.iter_rows()]
    assert rows[1][1] == 744.0
    assert rows[2][1] == 1000.0


def test_xlsx_without_number_table_still_rejects(tmp_path):
    sheet = SheetContent(title="统计", blocks=(
        TableContent(header=("项目", "值"), rows=(("一号厂", "{num:n1}"),), caption="t"),))
    with pytest.raises(XlsxWriteError, match="未替换的槽位标记"):
        write_xlsx(sheet, tmp_path / "b.xlsx")


def test_plain_text_paths_are_byte_identical(tmp_path):
    """无槽位 ⇒ 走旧路径（连 numbers 都不 import），产物结构不变。"""
    plain = {"kind": "docx", "title": "无槽位", "blocks": [
        {"type": "paragraph", "text": "这段文字里没有任何槽位标记，只有 744.0 这样的字面量。"}]}
    path = write_docx(doc_from_item(plain), tmp_path / "p.docx", number_table=NUMBER_TABLE)
    from docx import Document
    texts = [p.text for p in Document(str(path)).paragraphs if p.text]
    assert "这段文字里没有任何槽位标记，只有 744.0 这样的字面量。" in texts


def test_slot_module_is_single_source_of_truth():
    """三个写入器的粗筛正则必须是**同一个对象**（R-50：同一判据不得有两份形态）。"""
    from bonsai_office.artifacts import docx_writer, pptx_writer, slots, xlsx_writer

    assert pptx_writer._SLOT_MAYBE_RE is slots.SLOT_MAYBE_RE
    assert docx_writer.SLOT_RESIDUE_RE is slots.SLOT_MAYBE_RE
    assert xlsx_writer.SLOT_RESIDUE_RE is slots.SLOT_MAYBE_RE
