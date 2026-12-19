"""KI-1 回归：短材料 docx 被自身 `content_amount` 门禁拒交。

## 缺陷（2026-10-30 11:10 实测，工单 KI-1）

`bonsai-office run` 对一份短材料（materials/weekly.md）产出的 docx，
第 3/4 节正文只有 108 / 92 个有效字符，`content_amount` 判 fail → 退出码 1。
门禁阈值（≥1 段且 ≥120 字）是产品契约，**不放宽**，修在生成侧。

## 本文件锁六件事

1. `docx_shortfall_sections(views=...)` 的**节对齐**必须先剔掉前置节
   （`read_doc_views()` 把文档标题产出为 `cover`，门禁把它当 exempt）；
   否则整体错位一格 —— 补错节、漏补最后一节（实测就是这么漏的）。
2. 内部工程术语（`门禁` 等）在**生成侧**改写成读者向措辞：
   `instruction_echo` 的 `gate_vocab` 判据零容忍，而材料本身可能就写着这些词
   （实测材料：`覆盖 12 个门禁检查项`）。改写只动文本叶子、不动数字、不动结构键。
3. 该改写必须落到**交给写入器的 `content`** 上，而不只是 `model_output` ——
   否则只有"走了补写"的产物才干净，长材料（无需补写）仍是脏的。
4. 补写层调用协议是 `generate_fn(prompt, max_tokens)` **位置传参**；
   `runtime.generate_text` 必须能这样被调用（否则每轮 TypeError 被静默吞掉）。
5. `dispatch._docx_topup_after_gate` 的守卫：补写后重跑门禁，
   **只允许持平或变好**；引入任何退化就恢复补写前的字节。
6. 补写过程中的任何异常都**不得**留下半成品产物。
"""
from __future__ import annotations

import inspect
import json

import pytest

from bonsai_office import topup
from bonsai_office.artifacts.content import doc_from_item
from bonsai_office.artifacts.docx_writer import read_doc_views, write_docx
from bonsai_office.gates.content_amount import count_content_chars
from bonsai_office.model import runtime as runtime_module
from bonsai_office.orchestration import dispatch as dispatch_module
from bonsai_office.orchestration.checklist import ChecklistItem
from bonsai_office.orchestration.dispatch import GeneratorSpec

#: 桩模型输出：四行、合计 ≈170 有效字符（补写层的判据是「整条选取落在 [lo, hi]」）。
STUB_LINES = (
    "内存压力主要来自资源释放不及时，需要逐项审查资源分配机制与回收时机。\n"
    "同时应加强泄漏检测能力，避免不必要的内存消耗，并定期复盘整体运行状况。\n"
    "团队还将把内存管理策略固化为日常巡检的一部分，明确责任人与检查频次。\n"
    "后续将持续跟踪资源占用曲线，确保办公场景下的长期稳定运行与可预期表现。"
)


# ---------------------------------------------------------------------------
# 1. 节对齐：前置节不得参与按序号对齐
# ---------------------------------------------------------------------------


def _view(index: int, kind: str, title: str, paragraphs: tuple[str, ...]):
    from types import SimpleNamespace
    return SimpleNamespace(index=index, kind=kind, title=title,
                           paragraphs=paragraphs, text="\n".join(paragraphs))


def test_docx_shortfall_alignment_skips_preamble_view():
    """标题（`cover` 视图）不得被当成第 1 个内容节。

    旧实现直接 `views[i]` 对齐 `docx_sections(item)[i]`：views[0] 是标题，
    于是"第 1 节"读到的是标题的字数（6 字）、"第 2 节"读到第 1 节，
    **最后一节永远量不到** —— 那正是 KI-1 里最长的一节被漏补的原因。
    """
    item = {"kind": "docx", "blocks": [
        {"type": "heading", "text": "甲节", "level": 1},
        {"type": "paragraph", "text": "甲。"},
        {"type": "heading", "text": "乙节", "level": 1},
        {"type": "paragraph", "text": "乙。"},
    ]}
    views = [
        _view(0, "cover", "", ("文档标题",)),
        _view(1, "content", "甲节", ("甲" * 130,)),      # 够长（有效字符 130）
        _view(2, "content", "乙节", ("乙。",)),            # 不足
    ]

    short = topup.docx_shortfall_sections(item, minimum=120, views=views)

    assert [s["title"] for s in short] == ["乙节"], short
    assert short[0]["chars"] == count_content_chars("乙。")


