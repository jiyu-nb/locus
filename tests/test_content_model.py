"""共享内容模型的契约测试（T034）。

`content.py` 是模型输出与产物写入器的**唯一中间层**。最重要的保证是：
`SlideContent.to_view()` 产出的形状必须被门禁 `normalize_slides()` 接受 ——
否则会出现「写入器写了一种形状、门禁读另一种」的漂移（旧项目 PPT 质量事故的成因之一）。
"""
import importlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

content = importlib.import_module("bonsai_office.artifacts.content")
placeholder = importlib.import_module("bonsai_office.gates.placeholder")
content_amount = importlib.import_module("bonsai_office.gates.content_amount")


def _slide(**kw):
    base = {"slide_kind": "content", "title": "标题"}
    base.update(kw)
    return content.SlideContent(**base)


# --- 与门禁的接口（最重要的保证）-----------------------------------------

def test_to_view_is_accepted_by_gates():
    """写入器视图必须能被门禁归一化 —— 这是本模块存在的理由。"""
    s = _slide(paragraph="这是一段足够长的正文内容，用于验证门禁可以正常读取。" * 6)
    views = [s.to_view()]
    assert placeholder.normalize_slides(views) is not None, "门禁无法识别写入器视图"
    res = content_amount.check(views)
    assert res["status"] == "pass", f"正文充足却未通过: {res}"


def test_title_not_counted_as_body():
    """标题不得计入正文量（content_amount 的既有语义）。"""
    s = _slide(title="一个很长很长的标题" * 5, paragraph="")
    res = content_amount.check([s.to_view()])
    assert res["status"] != "pass", "空正文却因标题长而通过"


def test_placeholder_passthrough_to_gate():
    """方括号占位符必须原样流入门禁并被拦截（不得被中间层悄悄清掉）。"""
    s = _slide(paragraph="尊敬的 [合作方名称]：您好，" + "正文" * 60)
    res = placeholder.check([s.to_view()])
    assert res["status"] == "fail", "占位符未流到门禁"


# --- 结构校验（fail-closed）---------------------------------------------

def test_empty_title_rejected():
    with pytest.raises(ValueError):
        content.SlideContent(slide_kind="content", title="   ")


def test_unknown_slide_kind_rejected():
    with pytest.raises(ValueError):
        content.SlideContent(slide_kind="poster", title="x")


def test_row_wider_than_header_rejected():
    with pytest.raises(ValueError):
        content.TableContent(header=("a", "b"), rows=(("1", "2", "3"),))


def test_table_shorter_row_allowed():
    """模型偶尔漏列，短行可接受；但长行会破坏列对齐，必须拒绝。"""
    t = content.TableContent(header=("a", "b", "c"), rows=(("1",), ("1", "2")))
    assert t.width == 3


def test_chart_min_points_enforced():
    with pytest.raises(ValueError):
        content.SeriesContent(name="s", values=(1.0, 2.0))


def test_chart_bad_type_rejected():
    with pytest.raises(ValueError):
        content.ChartContent(chart_type="radar",
                             series=(content.SeriesContent(name="s", values=(1, 2, 3)),))


def test_categories_must_match_point_count():
    with pytest.raises(ValueError):
        content.ChartContent(chart_type="bar", categories=("a", "b"),
                             series=(content.SeriesContent(name="s", values=(1, 2, 3)),))


def test_empty_deck_rejected():
    with pytest.raises(ValueError):
        content.DeckContent(title="x", slides=())


# --- 契约 Item 转换 -------------------------------------------------------

def test_pptx_item_with_non_slide_block_rejected():
    """pptx 条目里出现 paragraph 块 = 模型串了产物类型，必须报错不得跳过。"""
    item = {"kind": "pptx", "title": "d", "blocks": [
        {"type": "slide", "slide_kind": "cover", "title": "封面"},
        {"type": "paragraph", "text": "不该出现在 pptx 里"},
    ]}
    with pytest.raises(ValueError):
        content.deck_from_item(item)


def test_docx_item_rejects_slide_block():
    item = {"kind": "docx", "title": "d", "blocks": [
        {"type": "slide", "slide_kind": "cover", "title": "x"}]}
    with pytest.raises(ValueError):
        content.doc_from_item(item)


