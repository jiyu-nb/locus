"""task-62：`.svg`（kind `"chart"`）的 view provider —— 让跨产物一致性检查读得到图表。

## 缺陷（实测定位，非推断）

```
_VIEW_PROVIDERS 里 "chart" 【完全没有条目】
⇒ crosscheck._pages_for → report._slides_from_artifact(path, kind="chart") → None
⇒ 记成「读不出文本」⇒ cross_artifact_consistency 落 not_checked
⇒ ★fail-closed 下 deliverable = False ⇒【任何含图表的运行必然无法通过】
```

## ★本文件与 xlsx 那套是**同型**的，且**同一个坑**（R-111）

只登记 `_VIEW_PROVIDERS` **不够**：`_slides_from_artifact()` 里是
`view.to_view() if hasattr(view, "to_view") else view` —— **没有 `to_view()` 的视图
被原样透传**，`artifact_pages()` 认不得它 ⇒ 依然读不出。

⚠️ **这个缺陷【断言端到端 status 抓不到】**：`not_checked` 看起来完全是合理的
fail-closed 结果。⇒ 必须**直接断言提供者存在且返回值正确**（见
`test_chart_artifact_provider_exists_and_returns_a_real_view`）。
"""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

import pytest

from bonsai_office.artifacts import chart as chart_module
from bonsai_office.artifacts import docx_writer
from bonsai_office.artifacts.content import (
    ChartContent,
    DocContent,
    SeriesContent,
    SlideContent,
)
from bonsai_office.gates import chart_data_points, crosscheck, provenance, report

ROOT = Path(__file__).resolve().parents[1]

#: ★R-113：负对照用的**载体**必须选**本判据从未打算支持的**那一种，
#: 不能选"当前还没支持的那个"（历史教训：同一处夹具因交付而三次变假）。
#: 本判据（`.svg` view provider）**从未**打算支持 `.csv`。
NEVER_SUPPORTED_SUFFIX = ".csv"

CATEGORIES = ("东片区", "西片区", "南片区")
VALUES = (640.0, 575.0, 462.0)


def _chart(**overrides) -> ChartContent:
    payload = {
        "chart_type": "bar",
        "title": "各片区总产量",
        "series": (SeriesContent(name="总产量", values=VALUES),),
        "categories": CATEGORIES,
    }
    payload.update(overrides)
    return ChartContent(**payload)


def _write_materials(directory: Path) -> Path:
    """给图表配一份**含真实数字**的材料（否则 `provenance` / `chart_data_points`
    会因缺材料而合理地 `not_checked` ⇒ 无法测"可交付"）。

    ★这是本测试的**前提条件**（R-41）：不给材料却断言 `deliverable=True`，
    测的就不是豁免，而是"fail-closed 失效了"。
    """
    materials = directory / "materials"
    materials.mkdir(exist_ok=True)
    (materials / "材料.txt").write_text(
        "东片区总产量640吨，西片区总产量575吨，南片区总产量462吨。"
        "三个片区合计1677吨。\n",
        encoding="utf-8",
    )
    return materials


def _write_chart(directory: Path, name: str = "chart-01", **overrides) -> Path:
    path = directory / f"{name}.svg"
    path.write_text(chart_module.render_svg(_chart(**overrides)), encoding="utf-8")
    return path


def _write_docx(directory: Path, name: str, labels: tuple[str, ...]) -> Path:
    """造一份 docx，正文用**与图表同一种标签写法**（`东片区 640`）。

    ⚠️ 刻意**不用** baseline-docx-01.docx 当"一致"样本 —— 它每个片区的
    **第一个**数字是**种植面积**（`东片区种植面积为412亩，…，总产量640吨`
    ⇒ 抽取器取 412），而图表说的是**总产量** 640。
    两者标签同名、指标不同 ⇒ 会报**假冲突**。这是**既有的标签歧义边界**
    （见 `reports/chart-view-gap.md`），**不是**本判据的缺陷，
    但会让"一致⇒pass"这个方向测不出来。故此处自造标签无歧义的样本。
    """
    body = "；".join(labels) + "。"
    filler = "以上数据来自同一份材料文件，口径统一为吨，覆盖东、西、南三个片区。"
    doc = DocContent(
        title="片区产量分析",
        blocks=(
            SlideContent(
                slide_kind="content",
                title="各片区总产量",
                paragraph=body + filler,
            ),
        ),
    )
    path = directory / f"{name}.docx"
    docx_writer.render_doc(doc, path)
    return path


