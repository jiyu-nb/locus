"""task-39 / 裁定 C-3.2：docx 的 `content_amount` 判据。

判据（开发者 2026-10-12 裁定）：一个 content 节**要么**表外正文 ≥1 段且 ≥120 字，
**要么**含 ≥1 行真表格。

⚠️ 本文件的核心不是"能不能 pass"，而是**双向负对照**：
"无脑 pass" 与 "无脑 fail" 都是缺陷，两个方向各有一条测试。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from bonsai_office.gates import content_amount as CA

#: 与 Lead 的基准产物**同一份**（R-88：跨人比对必须给 sha256 或来源）。
BASELINE_DOCX = Path("reports/evidence/baseline/baseline-docx-01.docx")

pytestmark = pytest.mark.skipif(
    not BASELINE_DOCX.exists(), reason="缺基准产物（R-88 要求比对同一份对象）"
)


def _docx_views() -> list[dict]:
    """复刻真实 docx 的三节形态（实测基准：6 字 cover / 147 字 content / 0 字+3 行表 content）。"""
    return [
        {"kind": "cover", "title": "产量汇总报告", "paragraphs": ["副标题"]},
        {"kind": "content", "title": "一、概述", "paragraphs": ["产" * 147]},
        {
            "kind": "content",
            "title": "二、明细",
            "paragraphs": [
                "片区 | 产 | 产",
                "东片区 | 412 | 1280",
                "西片区 | 398 | 1150",
            ],
        },
    ]


# ---------------------------------------------------------------------------
# 正向：裁定 C-3.2 的 (a) 与 (b) 两条路都必须走得通
# ---------------------------------------------------------------------------


def test_docx_section_with_enough_body_passes_by_rule_a() -> None:
    """(a) 表外正文 ≥120 字 → 该节达标。"""
    views = [{"kind": "content", "title": "一、概述", "paragraphs": ["产" * 147]}]
    result = CA.check(views, kind="docx", artifact_path=BASELINE_DOCX)
    assert result["status"] == "pass", result["detail"]
    assert "按表外正文达标" in result["detail"]


def test_docx_table_only_section_passes_by_rule_b() -> None:
    """★(b) 整节只有一张真表格（表外正文 0 字 0 段）→ **必须 pass**。

    这是裁定 C-3.2 存在的理由：**"这一节的主体是表格"是完全正常的 docx**，
    而"每节必须有 ≥1 段正文"的判据会把这份产物误杀（R-55）。
    """
    views = [
        {
            "kind": "content",
            "title": "二、明细",
            "paragraphs": ["片区 | 产 | 产", "东片区 | 412 | 1280"],
        }
    ]
    result = CA.check(views, kind="docx", artifact_path=BASELINE_DOCX)
    assert result["status"] == "pass", (
        "整节就是一张表是**正常产物**，不得判 fail（裁定 C-3.2 的 (b)）\n" + result["detail"]
    )
    assert "按「含真表格」达标" in result["detail"]


# ---------------------------------------------------------------------------
# ★★双向负对照：证明不是"无脑 pass"
# ---------------------------------------------------------------------------


def test_docx_thin_section_without_table_fails() -> None:
    """★负对照（方向一）：表外正文 <120 字 **且** 无真表格 → 必须 `fail`。

    没有这条，"pass" 就无法与"无脑 pass"区分（R-13：全绿不是证据）。
    """
    views = [{"kind": "content", "title": "一、概述", "paragraphs": ["太短了"]}]
    result = CA.check(views, kind="docx", artifact_path=BASELINE_DOCX)
    assert result["status"] == "fail", result["detail"]
    assert "内容不足" in result["detail"]


def test_docx_table_rows_do_not_count_toward_body_chars() -> None:
    """★裁定 (i)：表格行**不进**正文计数。

    ⚠️ 若把压平的表格行当正文字数，一张**空表**（`合计 | |`）也能凑够字数 ⇒ 假绿。
    本测试用"大量短单元格"构造：行数很多，但**正文仍是 0 字**。
    """
    # ★★实测发现的假绿路径：**稀疏表格行**（多数单元格为空）。
    #   `["合计", "", ""]` 被压平为 `"合计 |  | "` ⇒ `_pipe_columns` 只数到 1 个非空列。
    #   若判据只认"≥3 个非空列"，这 60 行会被当成正文 ⇒ 60 段 × 2 字 = **120 字** ⇒
    #   该节被判「**按表外正文达标**」—— 一整节就是一张空表却以"有正文"通过。
    rows = ["合计 |  | "] * 60
    views = [{"kind": "content", "title": "空表", "paragraphs": rows}]
    result = CA.check(views, kind="docx", artifact_path=BASELINE_DOCX)
    assert "按表外正文达标" not in result["detail"], (
        "★稀疏表格行被算进了正文字数（60 段 × 2 字 = 120 字 ≥ 阈值）——"
        "这是裁定 (i) 明令禁止的假绿路径\n" + result["detail"]
    )
    # 它仍应能走 (b)（基准产物确实含真 <w:tbl>），但**理由是"含真表格"**，不是"有正文"
    assert result["status"] == "pass", result["detail"]
    assert "按「含真表格」达标" in result["detail"], result["detail"]


def test_docx_detail_reports_body_chars_and_table_rows_separately() -> None:
    """★R-54：detail 必须**分报**「正文 N 字 + 表格 M 行」，并写明计数口径。"""
    views = [
        {"kind": "content", "title": "一", "paragraphs": ["产" * 147]},
        {"kind": "content", "title": "二", "paragraphs": ["片区 | 产 | 产", "东 | 1 | 2"]},
    ]
    detail = CA.check(views, kind="docx", artifact_path=BASELINE_DOCX)["detail"]
    assert "表格行不进正文字数" in detail, detail
    assert "行表格形态行" in detail, detail


def test_docx_unreadable_table_evidence_is_not_checked_not_fail() -> None:
    """★R-41：读不出真表格物证 ⇒ `not_checked`（判不了），**不是 `fail`**。

    ⚠️ 若把"读不出"当成"没有表格"，就会把"无法判定"静默降级成"内容不足"——
    **凭空造结论**。这条与 `test_docx_thin_section_without_table_fails` 成对，
    两者都必须是红/黄分明的。
    """
    views = [
        {
            "kind": "content",
            "title": "二",
            "paragraphs": ["片区 | 产 | 产", "东 | 1 | 2"],
        }
    ]
    result = CA.check(views, kind="docx", artifact_path=None)
    assert result["status"] == "not_checked", result["detail"]
    assert "判不了" in result["detail"] or "无法读取" in result["detail"]


# ---------------------------------------------------------------------------
# 回归：pptx 口径**不得**被 docx 的改动污染
# ---------------------------------------------------------------------------


def test_pptx_criterion_is_unchanged() -> None:
    """pptx 仍走原口径（≥1 段且 ≥120 字，**没有**"含真表格"这条退路）。"""
    views = [{"kind": "content", "title": "一", "paragraphs": ["片区 | 产 | 产", "东 | 1 | 2"]}]
    result = CA.check(views, kind="pptx")
    assert result["status"] == "fail", (
        "pptx 的判据被 docx 的 (b) 退路污染了 —— 那会放宽 pptx 的标准\n" + result["detail"]
    )


def test_docx_unit_wording_says_section_not_page() -> None:
    """★task-39：docx 的 detail 必须说「节」，不得说「页」（同名不同义，R-54）。"""
    views = [{"kind": "content", "title": "一", "paragraphs": ["太短"]}]
    detail = CA.check(views, kind="docx", artifact_path=BASELINE_DOCX)["detail"]
    assert "节" in detail
    assert "页" not in detail, detail
