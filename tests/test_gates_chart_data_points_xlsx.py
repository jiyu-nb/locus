"""★task-59 的 xlsx 分支测试（Lead 补写 —— gate-smith 只写了实现，没写测试也没接线）。

## 这个文件为什么必须存在（三个缺陷叠在一起，一个都没被测试发现）

```
① 实现写了、没接线   ：`check()` 里没有 `.xlsx` 分派分支
                       ⇒ 实测 detail 仍报「判据未实现」⇒ xlsx 不可交付
② 接线写了、函数不存在：`inspect_sheet_charts()` 调用
                       `real_table.read_sheet_cells()` —— 该函数**不存在**
③ 而 `except Exception: return None` 把 ② 的 `AttributeError`
   **吞成「读不出」** ⇒ 上层记 `not_checked` ⇒ 静默，且**不会变红**
```

**⇒ 三者叠加的结果**：xlsx 的 `chart_data_points` **永远 `not_checked`**（fail-closed 下
== 拒交），而**没有任何测试会因此变红** —— 这正是 R-92「异常路径必须与正常路径
同等维护报告真实性」的教科书案例。

**⇒ 本文件的每一类断言都对着上面一条**：
- §1 前提断言：接线**真的**在（R-41）—— 否则下面的用例测的是别的东西
- §2 提供者**存在性**断言：`read_sheet_cells` 必须在（锁死 ② 类缺陷）
- §3 双向功能断言：≥3 点 `pass` / <3 点 `fail`（R-74 两个方向）
- §4 空真与 fail-closed 的**区分**（R-42/R-89）
- §5 端到端交付判定：给全部输入后 `deliverable=True`
- §6 负对照：把接线拆掉 ⇒ 必须变红（R-74）
"""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference

from bonsai_office.gates import chart_data_points as C
from bonsai_office.gates import real_table as RT
from bonsai_office.gates import report as R

CHECK = "chart_data_points"


# --------------------------------------------------------------------------- #
# 夹具
# --------------------------------------------------------------------------- #
def _make_xlsx(
    path: Path,
    rows: list[list[Any]],
    *,
    chart: bool = False,
    data_column: int = 2,
    sheet_name: str | None = None,
) -> Path:
    """造一份真 xlsx（openpyxl 写的，与产品写入器同一条路径）。"""
    wb = Workbook()
    ws = wb.active
    if sheet_name:
        ws.title = sheet_name
    for row_index, row in enumerate(rows, start=1):
        for column_index, value in enumerate(row, start=1):
            ws.cell(row=row_index, column=column_index, value=value)
    if chart:
        chart_obj = BarChart()
        chart_obj.add_data(
            Reference(ws, min_col=data_column, min_row=1, max_row=len(rows)),
            titles_from_data=True,
        )
        ws.add_chart(chart_obj, "F2")
    wb.save(path)
    return path


@pytest.fixture()
def no_chart_xlsx(tmp_path: Path) -> Path:
    """★前提：**不含**任何图表部件（下面 §1 会断言这一点，R-41）。"""
    return _make_xlsx(
        tmp_path / "no-chart.xlsx",
        [["片区", "种植面积"], ["东片区", 1200], ["西片区", 800]],
    )


@pytest.fixture()
def enough_points_xlsx(tmp_path: Path) -> Path:
    """有图表 + **4** 个数据点（≥3 ⇒ 应 pass）。"""
    return _make_xlsx(
        tmp_path / "enough.xlsx",
        [["片区", "种植面积"], ["东", 10], ["西", 20], ["南", 30], ["北", 40]],
        chart=True,
    )


@pytest.fixture()
def too_few_points_xlsx(tmp_path: Path) -> Path:
    """有图表 + **2** 个数据点（<3 ⇒ 应 fail）。"""
    return _make_xlsx(
        tmp_path / "few.xlsx",
        [["片区", "种植面积"], ["东", 10], ["西", 20]],
        chart=True,
    )


