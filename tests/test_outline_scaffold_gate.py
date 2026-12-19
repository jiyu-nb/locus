"""检查项 `outline_scaffold` 的产物级单测（SPEC 009 AC-06/07/08 + §B.2 跨 run 形态）。

这些用例**不跑模型**：产物由 python-pptx / python-docx 现场构造，
形状照抄 §B.2（同一段落被拆成两个 run —— 逐 run 匹配会漏，段落拼接才看得见）。
"""
from __future__ import annotations

import hashlib

from docx import Document
from pptx import Presentation
from pptx.util import Inches

from bonsai_office.gates import outline_scaffold
from bonsai_office.gates.instruction_echo import extract_text_fields
from bonsai_office.textquality import scaffold as scaffold_module
from bonsai_office.textquality.scaffold import normalize_item_text


def _sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _split_run_deck(tmp_path):
    """§B.2：idx 80 形态 —— 同一 `<a:p>` 里 `第` + `二段：…` 两个 run。"""
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(0.5), Inches(0.5), Inches(8), Inches(2))
    para = box.text_frame.paragraphs[0]
    para.add_run().text = "第一段：推动红色资源数字化展示，提升线上传播覆盖面。"
    para2 = box.text_frame.add_paragraph()
    para2.add_run().text = "第"
    para2.add_run().text = "二段：严格执行林长制，落实常态化巡查责任。"
    path = tmp_path / "pptx-01.pptx"
    prs.save(path)
    return path


def _split_run_docx(tmp_path):
    doc = Document()
    para = doc.add_paragraph()
    para.add_run("第")
    para.add_run("三条：适用范围与执行口径如下。")
    path = tmp_path / "docx-01.docx"
    doc.save(path)
    return path


def test_gate_sees_split_runs_only_after_paragraph_concat(tmp_path):
    """AC-06：跨 run 的 4 处真实泄漏，段落拼接口径能看见。"""
    path = _split_run_deck(tmp_path)
    fields = extract_text_fields(path, "pptx")
    assert fields is not None
    assert any("第二段：" in f for f in fields), fields

    result = outline_scaffold.check(path, kind="pptx")
    assert result["name"] == "outline_scaffold"
    assert result["status"] == "fail"
    assert len(result["hits"]) == 2  # 「第一段：」+ 跨 run 的「第二段：」


def test_gate_does_not_touch_the_artifact(tmp_path):
    """AC-08：门禁自身绝不删改产物 —— 前后 sha256 必须相同。"""
    path = _split_run_deck(tmp_path)
    before = _sha(path)
    outline_scaffold.check(path, kind="pptx")
    assert _sha(path) == before


def test_docx_split_runs_too(tmp_path):
    path = _split_run_docx(tmp_path)
    result = outline_scaffold.check(path, kind="docx")
    assert result["status"] == "fail"
    assert len(result["hits"]) == 1


def test_material_exemption_keeps_law_citations(tmp_path):
    """§4.4：材料里原样出现的「第三条：」不判 fail。"""
    path = _split_run_docx(tmp_path)
    result = outline_scaffold.check(
        path, kind="docx", materials_text="原文：第三条：适用范围与执行口径如下。"
    )
    assert result["status"] == "pass", result


def test_clean_artifact_passes(tmp_path):
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_textbox(Inches(0.5), Inches(0.5), Inches(8), Inches(2)).text_frame.text = (
        "2025 年营业收入 208254 亿元，同比增长 6.1%。"
    )
    path = tmp_path / "clean.pptx"
    prs.save(path)
    result = outline_scaffold.check(path, kind="pptx")
    assert result["status"] == "pass"


def test_gate_reuses_the_single_literal():
    """AC-07：门禁侧不得再写一份字面量 —— 必须是同一对象。"""
    assert outline_scaffold.OUTLINE_MARKER_SPAN_RE is scaffold_module.OUTLINE_MARKER_SPAN_RE


def test_normalize_clears_the_split_run_fixture():
    """内容层：把 §B.2 的段落文案规范化后 0 命中（AC-01/02 的最小样本）。"""
    item = {
        "kind": "pptx",
        "blocks": [
            {"type": "paragraph", "text": "第一段：推动红色资源数字化展示，提升线上传播覆盖面。"},
            {"type": "paragraph", "text": "第二段：严格执行林长制，落实常态化巡查责任。"},
        ],
    }
    out, removed = normalize_item_text(item)
    assert removed == 2
    assert all(
        scaffold_module.count_outline_markers(b["text"]) == 0 for b in out["blocks"]
    )
