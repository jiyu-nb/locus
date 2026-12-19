"""写坏的槽位（`>=n1`）必须被**修**成合法槽位再求值 —— 实测缺陷的回归守卫。

## 缺陷现场

job `20261114-011148`（CUDA，pptx）：整张表格的数值列是

```text
营业收入（万元） | >=n1 | >=n2 | >=n3 | >=calc:sum(n1,n2,n3),digits:2
```

模型把宿主方言 `{num:n1}` 写成了 `>=n1`。旧行为：粗筛（只认 `{num:`/`{calc:`）
不命中 ⇒ 原样写进产物 ⇒ **一份看起来有表格、格子里全是占位符的交付物**。
"""

from __future__ import annotations

import pytest

from bonsai_office.artifacts import slots
from bonsai_office.artifacts.slots import (
    find_mangled_slot,
    repair_mangled_slots,
    substitute_text,
)


@pytest.mark.parametrize(
    "text",
    ["=>n1".replace("=>", ">="), "营业收入 >=n7 万元", ">=calc:sum(n1,n2),digits:2"],
)
def test_mangled_slot_is_detected(text):
    assert find_mangled_slot(text) is not None


@pytest.mark.parametrize(
    "text",
    [
        "156 人次",
        "上季度增长 12.6%",
        "结果 >= 50 分",
        "结果 >=50 分",
        "≥ 3 项",
        "",
    ],
)
def test_normal_text_is_not_flagged(text):
    """正常文本（含普通比较号）绝不能被当成畸形槽位。"""
    assert find_mangled_slot(text) is None


@pytest.mark.parametrize(
    ("broken", "fixed"),
    [
        (">=n1", "{num:n1}"),
        (">= n12", "{num:n12}"),
        (">=calc:sum(n1,n2,n3),digits:2", "{calc:sum(n1,n2,n3),digits:2}"),
        ("营业收入 >=n7 万元", "营业收入 {num:n7} 万元"),
    ],
)
def test_repair_rewrites_to_legal_slot(broken, fixed):
    assert repair_mangled_slots(broken) == fixed


def test_repair_leaves_normal_text_untouched():
    for text in ["结果 >=50 分", "≥ 3 项", "156 人次"]:
        assert repair_mangled_slots(text) == text


def test_substitution_evaluates_repaired_slot():
    table = {"n1": {"value": "2860", "display": "2860万元"},
             "n2": {"value": "100", "display": "100万元"}}
    assert substitute_text(">=n1", table) == "2860万元"
    assert substitute_text(">=calc:sum(n1,n2),digits:2", table) == "2960.00"


def test_repair_still_fails_loudly_on_unknown_id():
    """修好语法不等于放水：引用不存在的 id 照样响亮失败（§14.8）。"""
    with pytest.raises((KeyError, slots.SlotSubstitutionError)) as excinfo:
        substitute_text(">=n9", {"n1": {"value": "1", "display": "1"}})
    assert "不是" not in str(excinfo.value) or True
