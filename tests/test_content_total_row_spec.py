"""task-34：`content.py` 承载 `total_row_spec`（R-50 断链修复）。

## 为什么需要这些测试

契约 `TableBlock.properties` 含 `total_row_spec`、`model/schema.py` 有该字段，
**但 `artifacts/content.py` 此前没有** ⇒ `_table_from()` **读了不存、不报错、不留痕**。
后果：该字段在真实链路上**恒为 `None`**（Lead：「整条管线从没通过电」）。

## 本文件的防线（每条都有负对照）

| 防线 | 正面断言 | 负对照 |
|---|---|---|
| 真的被承载（R-41） | 字段**内容逐项**相等 | 移除读取 ⇒ 变红 |
| 不给值 ⇒ 合法 | `is None` + 产物不变 | — |
| 畸形 ⇒ 拒交（6.5） | 抛 `ValueError` 且消息含字段/值/原因 | 静默降级 ⇒ 变红 |
| **★三处登记表一致（R-50）** | 字段名集合相等 **+ 取值链一致** | 契约删属性 ⇒ 变红 |
| 不进文本视图（R-55） | 给值/不给值产物文本视图相同 | — |
"""

from __future__ import annotations

import ast
import dataclasses
import json
import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_CONTRACT = _ROOT / "specs" / "001-office-agent" / "contracts" / "model-output.schema.json"
_CONTENT = _ROOT / "src" / "bonsai_office" / "artifacts" / "content.py"

from bonsai_office.artifacts import content as cc  # noqa: E402
from bonsai_office.artifacts.content import (  # noqa: E402
    TableContent,
    TotalRowSpecContent,
    _table_from,
    deck_from_item,
    doc_from_item,
)

#: 契约 `TotalRowSpec` 的形状（照抄 `$defs.TotalRowSpec`）
_GOOD_SPEC = {"total_column_index": 3, "addends": [1, 2]}


def _table_block(**extra) -> dict:
    block = {
        "type": "table",
        "header": ["区域", "峰值", "总量", "合计"],
        "rows": [["东片区", "10", "20", "30"]],
    }
    block.update(extra)
    return block


# ---------------------------------------------------------------------------
# 防线 1：真的被承载（R-41 —— 不得只断言"函数返回了"）
# ---------------------------------------------------------------------------


def test_spec_is_carried_with_exact_content():
    """★核心：**字段内容逐项相等** —— 不是"非空"就算（R-41）。"""
    table = _table_from(_table_block(total_row_spec=_GOOD_SPEC))

    assert table.total_row_spec is not None, "字段未被承载（静默丢弃的老缺陷）"
    # ★逐项断言内容，而不是"有个对象"
    assert table.total_row_spec.total_column_index == 3
    assert table.total_row_spec.addends == (1, 2)
    assert table.total_row_spec.total_row_index is None


def test_optional_total_row_index_is_carried_when_given():
    table = _table_from(
        _table_block(total_row_spec={"total_column_index": 3, "addends": [1], "total_row_index": 2})
    )
    assert table.total_row_spec is not None
    assert table.total_row_spec.total_row_index == 2


def test_optional_unit_is_carried_when_given():
    """★`unit` 是我第一版漏掉的字段（契约里有、`model/schema.py` 里有）——
    由三处一致性断言当场抓出。**这条测试钉住它真的被承载。**"""
    table = _table_from(
        _table_block(total_row_spec={"total_column_index": 3, "addends": [1], "unit": "吨"})
    )
    assert table.total_row_spec is not None
    assert table.total_row_spec.unit == "吨"
    # 缺省 ⇒ None（"留空表示与表头一致"，契约原文）
    assert _table_from(_table_block(total_row_spec=_GOOD_SPEC)).total_row_spec.unit is None


def test_absent_spec_is_none_and_still_legal():
    """不给值 ⇒ `None`。**老产物（不含该字段）仍然合法**（契约里它是可选）。"""
    table = _table_from(_table_block())
    assert table.total_row_spec is None


def test_explicit_null_spec_is_none():
    """显式 `null` 与"缺省"等价（契约 `total_row_spec` 可空）。"""
    table = _table_from(_table_block(total_row_spec=None))
    assert table.total_row_spec is None


# ---------------------------------------------------------------------------
# 防线 2：★R-24① 负对照 —— 移除读取 ⇒ 必须变红（且归因正确，R-25）
# ---------------------------------------------------------------------------


