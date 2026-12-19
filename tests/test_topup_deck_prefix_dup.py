"""deck 补写：开头 20 字相同的两条要点必须去掉一条（折行后会被门禁读成重复段）。

## 缺陷（2026-11-04，idx 60 实测）

补写给同一页选了两条要点，**整段并不相同**，但开头 38 字一模一样：

```
A 灵山县陆屋、旧州、沙坪三镇共规划建设13个集中安置点，累计安置1498户6156人，所有安置房已交付。
B 灵山县陆屋、旧州、沙坪三镇共规划建设13个集中安置点，累计安置1498户6156人。所有安置房已交付，统计口径…
```

`pptx_writer._wrap_runs()` 按显示宽度把每条要点折成多个 `<a:p>`，而
`repeated_slide` 的页内判据读的是**折行后的每一段** ⇒ 出现两段完全一样的
「灵山县陆屋…1498户6156人」⇒ 判 fail ⇒ R-404 整批回滚（4 页白补）。

docx 没有折行，门禁比的是整段相等，所以**这条判据只能用于 deck**。
"""
from __future__ import annotations

from bonsai_office.topup import _DUP_LINE_MIN, _drop_prefix_duplicate_lines

_A = ("灵山县陆屋、旧州、沙坪三镇共规划建设13个集中安置点，"
      "累计安置1498户6156人，所有安置房已交付。")
_B = ("灵山县陆屋、旧州、沙坪三镇共规划建设13个集中安置点，"
      "累计安置1498户6156人。所有安置房已交付，统计口径严格遵循材料原文所述事件。")


def test_same_opening_is_dropped_to_one() -> None:
    kept, dropped = _drop_prefix_duplicate_lines([_A, _B], [])
    assert dropped == 1
    assert kept == [_A]          # 保留首次出现（次序即模型给的次序）


def test_existing_bullet_also_blocks_a_new_line_with_same_opening() -> None:
    kept, dropped = _drop_prefix_duplicate_lines([_B], [_A])
    assert (kept, dropped) == ([], 1)


def test_different_openings_are_kept() -> None:
    other = "船闸从65米深的地基里长起来，2026年9月16日正式通航，货物从此直下北部湾。"
    kept, dropped = _drop_prefix_duplicate_lines([_A, other], [])
    assert dropped == 0 and kept == [_A, other]


def test_punctuation_difference_in_opening_still_counts() -> None:
    """归一化（去标点）后开头相同即可 —— 折行也不会把标点差异带进重复判定。"""
    variant = _A.replace("，", "、")
    kept, dropped = _drop_prefix_duplicate_lines([_A, variant], [])
    assert dropped == 1 and kept == [_A]


def test_short_lines_are_never_flagged() -> None:
    kept, dropped = _drop_prefix_duplicate_lines(["所有安置房已交付。", "所有安置房已交付。"], [])
    assert dropped == 0 and len(kept) == 2
    assert _DUP_LINE_MIN == 20
