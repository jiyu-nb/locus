"""文本质量判据的**中立层**：门禁与生成侧共用，本身不依赖任何其它层。

目前只有一项：自指元话语（`self_reference`）。放这里而不是 `gates/`，是因为
生成侧（产物层）必须能在**写入之前**用同一判据剔除；放 `model/` 又不合适 ——
它不是模型契约，是文本质量判据。
"""
from bonsai_office.textquality.self_reference import (
    DELETEABLE_NAMES,
    DELETEABLE_PATTERNS,
    SELF_REFERENCE_PATTERNS,
    find_self_reference,
    looks_like_self_reference,
    rewrite_report_subject,
    split_sentences,
)

__all__ = [
    "DELETEABLE_NAMES",
    "DELETEABLE_PATTERNS",
    "SELF_REFERENCE_PATTERNS",
    "find_self_reference",
    "looks_like_self_reference",
    "rewrite_report_subject",
    "split_sentences",
]
