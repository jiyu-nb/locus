"""模型性能报告生成（T023 / FR-006）。

## 这个模块存在的唯一理由

**FR-006 原文**：

> 性能不达标时必须在报告中**明确标注未达标及实测值**，不得用推算值替代。

**⇒ 它管的不是"测量"，而是"测量结果的【表述】"。** 测量由 `scripts/measure_perf.py`
与 `reports/us1-baseline.md` 负责；本模块负责把实测值渲染成一份**不会骗人**的报告。

## ★三条不可协商的表述规则

1. **未测 ⇒ 显式写「未测」**，不得留空、不得填 `0`、不得填估算值。
   实测动机（`reports/us1-baseline.md` §4）：**目标机型（iGPU 轻薄本）根本没有被测到** ——
   Vulkan 后端枚举到的是 V100，不是 Radeon 890M。
   若这里留空或填 0，读者会以为"测过了，是 0"。

2. **非实测来源 ⇒ 同样记为「未测」**，并写明理由。
   FR-006 说的是"不得用推算值替代" ⇒ **一个 `source="estimated"` 的值不许显示成达标**。
   本模块**不禁止**你把推算值传进来（上游可能有正当理由），
   但它**绝不会**被渲染成 `pass`。

3. **不达标 ⇒ 必须写出「实测值 + 红线 + 超出量」**。
   只说"不达标"而不给数字，等于把 FR-006 的"及实测值"那半句删掉。

## ★为什么"四项指标"是这四项

| 指标 | 红线来源 | 判据 |
|---|---|---|
| 常驻内存峰值 | 宪法 2.2 / FR-001 | ≤ 3 GB |
| 生成速度 | 宪法 2.3 / FR-002 | ≥ 15 tok/s |
| 冷启动 | FR-003 | ≤ 60 s |
| 工件体积 | FR-008 | ≤ 2,791,721,370 B |

**⚠️ 前三项是"运行期"指标（按后端各测一组），第四项是"工件"指标（与后端无关）。**
**故本模块把它们分成两张表** —— 混在一张表里会让"工件体积"随后端重复出现，
读者会以为它因后端而异。

**⚠️ 所有阈值一律从 `config.py` 读**（单一真相源）。本模块**不定义任何阈值字面量** ——
否则 `config.py` 改了而这里没改，报告会拿旧红线判新模型，且**不会有任何测试变红**。

## 依赖方向（宪法 6.2）

本模块属**模型层**，只 import `config` 与标准库。
**不 import** `gates/`（门禁层）、`artifacts/`（产物层）、`orchestration/`。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal, Mapping, Sequence

from bonsai_office import config

# ---------------------------------------------------------------------------
# 状态词表
# ---------------------------------------------------------------------------


class MetricStatus(str, Enum):
    """指标判定。**三值，与门禁的 `CheckResult.status` 同构但**不共用类型**。

    ⚠️ **为什么不复用 `gates` 的 `CheckResult`**：那会让模型层 import 门禁层，
    违反宪法 6.2 的单向依赖。**两处各有一个三值词表是有意的**，
    代价是"两处登记表要对照"—— 故有
    `test_status_vocabulary_matches_the_gate_contract` 把两者锁在一起（R-50）。
    """

    PASS = "pass"
    FAIL = "fail"
    #: ★**不是** `not_checked`。门禁的 `not_checked` 意为"判不了"，
    #: 这里的 `not_measured` 意为"**没测到**" —— 两者都不得视为通过，
    #: 但读者需要知道**卡在哪一步**（R-42：未交付 ≠ 忘了接线）。
    NOT_MEASURED = "not_measured"


#: 渲染时用的中文标签。**与 `MetricStatus` 一一对应，由测试断言无遗漏。**
STATUS_LABELS: dict[MetricStatus, str] = {
    MetricStatus.PASS: "达标",
    MetricStatus.FAIL: "★不达标",
    MetricStatus.NOT_MEASURED: "★未测",
}

#: 唯一被承认的"实测"来源标记。
#: ⚠️ 上游脚本写的就是 `"measured"`（见 `reports/us1-baseline.md` 的原始 JSON），
#: 故这里照抄它，**不自造一个同义的新词**（否则两份文档的"来源"对不上）。
MEASURED_SOURCE = "measured"

#: ★★指标名 → 来源字段名。**这是一张必须存在的表，不是可以省掉的间接层。**
#:
#: ## 为什么不能写成 `f"{key}_source"`
#:
#: **实测（我第一版就是这么写的，然后当场被真实 JSON 打脸）**：
#: ```
#: scripts/measure_perf.py 的真实输出键（/data/tmp-lead/perf/cpu.json）：
#:   tokens_per_second        ↔  tokens_per_second_source   ✅ 拼得出来
#:   resident_memory_gb_peak  ↔  resident_memory_source      ★拼不出来（不是 _gb_peak_source）
#:   cold_start_seconds       ↔  cold_start_source           ★拼不出来（不是 _seconds_source）
#: ```
#: **后果**：拼不出来的两个键一律读成 `"unstated"` ⇒ **被渲染成「未测」**
#: ⇒ **明明测到的 2.702 GB / 0.9 s 会显示成未测。**
#:
#: ⚠️ **这个 bug 的危险之处在于它"看起来是保守的"** ——
#: 未测是 fail-closed 方向，不会误报达标，**所以不会有任何断言因为"太乐观"而变红**。
#: 它只会让报告**少报已测到的数据**，而读者会以为"这项没测"。
#: ⇒ 抓它的唯一办法是**拿真实的 JSON 跑一遍**（R-41 升级：先断言前提成立）——
#: 我正是这么发现的。故 `tests/test_model_report.py` 里有一条
#: **对真实 `/data/tmp-lead/perf/*.json` 的测试**（若文件在），而不只有构造的样本。
_SOURCE_KEY: dict[str, str] = {
    "tokens_per_second": "tokens_per_second_source",
    "resident_memory_gb_peak": "resident_memory_source",
    "cold_start_seconds": "cold_start_source",
}

#: 上游脚本自己算的判定（`verdicts` 字段）。**用作独立第二意见**，不参与渲染。
VERDICTS_KEY = "verdicts"


class PerfReportError(ValueError):
    """报告输入不合法（fail-closed，宪法 6.3：不得静默修补）。"""


# ---------------------------------------------------------------------------
# 单指标
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Metric:
    """一个指标的**实测事实**。

    ⚠️ `value=None` 表示**没测到**，与 `value=0.0` 是**两件不同的事** ——
    后者是"测到了，是 0"（对 tok/s 而言就是"不达标"）。
    **本模块绝不把 `None` 补成 `0`**（FR-024：不得静默降级）。
    """

    key: str
    label: str
    value: float | None
    limit: float
    unit: str
    #: `"max"` = 不得超过 `limit`；`"min"` = 不得低于 `limit`。
    direction: Literal["max", "min"]
    #: 来源标记。`"measured"` 之外的任何值都会被渲染成「未测」。
    source: str
    #: 未测或非实测时的理由（**`not_measured` 时必须非空**，由 `__post_init__` 强制）。
    reason: str = ""

    def __post_init__(self) -> None:
        if self.direction not in ("max", "min"):
            raise PerfReportError(
                f"指标 {self.key!r} 的 direction 必须是 'max' 或 'min'，"
                f"实际是 {self.direction!r} —— 方向写错会让判据反向"
            )
        if self.value is None and not self.reason:
            # ★这条是 FR-024 的机械落地：未测【必须】说明为什么未测，
            # 否则报告里会出现一个没有解释的空洞（读者无法区分
            # "忘了填" 与 "测不了"）。
            raise PerfReportError(
                f"指标 {self.key!r} 的值为 None（未测），但没给 reason —— "
                "FR-024 要求未测必须显式说明原因，不得留空"
            )

    @property
    def is_measured(self) -> bool:
        """是否是一个**可据以判定**的实测值（FR-006：推算值不得替代）。"""
        return self.value is not None and self.source == MEASURED_SOURCE

    @property
    def status(self) -> MetricStatus:
        if not self.is_measured:
            return MetricStatus.NOT_MEASURED
        assert self.value is not None  # 由 is_measured 保证
        if self.direction == "max":
            return MetricStatus.PASS if self.value <= self.limit else MetricStatus.FAIL
        return MetricStatus.PASS if self.value >= self.limit else MetricStatus.FAIL

    @property
    def limit_text(self) -> str:
        sign = "≤" if self.direction == "max" else "≥"
        return f"{sign} {_num(self.limit)} {self.unit}".strip()

    def value_text(self) -> str:
        """渲染实测值；**未测一律写「未测」**，绝不写 0 或空白。"""
        if not self.is_measured:
            return "未测"
        assert self.value is not None
        return f"{_num(self.value)} {self.unit}".strip()

    def delta_text(self) -> str:
        """超出/余量。**只在实测时给出** —— 对未测值算差值就是推算（FR-006 禁止）。"""
        if not self.is_measured:
            return "—"
        assert self.value is not None
        diff = self.value - self.limit
        if self.direction == "max":
            # 正数 = 超标
            if diff > 0:
                return f"超出 {_num(diff)} {self.unit}".strip()
            return f"余量 {_num(-diff)} {self.unit}".strip()
        if diff < 0:
            return f"低于 {_num(-diff)} {self.unit}".strip()
        if self.limit > 0:
            return f"{_num(self.value / self.limit)}×"
        return "—"


def _num(value: float) -> str:
    """数字渲染：整数不显示小数点，其余最多 4 位小数（去尾零）。"""
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return text or "0"


# ---------------------------------------------------------------------------
# 一个后端的四条红线里的前三条
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BackendMeasurement:
    """一个后端的运行期实测。字段名与 `scripts/measure_perf.py` 的 JSON 对齐。"""

    backend: str
    #: 原始 JSON 全文（**留痕用**：报告要能追到产生数字的那次运行）。
    raw: Mapping[str, Any] = field(default_factory=dict)
    tokens_per_second: float | None = None
    tokens_per_second_source: str = MEASURED_SOURCE
    resident_memory_gb_peak: float | None = None
    resident_memory_source: str = MEASURED_SOURCE
    cold_start_seconds: float | None = None
    cold_start_source: str = MEASURED_SOURCE
    #: 该后端**为什么没测**（整组未测时用）。
    not_measured_reason: str = ""

    def metrics(self) -> list[Metric]:
        """三条运行期红线。**阈值全部来自 `config.py`。**"""
        reason = self.not_measured_reason or f"后端 {self.backend} 未提供实测值"

        def _mk(
            key: str,
            label: str,
            value: float | None,
            source: str,
            limit: float,
            unit: str,
            direction: Literal["max", "min"],
        ) -> Metric:
            return Metric(
                key=f"{self.backend}.{key}",
                label=label,
                value=value,
                limit=limit,
                unit=unit,
                direction=direction,
                source=source,
                reason="" if value is not None else reason,
            )

        return [
            _mk(
                "resident_memory_gb_peak",
                "常驻内存峰值",
                self.resident_memory_gb_peak,
                self.resident_memory_source,
                config.MAX_RESIDENT_MEMORY_GB,
                "GB",
                "max",
            ),
            _mk(
                "tokens_per_second",
                "生成速度",
                self.tokens_per_second,
                self.tokens_per_second_source,
                config.MIN_TOKENS_PER_SECOND,
                "t/s",
                "min",
            ),
            _mk(
                "cold_start_seconds",
                "冷启动（→首 token）",
                self.cold_start_seconds,
                self.cold_start_source,
                config.MAX_COLD_START_SECONDS,
                "s",
                "max",
            ),
        ]


def backend_measurement_from_json(payload: Mapping[str, Any]) -> BackendMeasurement:
    """从 `scripts/measure_perf.py` 的 JSON 构造。

    ⚠️ **`*_source` 字段一律照读、不补默认值** —— 若上游没写来源，
    本函数把它当"非实测"（⇒ 渲染成未测），而不是乐观地假设它是实测的。
    **这是有意的严格**：FR-006 的整个意义就是不让来源不明的数字冒充实测。
    """
    if not isinstance(payload, Mapping):
        raise PerfReportError(f"实测记录必须是对象，实际是 {type(payload).__name__}")
    backend = payload.get("backend")
    if not isinstance(backend, str) or not backend:
        raise PerfReportError(f"实测记录缺 backend 字段：{sorted(payload)}")

    def _opt_float(key: str) -> float | None:
        value = payload.get(key)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise PerfReportError(
                f"{backend}.{key} 必须是数字或省略，实际是 {type(value).__name__}：{value!r}"
            )
        return float(value)

    #: 缺 `*_source` ⇒ 记为 `"unstated"`（**不是** `"measured"`）⇒ 渲染成未测。
    def _source(key: str) -> str:
        value = payload.get(_SOURCE_KEY[key])
        return value if isinstance(value, str) else "unstated"

    return BackendMeasurement(
        backend=backend,
        raw=dict(payload),
        tokens_per_second=_opt_float("tokens_per_second"),
        tokens_per_second_source=_source("tokens_per_second"),
        resident_memory_gb_peak=_opt_float("resident_memory_gb_peak"),
        resident_memory_source=_source("resident_memory_gb_peak"),
        cold_start_seconds=_opt_float("cold_start_seconds"),
        cold_start_source=_source("cold_start_seconds"),
        not_measured_reason=str(payload.get("not_measured_reason") or ""),
    )


# ---------------------------------------------------------------------------
# 报告渲染
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ArtifactMeasurement:
    """工件体积（FR-008）。**与后端无关**，故单独一张表。"""

    path: str
    size_bytes: int | None
    sha256: str | None = None
    source: str = MEASURED_SOURCE
    reason: str = ""

    def metric(self) -> Metric:
        return Metric(
            key="artifact_size_bytes",
            label="工件体积",
            value=None if self.size_bytes is None else float(self.size_bytes),
            limit=float(config.MAX_ARTIFACT_SIZE_BYTES),
            unit="B",
            direction="max",
            source=self.source,
            reason=self.reason or f"工件 {self.path} 未提供实测体积",
        )


def render_perf_report(
    *,
    measurements: Sequence[BackendMeasurement],
    artifact: ArtifactMeasurement | None = None,
    title: str = "模型性能报告",
    extra_notes: Sequence[str] = (),
) -> str:
    """渲染 Markdown 报告。

    ## 渲染契约（每条都有对应测试）

    1. **未测项显示「未测」**，且**必须**在表下的说明里列出原因。
    2. **不达标项显示「★不达标」**，并在"结论"段里逐条列出实测值与超出量。
    3. **达标项显示「达标」**。
    4. 报告顶部给出**整体判定**：只要有一项非 `pass`，整体就是**未全达标**
       —— **`未测` 不得算作通过**（与门禁 fail-closed 同构）。
    """
    rows: list[tuple[str, list[Metric]]] = [
        (m.backend, m.metrics()) for m in measurements
    ]
    artifact_metric = artifact.metric() if artifact is not None else None

    all_metrics: list[Metric] = [metric for _, ms in rows for metric in ms]
    if artifact_metric is not None:
        all_metrics.append(artifact_metric)

    fails = [m for m in all_metrics if m.status is MetricStatus.FAIL]
    unmeasured = [m for m in all_metrics if m.status is MetricStatus.NOT_MEASURED]

    lines: list[str] = [f"# {title}", ""]

    # ---------- 整体判定 ----------
    lines.append("## 0 · 整体判定")
    lines.append("")
    if not all_metrics:
        # ★**空真（vacuous truth）陷阱**：没有任何指标时 `fails` 与 `unmeasured` 都是空集，
        # 若直接落到下面的 else 分支就会报「全部达标」—— 而实际上**什么都没测**。
        # ⚠️ 这个 bug 是我自己的测试抓到的（`test_empty_input_is_not_silently_all_pass`），
        # 它属于 R-61 家族：**一个"没有反例"的报告看起来和"全过"一模一样。**
        lines.append(
            "**★未全达标** —— **本次没有任何实测指标**"
            "（既无工件信息也无后端记录）⇒ 无可判定项，**不得读作通过**。"
        )
    elif fails:
        lines.append(f"**★未全达标** —— {len(fails)} 项不达标，{len(unmeasured)} 项未测。")
    elif unmeasured:
        lines.append(
            f"**★未全达标** —— 无实测不达标项，但有 {len(unmeasured)} 项**未测**。"
            "**未测不得视为通过**（FR-006 / 宪法 6.5）。"
        )
    else:
        lines.append("**全部达标**（全部指标均有实测值且满足红线）。")
    lines.append("")

    # ---------- 工件体积（FR-008）----------
    lines.append("## 1 · 工件体积（FR-008）")
    lines.append("")
    if artifact is None:
        lines.append("**未测** —— 本次未提供工件信息。")
        lines.append("")
    else:
        lines.append(f"- 路径：`{artifact.path}`")
        if artifact.sha256:
            lines.append(f"- sha256：`{artifact.sha256}`")
        lines.append("")
        lines.append("| 指标 | 实测 | 红线 | 判定 | 余量/超出 |")
        lines.append("|---|---:|---:|---|---|")
        lines.append(_row(artifact_metric))
        lines.append("")

    # ---------- 运行期三条红线 ----------
    lines.append("## 2 · 运行期红线（FR-001 / FR-002 / FR-003）")
    lines.append("")
    if not rows:
        lines.append("**未测** —— 本次未提供任何后端的实测记录。")
        lines.append("")
    for backend, metrics in rows:
        lines.append(f"### 后端 `{backend}`")
        lines.append("")
        lines.append("| 指标 | 实测 | 红线 | 判定 | 余量/超出 |")
        lines.append("|---|---:|---:|---|---|")
        for metric in metrics:
            lines.append(_row(metric))
        lines.append("")
        notes = [m for m in metrics if m.status is MetricStatus.NOT_MEASURED]
        if notes:
            lines.append("**未测项及原因**：")
            lines.append("")
            for metric in notes:
                lines.append(f"- `{metric.label}`：{metric.reason}")
            lines.append("")

    # ---------- 不达标明细 ----------
    if fails:
        lines.append("## 3 · ★不达标明细（FR-006：必须给出实测值）")
        lines.append("")
        for metric in fails:
            assert metric.value is not None
            lines.append(
                f"- **{metric.label}**（`{metric.key}`）：实测 "
                f"**{metric.value_text()}**，红线 {metric.limit_text}，"
                f"**{metric.delta_text()}**"
            )
        lines.append("")

    # ---------- 未测明细 ----------
    if unmeasured:
        lines.append("## 4 · ★未测明细（不得用推算值替代）")
        lines.append("")
        for metric in unmeasured:
            if metric.value is not None and metric.source != MEASURED_SOURCE:
                lines.append(
                    f"- **{metric.label}**（`{metric.key}`）：来源标记为 "
                    f"`{metric.source}`（**非实测**）⇒ 按 FR-006 记为未测。{metric.reason}"
                )
            else:
                lines.append(f"- **{metric.label}**（`{metric.key}`）：{metric.reason}")
        lines.append("")

    if extra_notes:
        lines.append("## 5 · 备注")
        lines.append("")
        for note in extra_notes:
            lines.append(f"- {note}")
        lines.append("")

    return "\n".join(lines)


def _row(metric: Metric) -> str:
    return (
        f"| {metric.label} | {metric.value_text()} | {metric.limit_text} | "
        f"{STATUS_LABELS[metric.status]} | {metric.delta_text()} |"
    )


def report_from_json(
    payloads: Sequence[Mapping[str, Any]],
    *,
    artifact: ArtifactMeasurement | None = None,
    title: str = "模型性能报告",
    extra_notes: Sequence[str] = (),
) -> str:
    """便捷入口：直接从若干份 `measure_perf.py` 的 JSON 渲染报告。"""
    return render_perf_report(
        measurements=[backend_measurement_from_json(p) for p in payloads],
        artifact=artifact,
        title=title,
        extra_notes=extra_notes,
    )


def load_json(path: str) -> Mapping[str, Any]:
    """读一份实测 JSON。**不吞异常** —— 读不到就响亮失败（宪法 6.3）。"""
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, Mapping):
        raise PerfReportError(f"{path} 的顶层必须是对象，实际是 {type(data).__name__}")
    return data