def test_docx_shortfall_without_views_still_measures_item_text():
    """不传 views 时行为不变（回退到 item 自身计数）。"""
    item = {"kind": "docx", "blocks": [
        {"type": "heading", "text": "甲节", "level": 1},
        {"type": "paragraph", "text": "短。"},
    ]}
    short = topup.docx_shortfall_sections(item, minimum=120)
    assert [s["title"] for s in short] == ["甲节"]


# ---------------------------------------------------------------------------
# 2. 读者向措辞改写
# ---------------------------------------------------------------------------


def test_reader_term_rewrites_do_not_touch_numbers():
    """改写只换措辞：数字序列必须逐字保留。"""
    text = "覆盖十二个门禁检查项，数字溯源 16 条，拒因 2 项。"
    rewritten = topup.rewrite_reader_terms(text)
    assert "门禁" not in rewritten
    assert "拒因" not in rewritten
    assert "数字溯源" not in rewritten
    # 数字（含中文数字）一个不动
    assert rewritten.count("十二") == 1 and "16" in rewritten and "2" in rewritten


def test_reader_term_rewrites_use_longest_match_first():
    """长词优先：不得出现「质量检查检验项」这类半截替换。"""
    assert topup.rewrite_reader_terms("覆盖十二个门禁检查项") == "覆盖十二个质量检查项"
    assert topup.rewrite_reader_terms("门禁检查方面") == "质量检查方面"
    assert "门禁" not in topup.rewrite_reader_terms("门禁")


def test_sanitize_reader_terms_keeps_structural_keys_and_does_not_mutate_input():
    item = {"kind": "docx", "checklist_item_id": "docx-01", "blocks": [
        {"type": "paragraph", "text": "覆盖十二个门禁检查项。",
         "source_refs": ["门禁.md"]},
    ]}
    original = json.loads(json.dumps(item))

    out = topup.sanitize_reader_terms(item)

    assert item == original, "入参不得被就地修改"
    assert out["blocks"][0]["text"] == "覆盖十二个质量检查项。"
    # 结构键与文件名原样保留（改了会指向不存在的材料/破坏契约）
    assert out["blocks"][0]["type"] == "paragraph"
    assert out["blocks"][0]["source_refs"] == ["门禁.md"]
    assert out["kind"] == "docx" and out["checklist_item_id"] == "docx-01"


def test_sanitize_reader_terms_leaves_clean_text_untouched():
    text = "本周完成三个写入器联调，内存占用 3.18 GiB。"
    assert topup.rewrite_reader_terms(text) == text


# ---------------------------------------------------------------------------
# 3. 改写必须落到交给写入器的 content（不是只改 model_output）
# ---------------------------------------------------------------------------


