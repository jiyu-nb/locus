# -*- coding: utf-8 -*-
"""KI-4 收口（2026-10-31）：补写三分列对账 + 脚手架/维度标签剔除 + 可溯源守卫。

三条都是**实测**逼出来的（不是设计洁癖）：

1. **计数不自洽**：三臂 135 行「定向补写 短节 N → fixed F / still_short S」里
   有 31 行 N ≠ F+S（其中 28 行是纯算术不自洽）。根因是 `fixed`/`still_short`
   按**轮**累加：同一节第 1 轮修好、第 2 轮又短回去，早已被记进 `fixed` 且不回改；
   两遍诊断还会把同一节数两次。⇒ 改成**按节的最终状态对账**，并交叉验证
   「日志声明的」与「门禁回读看到的」是否一致（余量必须为 0）。
2. **脚手架/维度标签当正文**：046 §1 混进 `二、活动原因与意义`、
   `三、活动做法与影响`（无句号 ⇒ 旧判据漏掉）；§4 的 256 字全是
   `一、背景：` `二、原因：` `三、做法：` 模板段（提示词维度回声）。
3. **低覆盖填充**：046 §2 由 107 → 299 字、cov8 由 0.587 → 0.304；
   §5 由 118 → 374、0.821 → 0.284 —— 字数上去了、可溯源内容没上去。
"""
from __future__ import annotations

import importlib.util
import pathlib

import pytest

from bonsai_office import topup
from bonsai_office.orchestration import dispatch as dispatch_module

# 复用 KI-1 的接线夹具（同一套 docx item / materials / gate 桩）
_HERE = pathlib.Path(__file__).with_name("test_docx_gate_topup_ki1.py")
_spec = importlib.util.spec_from_file_location("_ki1_fixtures", _HERE)
ki1 = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(ki1)


# ---------------------------------------------------------------------------
# 1. 脚手架行：**没有句号**的枚举式小标题同样是脚手架
# ---------------------------------------------------------------------------

def test_scaffold_line_without_trailing_period_is_dropped():
    """`二、活动原因与意义`（无句号）过去能混进正文（046 §1 实测 16 字）。"""
    kept, dropped = topup._drop_redundant_lines(
        ["二、活动原因与意义", "三、活动做法与影响", "这是一段真正的正文，讲的是发布会的具体安排。"],
        existing=[],
        title="一、权威发布",
    )
    assert dropped == 2, kept
    assert kept == ["这是一段真正的正文，讲的是发布会的具体安排。"]


def test_scaffold_line_keeps_normal_sentence():
    """正常句子不能被脚手架判据误杀（`一、…` 开头但不止 12 字）。"""
    text = "一、从指数构成看，连接指数覆盖上中下游三个维度，共五十八个度量方法，口径统一。"
    kept, dropped = topup._drop_redundant_lines([text], existing=[], title="口径")
    assert dropped == 0 and kept == [text]


# ---------------------------------------------------------------------------
# 2. 维度标签段：提示词维度的回声（046 §4 的 256 字）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "line",
    [
        "一、背景：全球供应链的互联互通已成为各国经济发展的核心议题。",
        "二、原因：传统评估方法难以反映复杂网络特征。",
        "三、做法：构建三级指标体系并逐层运算。",
        "四、影响：提升了研究的精准性。",
    ],
)
def test_dimension_label_paragraph_is_dropped(line):
    kept, dropped = topup._drop_redundant_lines([line], existing=[], title="指数设计")
    assert dropped == 1 and kept == []


# ---------------------------------------------------------------------------
# 3. 可溯源守卫：字数够了但内容不是材料里的，不许算「补写成功」
# ---------------------------------------------------------------------------