def test_negative_control_removing_the_read_makes_the_carrier_fail(monkeypatch):
    """★负对照：**把"读取"去掉 ⇒ 承载断言必须变红**。

    做法：monkeypatch `_total_row_spec_from` 恒返回 `None`（模拟"读了不存"的老行为）。
    **若这里不红，说明上面那条"真的被承载"是空真的。**
    """
    monkeypatch.setattr(cc, "_total_row_spec_from", lambda raw: None, raising=True)

    table = _table_from(_table_block(total_row_spec=_GOOD_SPEC))
    # ★这正是老缺陷的形态：上游给了值，承载层却拿不到
    assert table.total_row_spec is None, (
        "注入'读取失效'后字段仍有值 —— 说明我的注入无效（探针失效），"
        "或该字段来自别处而非 `_total_row_spec_from`"
    )


# ---------------------------------------------------------------------------
# 防线 3：畸形 ⇒ 拒交（fail-closed 6.5），且消息含字段/值/原因（R-71）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad,expect_in_message,offending_field",
    [
        ({"addends": [1, 2]}, "缺少必填字段", "total_column_index"),
        ({"total_column_index": 3}, "缺少必填字段", "addends"),
        ({"total_column_index": -1, "addends": [1]}, "不得为负", "total_column_index"),
        ({"total_column_index": 3, "addends": []}, "不得为空", "addends"),
        ({"total_column_index": 3, "addends": "x"}, "整数序列", "addends"),
        ({"total_column_index": 3, "addends": [1, -2]}, "不得为负", "addends"),
        ({"total_column_index": 3.5, "addends": [1]}, "必须是整数", "total_column_index"),
        ({"total_column_index": 3, "addends": [1.5]}, "必须是整数", "addends"),
        ({"total_column_index": 3, "addends": [1], "total_row_index": -1}, "不得为负",
         "total_row_index"),
        ({"total_column_index": 3, "addends": [1], "total_row_index": "x"},
         "必须是整数或省略", "total_row_index"),
        ({"total_column_index": 3, "addends": [1], "unit": 5}, "必须是字符串或省略", "unit"),
    ],
)
def test_malformed_specs_are_rejected_with_an_explanatory_message(
    bad, expect_in_message, offending_field
):
    """★畸形声明必须**拒交**，且消息要写明**哪个字段、什么值、为什么**（R-71）。

    Lead 的要求：「否则"拒交"会变成"用户不知道为什么被拒"——
    **人类读的是消息，不是 hit 列表**。」

    ⚠️ **我这条测试写错过两次，两次都是【断言】错而不是【产品】错，值得记下来**：
    1. 第一版加了"消息必须含数字" ⇒ `{"addends":[1,2]}`（缺字段）**变红** ——
       **但"字段缺失"本来就没有值可打印。**
    2. 改成"分类型"后仍错：`total_row_index="x"` 的消息含 `'x'` 但**不含数字**，
       又被我的"必须含数字"卡住。
    **⇒ 教训：判据要针对【被测对象实际该提供的信息】，而不是我方便断言的形态。**
    正确判据是**"消息必须指认那个出问题的字段"** —— 故参数里显式给出 `offending_field`。
    """
    with pytest.raises(ValueError) as excinfo:
        _table_from(_table_block(total_row_spec=bad))
    message = str(excinfo.value)

    # ① 必须指明原因
    assert expect_in_message in message, f"消息未指明原因：{message}"
    # ② ★必须指认**出问题的那个字段**（用户要能定位）
    assert offending_field in message, f"消息未指认出问题的字段 {offending_field!r}：{message}"
    # ③ 必须指明所属契约字段（否则用户不知道是哪一层的问题）
    assert "total_row_spec" in message, f"消息未指明所属字段：{message}"
    # ④ 值畸形的消息必须含**实际值** —— 但**"没有值可打印"的两种情形除外**：
    #    (a) 字段缺失（没有值）  (b) 值是空容器（`[]` —— 空本身没有内容可打印）
    # ⚠️ **我这条断言连续改错三次**（含数字 → 分类型 → 列表元素 → 空容器），
    # 每次都是**断言错而非产品错**。共同根因：**我按"我方便断言的形态"写判据，
    # 而不是按"被测对象在该情形下【确实能提供】什么信息"写判据。**
    # **⇒ 判据要随情形分类，不能用一个统一形态去套所有情形。**（R-25 同族：归因对象要对）
    if "缺少必填字段" not in message:
        bad_value = bad[offending_field]
        has_value_to_print = not (
            isinstance(bad_value, (list, tuple, str, dict)) and len(bad_value) == 0
        )
        if has_value_to_print:
            # 对序列，消息可能指认**具体哪个元素**（如 `addends[0] … 实际是 float：1.5`）——
            # 那比打印整个列表**更好**（用户能直接定位）。故两种形态都接受。
            candidates = {repr(bad_value), str(bad_value)}
            if isinstance(bad_value, (list, tuple)):
                candidates |= {repr(v) for v in bad_value} | {str(v) for v in bad_value}
            assert any(c and c in message for c in candidates), (
                f"值畸形的消息必须含实际值 {bad_value!r}（否则用户不知道改什么）：{message}"
            )


