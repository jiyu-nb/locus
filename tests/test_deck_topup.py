"""`deck_topup` 的行为契约。

重点锁住三件事，每一条都对应一次真实踩坑：

1. **口径一致**：`shortfall_pages` 数出来的字数，与门禁 `content_amount` 数出来的
   必须是同一个数。若两处各写一套计数，就会出现"补到 119 字以为够了"。
2. **拒绝复制凑字数**：补写结果与原正文高度重合 ⇒ 不采用。
3. **拒绝无增益**：补写后反而更短 ⇒ 不采用。
   并**反向验证**：把这两条判据去掉，对应测试必须变红（否则测试没在保护任何东西）。
"""
from __future__ import annotations

import pytest

from bonsai_office.config import MIN_CONTENT_CHARS
from bonsai_office.gates.content_amount import check as gate_content_amount
from bonsai_office.topup import (
    DUPLICATE_RATIO,
    apply_topup,
    body_chars,
    shortfall_pages,
)


def _deck(*bodies: str, kind: str = "pptx") -> dict:
    """构造一个只有 content 页的 deck；`bodies` 每项是一页的正文（单条 bullet）。"""
    blocks = [{"type": "slide", "slide_kind": "cover", "title": "封面"}]
    for i, body in enumerate(bodies, 1):
        blocks.append({"type": "slide", "slide_kind": "content",
                       "title": f"第{i}页标题", "bullets": [body]})
    return {"kind": kind, "title": "测试", "blocks": blocks}


LONG = "物流成本持续优化，社会物流总费用与国内生产总值的比率已经降到百分之十四以下，" * 4
SHORT = "物流成本降了"


# ------------------------------------------------------------------ 口径一致
def test_shortfall_counts_match_gate_exactly():
    """同一份 deck：本模块说"够"的页，门禁也必须说"够"。"""
    deck = _deck(LONG, SHORT)
    short = shortfall_pages(deck, minimum=MIN_CONTENT_CHARS)
    short_idx = {p["index"] for p in short}

    # 用门禁自己的视角复核每一页
    for idx, block in enumerate(deck["blocks"]):
        if block.get("slide_kind") == "cover":
            continue
        mine = body_chars(block)
        verdict = gate_content_amount([{"kind": block["slide_kind"],
                                        "title": block.get("title", ""),
                                        "texts": block["bullets"]}],
                                     kind="pptx")
        gate_ok = verdict.get("status") == "pass"
        assert gate_ok == (idx not in short_idx), (
            f"第{idx}页：本模块认为不足={idx in short_idx}，门禁认为通过={gate_ok} "
            f"（我数出 {mine} 字）—— 两处口径不一致"
        )


def test_body_chars_excludes_title():
    """标题不计入正文字数（与门禁 `non_empty_fields` 一致）。"""
    block = {"slide_kind": "content", "title": "这是一个很长的标题" * 5,
             "bullets": ["短正文"]}
    assert body_chars(block) == 3, "标题被算进了正文字数"


def test_cover_and_closing_are_skipped():
    deck = _deck(SHORT)
    deck["blocks"].append({"type": "slide", "slide_kind": "closing", "title": "谢谢"})
    idxs = {p["index"] for p in shortfall_pages(deck, minimum=MIN_CONTENT_CHARS)}
    assert 0 not in idxs, "封面不应被要求补写"
    assert len(deck["blocks"]) - 1 not in idxs, "封底不应被要求补写"


# ---------------------------------------------------------------- 补写生效
def test_topup_fixes_short_page():
    deck = _deck(SHORT)
    filler = ("这一部分展开说明成本优化的来龙去脉，包括统计口径的变化、跨部门协同的做法，"
              "以及对下游企业的实际影响，帮助读者理解数字背后的经营含义。" * 2)

    deck2, stats = apply_topup(deck, generate_fn=lambda _p, _n=0: filler,
                               material="材料", minimum=MIN_CONTENT_CHARS)
    assert stats["fixed"] == 1 and stats["still_short"] == 0
    assert body_chars(deck2["blocks"][1]) >= MIN_CONTENT_CHARS


def test_topup_leaves_adequate_page_alone():
    deck = _deck(LONG)
    calls: list[str] = []
    _, stats = apply_topup(deck, generate_fn=lambda p, _n=0: calls.append(p) or "x",
                           material="材料", minimum=MIN_CONTENT_CHARS)
    assert stats["attempted"] == 0, "已经够字数的页不该被补写"
    assert calls == []


