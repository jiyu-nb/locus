"""xlsx 的真表格 + 内容量判据（T058 / 开发者裁定 B）。

## 这个文件存在的理由

`xlsx` 曾经**结构上永远不可交付**：
`real_table` 对 xlsx 恒 `not_checked` ⇒ 在 fail-closed（宪法 6.3/6.5）下 **== 拒交**（R-83）。
而 `content_amount` 对 xlsx 套用了**散文阈值**「≥1 段且 ≥120 字」——
电子表格的计量单位是**行 / 表**，把 120 字套上去是**判据单位错误**。

⇒ 本文件证明：**两类真缺陷都会被拒**，且**合规产物不会被误拒**（R-24 双向 / R-55）。

## 三类真缺陷样本（**必须 fail**，不是 pass、不是 not_checked）

| 样本 | 该红的项 | 判据 |
|---|---|---|
| **空表**（只有表头、无数据行） | `content_amount` | 非空行 < `XLSX_MIN_TABLE_ROWS` |
| **单行标题**（1 行 × 1 列） | `content_amount` | 非空行 < 2 且列 < 2 |
| **纯文本伪装**（markdown 表格塞进**一个单元格**） | `real_table` | 格内文本呈表格形态而**无真网格** |

## ★三条本文件刻意留下的纪律痕迹

1. **R-41 前提断言**：先证明 xlsx 的**产物侧 provider 确实已登记**、
   且 `real_table` 的 xlsx 分支**确实走到了判定**（不是落到 `not_checked` 兜底）。
   **否则测的是「读不出时的行为」，而不是「读得出时的行为」。**
2. **R-50 复用断言**：`content_amount` 的 xlsx 判据**必须**复用
   `real_table.inspect_xlsx()` —— 两处各写一套 `row`/`cell` 解析会**独立漂移**，
   而漂移的那一侧不会变红。
3. **R-79 活标本**：`test_old_prose_threshold_would_have_rejected_a_legal_sheet`
   把同一份 xlsx 的视图喂给**旧口径**，证明它**真的会 fail** ——
   这样"判据单位错了"不是我的论断，而是**可复现的对照**。

## ★本文件同时记录一个**仍未解决**的交付阻塞

`chart_data_points` 对 xlsx 仍是 `not_checked`（矩阵声明的 `NOT_IMPLEMENTED`）——
⇒ **xlsx 至今仍不可交付**（R-83 未消）。见
`test_chart_data_points_is_still_the_remaining_xlsx_blocker`。
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from bonsai_office.artifacts import xlsx_writer as XW  # noqa: E402
from bonsai_office.artifacts.content import SheetContent, TableContent  # noqa: E402
from bonsai_office.config import (  # noqa: E402
    XLSX_MIN_TABLE_COLUMNS,
    XLSX_MIN_TABLE_ROWS,
)
from bonsai_office.gates import content_amount as CA  # noqa: E402
from bonsai_office.gates import real_table as RT  # noqa: E402
from bonsai_office.gates import report as RP  # noqa: E402

#: ★R-88：本文件引用的**唯一**真实产物（跨人比对时的同一对象）。
BASELINE_XLSX = (
    Path(__file__).resolve().parents[1]
    / "reports" / "evidence" / "baseline" / "baseline-xlsx-01.xlsx"
)
BASELINE_SHA256 = "5feb8e318e8af0a21545b73103f49e6d7e73028f385e9b12c14df2d8e0d33aa6"

#: 与产物里数字一一对应的材料（`provenance` 用它溯源）。
MATERIALS = (
    "2024年各片区生产数据：东片区种植面积412亩，亩产1.55吨，总产量640吨；"
    "西片区398亩，1.44吨，575吨；南片区350亩，1.32吨，462吨。合计1160亩，1677吨。"
)

_CLEAN_HEADER = ("片区", "种植面积(亩)", "亩产(吨)", "总产量(吨)")
_CLEAN_ROWS = (
    ("东片区", "412", "1.55", "640"),
    ("西片区", "398", "1.44", "575"),
    ("南片区", "350", "1.32", "462"),
)


def _write(tmp_path: Path, name: str, *tables: TableContent) -> Path:
    path = tmp_path / f"{name}.xlsx"
    XW.write_xlsx(SheetContent(title="数据", blocks=tuple(tables)), path)
    return path


def _clean(tmp_path: Path, name: str = "clean") -> Path:
    return _write(
        tmp_path, name, TableContent(header=_CLEAN_HEADER, rows=_CLEAN_ROWS)
    )


def _statuses(path: Path, kind: str = "xlsx", **kwargs) -> dict[str, dict]:
    return {
        check["name"]: check
        for check in RP.check_artifact(artifact_path=path, kind=kind, **kwargs)
    }


# ===========================================================================
# 一、★前提断言（R-41）：产物侧 provider 已登记 + 两条链一致
# ===========================================================================


def test_xlsx_artifact_side_provider_is_registered() -> None:
    """★★R-41 前提：xlsx 的**产物侧** provider **确实已登记**。

    ⚠️ **没有这一条，后面所有断言测的都是"读不出时的行为"** ——
    读不出时 `content_amount`/`real_table` 都返回 `not_checked`，
    而"空表必须 fail"这类断言在 `not_checked` 上**看起来也会过**
    （只要断言写成 `!= "pass"`）—— 那是**假绿**。
    """
    entry = RP._VIEW_PROVIDERS.get("xlsx", {}).get("artifact")
    assert entry is not None, (
        "★xlsx 的产物侧 provider 未登记 ⇒ 本文件的全部断言都只在测"
        "「读不出时的行为」（R-107 的原始缺陷形态）"
    )
    module_name, attribute = entry
    import importlib

    provider = getattr(importlib.import_module(module_name), attribute)
    views = provider(_clean(Path(_ensure_tmp())))
    assert views, "★provider 返回空 —— 登记了但读不出，仍不是「读得出时的行为」"


def _ensure_tmp() -> str:
    import tempfile

    return tempfile.mkdtemp(dir="/data")


def test_real_table_xlsx_branch_is_reached_not_the_fallback(tmp_path: Path) -> None:
    """★★R-41 前提：`real_table` 的 xlsx **判定分支真的走到了**。

    ⚠️ 判别方法：`check()` 的**兜底**文案里写的是「本判据对该载体**尚未实现**」。
    若 detail 里出现它，说明分支没接上 —— 那时本文件的断言测的仍是兜底路径。
    """
    result = RT.check(artifact_path=_clean(tmp_path), kind="xlsx")
    assert "尚未实现" not in result["detail"], (
        f"★落到了 real_table 的兜底分支（xlsx 判定未接上）：{result}"
    )
    assert "真表格网格" in result["detail"], result


def test_the_two_reading_chains_agree_on_row_and_column_counts(
    tmp_path: Path,
) -> None:
    """★两条读链（**原始 XML** vs **openpyxl**）必须在行/列数上一致。

    ## 为什么需要这条

    `real_table.inspect_xlsx()` 走 **zip 原文**（`xl/worksheets/sheetN.xml` 的
    `<row>/<c>`），而 `xlsx_writer.read_sheet_views()` 走 **openpyxl**。
    `real_table` 的模块 docstring 明写"不用写入器自己读自己"（R-90 同错同绿），
    所以两条链**故意不同源**。**不同源的代价是它们可能不一致** ——
    若不一致，那么"判据看到的结构"与"视图/其它门禁看到的结构"就是两回事，
    而**没有任何断言会因此变红**。⇒ 本测试把一致性钉成事实。
    """
    samples = {
        "clean": TableContent(header=_CLEAN_HEADER, rows=_CLEAN_ROWS),
        "空表": TableContent(header=("a", "b"), rows=()),
        "单行标题": TableContent(header=("标题",), rows=()),
        "2x2": TableContent(header=("a", "b"), rows=(("1", "2"),)),
        "管道伪装": TableContent(header=("说明",), rows=(("| a | b | c |",),)),
    }
    for tag, table in samples.items():
        path = _write(tmp_path, f"chain_{abs(hash(tag))}", table)
        info = RT.inspect_xlsx(path)
        assert info is not None, tag

        raw = [
            (sheet["nonempty_rows"], sheet["max_columns"])
            for sheet in info["sheets"]
        ]
        from_openpyxl = []
        for view in XW.read_sheet_views(path):
            nonempty = [
                row
                for row in view.rows
                if any(c is not None and str(c).strip() for c in row)
            ]
            from_openpyxl.append((
                len(nonempty),
                max(
                    (
                        sum(1 for c in row if c is not None and str(c).strip())
                        for row in nonempty
                    ),
                    default=0,
                ),
            ))
        assert raw == from_openpyxl, (
            f"★{tag}：原始 XML 与 openpyxl 两条链的行/列数不一致 —— "
            f"那判据看到的与其它门禁看到的不是同一份结构：{raw} != {from_openpyxl}"
        )


def test_baseline_xlsx_sha256_matches_the_recorded_value() -> None:
    """★R-88：凡引用"这份产物"，先确认它就是记录里那一份。"""
    if not BASELINE_XLSX.exists():  # pragma: no cover
        pytest.skip(f"缺基线产物：{BASELINE_XLSX}")
    digest = hashlib.sha256(BASELINE_XLSX.read_bytes()).hexdigest()
    assert digest == BASELINE_SHA256, (
        f"★基线产物已被改动（R-88）：{digest} != {BASELINE_SHA256}"
    )


# ===========================================================================
# 二、★三类真缺陷样本 ⇒ 必须 fail（C-3 通用纪律：不得靠放宽判据实现）
# ===========================================================================


def test_empty_sheet_is_rejected_by_content_amount(tmp_path: Path) -> None:
    """★真缺陷 ①「空表」：只有表头、无数据行 ⇒ `content_amount` 必须 **fail**。"""
    path = _write(tmp_path, "empty", TableContent(header=("a", "b"), rows=()))
    result = _statuses(path)["content_amount"]
    assert result["status"] == "fail", (
        f"★空表未被拒（C-3 通用纪律：新判据必须能拒掉真实缺陷样本）：{result}"
    )
    hits = " ".join(result.get("hits", []))
    assert "内容量不足" in hits, hits


def test_single_row_title_is_rejected_by_content_amount(tmp_path: Path) -> None:
    """★真缺陷 ②「单行标题」：1 行 × 1 列 ⇒ `content_amount` 必须 **fail**。"""
    path = _write(tmp_path, "title", TableContent(header=("标题",), rows=()))
    result = _statuses(path)["content_amount"]
    assert result["status"] == "fail", f"★单行标题未被拒：{result}"


def test_text_disguised_table_inside_one_cell_is_rejected(tmp_path: Path) -> None:
    """★真缺陷 ③「纯文本伪装」：markdown 表格被塞进**一个单元格** ⇒ `real_table` 必须 **fail**。

    这是 FR-016 在**电子表格载体**上的真实形态 ——
    读者在单元格里看到的是 `季度 | 收入 | 毛利率` 这样一行纯文本，**不是表格**。
    """
    path = _write(
        tmp_path,
        "fake",
        TableContent(header=("说明",), rows=(("| 季度 | 收入 | 毛利率 |",),)),
    )
    result = _statuses(path)["real_table"]
    assert result["status"] == "fail", (
        f"★单元格里的伪装表格未被拒（FR-016）：{result}"
    )
    hits = " ".join(result.get("hits", []))
    assert "伪装" in hits, hits
    # ★必须能定位到**哪张工作表**（R-54）
    assert "工作表" in hits, f"★未定位到工作表：{hits}"


def test_whitespace_aligned_fake_table_is_rejected(tmp_path: Path) -> None:
    """★真缺陷 ③ 的第二种形态：**空白对齐**伪装（≥3 列被 3+ 空格分开）。"""
    path = _write(
        tmp_path,
        "fake_ws",
        TableContent(header=("说明",), rows=(("季度   收入   毛利率",),)),
    )
    result = _statuses(path)["real_table"]
    assert result["status"] == "fail", f"★空白对齐伪装未被拒：{result}"


def test_three_defects_all_land_on_a_gate_that_fails(tmp_path: Path) -> None:
    """★汇总：三类真缺陷**各自**都有门禁判 `fail`（不是 `not_checked`）。

    ⚠️ 这条与上面三条的区别：它断言的是「**不是** `not_checked`」——
    在 fail-closed 下 `not_checked` 也等于拒交，但**理由不同**（R-42）：
    前者是"判定为缺陷"，后者是"判不了"。**验收要求的是前者。**
    """
    defects = {
        "空表": TableContent(header=("a", "b"), rows=()),
        "单行标题": TableContent(header=("标题",), rows=()),
        "单元格内伪装": TableContent(header=("说明",), rows=(("| a | b | c |",),)),
    }
    for tag, table in defects.items():
        path = _write(tmp_path, f"defect_{abs(hash(tag))}", table)
        checks = _statuses(path)
        failing = [
            name
            for name in ("content_amount", "real_table")
            if checks[name]["status"] == "fail"
        ]
        assert failing, (
            f"★真缺陷「{tag}」没有任何门禁判 fail —— "
            f"content_amount={checks['content_amount']['status']} "
            f"real_table={checks['real_table']['status']}"
        )


# ===========================================================================
# 三、★双向（R-24 / R-55）：合规产物**不得**被误拒
# ===========================================================================


def test_clean_sheet_is_not_rejected(tmp_path: Path) -> None:
    """★★方向②：一份合规的 xlsx 必须 **pass**（防过度收紧）。

    ⚠️ 没有这一条，一个"永远返回 fail"的实现能在上面四条里**完美通过**。
    """
    path = _clean(tmp_path)
    checks = _statuses(path)
    for name in ("content_amount", "real_table", "placeholder_text", "repeated_slide"):
        assert checks[name]["status"] == "pass", (
            f"★方向②失败：合规 xlsx 被「{name}」误拒：{checks[name]}"
        )


def test_real_baseline_xlsx_passes_both_new_gates() -> None:
    """★★真实产物（不是夹具）上两条新判据都 `pass` —— R-52 可达性。

    ⚠️ `baseline-xlsx-01.xlsx` 实测 4 行 × 4 列、16 个单元格。
    """
    if not BASELINE_XLSX.exists():  # pragma: no cover
        pytest.skip(f"缺基线产物：{BASELINE_XLSX}")
    assert RT.check(artifact_path=BASELINE_XLSX, kind="xlsx")["status"] == "pass"
    assert (
        CA.check([], kind="xlsx", artifact_path=BASELINE_XLSX)["status"] == "pass"
    )


def test_larger_sheet_than_the_floor_still_passes(tmp_path: Path) -> None:
    """★方向②的边界：**刚好等于下限**（2 行 × 2 列）也必须 pass。

    ⚠️ 判据用的是 `>=`。若写成 `>`，"最低可构成"就变成"必须超过最低构成"，
    与 docstring 声明的定值不符 —— 这条把运算符钉住。
    """
    path = _write(
        tmp_path,
        "floor",
        TableContent(header=("a", "b"), rows=(("1", "2"),)),
    )
    info = RT.inspect_xlsx(path)
    sheet = info["sheets"][0]
    assert sheet["nonempty_rows"] == XLSX_MIN_TABLE_ROWS, sheet
    assert sheet["max_columns"] == XLSX_MIN_TABLE_COLUMNS, sheet
    assert sheet["has_grid"] is True, sheet
    assert _statuses(path)["content_amount"]["status"] == "pass"


# ===========================================================================
# 四、★R-79 活标本：旧口径**真的**会拒掉一份合规表格
# ===========================================================================


def test_old_prose_threshold_would_have_rejected_a_legal_sheet(
    tmp_path: Path,
) -> None:
    """★★★把**同一份合规 xlsx** 的视图喂给**旧口径**（pptx 页/字），证明它 `fail`。

    ## 这条是本任务「判据单位错了」的**可复现对照**，不是论断

    旧口径 = 「≥1 段 且 ≥120 字」。合规的 3 行 × 4 列 xlsx 读出的文本是
    `片区 种植面积(亩) 亩产(吨) 总产量(吨)` + 3 行数据 —— **远不到 120 字**。
    ⇒ 同一份**完全合规**的产物：走 `kind="xlsx"` **pass**，走旧口径 **fail**。
    **两个结果不可能都对** —— 这就是"判据量与它声称要量的东西不是同一个量"。

    ⚠️ **同时修正 Lead 的一处措辞**：Lead 说「**任何** xlsx 必然 fail」。
    实测**不是**字面事实 —— 行数够多的工作簿能凑够 120 字而 `pass`
    （`test_enough_rows_makes_the_old_threshold_pass_by_accident` 钉住这一点）。
    准确说法是：**该阈值与"这张表有没有内容"无关，它数的是字符**。
    """
    path = _clean(tmp_path)
    view = [v.to_view() for v in XW.read_sheet_views(path)]
    chars = sum(
        CA.count_content_chars(line)
        for page in view
        for line in page.get("paragraphs", [])
    )
    assert chars < CA.MIN_CONTENT_CHARS, (
        f"★前提不成立：这份夹具读出 {chars} 字，已够 {CA.MIN_CONTENT_CHARS} 字 —— "
        "那就证明不了旧口径会误杀它"
    )

    # 旧口径（把 xlsx 当 pptx 页来量）
    old = CA.check(view, kind="pptx")
    assert old["status"] == "fail", (
        f"★前提不成立：旧口径居然没拒它，那「单位错了」这个论断就没了证据：{old}"
    )
    # 新口径（行 / 表）
    new = CA.check([], kind="xlsx", artifact_path=path)
    assert new["status"] == "pass", new
    assert old["status"] != new["status"], (
        "★同一份产物在两种口径下必须给出不同结论 —— 否则本测试没有证明力"
    )


def test_enough_rows_makes_the_old_threshold_pass_by_accident(
    tmp_path: Path,
) -> None:
    """★修正 Lead 的措辞：「**任何** xlsx 必然 fail」**不是**字面事实。

    实测：行数够多时字符数会超过 120，旧口径**会 pass** ——
    而它 `pass` 的原因是**行数**，不是"内容够充分"。
    ⇒ 这才是"判据单位错误"的完整形态：**该拒的没拒（假绿）与不该拒的拒了（误杀）
    同时存在**，两个方向都错。
    """
    many = tuple((f"片区{i}", str(400 + i), "1.20", str(500 + i)) for i in range(12))
    path = _write(
        tmp_path, "manyrows", TableContent(header=_CLEAN_HEADER, rows=many)
    )
    view = [v.to_view() for v in XW.read_sheet_views(path)]
    chars = sum(
        CA.count_content_chars(line)
        for page in view
        for line in page.get("paragraphs", [])
    )
    assert chars >= CA.MIN_CONTENT_CHARS, (
        f"★前提不成立：12 行只读出 {chars} 字，凑不够 {CA.MIN_CONTENT_CHARS} 字"
    )
    assert CA.check(view, kind="pptx")["status"] == "pass", (
        "★旧口径在行数够多时会 pass —— 这正是它「量错了东西」的证据"
    )
    # 而新口径同样 pass（两者在这里**恰好**一致，但理由完全不同）
    assert _statuses(path)["content_amount"]["status"] == "pass"


# ===========================================================================
# 五、★R-50：复用而不是新造第二套行/列解析
# ===========================================================================


def test_content_amount_reuses_the_single_structural_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """★★R-50：`content_amount` 的 xlsx 判据**必须**经由 `real_table.inspect_xlsx()`。

    ## 为什么必须钉住"复用"这件事

    两个门禁问的是**同一份结构事实**（"这张表是不是 ≥N 行 × ≥M 列"）。
    若各写一套 `row`/`cell` 解析，两处会**独立漂移**：
    某一侧改了阈值或口径，另一侧**照样绿**（本项目反复出现的
    "同一条规则两份复制，其中一份已经漂移"）。
    ⇒ 本测试**替换** `inspect_xlsx`，若 `content_amount` 真的调它，返回值必然被替换掉。
    """
    called: list[object] = []
    real = RT.inspect_xlsx

    def spy(path: object):
        called.append(path)
        return real(path)  # type: ignore[arg-type]

    monkeypatch.setattr(RT, "inspect_xlsx", spy)
    path = _clean(tmp_path)
    result = CA.check([], kind="xlsx", artifact_path=path)
    assert called, (
        "★content_amount 没有调用 real_table.inspect_xlsx —— "
        "它自己新造了一套行/列解析（R-50 违规：两条会独立漂移的判据）"
    )
    assert result["status"] == "pass", result

    # ★负对照（同一条断言的反面）：把它换成"读不出"，结论必须随之改变
    monkeypatch.setattr(RT, "inspect_xlsx", lambda path: None)
    unreadable = CA.check([], kind="xlsx", artifact_path=path)
    assert unreadable["status"] == "not_checked", (
        f"★复用点没被真正使用（换了实现结论不变）：{unreadable}"
    )


# ===========================================================================
# 六、★R-53：xlsx **不**复刻 docx 的"有真表格就跳过伪装检测"盲区
# ===========================================================================


def test_real_grid_does_not_excuse_a_disguised_cell(tmp_path: Path) -> None:
    """★★R-53：**有真网格**时，另一个单元格里的伪装表格**仍须 fail**。

    ## 为什么 xlsx 不复刻 docx 的盲区（这是**有意的差异**，不是不一致）

    docx 侧是"全文档有 `<w:tbl>` ⇒ 整体跳过伪装检测"（只留痕迹），
    因为 docx 只有"全文档"一个口径（节型声明不可靠）。
    工作簿天然按**工作表**分隔，且**所有内容本来就在单元格里** ——
    "一格文本伪装成表格"是该载体上 FR-016 的**唯一真实形态**。
    若因为"别处有真网格"就放行它，等于说"只要有真表，假的也算数"。

    ⚠️ **R-55 反向风险已实测**：判据（与 docx 共用的 `_looks_like_fake_table`）
    要求 ≥2 个管道符且 ≥3 个非空管道列、或 ≥3 段被 `\\t`/3+ 空格分开 ——
    本项目真实基线 xlsx **0 命中**（见 `test_real_baseline_xlsx_passes_both_new_gates`）。
    """
    path = _write(
        tmp_path,
        "mixed",
        TableContent(header=_CLEAN_HEADER, rows=_CLEAN_ROWS),
        TableContent(header=("备注",), rows=(("季度 | 收入 | 毛利率",),)),
    )
    info = RT.inspect_xlsx(path)
    assert len(info["sheets"]) == 2, info
    # ★前提：第 1 张表**确实**有真网格（否则这条测的不是"豁免"）
    assert info["sheets"][0]["has_grid"] is True, info["sheets"][0]

    result = RT.check(artifact_path=path, kind="xlsx")
    assert result["status"] == "fail", (
        f"★复刻了 docx 的 R-53 盲区：有真网格就放行了伪装表格：{result}"
    )


def test_sheet_with_only_a_disguise_and_no_grid_is_rejected(tmp_path: Path) -> None:
    """★R-53 的另一半：**没有**真网格时伪装必须 fail（docx 的同款行为）。"""
    path = _write(
        tmp_path,
        "onlyfake",
        TableContent(header=("说明",), rows=(("| a | b | c |",),)),
    )
    result = RT.check(artifact_path=path, kind="xlsx")
    assert result["status"] == "fail", result
    assert "真网格 0 张" in result["detail"], (
        f"★detail 必须报出「真网格 0 张」这一物证：{result['detail']}"
    )


# ===========================================================================
# 七、★R-54：pass 必须报扫描量；R-42：not_checked 的理由必须分类正确
# ===========================================================================


def test_pass_detail_reports_the_scanned_volume(tmp_path: Path) -> None:
    """★R-54：`pass` 的 detail 必须报**扫了多少**（否则读者无从判断覆盖面）。"""
    path = _clean(tmp_path)
    rt = RT.check(artifact_path=path, kind="xlsx")
    assert "1 张工作表" in rt["detail"] or "全工作簿 1 张" in rt["detail"], rt
    ca = CA.check([], kind="xlsx", artifact_path=path)
    assert "1 张工作表" in ca["detail"] and "个单元格" in ca["detail"], ca


def test_no_grid_and_no_disguise_is_not_checked_with_a_real_reason(
    tmp_path: Path,
) -> None:
    """★R-42/R-89：无网格也无伪装 ⇒ `real_table` 记 `not_checked`，
    理由是「无法区分本就无需表格与要了却没产出」，**不是**「未实现」。"""
    path = _write(tmp_path, "nogrid", TableContent(header=("标题",), rows=()))
    result = RT.check(artifact_path=path, kind="xlsx")
    assert result["status"] == "not_checked", result
    assert "尚未实现" not in result["detail"], (
        f"★理由写成了「未实现」—— 那是 R-42 混用（判据已实现，只是缺输入）：{result}"
    )
    assert "请求是否要求表格" in result["detail"], result


# ===========================================================================
# 八、★★仍未解决的交付阻塞：chart_data_points
# ===========================================================================


def test_chart_data_points_is_still_the_remaining_xlsx_blocker() -> None:
    """★★★**xlsx 至今仍不可交付** —— 剩下的阻塞者是 `chart_data_points`。

    ## 为什么这条必须存在

    任务书的判断是「实现 `real_table` 对 xlsx（**这是 xlsx 可交付的最后一块**）」。
    **实测：不是。** 补上 `content_amount` + `real_table` 之后，
    `chart_data_points` 对 xlsx **仍然恒为 `not_checked`**（矩阵声明的
    `COVERAGE_NOT_IMPLEMENTED`）—— 而 fail-closed 下 `not_checked` == 拒交（R-83）。

    ⇒ 本测试把这一事实**钉成断言**：它现在会因为"仍未解决"而**通过**，
    将来 `chart_data_points` 支持 xlsx 后它会**变红**，提醒维护者更新本注释
    与 `GATE_COVERAGE_MATRIX`（**R-79：交付会让别人文件里的理由变假**）。

    ⚠️ 提供**全部**输入（materials + request + constraints）后依然 `deliverable=False`，
    且剩下的 `not_checked` 里**只有** `chart_data_points` 是"判据未实现"，
    另外两项分别是报告层（C-3.1 排除）与输入相关项。

    ## ★★2026-10-13 更新：它**按设计变红**了，阻塞者已移除

    ```
    task-59（Lead 补完）发现并修掉了**三个叠加的缺陷**：
      ① `check()` 里没有 `.xlsx` 分派分支（实现写了、没接线）
      ② `inspect_sheet_charts()` 调用的 `real_table.read_sheet_cells()` **不存在**
      ③ `except Exception: return None` 把 ② 的 `AttributeError`
         **吞成「读不出」** ⇒ 记 not_checked ⇒ 静默且**不变红**（R-92）
    ⇒ 修完后实测：给全部输入 `deliverable = True`，剩余 not_checked 只有报告层那一项。
    ```

    **⇒ 本测试的断言已按 R-79 更新为"已解决"状态，原断言保留在代码注释里作为历史记录。**
    **⇒ 它是本项目「把当前状态钉成断言」这一手法的**正例**：**
    该红的时候红了，而且**只红这一条**、失败信息直接说清了原因。
    """
    if not BASELINE_XLSX.exists():  # pragma: no cover
        pytest.skip(f"缺基线产物：{BASELINE_XLSX}")

    checks = RP.check_artifact(
        artifact_path=BASELINE_XLSX,
        kind="xlsx",
        materials=MATERIALS,
        request="请生成一份2024年各片区产量对比的电子表格。",
        constraints={"pages": 1},
    )
    by_name = {c["name"]: c for c in checks}

    # ★前提：两个新判据确实 pass（否则下面测的是别的问题）
    assert by_name["content_amount"]["status"] == "pass", by_name["content_amount"]
    assert by_name["real_table"]["status"] == "pass", by_name["real_table"]

    remaining = [c["name"] for c in checks if c["status"] == "not_checked"]
    # ★原断言（task-58，已按 R-79 更新）：
    #     assert "chart_data_points" in remaining
    #     assert by_name["chart_data_points"]["detail"].startswith("**判据未实现**")
    #     assert RP.is_deliverable(checks) is False
    #     assert set(RP.GATE_COVERAGE_MATRIX["xlsx"]) == {"chart_data_points"}
    # ⇒ ★它**按设计变红**了：task-59 接线后阻塞者已移除。这正是本测试存在的意义
    #   （R-79 的正向用法：断言写死了"当前状态"，交付使它变假 ⇒ 提醒维护者更新）。
    assert "chart_data_points" not in remaining, (
        "★chart_data_points 又变成 not_checked 了 —— 接线被回退？"
    )
    assert by_name["chart_data_points"]["status"] == "pass", by_name["chart_data_points"]
    # ★2026-11-01 AC-18（契约 1.1.0）：第 13 项 `total_section_summary`。
    #   xlsx 没有「文档流末节」概念 ⇒ 矩阵声明 not_applicable ⇒ 不参与合取式，
    #   但**必须传 kind** 才生效（保守边界 3：不传 kind 什么都不排除）。
    assert RP.is_deliverable(checks, kind="xlsx") is True, (
        "★xlsx 不再可交付 —— 有新的结构性缺口出现，请更新本测试（R-79）"
    )
    # ★原断言 `declared == set()` 按 R-79 更替：现在有一项**概念不适用**声明，
    #   它不是「判据没写」而是「这个概念不存在」（两者代价不同，见 R-107）。
    declared = set(RP.GATE_COVERAGE_MATRIX["xlsx"])
    assert declared == {"total_section_summary"}, (
        f"★xlsx 的矩阵声明变了：{sorted(declared)} —— "
        "本测试与矩阵注释需要同步（R-79）"
    )
    assert (
        RP.GATE_COVERAGE_MATRIX["xlsx"]["total_section_summary"]
        == RP.COVERAGE_NOT_APPLICABLE
    )
    # ★剩下的 not_checked = 报告层那一项（C-3.1 有意排除）+ AC-18 的概念不适用项
    assert remaining == ["total_section_summary", "cross_artifact_consistency"], (
        f"★剩余 not_checked = {remaining} —— 若出现这两项以外的项，"
        "说明 xlsx 又有结构性缺口（R-83：fail-closed 下 not_checked == 拒交）"
    )