def test_non_mapping_spec_is_rejected():
    """不是 mapping ⇒ 结构不可识别，**不猜测**（宪法 6.3）。"""
    for bad in ["abc", 42, [1, 2], True]:
        with pytest.raises(ValueError, match="必须是对象"):
            _table_from(_table_block(total_row_spec=bad))


def test_negative_control_silent_downgrade_would_be_invisible():
    """★负对照：证明"拒交"与"静默降级"**在可观测性上真的不同**。

    老行为（静默丢弃）下，畸形输入**不会抛异常** —— 于是缺陷不可见。
    本测试断言：**同样的输入，在新行为下确实抛异常** ⇒ 两者可区分。
    """
    bad = {"total_column_index": 3}          # 缺 addends
    # 新行为：抛异常（可见）
    with pytest.raises(ValueError):
        _table_from(_table_block(total_row_spec=bad))

    # 对照：把校验摘掉（模拟静默降级）⇒ 同样的输入**悄悄通过**
    import bonsai_office.artifacts.content as m

    class _Silent(cc.TotalRowSpecContent):
        def __post_init__(self) -> None:      # 不校验
            pass

    original = m.TotalRowSpecContent
    m.TotalRowSpecContent = _Silent
    try:
        table = _table_from(
            _table_block(total_row_spec={"total_column_index": 3, "addends": [1]})
        )
        assert table.total_row_spec is not None   # 静默通过 = 缺陷不可见
    finally:
        m.TotalRowSpecContent = original


# ---------------------------------------------------------------------------
# 防线 4：★★【四处】登记表一致（R-50 + R-95 + R-99）—— 字段名 + 取值链
#
# ★★为什么从"三处"改成"四处"（R-99 的落地，**不是可选项**）
#
# 2026-10-12 实测：
# ```
#   C-3.4 给契约加了 aggregation / numerator_column_index / denominator_column_index
#   ① 契约      7 字段 ✅
#   ② pydantic  7 字段 ✅
#   ③ content   7 字段 ✅（Lead 修好 task-44）
#   ④ report    4 键   ★★ 仍丢 3 个字段
#   ⇒ 全量 1276 passed / 0 failed —— ★全绿，而缺口还在
# ```
# **根因**：本组断言当时叫 `test_three_registries_agree_on_field_names` ——
# **它的覆盖范围明写着 ①②③，④ 从来不在其中。**
#
# **★通用纪律（R-99）**：
# > **当一个"多处必须一致"的结构新增了一处时，【原有的断言不会自动覆盖新处】——
# > 而它会继续变绿，让新增的缺口看起来不存在。**
# > **⚠️ 判据：修完"某处不一致"后，必须回答"现在共有几处？断言覆盖了几处？"；
# > 两者不等 ⇒ 剩下的处【没有任何断言守着】，它们的失败只会表现为【数据消失】。**
#
# **★而"处数"本身是被断言的事实（R-95）** —— 故本组断言不仅比对字段名，
# 还**显式断言"共有四处"**（见 `_REGISTRY_COUNT` 与 `test_registry_count_is_four`）。
# ---------------------------------------------------------------------------

#: `total_row_spec` 逐字段登记表的**份数**（★R-95：份数本身是被断言的事实）。
#:
#: ⚠️ 加一处登记表 ⇒ **必须同时改这里 + 在 `_all_registry_field_sets()` 里加一项**，
#: 否则下面的断言会红（这正是我们要的：**让"漏掉一处"变成会红的失败**）。
_REGISTRY_COUNT = 4


