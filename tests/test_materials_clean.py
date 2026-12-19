"""W1 材料骨架剥离（`materials_clean`）—— 生成侧专用过滤器。

本文件钉住三件事：
  1. 三类骨架（N 导航条 / F 页脚 / L 尾部推荐列表）**真的被剥离**，正文不被误伤；
  2. 4 条**换行残留**规则（合作网站名单被存档换行拆开后留下的 12 字残行）必须在；
  3. **零剥离材料逐字节不变**（返回同一个对象）且整体**幂等**（剥两次 = 剥一次）。

⚠️ 本模块**只**作用于生成侧；门禁读取器（`gates/report._read_materials_dir`）仍读 raw。
"""

from __future__ import annotations

from bonsai_office import materials_clean as MC

#: 仿 060 的一页网页存档：导航条 + 正文 + 页脚。
PAGE_060 = "\n".join(
    [
        "党政 党网 · 时政 人事 反腐 理论 党史 党建",
        "要闻 经济 科技 文化 教育 体育",
        "互动 领导留言板 强国论坛",
        "传播内容认知全国重点实验室",
        "平陆运河面孔系列报道之二",
        "李树达每天清晨都会到河边走一圈。他说，运河修通以后，日子有了新的盼头。",
        "敲门声响起时，他正把渔网摊在院子里晾晒。",
        "人民日报社概况 | 关于人民网 | 联系我们",
        "合作网站",
        "中共中央党史和文献研究院",
        "文化企业社会责任报告发布平台",
        "“人民消费”中消协教育课堂",
        "京ICP备12345678号",
        "京公网安备 11000002000001号",
        "版权所有 © 人民网",
        "责任编辑：张某某",
    ]
)


def test_nav_and_footer_lines_are_stripped() -> None:
    cleaned = MC.strip_skeleton(PAGE_060)
    # 正文哨兵仍在
    assert "李树达" in cleaned
    assert "敲门声响起时" in cleaned
    # 骨架哨兵全部消失
    for skeleton in (
        "党政 党网",
        "合作网站",
        "中共中央党史和文献研究院",
        "文化企业社会责任报告发布平台",
        "传播内容认知全国重点实验室",
        "人民日报社概况",
        "京ICP",
        "京公网安备",
        "版权所有",
        "责任编辑",
    ):
        assert skeleton not in cleaned, skeleton


def test_clean_first_line_is_body_not_residue() -> None:
    """★T0-1b 的硬断言：剥离后首行**不得**是合作网站名单的换行残留。"""
    first = MC.strip_skeleton(PAGE_060).splitlines()[0].strip()
    assert first == "平陆运河面孔系列报道之二", first


def test_showplayer_script_lines_are_stripped() -> None:
    text = "\n".join(
        [
            "showPlayer('https://example.com/video', 'id-1');",
            "videoInfo: {id: 'abc', title: 'x'}",
            "scriptId: 'abc'",
            "真正的正文在这里，描述了一件具体的事情。",
        ]
    )
    cleaned = MC.strip_skeleton(text)
    assert "showPlayer(" not in cleaned
    assert "videoInfo" not in cleaned
    assert "scriptId" not in cleaned
    assert "真正的正文在这里" in cleaned


def test_tail_digest_list_is_stripped_only_when_three_in_a_row() -> None:
    body = "这是一段足够长的正文，用来锚定「正文末段」的位置，长度超过四十个字符并以句号结尾。"
    three = "\n".join(["1 某地推进重点项目建设", "2 某县发布年度报告", "3 某企业完成新一轮融资"])
    two = "\n".join(["1 某地推进重点项目建设", "2 某县发布年度报告"])
    footer = "版权所有 © 人民网"
    assert "某地推进重点项目建设" not in MC.strip_skeleton(
        "\n".join([body, three, footer])
    )
    # 只有 2 条 ⇒ 不判列表（避免误杀正文里的编号行）
    assert "某地推进重点项目建设" in MC.strip_skeleton("\n".join([body, two, footer]))


def test_digest_list_must_be_at_tail() -> None:
    """列表之后还有正文（非页脚）⇒ 不是「推荐阅读」，不得剥。"""
    body = "这是一段足够长的正文，用来锚定「正文末段」的位置，长度超过四十个字符并以句号结尾。"
    digest = "\n".join(["1 某地推进重点项目建设", "2 某县发布年度报告", "3 某企业完成新一轮融资"])
    tail_body = "这一段是正文的延续，说明列表之后还有真实内容，因此不能整段删除。"
    cleaned = MC.strip_skeleton("\n".join([body, digest, tail_body]))
    assert "某地推进重点项目建设" in cleaned


def test_zero_strip_returns_same_object() -> None:
    """零剥离材料必须**原样返回同一个对象**（142 类样本的零损伤断言）。"""
    text = "这是一份干净的访谈材料，没有任何站点骨架。\n第二段正文继续。"
    assert MC.strip_skeleton(text) is text


def test_strip_is_idempotent() -> None:
    once = MC.strip_skeleton(PAGE_060)
    twice = MC.strip_skeleton(once)
    assert twice == once


def test_report_counts_add_up() -> None:
    _cleaned, stats = MC.strip_skeleton_report(PAGE_060)
    assert stats["dropped"] == stats["N"] + stats["F"] + stats["L"]
    assert stats["N"] >= 1 and stats["F"] >= 1
    assert stats["kept_chars"] < stats["raw_chars"]
