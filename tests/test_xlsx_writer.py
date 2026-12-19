"""task-37 / T053：xlsx 写入器 + 真实可达 + FR-019 写入侧边界。

## 本文件守什么（每条都有负对照）

| 防线 | 正面断言 | 负对照 |
|---|---|---|
| **★可达性**（§1.3 的坑） | 真实 `report._iter_tables()` 取到真实 `SheetContent` 的表 | 字段改名 ⇒ 取到 0 张 ⇒ 变红 |
| **签名对齐** `GENERATOR_SPECS` | `inspect.signature` 五项逐字一致 | 改名 ⇒ 断言变红 |
| **登记表一致**（R-50） | `unregistered_adapter_types() == []` | 摘掉 xlsx 适配器 ⇒ 报出缺口 |
| **表名清洗**（FR-024） | 非法字符/超长/空/重名都被确定性处理 | — |
| **★数值保真** | 写→读回与确定性重算一致 | 写成文本/四舍五入 ⇒ 变红 |
| **★写入器不判定** | 错合计**原样写入**（不被覆盖） | 若被覆盖 ⇒ 变红 |
| **块类型守卫** | 非 table 块响亮拒绝 | — |

## ⚠️ 本文件**不**断言"合计对不对"

**判定归 `gates/arithmetic`**（①核对侧）。理由见 `xlsx_writer.py` 的模块 docstring：
写入器若覆盖错合计 ⇒ 门禁判据**永远看不到不符** ⇒ 从"防线"退化成"永远 pass 的装饰"。
**★并且静默覆盖是 FR-024 明文禁止的。**
"""

from __future__ import annotations

import dataclasses
import inspect
from pathlib import Path

import pytest

from bonsai_office.artifacts import xlsx_writer as XW
from bonsai_office.artifacts.content import SheetContent, TableContent, xlsx_from_item
from bonsai_office.gates import report as gate_report
from bonsai_office.orchestration import dispatch

#: 一张带合计声明的表（`total_row_spec` 由 task-34 承载）
_TABLE = {
    "type": "table",
    "caption": "各片区产量",
    "header": ["片区", "面积", "产量", "亩产", "合计"],
    "rows": [
        ["东片区", "100", "600", "6.0", "700"],
        ["西片区", "200", "800", "4.0", "1000"],
    ],
    "total_row_spec": {"total_column_index": 4, "addends": [1, 2]},
}


def _item(*tables: dict) -> dict:
    return {"checklist_item_id": "xlsx-01", "kind": "xlsx", "title": "产量汇总",
            "blocks": list(tables) or [dict(_TABLE)]}


# ---------------------------------------------------------------------------
# 防线 1：★★可达性 —— 门禁必须能【真的看见】xlsx 的表
# ---------------------------------------------------------------------------


def test_gate_can_actually_see_the_workbook_tables():
    """★★**行为断言**：对真实的 `SheetContent` 调**真实的** `report._iter_tables()`。

    ## 为什么必须"调真实函数、看真实返回值"

    `_iter_tables()` 的遍历**只走三个硬编码字段名**：
    ```python
    for attribute in ("table", "blocks", "slides"):
    ```
    **实测**：字段名若叫 `sheets` ⇒ **找到 0 张表** ⇒
    `arithmetic`（FR-019）与 `real_table`（FR-016）对 xlsx **静默不判**。
    **⚠️ 这比 task-33 的 `<desc>` 更隐蔽**：`<desc>` 至少产物里有痕迹，
    **这个是内存对象的字段名** —— 产物完全正常，门禁却什么都没查。

    **⇒ 判据必须是"门禁能不能真的看见"，不是"字段名拼写是 blocks"**
    （R-50：有没有登记不是判据，两处能不能对上才是）。
    """
    sheet = xlsx_from_item(_item())

    found = gate_report._iter_tables(sheet)

    assert len(found) == len(sheet.blocks) == 1, (
        "门禁看不到 xlsx 的表 —— xlsx 会变成【能产出但门禁不判】的形态（R-52）"
    )
    assert found[0] is sheet.blocks[0], "门禁取到的不是同一个 TableContent 对象"
    # ★并且承载的 total_row_spec 要能经由门禁的 ⑧a 搬出去（否则判定退化成表头猜测）
    payload = gate_report._tables_payload(found)
    assert payload[0]["total_row_spec"] is not None, (
        "门禁取到了表却拿不到 total_row_spec ⇒ 横向合计会退回【表头猜测】"
    )


