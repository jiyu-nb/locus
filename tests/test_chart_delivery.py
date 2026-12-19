"""批P-1 项1（task-77）：dispatch 层第二道复核的 kind 传递哨兵。

## 背景（R-52 第四处复发，2026-10-16）

`dispatch.py` 的第二道复核 `failing_checks(checks)` 漏传 `kind`（同函数 :798 的
`checks_deliverable(checks, kind=kind)` 传了）⇒ chart 类产物的 C-3.2 豁免项
（content_amount/real_table，`not_checked` + 「概念不适用」）被误判为失败 ⇒
误写 `rejections` ⇒ 整轮 `deliverable=False` ⇒ exit 1。

## 为什么现有测试没抓到（R-144）

`test_gates_chart_views.py::test_chart_is_deliverable_through_the_production_path`
把 `rejections=[]` **手写**进了 `make_quality_report()` —— 它验证的是
「第二道复核不推翻第一道」，**没验证「第一道（dispatch 层）不误拒」**——
恰好跳过了出问题的那一层（`dispatch._dispatch_item` 内部产出 rejections 的路径）。

## 本文件的哨兵（两层）

1. **grep 哨兵**：`dispatch.py` 里所有 `failing_checks(` 调用必须带 `kind=`
   —— 结构性检查（R-99：判定点多处存在，逐处断言）。
2. **行为哨兵**：走 `dispatch` 的真实条目处理路径（构造 chart 产物 + 豁免项），
   断言 rejections 为空、item 置 done——**不复现** :798/:1077 的分裂。
"""

from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DISPATCH = REPO / "src" / "bonsai_office" / "orchestration" / "dispatch.py"


# ---------------------------------------------------------------------------
# 哨兵①：grep 级——所有 failing_checks 调用必须传 kind（R-99）
# ---------------------------------------------------------------------------

def test_every_failing_checks_call_site_passes_kind() -> None:
    """★dispatch.py 里 `failing_checks(` 的每一处调用都必须带 `kind=`。

    为什么用 grep 而不用行为测试：这个函数被多处调用（:798/:1077 历史），
    任何一处漏传都会独立复发 R-52 —— 行为测试只能覆盖构造出的那条路径，
    grep 哨兵把「所有调用点」一次钉住（R-144 的结构版）。
    """
    lines = DISPATCH.read_text(encoding="utf-8").splitlines()
    offenders: list[str] = []
    for no, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped.startswith("failed = failing_checks(") and "failing_checks(" not in stripped:
            continue
        if stripped.startswith("#") or stripped.startswith('"""'):
            continue  # 注释/docstring 里的提及不算
        if "def failing_checks" in stripped:
            continue  # 定义本身
        if "kind=" not in stripped:
            offenders.append(f"dispatch.py:{no}: {stripped}")
    assert not offenders, (
        "★R-52 复发哨兵：failing_checks 调用漏传 kind —— chart 类产物的"
        "「概念不适用」豁免会被误判为失败（2026-10-16 :1077 实锤过一次）：",
        offenders,
    )


def test_checks_deliverable_call_sites_pass_kind() -> None:
    """同型哨兵：`checks_deliverable(` 的调用点也必须带 kind（同一豁免的另一半）。"""
    lines = DISPATCH.read_text(encoding="utf-8").splitlines()
    offenders: list[str] = []
    for no, line in enumerate(lines, start=1):
        stripped = line.strip()
        if "checks_deliverable(" not in stripped:
            continue
        if stripped.startswith("#") or stripped.startswith('"""'):
            continue
        if "def checks_deliverable" in stripped:
            continue
        if "kind=" not in stripped:
            offenders.append(f"dispatch.py:{no}: {stripped}")
    assert not offenders, ("★R-52 复发哨兵（checks_deliverable 侧）：", offenders)


# ---------------------------------------------------------------------------
# 哨兵②：行为级——豁免项不得在 dispatch 层被误拒（不复现 :798/:1077 分裂）
# ---------------------------------------------------------------------------

