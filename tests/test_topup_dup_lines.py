"""补写时**完全重复的要点**必须先去掉（否则 R-404 会整批回滚，4 个短页全白补）。

## 缺陷（2026-11-04，idx 60 实测）

`apply_topup` 给 4 个短页补写后，`repeated_slide` 报「第2页内 **完全重复** 2 段
（归一化后 25 字 ≥ 20）」⇒ `_status_regressed` 判退化 ⇒ **整批回滚**：

```
定向补写 短页 4 → fixed 0 / reverted 4 / still_short 0
```

4 个短页全被退回，产物仍是 3 页短。⇒ 一句重复让整轮补写白费。

修法：写之前去掉完全一致的要点（归一化空白后），保留首次出现；不改写任何字。
"""
from __future__ import annotations

from bonsai_office.topup import _DUP_LINE_MIN, _drop_exact_duplicate_lines, fit_bullets


def test_exact_duplicate_lines_are_dropped() -> None:
    line = "全市法院全年受理知识产权案件一千二百余件，同比上升百分之十八。"
    kept, dropped = _drop_exact_duplicate_lines([line, line, "另一条完全不同的要点，讲的是跨区域司法协作机制的建立。"])
    assert len(kept) == 2
    assert dropped == 1


def test_whitespace_differences_still_count_as_duplicate() -> None:
    a = "全市法院全年受理知识产权案件一千二百余件，同比上升百分之十八。"
    b = "全市法院全年受理知识产权案件一千二百余件， 同比上升百分之十八。"
    kept, dropped = _drop_exact_duplicate_lines([a, b])
    assert (len(kept), dropped) == (1, 1)


def test_short_phrases_are_not_deduped() -> None:
    """短于阈值的短语重复是正常行文，不参与去重。"""
    kept, dropped = _drop_exact_duplicate_lines(["同比增长", "同比增长"])
    assert (len(kept), dropped) == (2, 0)
    assert _DUP_LINE_MIN >= 20


def test_fit_bullets_reports_the_dedup_in_its_note() -> None:
    line = "全市法院全年受理知识产权案件一千二百余件，同比上升百分之十八。"
    _picked, total, note = fit_bullets([line, line], 40, 210)
    assert "去掉 1 条完全重复" in note
