"""P2 回归：KI-1 定向补写不走 `BONSAI_ENGINE_KEY`，恒定用 CPU（真实接线缺陷）。

## 缺陷（2026-10-30 16:00 实跑证据，199 条评测）

`BONSAI_ENGINE_KEY=minicpm5-2b-q4km-cuda` 下：主生成走 CUDA（chart 单条约 9 s），
但每个 docx 条目都会挂 3–9 分钟在一条 CPU `llama-cli` 上 ——
`build-cpu/bin/llama-cli … -n 688 -ngl 0`（无 `--grammar-file` = `generate_text` 补写路径）。

根因：`dispatch._docx_topup_after_gate` 里
`raw_generate = topup_generate if topup_generate is not None else runtime_module.generate_text`
**没有传 `spec`** ⇒ `generate_text` → `_resolve_spec(None)` → `DEFAULT_ENGINE_KEY`（恒 CPU）
⇒ 「一条产品链路里主生成走 CUDA、补写走 CPU」。

## 裁定（spec D-10）

补写是 docx-only，必须与主生成**同后端**：用 `default_engine_key_for(item.artifact_type)`
（函数，不写死常量）注入 `spec=`；显式传入 `topup_generate` 时**不注入**。

⚠️ 本文件不跑真模型：一律 monkeypatch `runtime.generate_text` 截获参数。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from bonsai_office import topup as topup_module
from bonsai_office.model import runtime as runtime_module
from bonsai_office.orchestration import dispatch as dispatch_module
from bonsai_office.orchestration.checklist import ChecklistItem


def _capture_generate_text(monkeypatch: pytest.MonkeyPatch) -> dict:
    """把 `runtime.generate_text` 换成截获器：只记参数，绝不跑模型。"""
    captured: dict = {}

    def fake_generate_text(prompt, max_tokens=512, *, spec=None, **_kwargs):
        captured.setdefault("calls", []).append(
            {"prompt": prompt, "max_tokens": max_tokens, "spec": spec}
        )
        return "补写正文"

    monkeypatch.setattr(runtime_module, "generate_text", fake_generate_text)
    return captured


def _run_topup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    topup_generate=None,
    artifact_type: str = "docx",
):
    """跑 `_docx_topup_after_gate` 的最小可触发外壳（不写真实产物、不跑门禁）。

    做法：补写层两个函数换成桩 —— `docx_shortfall_sections` 恒报一节不足，
    `apply_docx_topup` 只调用一次 `generate_fn` 后**原样返回** ⇒
    主函数在 `fixed == candidate_item` 处 `break`，不重写产物、不跑门禁。
    """
    item = ChecklistItem(id="docx-01", artifact_type=artifact_type)
    artifact = tmp_path / "docx-01.docx"
    artifact.write_bytes(b"stub-docx-bytes")
    materials = tmp_path / "materials"
    materials.mkdir(exist_ok=True)
    (materials / "weekly.md").write_text("本周完成三个写入器联调。", encoding="utf-8")

    import bonsai_office.artifacts.docx_writer as docx_writer

    monkeypatch.setattr(docx_writer, "read_doc_views", lambda _path: [])
    monkeypatch.setattr(
        topup_module, "docx_shortfall_sections", lambda _item, views=None: ["s1"]
    )

    prompts: list[str] = []

    def fake_apply(candidate_item, **kwargs):
        prompts.append(kwargs["generate_fn"]("请补写这一节", 128))
        return candidate_item, {"attempted": 1}

    monkeypatch.setattr(topup_module, "apply_docx_topup", fake_apply)

    content = {"kind": "docx", "blocks": []}
    dispatch_module._docx_topup_after_gate(
        item=item,
        model_output=content,
        content=content,
        checks=[{"name": "content_amount", "status": "fail", "detail": "内容不足"}],
        artifact_path=artifact,
        output_dir=tmp_path,
        generator_fn=lambda **kwargs: artifact,
        generator_kwargs={},
        spec=None,
        run_gate=lambda _path, _content: [],
        materials_dir=materials,
        topup_generate=topup_generate,
    )
    return prompts


def test_p2_topup_spec_follows_env_engine_key_cuda(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """① `BONSAI_ENGINE_KEY=…-cuda` ⇒ 补写收到的 spec 键以 `-cuda` 结尾。"""
    monkeypatch.setenv("BONSAI_ENGINE_KEY", "minicpm5-2b-q4km-cuda")
    captured = _capture_generate_text(monkeypatch)
    _run_topup(tmp_path, monkeypatch)

    calls = captured["calls"]
    assert len(calls) == 1, calls
    assert calls[0]["spec"] == "minicpm5-2b-q4km-cuda"
    assert calls[0]["spec"].endswith("-cuda")
    # 补写是 docx-only：B1 chart LoRA 绝不能被带进来。
    assert not calls[0]["spec"].endswith("-chart")
    assert calls[0]["max_tokens"] == 128
    assert calls[0]["prompt"] == "请补写这一节"


def test_p2_topup_spec_defaults_to_cpu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """② 未设 `BONSAI_ENGINE_KEY` ⇒ 补写是 `…-cpu`（交付默认）。"""
    monkeypatch.delenv("BONSAI_ENGINE_KEY", raising=False)
    captured = _capture_generate_text(monkeypatch)
    _run_topup(tmp_path, monkeypatch)

    spec = captured["calls"][0]["spec"]
    assert spec == runtime_module.DEFAULT_ENGINE_KEY == "minicpm5-2b-q4km-cpu"


def test_p2_explicit_topup_generate_is_not_overridden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """③ 显式 `topup_generate` ⇒ 原样使用，不注入 spec、不碰 `generate_text`。"""
    monkeypatch.setenv("BONSAI_ENGINE_KEY", "minicpm5-2b-q4km-cuda")
    seen: list[tuple] = []

    def explicit(prompt, max_tokens):
        seen.append((prompt, max_tokens))
        return "显式补写"

    def _forbidden(*_args, **_kwargs):
        raise AssertionError("显式 topup_generate 时不得调用 runtime.generate_text")

    monkeypatch.setattr(runtime_module, "generate_text", _forbidden)
    prompts = _run_topup(tmp_path, monkeypatch, topup_generate=explicit)

    assert seen == [("请补写这一节", 128)]
    assert prompts == ["显式补写"]


def test_p2_topup_never_resolves_or_launches_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """④ 只传**键名**：补写接线不自解析引擎、不校验资产、不跑模型。"""
    monkeypatch.delenv("BONSAI_ENGINE_KEY", raising=False)

    def _forbidden(*_args, **_kwargs):
        raise AssertionError("补写接线不得自行解析引擎（会读盘/校验资产）")

    monkeypatch.setattr(runtime_module, "_resolve_spec", _forbidden)
    captured = _capture_generate_text(monkeypatch)
    _run_topup(tmp_path, monkeypatch)

    assert captured["calls"][0]["spec"] == runtime_module.DEFAULT_ENGINE_KEY