def test_doc_from_item_builds_sections():
    item = {"kind": "docx", "title": "报告", "blocks": [
        {"type": "heading", "text": "第一部分", "level": 1},
        {"type": "paragraph", "text": "正文内容"},
        {"type": "bullets", "items": ["要点一", "要点二"]},
        {"type": "table", "header": ["列"], "rows": [["值"]]},
    ]}
    doc = content.doc_from_item(item)
    assert len(doc.blocks) == 1
    b = doc.blocks[0]
    assert "正文内容" in b.body_fields()
    assert any("列" in f for f in b.body_fields())


def test_deck_from_wrong_kind_rejected():
    with pytest.raises(ValueError):
        content.deck_from_item({"kind": "docx", "blocks": []})


def test_chart_series_values_in_body_fields():
    """图表数值必须进文本视图，否则数字溯源门禁看不到它们。"""
    s = _slide(chart=content.ChartContent(
        chart_type="bar",
        series=(content.SeriesContent(name="销售额", values=(1820, 2145, 2380)),)))
    joined = " ".join(s.body_fields())
    assert "1820" in joined and "2380" in joined


# --- 字段分解的恒等式（消除「同一语义多处实现」的漂移）---------------------

def _multiset(xs):
    from collections import Counter
    return Counter(xs)


@pytest.mark.parametrize("slide", [
    _slide(paragraph="一段足够长的正文内容，用于验证分解恒等式是否正确。" * 4),
    _slide(bullets=("要点一", "要点二")),
    _slide(table=content.TableContent(header=("部门", "金额"),
                                      rows=(("销售", "1820"), ("市场", "2145")),
                                      caption="数据来源：财务系统")),
    _slide(chart=content.ChartContent(
        chart_type="bar", categories=("Q1", "Q2", "Q3"),
        series=(content.SeriesContent(name="营收", values=(1820, 2145, 2380)),))),
    _slide(paragraph="引导正文" * 10,
           table=content.TableContent(header=("列",), rows=(("值",),), caption="表注"),
           chart=content.ChartContent(
               chart_type="line", categories=("a", "b", "c"),
               series=(content.SeriesContent(name="走势", values=(1, 2, 3)),))),
])
def test_field_decomposition_is_exact(slide):
    """prose + grid + caption 必须**恰好**等于 body_fields（多重集相等）。

    这是防止漂移的核心不变量：写入器按这三类分区域绘制，
    门禁按 body_fields 整体校验 —— 两者必须是同一份数据的两种切法，
    任一方向漏字段都会让「门禁通过但产物缺内容」或反之。
    """
    parts = (list(slide.prose_fields()) + list(slide.grid_fields())
             + list(slide.caption_fields()))
    assert _multiset(parts) == _multiset(slide.body_fields()), (
        f"分解不守恒\n  body   ={slide.body_fields()}\n"
        f"  prose  ={slide.prose_fields()}\n  grid   ={slide.grid_fields()}\n"
        f"  caption={slide.caption_fields()}")


def test_grid_fields_only_for_tables():
    assert _slide(paragraph="x" * 50).grid_fields() == ()
    assert len(_slide(table=content.TableContent(header=("a",), rows=(("1",),))).grid_fields()) == 2


def test_caption_excludes_table_grid():
    """表注属于说明，表格网格不属于 —— 分清才能正确地上下分区绘制。"""
    s = _slide(table=content.TableContent(header=("列",), rows=(("值",),), caption="注"))
    assert "注" in s.caption_fields()
    assert not any("列" in f for f in s.caption_fields())


# --- 单元格级访问器（修复「grid_fields() 反解静默改坏列数」）-----------------

def test_cells_is_cell_level_and_unambiguous():
    """`cells()` 必须给出**无歧义**的结构，即使单元格内容含连接符。"""
    t = content.TableContent(header=("a | b", "c"), rows=(("1", "2"),))
    assert t.width == 2
    assert t.cells() == (("a | b", "c"), ("1", "2")), "单元格不得被连接符拆开"


def test_grid_fields_reverse_parse_is_unsound():
    """**负对照**：锁住「`grid_fields()` 不能用来反解结构」这个事实。

    这是 `pptx-smith` 实测发现的缺陷：反解会把 2 列变成 3 格。
    若将来有人把 `grid_fields()` 改回 `cells()` 那样的可反解形式（或反过来
    用它反解），本测试会失败并提醒他读这段注释。
    """
    t = content.TableContent(header=("a | b", "c"), rows=(("1", "2"),))
    s = content.SlideContent(slide_kind="table", title="T", table=t)
    joined = s.grid_fields()[0]
    assert len(joined.split(" | ")) != t.width, (
        "若相等，说明连接符已无歧义 —— 请重新评估 cells() 是否仍有必要"
    )


