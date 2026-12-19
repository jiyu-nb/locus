"""P1-A（spec D-8）与 P1-B（spec D-9）的回归测试 —— 2026-10-30 第三方审查实测缺陷。

## P1-A：120 字下限误杀「短但事实充分」的合法请求

反例（审查实测）：请求「请根据材料生成一张柱状图，对比甲组、乙组、丙组的收入。」
+ 材料「甲组收入100万元，乙组收入200万元，丙组收入300万元。」= 27 有效字符 ⇒
旧判据按纯字数下限拒交成 `EXIT=2`，**但这份材料足够画那张柱状图**。
⇒ 判据改为「可用字符 < 120 **且** 数字 token < 3」才拒交（D-8）。

## P1-B：chart 适配器没接进新 CLI（真实接线缺陷）

旧实现里 `_resolve_spec(None)` 恒取 `DEFAULT_ENGINE_KEY` ⇒ chart / docx / pptx /
xlsx 四类全部 `lora=None`，`minicpm5-2b-q4km-cpu-chart` 与 `-cuda-chart` 两个
登记项**存在但没人选**。⇒ `item_to_content` 在调用方未显式传 `spec` 时按产物
类型注入 `default_engine_key_for(kind)`（D-9）。

⚠️ 本文件**不得真跑模型**：B 组测试一律 monkeypatch `runtime.generate` 截获参数。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from bonsai_office import cli
from bonsai_office import config as CFG
from bonsai_office.orchestration import planner as planner_module
from bonsai_office.model import runtime as runtime_module

#: 第三方审查的实测反例（27 有效字符 / 3 个数字 —— 足够画对比柱状图）。
CHART_REQUEST = "请根据材料生成一张柱状图，对比甲组、乙组、丙组的收入。"
CHART_MATERIAL = "甲组收入100万元，乙组收入200万元，丙组收入300万元。\n"

#: KI-2 原缺陷材料（8 有效字符 / 1 个数字）—— 必须仍然拒交（不得回归）。
KI2_DEFECT_MATERIAL = "本周完成 3 项修复。\n"


def _prepare(tmp_path: Path, material_text: str, request: str = CHART_REQUEST):
    workdir = tmp_path / "run"
    materials = workdir / "materials"
    materials.mkdir(parents=True)
    (workdir / "request.txt").write_text(request, encoding="utf-8")
    (materials / "data.md").write_text(material_text, encoding="utf-8")
    return workdir, materials


# ---------------------------------------------------------------------------
# P1-A（AC-4）
# ---------------------------------------------------------------------------


def test_p1a_chart_material_with_three_numbers_is_not_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """① 审查反例：27 字符 + 3 个数字 ⇒ 不再 EXIT=2（放行到后续阶段）。"""
    workdir, materials = _prepare(tmp_path, CHART_MATERIAL)

    # 事实充分性判据本身：不返回 shortfall；数字 token 恰为 3（与 build_number_table 同口径）。
    assert cli.materials_shortfall(materials) is None
    assert cli.count_numeric_tokens([CHART_MATERIAL]) == 3

    # 入口真相：越过最小材料门禁后才可能走到拆解。这里用 PlanError 截断后续阶段
    # （不跑模型、不产出产物），断言**退出码不是 2**、日志里也没有拒交原因。
    def _stop_after_gate(*_args, **_kwargs):
        raise planner_module.PlanError("stub：已越过最小材料门禁，测试在此截断")

    monkeypatch.setattr(planner_module, "plan", _stop_after_gate)
    code = cli.run(workdir)
    assert code != 2, f"短但事实充分的材料仍被输入错误拒交：{code}"
    log_text = (workdir / "output" / cli.RUN_LOG_FILENAME).read_text(encoding="utf-8")
    assert "可用正文不足" not in log_text, log_text


def test_p1a_ki2_defect_material_still_rejected(tmp_path: Path) -> None:
    """② KI-2 原缺陷材料（8 字符 / 1 个数字）⇒ 仍 EXIT=2（不回归）。"""
    workdir, materials = _prepare(tmp_path, KI2_DEFECT_MATERIAL)

    assert cli.materials_shortfall(materials) == (8, CFG.MIN_MATERIAL_CONTENT_CHARS, 1)
    assert cli.run(workdir) == 2


def test_p1a_three_numbers_but_tiny_char_count_passes(tmp_path: Path) -> None:
    """③ 「1，2，3」= 3 字符但 3 个数字 ⇒ 事实充分性判据生效、放行。"""
    _, materials = _prepare(tmp_path, "1，2，3\n")
    assert cli.count_numeric_tokens(["1，2，3"]) == 3
    assert cli.materials_shortfall(materials) is None


def test_p1a_long_material_without_any_number_passes(tmp_path: Path) -> None:
    """④ ≥120 字符、0 个数字 ⇒ 仍放行（字数下限本身未变，只是不再单独生效）。"""
    long_text = "本周完成多项修复工作，系统运行稳定。" * 10
    _, materials = _prepare(tmp_path, long_text)
    assert cli.count_numeric_tokens([long_text]) == 0
    assert cli.materials_shortfall(materials) is None


def test_p1a_two_numbers_still_rejected_at_boundary(tmp_path: Path) -> None:
    """⑤ 阈值边界：短材料只有 2 个数字 ⇒ 仍拒交；下限默认值 = 3。"""
    _, materials = _prepare(tmp_path, "甲 100 万元，乙 200 万元。\n")
    assert CFG.MIN_MATERIAL_NUMERIC_TOKENS == 3
    assert cli.materials_shortfall(materials) == (12, CFG.MIN_MATERIAL_CONTENT_CHARS, 2)


# ---------------------------------------------------------------------------
# P1-B（AC-5）
# ---------------------------------------------------------------------------


class _StopAfterCapture(RuntimeError):
    """替身 `generate` 截获参数后立即中止（**不加载模型**）。"""


def _capture_engine(monkeypatch: pytest.MonkeyPatch) -> dict:
    captured: dict = {}

    def fake_generate(*args, **kwargs):
        captured.update(kwargs)
        captured["_args"] = args
        raise _StopAfterCapture("captured")

    monkeypatch.setattr(runtime_module, "generate", fake_generate)
    return captured


def _call_item_to_content(item_kind: str, **kwargs):
    item = {
        "id": f"{item_kind}-01",
        "artifact_type": item_kind,
        "constraints": {},
        "intent": item_kind,
    }
    with pytest.raises(_StopAfterCapture):
        runtime_module.item_to_content(
            item=item, request="r", kind=item_kind, materials_dir=None, **kwargs
        )


def test_p1b_chart_item_selects_chart_engine_with_lora(monkeypatch: pytest.MonkeyPatch) -> None:
    """① chart 条目 ⇒ spec 键以 `-chart` 结尾且 `lora_relpath` 非空。"""
    monkeypatch.delenv("BONSAI_ENGINE_KEY", raising=False)
    captured = _capture_engine(monkeypatch)
    _call_item_to_content("chart")

    spec = captured["spec"]
    assert isinstance(spec, str), spec
    assert spec.endswith("-chart"), spec
    assert runtime_module.ENGINE_REGISTRY[spec].lora_relpath, spec
    assert runtime_module.default_engine_key_for("chart") == "minicpm5-2b-q4km-cpu-chart"


def test_p1b_docx_item_keeps_base_engine_without_lora(monkeypatch: pytest.MonkeyPatch) -> None:
    """② docx ⇒ 基础键、无 LoRA（B1 chart LoRA 只给 chart）。"""
    monkeypatch.delenv("BONSAI_ENGINE_KEY", raising=False)
    captured = _capture_engine(monkeypatch)
    _call_item_to_content("docx")

    assert captured["spec"] == runtime_module.DEFAULT_ENGINE_KEY == "minicpm5-2b-q4km-cpu"
    assert not runtime_module.ENGINE_REGISTRY[captured["spec"]].lora_relpath


def test_p1b_env_switch_routes_chart_and_others_to_cuda(monkeypatch: pytest.MonkeyPatch) -> None:
    """③ `BONSAI_ENGINE_KEY=…-cuda` ⇒ chart 拿 `…-cuda-chart`，其它拿 `…-cuda`。"""
    monkeypatch.setenv("BONSAI_ENGINE_KEY", "minicpm5-2b-q4km-cuda")

    captured = _capture_engine(monkeypatch)
    _call_item_to_content("chart")
    assert captured["spec"] == "minicpm5-2b-q4km-cuda-chart"

    captured = _capture_engine(monkeypatch)
    _call_item_to_content("docx")
    assert captured["spec"] == "minicpm5-2b-q4km-cuda"


def test_p1b_explicit_spec_is_not_overridden(monkeypatch: pytest.MonkeyPatch) -> None:
    """④ 调用方显式传 `spec=` ⇒ 原样透传，不被 chart 路由覆盖。"""
    monkeypatch.delenv("BONSAI_ENGINE_KEY", raising=False)
    captured = _capture_engine(monkeypatch)
    _call_item_to_content("chart", spec="minicpm5-2b-q4km-cpu")

    assert captured["spec"] == "minicpm5-2b-q4km-cpu"


def test_p1b_never_resolves_or_launches_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """⑤ 注入的只是**键名**：`item_to_content` 自己不解析引擎、不校验资产、不跑模型。"""
    monkeypatch.delenv("BONSAI_ENGINE_KEY", raising=False)

    def _forbidden(*_args, **_kwargs):
        raise AssertionError("item_to_content 不得自行解析引擎（会读盘/校验资产）")

    monkeypatch.setattr(runtime_module, "_resolve_spec", _forbidden)
    captured = _capture_engine(monkeypatch)
    _call_item_to_content("chart")  # 若解析被调用，会抛 AssertionError 而不是 _StopAfterCapture

    assert captured["spec"] == "minicpm5-2b-q4km-cpu-chart"
    assert len(captured["_args"]) == 3, "generate 收到 request/materials/checklist 三个位置参数"