def test_dispatch_item_sanitizes_reader_terms_in_written_artifact(tmp_path, monkeypatch):
    """端到端接线：真实模型路径 + docx ⇒ 写盘产物里不得残留内部术语。

    为什么这条必须存在（实测踩到）：改写一开始只作用在 `model_output` 上，
    而写入器读的是 `content`。于是**只有走了补写**的产物才干净 ——
    长材料（无需补写）照样带着「门禁」进正文，`instruction_echo` 仍会拒交。
    """
    item = ChecklistItem(id="docx-01", artifact_type="docx")
    materials = tmp_path / "materials"
    materials.mkdir()
    (materials / "weekly.md").write_text("本周完成三个写入器联调，覆盖 12 个门禁检查项。",
                                         encoding="utf-8")
    output = tmp_path / "output"
    output.mkdir()
    target = output / "docx-01.docx"

    model_item = {"kind": "docx", "title": "项目周报文档", "blocks": [
        {"type": "heading", "text": "本周进展报告", "level": 1},
        {"type": "paragraph", "text": "覆盖 12 个门禁检查项，本周完成三个写入器联调。"
                                      + "系统整体运行稳定，团队按计划推进后续工作。"
                                      + "各项任务均有明确责任人与检查频次。" * 3,
         "source_refs": ["weekly.md"]},
    ]}

    monkeypatch.setattr(dispatch_module, "get_content_provider", lambda: (lambda **_: model_item))
    monkeypatch.setattr(dispatch_module, "get_generator", lambda kind: _docx_generator(target))
    monkeypatch.setattr(dispatch_module, "get_generator_spec", lambda kind: _spec())
    monkeypatch.setattr(dispatch_module, "get_gate_runner",
                        lambda: (lambda **_: [_content_amount(True), _instruction_echo("pass")]))

    result = dispatch_module.dispatch_item(
        item, request_text="生成一份项目周报", workdir=tmp_path, output_dir=output,
        materials_dir=materials,
    )

    assert result.artifact_report["deliverable"] is True, result.checks
    assert result.topup is None, "本用例内容已达标，不该触发补写"
    text = "\n".join(p.text for p in __import__("docx").Document(str(target)).paragraphs)
    assert "门禁" not in text, text
    assert "质量检查项" in text, text


def _docx_generator(target):
    def generator(docx=None, **kwargs):
        write_docx(doc_from_item(docx) if isinstance(docx, dict) else docx, target)
        return target
    return generator


# ---------------------------------------------------------------------------
# 4. 补写层调用协议：generate_fn(prompt, max_tokens) 位置传参
# ---------------------------------------------------------------------------


def test_generate_text_accepts_positional_budget():
    """`runtime.generate_text` 必须能被 `generate_fn(prompt, budget)` 调用。

    实测教训：`max_tokens` 曾是 keyword-only ⇒ `topup` 每次位置调用都抛
    TypeError，被补写层记成「补写返回空」而**静默失效**（run.log 仍写着
    「定向补写 短节 2 → fixed 0」，看不出是调用协议错了）。
    """
    params = inspect.signature(runtime_module.generate_text).parameters
    assert params["max_tokens"].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD


def test_apply_docx_topup_calls_generate_fn_positionally():
    item = {"kind": "docx", "blocks": [
        {"type": "heading", "text": "甲节", "level": 1},
        {"type": "paragraph", "text": "甲。"},
    ]}
    seen: list[tuple[int, int]] = []

    def generate(*args: object) -> str:
        seen.append((len(args), args[1] if len(args) > 1 else -1))  # type: ignore[arg-type]
        return "补充内容甲。补充内容乙。补充内容丙。"

    topup.apply_docx_topup(item, generate_fn=generate, material="材料",
                           minimum=10, maximum=400, max_rounds=1)
    assert seen, "补写未被调用"
    assert all(count == 2 for count, _ in seen), seen


# ---------------------------------------------------------------------------
# 5. dispatch 的补写守卫（不跑真模型：注入 generate / run_gate）
# ---------------------------------------------------------------------------


def _short_docx_item() -> dict:
    return {"kind": "docx", "checklist_item_id": "docx-01", "title": "项目周报文档",
            "blocks": [
                {"type": "heading", "text": "风险与问题分析", "level": 1},
                {"type": "paragraph", "text": "核显内存占用 3.18 GiB，已超红线。",
                 "source_refs": ["weekly.md"]},
            ]}


def _content_amount(alive: bool, detail: str = "") -> dict:
    return {"name": "content_amount", "status": "pass" if alive else "fail",
            "detail": detail or ("达标" if alive else "内容不足")}