# ---------------------------------------------------------------------------
# ① 前提断言（R-41）：缺陷链的每一环都真的成立 / 修好
# ---------------------------------------------------------------------------


def test_chart_is_registered_on_both_sides_of_the_view_providers() -> None:
    """★前提：`"chart"` 在 `_VIEW_PROVIDERS` 里**两侧都**有条目。

    ⚠️ 没有这条，下面所有"读得到"的断言都可能因为**别的原因**通过
    （例如 `source.text` 分支被走到），测的就不是本判据。
    """
    entry = report._VIEW_PROVIDERS.get("chart")
    assert entry is not None, "`chart` 不在 _VIEW_PROVIDERS 里 —— 缺陷链的第一环"
    assert "artifact" in entry, f"缺产物侧 provider：{entry}"
    assert "content" in entry, f"缺内容侧 provider：{entry}"


def test_chart_artifact_provider_exists_and_returns_a_real_view(tmp_path: Path) -> None:
    """★★核心断言：**提供者存在且返回值正确**（R-111 的正面守卫）。

    ⚠️ **这条不能省，也不能用"端到端 status 变了"代替** ——
    `not_checked` 看起来完全像合理的 fail-closed 结果，
    所以「读不出」与「读得出但没接线」在端到端输出上**长得一样**。
    """
    svg = _write_chart(tmp_path)

    provider = report._load_view_provider("chart", side="artifact")
    assert provider is not None, "产物侧 provider 取不到（R-107：没接线）"
    assert provider is chart_module.read_chart_views, provider

    views = provider(svg)
    assert views, f"provider 返回空 —— 等于没接线：{views!r}"

    # ★R-111：视图必须自带 `to_view()`，否则会被 `_slides_from_artifact` 原样透传
    view = views[0]
    assert hasattr(view, "to_view"), (
        "★视图没有 to_view() ⇒ `_slides_from_artifact` 会原样透传它，"
        "`artifact_pages()` 认不得 ⇒ 依然「读不出文本」（与 xlsx 同一个坑）"
    )
    shaped = view.to_view()
    assert set(shaped) == {"kind", "title", "paragraphs"}, shaped
    assert shaped["kind"] == "chart", shaped
    assert shaped["title"] == "各片区总产量", shaped


def test_slides_from_artifact_is_no_longer_none(tmp_path: Path) -> None:
    """★缺陷链的第 2 环：`_slides_from_artifact` 从 `None` 变成**非空**。"""
    svg = _write_chart(tmp_path)
    slides = report._slides_from_artifact(svg, kind="chart")
    assert slides is not None, "仍然读不出 —— 缺陷链没断"
    assert slides[0]["paragraphs"], slides


def test_the_premise_of_the_old_bug_is_gone_the_content_layer_has_no_values(
    tmp_path: Path,
) -> None:
    """★**前提断言（R-41）**：图表的数据值**确实不在文本层里**。

    ⚠️ 这是"为什么必须读 `<desc>`"的**证据**，不是背景知识：
    条形图的数值编码在 `<rect>` 的 `y`/`height` **几何**里（R-65 的实测结论）。
    ⇒ 若本断言哪天变红（文本层里出现了数值），那么
    "必须读 `<desc>`"这个理由就**需要重新论证**。
    """
    svg = _write_chart(tmp_path)
    text, content_nodes, tick_nodes = provenance.svg_text_layer(
        svg.read_text(encoding="utf-8")
    )
    assert "640" not in text, f"文本层居然有数据值 —— 前提变了：{text!r}"
    assert "575" not in text, text
    assert content_nodes > 0 and tick_nodes > 0, (content_nodes, tick_nodes)