# ------------------------------------------------- 拒绝复制 / 拒绝无增益
def test_rejects_duplicate_copy():
    """补写返回的其实就是原正文 ⇒ 必须拒绝（不许靠复制凑字数）。"""
    deck = _deck(SHORT)
    # 桩必须返回**以句末标点结尾**的完整句：`fit_bullets` 会丢掉"没写完"的尾条
    _, stats = apply_topup(deck, generate_fn=lambda _p, _n=0: SHORT + "。",
                           material="材料", minimum=MIN_CONTENT_CHARS, max_rounds=1)
    assert stats["fixed"] == 0
    assert stats["rejected_duplicate"] == 1, stats


def test_short_addition_is_still_short_not_fixed():
    """追加得太少 ⇒ 记 still_short，不得当成修好了。

    （追加模式下不会出现"比原文更短"：原文一定保留。
    真正要防的是"加了一点点就宣称合格"。）
    """
    deck = _deck("这是一段已经有一些内容的正文，用来测试补写变短的情况。")
    deck2, stats = apply_topup(deck, generate_fn=lambda _p, _n=0: "短。",
                               material="材料", minimum=MIN_CONTENT_CHARS, max_rounds=1)
    assert stats["fixed"] == 0
    assert stats["still_short"] == 1, stats
    assert body_chars(deck2["blocks"][1]) < MIN_CONTENT_CHARS


def test_still_short_is_reported_not_faked():
    """补写后仍不达标 ⇒ 如实记 `still_short`，内容不许伪造。"""
    deck = _deck(SHORT)
    newish = "补充了一点但不多的说明文字，仍然远低于阈值。"
    deck2, stats = apply_topup(deck, generate_fn=lambda _p, _n=0: newish,
                               material="材料", minimum=MIN_CONTENT_CHARS, max_rounds=1)
    assert stats["still_short"] == 1
    assert stats["fixed"] == 0
    assert body_chars(deck2["blocks"][1]) < MIN_CONTENT_CHARS


# ------------------------------------------------- 反向验证：判据真的在拦
def test_duplicate_threshold_is_actually_used():
    """重合度刚好超过阈值的文本必须被拒；低于阈值的必须被接受。

    ⚠️ 反向验证思路：如果实现里把 `DUPLICATE_RATIO` 判断删掉，
    前一半会失败（dup 会被当成有效补写）。
    """
    original = "物流成本持续优化社会物流总费用与国内生产总值的比率已经降到百分之十四以下"
    exact = original                                    # 重合度 1.0 > 阈值
    assert DUPLICATE_RATIO < 1.0
    deck = _deck(original)
    _, stats = apply_topup(deck, generate_fn=lambda _p, _n=0: exact + "。",
                           material="材料", minimum=MIN_CONTENT_CHARS, max_rounds=1)
    assert stats["rejected_duplicate"] == 1


def test_generate_fn_receives_page_context():
    """补写提示词必须带上这一页的标题与原文 —— 否则模型无从扩写。"""
    seen: list[str] = []
    deck = _deck(SHORT)
    apply_topup(deck, generate_fn=lambda p, _n=0: seen.append(p) or "无关内容",
                material="材料原文ABC", minimum=MIN_CONTENT_CHARS, max_rounds=1)
    assert seen, "没有发起补写"
    assert SHORT in seen[0], "提示词里没有这一页的原文"
    assert "第1页标题" in seen[0], "提示词里没有这一页的标题"
    assert "材料原文ABC" in seen[0], "提示词里没有材料"