def test_negative_control_a_renamed_container_field_is_invisible_to_the_gate():
    """★R-24①：**把容器字段改名 ⇒ 门禁必须看不见**（证明上面那条有鉴别力）。

    ⚠️ 这正是我**没有**选 `sheets` 这个名字的原因 —— 此处把后果变成可执行断言，
    而不是只写在设计报告的文字里。
    """
    @dataclasses.dataclass(frozen=True)
    class _RenamedSheet:                      # 只有字段名不同
        title: str
        sheets: tuple[TableContent, ...]      # ← 门禁的清单里没有 "sheets"

    real = xlsx_from_item(_item())
    renamed = _RenamedSheet(title=real.title, sheets=real.blocks)

    assert len(gate_report._iter_tables(real)) == 1, "对照组：真 SheetContent 必须可见"
    assert gate_report._iter_tables(renamed) == [], (
        "字段改名为 sheets 后门禁竟然还看得见 —— 那本测试的前提需要重新论证"
    )


# ---------------------------------------------------------------------------
# 防线 2：签名逐项对齐 `GENERATOR_SPECS`（不靠"我记得写对了"）
# ---------------------------------------------------------------------------


def test_write_xlsx_signature_matches_the_declared_generator_spec():
    """★`dispatch.GENERATOR_SPECS` 已**预声明** xlsx 的调用形态，逐项核对。

    该处的注释写明：**"xlsx 交付当天，若其真实形参名与下面的声明不符，测试立刻变红"** ——
    **本条就是那个"交付当天"的核对**，用 `inspect.signature` 而不是肉眼。
    """
    spec = dispatch.GENERATOR_SPECS["xlsx"]

    assert spec.module == "bonsai_office.artifacts.xlsx_writer"
    assert spec.attribute == "write_xlsx"
    assert spec.returns_path is True

    signature = inspect.signature(XW.write_xlsx)
    parameters = list(signature.parameters)
    # ★R-185：写入器新增了**可选**形参 `number_table`（宿主数字表，用于替换槽位）。
    # 判据从"逐项相等"放宽为"前两个必填形参必须与声明一致，其余**必须都有默认值**"——
    # 放宽的是**可选**形参，必填形参一个都不许漂移（否则 dispatch 真的会传错位置）。
    assert parameters[:2] == [spec.content_param, spec.path_param], (
        f"前两个形参名与声明不符：实际 {parameters}，"
        f"声明 content_param={spec.content_param!r} / path_param={spec.path_param!r}"
    )
    for extra in parameters[2:]:
        assert signature.parameters[extra].default is not inspect.Parameter.empty, (
            f"额外形参 {extra!r} 必须有默认值，否则 dispatch 不给它传值时会 TypeError"
        )
    # 声明说"写入器自己落盘并返回 Path"
    assert XW.write_xlsx.__module__ == "bonsai_office.artifacts.xlsx_writer"


def test_generator_wiring_problems_is_clean_for_xlsx():
    """★静态接线自检：xlsx 的形参必须能被 `GENERATOR_SPECS` 的声明覆盖。"""
    problems = [
        p for p in dispatch.generator_wiring_problems() if "xlsx" in p
    ]
    assert problems == [], problems


# ---------------------------------------------------------------------------
# 防线 3：★R-42 / R-50 —— "未交付"与"忘了接"必须分得开
# ---------------------------------------------------------------------------


def test_adapter_is_registered_so_xlsx_is_reachable():
    """★task-37 交付后，xlsx **必须**在适配器表里 —— 否则从"合法 defer"变成"真缺陷"。"""
    assert dispatch.CONTENT_ADAPTER_TABLE.get("xlsx") == (
        "bonsai_office.artifacts.content",
        "xlsx_from_item",
    )
    assert dispatch.unregistered_adapter_types() == [], (
        "有已交付的生成器却缺适配器：\n  - "
        + "\n  - ".join(dispatch.unregistered_adapter_types())
    )


def test_negative_control_removing_the_adapter_is_reported(monkeypatch):
    """★R-24①：**摘掉 xlsx 适配器 ⇒ 一致性检查必须报出来**（R-42 的分界可复现）。"""
    monkeypatch.delitem(dispatch.CONTENT_ADAPTER_TABLE, "xlsx")
    problems = dispatch.unregistered_adapter_types()
    assert any("xlsx" in p for p in problems), (
        "摘掉 xlsx 适配器后没报出缺口 —— R-42 的分界失效"
    )


# ---------------------------------------------------------------------------
# 防线 4：表名清洗（FR-024：**不得静默**截断/改名）
# ---------------------------------------------------------------------------


