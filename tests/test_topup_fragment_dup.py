"""补写去重必须与门禁 `intra_section_duplicates` 的 ① 条同一条判据。

## 这一版修的是什么（2026-11-04，我自己上一版的回归）

上一版我按"共享 ≥20 字**连续片段**"剔除候选行（`_shares_fragment`），
依据是 idx 60 的门禁命中「第2页内 完全重复 2 段（归一化后 25 字 ≥ 20）」。
**读错了**：`intra_section_duplicates` 的第 ① 条比的是**整个字段**归一化后相等，
不是"任意 20 字窗口相同"。按片段判的代价实测是 **docx deliverable 20 → 9**
（11 条 docx 因公文套语所在的整条新内容被删而内容不足）。

⇒ 判据恢复成门禁那一条：整段归一化（去非字母数字 + 小写）后相等且 ≥20 字。
"""
from __future__ import annotations

from bonsai_office.topup import (
    _DUP_LINE_MIN,
    _drop_exact_duplicate_lines,
    _drop_identical_to_existing,
    _dup_normalize,
)

_SECTION = [
    "全市法院全年受理知识产权案件一千二百余件，同比上升百分之十八。",
    "技术调查官参与庭审，为重点技术事实查明提供专业支撑。",
]


def test_normalization_matches_the_gate() -> None:
    """去非字母数字 + 小写 —— 与 `gates/repetition._normalize_for_duplicate` 一致。"""
    assert _dup_normalize("…不到位。") == _dup_normalize("不到位")
    assert _dup_normalize("ABC 12.3%") == "abc123"


def test_whole_field_identical_is_dropped() -> None:
    candidate = "…全市法院全年受理知识产权案件一千二百余件，同比上升百分之十八。"
    kept, dropped = _drop_identical_to_existing([candidate], _SECTION)
    assert (kept, dropped) == ([], 1)


def test_shared_short_phrase_is_not_dropped() -> None:
    """公文套语（<20 字归一化）不算重复 —— 这正是上一版误杀 11 条 docx 的原因。"""
    candidate = "同比增长方面，跨区域协作机制覆盖多个基层法院，形成常态化联席会议制度。"
    kept, dropped = _drop_identical_to_existing([candidate], _SECTION)
    assert dropped == 0 and kept == [candidate]


def test_partial_overlap_is_kept() -> None:
    """与已有段落共享一句话但整段不同：门禁不会判重复，我们也不许删。"""
    candidate = (
        "技术调查官参与庭审，为重点技术事实查明提供专业支撑。"
        "此外还建立了跨院专家库，遇到疑难问题可跨院调用力量。"
    )
    kept, dropped = _drop_identical_to_existing([candidate], _SECTION)
    assert dropped == 0 and kept == [candidate]


def test_punctuation_differences_count_as_identical() -> None:
    candidate = "全市法院全年受理知识产权案件一千二百余件，同比上升百分之十八"
    kept, dropped = _drop_identical_to_existing([candidate], _SECTION)
    assert dropped == 1 and kept == []


def test_short_lines_never_dropped() -> None:
    short = "同比增长"
    kept, dropped = _drop_identical_to_existing([short, short], [short])
    assert dropped == 0 and kept == [short, short]
    assert _DUP_LINE_MIN == 20


def test_self_duplicate_lines_in_one_batch_are_dropped() -> None:
    line = "全市法院全年受理知识产权案件一千二百余件，同比上升百分之十八。"
    kept, dropped = _drop_exact_duplicate_lines([line, line])
    assert (len(kept), dropped) == (1, 1)