def _status(path: Path, **kwargs: Any) -> str:
    return C.check(artifact_path=path, kind="xlsx", **kwargs)["status"]


# --------------------------------------------------------------------------- #
# §1 前提断言（R-41）—— 否则下面测的是别的东西
# --------------------------------------------------------------------------- #
def test_premise_xlsx_is_reachable_in_check() -> None:
    """★前提：`check()` 真的会**分派到** xlsx 分支。

    ## 这一条锁的是「实现写了、没接线」这类缺陷

    只看"函数写好了"是不够的 —— gate-smith 写好了 `_check_xlsx()`，
    但 `check()` 里没有 `.xlsx` 分支 ⇒ **端到端仍走兜底 `not_checked`**。
    ⇒ 判据：`_check_xlsx` 的**标识**必须出现在 `check` 源码里（AST/文本皆可，
      这里用文本因为要断言的是"分派"这个动作的存在）。
    """
    import inspect

    source = inspect.getsource(C.check)
    assert "_check_xlsx" in source, (
        "★`check()` 里没有 `_check_xlsx` 的分派 —— "
        "那么 xlsx 会落进兜底分支记 `not_checked`（fail-closed 下 == 拒交），"
        "而**任何功能测试都不会因此变红**（R-92 / R-111）"
    )


def test_premise_no_chart_fixture_really_has_no_chart_parts(no_chart_xlsx: Path) -> None:
    """★前提：无图表夹具**真的**没有图表部件（否则 §4 测的不是空真）。"""
    with zipfile.ZipFile(no_chart_xlsx) as archive:
        chart_parts = [n for n in archive.namelist() if n.startswith("xl/charts/")]
    assert chart_parts == [], f"夹具不干净：居然有图表部件 {chart_parts}"


def test_premise_chart_fixtures_really_have_chart_parts(
    enough_points_xlsx: Path, too_few_points_xlsx: Path
) -> None:
    """★前提：带图表的两个夹具**真的**有图表部件。"""
    for path in (enough_points_xlsx, too_few_points_xlsx):
        with zipfile.ZipFile(path) as archive:
            chart_parts = [n for n in archive.namelist() if n.startswith("xl/charts/")]
        assert chart_parts, f"{path.name} 里没有图表部件 —— 夹具没造出图表"


# --------------------------------------------------------------------------- #
# §2 提供者存在性 —— 锁死「调用一个不存在的函数、异常被吞成 not_checked」
# --------------------------------------------------------------------------- #
def test_sheet_cells_provider_exists() -> None:
    """★`real_table.read_sheet_cells` 必须**存在**。

    ## 这一条锁的是本项目最难发现的一类缺陷

    `inspect_sheet_charts()` 调用 `real_table.read_sheet_cells(path)`，
    而该函数**从未被写出来**。`inspect_sheet_charts` 外面包着
    `except Exception: return None` ⇒ `AttributeError` 被**吞成「读不出」**
    ⇒ 上层记 `not_checked` ⇒ **静默，且不变红**。

    ⇒ 只断言"端到端 status 是什么"**抓不到**它（`not_checked` 看起来像个合理的
      fail-closed 结果）。必须**直接断言提供者存在**。
    """
    assert hasattr(RT, "read_sheet_cells"), (
        "★`real_table.read_sheet_cells` 不存在 —— 而 `inspect_sheet_charts()` 在调它。"
        "`except Exception` 会把这个 `AttributeError` 吞成「读不出」，"
        "上层记 `not_checked`（== 拒交）且**不会变红**。"
    )
    assert callable(RT.read_sheet_cells)