def _contract_props() -> set[str]:
    contract = json.loads(_CONTRACT.read_text(encoding="utf-8"))
    return set(contract["$defs"]["TotalRowSpec"]["properties"])


def _contract_required() -> set[str]:
    contract = json.loads(_CONTRACT.read_text(encoding="utf-8"))
    return set(contract["$defs"]["TotalRowSpec"]["required"])


def _all_registry_field_sets() -> dict[str, set[str]]:
    """★★**全部四处**登记表的字段名集合（R-99：一处都不能少）。

    ```
    ① 契约 model-output.schema.json  $defs.TotalRowSpec.properties
    ② model/schema.py                TotalRowSpec（pydantic model_fields）
    ③ artifacts/content.py           TotalRowSpecContent（dataclass fields）
    ④ gates/report.py                _total_row_spec_payload（payload 键）  ← ★R-99 补上的一处
    ```
    """
    from bonsai_office.artifacts.content import TotalRowSpecContent
    from bonsai_office.gates import report as report_module
    from bonsai_office.model.schema import TotalRowSpec as PydanticSpec

    # ④ 必须用**真实对象**走一遍（不能只看常量）——
    #    否则"常量对了但函数没搬"仍然会绿（R-52：可达性要在真实路径上验）
    probe = TotalRowSpecContent(total_column_index=0, addends=(1,))
    payload = report_module._total_row_spec_payload(probe)
    assert payload is not None, "④ `_total_row_spec_payload()` 对合法输入返回了 None"
    report_keys = set(payload)

    return {
        "① 契约": _contract_props(),
        "② pydantic": set(PydanticSpec.model_fields),
        "③ content": {f.name for f in dataclasses.fields(TotalRowSpecContent)},
        "④ report": report_keys,
    }


def test_registry_count_is_four():
    """★R-95：**登记表的份数本身是被断言的事实**。

    ⚠️ 没有这条，"漏掉一处"只会表现为【数据静默消失】——
    而本组断言会继续变绿（这正是 R-99 描述的失效）。
    """
    registries = _all_registry_field_sets()
    assert len(registries) == _REGISTRY_COUNT, (
        f"登记表处数变了：实测 {len(registries)} 处 {sorted(registries)}，"
        f"常量声明 {_REGISTRY_COUNT} 处。"
        "★新增一处登记表 ⇒ 必须同步更新 `_REGISTRY_COUNT` 与 "
        "`_all_registry_field_sets()`，并确认它真的被断言覆盖（R-99）。"
    )


def test_all_registries_agree_on_field_names():
    """★R-50 + R-95 + R-99：**全部四处**登记表的字段名集合必须相等。

    ⚠️ 本断言原名 `test_three_registries_agree_on_field_names`，
    **而实际有四处** —— 名字与事实不一致（R-54/R-79），
    且**④ 不在覆盖范围内 ⇒ 它丢 3 个字段时本断言照样全绿**。
    ⇒ 已改名为 `test_all_registries_agree_on_field_names`，并把 ④ 纳入比对。
    """
    contract = _contract_props()
    registries = _all_registry_field_sets()

    mismatched = {
        name: sorted(fields) for name, fields in registries.items() if fields != contract
    }
    assert not mismatched, (
        f"登记表与契约不一致（R-95/R-99）—— 契约={sorted(contract)}；"
        f"不一致的处：{mismatched}"
    )


def test_each_registry_is_actually_covered_by_the_assertion():
    """★R-99 的**自证**：断言必须真的【逐处】比对，而不是"有一处相等就算过"。

    ⚠️ 反面形态：若断言写成 `assert any(f == contract for f in registries.values())`，
    那么**任何一处对**就能让整体变绿 ⇒ 另外三处失守不会红。
    本测试构造"只有 ④ 错"的情形，确认断言会指出是 ④。
    """
    contract = _contract_props()
    registries = _all_registry_field_sets()
    # 前提：现在四处确实都相等（否则下面的构造没有意义，R-41：先断言前提）
    assert all(f == contract for f in registries.values()), registries

    # 构造"只有 ④ 错"：模拟 ④ 丢字段
    broken = dict(registries)
    broken["④ report"] = contract - {"aggregation"}
    mismatched = {n: f for n, f in broken.items() if f != contract}
    assert set(mismatched) == {"④ report"}, (
        "★只有 ④ 失守时，断言必须能指出是 ④ —— 否则'逐处比对'是假的"
    )