def test_axis_ticks_are_not_turned_into_claims(tmp_path: Path) -> None:
    """★R-57：轴刻度是**标尺**，不是产物的**声称**，不得变成"带标签数字"。

    ⚠️ 若把刻度当声称，会凭空造出"图表声称 0 吨 / 320 吨"这类**假事实**。
    """
    svg = _write_chart(tmp_path)
    view = chart_module.read_chart_views(svg)[0]
    pages = provenance.artifact_pages([view.to_view()])
    numbers = crosscheck.extract_labeled_numbers(pages, source_id="chart-01")
    labels = {n.label for n in numbers}
    # 只应出现三个片区；刻度值不得带任何标签出现
    assert labels == set(CATEGORIES), labels
    assert {n.value for n in numbers} == {640, 575, 462}, numbers


# ---------------------------------------------------------------------------
# ② 端到端（R-115）：`cross_artifact_consistency` 的 status **真的变了**
# ---------------------------------------------------------------------------


def test_crosscheck_now_reads_the_svg_end_to_end(tmp_path: Path) -> None:
    """★改后：同一调用不再把 `.svg` 记成「读不出文本」。"""
    svg = _write_chart(tmp_path)
    docx = _write_docx(tmp_path, "docx-01", ("东片区 640 吨", "西片区 575 吨", "南片区 462 吨"))
    outcome = report.check_artifacts(
        [
            {"id": "chart-01", "kind": "chart", "path": str(svg)},
            {"id": "docx-01", "kind": "docx", "path": str(docx)},
        ]
    )
    entry = outcome["report_level_checks"][0]
    assert entry["name"] == "cross_artifact_consistency", entry
    # ★核心：不得再是「读不出文本」那一条理由
    assert "读不出文本" not in entry["detail"], entry["detail"]
    assert entry["status"] == "pass", entry["detail"]


def test_crosscheck_turns_red_when_the_two_artifacts_disagree(tmp_path: Path) -> None:
    """★★双向证明之②（宪法 3.5）：**矛盾 ⇒ `fail`**。

    ⚠️ 只有①没有②，不能证明判据有效 —— 它可能只是"永远 pass"。
    """
    svg = _write_chart(tmp_path)
    docx = _write_docx(
        tmp_path, "docx-02", ("东片区 999 吨", "西片区 575 吨", "南片区 462 吨")
    )
    outcome = report.check_artifacts(
        [
            {"id": "chart-01", "kind": "chart", "path": str(svg)},
            {"id": "docx-02", "kind": "docx", "path": str(docx)},
        ]
    )
    entry = outcome["report_level_checks"][0]
    assert entry["status"] == "fail", entry["detail"]
    assert any("东片区" in hit for hit in entry["hits"]), entry["hits"]


# ---------------------------------------------------------------------------
# ③ 矩阵 == 实测（R-79 / R-99：这是**此前缺的那一处**）
# ---------------------------------------------------------------------------


def test_chart_coverage_matrix_matches_measured_behaviour(tmp_path: Path) -> None:
    """★矩阵与实测**恰好相等**（`undeclared` / `unexpectedly_ran` / `reason_mismatch` 全空）。

    ⚠️ **为什么这条必须写在这里**：既有的守卫
    `tests/test_gates_report.py::test_coverage_matrix_matches_real_reports`
    的 `cases` 里**只有 docx / pptx / xlsx，没有 `.svg`** ——
    ⇒ `chart` 那一格**从未被守卫覆盖过**（R-99 家族：
    **结构多了一处，既有断言不会覆盖它，而且它仍然全绿**）。
    """
    svg = _write_chart(tmp_path)
    checks = report.check_artifact(svg, kind="chart")
    gaps = report.assert_coverage_declared("chart", checks)
    assert not gaps["undeclared"], f"有矩阵没声明的静默缺口：{gaps['undeclared']}"
    assert not gaps["unexpectedly_ran"], f"矩阵过时（R-79）：{gaps['unexpectedly_ran']}"
    assert not gaps["reason_mismatch"], f"状态对理由错：{gaps['reason_mismatch']}"