def test_sheet_titles_are_cleaned_and_every_rewrite_is_traced(tmp_path):
    """★非法字符 / 超长 / 空 / 重名都要确定性处理，**且每一次改写都留痕**。

    **实测 openpyxl 的行为**（这是必须自己做的理由）：
    ```
    'bad[name]' → ★ValueError（响亮拒绝）
    ''          → ★ValueError（响亮拒绝）
    'a'*40      → ★只 warn ⇒ 产出【某些应用读不了】的文件（静默质量缺陷）
    ```
    """
    blocks = [
        {"type": "table", "caption": "产量汇总", "header": ["a"], "rows": [["1"]]},
        {"type": "table", "caption": "bad[name]:a/b*c?d", "header": ["a"], "rows": [["1"]]},
        {"type": "table", "caption": "x" * 45, "header": ["a"], "rows": [["1"]]},
        {"type": "table", "caption": "", "header": ["a"], "rows": [["1"]]},
        {"type": "table", "caption": "同名", "header": ["a"], "rows": [["1"]]},
        {"type": "table", "caption": "同名", "header": ["a"], "rows": [["1"]]},
    ]
    sheet = xlsx_from_item({"kind": "xlsx", "title": "T", "blocks": blocks})
    result = XW.render_sheet(sheet, tmp_path / "book.xlsx")

    # ① 全部合法：长度 ≤31、不含 Excel 非法字符、两两唯一
    for name in result.sheet_names:
        assert len(name) <= 31, f"表名超长（openpyxl 只 warn ⇒ 静默质量缺陷）：{name!r}"
        assert not set(name) & set("[]:*?/\\"), f"表名含非法字符：{name!r}"
    assert len(set(result.sheet_names)) == len(result.sheet_names), "表名不唯一"

    # ② ★留痕：每一次改写都要记下来（FR-024 不得静默）
    traced = {original for original, _, _ in result.renames}
    assert "bad[name]:a/b*c?d" in traced, "非法字符被静默剔除（未留痕）"
    assert "x" * 45 in traced, "超长表名被静默截断（未留痕）"
    assert "" in traced, "空表名被静默替换（未留痕）"
    assert any(o == "同名" for o, f, _ in result.renames if f != o), (
        "重名被静默改名（未留痕）"
    )


def test_negative_control_a_long_title_really_would_be_a_silent_defect():
    """★负对照：证明"超长表名必须自己截断"不是多余的 —— openpyxl 只 warn 不报错。"""
    import warnings

    from openpyxl import Workbook

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        workbook = Workbook()
        workbook.active.title = "y" * 40            # 不抛异常
    assert any("31" in str(w.message) for w in caught), (
        "openpyxl 对超长表名的行为变了 —— 本处「自己截断」的理由需重新论证"
    )
    # 而非法字符是【响亮】拒绝的（对比：两类问题，两种处置）
    with pytest.raises(ValueError):
        Workbook().active.title = "bad[name]"


# ---------------------------------------------------------------------------
# 防线 5：★数值保真（写入器唯一的真实技术风险）
# ---------------------------------------------------------------------------


def test_long_cjk_cells_are_wrapped_without_changing_values(tmp_path):
    from openpyxl import load_workbook

    long_text = "这是一个较长的中文指标名称" * 5
    item = _item({"type": "table", "caption": "长文本", "header": ["指标名称", "数值"],
                  "rows": [[long_text, "17万元"]]})
    sheet = xlsx_from_item(item)
    path = XW.write_xlsx(sheet, tmp_path / "long.xlsx")

    workbook = load_workbook(path)
    worksheet = workbook["长文本"]
    assert 20 < worksheet.column_dimensions["A"].width <= 48
    assert worksheet["A2"].alignment.wrap_text is True
    assert worksheet["A2"].value == long_text
    assert XW.read_sheet_views(path)[0].rows[1][0] == long_text


def test_display_width_accounts_for_fullwidth_cjk_and_combining_marks():
    assert XW._display_width("中文A") == 5
    assert XW._display_width("e\u0301") == 1


def test_ragged_rows_do_not_gain_styled_blank_cells(tmp_path):
    from bonsai_office.gates.real_table import inspect_xlsx

    ragged = TableContent(
        caption="参差行",
        header=("A", "B", "C", "D"),
        rows=(("only-one",), ("two", "cells"), ("all", "four", "are", "present")),
    )
    sheet = SheetContent(title="ragged", blocks=(ragged,))
    path = XW.write_xlsx(sheet, tmp_path / "ragged.xlsx")

    info = inspect_xlsx(path)
    assert info is not None
    assert info["sheets"][0]["cells"] == 11
    assert info["sheets"][0]["nonempty_rows"] == 4
    assert info["sheets"][0]["max_columns"] == 4