def test_cells_pads_short_rows():
    """短行补齐到 width：写入器要画完整网格，不能因模型漏列而错位。"""
    t = content.TableContent(header=("a", "b", "c"), rows=(("1",),))
    assert t.cells()[1] == ("1", "", "")


def test_cells_agrees_with_grid_fields_on_values():
    """两者**值**必须一致（只是切法不同）—— 防止写入器与门禁看到不同内容。"""
    t = content.TableContent(header=("x", "y"), rows=(("1", "2"), ("3", "4")))
    s = content.SlideContent(slide_kind="table", title="T", table=t)
    for row, joined in zip(t.cells(), s.grid_fields()):
        assert joined == " | ".join(row)


def test_cells_padding_semantics_differ_from_grid_fields_on_short_rows():
    """**负对照**：锁住「`cells()` 不得用于口径比对」这个陷阱。

    `cells()` 把短行补齐到 width，`grid_fields()` 连接**原始行** ——
    两者在短行上必然不等。若谁把口径守卫改成比对 `cells()`，
    短行表格会**误报口径漂移**，正常产物直接写不出来。
    本测试失败 = 有人改了补齐语义，请先读 `cells()` 的 docstring。
    """
    t = content.TableContent(header=("a", "b", "c"), rows=(("1",), ("4", "5", "6")))
    s = content.SlideContent(slide_kind="table", title="T", table=t)
    # 补齐语义：第 2 行（下标 1）被补成 3 格
    assert t.cells()[1] == ("1", "", "")
    # 原始行语义：grid_fields() 第 2 行就是 '1'，没有补齐
    assert s.grid_fields()[1] == "1"
    # 两者必然不等 —— 这就是「不可用于口径比对」的实测依据
    assert " | ".join(t.cells()[1]) != s.grid_fields()[1]


# --- R-20 路线B 阶段1：docx 路径的静默丢弃（T056）------------------------
#
# 背景：契约层**放行**下面每一组输入（本组测试逐个实测断言，见 `_assert_contract_legal`），
# 所以"让模型别这么产出"不是选项 —— 必须由**产物层**响亮拒绝或正确承载。
# 契约被迫放行的原因：JSON Schema 的 array 不表达元素顺序/重复约束，
# 而 D-1 互斥挂在 `SlideBlock` 上，对 docx 路径完全未生效。

def _assert_contract_legal(blocks):
    """断言这组 blocks 是**契约合法输入**。

    这条前置断言是刻意的：如果谁把本组测试的输入改成"契约会拒绝"的形状，
    那么"产物层该不该拦"这个问题就变成了"契约已经拦了"，测试的意义随之失效。
    契约合法性变了，本组测试的前提就变了，必须重新裁决。
    """
    schema = importlib.import_module("bonsai_office.model.schema")
    import json as _json
    payload = _json.dumps(
        {"items": [{"checklist_item_id": "1", "kind": "docx", "title": "T",
                    "blocks": blocks}]}, ensure_ascii=False)
    schema.loads_model_output(payload)  # 不抛 = 契约放行


_TABLE_A = {"type": "table", "header": ["作物", "亩产"], "rows": [["小麦", "400"]]}
_TABLE_B = {"type": "table", "header": ["片区", "分红"], "rows": [["东片", "120"]]}
_CHART_A = {"type": "chart", "chart_type": "bar",
            "series": [{"name": "s1", "values": [1, 2, 3]}]}
_CHART_B = {"type": "chart", "chart_type": "bar",
            "series": [{"name": "s2", "values": [4, 5, 6]}]}
_HEADING = {"type": "heading", "text": "一、概况", "level": 1}
_PARAGRAPH = {"type": "paragraph", "text": "正文"}


def _doc(blocks):
    return content.doc_from_item(
        {"kind": "docx", "title": "报告", "blocks": blocks})


def test_docx_table_before_heading_is_not_silently_dropped():
    """**缺陷 A（Lead 定位）**：`[table, heading, paragraph]` 曾产出 `blocks=1`，表格凭空消失。

    根因：`flush()` 守卫只看 title/paragraphs/bullets，**不看 table/chart**，
    于是"首个 heading 之前只有表格"的那一节被判为空而丢弃。
    契约放行该输入 → 只能由产物层负责，且**必须响亮**（宪法 6.3：禁止静默截断）。
    """
    _assert_contract_legal([_TABLE_A, _HEADING, _PARAGRAPH])
    doc = _doc([_TABLE_A, _HEADING, _PARAGRAPH])
    joined = " ".join(f for b in doc.blocks for f in
                      ([b.title] + list(b.body_fields())))
    # 表格的表头与数据必须真的出现在产物里
    assert "作物" in joined, f"表格表头被静默丢弃：{joined!r}"
    assert "小麦" in joined, f"表格数据被静默丢弃：{joined!r}"
    # 且不能把"有表格"这件事丢掉：至少有一节的 table 槽位非空
    assert any(b.table is not None for b in doc.blocks), "没有任何一节带表格"
    # heading 之后的内容也仍要在
    assert "正文" in joined