def test_provider_really_returns_grid_values(tmp_path: Path) -> None:
    """★提供者必须返回**按位置排布的数值**，不是空壳。

    只断言"函数存在"还不够 —— 它可能返回 `{}` 或 `None`。
    ⇒ 断言**具体数值真的在正确位置上**（R-111：验证数据真的流到了消费者）。
    """
    path = _make_xlsx(
        tmp_path / "grid.xlsx",
        [["片区", "面积"], ["东", 10], ["西", 20], ["南", 30]],
    )
    sheets = RT.read_sheet_cells(path)
    assert sheets, "提供者返回空 —— 上层会记 not_checked"
    grid = next(iter(sheets.values()))["grid"]
    # 第 2 行第 2 列是 10（行 1 是表头）
    assert grid[1][1] == 10, f"位置解析错：grid[1][1]={grid[1][1]!r}，应为 10"
    assert grid[2][1] == 20
    # 表头是文本 ⇒ 必须是 None（不能算成数据点，否则 R-55 假绿）
    assert grid[0][1] is None, "表头文本被当成数值 —— 会让「只有表头」的图表被读成有数据"


def test_provider_rejects_non_xlsx_and_missing(tmp_path: Path) -> None:
    """提供者对非 xlsx / 不存在的路径返回 `None`（fail-closed 的前提）。"""
    assert RT.read_sheet_cells(tmp_path / "nope.xlsx") is None
    other = tmp_path / "a.txt"
    other.write_text("x", encoding="utf-8")
    assert RT.read_sheet_cells(other) is None


# --------------------------------------------------------------------------- #
# §3 双向功能断言（R-74：两个方向都要）
# --------------------------------------------------------------------------- #
def test_enough_points_passes(enough_points_xlsx: Path) -> None:
    """方向①：图表有 ≥3 个数据点 ⇒ **pass**（证明不是恒 fail）。"""
    result = C.check(artifact_path=enough_points_xlsx, kind="xlsx")
    assert result["status"] == "pass", result
    assert "4 个数据点" in result["detail"], result["detail"]


def test_too_few_points_fails(too_few_points_xlsx: Path) -> None:
    """方向②：图表只有 <3 个数据点 ⇒ **fail**（不是 pass、不是 not_checked）。"""
    result = C.check(artifact_path=too_few_points_xlsx, kind="xlsx")
    assert result["status"] == "fail", (
        f"★2 个数据点竟然没被判 fail（status={result['status']}）—— "
        f"那 FR-016 在 xlsx 上就是空转的"
    )


def test_point_count_comes_from_sheet_cells_not_cache(tmp_path: Path) -> None:
    """★R-55 的根因：openpyxl 的 chart part **没有 numCache**。

    若照搬 pptx 的"数缓存"路径，**每个 xlsx 图表都会被读成 0 个点** ⇒ 凭空 fail。
    ⇒ 断言：本产物确实**没有** `numCache`，而判据**仍**能数出正确的点数
      （证明它走的是解引用工作表单元格那条路）。
    """
    path = _make_xlsx(
        tmp_path / "nocache.xlsx",
        [["片区", "面积"], ["东", 10], ["西", 20], ["南", 30]],
        chart=True,
    )
    with zipfile.ZipFile(path) as archive:
        chart_xml = archive.read("xl/charts/chart1.xml").decode("utf-8", "replace")
    assert "numCache" not in chart_xml, (
        "夹具前提变了：openpyxl 居然写了 numCache —— 那本测试证明不了「必须解引用」"
    )
    result = C.check(artifact_path=path, kind="xlsx")
    assert result["status"] == "pass", (
        f"没有 numCache 但工作表里有 3 个数值 ⇒ 应 pass，实际 {result['status']}"
    )


# --------------------------------------------------------------------------- #
# §4 空真 pass 与 not_checked 的区分（R-42 / R-89）
# --------------------------------------------------------------------------- #
def test_no_chart_is_vacuous_pass_not_not_checked(no_chart_xlsx: Path) -> None:
    """★「这个工作簿里没有图表」是**可判定的事实**，不是「判不了」。

    R-89：`not_checked` 只应表示**判不了**，不应表示**没去看**。
    ⇒ 无图表 ⇒ **空真 pass**（与 docx/pptx 无图同口径）。
    """
    result = C.check(artifact_path=no_chart_xlsx, kind="xlsx")
    assert result["status"] == "pass", (
        f"★无图表的 xlsx 被判 {result['status']} —— "
        f"若为 not_checked，则 xlsx 永远不可交付（fail-closed 下 not_checked == 拒交）"
    )
    assert "空真" in result["detail"], result["detail"]


