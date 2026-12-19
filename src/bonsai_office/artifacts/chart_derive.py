"""把「类目」从**材料表头**里取出来 —— 只做提取，不编造。

## 现场（真实，2026-11-14）

内置示例「把材料里的各季度营业收入做成一张柱状对比图」：
主模型给出的 JSON **没有 `categories`**（同一提示词在不带数字表时会给出），
于是渲染器按 R-60/A2 如实留空 ⇒ 图上三根柱子没有横轴标签，
而 `chart_data_points` 只数数据点 ⇒ 判 **pass**，界面显示「已交付」。

全量 199 里 **95/108** 份图表是这种「无标签」形态 —— 不是偶发。

材料本身写着表头：

    项目,一季度,二季度,三季度
    营业收入（万元）,2860,3120,3475

列名就是类目，系列名就是行名。**这不是编造，是照抄**。

## 判据（宁可放弃，不可编造）

只在下列条件**全部**满足时才补：

1. 图本来**没有**任何类目（有就不动，一个字符也不改）；
2. 材料里能解析出一张 **≥2 行 × ≥3 列** 的表，且**表头（首行除首列）没有数字**
   —— 有数字的表头不是类目（是数据），不能当标签；
3. 每个系列都能在表里**按行名对上**（完全相等或互相包含）；
4. 表头宽度与系列数据点数**一致**。

任何一条不满足 ⇒ 返回 `None`，保持原样（图上仍会如实写「类目缺失」）。
**部分匹配也不补**：半个横轴比没有横轴更容易误读。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable, Sequence

__all__ = ["derive_categories", "derive_categories_from_materials"]

#: 候选分隔符（先试更"硬"的，再试全角/顿号）
_DELIMITERS: tuple[str, ...] = ("\t", ",", "|", "、", "，")

_DIGIT_RE = re.compile(r"\d")

#: 单位/括号噪声：`营业收入（万元）` 与 `营业收入` 视为同一行
_PAREN_RE = re.compile(r"[（(][^）)]*[）)]")
_SPACE_RE = re.compile(r"[\s\u3000]+")


def _normalize(label: str) -> str:
    text = _PAREN_RE.sub("", str(label or ""))
    text = _SPACE_RE.sub("", text)
    return text.strip("：:;； ")


def _rows_from_text(text: str) -> list[list[str]] | None:
    """把材料解析成**等宽**表格；解析不出返回 `None`。

    只接受「≥2 行、每行 ≥3 格、宽度一致」的形态 —— 散文、两列流水账、
    `指标: 值` 这种纵向列表都不算表。
    """
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    for delimiter in _DELIMITERS:
        rows = [[cell.strip() for cell in line.split(delimiter)] for line in lines]
        widths = {len(row) for row in rows}
        if len(widths) == 1 and widths.pop() >= 3:
            return rows
    return None


def _looks_like_header(row: Sequence[str]) -> bool:
    """表头判据：首列是标签，其余列**不含数字**（含数字的是数据行）。"""
    if len(row) < 3:
        return False
    if not row[0].strip():
        return False
    return not any(_DIGIT_RE.search(cell) for cell in row[1:])


def derive_categories(
    series_names: Sequence[str],
    points: int,
    *,
    tables: Iterable[str],
) -> tuple[str, ...] | None:
    """从若干份材料文本里找出与系列一一对应的类目；找不到返回 `None`。"""
    if points < 2 or not series_names:
        return None
    wanted = [_normalize(name) for name in series_names]
    if any(not name for name in wanted):
        return None

    for text in tables:
        rows = _rows_from_text(text)
        if rows is None:
            continue
        header = rows[0]
        if not _looks_like_header(header):
            continue
        body = rows[1:]
        labels = [_normalize(row[0]) for row in body]
        picked: list[list[str]] = []
        for name in wanted:
            match = [index for index, label in enumerate(labels) if label == name]
            if not match:
                match = [
                    index
                    for index, label in enumerate(labels)
                    if label and (label in name or name in label)
                ]
            if len(match) != 1:
                picked = []
                break
            picked.append(body[match[0]])
        if not picked:
            continue
        width = len(picked[0]) - 1
        if width < 2 or any(len(row) - 1 != width for row in picked):
            continue
        if width != points:
            continue
        categories = tuple(cell.strip() for cell in header[1 : 1 + width])
        if any(not cell for cell in categories):
            continue
        return categories
    return None


def derive_categories_from_materials(
    chart: Any,
    *,
    materials_dir: str | Path | None = None,
    materials_texts: Sequence[str] = (),
) -> tuple[str, ...] | None:
    """给一张**没有类目**的图，从材料表头补出类目（补不出返回 `None`）。

    `materials_dir` / `materials_texts` 二选一；两者都给时先看文本列表。
    """
    categories = tuple(getattr(chart, "categories", None) or ())
    if categories:
        return None  # 已有类目：一个字符都不动（R-32 防过度收紧）
    series = getattr(chart, "series", None) or ()
    names = [str(getattr(one, "name", "") or "") for one in series]
    counts = [len(getattr(one, "values", None) or ()) for one in series]
    if not counts:
        return None
    points = min(counts)
    if any(count != points for count in counts):
        return None

    texts: list[str] = [text for text in materials_texts if text]
    if materials_dir is not None:
        root = Path(materials_dir)
        if root.is_dir():
            for path in sorted(root.iterdir()):
                if not path.is_file():
                    continue
                try:
                    texts.append(path.read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    continue
    if not texts:
        return None
    return derive_categories(names, points, tables=texts)