def test_docx_same_section_table_and_chart_rejected_loudly():
    """**缺陷 B（Lead 定位）**：`[heading, table, chart]` 曾让表格与图表共存于同一节。

    为什么这是缺陷而不是"恰好能渲染"：`SlideContent` 的 table/chart 各只有一个槽位，
    且 `body_fields()` 把表格**固定**渲染在图表之前。实测
    `[H,table,chart]` 与 `[H,chart,table]` 产出**完全相同** → 输入顺序被静默销毁，
    调用方无法区分这两种请求（宪法 6.3）。
    契约放行该输入 → 产物层必须响亮拒绝，且错误信息要带上真实输入与位置。
    """
    _assert_contract_legal([_HEADING, _TABLE_A, _CHART_A])
    _assert_contract_legal([_HEADING, _CHART_A, _TABLE_A])
    for blocks in ([_HEADING, _TABLE_A, _CHART_A], [_HEADING, _CHART_A, _TABLE_A]):
        with pytest.raises(ValueError) as ei:
            _doc(blocks)
        msg = str(ei.value)
        assert "第 3 个 block" in msg, f"错误信息未指出位置：{msg!r}"
        assert "table" in msg and "chart" in msg, f"错误信息未说清冲突双方：{msg!r}"


def test_docx_same_section_figure_order_is_not_silently_destroyed():
    """缺陷 B 的**信息论证据**：两种相反顺序必须产出不同结果。

    若"共存"是可接受的，那 `[H,table,chart]` 和 `[H,chart,table]` 产出相同也无妨；
    但顺序是用户表达的一部分，静默销毁它 = 静默改写用户意图。
    本测试锁住"这两种输入不会被**当成同一个东西**接受"。
    """
    _assert_contract_legal([_HEADING, _TABLE_A, _CHART_A])
    _assert_contract_legal([_HEADING, _CHART_A, _TABLE_A])
    outcomes = []
    for blocks in ([_HEADING, _TABLE_A, _CHART_A], [_HEADING, _CHART_A, _TABLE_A]):
        try:
            outcomes.append(("ok", _doc(blocks).to_views()))
        except ValueError as e:
            outcomes.append(("error", str(e)))

    # 三种结局都必须被显式判过，避免"两条分支都没进 → 空转通过"的假测试：
    kinds = {o[0] for o in outcomes}
    assert kinds in ({"ok"}, {"error"}), (
        f"两种相反图序得到了**不对称**的结局 {outcomes} —— "
        "一个有产物、一个报错，说明接受与否取决于顺序，这是静默不一致"
    )
    if kinds == {"ok"}:
        # 若接受，则两种顺序必须产出**可区分**的结果（顺序是用户意图的一部分）
        assert outcomes[0][1] != outcomes[1][1], (
            "两种相反的图序产出相同 → 输入顺序被静默销毁"
        )
    else:
        # 若拒绝，则两条错误信息都必须响亮（非空），且指出位置
        for _, msg in outcomes:
            assert msg and "第 3 个 block" in msg, f"拒绝但不响亮：{msg!r}"


@pytest.mark.parametrize("blocks,dup_kind,dup_index", [
    ([_HEADING, _TABLE_A, _TABLE_B], "table", 3),
    ([_HEADING, _CHART_A, _CHART_B], "chart", 3),
    ([_TABLE_A, _TABLE_B], "table", 2),
])
def test_docx_duplicate_figure_in_one_section_rejected(blocks, dup_kind, dup_index):
    """同节第二个 table/chart 曾**静默覆盖**第一个（`current[kind] = ...`）。

    这是我（pptx-smith）在复核 Lead 诊断时额外找到的两处静默丢弃：
    `[heading, table, table]` 丢掉第一个表格（`a | b / 1 | 2`）、
    `[heading, chart, chart]` 丢掉第一个系列。契约放行 → 产物层必须响亮拒绝。
    """
    _assert_contract_legal(blocks)
    with pytest.raises(ValueError) as ei:
        _doc(blocks)
    msg = str(ei.value)
    # 位置必须精确指向**第二个**图形所在的下标（不是泛泛一句"重复了"）
    assert f"第 {dup_index} 个 block" in msg, f"错误信息位置不对：{msg!r}"
    assert f"第 2 个 {dup_kind}" in msg, f"错误信息未说清是第几个：{msg!r}"