def test_numeric_cells_round_trip_without_loss(tmp_path):
    """★写 → 读回 → 与确定性重算比对。**这是"数值保真"的可执行断言。**

    **实测风险**：openpyxl 只存 ~16 位有效数字 ⇒ 3/10 个浮点值往返后不再精确相等。
    **但门禁容差是 `REL_TOLERANCE=1e-9`，截断误差 ~1e-16 ⇒ 余量 7 个数量级。**
    """
    sheet = xlsx_from_item(_item())
    path = XW.write_xlsx(sheet, tmp_path / "book.xlsx")

    assert XW.numeric_round_trip_error(sheet, path) == [], (
        "数值往返不一致 ⇒ 可能让【本来正确的合计】在门禁那里变成不符（R-55 过度收紧）"
    )

    # 独立核对：读回的值确实是数值类型（不是文本），且等于确定性重算
    views = XW.read_sheet_views(path)
    assert len(views) == 1
    rows = views[0].rows
    assert rows[0][0] == "片区", "表头应是文本"
    area, output = rows[1][1], rows[1][2]
    total = rows[1][4]
    assert all(isinstance(v, int | float) and not isinstance(v, bool)
               for v in (area, output, total)), "数值格被写成了文本"
    assert total == area + output, "合计格的值与确定性重算不符"


def test_negative_control_writing_numbers_as_text_would_be_detected(tmp_path):
    """★R-24①：**把数值写成文本 ⇒ 保真断言必须变红**（证明它有鉴别力）。"""
    original = XW._cell_value

    def as_text(text: str):
        return text, False                    # 全部当文本写

    XW._cell_value = as_text
    try:
        sheet = xlsx_from_item(_item())
        path = XW.write_xlsx(sheet, tmp_path / "book.xlsx")
        mismatches = XW.numeric_round_trip_error(sheet, path)
        assert mismatches, "数值被写成文本后保真检查竟然全绿 —— 该检查无鉴别力"
    finally:
        XW._cell_value = original

    # 复原后必须干净
    sheet = xlsx_from_item(_item())
    assert XW.numeric_round_trip_error(sheet, XW.write_xlsx(sheet, tmp_path / "b2.xlsx")) == []


def test_text_cells_are_never_coerced_to_zero():
    """★非数值文本**不得**被填成 0（凭空造数字 = 静默编造，宪法 6.3）。"""
    assert XW._cell_value("—") == ("—", False)
    assert XW._cell_value("N/A") == ("N/A", False)
    assert XW._cell_value("") == ("", False)
    assert XW._cell_value("约 700") == ("约 700", False)
    assert XW._cell_value("700") == (700, True)


# ---------------------------------------------------------------------------
# 防线 6：★★写入器【不判定、不覆盖】（FR-019 写入侧的核心边界）
# ---------------------------------------------------------------------------


def test_writer_writes_the_wrong_total_verbatim_and_does_not_repair_it(tmp_path):
    """★★**核心边界**：模型给错合计时，写入器**原样写入**，**不重算、不覆盖**。

    ## 为什么"不修"才是对的（三条理由）

    1. **致命**：若写入器把错合计改对 ⇒ 产物里的合计**永远正确**
       ⇒ `gates/arithmetic` 的横向判据**永远看不到不符**
       ⇒ 那条判据从"防线"退化成"**永远 pass 的装饰**"。
       **这是 R-65 的上游形态**，且**更难发现**：门禁每次都 pass，看不出它已经不会 fail 了。
    2. 核对侧已由 `gates/arithmetic` 实现 ⇒ 写入器再做一遍 = **两处实现必然漂移**（R-50）。
    3. 在写入器 raise ⇒ 内容缺陷被降级成**退出码 3**（运行时错误），
       而正确出口是**退出码 1（拒交）**，且门禁已能精确报出"应为何值"（R-62）。

    **★并且静默覆盖是 FR-024 明文禁止的**：不得静默降级、静默截断、静默回退。
    """
    wrong = dict(_TABLE)
    wrong["rows"] = [
        ["东片区", "100", "600", "6.0", "999"],       # ← 模型写错：应 700
        ["西片区", "200", "800", "4.0", "1000"],
    ]
    sheet = xlsx_from_item(_item(wrong))
    path = XW.write_xlsx(sheet, tmp_path / "book.xlsx")

    rows = XW.read_sheet_views(path)[0].rows
    assert rows[1][4] == 999, (
        "★写入器把模型的错合计改掉了 —— 那会让门禁的横向判据【永远看不到不符】"
        "（R-65 上游形态），且属 FR-024 禁止的静默修补"
    )
    assert rows[1][4] != 700, "写入器重算了合计 —— 越过了判定层"


