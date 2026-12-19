"""写坏的槽位（`>=n7`）在 docx / xlsx 路径上必须**先修再判**，不许整份拒绝。

## 现场（真实，全量 199 回归 idx 44，2026-11-14）

模型把 `{num:n7}` 写成 `>=n7`。pptx 路径早就把这种方言当槽位处理（先修再求值），
docx/xlsx 路径的**前置粗筛**只认合法文法 `{num:` ⇒ 跳过替换 ⇒ 守卫按 FR-024
拒绝 ⇒ **exit 3、零产物**。同一例此前（CTL）是 exit 1、有 docx 可看。

判据：**能确定性修的，就修；修完仍判不了，才拒。** 拒绝没有变松 ——
守卫仍拦一切残留，只是不该因为"前置筛子太窄"把可修复的活拒掉。

## 这三组测试守什么

1. `has_slot_marker` 同时认合法与写坏两种形态（判据只有一份，R-50）；
2. 有该 id ⇒ 修好并替换成数字（读者拿到正确值，不是占位符）；
3. 没有该 id ⇒ 仍然抛错（不静默放过）。
"""

from __future__ import annotations

import pytest

from bonsai_office.artifacts import slots as slots_module
from bonsai_office.artifacts.content import DocContent, SlideContent, TableContent
from bonsai_office.artifacts.docx_writer import (
    DocxWriteError,
    doc_has_slots,
    substitute_doc_slots,
)
from bonsai_office.artifacts.slots import has_slot_marker
from bonsai_office.artifacts.xlsx_writer import (
    XlsxWriteError,
    substitute_table_slots,
    table_has_slots,
)

#: 数字表条目形状（`numbers.render_slots_in_text` 取 `display` 照抄原文形态）
TABLE = {"n7": {"display": "3,475", "value": 3475.0, "unit": "万元"}}


@pytest.mark.parametrize(
    "text",
    ["营业收入 {num:n7} 万元", "营业收入 >=n7 万元", "合计 >=calc:sum(n1,n2),digits:2"],
)
def test_has_slot_marker_accepts_both_spellings(text: str) -> None:
    assert has_slot_marker(text) is True


@pytest.mark.parametrize("text", ["", "结果 >=50 分", "增长 12%", "见材料第 3 节", None])
def test_has_slot_marker_ignores_plain_text(text) -> None:
    assert has_slot_marker(text) is False


def _doc(paragraph: str) -> DocContent:
    return DocContent(
        title="季度报告",
        blocks=(
            SlideContent(
                slide_kind="content", title="收入", paragraph=paragraph, bullets=()
            ),
        ),
    )


def _table(cell: str) -> TableContent:
    return TableContent(header=("指标", "金额"), rows=(("营业收入", cell),), caption="")


def test_docx_sees_mangled_slot_so_substitution_runs() -> None:
    """前置粗筛必须认写坏的形态 —— 否则替换被跳过、守卫整份拒绝（idx 44）。"""
    assert doc_has_slots(_doc("营业收入 >=n7 万元")) is True


def test_docx_repairs_and_replaces_when_id_exists() -> None:
    doc = substitute_doc_slots(_doc("营业收入 {num:n7} 万元"), TABLE)
    text = doc.blocks[0].paragraph
    assert text == "营业收入 3,475 万元"


def test_docx_mangled_form_is_repaired_not_rejected() -> None:
    """这一条就是 idx 44 的复现：写成 `>=n7` 也必须能出数。"""
    doc = substitute_doc_slots(_doc("营业收入 >=n7 万元"), TABLE)
    assert doc.blocks[0].paragraph == "营业收入 3,475 万元"


def test_docx_missing_id_still_fails_loudly() -> None:
    """数字表里没有该 id ⇒ 仍然拒绝（不是静默留空）。"""
    with pytest.raises(DocxWriteError):
        substitute_doc_slots(_doc("营业收入 {num:n9} 万元"), TABLE)


def test_docx_text_without_markers_is_untouched() -> None:
    """没有标记的文本逐字不变（R-55：无槽位时走与改动前相同的路径）。

    断言**值相等**而不是对象同一：`substitute_doc_slots` 会重建数据类，
    但重建后每个字段必须逐字相同 —— 那才是「产物字节不变」的判据。
    对象同一性在这里是错的判据（任何 dataclass 重建都会让它变红）。
    """
    doc = _doc("营业收入 3,475 万元，同比增长 11.4%。")
    assert substitute_doc_slots(doc, {}) == doc


def test_xlsx_sees_mangled_slot_and_repairs() -> None:
    assert table_has_slots(_table(">=n7")) is True
    table = substitute_table_slots(_table(">=n7"), TABLE)
    assert table.rows[0][1] == "3,475"


def test_xlsx_missing_id_still_fails_loudly() -> None:
    with pytest.raises(XlsxWriteError):
        substitute_table_slots(_table(">=n9"), TABLE)


def test_single_judgement_source() -> None:
    """判据只有一份：`has_slot_marker` 是唯一入口，写入器不再各自筛。"""
    assert slots_module.has_slot_marker(">=n12345") is True