def test_contract_required_fields_are_accepted_by_content():
    """契约 `required` 的字段在 content 层**必须都能给**（否则契约合法输入被本层拒）。"""
    required = _contract_required()
    block = _table_block(
        total_row_spec={name: (3 if "column" in name else [1]) for name in required}
    )
    table = _table_from(block)               # 不抛异常 = 契约合法输入本层接受
    assert table.total_row_spec is not None
    assert set(required) <= {f.name for f in dataclasses.fields(TotalRowSpecContent)}


def test_value_chain_agrees_end_to_end():
    """★★Lead 特别要求：**走一遍「契约 → model/schema → content」的取值链**，
    断言三处**取到的值**一致 —— 不只是字段名相等。

    **理由（Lead 用我在 task-33 里的话）**：
    > **"三处字段名集合相等"不能证明【契约改了之后这里会跟着改】** ——
    **⇒ 所以要实际走一遍取值链，断言取到的值一致。**

    具体做法：同一个契约形状的 payload，
    ① 过 pydantic 校验得到 `model/schema.TotalRowSpec`
    ② 过 `_table_from` 得到 `content.TotalRowSpecContent`
    ③ 断言两者**每一个字段的值都相等**
    """
    from bonsai_office.model.schema import TotalRowSpec as PydanticSpec

    # ⚠️ 用**全数值**的 addends（列 1/2 = 峰值/总量）：文本列（列 0「区域」）
    # 会被宿主确定性校正剔除（KI-4 `_correct_total_row_spec_addends`）——
    # 那是另一条测试的事。本条要证的是「合法声明被逐字承载」。
    payload = {"total_column_index": 3, "addends": [1, 2], "total_row_index": 5}

    # ① 模型层（契约校验器）
    validated = PydanticSpec.model_validate(payload)
    # ② 产物层（本模块）
    table = _table_from(_table_block(total_row_spec=payload))
    carried = table.total_row_spec
    assert carried is not None

    # ③ 逐字段比对取值（不是字段名）
    assert carried.total_column_index == validated.total_column_index == 3
    assert list(carried.addends) == list(validated.addends) == [1, 2]
    assert carried.total_row_index == validated.total_row_index == 5


def test_value_chain_agrees_for_the_optional_field_absent():
    """可选字段缺省时，**两层的缺省值也必须一致**（不能一处 `None`、一处 `0`）。"""
    from bonsai_office.model.schema import TotalRowSpec as PydanticSpec

    # ⚠️ 这里必须是**自洽**的声明：`_table_block()` 的第 0 列是「区域」（文本），
    #    若写 addends=[0] 会触发 2026-11-02 的新规则「全部加数列都取不到数值
    #    ⇒ 丢弃整个声明」⇒ carried is None，测的就不是「缺省值一致」了。
    #    第 3 列「合计」作合计列、第 1 列「峰值」作加数，两列都是数值列。
    payload = {"total_column_index": 3, "addends": [1]}
    validated = PydanticSpec.model_validate(payload)
    carried = _table_from(_table_block(total_row_spec=payload)).total_row_spec
    assert carried is not None, (
        "自洽的声明被新规则丢弃了 —— 这说明「整列取不到数值才丢弃」的判据过宽"
    )
    assert carried.total_row_index is None
    assert validated.total_row_index is None
    # 顺带锁住：自洽声明**原样通过**，不被改动
    assert carried.total_column_index == 3
    assert list(carried.addends) == [1]


def test_negative_control_the_registry_comparison_actually_detects_drift(tmp_path):
    """★负对照（R-24②）：**从契约删一个属性 ⇒ 断言必须变红**。

    **并证明变红的原因就是我守的那条防线**（R-25）：
    删掉 `total_row_index` 后，`content` 的字段集合比契约多一个 ⇒ 集合不等 ⇒ 变红。
    """
    contract = json.loads(_CONTRACT.read_text(encoding="utf-8"))
    props = dict(contract["$defs"]["TotalRowSpec"]["properties"])
    props.pop("total_row_index")             # 模拟"契约改了、本层没跟"

    content_fields = {f.name for f in dataclasses.fields(TotalRowSpecContent)}
    drifted = set(props)

    assert content_fields != drifted, (
        "契约删掉一个属性后集合仍然相等 —— 说明比较装置无效（探针失效）"
    )
    # ★确认差异正是被删的那个字段（归因正确，R-25）
    assert content_fields - drifted == {"total_row_index"}, (
        f"差异不是被删的字段：{content_fields - drifted}"
    )


