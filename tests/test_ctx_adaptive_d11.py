"""D-11：自适应上下文 + 超限 fail-closed（CLI 退出码 2）。

规格要点（2026-10-30 裁定）：
  * `ctx = min(CTX_CAP, max(DEFAULT_CTX, next_pow2(prompt_tokens + n_predict + 256)))`
  * `prompt_tokens + n_predict > CTX_CAP` ⇒ **EXIT=2（输入错误）**，绝不让引擎
    在截断的提示词上生成（那会吐半截 JSON，报成 `ModelOutputInvalid` → 退出码 3）。

本文件只测**判据与接线**，不跑真模型：token 计数用 monkeypatch 固定，
引擎调用用桩替换。真实入口验证见报告（038 材料 EXIT=0 / 8192 上限 EXIT=2）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from bonsai_office import cli as cli_mod
from bonsai_office.model import runtime as runtime_mod


def _fake_spec(tmp_path):
    """最小 EngineSpec 形状（只提供 `build_command` 读的字段）。"""
    return SimpleNamespace(
        key="fake",
        engine_path=tmp_path / "llama-cli",
        model_path=tmp_path / "model.gguf",
        n_gpu_layers=0,
        require_load_mode_none=False,
        lora_path=None,
        needs_chat_template=False,
        chat_template_kwargs=None,
    )


def _wire(monkeypatch, tmp_path, tokens):
    """固定 token 数 + 捕获 build_command 的 ctx + 让引擎调用立刻失败。"""
    spec = _fake_spec(tmp_path)
    monkeypatch.setattr(runtime_mod, "_resolve_spec", lambda _spec=None: spec)
    monkeypatch.setattr(
        runtime_mod, "count_prompt_tokens", lambda text, *, spec: tokens
    )

    captured: dict[str, object] = {}
    real_build = runtime_mod.build_command

    def spy_build(spec, **kwargs):
        captured.update(kwargs)
        captured["spec"] = spec
        return real_build(spec, **kwargs)

    monkeypatch.setattr(runtime_mod, "build_command", spy_build)

    def fake_run(cmd, *, timeout):
        captured["cmd"] = cmd
        raise runtime_mod.ModelEngineUnavailable("单元测试：到此为止")

    monkeypatch.setattr(runtime_mod, "_run", fake_run)
    return spec, captured


# ---------------------------------------------------------------------------
# 判据
# ---------------------------------------------------------------------------


def test_next_power_of_two():
    assert runtime_mod._next_power_of_two(1) == 1
    assert runtime_mod._next_power_of_two(2) == 2
    assert runtime_mod._next_power_of_two(3) == 4
    assert runtime_mod._next_power_of_two(3756) == 4096
    assert runtime_mod._next_power_of_two(4097) == 8192


def test_short_prompt_keeps_default_ctx(monkeypatch, tmp_path):
    """短材料仍从 8192 起跑（不牺牲小机器内存）。"""
    spec = _fake_spec(tmp_path)
    monkeypatch.setattr(runtime_mod, "count_prompt_tokens", lambda text, *, spec: 1000)
    # 1000 + 2500 + 256 = 3756 → next_pow2 = 4096 → max(8192, 4096) = 8192
    assert runtime_mod.adaptive_context("x", 2500, spec=spec) == 8192


def test_long_prompt_raises_ctx(monkeypatch, tmp_path):
    """长材料按需抬到 16384（038 实测：8,113 token / n_predict 2500）。"""
    spec = _fake_spec(tmp_path)
    monkeypatch.setattr(runtime_mod, "count_prompt_tokens", lambda text, *, spec: 8113)
    # 8113 + 2500 = 10613 → +256 = 10869 → next_pow2 = 16384
    assert runtime_mod.adaptive_context("x", 2500, spec=spec) == 16384


def test_over_cap_fails_closed(monkeypatch, tmp_path):
    """`prompt + n_predict > CTX_CAP` ⇒ ContextWindowExceeded，且**不调引擎**。"""
    spec = _fake_spec(tmp_path)
    monkeypatch.setattr(runtime_mod, "count_prompt_tokens", lambda text, *, spec: 18000)
    with pytest.raises(runtime_mod.ContextWindowExceeded) as excinfo:
        runtime_mod.adaptive_context("x", 2500, spec=spec)
    message = str(excinfo.value)
    assert "超出本机上下文上限" in message, message
    assert "18000" in message and "2500" in message, message


def test_ctx_cap_env_override(monkeypatch, tmp_path):
    """`BONSAI_CTX_CAP` 仅供诊断：调小后同一提示词必须 fail-closed。"""
    spec = _fake_spec(tmp_path)
    monkeypatch.setenv("BONSAI_CTX_CAP", "8192")
    monkeypatch.setattr(runtime_mod, "count_prompt_tokens", lambda text, *, spec: 8113)
    with pytest.raises(runtime_mod.ContextWindowExceeded) as excinfo:
        runtime_mod.adaptive_context("x", 2500, spec=spec)
    assert "8192" in str(excinfo.value)
    # 非法值不得让上限变 0 / 负数
    monkeypatch.setenv("BONSAI_CTX_CAP", "abc")
    assert runtime_mod._ctx_cap() == runtime_mod.CTX_CAP


# ---------------------------------------------------------------------------
# 接线：generate_model_output / generate_text 真的把算出来的 ctx 交给命令行
# ---------------------------------------------------------------------------


def test_generate_model_output_uses_adaptive_ctx(monkeypatch, tmp_path):
    spec, captured = _wire(monkeypatch, tmp_path, tokens=9000)
    with pytest.raises(runtime_mod.ModelEngineUnavailable):
        runtime_mod.generate_model_output(
            "提示词", spec=spec, n_predict=2500, constrained=False
        )
    assert captured["ctx"] == 16384, captured
    assert "-c" in captured["cmd"]
    assert captured["cmd"][captured["cmd"].index("-c") + 1] == "16384"


def test_explicit_ctx_is_not_overridden(monkeypatch, tmp_path):
    """评测/测试显式钉死的 ctx 优先（不自作聪明）。"""
    spec, captured = _wire(monkeypatch, tmp_path, tokens=9000)
    with pytest.raises(runtime_mod.ModelEngineUnavailable):
        runtime_mod.generate_model_output(
            "提示词", spec=spec, n_predict=64, ctx=1024, constrained=False
        )
    assert captured["ctx"] == 1024


def test_generate_model_output_over_cap_never_calls_engine(monkeypatch, tmp_path):
    spec, captured = _wire(monkeypatch, tmp_path, tokens=20000)
    with pytest.raises(runtime_mod.ContextWindowExceeded):
        runtime_mod.generate_model_output(
            "提示词", spec=spec, n_predict=2500, constrained=False
        )
    assert "cmd" not in captured, "超限时绝不允许启动引擎"


def test_over_cap_writes_no_prompt_file(monkeypatch, tmp_path):
    """超限必须**先数后落盘**：连引擎用的临时提示词都不得写出、更不启引擎。

    18:07 工单原文：「落盘前先数、超限就 EXIT=2 并不生成 prompt/不启模型」。
    """
    spec = _fake_spec(tmp_path)
    monkeypatch.setattr(runtime_mod, "_resolve_spec", lambda _spec=None: spec)
    monkeypatch.setattr(runtime_mod, "count_prompt_tokens", lambda text, *, spec: 20000)

    written: list[str] = []

    def fail_write(text):
        written.append(text)
        raise AssertionError("超限时不应写提示词文件")

    monkeypatch.setattr(runtime_mod, "_write_temp_prompt", fail_write)
    monkeypatch.setattr(
        runtime_mod, "_run", lambda *args, **kwargs: pytest.fail("超限时不应启动引擎")
    )
    with pytest.raises(runtime_mod.ContextWindowExceeded):
        runtime_mod.generate_model_output(
            "提示词", spec=spec, n_predict=2500, constrained=False
        )
    assert written == []


def test_generate_text_uses_adaptive_ctx(monkeypatch, tmp_path):
    """定向补写（topup）同一条规则：它也是 llama-cli 子进程。"""
    spec, captured = _wire(monkeypatch, tmp_path, tokens=5000)
    with pytest.raises(runtime_mod.ModelEngineUnavailable):
        runtime_mod.generate_text("提示词", 512, spec=spec)
    assert captured["ctx"] == 8192  # 5000+512+256=5768 → 8192
    assert captured["cmd"][captured["cmd"].index("-c") + 1] == "8192"


# ---------------------------------------------------------------------------
# 无分词器时的保守估算
# ---------------------------------------------------------------------------


def test_estimate_is_conservative_for_chinese():
    text = "把材料里的三个数字做成一张柱状对比图。" * 10
    estimate = runtime_mod._estimate_tokens(text)
    # 实测该 tokenizer ≈ 0.93 token/字；估算必须**不低于**实测量级
    assert estimate >= len(text)
    assert estimate < len(text) * 2


def test_count_prompt_tokens_falls_back_to_estimate(monkeypatch, tmp_path):
    spec = _fake_spec(tmp_path)
    monkeypatch.setattr(runtime_mod, "_tokenizer_path", lambda spec: None)
    assert runtime_mod.count_prompt_tokens("材料", spec=spec) == runtime_mod._estimate_tokens("材料")


# ---------------------------------------------------------------------------
# CLI 映射：超限 = 输入错误（2），不是运行时错误（3）
# ---------------------------------------------------------------------------


def test_dispatch_item_isolated_reraises_context_overflow(monkeypatch):
    def boom(item, **kwargs):
        raise runtime_mod.ContextWindowExceeded("材料约 9000 token，超出本机上下文上限 8192")

    monkeypatch.setattr(cli_mod.dispatch_module, "dispatch_item", boom)
    with pytest.raises(runtime_mod.ContextWindowExceeded):
        cli_mod._dispatch_item_isolated(SimpleNamespace(id="chart-01"))


def test_cli_run_maps_context_overflow_to_exit_2(monkeypatch, tmp_path, capsys):
    def boom(workdir, state=None):
        raise runtime_mod.ContextWindowExceeded(
            "材料约 8113 token，加上本次生成长度 2500 token 共 10613 token，"
            "超出本机上下文上限 8192。请拆分材料或缩短请求后重试。"
        )

    monkeypatch.setattr(cli_mod, "run_once", boom)
    code = cli_mod.run(tmp_path)
    captured = capsys.readouterr()
    assert code == cli_mod.EXIT_INPUT_ERROR == 2
    assert "超出本机上下文上限" in captured.err
    assert "输入错误" in captured.err
