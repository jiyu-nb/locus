"""AC-19（SPEC 007 / C 案）：合计算节免 120 字下限。

判据（主管 2026-11-05 批准；**2026-11-07 按 B + 收窄 P2 收紧**）：
标题含 {合计, 总计, 汇总, 小计, 共计} 的**合计算节**，免 `MIN_CONTENT_CHARS` 下限，
但必须同时满足「**豁免后有效字符 ≥ `MIN_TOTAL_EXEMPT_CHARS`(60)**」与
「**≥1 个可溯源金额**（AC-18.2(a) 同口径）或 **显式缺项声明**」。

本文件逐条钉住**五道守卫**（缺一条就变成「凭标题放行」的漏洞）：
  ① 每份产物**至多 1 个**合计算节可豁免；
  ② 必须真含合计**金额**（AC-18.2(a) 同口径）或显式缺项声明；
  ③ 标题只是含「合计」二字、内容为叙述的 ⇒ 按叙述节判；
  ④ 未请求不得自升为合计算节；
  ⑤ **豁免地板 60 有效字符**（v3.7 / 主管裁定 B）。

⚠️ 跑法：`PYTHONPATH=src .venv/bin/python -m pytest tests/test_gates_content_amount_total_exempt.py`
"""

from __future__ import annotations

import pytest

from bonsai_office.gates import content_amount as CA

#: 材料正文（含一个逐字可核的金额）。
MATERIAL = (
    "2024年，全县完成地区生产总值126.5亿元，同比增长6.2%。"
    "《政府工作报告》提出，要持续推进重点项目建设，全年计划完成投资38亿元。"
)

#: 请求（命中 AC-18 的 T1 触发：最后加一节合计）。
REQUEST_TOTAL = "根据这份材料写一份情况报告，最后加一节合计，把各项金额加总。"

#: 不含合计要求的请求。
REQUEST_PLAIN = "根据这份材料写一份情况报告。"

#: 可溯源金额形态：**64 有效字符**（≥60 地板、<120 上限 —— 只有 AC-19 才能放行）。
BODY_AMOUNT = (
    "2024年全县完成地区生产总值126.5亿元，同比增长6.2%。"
    "以上为本节可核对的核心金额，其余分项因材料未逐项列明，故不展开。整体运行保持稳定。"
)

#: 缺项声明形态：**70 有效字符**。
BODY_DECLARATION = (
    "材料未提供各项金额，无法加总。本节合计仅作结构性说明："
    "原始材料只给定性描述，没有分项金额，也没有可比口径，因此不列具体数字，以免编造。"
    "具体口径以材料原文为准。"
)

#: idx 87 形态（真实受益例）：缺项声明 + **86 有效字符**，必须仍然放行。
BODY_DECLARATION_LONG = (
    "六、合计与结论：材料未提供各项金额，无法加总。本节仅汇总已核对的分项结论，"
    "所有表述均来自材料原文，未新增任何数字。由于原始材料只给出定性描述，"
    "缺少可加总的金额明细，故不列具体数值，以免出现编造。"
)

#: 派生合计形态：38 + 52 可溯源，`90亿元` 由二者相加得出（AC18.2(a) 同口径）。
BODY_DERIVED = (
    "六、合计与结论：分项金额为38亿元、52亿元，合计90亿元。"
    "以上数据均可由材料逐项核对，合计值按分项相加得到。"
    "受材料范围限制，部分细项未在本节逐条列出，具体口径以材料原文为准。"
)

#: idx 175 形态：**非金额数字**（380 / 700 在材料里逐字可核），但有 64 有效字符。
#: ⚠️ 旧实现（`_facts_in` 宽口径）会凭 `num:380` / `num:700` 放行 —— v3.7 P2 收窄后必须 fail。
BODY_NON_AMOUNT_NUMBERS = (
    "技术指标汇总表：吞吐量380，延迟700，功耗45，覆盖99%。"
    "以上为本次评测的核心指标，均已按统一口径整理，详细说明见材料原文。整体表现符合预期。"
)

#: 只有 8 有效字符的合计节（地板测试的基座）。
BODY_TINY = "合计126.5亿元。"

#: 技术指标材料（数字在材料里逐字出现，但**没有任何金额单位**）。
MATERIAL_METRICS = "本季度技术评测：吞吐量380，延迟700，功耗45，覆盖率99%。"


def _docx(title: str, body: list[str]) -> list[dict]:
    return [{"kind": "content", "title": title, "paragraphs": body}]


def _run(views: list[dict], *, kind: str = "docx", materials=MATERIAL, request=REQUEST_TOTAL):
    return CA.check(
        views,
        kind=kind,
        artifact_path=None,
        materials=materials,
        request=request,
    )