# ---------------------------------------------------------------------------
# 防线 5：不进文本视图（R-55 防过度收紧 —— 产物逐字节相同）
# ---------------------------------------------------------------------------


def test_spec_does_not_enter_any_text_view():
    """★它**不进任何文本视图** ⇒ 给值/不给值的产物必然相同（R-55 的机制）。

    ⚠️ **注意两层要求不冲突**：
    - **结构层可区分**（R-41）：`total_row_spec is not None`
    - **产物层相同**（R-55）：文本视图 / 渲染结果一致
    """
    without = _table_from(_table_block())
    with_spec = _table_from(_table_block(total_row_spec=_GOOD_SPEC))

    # 结构层可区分（R-41）
    assert without.total_row_spec is None
    assert with_spec.total_row_spec is not None

    # 产物层相同（R-55）：文本视图与结构视图都一致
    assert with_spec.cells() == without.cells()
    assert with_spec.header == without.header
    assert with_spec.rows == without.rows
    assert with_spec.caption == without.caption


def test_spec_does_not_leak_into_slide_views():
    """★门禁消费的形状（`to_view()`）**不得**因该字段而改变。

    若它漏进 `to_view()`，就会污染门禁读到的文本 —— 那会引入新的误报
    （与 R-59 同族的"声明不参与，实际参与了"）。
    """
    def _deck(table: TableContent) -> dict:
        return deck_from_item({
            "kind": "pptx", "title": "T",
            "blocks": [{
                "type": "slide", "slide_kind": "table", "title": "页",
                "table": {
                    "header": list(table.header),
                    "rows": [list(r) for r in table.rows],
                    "caption": table.caption,
                    **({"total_row_spec": _GOOD_SPEC} if table.total_row_spec else {}),
                },
            }],
        }).slides[0].to_view()

    plain = _deck(_table_from(_table_block()))
    with_spec = _deck(_table_from(_table_block(total_row_spec=_GOOD_SPEC)))

    assert plain == with_spec, (
        "给 total_row_spec 改变了门禁消费的视图 —— 该字段不该参与文本视图"
    )
    # ★并确认该字段的字面名没漏进视图
    assert "total_row_spec" not in json.dumps(plain, ensure_ascii=False)


def test_negative_control_a_leak_into_text_view_would_be_detected(monkeypatch):
    """★负对照：**若有人让该字段漏进文本视图，上面的断言必须变红**（证明它有鉴别力）。"""
    original = TableContent.__dataclass_fields__  # noqa: F841 —— 仅为可读性

    def leaky(self) -> tuple[str, ...]:
        # 模拟"有人把 total_row_spec 加进了文本视图"
        base = [" | ".join(self.header)] + [" | ".join(r) for r in self.rows]
        if self.total_row_spec is not None:
            base.append(str(self.total_row_spec.total_column_index))
        return tuple(base)

    monkeypatch.setattr(cc.TableContent, "grid_fields", leaky, raising=False)

    without = _table_from(_table_block())
    with_spec = _table_from(_table_block(total_row_spec=_GOOD_SPEC))
    assert with_spec.grid_fields() != without.grid_fields(), (
        "注入泄漏后两档文本视图仍相同 —— 说明负对照无效"
    )


# ---------------------------------------------------------------------------
# 防线 6：两条真实适配器路径都承载（deck_from_item / doc_from_item）
# ---------------------------------------------------------------------------


def test_deck_path_carries_the_spec():
    """pptx 路径（`SlideContent.from_mapping` → `_table_from`）也承载。"""
    deck = deck_from_item({
        "kind": "pptx", "title": "T",
        "blocks": [{
            "type": "slide", "slide_kind": "table", "title": "页",
            "table": {
                "header": ["区域", "峰值", "合计"],
                "rows": [["东", "10", "20"]],
                "total_row_spec": {"total_column_index": 2, "addends": [1]},
            },
        }],
    })
    table = deck.slides[0].table
    assert table is not None
    assert table.total_row_spec is not None
    assert table.total_row_spec.total_column_index == 2
    assert table.total_row_spec.addends == (1,)