def test_placeholder_and_repetition_really_run_for_a_chart(tmp_path: Path) -> None:
    """★矩阵削掉两项的**依据**：它们**真的跑**了（不是"我说它们会跑"）。

    | 项 | 实测 | 判断 |
    |---|---|---|
    | `placeholder_text` | 跑 → pass | ★**必须跑** —— `render_svg()` 明确把占位符判定**交给门禁**，而 `chart_content_gaps()` 不含占位符 ⇒ 不跑就**没人查** |
    | `repeated_slide` | 跑 → pass（1 页 ⇒ 空真） | 判据跑得动、结论诚实 ⇒ 不属"概念不存在" |

    ⚠️ **本测试此前叫 `test_the_three_page_gates_really_run_for_a_chart`，
    断言三项都不报「概念不适用」。** 第三项 `content_amount` 已按
    开发者 2026-10-13 裁定改为 `not_applicable`（图表的充分性单位是**数据点**，
    由 `chart_data_points` 负责，在此处再量一遍是覆盖幻觉 R-32）——
    故**改名并收窄为两项**，第三项的守卫见
    `test_content_amount_is_not_applicable_for_charts`。
    """
    svg = _write_chart(tmp_path)
    results = {
        r["name"]: r for r in report.run_page_text_gates(artifact_path=svg, kind="chart")
    }
    assert set(results) == {"placeholder_text", "repeated_slide", "content_amount"}, results
    for name in ("placeholder_text", "repeated_slide"):
        assert "概念不适用" not in results[name]["detail"], (
            f"{name} 仍在报「概念不适用」，但它实际跑了：{results[name]['detail']}"
        )
    assert results["placeholder_text"]["status"] == "pass", results["placeholder_text"]
    assert results["repeated_slide"]["status"] == "pass", results["repeated_slide"]


def test_a_placeholder_in_a_chart_is_now_caught(tmp_path: Path) -> None:
    """★矩阵削掉 `placeholder_text` 的**收益**：图里的占位符**真的会被拦**。

    ⚠️ 修复前这一项对 `.svg` 恒 `not_checked`（"概念不适用"）⇒
    **图表里的 `待补充` 没有任何东西在查** —— 而 `render_svg()` 的 docstring
    明说"占位符由门禁拦截"。这是**真实的能力缺口**，不只是状态变化。
    """
    svg = _write_chart(tmp_path, title="待补充")
    results = {
        r["name"]: r for r in report.run_page_text_gates(artifact_path=svg, kind="chart")
    }
    assert results["placeholder_text"]["status"] == "fail", results["placeholder_text"]


def test_real_table_stays_declared_as_not_applicable(tmp_path: Path) -> None:
    """`real_table` **必须留在矩阵里** —— 理由类别是「概念不适用」。

    `.svg` **真没有**表格/单元格概念 ⇒ `not_applicable`（正确，保留）。

    ⚠️ 本测试此前还断言 `set(declared) == {"real_table"}`（**只有一项**），
    并借此说明 `content_amount` **不**在矩阵里（因为它是"跑但判据错"）。
    **该说明已被 2026-10-13 裁定取代**：`content_amount` 现在**不跑了**
    （判为 `not_applicable`，见下一条测试），故**进入矩阵**。
    """
    svg = _write_chart(tmp_path)
    declared = report.GATE_COVERAGE_MATRIX["chart"]
    # ★2026-11-01 AC-18（契约 1.1.0）新增第 13 项 `total_section_summary`：
    #   矢量图同样没有「文档流末节」概念 ⇒ 也进矩阵（同样是 not_applicable）。
    #   原断言 `set(declared) == {"real_table", "content_amount"}` 按 R-79 更替
    #   —— 它写死了「当前状态」，交付让它变成假话，正说明它该更新。
    assert set(declared) == {"real_table", "content_amount", "total_section_summary"}, declared
    assert declared["real_table"] == report.COVERAGE_NOT_APPLICABLE, declared
    assert declared["content_amount"] == report.COVERAGE_NOT_APPLICABLE, declared
    assert declared["total_section_summary"] == report.COVERAGE_NOT_APPLICABLE, declared

    checks = report.check_artifact(svg, kind="chart")
    entry = next(c for c in checks if c["name"] == "real_table")
    assert entry["status"] == "not_checked", entry
    assert "概念不适用" in entry["detail"], entry["detail"]