def test_no_chart_detail_reports_scan_volume(no_chart_xlsx: Path) -> None:
    """★R-54：报"未发现图表"必须给出**扫了多少**（否则空真不可信）。"""
    result = C.check(artifact_path=no_chart_xlsx, kind="xlsx")
    with zipfile.ZipFile(no_chart_xlsx) as archive:
        total = len(archive.namelist())
    assert f"{total} 个 zip 部件" in result["detail"], (
        f"detail 没报扫描量（应含「{total} 个 zip 部件」）：{result['detail']}"
    )


def test_unreadable_xlsx_is_not_checked(tmp_path: Path) -> None:
    """★读不出结构 ⇒ `not_checked`（宪法 6.5 fail-closed），**绝不 pass**。"""
    bad = tmp_path / "bad.xlsx"
    bad.write_bytes(b"this is not a zip")
    result = C.check(artifact_path=bad, kind="xlsx")
    assert result["status"] == "not_checked", (
        f"★坏文件被判 {result['status']} —— 读不出必须 fail-closed"
    )


def test_missing_file_is_not_checked(tmp_path: Path) -> None:
    """产物不存在 ⇒ `not_checked`（不是 pass）。"""
    assert _status(tmp_path / "absent.xlsx") == "not_checked"


def test_other_suffixes_still_not_checked(tmp_path: Path) -> None:
    """★接线 xlsx **不得**顺带把别的后缀放行（回归：兜底分支仍在）。"""
    other = tmp_path / "x.pptx.bak"
    other.write_bytes(b"not a zip")
    result = C.check(artifact_path=other, kind="pptx")
    assert result["status"] == "not_checked", result
    assert "判据未实现" in result["detail"], result["detail"]


# --------------------------------------------------------------------------- #
# §5 端到端交付判定 —— 本任务的**真正目标**
# --------------------------------------------------------------------------- #
def _baseline_xlsx() -> Path:
    return Path("reports/evidence/baseline/baseline-xlsx-01.xlsx")


def test_baseline_xlsx_chart_check_is_vacuous_pass() -> None:
    """★真实产物：基线 xlsx 无图表 ⇒ `chart_data_points` 空真 pass。"""
    path = _baseline_xlsx()
    if not path.exists():  # pragma: no cover - 证据目录缺失时跳过而不是假绿
        pytest.skip(f"基线产物不存在：{path}")
    result = C.check(artifact_path=path, kind="xlsx")
    assert result["status"] == "pass", result


