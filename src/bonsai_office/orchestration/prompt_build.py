"""提示词构建的**唯一**入口（R-211 / R-213 / R-215）。

## 为什么需要这个模块

历史上提示词构建被复制了四份，各自演化，最终导致 r10 评测 **0/5 全灭**：

| 位置 | 数字表策略 | 质量要求 | 请求字段 |
|---|---|---|---|
| `scripts/collect_sample.py` | 材料有数字就建 | 有质量附加要求 | `request` |
| `src/.../dispatch.py` | 仅 `needs_number_table()` 为真 | 无 | `request_text` |
| `scripts/prod_eval.py` | 同上 | 无 | `request_context` 优先 |
| `scripts/train_lora.py` | 曾无条件建 | 无 | `request` |

训练提示词 100% 带表、推理仅 45% 带表 ⇒ 模型学会了吐槽位，却在一半请求里
从没见过槽位定义 ⇒ 只能编 id ⇒ 撞长度上限截断。

## 为什么在 `orchestration/` 而不是 `model/`

分层禁令：`model/` **不得** import `orchestration/`。本模块需要 planner 拆解
与 `build_number_table`，两者都在 `orchestration/` ⇒ 本模块必须在
`orchestration/`。纯文本部分（质量附加要求）留在 `model/prompt_quality.py`。

## 铁律

**任何地方都不得再自己拼提示词。** 训练、推理、评测、造数据必须全部调用
:func:`build_artifact_prompt`。这不是风格问题——四份实现已经害我们损失了两轮训练。

`tests/test_prompt_consistency.py` 会逐字比对三方输出，违反即变红。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from bonsai_office.model.prompt import render_prompt
from bonsai_office.model.prompt_quality import wrap_chat  # ★R-224
from bonsai_office.model.prompt_quality import (
    KIND_EXTENT,
    KIND_TABLE,
    MAX_SLOTS,
    QUALITY_ADDENDUM,
    append_quality_addendum,
    page_count_from_entries,
)
from bonsai_office.orchestration import numbers as numbers_module
from bonsai_office.orchestration import planner as planner_module

__all__ = [
    "PromptPlan",
    "build_artifact_prompt",
    "should_build_number_table",
    "MAX_SLOTS",
    "QUALITY_ADDENDUM",
    "KIND_EXTENT",
    "KIND_TABLE",
]


@dataclass(frozen=True)
class PromptPlan:
    """一次提示词构建的完整结果。

    `number_table` 是**实际注入提示词的那一份**（可能被 `MAX_SLOTS` 截断），
    调用方必须用它——而不是自己重新 `build_number_table` 再截一遍——
    去替换槽位，否则会出现"提示词里是 n1..n60、替换时用的是完整表"的静默错位。
    """

    text: str
    number_table: dict[str, Any] = field(default_factory=dict)
    entries: list[dict[str, Any]] = field(default_factory=list)

    @property
    def has_number_table(self) -> bool:
        return bool(self.number_table)


def _material_entries(materials: Any) -> Any:
    """原样返回 materials（`build_number_table` / `render_prompt` 都吃多种形态）。"""
    return materials


def should_build_number_table(materials: Any) -> bool:
    """**材料里能抽出数字就建表**（R-214）。

    取代旧的 `needs_number_table(request, item)`——旧判据认为"请求不含算术词 ⇒
    不需要表 ⇒ 门禁走材料比对同样严格"。**这个假设是错的**：

    * 没有表时，模型可以写任意数字，门禁只能**事后**判它不在材料里；
    * 实测（`collect_sample.py` R-212 注释）：不建表时 `provenance` 失败 **223 次**，
      占全部失败的一半；另有 117 次未替换槽位异常；
    * 有了表，提示词要求"每个业务数字必须用槽位引用"，宿主机械替换
      ⇒ 数字**在结构上**不可能编造。

    数字表的真实作用是**防编造的机械约束**，不是"算数辅助"。
    """
    if not materials:
        return False
    try:
        return bool(numbers_module.build_number_table(_material_entries(materials)))
    except Exception:  # noqa: BLE001 —— 建表失败不得打断管线（表是增强，不是前置）
        return False


def _resolve_entries(request: str, kind: str, entries: Any) -> list[dict[str, Any]]:
    """把清单条目归一成 `render_prompt` 要的形状。

    外部可注入（`dispatch` 手里已有 planner 结果），否则现场跑 planner 拆解。
    **两种来源必须产出同形结果**，否则又会出现"评测跑 planner、训练不跑"的漂移。
    """
    if entries is None:
        planned = planner_module.plan(request, declared_types=[kind])
        items = list(planned.checklist.items)
        picked = [i for i in items if i.artifact_type == kind] or items
        return [
            {
                "id": i.id,
                "artifact_type": i.artifact_type,
                "constraints": i.constraints,
                "intent": getattr(i, "intent", ""),
            }
            for i in picked
        ]

    out: list[dict[str, Any]] = []
    for entry in entries:
        if isinstance(entry, Mapping):
            out.append({
                "id": entry.get("id", ""),
                "artifact_type": entry.get("artifact_type", kind),
                "constraints": entry.get("constraints") or {},
                "intent": entry.get("intent", ""),
            })
        else:  # ChecklistItem 之类
            out.append({
                "id": getattr(entry, "id", ""),
                "artifact_type": getattr(entry, "artifact_type", kind),
                "constraints": getattr(entry, "constraints", {}) or {},
                "intent": getattr(entry, "intent", ""),
            })
    return out


def build_artifact_prompt(
    request: str,
    materials: Any,
    kind: str,
    *,
    entries: Any = None,
    max_chars: int | None = None,
    with_quality_addendum: bool = True,
    force_no_table: bool = False,
) -> PromptPlan:
    """构建产物生成提示词。**训练 / 推理 / 评测 / 造数据共用此函数。**

    顺序固定（任何一处改动都会让四方同时生效，这正是目的）：

    1. 归一清单条目（必要时跑 planner 拆解）
    2. 判数字表：:func:`should_build_number_table`
    3. `prompt.render_prompt(...)` —— 生产门禁 `instruction_echo` 钉住它的章节结构
    4. 追加 :data:`QUALITY_ADDENDUM`（篇幅 / 数字纪律 / 图表硬规则）

    `force_no_table` **仅供 A/B 对照实验**（"有表 vs 无表"的因果验证），
    生产/训练/评测都不得传 True —— 那等于人为制造 R-211 同族漂移。

    第 4 步为什么进生产：数据标签是在**带附加要求**的提示词下生成的。
    训练与推理若不带它，模型学到的"该写多长、该怎么处理数字"就没有对应的指令
    ⇒ 又是一种漂移（R-211 同族）。
    """
    kind = (kind or "docx").strip().lower()
    request = request or ""
    resolved = _resolve_entries(request, kind, entries)

    number_table: dict[str, Any] = {}
    if not force_no_table and should_build_number_table(materials):
        try:
            full = numbers_module.build_number_table(_material_entries(materials))
            number_table = dict(list(full.items())[:MAX_SLOTS])
        except Exception:  # noqa: BLE001
            number_table = {}

    text = render_prompt(
        request,
        materials,
        resolved,
        kind_hint=kind,
        max_chars=max_chars,
        number_table=number_table or None,
    )

    if with_quality_addendum:
        # 页数约束由 planner 写入 `entries[].constraints.page_count`。显式传入，
        # 避免提示词继续写死“至少 8 页”而和“最多/精确/约 N 页”冲突。
        page_count = page_count_from_entries(resolved)
        if page_count is None:
            page_count = planner_module.parse_page_count(request)
        text = append_quality_addendum(text, kind, page_count=page_count)

    # ★R-224：统一在这里包对话格式 —— 训练侧（`train_lora` 的 `--production-prompt`）
    #   与评测侧（`prod_eval.prompt_plan_for`）都消费 `plan.text`，
    #   包在这里就**不可能**再出现两边格式不一致（r11 就是格式不一致废掉的）。
    return PromptPlan(text=wrap_chat(text), number_table=number_table, entries=resolved)
