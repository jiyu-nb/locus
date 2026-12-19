"""KI-2：节内重复检测（AC-1）与最小材料阈值（AC-2）。

对应规格：`specs/ki-2-duplicate-and-threshold.md`（Approved 2026-10-30）。

缺陷背景（`chief-decision-ki2-20261030.md`）：
材料正文只有「本周完成 3 项修复。」（28 B）时，产物靠同一节内
一条 73 字段落逐字重复 3 次凑字数，而 `repeated_slide` 只比节间
（最高 0.203）、`content_amount` 只数字数，于是全部 pass、`deliverable=true`。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bonsai_office import cli
from bonsai_office import config as CFG
from bonsai_office.gates import repetition as RP

#: KI-2 实测缺陷里那条 73 字段落（逐字重复 3 次）。
DEFECT_PARAGRAPH = (
    "本周工作总结旨在回顾近期系统维护情况。背景在于保障业务连续性。"
    "原因是为了应对突发故障。做法是通过严格测试确保修复效果。影响范围覆盖全部核心服务。"
)
assert len(DEFECT_PARAGRAPH) >= 20


def _views(*sections: tuple[str, list[str]]) -> list[dict[str, object]]:
    return [
        {"kind": "content", "title": title, "paragraphs": paragraphs}
        for title, paragraphs in sections
    ]


# ---------------------------------------------------------------------------
# AC-1 节内重复
# ---------------------------------------------------------------------------


def test_ac1_intra_section_exact_duplicate_fails_and_is_annotated() -> None:
    """AC-1 正例：同节 3 段 ≥20 字完全一致 ⇒ fail 且 detail/hits 显式标注。"""
    views = _views(
        ("工作总结", [DEFECT_PARAGRAPH, DEFECT_PARAGRAPH, DEFECT_PARAGRAPH]),
        ("下周计划", ["下周将推进三项优化工作，覆盖性能、稳定性与可用性。"]),
    )
    result = RP.check(views, unit="节")

    assert result["status"] == "fail", result
    assert "节内重复" in result["detail"], result["detail"]
    assert any("完全重复" in h for h in result.get("hits", [])), result
    assert result.get("hits"), result
    hit = "\n".join(result["hits"])
    assert "第1节内" in hit and "3 段" in hit and "完全重复" in hit, hit
    assert "本周工作总结" in hit, hit


def test_ac1_intra_section_duplicate_detection_does_not_modify_text() -> None:
    """AC-1 硬约束：只标注、不改写 —— 输入原文对象逐字保留。"""
    views = _views(("工作总结", [DEFECT_PARAGRAPH, DEFECT_PARAGRAPH]))
    before = json.dumps(views, ensure_ascii=False)
    RP.check(views, unit="节")
    after = json.dumps(views, ensure_ascii=False)
    assert after == before


def test_ac1_intra_section_similar_duplicate_fails() -> None:
    """AC-1 高相似：两段 40+ 字、仅差个别字（Jaccard ≥0.85）⇒ fail。"""
    base = (
        "本季度华东区域销售额为一千二百万元，同比增长百分之十五，"
        "主要来自直营门店与线上渠道的共同拉动，其中直营门店贡献约七成。"
    )
    paraphrase = base[:-2] + "八成。"
    views = _views(("销售分析", [base, paraphrase]),
                   ("其他", ["下周将推进三项优化工作，覆盖性能、稳定性与可用性。"]))
    result = RP.check(views, unit="节")
    assert result["status"] == "fail", result
    assert "高相似" in result["detail"], result["detail"]
    assert any("高相似" in hit for hit in result.get("hits", [])), result


def test_ac1_negative_distinct_sections_and_short_repeats_pass() -> None:
    """AC-1 负例：节内无长重复（短句重复 <20 字不误报）⇒ pass。"""
    views = _views(
        ("甲", ["甲甲甲甲甲甲甲甲甲甲甲甲甲甲甲甲甲甲甲甲甲甲甲甲甲",
                "谢谢观看", "谢谢观看", "谢谢观看"]),
        ("乙", ["乙乙乙乙乙乙乙乙乙乙乙乙乙乙乙乙乙乙乙乙乙乙乙乙乙"]),
    )
    result = RP.check(views, unit="节")
    assert result["status"] == "pass", result


def test_ac1_short_identical_fields_below_threshold_are_not_flagged() -> None:
    """阈值边界：19 字（<20）完全一致不判；20 字（=20）判。"""
    nineteen = "一" * 19
    assert RP.intra_section_duplicates(
        [type("S", (), {"index": 0, "non_empty_fields": (nineteen, nineteen)})()], unit="节"
    ) == []
    twenty = "一" * 20
    hits = RP.intra_section_duplicates(
        [type("S", (), {"index": 0, "non_empty_fields": (twenty, twenty)})()], unit="节"
    )
    assert hits and "完全重复" in hits[0], hits


def test_ac1_d6_intra_section_scope_only_prose_artifacts() -> None:
    """D-6：节内重复**只判散文产物**（docx/pptx）；xlsx 的结构性重复不误杀。

    真实缺陷（2026-10-30 实测）：11 sheet 的量化 xlsx 里，`逐笔交易` 表的
    `three_parallel_platform` 标识在行内重复 1,337 次、`动态退出` 表的
    20 个策略标识各 3 次 —— 表格的计量单位是行/列（C-3.2），行内标识/参数串
    是**结构性重复**，不是凑字数的复读段。
    """
    identifier = "three_parallel_platform"  # 真实 xlsx 里被误杀的标识串
    assert len(identifier) >= CFG.SECTION_DUP_MIN_CHARS
    sheet = [{"kind": "content", "title": "逐笔交易", "paragraphs": [identifier] * 100}]

    # xlsx：不参与节内判据（仍跑节间 Jaccard；单 sheet 无节对 ⇒ pass）。
    result = RP.check(sheet, unit="页", kind="xlsx")
    assert result["status"] == "pass", result
    assert "节内重复" not in result["detail"], result["detail"]

    # chart（.svg）同样不在本判据内。
    assert RP.check(sheet, unit="页", kind="chart")["status"] == "pass"

    # 同结构换散文产物必须 fail —— 证明 kind 分支没有把判据整体关掉。
    prose = [{"kind": "content", "title": "工作总结", "paragraphs": [DEFECT_PARAGRAPH] * 3}]
    for prose_kind in ("docx", "pptx"):
        prose_result = RP.check(prose, unit="节", kind=prose_kind)
        assert prose_result["status"] == "fail", (prose_kind, prose_result)
        assert "节内重复" in prose_result["detail"], prose_result["detail"]

    # kind=None（直接单测调用）保留旧行为：散文重复仍判 fail。
    assert RP.check(prose, unit="节")["status"] == "fail"


# ---------------------------------------------------------------------------
# AC-2 最小材料阈值
# ---------------------------------------------------------------------------


def test_ac2_near_empty_materials_fail_closed_exit_2_without_artifacts(tmp_path: Path) -> None:
    """AC-2 正例：28 B 材料 ⇒ EXIT=2、原因明确、output 无任何产物。"""
    workdir = tmp_path / "run"
    materials = workdir / "materials"
    materials.mkdir(parents=True)
    (workdir / "request.txt").write_text("把材料里的内容做成一份 Word 文档。", encoding="utf-8")
    (materials / "weekly.md").write_text("本周完成 3 项修复。\n", encoding="utf-8")

    code = cli.run(workdir)

    assert code == 2, code
    report_path = workdir / "output" / "quality-report.json"
    assert report_path.is_file(), "每次运行都必须落盘报告（FR-017）"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    reasons = "；".join(str(item.get("reason", "")) for item in report.get("rejections", []))
    assert "可用正文不足" in reasons, reasons
    assert str(CFG.MIN_MATERIAL_CONTENT_CHARS) in reasons, reasons
    products = [
        path
        for path in (workdir / "output").glob("*")
        if path.suffix.lower() in {".docx", ".pptx", ".xlsx", ".svg"}
    ]
    assert products == [], f"不得输出空壳产物：{products}"


def test_ac2_shortfall_helper_boundaries(tmp_path: Path) -> None:
    """AC-2 负例 + 边界：≥阈值不拒交；空材料不被本阈值接管。"""
    materials = tmp_path / "materials"
    materials.mkdir()

    # 空目录：没有材料是合法输入，不由此阈值拒交（走既有 fail-empty 路径）。
    assert cli.materials_shortfall(materials) is None

    # 28 B：约 8 个有效字符 ⇒ 拒交。
    (materials / "weekly.md").write_text("本周完成 3 项修复。\n", encoding="utf-8")
    shortfall = cli.materials_shortfall(materials)
    assert shortfall is not None
    usable, threshold, numbers = shortfall
    assert usable < threshold == CFG.MIN_MATERIAL_CONTENT_CHARS
    # P1-A（D-8）：该材料只有 1 个数字（< MIN_MATERIAL_NUMERIC_TOKENS）⇒ 仍拒交。
    assert numbers == 1

    # ≥120 有效字符：不拒交。
    (materials / "weekly.md").write_text("本周完成三项修复。" * 20, encoding="utf-8")
    assert cli.materials_shortfall(materials) is None


def test_ac2_threshold_is_configurable_via_environment(monkeypatch: pytest.MonkeyPatch,
                                                       tmp_path: Path) -> None:
    """阈值可通过环境变量覆盖（规格「阈值可配置」）。"""
    materials = tmp_path / "materials"
    materials.mkdir()
    (materials / "weekly.md").write_text("本周完成三项修复。" * 8, encoding="utf-8")
    # 64 有效字符：默认 120 下拒交；调到 50 则不拒交。
    monkeypatch.setattr(cli, "MIN_MATERIAL_CONTENT_CHARS", 50)
    assert cli.materials_shortfall(materials) is None
    monkeypatch.setattr(cli, "MIN_MATERIAL_CONTENT_CHARS", 200)
    assert cli.materials_shortfall(materials) is not None


# ---------------------------------------------------------------------------
# 规格默认值（阈值写进规格，代码必须一致）
# ---------------------------------------------------------------------------


def test_ki2_defaults_match_spec() -> None:
    assert CFG.SECTION_DUP_MIN_CHARS == 20
    assert CFG.SECTION_DUP_SIMILARITY == pytest.approx(0.85)
    assert CFG.SECTION_DUP_MIN_SIMILAR_CHARS == 40
    assert CFG.MIN_MATERIAL_CONTENT_CHARS == 120
    assert CFG.MIN_MATERIAL_NUMERIC_TOKENS == 3  # P1-A（D-8）


def test_ki2_does_not_change_existing_thresholds() -> None:
    """既有产品契约阈值一字不动（防「放宽 content_amount 换通过」）。"""
    assert CFG.MIN_CONTENT_CHARS == 120
    assert CFG.REPETITION_THRESHOLD == 0.80
    assert CFG.MIN_PARAGRAPHS == 1
    assert CFG.MIN_CHART_DATA_POINTS == 3