def _instruction_echo(status: str) -> dict:
    return {"name": "instruction_echo", "status": status, "detail": "x"}


def _materials(tmp_path):
    """建一个含文本材料的 materials/（补写层读它；空目录会直接跳过）。"""
    materials = tmp_path / "materials"
    materials.mkdir(exist_ok=True)
    (materials / "weekly.md").write_text(
        "本周：完成三个写入器联调。风险：核显内存 3.18 GiB。下周：修复三处缺陷。",
        encoding="utf-8",
    )
    return materials


def _write(tmp_path, item, name="docx-01.docx"):
    path = tmp_path / name
    write_docx(doc_from_item(item), path)
    return path


def _spec() -> GeneratorSpec:
    return GeneratorSpec(module="x", attribute="y", content_param="docx",
                         path_param="docx_path", returns_path=True)


def test_docx_topup_after_gate_fixes_short_sections_and_reruns_gate(tmp_path):
    """短节被补足 → 重跑门禁 → 结论变好；统计如实回传。"""
    item_obj = ChecklistItem(id="docx-01", artifact_type="docx")
    item = _short_docx_item()
    path = _write(tmp_path, item)
    materials = _materials(tmp_path)
    before_checks = [_content_amount(False, "1 节内容不足（58 个有效字符）"),
                     _instruction_echo("pass")]
    generated: list[str] = []

    def generate(prompt: str, max_tokens: int) -> str:
        generated.append(prompt)
        return STUB_LINES

    def generator_fn(docx=None, **kwargs):  # 与 write_docx(doc, docx_path) 同形
        target = kwargs.get("docx_path") or tmp_path / "docx-01.docx"
        write_docx(doc_from_item(docx) if isinstance(docx, dict) else docx, target)
        return target

    def run_gate(artifact: object, content_obj: object) -> list[dict]:
        views = read_doc_views(artifact)
        short = [v for v in views
                 if v.kind == "content"
                 and sum(count_content_chars(p) for p in v.paragraphs) < 120]
        return [_content_amount(not short), _instruction_echo("pass")]

    new_item, new_content, new_path, checks, info = dispatch_module._docx_topup_after_gate(
        item=item_obj, model_output=item, content=item, checks=before_checks,
        artifact_path=path, output_dir=tmp_path,
        generator_fn=generator_fn, generator_kwargs={"docx_path": path},
        spec=_spec(), run_gate=run_gate, materials_dir=materials,
        topup_generate=generate,
    )

    assert generated, "补写生成函数未被调用"
    assert new_path == path
    assert info["fixed"] >= 1, info
    assert dispatch_module._status_of(checks, "content_amount") == "pass", checks
    sections = [v for v in read_doc_views(new_path) if v.kind == "content"]
    assert all(sum(count_content_chars(p) for p in s.paragraphs) >= 120 for s in sections)
    # 补写不得新增数字（材料里没有的数字一律不许出现）
    body = "\n".join(b["text"] for b in new_item["blocks"] if b.get("type") == "paragraph")
    assert "120" not in body and "400" not in body


