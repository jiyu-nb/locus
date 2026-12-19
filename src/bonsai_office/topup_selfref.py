"""生成侧确定性清洗：把**自指元话语**从句子里摘掉（不是判 fail，是真清掉）。

## 为什么必须做这一步（而不是只让门禁判 fail）

全量实测（`/data/selfref-arm/final199`）：只加门禁判据 ⇒ 37/41/72 三条可交付
被判 fail。**门禁判得对**（用户真能看到「本报告数据取自材料文件m.txt」），
但产品交付少三条；而这两类元话语都是**句子级**的，可以在生成后确定性地删掉。

## 为什么放在 topup **之前**

实测 041 的「六、数据统计与来源说明」= 107 字，其中两句是元话语（约 63 字）。
若先删再判短，`topup` 会用**真内容**补到 ≥120；
若先 topup 再删，删完就掉到 44 字 ⇒ `content_amount` fail（就是 `final199` 里
idx 72 的反向死循环）。⇒ 顺序必须是 **先清洗、后补写**。

## 删什么、不删什么

只删**命中自指判据的那一句**（按 `。！？` 切句，保留其余）。同一段里既有可能
是元话语、也有正常内容（041 实测第 2/3 句是真内容），**不许整段丢**。

⚠️ 清洗必须**幂等**：删过的文本再跑一次不能继续变短（否则两遍流程会互相蚕食）。

⑤「报告自指」（`本报告的数据取自《X》`）**不删句，只改主语** ⇒ `数据来源于《X》`。
理由见 `textquality/self_reference.py` 的 ⑤ 条目与 `DELETEABLE_NAMES`。
"""
from __future__ import annotations

import copy
from collections.abc import Mapping

from bonsai_office.textquality import (
    looks_like_self_reference,
    rewrite_report_subject,
    split_sentences,
)

__all__ = ["strip_self_reference", "strip_text"]

#: 结构键：内容是这些键的值，改写会破坏契约。
_STRUCTURAL_KEYS = frozenset({
    "type", "kind", "slide_kind", "level", "checklist_item_id", "id", "source_refs",
})


def strip_text(text: str) -> tuple[str, int]:
    """清洗一段文本，返回 `(新文本, 删掉的句数)`。

    两步，顺序固定：

    1. **删句**：命中 ①–④（文件名 / 作业过程 / 缺口推断 / 写作指令）的整句删掉；
    2. **改写主语**：⑤「本报告的数据取自《X》」→「数据来源于《X》」。
       ⑤ 的句子承载**规范出处**，整句删会把「数据来源」一节掏空
       （实测 idx 91 删后 96 字 ⇒ 跌破 120），所以只去掉「本报告」这个主语。

    ⚠️ 删句后**再**改写：先删掉的句子里也可能有 ⑤，反过来先改也会被删掉，
    结果一样，但先删少做无用的改写。
    """
    if not text:
        return text, 0
    kept: list[str] = []
    dropped = 0
    if looks_like_self_reference(text):
        for sentence in split_sentences(text):
            if looks_like_self_reference(sentence):
                dropped += 1
                continue
            kept.append(sentence)
        if not dropped:
            # 命中但切不出句（例如整段没有句末标点）⇒ 整段丢。
            return "", 1
        text = "".join(kept).strip()
    text, _rewritten = rewrite_report_subject(text)
    return text, dropped


def strip_self_reference(item: Mapping) -> tuple[dict, int]:
    """返回 `(清洗后的深拷贝, 删除句数)`。**不改入参。**

    只对**正文字符串叶子**动手；`type`/`id` 等结构键原样保留。
    0 命中时返回的拷贝与原值相等（可安全当作「无变化」判据）。
    """
    total = 0

    def walk(node):
        nonlocal total
        if isinstance(node, str):
            new, dropped = strip_text(node)
            total += dropped
            return new
        if isinstance(node, list):
            return [walk(x) for x in node]
        if isinstance(node, Mapping):
            return {k: (v if k in _STRUCTURAL_KEYS else walk(v)) for k, v in node.items()}
        return node

    return walk(copy.deepcopy(dict(item))), total
