"""单元测试：deck 页数扩写（topup_expand）。

钉住五件事：

1. **只加内容页**，封底仍在最后一页；
2. **新增数字**的候选页必须被拒（与 `topup` 同一条纪律）；
3. 抄提示词 / 自指元话语 / 占位符 / 与已有页雷同 的候选页必须被拒；
4. 字数口径走 `content_amount.count_content_chars`（与门禁同一份）；
5. 达到页数目标就**停**（不无限加页）。
"""
from __future__ import annotations

import json

import pytest

from bonsai_office import topup_expand as E


def _deck(*, content_pages: int = 0, closing: bool = True) -> dict:
    blocks = [{"type": "slide", "slide_kind": "cover", "title": "封面标题", "paragraph": "副标题"}]
    for i in range(content_pages):
        blocks.append({
            "type": "slide", "slide_kind": "content", "title": f"已有页{i}",
            "paragraph": "已有正文内容。" * 30,
        })
    if closing:
        blocks.append({"type": "slide", "slide_kind": "closing", "title": "谢谢", "paragraph": "封底"})
    return {"kind": "pptx", "blocks": blocks}


_GOOD_BODY = (
    "山东省济南市中级人民法院设立知识产权专门审判庭，统一全市相关案件的裁判尺度与庭审规范。该庭推动技术调查官参与庭审，为重点技术事实的查明提供专业支撑，减少重复鉴定环节。全年受理知识产权案件一千二百余件，案件平均审理周期明显缩短，当庭宣判比例稳步提高。法庭还与高校共建研究基地，围绕标准必要专利等前沿问题开展联合调研并形成报告。"
)


def _candidate(title="产业转型路径", body=None) -> str:
    body = body or _GOOD_BODY
    return json.dumps({"title": title, "bullets": [body]}, ensure_ascii=False)


def test_adds_pages_before_closing_and_stops_at_target() -> None:
    deck = _deck(content_pages=0)
    calls = {"n": 0}

    pages = [
        ("产业转型路径", _GOOD_BODY),
        ("区域协同格局", "济南市推动跨区域司法协作，与周边地市建立案件移送与证据互认机制，降低当事人往返成本。协作各方共同发布典型案例汇编，统一相邻地区在同类纠纷中的裁判思路与赔偿尺度。协作机制覆盖多个基层法院，形成常态化联席会议制度，每季度通报案件运行态势。区域内法院还共享专家库资源，遇到疑难技术问题时可以跨院调用技术调查力量。"),
    ]

    def gen(prompt: str, max_tokens: int) -> str:
        title, body = pages[calls["n"] % len(pages)]
        calls["n"] += 1
        # 每页给不同标题与不同正文，避免被判"标题重复"/"雷同"
        return _candidate(title=title, body=body)

    out, stats = E.expand_deck(
        deck, generate_fn=gen, material="材料：山东省济南市 知识产权审判 一千二百余件",
        min_content_pages=2, max_content_pages=4,
    )
    assert stats["added"] == 2
    assert stats["content_before"] == 0
    assert stats["content_after"] == 2
    kinds = [b.get("slide_kind") for b in out["blocks"]]
    assert kinds[-1] == "closing", kinds
    assert kinds[0] == "cover"
    assert calls["n"] == 2


def test_rejects_candidate_with_new_numbers() -> None:
    deck = _deck(content_pages=0)

    def gen(prompt: str, max_tokens: int) -> str:
        return _candidate(title="含新数字", body=_GOOD_BODY + "全年增长百分之九点七，达到 987654 件。")

    out, stats = E.expand_deck(
        deck, generate_fn=gen, material="材料：山东省济南市 知识产权审判",
        min_content_pages=1, max_rounds=1,
    )
    assert stats["added"] == 0
    assert "新增数字" in stats["records"][0]["rejected"]
    assert len([b for b in out["blocks"] if b.get("slide_kind") == "content"]) == 0


def test_rejects_prompt_echo_and_self_reference() -> None:
    deck = _deck(content_pages=0)
    replies = iter([
        _candidate(title="回声", body="本节标题：产业转型。" + _GOOD_BODY),
        _candidate(title="自指", body="本节正文需严格依据材料原文进行撰写。" + _GOOD_BODY),
    ])

    def gen(prompt: str, max_tokens: int) -> str:
        return next(replies)

    out, stats = E.expand_deck(
        deck, generate_fn=gen, material="材料：山东省济南市 知识产权审判",
        min_content_pages=1, max_rounds=2,
    )
    assert stats["added"] == 0
    reasons = [why for r in stats["records"] for why in r.get("tried", [])]
    assert any("元语言" in why for why in reasons), reasons
    assert any("自指" in why for why in reasons), reasons


def test_rejects_duplicate_of_existing_page() -> None:
    body = "某市在产业转型方面取得明显成效，全年新增规上企业一百余家。" * 5
    deck = _deck(content_pages=1)
    deck["blocks"][1]["paragraph"] = body

    def gen(prompt: str, max_tokens: int) -> str:
        return json.dumps({"title": "产业链延伸", "bullets": [body]}, ensure_ascii=False)

    _out, stats = E.expand_deck(
        deck, generate_fn=gen, material="材料：某市 产业转型 一百余家",
        min_content_pages=2, max_rounds=1,
    )
    assert stats["added"] == 0
    assert "雷同" in stats["records"][0]["rejected"]


def test_no_material_means_no_calls() -> None:
    deck = _deck(content_pages=0)
    called = {"n": 0}

    def gen(prompt: str, max_tokens: int) -> str:  # pragma: no cover - 不应被调用
        called["n"] += 1
        return _candidate()

    _out, stats = E.expand_deck(
        deck, generate_fn=gen, material="   ", min_content_pages=3,
    )
    assert called["n"] == 0
    assert stats["added"] == 0


def test_respects_max_content_pages() -> None:
    deck = _deck(content_pages=1)
    n = {"i": 0}

    pages = [
        ("产业转型路径", _GOOD_BODY),
        ("区域协同格局", "济南市推动跨区域司法协作，与周边地市建立案件移送与证据互认机制，降低当事人往返成本。协作各方共同发布典型案例汇编，统一相邻地区在同类纠纷中的裁判思路与赔偿尺度。协作机制覆盖多个基层法院，形成常态化联席会议制度，每季度通报案件运行态势。区域内法院还共享专家库资源，遇到疑难技术问题时可以跨院调用技术调查力量。"),
    ]

    def gen(prompt: str, max_tokens: int) -> str:
        title, body = pages[n["i"] % len(pages)]
        n["i"] += 1
        return _candidate(title=title, body=body)

    _out, stats = E.expand_deck(
        deck, generate_fn=gen, material="材料：山东省济南市 知识产权审判 一千二百余件",
        min_content_pages=5, max_content_pages=2,
    )
    assert stats["added"] == 1          # 1 + 1 = 2 = 上限
    assert stats["content_after"] == 2


def test_parse_candidate_accepts_fenced_json_and_plain_text() -> None:
    fenced = "```json\n" + json.dumps({"title": "甲", "bullets": ["一。", "二。"]}, ensure_ascii=False) + "\n```"
    assert E.parse_candidate(fenced)[0] == "甲"
    title, lines = E.parse_candidate("标题：乙\n正文一。\n正文二。")
    assert title == "乙" and lines == ["正文一。", "正文二。"]
