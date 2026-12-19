"""R-292：`real_table` 的请求意图三态（`wants` / `declines` / `unknown`）。

## 缺陷

旧实现：请求**根本没要表格** + 产物没表格 + 无伪装 ⇒ `not_checked` ⇒
`not_checked` 是**阻断态** ⇒ `clean` 恒为 False。
⇒ **用户没要表，模型正确地没给表，却被判不可交付 —— 惩罚正确行为。**

修法：按请求意图三态判定
| 意图 | 无表时 |
|---|---|
| `wants` | `fail`（要了没产出，FR-016 要拦的正是这个） |
| `declines` / `unknown` | `pass`（没被要求的东西，没有不算缺陷） |
| 未提供请求 | `not_checked`（无任何依据，fail-closed） |

## ⚠️ 否定词必须单独处理

`_TABLE_INTENT_MARKERS` 含 `"表格"`，于是 **"不需要表格" 也会被判成 `wants`**。
若不处理否定，就会出现：用户明确不要表 → 模型没给表 → **判 fail**。
"""
from __future__ import annotations

import pytest

from bonsai_office.gates import real_table
from bonsai_office.gates.real_table import _request_table_intent


@pytest.mark.parametrize("request_text", [
    "这份材料需要变成一份书面报告，6 节以上，该有的表格要有。",
    "整理成报告，并给出统计表。",
    "把数据做成一张明细。",
    "输出一份台账。",
])
def test_intent_wants(request_text):
    assert _request_table_intent(request_text, None) == "wants"


@pytest.mark.parametrize("request_text", [
    "把这份材料整理成一份正式报告，分节写，数字要能溯源到材料。",
    "根据这份材料写一份情况报告，6 节以上，重要数字必须与材料对得上。",
    "",  # 空串
])
def test_intent_unknown_when_no_table_word(request_text):
    """★没提表格 ⇒ `unknown` ⇒ 无表时判 `pass`（不是缺陷）。"""
    assert _request_table_intent(request_text, None) == "unknown"


@pytest.mark.parametrize("request_text", [
    "把材料整理成报告，**不需要表格**。",
    "写一份情况报告，不用表格。",
    "整理成文档，无需表格。",
    "做个汇报，不要表格。",
    "分节写就行，不必加表。",
])
def test_intent_declines_on_negation(request_text):
    """★核心负对照：明确说"不要表格" ⇒ `declines`，**绝不能是 `wants`**。

    旧实现（`_request_wants_table`）在这里返回 True ⇒ 会把"正确地没给表"判成 fail。
    """
    assert _request_table_intent(request_text, None) == "declines"


def test_negation_beats_positive():
    """同时出现"要表"和"不要表"时，**否定优先**（用户最后的意思是不要）。"""
    assert _request_table_intent("不要表格，但可以给一张图表", None) == "declines"


def test_constraints_wants_overrides():
    """`constraints` 显式声明要表 ⇒ `wants`（结构化输入比文本更可靠）。"""
    assert _request_table_intent("随便写写", {"table": True}) == "wants"


def test_none_request_is_unknown_not_declines():
    """未提供请求 ⇒ `unknown`（调用方据此记 `not_checked`，fail-closed）。

    ⚠️ 不能返回 `declines` —— 那会让"没给请求"变成"用户不要表"，从而放过真实缺陷。
    """
    assert _request_table_intent(None, None) == "unknown"


def test_wants_table_helper_still_strict():
    """旧的宽松向 helper 语义**不变**（返回 False 绝不等于 pass）。"""
    assert real_table._request_wants_table(None, None) is False
    assert real_table._request_wants_table("随便写", None) is False
    assert real_table._request_wants_table("要表格", None) is True