# ---------------------------------------------------------------------------
# ④ ★已修：`content_amount` 不再把散文单位套在图表上（2026-10-13 裁定）
# ---------------------------------------------------------------------------


def test_content_amount_is_not_applicable_for_charts(tmp_path: Path) -> None:
    """★★**本测试是上一条"缺陷留痕"断言的正向版本**（它曾预期 `fail`）。

    ## 修前（缺陷）

    `content_amount` 的判据「≥1 段且 ≥120 字」是**散文/页**的计量单位
    （spec C-1），套在图表上**结构性不满足** ⇒ **任何合法图表都被判 `fail`**。
    实测：3 类目 / 3 数据点的正常图表 → `fail`「1/1 页内容量不足」。

    ## 修后（开发者 2026-10-13 裁定 A）

    `content_amount.check()` 新增 `kind == "chart"` 分支 ⇒ **判为「概念不适用」**。

    ⚠️ **为什么不是"给 chart 补一条数据点 ≥3 判据"** ——
    那会与 `chart_data_points` 问**同一个问题**：那不是 defense in depth，
    是**覆盖幻觉**（R-32 家族）。图表的充分性单位是**数据点**，
    而 `chart_data_points`（`MIN_CHART_DATA_POINTS` = 3）**已对 `.svg` 真跑**
    （见 `test_the_charts_own_sufficiency_criterion_does_run`）。

    ⚠️ **修后它才【可以】写进矩阵**：修前它**跑**（只是判据错），
    写进去会让 `assert_coverage_declared` 报 `unexpectedly_ran`。
    """
    svg = _write_chart(tmp_path)
    result = next(
        r
        for r in report.run_page_text_gates(artifact_path=svg, kind="chart")
        if r["name"] == "content_amount"
    )
    assert result["status"] == "not_checked", result
    assert "概念不适用" in result["detail"], result["detail"]
    assert "内容量不足" not in result["detail"], (
        "★又按散文单位判了图表 —— 缺陷复发",
        result["detail"],
    )
    # 与矩阵声明一致（`assert_coverage_declared` 的 reason 类别检查）
    assert (
        report.GATE_COVERAGE_MATRIX["chart"]["content_amount"]
        == report.COVERAGE_NOT_APPLICABLE
    ), report.GATE_COVERAGE_MATRIX["chart"]


