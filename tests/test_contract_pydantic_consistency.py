"""契约 JSON Schema ↔ pydantic 模型的一致性（★R-342）。

## 为什么需要这个文件

审查最重的指控是「测试对象与实验对象不同」。本轮我在排查 xgrammar 版本差异时，
顺手发现**另一处同类不一致**，而且它一直没被任何测试发现：

| 对象 | 可选字段 `source_refs` 的声明 |
|---|---|
| **契约文件** `specs/001-office-agent/contracts/model-output.schema.json` | `{"type": "array"}` —— **不许 null** |
| **pydantic 模型** `ParagraphBlock.source_refs: list[str] \\| None = None` | `anyOf: [array, null]` —— **允许 null** |
| **金标签**（2486 训练 + 199 留出） | **确实写了 `"source_refs": null`** |
| **xgrammar 编译出的文法**（由契约编译） | **屏蔽 ` null`** |

⇒ 训练目标是「写 null」，解码约束是「不许写 null」。**这是训练/评测不一致。**

## 实测边界（必须写清）

- 全库 **16 处** null 能力不一致（15 个字段 + `ChartSeries` 在契约里被内联而非缺失）。
- 模型真实输出 **395 条 dump 里 0 个 `null`** ⇒ 模型已经适配成「省字段」，
  所以这是**潜在缺陷，不是当前生成失败的原因**。
- **与 xgrammar 版本无关**：0.1.18 与 0.2.8 的拒绝下标完全相同
  （docx 257/277/248、pptx 104/111/104、xlsx 152/111/121）。

## 本文件钉住什么

1. **不一致集合必须恰好是已知的 15 个字段** —— 多了或少了都要人来看。
2. **金标签里确实有 null** —— 这是特征化测试；将来若把数据归一化，它会 XPASS 提醒更新。

⇒ 这两个测试的作用不是"证明没问题"，而是**让缺陷不能被悄悄扩大或悄悄消失**。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from bonsai_office.model import schema as S

REPO = Path(__file__).resolve().parent.parent
CONTRACT = REPO / "specs/001-office-agent/contracts/model-output.schema.json"

#: 已知的 15 处「pydantic 允许 null、契约不允许」的字段。
#:
#: ★修好任何一处，都要把对应项从这里删掉 —— 测试会因此变红，提醒你更新。
KNOWN_NULL_DIVERGENCE = {
    ("ChartBlock", "title"),
    ("ChartBlock", "categories"),
    ("ParagraphBlock", "source_refs"),
    ("SlideBlock", "bullets"),
    ("SlideBlock", "paragraph"),
    ("SlideBlock", "table"),
    ("SlideBlock", "chart"),
    ("SlideBlock", "speaker_notes"),
    ("TableBlock", "caption"),
    ("TableBlock", "total_row_spec"),
    ("TotalRowSpec", "total_row_index"),
    ("TotalRowSpec", "unit"),
    ("TotalRowSpec", "aggregation"),
    ("TotalRowSpec", "numerator_column_index"),
    ("TotalRowSpec", "denominator_column_index"),
}


def _nullable(node: dict) -> bool:
    if node.get("type") == "null":
        return True
    if isinstance(node.get("type"), list) and "null" in node["type"]:
        return True
    for key in ("anyOf", "oneOf"):
        if any(br.get("type") == "null" for br in node.get(key) or []):
            return True
    return False


def _divergence() -> set[tuple[str, str]]:
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    pyd = S.ModelOutput.model_json_schema()
    out: set[tuple[str, str]] = set()
    for defname, pdef in (pyd.get("$defs") or {}).items():
        cdef = (contract.get("$defs") or {}).get(defname)
        if not cdef:
            continue
        for prop, pnode in (pdef.get("properties") or {}).items():
            cnode = (cdef.get("properties") or {}).get(prop)
            if cnode is None:
                continue
            if _nullable(pnode) and not _nullable(cnode):
                out.add((defname, prop))
    return out


def test_null_divergence_is_exactly_the_known_set():
    got = _divergence()
    new = got - KNOWN_NULL_DIVERGENCE
    gone = KNOWN_NULL_DIVERGENCE - got
    assert not new, (
        f"出现**新的** null 能力不一致：{sorted(new)}。\n"
        "契约与 pydantic 又漂移了 —— 要么补契约，要么改模型，不要只更新这个集合。")
    assert not gone, (
        f"这些字段已不再不一致：{sorted(gone)}。\n"
        f"若是有意修复，请从 KNOWN_NULL_DIVERGENCE 里删掉它们；"
        f"若是被误改，请回滚。当前不一致 {len(got)} 处。")


def test_contract_declares_no_null_at_all():
    """契约文件目前**一处 null 都没有** —— 这是上表 15 处不一致的根源。"""
    text = CONTRACT.read_text(encoding="utf-8")
    assert text.count('"null"') == 0, (
        "契约里出现了 null 声明；若是有意修复 R-342，请同步更新本测试与已知集合")


def test_pydantic_allows_null_for_optional_fields():
    """pydantic 侧允许 null（16 处）—— 与契约的严格性相反。"""
    js = json.dumps(S.ModelOutput.model_json_schema(), ensure_ascii=False)
    assert js.count('"null"') >= 10, js.count('"null"')


@pytest.mark.parametrize("val_name", ["data/val_v2.jsonl", "data/train_v2.jsonl"])
def test_gold_labels_contain_nulls_forbidden_by_contract(val_name: str):
    """★特征化：金标签里确实有 `null`，而契约/文法不许 null。

    数据一旦归一化（把 `"x": null` 删掉），这个测试会 XPASS —— 那时应删掉它，
    并把 KNOWN_NULL_DIVERGENCE 一起清理。
    """
    p = REPO / val_name
    if not p.is_file():
        pytest.skip(f"无 {val_name}")
    rows = 0
    with_null = 0
    fields: dict[str, int] = {}
    with p.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            rows += 1
            gen = r.get("generation")
            if isinstance(gen, str):
                try:
                    gen = json.loads(gen)
                except json.JSONDecodeError:
                    continue
            if gen is None:
                continue
            text = json.dumps(gen, ensure_ascii=False)
            if ": null" in text:
                with_null += 1
                for k in ("source_refs", "speaker_notes", "caption", "total_row_spec",
                          "table", "chart", "paragraph", "categories", "title"):
                    if f'"{k}": null' in text:
                        fields[k] = fields.get(k, 0) + 1
    if with_null == 0:
        pytest.xfail("金标签已无 null（数据已归一化）—— 请清理本测试与已知集合")
    assert with_null > 0
    print(f"\n{val_name}: {with_null}/{rows} 条含 null；按字段 {fields}")
