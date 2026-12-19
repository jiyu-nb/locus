"""W1 生产开关的边界测试（默认关 = 一字不动；打开 = 走 strip_skeleton）。"""

from __future__ import annotations

import pytest

from bonsai_office import materials_clean as MC

#: 一份带站点骨架的迷你材料（导航条 + 正文 + 页脚）
RAW = "\n".join(
    [
        "党政 党网 · 时政 人事 反腐 理论 党史 党建",
        "要闻 经济 · 科技 社会 · 法治 文旅 · 体育 健康 · 生活 国际",
        "",
        "平陆运河通航了，标志着世界级的省水船闸正式投入使用。",
        "运河边的村民在船闸旁摆起了小摊，做起了游客生意。",
        "",
        "互联网新闻信息服务许可证10120170001 京ICP证000006号",
    ]
)


@pytest.fixture(autouse=True)
def _reset_env(monkeypatch):
    monkeypatch.delenv(MC.STRIP_ENV, raising=False)
    yield
    monkeypatch.delenv(MC.STRIP_ENV, raising=False)


def test_default_off_returns_same_object() -> None:
    """★默认关：必须返回**同一对象**（不是「等值的新字符串」）。"""
    assert MC.strip_enabled() is False
    assert MC.strip_for_prompt(RAW) is RAW


def test_on_strips_skeleton(monkeypatch) -> None:
    monkeypatch.setenv(MC.STRIP_ENV, "1")
    assert MC.strip_enabled() is True
    out = MC.strip_for_prompt(RAW)
    assert out != RAW
    assert "平陆运河通航了" in out
    assert "互联网新闻信息服务许可证" not in out


def test_truthy_values() -> None:
    for value in ("1", "true", "TRUE", " yes ", "on", "ON"):
        import os

        os.environ[MC.STRIP_ENV] = value
        assert MC.strip_enabled() is True, value
    for value in ("", "0", "false", "no", "off", "2"):
        import os

        os.environ[MC.STRIP_ENV] = value
        assert MC.strip_enabled() is False, value
    import os

    os.environ.pop(MC.STRIP_ENV, None)


def test_empty_text_short_circuits() -> None:
    assert MC.strip_for_prompt("") == ""
    assert MC.strip_for_prompt(None) is None  # type: ignore[arg-type]