def _pad_to(text: str, target: int) -> str:
    """把 `text` 补到**恰好** `target` 个有效字符（补「项目进展平稳」/「稳」）。"""
    assert CA.count_content_chars(text) <= target
    while CA.count_content_chars(text) < target:
        remaining = target - CA.count_content_chars(text)
        chunk = "项目进展平稳" if remaining >= 6 else "稳"
        text += chunk
    return text


# ---------------------------------------------------------------------------
# 正路（豁免确实能放行 —— 否则上面五条守卫是空转）
# ---------------------------------------------------------------------------


def test_total_section_with_traceable_amount_passes() -> None:
    """正路：请求了合计 + 标题含合计 + **金额**在材料里逐字可核 + ≥60 字符 ⇒ 免 120。"""
    result = _run(_docx("四、合计", [BODY_AMOUNT]))
    assert result["status"] == "pass", result["detail"]
    assert "合计算节豁免" in result["detail"]
    assert "AC-19" in result["detail"]
    assert "可溯源金额" in result["detail"]


def test_total_section_with_declaration_passes() -> None:
    """②(b)：材料没给数时写清「无法加总」是合规做法（AC-18.2(b) 同一条判据）。"""
    result = _run(_docx("四、合计", [BODY_DECLARATION]), materials="这份材料只有定性描述。")
    assert result["status"] == "pass", result["detail"]
    assert "缺项声明" in result["detail"]


def test_declaration_long_enough_still_passes_idx87_shape() -> None:
    """idx 87 回归：缺项声明形态且 **86 有效字符 ≥ 60** ⇒ 仍放行（B 不误伤真实受益例）。"""
    assert CA.count_content_chars(BODY_DECLARATION_LONG) >= 60
    result = _run(_docx("六、合计与结论", [BODY_DECLARATION_LONG]), materials="只有定性描述。")
    assert result["status"] == "pass", result["detail"]
    assert "缺项声明" in result["detail"]


def test_derived_total_amount_is_accepted() -> None:
    """AC18.2(a) 同口径：合计值**由本节可溯源金额算出**也算可溯源（合计的常态）。"""
    result = _run(_docx("六、合计与结论", [BODY_DERIVED]))
    assert result["status"] == "pass", result["detail"]
    assert "可溯源金额" in result["detail"]


def test_pptx_total_page_gets_the_same_exemption() -> None:
    """同一判据也适用于 pptx 的「合计页」（AC-18 的计量单位包含页）。"""
    views = [{"kind": "content", "title": "五、合计", "paragraphs": [BODY_AMOUNT]}]
    result = _run(views, kind="pptx")
    assert result["status"] == "pass", result["detail"]
    assert "合计算节豁免" in result["detail"]


# ---------------------------------------------------------------------------
# ⑤ 豁免地板（v3.7 / B）
# ---------------------------------------------------------------------------


def test_exemption_floor_blocks_tiny_total_section() -> None:
    """⑤ 地板：**8 有效字符**的合计节即使金额可溯源也不得整页免 120。"""
    assert CA.count_content_chars(BODY_TINY) < 60
    result = _run(_docx("四、合计", [BODY_TINY]))
    assert result["status"] == "fail", result["detail"]
    assert "合计算节豁免" not in result["detail"]


@pytest.mark.parametrize(
    ("target", "expected"),
    [(59, "fail"), (60, "pass")],
)
def test_exemption_floor_boundary_is_exactly_60(target: int, expected: str) -> None:
    """⑤ 边界：59 字符不得豁免、60 字符可以豁免（阈值就是 `MIN_TOTAL_EXEMPT_CHARS`）。"""
    body = _pad_to(BODY_TINY, target)
    assert CA.count_content_chars(body) == target
    result = _run(_docx("四、合计", [body]))
    assert result["status"] == expected, (
        f"target={target} chars={CA.count_content_chars(body)} detail={result['detail']}"
    )


def test_floor_applies_to_declaration_too() -> None:
    """⑤ 地板对**两条子判据一视同仁**：短缺项声明（15 字）不再豁免。"""
    body = "材料未提供各项金额，无法加总。"
    assert CA.count_content_chars(body) < 60
    result = _run(_docx("四、合计", [body]), materials="只有定性描述。")
    assert result["status"] == "fail", result["detail"]


# ---------------------------------------------------------------------------
# ② 收窄 P2：事实 = 金额口径（AC-18.2(a)），不是 AC-17.1 的宽口径
# ---------------------------------------------------------------------------


