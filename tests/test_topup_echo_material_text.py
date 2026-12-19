"""补写回声判据：`材料原文` 必须区分「抄小标题」与「正常指代」。

## 为什么要有这组（实测 KI-5，idx 041）

idx 041 的补写产出 284 字、内容全部可溯源（法通网上线时间、1800 余部法规、
187 国 1500 余篇、戴纪发言），只因为首句是

    本节正文需严格依据材料原文进行撰写。

就命中了旧判据 `"材料原文" in text` ⇒ 整段被判"抄提示词"拒掉 ⇒ 该节永远补不动。
正文里的 `材料原文` 是**动词宾语**（依据材料原文撰写），不是复述结构标题。

反向也必须成立：真抄小标题（独占一行）必须继续拦 —— 否则这个豁免
会让「把提示词结构抄进产物」的门彻底失守。
"""
from __future__ import annotations

import pytest

from bonsai_office.topup import looks_like_prompt_echo


@pytest.mark.parametrize(
    "text",
    [
        "本节正文需严格依据材料原文进行撰写。材料中明确列出了“法通”网上线时间。",
        "依据材料原文，2024 年全国供应链促进指数为 0.66。",
        "材料原文里提到了三次座谈会，分别在 3 月、7 月和 11 月举行。",
    ],
)
def test_material_text_as_object_is_not_echo(text: str) -> None:
    """`材料原文` 作宾语时是正常行文，必须放行。"""
    assert looks_like_prompt_echo(text) == "", f"误杀：{text[:40]!r}"


@pytest.mark.parametrize(
    "text",
    ["材料原文：", "  材料原文：  ", "材料原文", "材料原文\n第二段的内容在这"],
)
def test_copied_heading_is_still_echo(text: str) -> None:
    """模型抄提示词的小标题（独占一行）仍然必须拦。"""
    assert looks_like_prompt_echo(text) == "材料原文", f"漏放：{text!r}"


@pytest.mark.parametrize(
    "text,marker",
    [
        ("请写三段话，每段七十字", "请写"),
        ("本节标题：产业特征与图谱绘制", "本节标题"),
        ("本节已有正文：……", "本节已有正文"),
        ("这一节过不了门禁", "门禁"),
        ("按版式要求写", "版式"),
    ],
)
def test_other_markers_unchanged(text: str, marker: str) -> None:
    """其余元语言词的判据不许被这次改动影响（逐词锁定）。"""
    assert looks_like_prompt_echo(text) == marker