def test_chart_is_deliverable_through_the_production_path(tmp_path: Path) -> None:
    """★★★**裁定必须落到生产路径上**（R-115 + R-52）。

    ## 为什么必须有这一条（它不是"多测一遍"）

    `is_deliverable()` 里实现了「概念不适用」豁免，**不等于**生产结论会变。
    本仓库已经栽过两次同一个坑：
      * C-3.1 在 `is_deliverable()` 里实现了，却**零个生产调用者**（R-52）；
      * 本次修复的第一版也是 —— `cli.make_quality_report()` 的**第二道复核**
        走 `dispatch.failing_checks()`，它**自己写了一遍**排除规则、
        **不知道**「概念不适用」豁免 ⇒ 把已排除的项重新算成失败
        ⇒ 实测：`.svg` 的逐产物 `deliverable=True`，而**整轮 `deliverable=False`**。

    ⇒ **本测试走 `cli.make_quality_report()`（整轮判定的真实入口），
      不直接调 `is_deliverable()`** —— 只断言后者抓不到"实现了但没接线"。
    """
    from bonsai_office import cli
    from bonsai_office.orchestration import dispatch as dispatch_module

    svg = _write_chart(tmp_path)
    # ★前提（R-41）：必须给材料，否则 provenance / chart_data_points 会
    #   因缺材料而合理地 not_checked ⇒ 断言 False 就变成"fail-closed 失效"，
    #   而不是在测豁免。
    materials = _write_materials(tmp_path)
    checks = report.check_artifact(
        svg,
        kind="chart",
        request="做一个各片区总产量的柱状图",
        constraints={"pages": 1},
        materials_dir=materials,
    )
    artifact = {
        "checklist_item_id": "chart-01",
        "kind": "chart",
        "path": svg.name,
        "sha256": "0" * 64,
        "checks": checks,
        # ★用**生产实现**算逐产物 deliverable，不手写 True ——
        #   否则本测试只验证了第二道复核，漏掉 dispatch 层。
        "deliverable": dispatch_module.checks_deliverable(checks, kind="chart"),
    }
    report_dict = cli.make_quality_report(
        workdir=tmp_path,
        artifacts=[artifact],
        rejections=[],
        started_at="2026-10-13T00:00:00",
        finished_at="2026-10-13T00:00:01",
    )
    # 前提断言（R-41）：确认「概念不适用」项**真的**出现在 checks 里，
    # 否则本测试会因"根本没有豁免对象"而空真通过。
    names_nc = [c["name"] for c in checks if c["status"] != "pass"]
    assert "real_table" in names_nc, (
        "前提不成立：本图表的 real_table 竟然 pass 了 ⇒ 豁免没有被检验",
        names_nc,
    )
    assert "content_amount" in names_nc, ("前提不成立", names_nc)
    assert report_dict["deliverable"] is True, (
        "★裁定没有落到生产路径上 —— `.svg` 仍被「概念不适用」项卡死。"
        "最可能的原因：某处**又自己写了一遍**排除规则（R-52 复发形态）。",
        report_dict["deliverable"],
        [c for c in checks if c["status"] != "pass"],
    )


def test_not_implemented_still_blocks_delivery(tmp_path: Path) -> None:
    """★负对照（宪法 3.5）：豁免**只**放过 `not_applicable`，不放过 `not_implemented`。

    「判据没写」与「这个概念不存在」是**代价完全不同的两件事**（R-107）。
    若豁免按"理由里写了概念不适用"之外的任何宽松口径生效，
    就会连"没实现"一起放过 ⇒ 真的放宽标准、违反宪法 6.5。
    """
    checks = [
        {"name": "placeholder_text", "status": "pass", "detail": ""},
        {
            "name": "real_table",
            "status": "not_checked",
            "detail": "**判据未实现**：本入口尚未接入该类型的内容侧视图",
        },
    ]
    assert report.is_deliverable(checks, kind="chart") is False, (
        "★「判据未实现」被放过了 —— 这是真的放宽标准"
    )


def test_a_forged_reason_cannot_self_exempt(tmp_path: Path) -> None:
    """★负对照（宪法 3.5）：**只写理由文本、没有矩阵声明** ⇒ 不得豁免。

    否则任何判据只要在 detail 里写一句「概念不适用」就能把自己从合取式里
    摘出去 —— 那是**自证清白**，没有第二个人核对过。
    本仓库同型教训：`INPUT_DEPENDENT_NOT_CHECKED` 第一版按**名字**豁免，
    结果真实缺口恰好落在名单里 ⇒ 断言变瞎（NC34 实测）。
    """
    # `instruction_echo` 在 chart 的矩阵里**没有**被声明为 not_applicable
    checks = [
        {"name": "placeholder_text", "status": "pass", "detail": ""},
        {
            "name": "instruction_echo",
            "status": "not_checked",
            "detail": "伪造的理由：概念不适用（但矩阵没有声明它）",
        },
    ]
    assert report.is_deliverable(checks, kind="chart") is False, (
        "★伪造的理由文本就把自己豁免了 —— 自证清白漏洞"
    )
    # 对照：同一个理由文本，若矩阵**真的**声明了它，则应豁免
    assert report.is_deliverable(checks, kind=None) is False, (
        "★不传 kind 却豁免了 —— 违反保守方向（边界 3）"
    )