def test_non_amount_numbers_do_not_earn_exemption() -> None:
    """② 收窄 P2（idx 175 形态）：`380` / `700` 在材料里逐字可核也**不算金额** ⇒ fail。"""
    assert CA.count_content_chars(BODY_NON_AMOUNT_NUMBERS) >= 60  # 不靠地板挡
    result = _run(
        _docx("技术指标汇总表", [BODY_NON_AMOUNT_NUMBERS]),
        materials=MATERIAL_METRICS,
    )
    assert result["status"] == "fail", result["detail"]
    assert "合计算节豁免" not in result["detail"]


def test_untraceable_amount_does_not_earn_exemption() -> None:
    """②(a)：金额必须**在材料里逐字出现**（或由可溯源金额算出）；编造的不算。"""
    body = _pad_to("合计999.9亿元。", 70)
    result = _run(_docx("四、合计", [body]))
    assert result["status"] == "fail", result["detail"]


def test_quoted_name_alone_does_not_earn_exemption() -> None:
    """② 收窄 P2：引号专名 / 12 字连续片段都不再算「合计金额」。"""
    body = _pad_to("详见《政府工作报告》有关表述。", 70)
    result = _run(_docx("四、合计", [body]))
    assert result["status"] == "fail", result["detail"]


# ---------------------------------------------------------------------------
# ①③④ 其余守卫
# ---------------------------------------------------------------------------


def test_short_total_section_without_request_still_fails() -> None:
    """守卫④：**未请求**合计节时不得自升 —— 照旧 fail（此处字数已 ≥60，只差请求）。"""
    assert CA.count_content_chars(BODY_AMOUNT) >= 60
    result = _run(_docx("四、合计", [BODY_AMOUNT]), request=REQUEST_PLAIN)
    assert result["status"] == "fail", result["detail"]
    assert "合计算节豁免" not in result["detail"]


def test_total_title_with_narrative_body_still_fails() -> None:
    """守卫③：标题写着「合计」，内容却是叙述、无金额、无声明 ⇒ 按叙述节判。"""
    body = _pad_to("本报告围绕相关工作进行了系统梳理与总结。", 70)
    result = _run(_docx("四、合计", [body]))
    assert result["status"] == "fail", result["detail"]


def test_at_most_one_total_section_is_exempted() -> None:
    """守卫①：两份都自称合计 ⇒ 只有第一节豁免，第二节照旧 fail。"""
    views = [
        {"kind": "content", "title": "四、合计", "paragraphs": [BODY_AMOUNT]},
        {"kind": "content", "title": "五、总计", "paragraphs": [BODY_AMOUNT]},
    ]
    result = _run(views)
    assert result["status"] == "fail", result["detail"]
    joined = " ".join(result.get("hits") or [])
    assert "第2节" in joined, joined
    assert "第1节" not in joined, joined


def test_no_materials_means_no_exemption() -> None:
    """没有材料 ⇒ 核不了「可溯源金额」⇒ 不放宽（fail-closed）。"""
    result = _run(_docx("四、合计", [BODY_AMOUNT]), materials=None)
    assert result["status"] == "fail", result["detail"]


def test_exemption_is_off_by_default() -> None:
    """`request` 缺省（None）⇒ 豁免不生效：旧调用方行为一字不变。"""
    result = CA.check(
        _docx("四、合计", [BODY_AMOUNT]),
        kind="docx",
        artifact_path=None,
        materials=MATERIAL,
    )
    assert result["status"] == "fail", result["detail"]


# ---------------------------------------------------------------------------
# 可观测性（v3.7）：豁免证据在 **fail** 分支也要落
# ---------------------------------------------------------------------------


def test_fail_branch_reports_exemption_evidence_docx() -> None:
    """docx fail 分支：另一节不足时，detail 仍要写明「哪一节豁免、凭什么」。"""
    views = [
        {"kind": "content", "title": "四、合计", "paragraphs": [BODY_AMOUNT]},
        {"kind": "content", "title": "五、其他", "paragraphs": ["太短了。"]},
    ]
    result = _run(views)
    assert result["status"] == "fail", result["detail"]
    assert "合计算节豁免" in result["detail"], result["detail"]
    assert "第1节" in result["detail"], result["detail"]


def test_fail_branch_reports_exemption_evidence_pptx() -> None:
    """pptx fail 分支：同上（单位是「页」）。"""
    views = [
        {"kind": "content", "title": "五、合计", "paragraphs": [BODY_AMOUNT]},
        {"kind": "content", "title": "六、其他", "paragraphs": ["太短了。"]},
    ]
    result = _run(views, kind="pptx")
    assert result["status"] == "fail", result["detail"]
    assert "合计算节豁免" in result["detail"], result["detail"]
    assert "第1页" in result["detail"], result["detail"]
