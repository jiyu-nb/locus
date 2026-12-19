"""SPEC 009 §5.1/§5.2 —— 提纲标记判据层的单元测试（AC-09 为主）。

不跑模型、不读产物：本文件只锁「判据字面量 / 删除区间 / 豁免 / 空字段保护」四件事，
产物级验收（AC-01/02/03/04/06）另在门禁接好之后跑。
"""
from __future__ import annotations

import re

import pytest

from bonsai_office.textquality.scaffold import (
    OUTLINE_MARKER_RE,
    OUTLINE_MARKER_SPAN_RE,
    count_outline_markers,
    normalize_item_text,
    strip_outline_markers,
)

# §4.1 交给实现的字面量：测试按它校验，不自造第二份口径。
_CORE = r"第[一二三四五六七八九十百]+[段条]\s*[：:]"


def test_literal_is_the_one_given_by_spec():
    assert OUTLINE_MARKER_RE.pattern == _CORE
    assert OUTLINE_MARKER_SPAN_RE.pattern == r"(?:" + _CORE + r")"


@pytest.mark.parametrize(
    "raw,expected",
    [
        # §5.2 表格前三行，逐字照抄
        (
            "三、第一段：2025年，我国文化及相关产业实现营业收入208254亿元。",
            "三、2025年，我国文化及相关产业实现营业收入208254亿元。",
        ),
        (
            "…落实河长制与长江十年禁渔常态化巡查。第二段：严格执行林长制。",
            "…落实河长制与长江十年禁渔常态化巡查。严格执行林长制。",
        ),
        (
            "第一段：依托学习强国等平台，推动红色资源数字化展示。第二段：",
            "依托学习强国等平台，推动红色资源数字化展示。",
        ),
        # 全角半角冒号都算；空格也算；只删 token 本身，其余字节不动
        ("第九条 : 适用范围如下。", " 适用范围如下。"),
        ("第十段：本段内容较多。", "本段内容较多。"),
        # 判据层是纯删除：只剩短标题也照删（门槛属策略层，不在这里）
        ("第一段：标题", "标题"),
        ("第三段：", ""),
    ],
)
def test_strip_examples(raw, expected):
    assert strip_outline_markers(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "第一段没有冒号，不算。",  # §4.5：不带冒号
        "第一部分 / 第一章 / 第一节都不算。",  # §4.5：不在 [段条]
        "这一段讲的是第三段落的意思。",  # 「第三段」后无冒号
    ],
)
def test_boundaries_not_touched(raw):
    assert strip_outline_markers(raw) == raw


def test_span_union_identity_ac09():
    """AC-09：删除区间必须恰好等于命中区间的并集 —— 逐段回填能逐字节复原原文。"""
    text = (
        "三、第一段：2025年，我国文化及相关产业实现营业收入208254亿元。"
        "第二段 : 严格执行林长制。第三段：落实河长制。"
        "这里提一句第二段但不带冒号。"
    )
    spans = [m.span() for m in OUTLINE_MARKER_SPAN_RE.finditer(text)]
    assert len(spans) == 3

    # 1) 按定义回填：命中片段 + 未删片段 ⇒ 逐字节等于原文
    pieces: list[str] = []
    last = 0
    for start, end in spans:
        pieces.append(text[last:start])
        pieces.append(text[start:end])
        last = end
    pieces.append(text[last:])
    assert "".join(pieces) == text

    # 2) 实现结果 == 「只删命中片段」的拼接
    expected = "".join(
        [text[: spans[0][0]]]
        + [text[spans[i][1] : spans[i + 1][0]] for i in range(len(spans) - 1)]
        + [text[spans[-1][1] :]]
    )
    assert strip_outline_markers(text) == expected


def test_empty_field_is_kept_instead_of_blanked():
    """策略层：某字段删完只剩空白 ⇒ 保留原样（不制造空字段，让门禁 fail 得响）。"""
    item = {"kind": "pptx", "blocks": [{"slide_kind": "content", "title": "第一段："}]}
    out, removed = normalize_item_text(item)
    assert out["blocks"][0]["title"] == "第一段："
    assert removed == 0


def test_short_but_nonempty_field_is_cleaned():
    """2 个字的标题也要删干净 —— 一开始把门槛设在 4 字，实测直接出错。"""
    item = {"kind": "pptx", "blocks": [{"slide_kind": "content", "title": "第一段：标题"}]}
    out, removed = normalize_item_text(item)
    assert out["blocks"][0]["title"] == "标题"
    assert removed == 1


def test_material_exemption_same_source():
    """§4.4：材料正文里原样出现的 token 不删；未出现的照删。"""
    raw = "第一条：本章适用于长江流域。第二条：禁止非法采砂。"
    materials = "……第一条：本章适用于长江流域。……"
    out = strip_outline_markers(raw, materials_text=materials)
    # 「第一条：」在材料里原样出现 ⇒ 保留；「第二条：」不在 ⇒ 删
    assert out == "第一条：本章适用于长江流域。禁止非法采砂。"
    # 没有材料 ⇒ 两处都删
    assert strip_outline_markers(raw) == "本章适用于长江流域。禁止非法采砂。"
    # 计数同源
    assert count_outline_markers(raw, materials_text=materials) == 1
    assert count_outline_markers(raw) == 2


def test_normalize_item_text_shape():
    item = {
        "id": "第一段：id 不该被我改",
        "type": "bullet",
        "title": "第一段：这是标题",
        "body": ["第一段：正文一。", {"text": "第二段：正文二。"}],
        "source_refs": ["第一段：ref 保留"],
        "level": 1,
    }
    out, removed = normalize_item_text(item)
    assert removed == 3
    assert out["title"] == "这是标题"
    assert out["body"][0] == "正文一。"
    assert out["body"][1]["text"] == "正文二。"
    # 结构键原样
    assert out["id"] == item["id"]
    assert out["source_refs"] == item["source_refs"]
    assert out["level"] == 1
    # 入参不被改
    assert item["title"] == "第一段：这是标题"


def test_normalize_item_text_materials_passthrough():
    item = {"body": ["第一条：引用法条原文。"]}
    out, removed = normalize_item_text(item, materials_text="第一条：引用法条原文。")
    assert removed == 0
    assert out["body"][0] == "第一条：引用法条原文。"


def test_regex_not_recompiled_elsewhere():
    """AC-07 的前半：判据字面量在本模块只出现一次（门禁侧另由 AC-07 断言 `is`）。"""
    import bonsai_office.textquality.scaffold as mod

    src = open(mod.__file__, encoding="utf-8").read()
    assert src.count(_CORE) == 1
    assert isinstance(OUTLINE_MARKER_RE, re.Pattern)
