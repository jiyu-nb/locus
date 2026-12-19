"""图表类目：材料表头能对上的，就照抄；对不上的，一个也不补。

## 为什么要这条测试

`chart_data_points` 只数数据点，所以「三根没有横轴标签的柱子」也能判 pass、
界面显示「已交付」。示例里那张图就是这样 —— 读者看不出哪根是哪季度。
全量 199 里 **95/108** 份图表是这种形态。

补类目的唯一依据是**材料自己的表头**（列名），不是模型的想象力，也不是
`1/2/3` 这类序号。因此本文件守两件事：

1. **能对上就补**（`营业收入（万元）` 对上同名行，列名原样作为类目）；
2. **对不上就不补**（宽度不符、表头含数字、行名匹配不上 ⇒ `None`），
   宁可让图上继续写「类目缺失」，也不给出半个横轴。
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from bonsai_office.artifacts.chart_derive import (
    derive_categories,
    derive_categories_from_materials,
)

CSV = """项目,一季度,二季度,三季度
营业收入（万元）,2860,3120,3475
线上渠道（万元）,1120,1385,1602
"""


@dataclass
class _Series:
    name: str
    values: tuple[float, ...]


@dataclass
class _Chart:
    series: tuple[_Series, ...]
    categories: tuple[str, ...] = ()


def test_header_becomes_categories() -> None:
    assert derive_categories(["营业收入（万元）"], 3, tables=[CSV]) == (
        "一季度",
        "二季度",
        "三季度",
    )


def test_unit_in_series_name_is_ignored_when_matching() -> None:
    assert derive_categories(["营业收入"], 3, tables=[CSV]) == (
        "一季度",
        "二季度",
        "三季度",
    )


def test_width_mismatch_gives_up() -> None:
    """点数与表头宽度不一致 ⇒ 不补（半个横轴比没有更容易误读）。"""
    assert derive_categories(["营业收入（万元）"], 4, tables=[CSV]) is None


def test_unknown_series_gives_up() -> None:
    assert derive_categories(["净利润"], 3, tables=[CSV]) is None


def test_numeric_header_is_not_categories() -> None:
    """表头带数字 ⇒ 那是数据不是标签，不能当类目。"""
    text = "项目,2020,2021,2022\n营业收入,10,20,30\n"
    assert derive_categories(["营业收入"], 3, tables=[text]) is None


def test_prose_material_gives_up() -> None:
    text = "本季度营业收入 2860 万元，较上季度增长。\n二季度 3120 万元。\n"
    assert derive_categories(["营业收入"], 3, tables=[text]) is None


def test_two_column_list_gives_up() -> None:
    text = "指标:值\n营业收入:2860\n"
    assert derive_categories(["营业收入"], 1, tables=[text]) is None


def test_chart_with_categories_is_never_touched() -> None:
    chart = _Chart(
        series=(_Series("营业收入（万元）", (2860.0, 3120.0, 3475.0)),),
        categories=("一季度", "二季度", "三季度"),
    )
    assert derive_categories_from_materials(chart, materials_texts=[CSV]) is None


def test_chart_without_categories_is_filled() -> None:
    chart = _Chart(series=(_Series("营业收入（万元）", (2860.0, 3120.0, 3475.0)),))
    assert derive_categories_from_materials(chart, materials_texts=[CSV]) == (
        "一季度",
        "二季度",
        "三季度",
    )


def test_multi_series_must_all_match_rows() -> None:
    two = _Chart(
        series=(
            _Series("营业收入（万元）", (2860.0, 3120.0, 3475.0)),
            _Series("线上渠道（万元）", (1120.0, 1385.0, 1602.0)),
        )
    )
    assert derive_categories_from_materials(two, materials_texts=[CSV]) == (
        "一季度",
        "二季度",
        "三季度",
    )
    missing_one = _Chart(
        series=(
            _Series("营业收入（万元）", (2860.0, 3120.0, 3475.0)),
            _Series("净利润（万元）", (100.0, 200.0, 300.0)),
        )
    )
    assert derive_categories_from_materials(missing_one, materials_texts=[CSV]) is None


def test_ragged_series_lengths_give_up() -> None:
    chart = _Chart(
        series=(
            _Series("营业收入（万元）", (2860.0, 3120.0, 3475.0)),
            _Series("线上渠道（万元）", (1120.0, 1385.0)),
        )
    )
    assert derive_categories_from_materials(chart, materials_texts=[CSV]) is None


def test_materials_dir_is_read() -> None:
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "经营数据.csv").write_text(CSV, encoding="utf-8")
        chart = _Chart(series=(_Series("营业收入（万元）", (2860.0, 3120.0, 3475.0)),))
        assert derive_categories_from_materials(chart, materials_dir=tmp) == (
            "一季度",
            "二季度",
            "三季度",
        )