_MATERIAL = (
    "中国贸促会在第二届链博会上发布二零二四版全球供应链促进报告，"
    "同时发布全球供应链连接指数与全球供应链促进指数两项成果。"
    "连接指数从上游中游下游三个层面衡量连接的广度与密度，"
    "促进指数从基础设施政策法规技术创新金融支持四个维度衡量促进水平。"
    "两项指数都采用统一口径逐级加权汇总，形成可以横向比较的量化结论。"
    "报告还指出数字化与绿色转型是当前供应链调整的两条主线，"
    "并建议各国在数据共享与标准互认方面加强协同，降低跨境交易成本。"
    "报告同时梳理了先进制造链绿色农业链数字科技链等六条链条的展示内容，"
    "强调链博会为各国企业提供了对接平台，推动了上下游企业的深度合作。"
    "在指数编制方法上，报告说明了权重确定、数据清洗与结果校验的具体步骤，"
    "并给出了各分项指标的口径解释与更新频率，便于各方复现与横向比较。"
    "报告最后提出三项建议，包括完善统计基础设施、扩大样本覆盖范围，"
    "以及建立常态化的国际比对机制，为全球供应链的稳定运行提供支撑。"
    "报告指出，上述工作将按年度滚动更新，并在下一届链博会上公布进展。"
)

_GENERIC = (
    "本次发布标志着全球治理进入新的阶段，各方应加强协同配合。\n"
    "相关工作需要持续深化，形成长效机制，不断提升整体水平。\n"
    "未来还应加强国际交流，共同推动高质量可持续发展。"
)


def _item() -> dict:
    return {
        "kind": "docx",
        "blocks": [
            {"type": "heading", "text": "发布背景", "level": 1},
            {"type": "paragraph", "text": "两项指数在会上发布。", "source_refs": []},
        ],
    }


def test_grounding_guard_is_probe_by_default(monkeypatch):
    """默认**探针**：cov8 只记录不拦（SPEC 007 AC-17.4：阈值是待校准代理判据，不得进判据）。

    默认路径必须与「没有这条守卫」逐字节等效 —— 只多两个字段（`cov8` / `probe_ungrounded`）。
    """
    monkeypatch.setattr(topup, "ENFORCE_GROUNDING", False)
    item, stats = topup.apply_docx_topup(
        _item(), generate_fn=lambda prompt, n=0: _GENERIC, material=_MATERIAL
    )
    assert stats["rejected_ungrounded"] == 0, stats
    assert stats["probe_ungrounded"] >= 1, stats
    assert any("cov8" in r for r in stats["pages"]), stats["pages"]


def test_grounding_guard_can_be_enforced(monkeypatch):
    """`BONSAI_TOPUP_GROUNDING=1` 才拦：通用填充（cov8≈0）被拒，产物不动。"""
    monkeypatch.setattr(topup, "ENFORCE_GROUNDING", True)
    item, stats = topup.apply_docx_topup(
        _item(), generate_fn=lambda prompt, n=0: _GENERIC, material=_MATERIAL
    )
    assert stats["rejected_ungrounded"] >= 1, stats
    assert stats["fixed"] == 0 and stats["still_short"] == 1, stats
    assert item["blocks"] == _item()["blocks"], "被拒的补写不得改动产物"


def test_grounding_guard_accepts_material_text(monkeypatch):
    """材料原文里的句子（cov8 高）在**强制模式**下也照旧放行 —— 只拦「无源填充」。"""
    monkeypatch.setattr(topup, "ENFORCE_GROUNDING", True)
    lines = [
        "连接指数从上游中游下游三个层面衡量连接的广度与密度，口径统一，便于各方横向比较与复现。",
        "促进指数从基础设施政策法规技术创新金融支持四个维度衡量促进水平，权重逐级加权汇总。",
        "报告还指出数字化与绿色转型是当前供应链调整的两条主线，建议各国加强协同。",
    ]
    item, stats = topup.apply_docx_topup(
        _item(), generate_fn=lambda prompt, n=0: "\n".join(lines), material=_MATERIAL
    )
    assert stats["rejected_ungrounded"] == 0, stats
    assert stats["fixed"] == 1, stats
    assert any(r.get("cov8", 0) > 0.5 for r in stats["pages"]), stats["pages"]


def test_grounding_guard_is_off_for_short_material(monkeypatch):
    """材料过短时不启用守卫（短材料上 8-gram 重合天然接近 0，启用会误杀）。"""
    monkeypatch.setattr(topup, "ENFORCE_GROUNDING", True)
    item, stats = topup.apply_docx_topup(
        _item(), generate_fn=lambda prompt, n=0: _GENERIC, material="材料只有一句话。"
    )
    assert stats["rejected_ungrounded"] == 0, stats
    assert "cov8" not in (stats["pages"] or [{}])[0], stats["pages"]


