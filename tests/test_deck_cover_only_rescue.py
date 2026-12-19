"""「只有封面」必须自愈：补不出正文页就不算交付。

判据来自真实 e2e（2026-11-14，UI 示例，CUDA，3/3）：模型给出 1 页封面，
旧逻辑因为「请求未提出页数约束」整条补页路径不启用 ⇒ 产物结构性不可交付。
"""

from __future__ import annotations

import json
from typing import Any

from bonsai_office.orchestration.checklist import ChecklistItem
from bonsai_office.orchestration.dispatch import _expand_deck_pages

#: 补页提示词要求「正文 ≥120 字」（`topup_expand` 的 lo 默认值），fake 必须给够
_BODY_LINES = [
    "本季度营业成本较上季下降，主要来自物流与外包两项支出的压缩，属于结构性改善而非一次性节约，"
    "后续能否持续取决于外包议价能力，需要在下一季度继续观察并做同口径对比，避免把一次性波动当成趋势，",
    "营业收入在既有客户续约与新客户拓展两方面同时增长，其中续约贡献更稳定，新客户贡献波动更大，"
    "因此收入结构的变化需要结合客户留存率一并看，单看总额容易高估增长的可持续性，",
    "研发投入维持稳定，重点放在交付效率与质量把控上，本季度未出现重大质量事故，客户满意度平稳，"
    "但交付周期仍然偏长，下一阶段的改进重点是缩短从需求确认到首版交付的时间，",
]


def _deck(kinds: list[str]) -> dict[str, Any]:
    blocks = []
    for index, kind in enumerate(kinds):
        block: dict[str, Any] = {"type": "slide", "slide_kind": kind}
        if kind == "cover":
            block["title"] = "汇报"
            block["bullets"] = ["副标题"]
        else:
            block["title"] = f"第 {index} 节"
            block["bullets"] = ["这是一段足够长的正文，用于通过内容量判据。" * 2]
        blocks.append(block)
    return {"blocks": blocks}


def _item(constraints: dict[str, Any] | None = None) -> ChecklistItem:
    return ChecklistItem(
        id="pptx-01",
        artifact_type="pptx",
        constraints=constraints or {},
        intent="把材料做成汇报演示",
    )


class _Recorder:
    """假的补页生成器：返回 `topup_expand.parse_candidate` 认的形状。"""

    def __init__(self, title: str | None) -> None:
        self.title = title
        self.calls = 0

    def __call__(self, prompt: str, max_tokens: int) -> str:
        self.calls += 1
        if self.title is None:
            return ""
        return json.dumps({"title": self.title, "bullets": _BODY_LINES}, ensure_ascii=False)


_MATERIAL = (
    "本季度营业成本较上季下降，主要来自物流与外包两项支出的压缩。"
    "营业收入在既有客户续约与新客户拓展两方面同时增长。"
    "研发投入维持稳定，重点放在交付效率与质量把控上，本季度未出现重大质量事故。"
)


def test_cover_only_without_page_constraint_is_rescued():
    generate = _Recorder("成本结构改善")
    expanded, stats = _expand_deck_pages(
        item=_item(),
        candidate_item=_deck(["cover"]),
        material=_MATERIAL,
        generate_fn=generate,
        request_text="把材料做成汇报演示，分成四部分讲清楚。",
    )
    assert stats["enabled"] is True, stats
    assert "正文页为 0" in stats.get("why", ""), stats
    assert generate.calls >= 1
    body = [b for b in expanded["blocks"] if b.get("slide_kind") != "cover"]
    assert body, "补页后仍然只有封面 —— 那就等于没修"


def test_deck_with_body_pages_is_not_expanded():
    generate = _Recorder("不该被调用")
    deck = _deck(["cover", "content", "content"])
    expanded, stats = _expand_deck_pages(
        item=_item(),
        candidate_item=deck,
        material="材料",
        generate_fn=generate,
        request_text="把材料做成汇报演示。",
    )
    assert stats["enabled"] is False
    assert stats["why"] == "请求未提出页数约束"
    assert generate.calls == 0
    assert expanded is deck


def test_page_constraint_still_uses_requested_target():
    generate = _Recorder("补充一节")
    expanded, stats = _expand_deck_pages(
        item=_item({"page_count": {"mode": "at_least", "value": 6}}),
        candidate_item=_deck(["cover", "content"]),
        material=_MATERIAL * 2,
        generate_fn=generate,
        request_text="做成 6 页以上的汇报。",
    )
    assert stats["enabled"] is True
    assert "正文页为 0" not in stats.get("why", "")


def test_rescue_does_not_fabricate_when_model_returns_nothing():
    """补页失败必须如实保留原样（不伪造页面充数），由门禁照旧拒交。"""
    generate = _Recorder(None)
    original = _deck(["cover"])
    expanded, stats = _expand_deck_pages(
        item=_item(),
        candidate_item=original,
        material="材料",
        generate_fn=generate,
        request_text="做成汇报演示。",
    )
    assert stats["enabled"] is True
    assert expanded["blocks"] == original["blocks"]
    assert stats.get("added", 0) == 0