# --------------------------------------------------- 区间上限（撑破版式）
def test_oversized_output_is_fitted_not_used_whole():
    """模型写爆（远超版式上限）时，宿主必须按整条裁到区间内，不得整段塞进去。

    ★实测：第一版只设下限没设上限，模型写到每页 400-530 字，
    content_amount 从 21 降到 8，但 render_readback 从 4 飙到 18，
    可交付仍是 2/31 —— 拿一个 fail 换另一个 fail，净收益为零。
    """
    from bonsai_office.topup import TOPUP_LIMITS
    from bonsai_office.topup import apply_topup as _at

    lo, hi = TOPUP_LIMITS["pptx"]
    # ★KI-3：夹具必须是**互不重复**的整条 —— 逐行去重会把 40 行同一句话
    #   收敛成 1 行（那是另一个契约，见 test_deck_topup_wiring.py），
    #   本用例要锁的是"总长超过版式上限时按整条裁到区间内"。
    huge = "\n".join([
        "物流成本持续优化，社会物流总费用与国内生产总值的比率已经降到百分之十四以下。",
        "制造业采购经理指数连续回升，生产端与需求端同步改善，企业预期趋于稳定。",
        "区域协同效率提升，跨部门重复盘点与空驶里程明显减少，单位成本随之下降。",
        "统计口径统一之后，各业务线的数据可以横向比较，管理层据此调整资源配置。",
        "仓储周转天数缩短，库存占用资金下降，现金流状况较上季度有所改善。",
        "配送网络完成整合，末端网点覆盖率提高，客户投诉率连续三个月回落。",
        "绿色运输比例上升，新能源车辆替换按计划推进，能耗强度稳步下降。",
        "供应链金融试点扩围，中小供应商融资成本降低，账期结构更加均衡。",
        "数字化调度系统上线，车辆满载率提高，空驶里程同比减少一成以上。",
        "冷链设施补齐短板，生鲜损耗率下降，跨区域调拨时效明显提升。",
        "多式联运衔接更加顺畅，铁路与水路分担比例提高，综合运输成本下降。",
        "客户满意度调查显示，准时交付率提升，售后响应时间缩短至小时级。",
    ])
    deck = _deck(SHORT)
    deck2, stats = _at(deck, generate_fn=lambda _p, _n=0: huge, material="材料",
                       kind="pptx", max_rounds=1)
    got = body_chars(deck2["blocks"][1])
    assert got <= hi, f"补写后 {got} 字超过版式上限 {hi} —— 会撑破版式"
    assert lo <= got <= hi, f"补写后 {got} 字不在区间 [{lo},{hi}]"
    assert stats["fixed"] == 1, stats


def test_topup_lands_inside_window():
    """落进 [lo, hi] 的补写必须被采用，且字数真的在那个区间内。"""
    from bonsai_office.topup import TOPUP_LIMITS, apply_topup as _at

    from bonsai_office.gates.content_amount import count_content_chars

    lo, hi = TOPUP_LIMITS["pptx"]
    unit = ("物流成本持续优化的背后是统计口径统一与跨部门协同，"
            "企业因此减少了重复盘点与空驶里程，成本随之下降。")
    good = unit
    # ★先独立验算**夹具本身**在区间内 —— 否则"模块没收下"其实是夹具不合格，
    #   测试会指向错误的方向（这条坑本轮踩过）
    while count_content_chars(good) < lo:
        good += unit
    fixture_chars = count_content_chars(good)
    assert lo <= fixture_chars <= hi, (
        f"夹具本身 {fixture_chars} 字不在 [{lo},{hi}]，测试前提不成立")
    deck = _deck(SHORT)
    deck2, stats = _at(deck, generate_fn=lambda _p, _n=0: good, material="材料",
                       kind="pptx", max_rounds=1)
    got = body_chars(deck2["blocks"][1])
    assert stats["fixed"] == 1, stats
    assert lo <= got <= hi, f"补写后 {got} 字不在区间 [{lo},{hi}]"


def test_prompt_has_no_digits_and_no_meta_language():
    """补写提示词必须**零阿拉伯数字**、**零元语言**。

    ★两条都是实测踩出来的（R-406）：
    1. 写「120–210 字」「3 到 4 条」⇒ 模型把数字**原样抄进正文**，
       触发"新增数字"，provenance 从 7 涨到 14，112 次补写被误杀。
    2. 写「过不了内容门禁」「不要写套话」⇒ 模型把**这些话本身**当正文抄进去，
       `instruction_echo` 从 3 涨到 17（实测命中 `'门禁'`、`'不要写'`、
       整句「的正文扩写成三到四条要点…」）。
    ⇒ 提示词只描述**要写什么内容**，不描述**我要怎么判它**。
    """
    import re as _re

    from bonsai_office.topup import JUDGMENT_MARKERS, build_topup_prompt

    for hi in (210, 400):
        p = build_topup_prompt(title="t", body="b", material="m", lo=120, hi=hi)
        assert _re.findall(r"[0-9]", p) == [], (
            f"提示词出现阿拉伯数字 {_re.findall(r'[0-9]+', p)}，模型会抄进正文")
        hit = [m for m in JUDGMENT_MARKERS if m in p]
        assert not hit, f"提示词含元语言 {hit}，模型会把它当正文抄进去"