def test_docx_sole_table_and_sole_chart_are_accepted():
    """**过度收紧检查**：单个表格 / 单个图表是**完全正常**的 docx 内容。

    修复前这里反而被**误拒**（`docx 条目没有任何可渲染内容`）——
    即"契约合法但产物层拒绝"，正是 R-20 要消灭的那一类。
    若有人为了修缺陷 A 而把守卫写成"必须有 heading 才算内容"，本测试立刻变红。
    """
    for blocks, kind in ([_TABLE_A], "table"), ([_CHART_A], "chart"):
        _assert_contract_legal(blocks)
        doc = _doc(blocks)
        assert len(doc.blocks) == 1, f"单个 {kind} 应产出恰好 1 节"
        b = doc.blocks[0]
        assert (b.table is not None) if kind == "table" else (b.chart is not None)
        assert b.to_view()["paragraphs"], f"单个 {kind} 的文本视图为空"


def test_docx_legal_combinations_still_accepted():
    """**过度收紧检查（硬要求）**：修复不得把下列合法形态一起拒掉。

    覆盖 Lead 点名的三种：heading 后跟 table、单独 table、
    以及 docx 的 heading/paragraph/bullets 组合。
    另外附上"每节各一个表格"的多节形态 —— 它是缺陷 A/C 的**正确替代写法**，
    必须畅通，否则修复等于"把静默丢弃换成一律拒绝"。
    """
    cases = {
        "heading 后跟 table": [_HEADING, _TABLE_A],
        "单独 table": [_TABLE_A],
        "单独 chart": [_CHART_A],
        "heading+paragraph+bullets": [_HEADING, _PARAGRAPH,
                                      {"type": "bullets", "items": ["要点一", "要点二"]}],
        "heading+table+paragraph": [_HEADING, _TABLE_A, _PARAGRAPH],
        "多节各带一个表格": [_HEADING, _TABLE_A, _HEADING, _TABLE_B],
        "多节各带一个图表": [_HEADING, _CHART_A, _HEADING, _CHART_B],
        "表格节+图表节": [_HEADING, _TABLE_A, _HEADING, _CHART_A],
    }
    for name, blocks in cases.items():
        _assert_contract_legal(blocks)
        doc = _doc(blocks)
        assert doc.blocks, f"{name}：应产出至少一节"
        joined = " ".join(f for b in doc.blocks for f in
                          ([b.title] + list(b.body_fields())))
        # 每个输入 block 的关键内容都必须出现（防"接受了但内容丢了"）
        for block in blocks:
            if block["type"] == "table":
                assert block["header"][0] in joined, f"{name}：表格表头丢了"
            elif block["type"] == "chart":
                assert block["series"][0]["name"] in joined, f"{name}：图表系列丢了"
            elif block["type"] in ("heading", "paragraph"):
                assert block["text"] in joined, f"{name}：{block['type']} 文本丢了"


def test_docx_multi_section_split_preserves_every_figure():
    """「拆成多节」是修复建议的**唯一出路**，必须真的保住全部图形。

    上一条测"接受"，本条测"内容守恒"：两表两图分四节后，
    表头/系列名一个都不能少 —— 否则错误信息里的建议就是空头支票。
    """
    blocks = [_HEADING, _TABLE_A, _HEADING, _TABLE_B, _HEADING, _CHART_A, _HEADING, _CHART_B]
    _assert_contract_legal(blocks)
    doc = _doc(blocks)
    assert len(doc.blocks) == 4, f"应拆成 4 节，实得 {len(doc.blocks)}"
    joined = " ".join(f for b in doc.blocks for f in
                      ([b.title] + list(b.body_fields())))
    for token in ("作物", "小麦", "片区", "东片", "s1", "s2"):
        assert token in joined, f"{token} 在分节后丢失"