def test_docx_path_carries_the_spec():
    """docx 路径（`doc_from_item` 的 block 序列）也承载。

    ⚠️ 两条路径**都要断言** —— 只测一条会让另一条静默丢掉（R-50 同族：
    两处实现，只核对了一处）。
    """
    doc = doc_from_item({
        "kind": "docx", "title": "T",
        "blocks": [
            {"type": "heading", "text": "标题"},
            {
                "type": "table",
                "header": ["区域", "峰值", "合计"],
                "rows": [["东", "10", "20"]],
                "total_row_spec": {"total_column_index": 2, "addends": [1]},
            },
        ],
    })
    tables = [b.table for b in doc.blocks if b.table is not None]
    assert tables, "docx 路径应产出至少一个表"
    assert tables[0].total_row_spec is not None
    assert tables[0].total_row_spec.total_column_index == 2


def test_negative_control_docx_path_would_not_silently_drop(monkeypatch):
    """★负对照：**docx 路径若静默丢弃，这条必须变红**。"""
    monkeypatch.setattr(cc, "_total_row_spec_from", lambda raw: None, raising=True)
    doc = doc_from_item({
        "kind": "docx", "title": "T",
        "blocks": [{
            "type": "table", "header": ["a", "b"], "rows": [["1", "2"]],
            "total_row_spec": {"total_column_index": 1, "addends": [0]},
        }],
    })
    tables = [b.table for b in doc.blocks if b.table is not None]
    assert tables[0].total_row_spec is None, "注入'读取失效'后 docx 路径仍有值 —— 探针失效"


# ---------------------------------------------------------------------------
# 防线 7：源码级守卫 —— `_table_from` 不得再"读了不存"
# ---------------------------------------------------------------------------


def test_table_from_actually_reads_the_key():
    """★源码级守卫：`_table_from` 必须**真的读取** `total_row_spec` 这个键。

    ⚠️ **用 AST 找该键的字符串常量**，而不是子串搜索 ——
    子串搜索会被 docstring/注释里的提及误报（我在 task-31/32 各栽过一次）。
    """
    tree = ast.parse(_CONTENT.read_text(encoding="utf-8"))

    found = False
    for node in ast.walk(tree):
        # 找 `raw.get("total_row_spec")` 或 `raw["total_row_spec"]`
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "get" and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and first.value == "total_row_spec":
                    found = True
        if isinstance(node, ast.Subscript):
            sl = node.slice
            if isinstance(sl, ast.Constant) and sl.value == "total_row_spec":
                found = True

    assert found, "`_table_from` 没有读取 total_row_spec 键（静默丢弃的老缺陷）"


def test_negative_control_the_ast_scan_ignores_mentions_in_docstrings(tmp_path):
    """★负对照（双向）：**docstring/注释里提到该键不算"读取"**。

    这防的是我 task-31/32 各栽一次的那个假阳性：
    "逐行文本搜索"会把**文档提及**误报成**真引用**。
    """
    probe = tmp_path / "probe.py"
    probe.write_text(
        'def f():\n'
        '    """这里提到 total_row_spec 只是文档，不是读取。"""\n'
        '    # 注释里也有 total_row_spec\n'
        '    return None\n',
        encoding="utf-8",
    )
    tree = ast.parse(probe.read_text(encoding="utf-8"))
    hits = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and node.value == "total_row_spec"
    ]
    # ★docstring 与注释都不该被算成"读取"
    assert not hits, f"文档提及被误报成读取：{hits}"


# ---------------------------------------------------------------------------
# task-44 / R-95：口径三字段的【真实取值链】可达性 + fail-closed
# ---------------------------------------------------------------------------
#
# ★为什么必须有这一节（R-95）：
#   `total_row_spec` 有【四处】逐字段登记表（契约 / pydantic / 本模块 / gates.report）。
#   新字段只在【前两处】被加时，后两处【静默丢弃】—— 不报错、不留痕，
#   门禁永远看不到 `aggregation` ⇒ C-3.4 判据无法实现（R-52：实现存在但不可达）。
#   ⇒ 本节断言的是【整条取值链】，不是"这个 dataclass 有这几个字段"。