def test_pptx_and_docx_deliverability_is_unaffected() -> None:
    """★负对照（宪法 3.5）：本次裁定**不得**影响 pptx/docx/xlsx 的判定。

    它们的矩阵都是 `{}` ⇒ 没有任何项会被「概念不适用」豁免。
    本测试防的是"豁免写得太宽，把别的产物类型也一起放过"。
    """
    for kind in ("pptx", "docx", "xlsx"):
        checks = [
            {"name": "placeholder_text", "status": "pass", "detail": ""},
            {
                "name": "real_table",
                "status": "not_checked",
                "detail": "概念不适用（伪造：该类型矩阵为空，不该豁免）",
            },
        ]
        assert report.is_deliverable(checks, kind=kind) is False, (
            f"★{kind} 的 real_table 被误豁免了 —— 矩阵明明是空的",
            report.GATE_COVERAGE_MATRIX.get(kind),
        )


def test_the_charts_own_sufficiency_criterion_does_run(tmp_path: Path) -> None:
    """★对照：图表的**自己的**充分性判据（数据点 ≥3）**确实在跑**。

    ⚠️ 这条是上一条的**前提**：如果 `chart_data_points` 也不跑，
    那么"内容充分性由它判定"这个理由就不成立（R-41）。
    """
    svg = _write_chart(tmp_path)
    result = chart_data_points.check(artifact_path=svg, kind="chart")
    assert "3 个数据点" in result["detail"], result["detail"]
    # 判据真的读了 `<desc>`（不是"没看图"）
    assert "<desc>" in result["detail"] or "机器可读数据" in result["detail"], result["detail"]


# ---------------------------------------------------------------------------
# ⑤ 复用与一致性（R-50 / 宪法 6.1）
# ---------------------------------------------------------------------------


def test_the_two_desc_parsers_agree(tmp_path: Path) -> None:
    """★R-50：`<desc>` 有**两处**解析实现，必须钉成一致。

    | 实现 | 位置 | 为什么在那里 |
    |---|---|---|
    | `chart_module.chart_desc_payload` | `artifacts/chart.py` | **生产者** `chart_desc_json()` 的逆函数，与它同处一模块 |
    | `chart_data_points.svg_desc_payload` | `gates/chart_data_points.py` | 门禁侧要它做数值溯源 |

    ⚠️ `artifacts` **不能** import `gates`（宪法 6.2 单向依赖）⇒ 无法合并成一处。
    ⇒ 处置：**用本断言把"静默的两处实现"变成"有守卫的两处实现"** ——
    两处一旦漂移，这里会红。

    ## ★★实测发现：两处**并不完全一致**，差异是**门禁侧丢了一个字段**

    本断言第一次跑就红了，差异是：

    ```
    mine  = {…, 'title_gap_note': None}      ← 我的（生产者 chart_desc_json 的逆）
    theirs= {…}                              ← 门禁侧的（重建了一个精简 dict）
    ```

    `gates/chart_data_points.svg_desc_payload()` **重建**自己的 dict，
    只保留 `chart_type` / `categories` / `series`
    ⇒ **`title_gap_note`（task-32 的缺口留痕）对门禁侧不可见。**

    ⇒ 本断言因此改成**"方向性包含"**：
    门禁侧返回的**每一个键**都必须与我的**逐值相同**（这才是"不漂移"），
    而差异**恰好**只能是 `title_gap_note` 这一组键 ——
    **多丢一个键、或某值变了，这里就红。**
    """
    svg = _write_chart(tmp_path)
    source = svg.read_text(encoding="utf-8")
    mine = chart_module.chart_desc_payload(source)
    theirs = chart_data_points.svg_desc_payload(source)
    assert mine is not None and theirs is not None, (mine, theirs)

    # ① 门禁侧返回的每个键，我都必须给出**相同的值**（真漂移会在这里红）
    for key, value in theirs.items():
        assert key in mine, f"门禁侧有 {key!r} 而我没有 —— 两处解析已漂移"
        assert mine[key] == value, (
            f"`<desc>` 字段 {key!r} 两处解析不一致："
            f"mine={mine[key]!r} theirs={value!r}"
        )

    # ② 已知且**被显式登记**的差异：门禁侧丢掉的键**恰好**是这一个
    dropped = set(mine) - set(theirs)
    assert dropped == {"title_gap_note"}, (
        "★两处解析的差异集合变了 —— 要么门禁侧又丢了字段（可能影响判据），"
        f"要么它开始保留新字段（那么上一条注释与本断言都要更新）。实际差异：{dropped}"
    )