# ---------------------------------------------------------------------------
# 4. 三分列对账：恒等 `短节 = fixed + reverted + still_short + 余量`
# ---------------------------------------------------------------------------

def test_identity_all_columns_add_up():
    counts = dispatch_module._topup_identity(
        unit="节",
        short1=[1, 2, 3],
        records=[
            {"heading_index": 1, "ok": True, "chars_before": 60, "chars_after": 130},
            {"heading_index": 2, "ok": False, "chars_before": 40, "chars_after": 40},
        ],
        final_short=[2, 3],
        key="heading_index",
        reverted=False,
    )
    assert (counts["short"], counts["fixed"], counts["reverted"], counts["still_short"]) == (3, 1, 0, 2)
    assert counts["residual"] == 0 and counts["identity_ok"] is True


def test_identity_counts_fixed_then_lost_as_reverted():
    """第 1 轮修好、第 2 轮又短回去 ⇒ 记 `reverted`，不得继续算 `fixed`。

    这正是 31/135 行不自洽的主因：旧代码按轮累加，`fixed` 永不回改。
    """
    counts = dispatch_module._topup_identity(
        unit="节",
        short1=[7],
        records=[
            {"heading_index": 7, "ok": True, "chars_before": 50, "chars_after": 130},
            {"heading_index": 7, "ok": False, "chars_before": 50, "chars_after": 50},
        ],
        final_short=[7],
        key="heading_index",
        reverted=False,
    )
    assert counts["fixed"] == 0 and counts["reverted"] == 1, counts
    assert counts["residual"] == 0 and counts["identity_ok"] is True


def test_identity_whole_artifact_rollback_moves_fixed_to_reverted():
    counts = dispatch_module._topup_identity(
        unit="节",
        short1=[1, 2],
        records=[{"heading_index": 1, "ok": True}],
        final_short=[1, 2],
        key="heading_index",
        reverted=True,
    )
    assert (counts["fixed"], counts["reverted"], counts["still_short"]) == (0, 1, 1)
    assert counts["identity_ok"] is True


def test_identity_residual_is_non_zero_when_log_and_gate_disagree():
    """日志说 still_short、门禁回读却已经不短 ⇒ 余量 1、恒等失败（不许静默）。"""
    counts = dispatch_module._topup_identity(
        unit="节",
        short1=[4],
        records=[{"heading_index": 4, "ok": False}],
        final_short=[],
        key="heading_index",
        reverted=False,
    )
    assert counts["residual"] == 1 and counts["identity_ok"] is False
    assert counts["residual_detail"][0]["index"] == 4


# ---------------------------------------------------------------------------
# 5. 接线：真实 docx 补写路径必须产出 `counts`，且恒等成立
# ---------------------------------------------------------------------------

def test_docx_topup_reports_reconciled_counts(tmp_path):
    item_obj = ki1.ChecklistItem(id="docx-01", artifact_type="docx")
    item = ki1._short_docx_item()
    path = ki1._write(tmp_path, item)
    materials = ki1._materials(tmp_path)

    def generate(prompt: str, max_tokens: int) -> str:
        return ki1.STUB_LINES

    def generator_fn(docx=None, **kwargs):
        target = kwargs.get("docx_path") or path
        ki1.write_docx(
            ki1.doc_from_item(docx) if isinstance(docx, dict) else docx, target
        )
        return target

    def run_gate(artifact: object, content_obj: object) -> list[dict]:
        views = ki1.read_doc_views(artifact)
        short = [v for v in views
                 if v.kind == "content"
                 and sum(ki1.count_content_chars(p) for p in v.paragraphs) < 120]
        return [ki1._content_amount(not short), ki1._instruction_echo("pass")]

    _, _, _, _, info = dispatch_module._docx_topup_after_gate(
        item=item_obj, model_output=item, content=item, checks=[ki1._content_amount(False)],
        artifact_path=path, output_dir=tmp_path,
        generator_fn=generator_fn, generator_kwargs={"docx_path": path},
        spec=ki1._spec(), run_gate=run_gate, materials_dir=materials,
        topup_generate=generate,
    )

    counts = info.get("counts")
    assert counts, info
    assert counts["identity_ok"] is True, counts
    assert counts["residual"] == 0, counts
    assert counts["short"] == counts["fixed"] + counts["reverted"] + counts["still_short"], counts