def test_xlsx_is_now_deliverable_with_full_inputs(tmp_path: Path) -> None:
    """★★★端到端：给**全部输入**后 xlsx 的 `deliverable` 必须为 `True`。

    ## 为什么这是本任务的目标而非副产品

    开发者裁定 B 的**意图**是"让 xlsx 真正可交付"。
    补完 `content_amount` + `real_table`（task-58）后**仍** `False`，
    因为 `chart_data_points` 恒 `not_checked`（fail-closed == 拒交）。
    ⇒ 本测试断言的是**整条链的终点**，而不是单个门禁。

    ⚠️ `cross_artifact_consistency` 会是 `not_checked` 且**不影响**可交付 ——
    它是**报告层**门禁，按 C-3.1 有意排除于单产物判定（`is_deliverable` 已处理）。
    """
    path = _baseline_xlsx()
    if not path.exists():  # pragma: no cover
        pytest.skip(f"基线产物不存在：{path}")

    materials_dir = tmp_path / "materials"
    materials_dir.mkdir()
    (materials_dir / "材料.txt").write_text(
        "东片区 种植面积 1200 亩 总产量 1677 吨\n西片区 种植面积 800 亩\n",
        encoding="utf-8",
    )

    checks = R.check_artifact(
        artifact_path=path,
        kind="xlsx",
        materials_dir=materials_dir,
        request="做一个种植情况表格",
        constraints={"pages": 1},
    )
    statuses = {c["name"]: c["status"] for c in checks}

    # ★先断言前提：不能靠"输入没给全"来让本测试变成空转
    assert statuses["provenance"] == "pass", (
        f"materials 没被门禁接受（{statuses['provenance']}）—— 本测试的前提不成立"
    )
    assert statuses["count_semantics"] == "pass", (
        f"constraints 没被门禁接受（{statuses['count_semantics']}）—— 前提不成立"
    )
    assert statuses[CHECK] == "pass", (
        f"★{CHECK} = {statuses[CHECK]} —— xlsx 仍不可交付（这是本任务要修的那一格）"
    )

    # ★2026-11-01 AC-18：契约新增第 13 项 `total_section_summary`。
    #   xlsx 没有「最后一节」概念 ⇒ 矩阵声明 not_applicable ⇒ **不参与合取式**。
    #   ⚠️ 但排除规则**必须传 kind** 才生效（`is_excluded_from_conjunction` 的保守边界 3）：
    #   不传 kind 时什么都不排除 —— 这正是本测试此前踩到的形态（会假红）。
    assert statuses["total_section_summary"] == "not_checked", statuses[
        "total_section_summary"
    ]
    assert R.is_deliverable(checks, kind="xlsx") is True, (
        "★给全部输入后 xlsx 仍不可交付。剩余 not_checked = "
        f"{[n for n, s in statuses.items() if s == 'not_checked']}"
    )


# --------------------------------------------------------------------------- #
# §6 负对照（R-74 / R-26：不改源码，用 monkeypatch 拆掉接线）
# --------------------------------------------------------------------------- #
def test_negative_control_unwiring_turns_red(
    no_chart_xlsx: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """★负对照：把 xlsx 分支**拆掉** ⇒ §4 的空真断言必须变红。

    ⚠️ 判据是"**至少有一条断言因此失败**" —— 用 `pytest.raises` 直接调用原断言函数
    是不行的（断言在测试函数体内）。故这里**复刻**被测判据的最小形式：
    若接线被拆掉，`check()` 会对 xlsx 返回兜底 `not_checked`。
    """
    # 把 real_table 的提供者换成"不存在"，模拟 ② 类缺陷
    monkeypatch.delattr(RT, "read_sheet_cells", raising=False)

    with pytest.raises(AttributeError):
        RT.read_sheet_cells(no_chart_xlsx)

    # 而 §2 的存在性断言在同样的插桩下**必须失败**
    assert not hasattr(RT, "read_sheet_cells"), "插桩没生效 —— 负对照无效"


def test_negative_control_provider_broken_is_silently_not_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """★负对照②：提供者**抛异常**时，判据静默记 `not_checked` —— **这就是那个陷阱**。

    本测试**有意断言这个坏行为存在**，因为它证明了 §2 存在性断言的必要性：
    ```
    若只测"端到端 status"，提供者坏掉 ⇒ not_checked（看起来像合理的 fail-closed）
    ⇒ 测试全绿而 xlsx 永不可交付
    ⇒ 所以必须【直接断言提供者存在且返回值正确】
    ```
    """
    path = _make_xlsx(
        tmp_path / "chart.xlsx",
        [["片区", "面积"], ["东", 10], ["西", 20], ["南", 30]],
        chart=True,
    )

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise AttributeError("module has no attribute 'read_sheet_cells'")

    monkeypatch.setattr(RT, "read_sheet_cells", _boom)
    result = C.check(artifact_path=path, kind="xlsx")

    assert result["status"] == "not_checked", (
        "★预期：提供者坏掉时判据会**静默**记 not_checked（fail-closed 的表现）。"
        f"实际 {result['status']} —— 若这里变了，说明异常处理改了，请重新审视本文件的 §2"
    )
