"""路由插槽的契约测试。

锁住三条**不可回退**的性质（调研报告 §8.2/8.3）：
  1. 空路由器必须**弃权**（不得假装有意见），保证默认行为 = 无 Needle；
  2. `ungrounded` 非空时**一律不可采信** —— 引擎说「这值无据」就不许跳过 LLM；
  3. `confidence=None` 时**不得因此拒绝** —— 官方明示本地微调后置信度会丢，
     若要求 confidence 必须存在，微调后的模型将永远不可用。
"""
import importlib
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

router = importlib.import_module("bonsai_office.orchestration.router")


def test_null_router_abstains():
    r = router.NullRouter()
    d = r.route("做一份8页的PPT", None)
    assert not d.has_opinion, "空路由器必须弃权"
    assert d.source == "none"
    assert r.available() is False


def test_ungrounded_is_never_trustworthy():
    """引擎声明「无据」时，即使置信度满分也不得采信。"""
    d = router.RouteDecision(
        item_id="i1", artifact_type="pptx", confidence=0.99,
        ungrounded=("chart.value",))
    assert not d.is_trustworthy


def test_low_confidence_not_trustworthy():
    d = router.RouteDecision(item_id="i1", artifact_type="pptx", confidence=0.05)
    assert not d.is_trustworthy


def test_missing_confidence_is_still_usable():
    """本地微调后 confidence 为 None（官方明示），不得因此判为不可用。"""
    d = router.RouteDecision(item_id="i1", artifact_type="pptx", confidence=None)
    assert d.is_trustworthy, "confidence=None 不应导致不可采信"


def test_abstain_has_no_artifact_type():
    assert not router.RouteDecision().has_opinion


def test_disable_env_switches_to_null_router(monkeypatch):
    monkeypatch.setenv(router.DISABLE_ENV, "1")
    assert router.needle_enabled() is False
    assert isinstance(router.get_router(), router.NullRouter)