def test_docx_no_silent_loss_across_all_short_block_sequences():
    """**穷举式总防线**：长度 ≤4 的全部 block 序列里，不得存在"接受但内容丢失"。

    上面每条测试盯的是**一个已知**的丢弃形状。本测试是它们的**一般化补集** ——
    它在 7380 种序列上直接检验不变式：

        「产物层接受」⟹「每个输入 block 的可识别标记都出现在产物中」

    这是"我验证的是我实现的那条规则，还是用户会遇到的那类输入"的答案：
    前者只能覆盖我想到的形状，后者才覆盖所有形状。若将来有人加了新的静默丢弃路径
    （例如再给 `current` 加一个会被覆盖的槽位），本测试会指出**具体是哪个序列丢的哪个标记**。
    契约拒绝的输入不算在内（那属于契约层职责，不是本任务的产物层职责）。
    """
    import itertools
    import json as _json

    schema = importlib.import_module("bonsai_office.model.schema")

    # 每个 block 带唯一标记，便于定位"到底谁丢了"
    labeled = {
        "H1": ({"type": "heading", "text": "MH1", "level": 1}, "MH1"),
        "H2": ({"type": "heading", "text": "MH2", "level": 1}, "MH2"),
        "P1": ({"type": "paragraph", "text": "MP1"}, "MP1"),
        "P2": ({"type": "paragraph", "text": "MP2"}, "MP2"),
        "B1": ({"type": "bullets", "items": ["MB1"]}, "MB1"),
        "T1": ({"type": "table", "header": ["MT1"], "rows": [["MV1"]]}, "MT1"),
        "T2": ({"type": "table", "header": ["MT2"], "rows": [["MV2"]]}, "MT2"),
        "C1": ({"type": "chart", "chart_type": "bar",
                "series": [{"name": "MC1", "values": [1, 2, 3]}]}, "MC1"),
        "C2": ({"type": "chart", "chart_type": "bar",
                "series": [{"name": "MC2", "values": [4, 5, 6]}]}, "MC2"),
    }

    losses = []
    checked = 0
    rejected = 0
    contract_skipped = 0
    enumerated = 0
    for n in range(1, 5):
        for combo in itertools.product(labeled, repeat=n):
            enumerated += 1
            blocks = [labeled[k][0] for k in combo]
            payload = _json.dumps(
                {"items": [{"checklist_item_id": "1", "kind": "docx", "title": "T",
                            "blocks": blocks}]}, ensure_ascii=False)
            try:
                schema.loads_model_output(payload)
            except Exception:
                contract_skipped += 1
                continue  # 契约已拦，不在产物层职责内
            try:
                doc = _doc(blocks)
            except ValueError:
                rejected += 1
                continue  # 响亮拒绝是可接受结果
            checked += 1
            joined = " ".join(f for b in doc.blocks for f in
                              ([b.title] + list(b.body_fields())))
            missing = [k for k in combo if labeled[k][1] not in joined]
            if missing:
                losses.append(("+".join(combo), missing))

    # --- 扫描自身的完整性（防"断言空转"）---------------------------------
    # 这三条不锚定魔数，而是从**字母表本身**推导期望值：
    # 若有人改了 `labeled` 的大小或长度上限，下面的数字**自动**跟着变，
    # 不存在"阈值过期后测试仍然通过"的窗口。
    alphabet = len(labeled)
    expected_total = sum(alphabet ** n for n in range(1, 5))
    assert enumerated == expected_total, (
        f"枚举数 {enumerated} ≠ 期望 {expected_total}（字母表 {alphabet} 个、长度 1-4）"
        "—— 扫描没有真正跑遍全集，本测试的结论不成立"
    )
    # 两条分支都必须真的被走到：没有"接受"样本则不变式无意义，
    # 没有"拒绝"样本则说明守卫没生效（或输入全被契约拦了）
    assert checked > 0, "没有任何被接受的序列 —— 不变式无从检验"
    assert rejected > 0, "没有任何被响亮拒绝的序列 —— 守卫可能没生效"
    # 契约必须**放行绝大多数**输入：若大面积被契约拦掉，本测试就不再是在
    # 检验"产物层"的不变式，而是在重复契约层的工作（前提已变，需重新裁决）
    assert contract_skipped < enumerated * 0.1, (
        f"契约拦掉了 {contract_skipped}/{enumerated} 个序列 —— "
        "被检验的样本太少，本测试已不代表产物层行为，请重新检查输入构造"
    )
    assert not losses, (
        f"存在「接受但内容丢失」的形状（静默丢弃）：{losses[:10]}"
        f"，共 {len(losses)} 个。静默丢弃违反宪法 6.3，必须改为响亮报错或正确承载。"
    )


