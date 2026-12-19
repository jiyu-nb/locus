"""测试公共设施。

## `require_artifact` 为什么存在

2026-10-23，用户指示「毒权重可以删了」，`artifacts/models/` 下 12 个 GGUF 制品
被删掉 11 个（只剩 `qwen35-9b-iq2xxs-v0`）。于是 8 条测试开始红：

* `tests/test_cpu_path.py`（4 条）—— 要加载 `ling-3.0-tiny-iq2m-v0/model.gguf`
* `tests/test_model_report.py`（4 条）—— 校验 MANIFEST 声称的 12 个制品与实际是否一致

**这不是测试写错，是清单与现实不符。** 处理方式有两种，差别很大：

| 做法 | 后果 |
|---|---|
| 直接 `pytest.skip` | 制品没了就静默跳过 —— **哪天有人误删制品，也照样绿** |
| 本函数：**查 MANIFEST 的删除记录** | 只有**登记过**的删除才允许跳过；没登记 ⇒ 红 |

⇒ 判据是：

> **要么**制品存在且满足约束，**要么** `MANIFEST.md` **显式记录**了它的删除。

`MANIFEST.md` 里的删除记录是**机器可读的**（`<!-- ARTIFACT-REMOVAL-RECORD: ... -->`
块里的 `removed:` 行），测试直接解析它，不靠自然语言匹配 ——
否则改一句话措辞就能让测试变绿。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST = REPO_ROOT / "artifacts" / "models" / "MANIFEST.md"

_REMOVAL_BLOCK = re.compile(r"<!--\s*ARTIFACT-REMOVAL-RECORD:(.*?)-->", re.S)


def removed_artifacts() -> set[str]:
    """解析 MANIFEST 的删除记录，返回**已登记删除**的工件目录名集合。"""
    if not MANIFEST.exists():
        return set()
    matched = _REMOVAL_BLOCK.search(MANIFEST.read_text(encoding="utf-8"))
    if not matched:
        return set()
    names: set[str] = set()
    for line in matched.group(1).splitlines():
        stripped = line.strip()
        if stripped.startswith("removed:"):
            body = stripped.split(":", 1)[1]
            names |= {item.strip() for item in body.split(",") if item.strip()}
    return names


def require_artifact(dirname: str) -> Path:
    """断言制品可用。

    制品存在 ⇒ 返回其路径。
    制品不存在且 MANIFEST **登记过**删除 ⇒ `pytest.skip`（附理由）。
    制品不存在且 MANIFEST **没登记** ⇒ `pytest.fail`（这是必须补的记录）。
    """
    path = REPO_ROOT / "artifacts" / "models" / dirname
    if path.exists():
        return path
    if dirname in removed_artifacts():
        pytest.skip(
            f"制品 {dirname} 已按 MANIFEST「删除记录（2026-10-23）」登记删除，"
            "本测试无法对已不存在的文件取证"
        )
    pytest.fail(
        f"制品 {dirname} 不存在，而 MANIFEST 的删除记录里**没有**它 —— "
        "制品被删除却没有登记。请先在 artifacts/models/MANIFEST.md 的"
        "`ARTIFACT-REMOVAL-RECORD` 块里如实记录，再重跑"
    )
