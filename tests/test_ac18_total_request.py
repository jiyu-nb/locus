"""SPEC 007 AC-18 生成侧：请求含「加总」时给 `total_row_spec` 加一条「没有就别声明」。

## 为什么钉这条
真实池 199 条里，`把各项金额加总` 一族 8 条（docx 5 / pptx 3）在 `da88a15`
上只有 1 条可交付（idx 46）。可复现的死因不是内容不够，而是模型在**没有
数值列**的表格上硬填 `total_row_spec`：idx 23 / 87 的 `addends` 指向名称列
（"指标名称" / "指标"），idx 72 的 `addends` 含合计列自身（第 2 列）
⇒ `arithmetic` 判「声明与产物不符」⇒ exit 1。门禁是对的，缺的是
「先判断能不能加；不能加就别声明、别编造」。

## 为什么只在「加总」请求上追加
其余 191 条请求的提示词必须**逐字节不变** —— 2B 模型对提示词长度敏感，
首版新开 4 段小节时 idx 72 两次返回空 items（buildable 190→189，破 AC-4）。
"""
from __future__ import annotations

from bonsai_office.model.prompt import render_prompt

TOTAL_DOCX = "根据这份材料写一份情况报告，最后加一节合计，把各项金额加总。"
TOTAL_PPTX = "把这份材料做成汇报演示，最后一页加一页合计，把各项金额加总。"
PLAIN_DOCX = "把这份材料整理成一份正式报告，分节写，数字要能溯源到材料。"
MARK = "本次请求要求「合计 / 加总」"


def test_plain_request_has_no_total_clause() -> None:
    """不含「加总」的 docx 请求：不得出现这条追加说明（191 条零行为变化）。"""
    prompt = render_prompt(PLAIN_DOCX, kind_hint="docx")
    assert MARK not in prompt
    assert "材料未提供各项金额，无法加总" not in prompt


def test_total_docx_request_appends_clause_after_spec_sentence() -> None:
    prompt = render_prompt(TOTAL_DOCX, kind_hint="docx")
    assert MARK in prompt
    at_spec = prompt.index("表格若含合计列")
    at_clause = prompt.index(MARK)
    assert at_spec < at_clause
    assert "total_row_spec" in prompt


def test_total_pptx_request_also_appends() -> None:
    prompt = render_prompt(TOTAL_PPTX, kind_hint="pptx")
    assert MARK in prompt
    assert "最后一页" in prompt


def test_clause_names_the_no_fabrication_and_declaration_requirements() -> None:
    prompt = render_prompt(TOTAL_DOCX, kind_hint="docx")
    assert "没有就不要给 `total_row_spec`" in prompt
    assert "不要编造合计数字" in prompt
    assert "材料未提供各项金额，无法加总" in prompt
