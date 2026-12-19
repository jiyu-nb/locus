"""pptx 写入器槽位替换的测试（task-70 / plan.md §14.4）。

对应 spec: FR-019（确定性代码算数）、FR-024（失败必须显式，不静默降级）、
plan.md §14.1（不变量：模型输出里不允许出现自由数字字面量）、
§14.2（数字表契约）、§14.4（写入器替换）、§14.8（契约冻结）。

## 本文件锁死的东西

| 判据 | 测试 |
|---|---|
| `{calc:...}` 求值后渲染出正确数字 | `test_calc_slot_is_replaced_with_host_computed_value` |
| **替换进来的数字仍受 T118-A 换行守卫保护** | `test_substituted_number_is_not_split_by_wrapping` |
| 未知 id ⇒ 抛错（不静默降级成字面量） | `test_unknown_id_raises` + 负对照 |
| calc 判不了（除零）⇒ 抛错（**不**留槽位原文进产物） | `test_unsolvable_calc_raises_instead_of_writing_slot_text` |
| 无槽位 ⇒ 走旧路径，行为零变化（R-55） | `test_deck_without_slots_is_untouched` |
| 写入器**自己不做算术**（R-50 复用） | `test_writer_does_not_reimplement_arithmetic` |

## ★与 `orchestration.numbers.render_slots_in_text` 的语义差异（**刻意的**）

那个函数的契约是「判不了 ⇒ **保留槽位原文**」，因为它服务于"落盘给门禁判 fail"
的场合（其 docstring 写明：产物里留着 `{calc:pct(n1,n2)}`，门禁与人工都能看出
"没算出来"）。**而写入器不能照抄这个语义** —— 任务书第 2 条要求
「未知 ID / calc 求值 None ⇒ 抛异常，不得静默降级成字面量」。
若写入器保留原文，产物里就会出现一个**用户可见的、伪装成正常文本的失败**，
且 `render_deck` 不会报错 ⇒ 违反 FR-024。

⇒ 本模块在替换后**复查**：仍有合法槽位残留 = 判不了 ⇒ `PptxWriteError`。
**两个语义各自服务于自己的场景，不是不一致**（这点必须写下来，否则将来
有人会把二者"统一"掉，从而破坏其中一边）。

## 环境说明

仓库未打包，故 import 前手动把 `src/` 加入 `sys.path`（与同目录其它测试一致）。
产物一律写 pytest 的 `tmp_path`，**不污染根分区**（宪法 4.1）。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

# --- 让 src/ 可导入（仓库未打包） -------------------------------------------
_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from bonsai_office.artifacts import pptx_writer as writer  # noqa: E402
from bonsai_office.artifacts.content import (  # noqa: E402
    ChartContent,
    DeckContent,
    SeriesContent,
    SlideContent,
    TableContent,
)

#: 任务书验收①给出的数字表（n1=35.30, n2=18.60 ⇒ 合计 53.90）。
_TABLE: dict[str, dict[str, str]] = {
    "n1": {"value": "35.30", "display": "35.30万元", "origin": "materials"},
    "n2": {"value": "18.60", "display": "18.60万元", "origin": "materials"},
}

#: 数字 token 的**测量口径**（与 `tests/test_pptx_writer.py` 的 T118-A 一致）。
#:
#: ⚠️ **只含数字与分隔符，不含单位**。理由（task-63 实测得出）：
#: `provenance._NUMBER_RE` 在"数字与单位之间有空格"与"没有空格"两种情形下
#: 都能取出 `1,234,567.89`，故**在数字与空格分隔的单位之间断行是无害的**；
#: 只有**切在数字内部**才有害。判据必须与实际危害一致，不能更严（R-55）。
_TEST_NUMBER_RE = re.compile(r"\d[\d.,，]*")


def _straddling_number(previous: str, following: str) -> str | None:
    """找出跨越行边界的那**一个完整数字 token**；没有则 `None`。

    ⚠️ **必须取完整 token，不能只取边界附近的一段。**
    我第一版把 `previous + following` 丢给 `re.search`，它返回的是
    **边界之后的碎片**（`1,234,567.89` 被断成 `,` + `567.8…` 时只拿到 `567.8`），
    于是把"整 token 宽 > 行宽的**不得已**硬切"误判成"本可避免"。
    """
    combined = previous + following
    boundary = len(previous)
    for match in _TEST_NUMBER_RE.finditer(combined):
        if match.start() < boundary < match.end():
            return match.group(0)
    return None


def _number_split_offences(lines: list[str]) -> list[tuple[str, str, str]]:
    """找出"在数字 token **内部**断行"的相邻行对。"""
    offences: list[tuple[str, str, str]] = []
    for index, line in enumerate(lines[:-1]):
        stripped = line.rstrip()
        following = lines[index + 1].lstrip()
        if not stripped or not following:
            continue
        token = _straddling_number(stripped, following)
        if token is not None:
            offences.append((token, stripped[-14:], following[:14]))
    return offences


def _rendered_lines(paragraph: str, width_in: float, height_in: float = 5.4):
    """把一段正文按给定宽度排版，返回 `(字号, [行文本])`。"""
    deck = DeckContent(
        title="测试",
        slides=(
            SlideContent(slide_kind="content", title="数据", paragraph=paragraph),
        ),
    )
    paras = writer._body_paragraphs(deck.slides[0])
    size, laid = writer._fit_text(paras, width_in, height_in, 18.0)
    return size, ["".join(run.text for run in line[0]) for line in laid]


# ---------------------------------------------------------------------------
# 验收①：替换正确 + 换行守卫在替换之后依然生效
# ---------------------------------------------------------------------------


def test_calc_slot_is_replaced_with_host_computed_value(tmp_path: Path):
    """★任务书验收①：`{calc:sum(n1,n2),digits:2}` ⇒ 渲染文本含 `53.90万元`。

    判据用**产物回读**（不是内存对象）—— 只有回读才能证明"真的写进了文件"。
    """
    deck = DeckContent(
        title="合计",
        slides=(
            SlideContent(
                slide_kind="content",
                title="两个片区",
                paragraph="合计{calc:sum(n1,n2),digits:2}万元",
            ),
        ),
    )
    result = writer.render_deck(deck, tmp_path / "a.pptx", number_table=_TABLE)
    view = writer.read_deck_views(result.pptx_path)[0]
    joined = "".join(view.paragraphs)

    assert "53.90万元" in joined, (
        f"槽位未被替换成宿主算出的值（回读 {view.paragraphs!r}）"
    )
    # 槽位标记不得残留在产物里
    assert "{calc:" not in joined and "{num:" not in joined, (
        f"产物里残留槽位标记：{joined!r}"
    )


def test_num_slot_is_replaced_with_display_verbatim(tmp_path: Path):
    """`{num:n1}` ⇒ 表里的 `display`（**照抄**，写入器不重新格式化）。"""
    deck = DeckContent(
        title="引用",
        slides=(
            SlideContent(
                slide_kind="content",
                title="东河",
                paragraph="东河片区{num:n1}",
            ),
        ),
    )
    result = writer.render_deck(deck, tmp_path / "b.pptx", number_table=_TABLE)
    joined = "".join(writer.read_deck_views(result.pptx_path)[0].paragraphs)
    assert "东河片区35.30万元" in joined, f"回读 {joined!r}"


def test_substituted_number_is_not_split_by_wrapping():
    """★★核心：**替换进来的数字同样受 T118-A 换行守卫保护**（任务书验收①后半）。

    ## 为什么这条是 task-70 的重点

    替换发生在**渲染前**（见 `render_deck` 的注释），因此 `_wrap_runs` /
    `_prefer_break` 看到的已经是 `53.90` 这个**结果数字**。若替换发生在
    排版**之后**（或发生在 `_wrap_runs` 内部），T118-A 的守卫就可能**看不到**它
    —— 那时 `53.90` 会被当成普通文本，`_prefer_break` 会在小数点处断开
    （`.` 在 `_BREAK_CHARS` 里），产物里出现 `合计53.` + `90万元`。

    ## ★分母不为零（R-32）

    先断言"确实发生了折行"，否则本测试会因为**没折行**而通过、失去分辨力。
    """
    text = "南湾片区两个季度合计{calc:sum(n1,n2),digits:2}万元同比增长明显，另有其它数据若干"
    deck = DeckContent(
        title="测试",
        slides=(SlideContent(slide_kind="content", title="数据", paragraph=text),),
    )
    substituted = writer.substitute_deck_slots(deck, _TABLE)
    assert "53.90万元" in substituted.slides[0].paragraph, "前置：替换应已发生"

    paras = writer._body_paragraphs(substituted.slides[0])
    checked = 0
    wrapped = 0
    for width in (x / 100 for x in range(120, 401, 2)):
        size, lines = writer._fit_text(paras, width, 5.4, 18.0)
        texts = ["".join(run.text for run in line[0]) for line in lines]
        checked += 1
        if len(texts) > 1:
            wrapped += 1
        offences = _number_split_offences(texts)
        assert offences == [], (
            f"★替换后的数字被换行腰斩（width={width} size={size}）：\n  "
            + "\n  ".join(f"token={t!r} …{a!r} | {b!r}…" for t, a, b in offences)
            + f"\n  断行结果：{texts!r}"
        )

    # ★分母：必须真的扫描过，且其中相当一部分确实折了行
    assert checked > 100, f"扫描样本太少（{checked}）"
    assert wrapped > 0, (
        f"没有任何一个宽度真的折了行（{checked} 个宽度）⇒ 本测试失去分辨力，"
        "请调小宽度范围或加长正文"
    )


def test_substituted_number_survives_to_the_artifact(tmp_path: Path):
    """端到端：替换 + 折行 + 落盘 + 回读之后，`53.90万元` 仍然完整。

    ★这是**产物级**判据（`read_deck_views`），比排版级判据更强：
    它同时覆盖"替换生效"与"换行守卫生效"两件事，且走的是**真实版式**
    （`title_body`，BODY 宽 12.133in / 18pt）。

    ## ★★这条文本是**量出来的**，不是编出来的（R-32 分母不为零）

    版式常量由 `decide_layout` 裁定（正文宽 12.133in、字号 18pt）。
    我在**该真实宽度**下扫了 260 个前缀长度，找出一个"断点正好落在 `53.90`
    内部"的输入：**前缀 6 个汉字**。

    **证据（同一文本、同一真实 `render_deck`，只切换保护开关）**：

    | 状态 | 回读结果 |
    |---|---|
    | 保护 **ON** | `数数数数数数合计53.90万元后续说明文字…` + `字` —— **完整** |
    | 保护 **OFF** | `数数数数数数合计53.` + `90万元后续说明文字…` —— **腰斩** |

    ⇒ 若把替换挪到排版**之后**（或挪进 `_wrap_runs` 内部），守卫就看不到
    `53.90`，本测试会以 OFF 列的结果变红。**这正是 task-70 要钉死的顺序。**

    ⚠️ 实测发现：**只用汉字正文时**（无长数字前缀）真实版式下 `53.90万元`
    极少被切 —— 因为汉字处处可断，`_prefer_break` 总能找到别的断点。
    故这条输入是刻意构造的（前缀把行推到 `53.90` 中间），
    否则本测试会因"没折在数字里"而**空真通过**（R-65）。
    """
    text = "数" * 6 + "合计{calc:sum(n1,n2),digits:2}万元" + "后续说明文字" * 6
    deck = DeckContent(
        title="测试",
        slides=(SlideContent(slide_kind="content", title="数据", paragraph=text),),
    )
    result = writer.render_deck(deck, tmp_path / "c.pptx", number_table=_TABLE)
    view = writer.read_deck_views(result.pptx_path)[0]

    # ★分母不为零：必须真的折了行
    assert len(view.paragraphs) > 1, (
        f"正文没有折行（{len(view.paragraphs)} 段）⇒ 失去分辨力：{view.paragraphs!r}"
    )
    holding = [p for p in view.paragraphs if "53.90万元" in p]
    assert holding, (
        "★`53.90万元` 被切开了 —— 回读后没有任何一段含完整数字：\n  "
        + "\n  ".join(repr(p) for p in view.paragraphs)
    )
    assert len(holding) == 1, "同一个数字出现在多个段落里（重复渲染）"
    assert _number_split_offences(view.paragraphs) == [], (
        "★折行在数字内部断开：\n  "
        + "\n  ".join(repr(p) for p in view.paragraphs)
    )


def test_negative_control_disabling_the_wrap_guard_splits_the_number(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """★★负对照（R-24）：关掉 T118-A 换行守卫 ⇒ `53.90` **真的**被腰斩。

    ## 为什么这条是本文件最重要的证据

    `test_substituted_number_survives_to_the_artifact` 断言的是
    "`53.90万元` 完整"。若那条文本**根本没折在数字附近**，它就会
    **空真通过**（R-65）—— 我第一版正是如此：用汉字正文时
    `_prefer_break` 总能找到别的断点，守卫**从未被触发**。

    ⇒ 本负对照证明：**同一条文本**在关掉守卫后**确实**断成
    `…合计53.` | `90万元…`。⇒ 前一条测试的"完整"是**载荷**，不是巧合。

    ## 关掉的三层（与 task-63 的负对照同款）

    | 函数 | 关掉后 |
    |---|---|
    | `_back_off_number_boundary` | 恒等（不回退到数字边界） |
    | `_break_splits_number` | 恒 `False` |
    | `_ends_inside_number` | 恒 `False` |

    ⚠️ **必须三层全关**：只关一层时另一层会把 token 整体推走，
    缺陷版本"竟然没腰斩"（task-63 踩过，见其测试 docstring）。
    ⚠️ 用 `monkeypatch` 而**不是**改源码再改回来（R-26）。
    """
    monkeypatch.setattr(writer, "_back_off_number_boundary", lambda text, index: index)
    monkeypatch.setattr(writer, "_break_splits_number", lambda *a, **k: False)
    monkeypatch.setattr(writer, "_ends_inside_number", lambda *a, **k: False)

    text = "数" * 6 + "合计{calc:sum(n1,n2),digits:2}万元" + "后续说明文字" * 6
    deck = DeckContent(
        title="测试",
        slides=(SlideContent(slide_kind="content", title="数据", paragraph=text),),
    )
    result = writer.render_deck(deck, tmp_path / "nc.pptx", number_table=_TABLE)
    view = writer.read_deck_views(result.pptx_path)[0]

    # ★★这里**绝不能**用 `"53.90万元" not in "".join(view.paragraphs)`：
    # 把两段接起来恰好**重建**出 `53.90万元`（`…合计53.` + `90万元…`）——
    # 那种断言在腰斩时反而**恒为真**，等于什么都没测（我第一次就是这么写的，
    # 结果负对照"变红"报的却是它自己的缺陷）。这正是 task-63 踩过的同一个坑
    # （R-118：装置缺陷被读成被测对象的属性）。
    # ⇒ 判据必须**逐段**看，不能先 join。
    assert not any("53.90万元" in p for p in view.paragraphs), (
        "负对照失败：关掉换行守卫后 `53.90万元` **仍然完整地落在某一段里** ⇒ "
        "说明守卫不是载荷，或者缺陷版本没被真正重建（三层要全关）"
        f"\n回读：{view.paragraphs!r}"
    )
    offences = _number_split_offences(view.paragraphs)
    assert offences, (
        f"负对照失败：关掉守卫后没有出现数字内部断行 ⇒ 本组测试失去分辨力"
        f"\n回读：{view.paragraphs!r}"
    )
    assert any(token == "53.90" for token, _, _ in offences), (
        f"负对照失败：断开的不是 `53.90`：{offences!r}"
    )


def test_slots_are_substituted_in_tables_and_notes(tmp_path: Path):
    """槽位替换覆盖**全部文本出口**（表格单元格 / 表注 / 讲者备注），不只段落。

    ★为什么必须测：若只替换 `paragraph`，模型把数字放进表格单元格时
    槽位原文就会进产物 —— 那是**静默降级**（FR-024），
    而它不会让任何"只测段落"的测试变红。
    """
    deck = DeckContent(
        title="表",
        slides=(
            SlideContent(
                slide_kind="table",
                title="片区数据",
                table=TableContent(
                    header=("片区", "合计"),
                    rows=(("南湾", "{calc:sum(n1,n2),digits:2}万元"),),
                    caption="合计 {num:n1}",
                ),
                speaker_notes="备注：{num:n2}",
            ),
        ),
    )
    result = writer.render_deck(deck, tmp_path / "d.pptx", number_table=_TABLE)
    joined = "".join(
        p for v in writer.read_deck_views(result.pptx_path) for p in v.paragraphs
    )
    assert "53.90万元" in joined, f"表格单元格里的槽位未被替换：{joined!r}"
    assert "合计 35.30万元" in joined, f"表注里的槽位未被替换：{joined!r}"
    assert "{num:" not in joined and "{calc:" not in joined, f"残留槽位：{joined!r}"

    # 讲者备注走 notesSlide，单独回读
    from pptx import Presentation  # noqa: PLC0415 - 仅本测试需要

    notes = Presentation(str(result.pptx_path)).slides[0].notes_slide
    assert "18.60万元" in notes.notes_text_frame.text, "讲者备注里的槽位未被替换"


# ---------------------------------------------------------------------------
# 验收②：未知 ID / 判不了 ⇒ 抛错（不静默降级）
# ---------------------------------------------------------------------------


def test_unknown_id_raises():
    """★任务书验收②：未知 ID ⇒ 抛错，**不得**静默降级成字面量。"""
    deck = DeckContent(
        title="测试",
        slides=(
            SlideContent(
                slide_kind="content",
                title="数据",
                paragraph="合计{calc:sum(n1,nZZ),digits:2}万元",
            ),
        ),
    )
    with pytest.raises(KeyError) as excinfo:
        writer.substitute_deck_slots(deck, _TABLE)
    assert "nZZ" in str(excinfo.value), f"错误消息应点名未知 id：{excinfo.value}"


def test_unknown_num_id_raises_through_render(tmp_path: Path):
    """`{num:未知}` 经**对外入口** `render_deck` 也必须抛（不是只抛内部函数）。

    ⚠️ `{num:...}` 在 `numbers.render_slots_in_text` 里的默认语义是
    **保留原文**（不是抛错）。若写入器照抄，产物里就会留着 `{num:nZZ}`
    —— 用户可见的失败被伪装成正常文本。故写入器必须**复查残留**并抛错。
    """
    deck = DeckContent(
        title="测试",
        slides=(
            SlideContent(
                slide_kind="content", title="数据", paragraph="东河{num:nZZ}",
            ),
        ),
    )
    with pytest.raises(writer.PptxWriteError) as excinfo:
        writer.render_deck(deck, tmp_path / "e.pptx", number_table=_TABLE)
    assert "nZZ" in str(excinfo.value), f"错误消息应点名残留槽位：{excinfo.value}"


def test_unsolvable_calc_raises_instead_of_writing_slot_text(tmp_path: Path):
    """calc 判不了（`pct` 分母 0）⇒ 抛 `PptxWriteError`，**不**把槽位原文写进产物。

    ★这是**写入器语义**与 `numbers.render_slots_in_text` 默认语义的**分界点**：
    后者保留原文（服务于"落盘给门禁判 fail"），写入器必须抛错（FR-024）。
    """
    table = dict(_TABLE)
    table["z"] = {"value": "0", "display": "0", "origin": "materials"}
    deck = DeckContent(
        title="测试",
        slides=(
            SlideContent(
                slide_kind="content",
                title="数据",
                paragraph="占比{calc:pct(n1,z),digits:2}",
            ),
        ),
    )
    with pytest.raises(writer.PptxWriteError) as excinfo:
        writer.render_deck(deck, tmp_path / "f.pptx", number_table=table)
    message = str(excinfo.value)
    assert "{calc:pct(n1,z),digits:2}" in message, (
        f"错误消息应点名**哪个槽位**没算出来：{message}"
    )


def test_negative_control_disabling_the_leftover_check_writes_slot_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """★负对照（R-24）：关掉"残留复查"⇒ 槽位原文**真的**会进产物。

    ## 为什么需要它

    上面 `test_unsolvable_calc_raises_instead_of_writing_slot_text` 断言的是
    "抛错"。若 `render_slots_in_text` 本身对除零就抛错，那么**我的复查逻辑
    从未被执行**，测试照样绿 —— 那条测试就没有分辨力。

    本负对照用 `monkeypatch` 把写入器的"残留复查"（`_find_leftover_slot`）
    换成恒 `None`（**不改源码**，R-26），证明：**关掉复查后，
    产物里确实出现 `{calc:pct(n1,z),digits:2}` 原文**。
    ⇒ 复查逻辑是**载荷**，不是装饰。

    ⚠️ 这里刻意**不**在测试内重建一份 `render_slots_in_text` ——
    那会变成"测我的复制品"而不是"测真实实现"（R-76：替身必须证明同构）。
    改为 monkeypatch **写入器自己抽出的那个判据函数**（干净的缝）。
    """
    import bonsai_office.orchestration.numbers as numbers_module  # noqa: PLC0415

    table = dict(_TABLE)
    table["z"] = {"value": "0", "display": "0", "origin": "materials"}

    # 前提：真实实现确实"判不了但保留原文"（而不是自己抛错）
    raw = numbers_module.render_slots_in_text("占比{calc:pct(n1,z),digits:2}", table)
    assert raw == "占比{calc:pct(n1,z),digits:2}", (
        f"前提不成立：render_slots_in_text 对除零的行为不是『保留原文』而是 {raw!r} "
        "⇒ 本负对照需要重写"
    )

    # 关掉写入器的"残留复查"（干净的单点缝）
    monkeypatch.setattr(writer, "_find_leftover_slot", lambda *a, **k: None)

    deck = DeckContent(
        title="测试",
        slides=(
            SlideContent(
                slide_kind="content",
                title="数据",
                paragraph="占比{calc:pct(n1,z),digits:2}",
            ),
        ),
    )
    result = writer.render_deck(deck, tmp_path / "g.pptx", number_table=table)
    joined = "".join(writer.read_deck_views(result.pptx_path)[0].paragraphs)
    assert "{calc:pct(n1,z),digits:2}" in joined, (
        f"负对照失败：关掉复查后槽位原文**仍未**进产物（回读 {joined!r}）"
        "⇒ 说明复查不是载荷，或者缺陷版本没被真正重建"
    )


def test_negative_control_disabling_substitution_leaves_slot_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """★负对照（R-24）：完全**不做**替换 ⇒ 槽位原文进产物。

    证明 `test_calc_slot_is_replaced_with_host_computed_value` 的
    "53.90万元 出现"**不是**偶然 —— 若替换从未发生，产物里是槽位原文。
    """
    deck = DeckContent(
        title="测试",
        slides=(
            SlideContent(
                slide_kind="content",
                title="数据",
                paragraph="合计{calc:sum(n1,n2),digits:2}万元",
            ),
        ),
    )
    # 关掉粗筛 ⇒ render_deck 认为"没有槽位"，整段替换被跳过
    monkeypatch.setattr(writer, "_SLOT_MAYBE_RE", re.compile(r"(?!x)x"))
    result = writer.render_deck(deck, tmp_path / "h.pptx", number_table=_TABLE)
    joined = "".join(writer.read_deck_views(result.pptx_path)[0].paragraphs)
    assert "{calc:sum(n1,n2),digits:2}" in joined, (
        f"负对照失败：关掉替换后槽位原文**仍未**出现（回读 {joined!r}）"
    )
    assert "53.90" not in joined, "负对照失败：关掉替换后仍出现了算出的值"


# ---------------------------------------------------------------------------
# 向后兼容（R-55）：无槽位 ⇒ 行为零变化
# ---------------------------------------------------------------------------


def test_deck_without_slots_is_untouched():
    """无槽位文本 ⇒ `substitute_deck_slots` 返回**逐字段相同**的内容。"""
    deck = DeckContent(
        title="无槽位",
        slides=(
            SlideContent(
                slide_kind="table",
                title="片区",
                bullets=("要点一", "要点二"),
                paragraph="这是普通正文，没有任何槽位。",
                table=TableContent(
                    header=("片区", "数值"),
                    rows=(("南湾", "387.60万元"),),
                    caption="表注",
                ),
                speaker_notes="备注文本",
            ),
            SlideContent(
                slide_kind="chart",
                title="图表页",
                chart=ChartContent(
                    chart_type="bar",
                    title="图题",
                    categories=("甲", "乙", "丙"),
                    series=(SeriesContent(name="系列A", values=(1.0, 2.0, 3.0)),),
                ),
            ),
        ),
    )
    substituted = writer.substitute_deck_slots(deck, _TABLE)
    assert substituted == deck, "无槽位的 deck 被改动了（R-55 违例）"


def test_render_without_number_table_keeps_slot_text_verbatim(tmp_path: Path):
    """`number_table=None` ⇒ **完全不碰**槽位替换（旧调用路径行为零变化）。

    ★这是"向后兼容"的**机制**：默认 `None` 时连 `orchestration.numbers`
    都不 import，因此"旧格式文本行为零变化"不依赖新代码的**正确性**，
    只依赖它**没被执行**（比"执行了但结果恰好相同"强得多）。
    """
    deck = DeckContent(
        title="测试",
        slides=(
            SlideContent(
                slide_kind="content",
                title="数据",
                paragraph="合计{calc:sum(n1,n2),digits:2}万元",
            ),
        ),
    )
    result = writer.render_deck(deck, tmp_path / "i.pptx")  # 不给 number_table
    joined = "".join(writer.read_deck_views(result.pptx_path)[0].paragraphs)
    assert "{calc:sum(n1,n2),digits:2}" in joined, (
        f"不给 number_table 时不应替换槽位（回读 {joined!r}）"
    )


def test_render_does_not_import_numbers_when_no_table_is_given():
    """★机制判据：不给 `number_table` 时，`orchestration.numbers` **不被导入**。

    用 `subprocess` 在一个**干净的**解释器里测 —— 本进程内它早已被其它
    测试导入过，`sys.modules` 判断会假阳性（R-118：装置缺陷被读成被测对象属性）。
    """
    import subprocess  # noqa: PLC0415

    code = (
        "import sys;"
        f"sys.path.insert(0, {str(_SRC)!r});"
        "from bonsai_office.artifacts import pptx_writer as w;"
        "from bonsai_office.artifacts.content import DeckContent, SlideContent;"
        "import tempfile, pathlib;"
        "d=DeckContent(title='t',slides=(SlideContent(slide_kind='content',"
        "title='x',paragraph='合计{calc:sum(n1,n2),digits:2}万元'),));"
        "w.render_deck(d, pathlib.Path(tempfile.mkdtemp())/'x.pptx');"
        "print('IMPORTED' if 'bonsai_office.orchestration.numbers' in sys.modules "
        "else 'NOT_IMPORTED')"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=120,
    )
    assert completed.returncode == 0, f"子进程失败：{completed.stderr[-800:]}"
    assert "NOT_IMPORTED" in completed.stdout, (
        "不给 number_table 时仍导入了 orchestration.numbers "
        "⇒ 旧路径会走进替换分支（向后兼容的机制被破坏）"
        f"\nstdout={completed.stdout!r}"
    )


# ---------------------------------------------------------------------------
# R-50：写入器自己不做算术
# ---------------------------------------------------------------------------


def test_writer_does_not_reimplement_arithmetic():
    """★R-50：写入器**不含**自己的算术/舍入实现，求值全部委托宿主。

    判据用 **AST**（不是"源码里有没有 `sum(` 字符串"）——
    R-75 明令：任何"源码里有没有 X"的判据必须走 AST，
    否则注释/字符串里的同名字样会造成假阳性或假阴性。
    """
    import ast  # noqa: PLC0415

    source = Path(writer.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)

    # 收集本模块**自己定义**的槽位替换相关函数体里用到的调用名
    offenders: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        if node.name not in (
            "substitute_deck_slots", "deck_has_slots", "_slot_scan_texts",
        ):
            continue
        for inner in ast.walk(node):
            if isinstance(inner, ast.Call):
                func = inner.func
                name = getattr(func, "id", None) or getattr(func, "attr", None)
                # 自己算数会用到这些（或 Decimal 量化）
                if name in ("sum", "avg", "quantize", "round", "Decimal", "float"):
                    offenders.append(f"{node.name}:{name}()")
    assert offenders == [], (
        f"★写入器里出现了自己的算术实现 {offenders} —— 违反 R-50"
        "（求值必须委托 orchestration.numbers.eval_calc）"
    )

    # 正向：确实调用了宿主的实现（否则上面的"没有算术"可能只是"什么都没做"）
    assert "render_slots_in_text" in source, (
        "写入器没有调用 orchestration.numbers.render_slots_in_text "
        "⇒ 要么它自己算了（R-50 违例），要么它根本没做替换"
    )


# ---------------------------------------------------------------------------
# R-50 / 登记表一致：新公开 API 必须登记在 `__all__` 里
# ---------------------------------------------------------------------------


def test_new_public_functions_are_registered_in_all():
    """★§14.4 新增的公开函数必须出现在 `__all__` 里（否则下一个读代码的人不知道它存在）。

    这不是形式主义：**未登记的公开函数正是 R-50「重复实现」的成因** ——
    下一个人看不到 `render_slots_in_text` 已经存在，就会再写一份算术。

    判据走 **AST**（R-75）：不用 `in source` 字符串匹配，
    否则注释里提到函数名会造成假阳性。
    """
    import ast  # noqa: PLC0415

    source = Path(writer.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)

    # 收集模块顶层 `def` / `class`（公开 = 不以 `_` 开头）
    public: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if not node.name.startswith("_"):
                public.add(node.name)

    declared = set(writer.__all__)

    # ★本测试**只**管 §14.4 新增的那两个函数（task-70 的写入范围）。
    #
    # ⚠️ 我第一版断言"所有公开定义都必须登记"，结果发现**4 个先于本任务就存在**
    # 的未登记名字（`InlineRun` / `ParsedLine` / `decode_csld_name` /
    # `parse_markdown`）。**那不是我的范围，也不该由我的测试来收紧**（R-55：
    # 不得借修复之名扩大约束）—— 登记它们会改变对外 API 面，
    # 而 `tests/test_pptx_writer.py` 里是以 `writer.InlineRun` 直接引用的。
    # ⇒ 我把判据收窄到本任务新增的两个函数，并把这个**既有缺口**写进报告
    #   交给 Lead 裁定（R-59：不把"我发现的"说成"我修好的"）。
    for name in ("substitute_deck_slots", "deck_has_slots"):
        assert name in declared, (
            f"§14.4 新增的公开函数 {name!r} 未登记进 `__all__` "
            "（R-50：未登记 ⇒ 别人看不见 ⇒ 会重复实现）"
        )

    # 反向：`__all__` 里不得有实际不存在的名字（否则 `from ... import *` 会炸）
    phantom = sorted(name for name in declared if not hasattr(writer, name))
    assert phantom == [], f"`__all__` 里有不存在的名字：{phantom}"


# ---------------------------------------------------------------------------
# R-52：真实链路上**可达**（不是"写了但没人调"）
# ---------------------------------------------------------------------------


def test_real_dispatch_link_substitutes_and_verifies(tmp_path: Path):
    """★★R-52 端到端：走**真实 `dispatch_item`**，槽位替换必须真的发生并被门禁复算。

    ## 为什么这条是必须的（R-52 / R-107：「没接线」≠「没实现」）

    本文件前面所有测试都**直接**调用 `render_deck(..., number_table=...)`。
    那只证明"函数本身能算"，**不证明真实管线会把它接上** ——
    若 `dispatch` 忘了传 `number_table`，替换代码就永远不被执行，
    而上面所有测试**照样全绿**。这正是 R-52 说的
    「实现存在但不可达 = 未实现」。

    ## 判据（三件事一起）

    1. 产物回读含 `53.90万元`（替换真的发生了）；
    2. `number-table.json` 的 `calcs` 非空（宿主收集到了派生表达式）；
    3. `provenance` 门禁 **pass**，且 detail 里 `derived_verified ≥ 1`
       （门禁**独立复算**过这个派生值 —— 这才叫"验证"，不是"没报错"）。

    ⚠️ **本测试不测 `content_amount`**：本夹具正文只有 12 字，
    而该门禁要求 ≥120 字 ⇒ 条目会被拒。**那是夹具的局限，不是缺陷**，
    故这里只断言 provenance，不断言 `deliverable`。
    （R-25：不能让"红的原因"张冠李戴。）
    """
    import json  # noqa: PLC0415

    from bonsai_office.orchestration import dispatch  # noqa: PLC0415
    from bonsai_office.orchestration.checklist import ChecklistItem  # noqa: PLC0415

    materials = tmp_path / "materials"
    materials.mkdir()
    (materials / "a.md").write_text(
        "东河片区收入35.30万元，西河片区收入18.60万元。", encoding="utf-8"
    )

    # ★必须是**契约形态**（`type: "slide"`）：我第一次用了 `slide_kind` 而没有
    # `type`，被 `deck_from_item` 以"block 类型是 None"拒掉 —— 那是**我的夹具错了**，
    # 不是链路缺陷（R-25：先核对变红的原因）。
    def provider(item, **kwargs):
        return {
            "kind": "pptx",
            "title": "合计",
            "blocks": [
                {
                    "type": "slide",
                    "slide_kind": "content",
                    "title": "合计",
                    "paragraph": "两个片区合计{calc:sum(n1,n2),digits:2}万元",
                }
            ],
        }

    item = ChecklistItem(id="pptx-01", artifact_type="pptx")
    result = dispatch.dispatch_item(
        item,
        request_text="出一份 pptx，把各项加总",  # ★R-187(B2)：带算术意图才建表
        workdir=tmp_path,
        output_dir=tmp_path / "output",
        materials_dir=materials,
        content_provider=provider,
    )

    # ① 产物回读：替换真的发生了
    artifact = tmp_path / "output" / "pptx-01.pptx"
    assert artifact.exists(), f"产物未生成；拒因={item.rejection_reason}"
    joined = "".join(writer.read_deck_views(artifact)[0].paragraphs)
    assert "53.90万元" in joined, f"真实链路上槽位未被替换：{joined!r}"

    # ② 宿主收集到了 calc（否则门禁无从复算）
    table_doc = json.loads(
        (tmp_path / "output" / "number-table.json").read_text(encoding="utf-8")
    )
    assert table_doc.get("calcs"), (
        f"`calcs` 为空 ⇒ 门禁无法独立复算派生值：{table_doc!r}"
    )

    # ③ 门禁独立复算过
    checks = {c["name"]: c for c in result.artifact_report["checks"]}
    provenance = checks["provenance"]
    assert provenance["status"] == "pass", (
        f"provenance 未通过：{provenance['detail']}"
    )
    assert "derived_verified 1" in provenance["detail"], (
        f"门禁没有独立复算派生值（detail={provenance['detail']!r}）"
        "⇒ 那只是『没报错』，不是『验证过』"
    )


def test_lead_frozen_criterion_regex_has_zero_hits(tmp_path: Path):
    """★plan.md §14.8 **逐字**给出的端到端判据：`\\d+\\.\\s+\\d+` 零命中。

    契约原文：「替换后的产物读回，断言 `53.90万元` 完整出现
    （`\\d+\\.\\s+\\d+` 零命中）—— 替换后的数字不得再被腰斩。」

    ⚠️ 本测试用**契约里那一个正则**，不换成我自己的 `_number_split_offences`：
    两者判据略有差别（我的更宽：含逗号/全角逗号），**保留契约原样**
    才能让"契约说的"与"测试测的"是同一件事（R-79：不钉就会静默漂移）。

    ## ★同一夹具下的对照（我实测得到，写下来供复核）

    | 保护 | `\\d+\\.\\s+\\d+` 命中 | 回读 |
    |---|---|---|
    | ON | **0** | `…合计53.90万元后续说明文字…` + `字` |
    | OFF | **1**（`53.\\n90`） | `…合计53.` + `90万元…` |
    """
    text = "数" * 6 + "合计{calc:sum(n1,n2),digits:2}万元" + "后续说明文字" * 6
    deck = DeckContent(
        title="测试",
        slides=(SlideContent(slide_kind="content", title="数据", paragraph=text),),
    )
    result = writer.render_deck(deck, tmp_path / "crit.pptx", number_table=_TABLE)
    view = writer.read_deck_views(result.pptx_path)[0]

    assert len(view.paragraphs) > 1, (
        f"没有折行 ⇒ 判据空真通过（R-65）：{view.paragraphs!r}"
    )
    joined = "\n".join(view.paragraphs)
    hits = re.findall(r"\d+\.\s+\d+", joined)
    assert hits == [], (
        f"★§14.8 判据命中 {len(hits)} 处（{hits!r}）—— 替换后的数字被腰斩："
        f"\n  {view.paragraphs!r}"
    )
    assert "53.90万元" in joined, f"`53.90万元` 未完整出现：{view.paragraphs!r}"


def test_slots_are_substituted_in_chart_text(tmp_path: Path):
    """图表文本（图题 / 系列名 / 类目）里的槽位也必须被替换。

    ★`_slot_scan_texts` 的 docstring 声称覆盖这些出口。**声称必须有测试钉住**
    （R-79：不钉的声称会静默变成假话）。图题与系列名会进图表 XML、
    也会被门禁的产物回读扫到 ⇒ 残留槽位 = 静默降级（FR-024）。
    """
    deck = DeckContent(
        title="图表",
        slides=(
            SlideContent(
                slide_kind="chart",
                title="收入",
                chart=ChartContent(
                    chart_type="bar",
                    title="合计{num:n1}",
                    categories=("甲", "乙", "丙"),
                    series=(
                        SeriesContent(name="系列{num:n2}", values=(1.0, 2.0, 3.0)),
                    ),
                ),
            ),
        ),
    )
    substituted = writer.substitute_deck_slots(deck, _TABLE)
    chart = substituted.slides[0].chart
    assert chart.title == "合计35.30万元", f"图题槽位未替换：{chart.title!r}"
    assert chart.series[0].name == "系列18.60万元", (
        f"系列名槽位未替换：{chart.series[0].name!r}"
    )


def test_deck_has_slots_detects_every_outlet():
    """`deck_has_slots` 的粗筛必须在**每个**文本出口上都判得出来。

    ★这是 R-55 向后兼容的**机制**：`deck_has_slots` 返回 False 时
    `render_deck` **不进入**替换分支（连 `orchestration.numbers` 都不 import）。
    若它漏判了某个出口，那个出口的槽位就会**静默地不被替换** ——
    而"漏判"不会让任何测试变红，除非**逐出口**钉住。

    ⚠️ 粗筛刻意**不是**第二套语法（权威仍是 `numbers.SLOT_TEXT_RE`），
    所以这里只断言"能判出来"，不断言"只判合法的"（那是精确语法的职责）。
    """
    slots = "{num:n1}"
    outlets = {
        "title": SlideContent(slide_kind="content", title=slots, paragraph="x"),
        "bullets": SlideContent(slide_kind="content", title="x", bullets=(slots,)),
        "paragraph": SlideContent(slide_kind="content", title="x", paragraph=slots),
        "speaker_notes": SlideContent(
            slide_kind="content", title="x", speaker_notes=slots
        ),
        "table_header": SlideContent(
            slide_kind="table", title="x", table=TableContent(header=(slots,), rows=())
        ),
        "table_rows": SlideContent(
            slide_kind="table", title="x",
            table=TableContent(header=("a",), rows=((slots,),)),
        ),
        "table_caption": SlideContent(
            slide_kind="table", title="x",
            table=TableContent(header=("a",), rows=(), caption=slots),
        ),
        "chart_title": SlideContent(
            slide_kind="chart", title="x",
            chart=ChartContent(chart_type="bar", title=slots, categories=("甲", "乙", "丙"),
                               series=(SeriesContent(name="s", values=(1.0, 2.0, 3.0)),)),
        ),
        "chart_categories": SlideContent(
            slide_kind="chart", title="x",
            chart=ChartContent(chart_type="bar", title="t", categories=(slots, "乙", "丙"),
                               series=(SeriesContent(name="s", values=(1.0, 2.0, 3.0)),)),
        ),
        "chart_series_name": SlideContent(
            slide_kind="chart", title="x",
            chart=ChartContent(chart_type="bar", title="t", categories=("甲", "乙", "丙"),
                               series=(SeriesContent(name=slots, values=(1.0, 2.0, 3.0)),)),
        ),
    }
    missed = [
        name
        for name, slide in outlets.items()
        if not writer.deck_has_slots(DeckContent(title="t", slides=(slide,)))
    ]
    assert missed == [], (
        f"`deck_has_slots` 漏判了这些文本出口：{missed} "
        "⇒ 那些出口的槽位会被静默地不替换（R-55 机制失效）"
    )
    # 反向：无槽位的 deck 必须判为 False（否则旧路径会进替换分支）
    plain = DeckContent(
        title="t",
        slides=(SlideContent(slide_kind="content", title="x", paragraph="没有槽位"),),
    )
    assert writer.deck_has_slots(plain) is False, (
        "无槽位的 deck 被判为 True ⇒ 旧路径会进入替换分支（R-55 向后兼容破坏）"
    )
