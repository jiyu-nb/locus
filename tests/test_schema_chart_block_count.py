"""`kind=chart` 条目必须恰好一个 chart 块（★R-326）。

## 为什么需要这个校验

`prod_eval.schema_for_kind("chart")` 早已给 `blocks` 加了 `minItems/maxItems = 1`，
但**实测证明 xgrammar 静默忽略了它**：用 `GrammarMatcher.accept_token` 逐 token 回放，
**两个 chart 块的字符串也被全部接受**（`~/sdd/grammar_chart_test.py` 可复现）。

⇒ 约束"写在 schema 里"≠"在文法里生效"。这是 `if/then` 被静默忽略（R-236）之后
的**同族第二例**。

## 后果（修复前）

基座留出集 110 条 chart 里 **5 条**产出 2/9/3/6 个 chart 块
⇒ 构建期 `chart_from_item` 抛 `ValueError` ⇒ 该条不可构建（**4.5pp** 白丢）。

## 修法与安全边界

把 `chart_from_item` 的**两条运行期守卫前移到契约层**，使其变成"契约错误"
从而触发**带说明的重试**。**只数 chart 块**，不约束其他块 —— 与
`chart_from_item` 只取 `charts[0]` 的既有语义严格对齐，**不引入新语义**。

## 零误伤的实测依据

训练集 1263 条 + 留出集 110 条 chart 金标签，
**每一条都恰好 1 个 chart 块**（分布 `{1: 1263}` / `{1: 110}`）。
"""
from __future__ import annotations

import pytest

from bonsai_office.model.schema import SchemaContractError, validate_model_output


def _chart(ctype: str = "bar", values: tuple[int, ...] = (1, 2, 3)) -> dict:
    return {
        "type": "chart", "chart_type": ctype, "title": "t",
        "categories": ["a", "b", "c"],
        "series": [{"name": "s", "values": list(values)}],
    }


def _item(blocks: list, kind: str = "chart") -> dict:
    return {
        "items": [{
            "checklist_item_id": "c1", "kind": kind,
            "title": "t", "blocks": blocks,
        }],
    }


def test_single_chart_block_passes():
    """正对照：恰好一个 chart 块必须通过（否则守卫过严）。"""
    out = validate_model_output(_item([_chart()]))
    assert out.items[0].kind == "chart"


def test_two_chart_blocks_rejected():
    """★核心：两个 chart 块必须被拒（修复前会被静默丢弃第一个之外的）。"""
    with pytest.raises(SchemaContractError) as ei:
        validate_model_output(_item([_chart("bar"), _chart("line", (4, 5, 6))]))
    msg = str(ei.value)
    assert "恰好包含一个" in msg
    assert "静默丢弃" in msg


def test_three_chart_blocks_rejected():
    """实测出现过 3/6/9 个 ⇒ 都要拒。"""
    with pytest.raises(SchemaContractError):
        validate_model_output(_item([_chart(), _chart(), _chart()]))


def test_zero_chart_blocks_rejected():
    """没有 chart 块的 chart 条目也必须拒（`chart_from_item` 原本就拒）。"""
    with pytest.raises(SchemaContractError) as ei:
        validate_model_output(_item([{"type": "paragraph", "text": "只有正文"}]))
    assert "恰好包含一个" in str(ei.value)


def test_extra_non_chart_blocks_are_allowed():
    """★安全边界：chart + heading/paragraph **必须仍通过**。

    这不是妥协 —— `chart_from_item` 的既有语义就是"只取 chart 块、忽略其他块"。
    本校验只把它的守卫前移，**不引入新语义**，所以这个形状必须保持可用
    （`tests/test_content_adapters.py::_adapter_sample` 就是这个形状）。
    """
    out = validate_model_output(_item([
        {"type": "heading", "text": "一、数据来源", "level": 1},
        {"type": "paragraph", "text": "数据来源于各片区上报。"},
        _chart(),
    ]))
    assert out.items[0].kind == "chart"


def test_other_kinds_unaffected():
    """docx 条目可以有多个 chart 块（图表在 docx 里是合法块类型）—— 不能被误伤。"""
    out = validate_model_output(_item([_chart(), _chart("line", (4, 5, 6))], kind="docx"))
    assert len(out.items[0].blocks) == 2


def test_error_message_tells_how_to_fix():
    """错误信息必须给出修法（重试时模型能看到这句话）。"""
    with pytest.raises(SchemaContractError) as ei:
        validate_model_output(_item([_chart(), _chart()]))
    assert "拆成独立的清单条目" in str(ei.value)
