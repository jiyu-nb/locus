"""结构层决策核的抽象接口（Needle 插槽）。

## 为什么要有这个文件

开发者要求「把 Needle 融入 agent，**减少 LLM 使用**，设计好协调架构」。
实证调研见 `reports/research-needle2.md`，结论是：

- Needle 3（45M / 35 MB / **78 MB RAM** / **800 tok/s**）适合做**结构层决策**：
  「条目 → 用哪个产物生成器」的路由、数字/枚举参数抽取、图表规格。
- LLM 负责**内容生成**（正文、幻灯片文字）—— 旧项目实测内容生成才是瓶颈，
  Needle 帮不上。
- **门禁（确定性代码）永远拥有最终裁决权**，任何模型都不得替代它。

## 本文件的作用：**插槽，不是实现**

按本项目的既有纪律（宪法 6.5 fail-closed）与旧项目铁律
（「Needle 只做增益，不做单点依赖」），路由层必须满足：

1. **引擎缺失 / 超时 / 输出非法 → 一律落回 LLM 路径**，绝不阻断主流程；
2. `BONSAI_NEEDLE_DISABLE=1` 时**完整还原**无 Needle 行为（用于 A/B 对照验收）；
3. 每个决策**必须留痕**（`RouteDecision.trace`），可回放、可审计 ——
   这是旧项目 `needle_decisions` 的做法，也是本项目「可追溯」要求的延伸；
4. **不得采信模型的置信度做关键判断**：官方明示本地微调后 `confidence` 会变 `None`
   （`llms.txt:134`），故 `confidence` 只作**参考信号**，不作门禁判据。

## 当前状态

`NullRouter` —— 永远返回「无意见」，即**完全由 LLM 路径承担**，
行为与不引入 Needle 时**逐字节一致**。这是刻意的：
框架未跑通、金标注语料未生成之前，不引入任何行为变化。

真正的 `NeedleRouter` 待以下前提就绪后实现（详见调研报告 §8.5）：
宿主确定性规则成型 → 造 ≥1000 条中文金标注 → 本机 CPU LoRA 微调 → A/B 验证。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

#: 环境变量：置 1 时完全禁用 Needle，还原为纯 LLM 路径。
#: **这是验收红线** —— 关闭后质量不得下降（调研报告 §8.5 第 4 条）。
DISABLE_ENV = "BONSAI_NEEDLE_DISABLE"

#: 置信度参考线（**仅作参考**，不作为门禁判据；见模块 docstring 第 4 条）。
#: 取值来自官方文档示例与本次实测：抽对 0.71、抽错 0.07/0.23。
CONFIDENCE_REFERENCE = 0.7


def needle_enabled() -> bool:
    """Needle 是否启用。默认**启用**（若引擎就绪），环境变量可强制关闭。"""
    return os.environ.get(DISABLE_ENV, "").strip() not in ("1", "true", "yes")


@dataclass(frozen=True)
class RouteDecision:
    """一次路由决策的结果。

    `item_id` 为 None 表示**没有意见**（路由层弃权），调用方走 LLM 路径。
    """

    item_id: str | None = None
    artifact_type: str | None = None
    arguments: dict[str, Any] = field(default_factory=dict)
    #: 模型的推理说明。**原样保留**，用于人工核对 —— 不写入产物正文（FR-020）。
    reasoning: str = ""
    #: 引擎自己声明的「参数在原文中无据」的字段（Needle 的 `validation.ungrounded`）。
    #: **直接喂给数字溯源门禁** —— 这是 Needle 最有价值的输出（调研报告 §3）。
    ungrounded: tuple[str, ...] = ()
    #: 校准置信度。可能为 None（本地微调后官方明示会丢）。**仅供参考**。
    confidence: float | None = None
    #: 决策来源，用于留痕与 A/B 对照：`needle` / `llm` / `none`。
    source: str = "none"

    @property
    def has_opinion(self) -> bool:
        return self.item_id is not None and self.artifact_type is not None

    @property
    def is_trustworthy(self) -> bool:
        """是否**可采信**到「跳过 LLM」的程度。

        ⚠️ 三个条件缺一不可，且**不使用 confidence**（可能是 None）：
          1. 有明确意见；
          2. 引擎未声明任何 `ungrounded` 字段（有编造嫌疑即不采信）；
          3. 置信度若非 None，须达到参考线。
        """
        if not self.has_opinion or self.ungrounded:
            return False
        if self.confidence is not None and self.confidence < CONFIDENCE_REFERENCE:
            return False
        return True


@runtime_checkable
class Router(Protocol):
    """路由层契约。实现者只需满足这个 Protocol。"""

    def route(self, request: str, item: Any) -> RouteDecision:
        """给出路由意见。**失败时必须返回弃权（`RouteDecision()`），不得抛异常。**"""
        ...

    def available(self) -> bool:
        """引擎是否可用。不可用时调用方必须走 LLM 路径。"""
        ...


class NullRouter:
    """空路由器：永远弃权。

    **这是当前唯一启用的实现** —— 行为与不引入 Needle 时完全一致。
    它的存在让 `dispatch` 层的接口先固定下来，等 Needle 就绪后替换即可，
    不必回头改调用方。
    """

    def route(self, request: str, item: Any) -> RouteDecision:
        return RouteDecision(source="none")

    def available(self) -> bool:
        return False


def get_router() -> Router:
    """取得当前路由器。

    当前恒返回 `NullRouter`。`BONSAI_NEEDLE_DISABLE=1` 时同样返回它 ——
    两者的区别（「引擎没装」vs「被显式禁用」）在日志层区分，行为一致。
    """
    return NullRouter()
