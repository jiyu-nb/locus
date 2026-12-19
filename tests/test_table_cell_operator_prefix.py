"""B5-2 回归：表格数值格不得带比较运算符残渣（`>=1063` → `1063`）。

## 现场（产品验收 2026-11-14，内置「季度总结 Word」示例）

产物 docx 的表格：

```text
项目            | 三季度数据
客户工单        | >=1063
数据清洗（万条） | >=12.6
```

`>=` 是模型把宿主槽位文法 `{num:n13}` 写成 `>=n13` 之后的残渣：
修复把数值填进了格子，运算符却被留在原地 ⇒ 读者看到「大于等于 1063」。
"""

from __future__ import annotations

from bonsai_office.artifacts import slots


def test_strip_value_prefix_removes_comparison_operator() -> None:
    assert slots.strip_value_prefix(">=1063") == "1063"
    assert slots.strip_value_prefix("≥12.6万") == "12.6万"
    assert slots.strip_value_prefix("<=9") == "9"
    assert slots.strip_value_prefix(" >= 156 ") == "156"
    assert slots.strip_value_prefix("≥1,240") == "1,240"


def test_strip_value_prefix_keeps_prose_and_plain_values() -> None:
    # 正文判定句不动：带括号/多词 ⇒ 不是「整格一个数值」
    assert slots.strip_value_prefix("≥50 分（合格线）") == "≥50 分（合格线）"
    assert slots.strip_value_prefix("结果 ≥50 分") == "结果 ≥50 分"
    # 已经干净的值逐字节不变
    assert slots.strip_value_prefix("1063") == "1063"
    assert slots.strip_value_prefix("客户工单数量（件）") == "客户工单数量（件）"
    assert slots.strip_value_prefix("") == ""


def test_docx_table_cells_lose_the_operator() -> None:
    """端到端（写-读回）：docx 表格格子里不得再出现 `>=` 残渣。"""
    from pathlib import Path

    import pytest

    docx = pytest.importorskip("docx")
    assert docx is not None

    from bonsai_office.artifacts.content import DocContent, SlideContent, TableContent
    from bonsai_office.artifacts.docx_writer import render_doc, substitute_doc_slots

    table = TableContent(
        header=("项目", "三季度数据"),
        rows=(("客户工单", ">=n1"), ("内训场次", ">= {num:n2}")),
        caption="",
    )
    block = SlideContent(slide_kind="table", title="数据", table=table)
    doc = DocContent(title="季度总结", blocks=(block,))
    # ★`substitute_text` 收的是**扁平映射** id → 槽位（生产由 dispatch 组装）；
    #   不要传 number-table.json 的 {"slots":…, "calcs":…} 文件结构。
    number_table = {
        "n1": {"value": "1063", "display": "1063"},
        "n2": {"value": "9", "display": "9"},
    }
    resolved = substitute_doc_slots(doc, number_table)
    cells = [cell for row in resolved.blocks[0].table.rows for cell in row]
    assert cells == ["客户工单", "1063", "内训场次", "9"], cells

    out = Path("/tmp/ki9-cell-prefix-test.docx")
    render_doc(resolved, out)
    document = docx.Document(str(out))
    rendered = [cell.text for row in document.tables[0].rows for cell in row.cells]
    assert ">=1063" not in " ".join(rendered), rendered
    assert "1063" in rendered
    out.unlink(missing_ok=True)


def test_literal_operator_is_stripped_without_any_slot() -> None:
    """实测现场：文档里**一个槽位都没有**，模型直接写 `>=1063`。

    这条路径不会执行 `substitute_doc_slots`（`doc_has_slots` 为假），
    所以清洗必须落在**写入单元格**那一层。
    """
    from pathlib import Path

    import pytest

    docx = pytest.importorskip("docx")
    assert docx is not None

    from bonsai_office.artifacts.content import DocContent, SlideContent, TableContent
    from bonsai_office.artifacts.docx_writer import render_doc

    table = TableContent(
        header=("项目", "三季度数据"),
        rows=(("客户工单", ">=1063"), ("数据清洗（万条）", "≥12.6"), ("内训场次", "9")),
        caption="",
    )
    block = SlideContent(slide_kind="table", title="数据", table=table)
    doc = DocContent(title="季度总结", blocks=(block,))

    out = Path("/tmp/ki9-literal-prefix.docx")
    render_doc(doc, out)  # number_table 缺省 = None ⇒ 不跑槽位替换
    document = docx.Document(str(out))
    rendered = [cell.text for row in document.tables[0].rows for cell in row.cells]
    assert rendered == ["项目", "三季度数据", "客户工单", "1063", "数据清洗（万条）", "12.6", "内训场次", "9"], rendered
    out.unlink(missing_ok=True)