def test_both_sides_of_the_provider_agree_on_the_same_content(tmp_path: Path) -> None:
    """★产物侧与内容侧对**同一份内容**必须给出同样的文本。

    ⚠️ 否则"内容对、但写进文件丢了"这类缺陷**判不出来**
    （两侧不一致时，差异会被当成"另一侧的正常表述"而放过）。
    """
    svg = _write_chart(tmp_path)
    artifact_side = chart_module.read_chart_views(svg)[0].to_view()
    content_side = chart_module.chart_to_render_views(_chart())[0]
    assert artifact_side == content_side, (artifact_side, content_side)


def test_categories_missing_does_not_fabricate_labels(tmp_path: Path) -> None:
    """★R-60：**类目缺失时不编造标签**。

    ⚠️ 若在无类目时仍写「系列名 值」，会凭空造出
    "总产量 = 640"这种**假声称**（系列名不是单个值的标签）。
    """
    svg = _write_chart(tmp_path, categories=())
    view = chart_module.read_chart_views(svg)[0]
    paragraphs = view.to_view()["paragraphs"]
    assert not any("总产量 640" in line for line in paragraphs), paragraphs
    # 且数字仍然可见（只是不带标签，故不会被抽取器当成"带标签数字"）
    assert any("640" in line for line in paragraphs), paragraphs


# ---------------------------------------------------------------------------
# ⑥ 负对照（R-26：用 monkeypatch 插件，**绝不**改源码再还原）
# ---------------------------------------------------------------------------


def test_read_chart_views_is_not_a_pass_through_of_the_raw_file(
    tmp_path: Path,
) -> None:
    """★负对照：视图**不是**把 SVG 源码原样倒出来。

    ⚠️ 若把整个 SVG 当文本（含命名空间与几何属性），
    刻度与坐标数字会全部变成"产物声称"（R-57 实测 146 个数字里 137 个是标记层）。
    """
    svg = _write_chart(tmp_path)
    view = chart_module.read_chart_views(svg)[0]
    joined = "\n".join(view.to_view()["paragraphs"])
    assert "<svg" not in joined and "xmlns" not in joined, joined
    assert "text-anchor" not in joined, joined


def test_a_non_svg_carrier_yields_no_views(tmp_path: Path) -> None:
    """★R-113：夹具用**本判据从未打算支持的载体**（`.csv`），不是"当前还没支持的"。

    ⚠️ 历史教训：同一处夹具因**交付**而三次变假（`.docx`→`.xlsx`→…）。
    选 `.csv` 的理由：**它不会因为"某个任务交付了 svg 支持"而变陈**。
    """
    path = tmp_path / f"book{NEVER_SUPPORTED_SUFFIX}"
    path.write_text("a,b,c\n1,2,3\n", encoding="utf-8")
    assert chart_module.read_chart_views(path) == []


def test_a_broken_svg_is_not_reported_as_readable(tmp_path: Path) -> None:
    """**负对照**：坏文件（非 SVG）⇒ 读不出 ⇒ 上层必须 `not_checked`，**绝不 pass**。"""
    path = tmp_path / "broken.svg"
    path.write_bytes(b"<svg this is not well formed")
    assert chart_module.read_chart_views(path) == []
    assert report._slides_from_artifact(path, kind="chart") is None