def test_negative_control_repairing_the_total_would_be_visible_to_this_assertion(tmp_path):
    """★R-24①：**若写入器覆盖成正确值，上面那条断言必须变红**。

    用一个"会重算"的替身证明该断言有鉴别力（R-76：替身必须与真实实现同构 ——
    故此处**只替换计算步骤**，其余仍走真实的 openpyxl 写入与回读）。
    """
    wrong = dict(_TABLE)
    wrong["rows"] = [["东片区", "100", "600", "6.0", "999"],
                     ["西片区", "200", "800", "4.0", "1000"]]
    sheet = xlsx_from_item(_item(wrong))

    original = XW._cell_value

    def repairing(text: str):
        # 模拟"写入器偷偷把合计改对"
        if text == "999":
            return 700, True
        return original(text)

    XW._cell_value = repairing
    try:
        path = XW.write_xlsx(sheet, tmp_path / "book.xlsx")
        rows = XW.read_sheet_views(path)[0].rows
        assert rows[1][4] == 700, "替身没生效（探针失效）"
        assert rows[1][4] != 999, "★该断言确实能识别'被修好'的形态"
    finally:
        XW._cell_value = original


def test_writer_does_not_import_the_arithmetic_gate():
    """★分层：产物层**不得**依赖门禁层（否则判定逻辑会被吸进写入器）。"""
    import ast

    source = Path(XW.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
    assert not any("gates" in name for name in imported), (
        f"xlsx_writer 依赖了门禁层：{imported} —— 判定必须留在 gates/"
    )


# ---------------------------------------------------------------------------
# 防线 7：块类型守卫（契约里没有 xlsx 专属块 ⇒ 只接受 table）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("block_type", ["heading", "paragraph", "bullets", "chart", "slide"])
def test_non_table_blocks_are_loudly_rejected(block_type):
    """★契约里没有 xlsx 专属块类型 ⇒ **只有 `table` 块有合法映射**，其余必须响亮拒绝。

    **⚠️ 为什么不能忽略**：忽略 = "内容凭空消失"。
    实测 `doc_from_item` 曾因守卫只看 title/paragraphs/bullets，
    让"这一节只有表格"的块被**整节丢掉**（`blocks=1`，表格消失）—— 同一族的坑。
    """
    with pytest.raises(ValueError, match="只接受 'table' 块"):
        xlsx_from_item({"kind": "xlsx", "title": "T",
                        "blocks": [{"type": block_type, "text": "x"}]})


def test_empty_workbook_is_rejected():
    """空工作簿必须拒绝（拒绝产出空壳文件）。"""
    with pytest.raises(ValueError):
        xlsx_from_item({"kind": "xlsx", "title": "T", "blocks": []})
    with pytest.raises(ValueError):
        SheetContent(title="T", blocks=())


def test_wrong_kind_is_rejected():
    with pytest.raises(ValueError, match="只接受 kind=xlsx"):
        xlsx_from_item({"kind": "docx", "title": "T", "blocks": []})


# ---------------------------------------------------------------------------
# 防线 8：total_row_spec 的承载被继承（**不接而通**）
# ---------------------------------------------------------------------------


def test_total_row_spec_is_carried_through_the_xlsx_adapter():
    """★复用 `TableContent` 的收益：task-34 承载的 `total_row_spec` **自动继承**。"""
    sheet = xlsx_from_item(_item())
    spec = sheet.blocks[0].total_row_spec
    assert spec is not None
    assert spec.total_column_index == 4
    assert spec.addends == (1, 2)

    # 不给声明时也不报错（可选字段）
    plain = dict(_TABLE)
    plain.pop("total_row_spec")
    assert xlsx_from_item(_item(plain)).blocks[0].total_row_spec is None


def test_negative_control_dropping_the_spec_is_detectable():
    """★R-24①：**模拟"承载失效"（读取恒 None）⇒ 上面的断言必须变红**。"""
    from bonsai_office.artifacts import content as content_module

    original = content_module._total_row_spec_from
    content_module._total_row_spec_from = lambda raw: None
    try:
        sheet = xlsx_from_item(_item())
        assert sheet.blocks[0].total_row_spec is None, (
            "注入'承载失效'后 xlsx 路径仍有值 —— 探针失效"
        )
    finally:
        content_module._total_row_spec_from = original