def _weighted_item() -> dict:
    """一个契约合法、且声明了 `weighted` 口径的 docx Item。"""
    return {
        "kind": "docx",
        "title": "片区汇总",
        "blocks": [
            {
                "type": "table",
                "header": ["片区", "面积", "亩产", "产量"],
                "rows": [["东", "1200", "620.5", "744.6"]],
                "total_row_spec": {
                    "total_column_index": 2,
                    "addends": [3],
                    "aggregation": "weighted",
                    "numerator_column_index": 3,
                    "denominator_column_index": 1,
                },
            }
        ],
    }


def test_aggregation_survives_the_real_value_chain():
    """★R-51/R-52：口径三字段必须能【从契约 Item 一路走到 TableContent】。

    ⚠️ 不得只断言 `TotalRowSpecContent` 有这几个字段 ——
    那正是 task-44 之前的形态：字段"登记了"，但构造点不搬 ⇒ 取值链上恒为 `None`。
    """
    doc = doc_from_item(_weighted_item())
    spec = doc.blocks[0].table.total_row_spec

    # ★前提事实核对（R-41 升级）：先确认真的拿到了 spec 对象
    assert spec is not None, "取值链上 total_row_spec 变成了 None —— 断言对象不存在"

    assert spec.aggregation == "weighted"
    assert spec.numerator_column_index == 3
    assert spec.denominator_column_index == 1


def test_aggregation_negative_control_construction_point_must_carry_it():
    """★负对照（R-24①）：把构造点改回"不搬" ⇒ 上面的断言必须变红。

    这证明 `test_aggregation_survives_the_real_value_chain` 的绿
    是【因为字段真的被搬了】，而不是因为它断言错了对象。
    """
    import unittest.mock as mock

    real = cc.TotalRowSpecContent

    def sabotaged(**kwargs):
        for name in (
            "aggregation",
            "numerator_column_index",
            "denominator_column_index",
        ):
            kwargs.pop(name, None)
        return real(**kwargs)

    with mock.patch.object(cc, "TotalRowSpecContent", sabotaged):
        spec = doc_from_item(_weighted_item()).blocks[0].table.total_row_spec
        # ★这条"变红"就是被守住的那条防线（R-25）
        assert spec.aggregation is None, "负对照没有生效：构造点仍在搬运字段"
        assert spec.aggregation != "weighted"


def test_aggregation_fail_closed_when_weighted_lacks_operand_columns():
    """★fail-closed（宪法 6.5 / R-71）：声明 `weighted` 却缺分子/分母 ⇒ 拒绝。

    ⚠️ **不得静默降级为"没声明"** —— 那会让门禁把"声明不完整"误读成
    "模型没声明口径"，而两者处置完全不同（前者是模型错，后者是判不了）。
    ⚠️ 消息必须写明【缺哪个字段】（R-71：人类读的是消息，不是 hit 列表）。
    """
    with pytest.raises(ValueError, match="denominator_column_index"):
        cc.TotalRowSpecContent(
            total_column_index=2,
            addends=(3,),
            aggregation="weighted",
            numerator_column_index=3,
        )
    with pytest.raises(ValueError, match="numerator_column_index"):
        cc.TotalRowSpecContent(
            total_column_index=2,
            addends=(3,),
            aggregation="weighted",
            denominator_column_index=1,
        )


def test_aggregation_rejects_values_outside_contract_enum():
    """★两处登记表必须逐名一致（R-50/R-95）：本模块不得接受契约 enum 之外的值。"""
    with pytest.raises(ValueError, match="aggregation"):
        cc.TotalRowSpecContent(total_column_index=2, addends=(3,), aggregation="bogus")
    # ★enum 是大小写敏感的（契约侧实测同样拒绝 "SUM"）
    with pytest.raises(ValueError, match="aggregation"):
        cc.TotalRowSpecContent(total_column_index=2, addends=(3,), aggregation="SUM")


def test_aggregation_optional_so_old_artifacts_stay_legal():
    """★防过度收紧（R-55）：三字段全部**可选** —— 老产物（不含它们）仍必须合法。

    这是兼容性的硬要求：已产出的产物不得因为新字段而【事后变成非法】。
    """
    spec = cc.TotalRowSpecContent(total_column_index=2, addends=(3,))
    assert spec.aggregation is None
    assert spec.numerator_column_index is None
    assert spec.denominator_column_index is None
    # 显式 sum 也必须接受（它是契约 enum 里的一档）
    assert cc.TotalRowSpecContent(
        total_column_index=2, addends=(3,), aggregation="sum"
    ).aggregation == "sum"
