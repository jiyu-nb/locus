"""门禁拿到的内容对象必须是**槽位替换后**的（与产物一致）。"""

from __future__ import annotations

from bonsai_office.artifacts.content import DeckContent, SlideContent, TableContent
from bonsai_office.orchestration.gate_content import content_for_gates


def _slot_deck() -> DeckContent:
    return DeckContent(
        title="汇报",
        slides=(
            SlideContent(
                slide_kind="table",
                title="主要指标",
                table=TableContent(
                    header=("指标", "一季度", "二季度", "合计"),
                    rows=(("营业收入（万元）", "{num:n1}", "{num:n2}", "{calc:sum(n1,n2),digits:2}"),),
                ),
            ),
        ),
    )


_TABLE = {
    "slots": {},
    "n1": {"value": "2860", "display": "2860"},
    "n2": {"value": "3120", "display": "3120"},
}


def test_deck_slots_are_substituted_for_gates():
    gate_view = content_for_gates(_slot_deck(), _TABLE)
    cells = gate_view.slides[0].table.rows[0]
    assert cells == ("营业收入（万元）", "2860", "3120", "5980.00")


def test_original_content_is_not_mutated():
    deck = _slot_deck()
    content_for_gates(deck, _TABLE)
    assert deck.slides[0].table.rows[0][1] == "{num:n1}"


def test_no_number_table_returns_same_object():
    deck = _slot_deck()
    assert content_for_gates(deck, None) is deck
    assert content_for_gates(deck, {}) is deck


def test_failure_falls_back_to_original():
    """替换失败（缺 id）⇒ 退回原对象，门禁照旧 fail-closed，不得放宽。"""
    deck = _slot_deck()
    assert content_for_gates(deck, {"n1": {"value": "1", "display": "1"}}) is deck


def test_mangled_slot_is_repaired_in_gate_view():
    deck = DeckContent(
        title="t",
        slides=(
            SlideContent(
                slide_kind="table",
                title="指标",
                table=TableContent(header=("指标", "一季度"), rows=(("营收", ">=n1"),)),
            ),
        ),
    )
    gate_view = content_for_gates(deck, {"n1": {"value": "2860", "display": "2860万元"}})
    assert gate_view.slides[0].table.rows[0][1] == "2860万元"