def test_docx_topup_after_gate_reverts_when_a_check_regresses(tmp_path):
    """补写若让任一检查项变差 ⇒ 恢复补写前字节，结论仍用补写前那一份。"""
    item_obj = ChecklistItem(id="docx-01", artifact_type="docx")
    item = _short_docx_item()
    path = _write(tmp_path, item)
    materials = _materials(tmp_path)
    original_bytes = path.read_bytes()
    before_checks = [_content_amount(False), _instruction_echo("pass")]

    def generate(prompt: str, max_tokens: int) -> str:
        return STUB_LINES

    def generator_fn(docx=None, **kwargs):
        target = kwargs.get("docx_path") or path
        write_docx(doc_from_item(docx) if isinstance(docx, dict) else docx, target)
        return target

    def run_gate(artifact: object, content_obj: object) -> list[dict]:
        # 补写"修好了内容"却让 instruction_echo 变 fail —— 净收益为零
        return [_content_amount(True), _instruction_echo("fail")]

    _, _, new_path, checks, info = dispatch_module._docx_topup_after_gate(
        item=item_obj, model_output=item, content=item, checks=before_checks,
        artifact_path=path, output_dir=tmp_path,
        generator_fn=generator_fn, generator_kwargs={"docx_path": path},
        spec=_spec(), run_gate=run_gate, materials_dir=materials,
        topup_generate=generate,
    )

    assert new_path.read_bytes() == original_bytes, "退化时未恢复补写前产物"
    assert info.get("reverted"), info
    assert dispatch_module._status_of(checks, "instruction_echo") == "pass", checks
    assert dispatch_module._status_of(checks, "content_amount") == "fail", checks


def test_docx_topup_after_gate_skips_when_no_material_text(tmp_path):
    """materials/ 无文本 ⇒ 不调模型、不改产物（补写是增强，不是必需）。"""
    item_obj = ChecklistItem(id="docx-01", artifact_type="docx")
    item = _short_docx_item()
    path = _write(tmp_path, item)
    original_bytes = path.read_bytes()
    calls: list[str] = []

    def generate(prompt: str, max_tokens: int) -> str:  # pragma: no cover - 不该被调
        calls.append(prompt)
        return "不应发生"

    _, _, new_path, checks, info = dispatch_module._docx_topup_after_gate(
        item=item_obj, model_output=item, content=item,
        checks=[_content_amount(False)], artifact_path=path, output_dir=tmp_path,
        generator_fn=lambda **kwargs: path, generator_kwargs={},
        spec=_spec(), run_gate=lambda *a, **k: [_content_amount(False)],
        materials_dir=tmp_path / "materials", topup_generate=generate,
    )

    assert calls == []
    assert new_path.read_bytes() == original_bytes
    assert info.get("error")
    assert dispatch_module._status_of(checks, "content_amount") == "fail"


def test_docx_topup_after_gate_restores_bytes_when_generator_raises(tmp_path):
    """补写过程中的任何异常都不得留下半成品产物。"""
    item_obj = ChecklistItem(id="docx-01", artifact_type="docx")
    item = _short_docx_item()
    path = _write(tmp_path, item)
    materials = _materials(tmp_path)
    original_bytes = path.read_bytes()

    def generate(prompt: str, max_tokens: int) -> str:
        return STUB_LINES

    def generator_fn(docx=None, **kwargs):
        kwargs.get("docx_path").write_bytes(b"partial")
        raise RuntimeError("写入器炸了")

    _, _, new_path, checks, info = dispatch_module._docx_topup_after_gate(
        item=item_obj, model_output=item, content=item,
        checks=[_content_amount(False)], artifact_path=path, output_dir=tmp_path,
        generator_fn=generator_fn, generator_kwargs={"docx_path": path},
        spec=_spec(), run_gate=lambda *a, **k: [_content_amount(True)],
        materials_dir=materials, topup_generate=generate,
    )

    assert "RuntimeError" in info.get("error", ""), info
    assert new_path.read_bytes() == original_bytes


def test_status_regressed_ranks_pass_above_not_checked_above_fail():
    assert dispatch_module._status_regressed(
        [{"name": "a", "status": "pass"}], [{"name": "a", "status": "not_checked"}]
    )
    assert dispatch_module._status_regressed(
        [{"name": "a", "status": "pass"}], [{"name": "a", "status": "fail"}]
    )
    assert not dispatch_module._status_regressed(
        [{"name": "a", "status": "fail"}], [{"name": "a", "status": "pass"}]
    )
    # 检查项消失也算退化（不得用"少跑一项"冒充通过）
    assert dispatch_module._status_regressed(
        [{"name": "a", "status": "pass"}], [{"name": "b", "status": "pass"}]
    )