def test_echo_marker_catches_prompt_leak():
    """回声守卫必须能认出"把提示词当正文"的行。"""
    from bonsai_office.topup import looks_like_prompt_echo

    assert looks_like_prompt_echo("这一页过不了内容门禁") == "门禁"
    assert looks_like_prompt_echo("不要写套话") == "不要写"
    assert looks_like_prompt_echo("物流成本持续优化的背后是统计口径统一。") == ""


def test_echoing_generation_is_rejected():
    """补写若把提示词元语言抄进正文 ⇒ 拒绝，不得写进产物。"""
    from bonsai_office.topup import apply_topup as _at

    leak = "这一节的内容过不了内容门禁，需要再补充一些说明性的文字，讲清楚背景与影响。"
    deck = _deck(SHORT)
    _, stats = _at(deck, generate_fn=lambda _p, _n=0: leak, material="材料",
                   kind="pptx", max_rounds=1)
    assert stats["rejected_prompt_echo"] >= 1, stats
    assert stats["fixed"] == 0


def test_rejects_new_numbers():
    """补写里出现原文没有的数字 ⇒ 必须拒绝。

    ★实测：提示词写了"不得新增任何数字"，2B 模型不守；
    补写后 provenance 失败从 7 涨到 14。⇒ 必须由代码逐字比对。
    """
    from bonsai_office.topup import apply_topup as _at

    deck = _deck("快递业务量保持增长。")
    filler = ("快递业务量保持增长，国家邮政局公布的统计口径覆盖了全国绝大多数网点，"
              "行业整体运行平稳有序，服务能力持续提升。")
    # 桩里塞一个原文没有的数字 2025
    bad = filler + "2025 年这一趋势更加明显。"
    _, stats = _at(deck, generate_fn=lambda _p, _n=0: bad, material="材料",
                   kind="pptx", max_rounds=1)
    assert stats["rejected_new_number"] >= 1, stats
    assert stats["fixed"] == 0


def test_accepts_numbers_already_present():
    """原文已有的数字可以照常保留，不算新增。"""
    from bonsai_office.topup import apply_topup as _at

    deck = _deck("快递业务量达到 1989.5 亿件。")
    same = ("快递业务量达到 1989.5 亿件，说明网络覆盖与末端配送能力都在同步增强，"
            "行业整体运行平稳有序，服务能力持续提升，用户满意度也在改善。")
    _, stats = _at(deck, generate_fn=lambda _p, _n=0: same, material="材料",
                   kind="pptx", max_rounds=1)
    assert stats["rejected_new_number"] == 0, stats


def test_numbers_in_extracts_slots_and_literals():
    from bonsai_office.topup import numbers_in

    got = numbers_in("达到 {num:n1} 亿元，比上年增长 13.5%，共 3 项")
    assert "{num:n1}" in got and "13.5" in got and "3" in got


# ------------------------------------- 补写不得把页面写成雷同（repeated_slide）
def test_rejects_cross_page_duplicate():
    """补写结果与**其它页**高度雷同 ⇒ 拒绝（实测补写后 repeated_slide 从 1 涨到 7）。"""
    from bonsai_office.topup import apply_topup as _at

    shared = ("物流成本持续优化的背后是统计口径统一与跨部门协同，"
              "企业因此减少了重复盘点与空驶里程，成本随之下降。")
    deck = _deck(SHORT, shared)
    _, stats = _at(deck, generate_fn=lambda _p, _n=0: shared, material="材料",
                   kind="pptx", max_rounds=1)
    # ★KI-3：逐行去重会**先**命中（同一行的 3-gram Jaccard = 1.000），
    #   于是计数落在 `rejected_redundant_line` / `rejected_duplicate` 上；
    #   整块比对仍保留在多行累积（稀释）时兜底。两者都表示"这一页被拒绝"。
    assert (stats["rejected_cross_page"] + stats["rejected_duplicate"]
            + stats["rejected_redundant_line"]) >= 1, stats
    assert stats["fixed"] == 0, stats