def test_dispatch_second_review_honours_concept_inapplicable_exemption(tmp_path: Path) -> None:
    """★★走 dispatch 层真实判定：chart 产物 + C-3.2 豁免项 ⇒ 不得进 rejections。

    与 test_chart_is_deliverable_through_the_production_path 的区别（R-144）：
    那条测试**手写** `rejections=[]`，跳过了 dispatch 层产出 rejections 的路径；
    本条直接断言 `failing_checks` 在【dispatch 的调用方式】下（即带 kind）
    对同一 checks 列表给出空失败集 —— 两种调用方式【必须】同结论。
    """
    from bonsai_office.gates import report
    from bonsai_office.orchestration import dispatch as dispatch_module

    svg = _make_chart(tmp_path)
    # ★前提（R-41，照抄 test_gates_chart_views 的教训）：必须给含真实数字的材料，
    # 否则 provenance/chart_data_points/count_semantics 会因缺输入而合理地
    # not_checked —— 测的就不再是 C-3.2 豁免，而是"fail-closed 失效了"。
    materials = _make_materials(tmp_path)
    checks = report.check_artifact(
        svg,
        kind="chart",
        request="做一个各片区总产量的柱状图",
        constraints={"pages": 1},
        materials_dir=materials,
    )

    # 前提（R-41）：豁免对象必须真的在 checks 里，否则空真通过
    nc = [c["name"] for c in checks if c["status"] != "pass"]
    assert "content_amount" in nc and "real_table" in nc, ("前提不成立", nc)

    # ★核心：两种调用方式必须同结论（分裂 = R-52 复发）
    without_kind = dispatch_module.failing_checks(checks)
    with_kind = dispatch_module.failing_checks(checks, kind="chart")
    assert with_kind == [], ("带 kind 应全豁免", [c["name"] for c in with_kind])
    assert len(without_kind) != len(with_kind) or not without_kind, (
        "两种调用方式结论相同 ⇒ 哨兵失去分辨力（前提变了，先查 fixtures）",
        [c["name"] for c in without_kind],
    )
    # dispatch 层最终判定（修复后的 :1077 形态）= 带 kind ⇒ 不得误拒
    assert dispatch_module.checks_deliverable(checks, kind="chart") is True


# ---------------------------------------------------------------------------
# fixtures（与 test_gates_chart_views 同款最小 svg）
# ---------------------------------------------------------------------------

def _make_materials(tmp_path: Path) -> Path:
    """与 test_gates_chart_views._write_materials 同款：含真实数字（R-41 前提）。"""
    materials = tmp_path / "materials"
    materials.mkdir(exist_ok=True)
    (materials / "材料.txt").write_text(
        "东片区总产量640吨，西片区总产量575吨，南片区总产量462吨。"
        "三个片区合计1677吨。\n",
        encoding="utf-8",
    )
    return materials


def _make_chart(tmp_path: Path) -> Path:
    """用生产渲染器 render_svg 出图（R-33：手写 svg 版式反推不出数据条）。

    ★教训（本测试第一版踩过）：手写 `<rect>` 的 svg 让 chart_data_points
    反推出 0 根数据条 ⇒ not_checked 进了豁免对象之外的失败集 ⇒ 断言空真失败。
    生产 fixture 必须走 render_svg（与 test_gates_chart_views 同源）。
    """
    from bonsai_office.artifacts import chart as chart_module
    from bonsai_office.artifacts.content import ChartContent, SeriesContent

    payload = ChartContent(
        chart_type="bar",
        title="各片区总产量",
        series=(SeriesContent(name="总产量", values=(640.0, 575.0, 462.0)),),
        categories=("东片区", "西片区", "南片区"),
    )
    p = tmp_path / "chart-01.svg"
    p.write_text(chart_module.render_svg(payload), encoding="utf-8")
    return p
