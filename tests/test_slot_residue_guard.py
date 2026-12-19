"""task-73：xlsx/docx 槽位残留守卫（FR-024 fail-closed）。

## 锁死的缺陷（run3 实测，plan.md §14.13）

`run3/eval-agr6_021-docx-048` 等 **3 份 xlsx 产物**把**未替换的槽位原文**
直接交付用户：

```
xl/worksheets/sheet1.xml: <c r="E6" t="inlineStr"><is><t>{calc:sum(n1,n2,n3)}</t>
```

同行 B6/C6/D6 已由**宿主表格通道**算出（4440/622.2/2762.6），**只有 E6 留槽位**
⇒ 两条机制在同一产物里并存且不一致（§14.1 被越界的铁证）。
**该条目 exit=1、无任何门禁报红 ⇒ fail-open。**

规模：3 文件 / 7 实例 / **100% xlsx**（docx/pptx/svg 零残留）。
docx 本轮零残留，但同属该机制（**零残留是运气，不是结构保证**）⇒ 同判据同守卫。

## 本文件的两类测试（都很重要）

1. **守卫有效**：真实残留形态 ⇒ 显式拒绝 + **零字节写入**（fail-closed）。
2. **★出口登记表完整**：新增 `str` 字段时**必须变红** —— 否则新出口静默泄漏。
   见 `test_guard_rejects_exactly_the_measured_outlets`。

## ★本文件与 `test_xlsx_writer.py` / `test_docx_writer.py` 的分工

那两份是**原任务的**测试（写入保真/可达性/签名对齐），**不动**。
本文件只测 task-73 新增的守卫 —— 独立文件让"守卫被删掉"这件事**一眼可见**
（而不是混在 400 行里的一个断言）。
"""

from __future__ import annotations

import dataclasses
import tempfile
import zipfile
from pathlib import Path

import pytest

from bonsai_office.artifacts import docx_writer as DW
from bonsai_office.artifacts import pptx_writer as PW
from bonsai_office.artifacts import xlsx_writer as XW
from bonsai_office.artifacts.content import (
    ChartContent,
    DeckContent,
    DocContent,
    SeriesContent,
    SheetContent,
    SlideContent,
    TableContent,
)

# ---------------------------------------------------------------------------
# run3 的**真实残留形态**（逐字照抄实测产物，不是编的）
# ---------------------------------------------------------------------------

#: `run3/eval-bst6_023-xlsx-113`：3 个 `{calc:sum(n1,n2)}万元` —— **带单位**。
#: ★带单位很重要：它证明"槽位后面还有字"也要被拦住（不是只匹配独立成格的槽位）。
_REAL_BST6 = ("{calc:sum(n1,n2)}万元", "{calc:sum(n4,n5)}天", "{calc:sum(n6,n7)}盒")

#: `run3/eval-sup-admin5_002`：3 个 5-id 求和（最长的那种）。
_REAL_ADMIN5 = "{calc:sum(n1,n2,n3,n4,n5)}"

#: `run3/eval-agr6_021-docx-048`：1 个 3-id 求和（**同行已有宿主算出的数值**）。
_REAL_AGR6 = "{calc:sum(n1,n2,n3)}"


def _sheet(cell: str, *, where: str = "rows") -> SheetContent:
    """把残留槽位放进指定出口的一张表。"""
    if where == "header":
        table = TableContent(header=("片区", cell), rows=(("南湾", "1"),))
    elif where == "caption":
        table = TableContent(header=("片区", "合计"), rows=(("南湾", "1"),), caption=cell)
    else:
        table = TableContent(header=("片区", "合计"), rows=(("南湾", cell),))
    return SheetContent(title="产量", blocks=(table,))


def _doc(cell: str, *, where: str) -> DocContent:
    """把残留槽位放进 docx 指定出口的一份文档。"""
    if where == "doc.title":
        return DocContent(
            title=cell,
            blocks=(SlideContent(slide_kind="content", title="节", paragraph="正文"),),
        )
    if where == "block.title":
        return DocContent(
            title="正常标题",
            blocks=(SlideContent(slide_kind="content", title=cell, paragraph="正文"),),
        )
    if where == "paragraph":
        return DocContent(
            title="正常标题",
            blocks=(SlideContent(slide_kind="content", title="节", paragraph=cell),),
        )
    if where == "bullets":
        return DocContent(
            title="正常标题",
            blocks=(SlideContent(slide_kind="content", title="节", bullets=(cell,)),),
        )
    if where in ("table.header", "table.rows", "table.caption"):
        if where == "table.header":
            table = TableContent(header=("片区", cell), rows=(("南湾", "1"),))
        elif where == "table.caption":
            table = TableContent(header=("片区", "合计"), rows=(("南湾", "1"),), caption=cell)
        else:
            table = TableContent(header=("片区", "合计"), rows=(("南湾", cell),))
        return DocContent(
            title="正常标题",
            blocks=(SlideContent(slide_kind="table", title="节", table=table),),
        )
    if where in ("chart.title", "chart.categories", "chart.series"):
        title, cats, name = "图题", ("甲", "乙", "丙"), "系列A"
        if where == "chart.title":
            title = cell
        elif where == "chart.categories":
            cats = (cell, "乙", "丙")
        else:
            name = cell
        return DocContent(
            title="正常标题",
            blocks=(
                SlideContent(
                    slide_kind="chart",
                    title="节",
                    chart=ChartContent(
                        chart_type="bar",
                        title=title,
                        categories=cats,
                        series=(SeriesContent(name=name, values=(1.0, 2.0, 3.0)),),
                    ),
                ),
            ),
        )
    raise AssertionError(f"未知出口 {where!r}")


# ---------------------------------------------------------------------------
# ① 复现真实残留形态 ⇒ 显式拒绝（验收标准 1）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cell", _REAL_BST6 + (_REAL_ADMIN5, _REAL_AGR6))
def test_xlsx_real_run3_residue_is_rejected(tmp_path: Path, cell: str):
    """★验收①：run3 的**真实**残留形态逐条复现 ⇒ `XlsxWriteError`。

    这三组字符串**逐字来自实测产物**（不是构造的），其中包括 run3 规模最大的
    `{calc:sum(n1,n2,n3,n4,n5)}` 与**带单位**的 `{calc:sum(n1,n2)}万元`。
    """
    out = tmp_path / "x.xlsx"
    with pytest.raises(XW.XlsxWriteError) as excinfo:
        XW.render_sheet(_sheet(cell), out)
    # 错误消息必须**点名是哪个槽位**（只报 True/False 无法定位，R-71）。
    # ⚠️ 断言的是**槽位本身**（`{calc:...}`），不是整个单元格文本 ——
    # `{calc:sum(n1,n2)}万元` 里 `万元` 是槽位**之后**的字，不属于槽位。
    # 我第一版断言了整个 cell，于是带单位的三个 case 全红 —— **那是我的断言错了，
    # 不是实现错了**（R-25：先核对变红的原因）。
    slot_only = cell[: cell.index("}") + 1]
    assert slot_only in str(excinfo.value), (
        f"错误消息未点名槽位 {slot_only!r}：{excinfo.value}"
    )


def test_xlsx_rejects_residue_in_every_outlet(tmp_path: Path):
    """槽位落在 header / rows / caption **任一**出口 ⇒ 都要拒绝。

    ★为什么必须逐出口测：守卫只扫 `rows` 的话，槽位进 `caption`
    （**会被写进产物成为表名**）就静默泄漏 —— 而"只测 rows"的测试**照样绿**。
    """
    for where in ("header", "rows", "caption"):
        with pytest.raises(XW.XlsxWriteError):
            XW.render_sheet(_sheet(_REAL_AGR6, where=where), tmp_path / f"{where}.xlsx")


def test_xlsx_rejection_writes_zero_bytes(tmp_path: Path):
    """★fail-closed 的**干净形态**：拒绝时**一个字节都不写**，连目录都不建。

    ## 为什么这条是独立的判据（不是"拒绝"的重复）

    "抛了异常"与"没留下东西"是**两件事**。若守卫放在 `workbook.save()` **之后**，
    产物文件**已经落在磁盘上**了，异常只是不让调用方拿到路径 ——
    而 runner 可能按"output/ 里有文件"就交付（run3 的 exit=1 正是这种形态）。
    ⇒ 必须断言**文件系统上没有痕迹**。
    """
    out_dir = tmp_path / "nested" / "output"
    out = out_dir / "x.xlsx"
    with pytest.raises(XW.XlsxWriteError):
        XW.render_sheet(_sheet(_REAL_AGR6), out)
    assert not out.exists(), "拒绝后仍留下了产物文件（守卫在写入之后 ⇒ fail-open）"
    assert not out_dir.exists(), "拒绝后仍创建了输出目录（守卫在 mkdir 之后）"


# ---------------------------------------------------------------------------
# ② docx 同判据（验收标准 2）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "where",
    [
        "doc.title",
        "block.title",
        "paragraph",
        "bullets",
        "table.header",
        "table.rows",
        "table.caption",
        "chart.title",
        "chart.categories",
        "chart.series",
    ],
)
def test_docx_rejects_residue_in_every_outlet(tmp_path: Path, where: str):
    """★验收②：docx 每个**会被写入产物**的出口都要拒绝（同判据同守卫）。

    ⚠️ run3 的 docx 产物**零残留** —— 所以这条测试**不是在复现缺陷**，
    而是在**钉住守卫存在**。零残留是运气（模型这次没往 docx 写槽位），
    不是结构保证；run4 若模型改了习惯就会复发。
    """
    with pytest.raises(DW.DocxWriteError) as excinfo:
        DW.render_doc(_doc(_REAL_AGR6, where=where), tmp_path / "x.docx")
    assert _REAL_AGR6 in str(excinfo.value), f"错误消息未点名槽位：{excinfo.value}"


def test_docx_rejection_writes_zero_bytes(tmp_path: Path):
    """docx 侧的 fail-closed 同样必须是"没留下痕迹"。"""
    out_dir = tmp_path / "nested" / "output"
    out = out_dir / "x.docx"
    with pytest.raises(DW.DocxWriteError):
        DW.render_doc(_doc(_REAL_AGR6, where="paragraph"), out)
    assert not out.exists(), "拒绝后仍留下了产物文件"
    assert not out_dir.exists(), "拒绝后仍创建了输出目录"


# ---------------------------------------------------------------------------
# ③ 负对照（验收标准 3，R-24）
# ---------------------------------------------------------------------------


def test_negative_control_without_guard_the_slot_really_reaches_the_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """★★负对照（R-24）：**关掉守卫** ⇒ 槽位原文**真的**进产物。

    ## 为什么这条是本文件最重要的证据

    本文件所有正面断言都只是"抛了错"。若守卫被误写成
    "永远抛错"（或 `render_sheet` 因为别的原因失败），那些测试**照样绿**。
    ⇒ 必须证明：**没有守卫时，缺陷确实会发生**。

    ## 判据（与 run3 实测形态逐字对齐）

    关掉守卫后，产物 XML 里出现
    `<c r=".." t="inlineStr"><is><t>{calc:sum(n1,n2,n3)}</t>` —— **正是 run3 的形态**。

    ⚠️ 用 `monkeypatch`（**不改源码**，R-26）。
    ⚠️ 同时**必须**断言"关掉后确实写成功"——否则"没进产物"可能只是因为
    写入在别处失败了，那这条负对照就没有分辨力。
    """
    monkeypatch.setattr(XW, "assert_no_slot_residue", lambda *a, **k: None)
    out = tmp_path / "no_guard.xlsx"
    XW.render_sheet(_sheet(_REAL_AGR6), out)  # ★必须成功，否则本测试无分辨力
    assert out.exists(), "关掉守卫后写入失败了 ⇒ 本负对照失去分辨力"

    sheet_xml = zipfile.ZipFile(out).read("xl/worksheets/sheet1.xml").decode("utf-8")
    assert _REAL_AGR6 in sheet_xml, (
        f"关掉守卫后槽位**仍未**进产物（{sheet_xml[:300]!r}）"
        "⇒ 说明守卫不是载荷，或者缺陷版本没被真正重建"
    )
    # ★与 run3 的产物形态逐字对齐（inlineStr 里的 <t>）
    assert "<is><t>" in sheet_xml, "产物形态与 run3 实测不符"


def test_negative_control_docx_without_guard_the_slot_reaches_the_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """docx 侧同款负对照：关掉守卫 ⇒ 槽位进 `word/document.xml`。"""
    monkeypatch.setattr(DW, "assert_no_slot_residue", lambda *a, **k: None)
    out = tmp_path / "no_guard.docx"
    DW.render_doc(_doc(_REAL_AGR6, where="paragraph"), out)
    assert out.exists(), "关掉守卫后写入失败了 ⇒ 本负对照失去分辨力"
    document_xml = zipfile.ZipFile(out).read("word/document.xml").decode("utf-8")
    assert _REAL_AGR6 in document_xml, (
        "关掉守卫后槽位**仍未**进 docx 产物 ⇒ 守卫不是载荷"
    )


# ---------------------------------------------------------------------------
# ④ 向后兼容（验收标准 4，R-55）
# ---------------------------------------------------------------------------


def test_xlsx_without_slots_is_unchanged(tmp_path: Path):
    """无槽位输入 ⇒ 走现有路径，**零变化**（表名/计数/可回读性都正常）。"""
    sheet = SheetContent(
        title="各片区产量",
        blocks=(
            TableContent(
                header=("片区", "面积", "产量", "亩产"),
                rows=(("南湾", "4440", "2762.6", "622.2"),),
                caption="各片区产量",
            ),
        ),
    )
    out = tmp_path / "ok.xlsx"
    result = XW.render_sheet(sheet, out)
    assert out.exists()
    # ⚠️ 表名来自 **`table.caption`**，不是 `SheetContent.title`
    # （实测：`SheetContent.title` **从未被写入产物** —— 见回报里的"静默丢弃"缺陷）。
    assert result.sheet_names == ("各片区产量",), f"表名被改变：{result.sheet_names}"
    # 逐格核对：表头 4 格（片区/面积/产量/亩产）全文本，数据行 1 文本（南湾）
    # + 3 数值（4440/2762.6/622.2）⇒ 数值 3 / 文本 5。
    # ⚠️ 我第一版写成"数值 4 / 文本 4"，实测是 3/5 ——
    # **我的算术错了，不是实现错了**（R-25：先核对变红的原因）。
    assert result.numeric_cells == 3, f"数值格计数变了：{result.numeric_cells}"
    assert result.text_cells == 5, f"文本格计数变了：{result.text_cells}"
    # 回读仍可工作（守卫不得破坏证据链）。
    # ★按**真实回读结构**断言（`SheetRoundTripView.rows` 是逐格值的嵌套元组），
    # 不靠 `str(view)` 的字符串包含 —— 后者把"结构对不对"降级成"文本里有没有这几个字"。
    views = XW.read_sheet_views(out)
    assert len(views) == 1, f"回读张数不对：{len(views)}"
    assert views[0].name == "各片区产量", f"回读表名不对：{views[0].name}"
    assert views[0].rows[1] == ("南湾", 4440, 2762.6, 622.2), (
        f"数据行回读不对（数值必须仍是数值，不是文本）：{views[0].rows[1]!r}"
    )


def test_docx_without_slots_is_unchanged(tmp_path: Path):
    """docx 同款：无槽位 ⇒ 零变化。"""
    doc = DocContent(
        title="正常文档",
        blocks=(
            SlideContent(
                slide_kind="content", title="第一节", paragraph="正文内容", bullets=("要点一",)
            ),
        ),
    )
    out = tmp_path / "ok.docx"
    result = DW.render_doc(doc, out)
    assert out.exists()
    assert list(result.block_titles) == ["第一节"], f"块标题变了：{result.block_titles}"
    views = DW.read_doc_views(out)
    assert any("正文内容" in "".join(v.paragraphs) for v in views), "回读失败"


def test_guard_does_not_fire_on_innocent_braces(tmp_path: Path):
    """★R-55 反面：**无辜的花括号**不得被拒（守卫要敏感，但不能过敏）。

    真实材料里出现 `{}` 很常见（如 `{}` 占位、数学集合、模板文字）。
    若守卫写成 `"{" in text`，就会拒绝大量正常输入 = 过度收紧。
    判据：只有 `{num:` / `{calc:` **形态**才拦。

    ⚠️ 但**写坏的槽位**（`{calc:sum(}`）**要拦** —— 那种东西同样不该交付，
    而精确文法（`SLOT_TEXT_RE`）恰恰匹配不到它。故本守卫刻意比文法宽。
    """
    innocents = ("集合{1,2,3}", "空对象 {}", "代码 { }", "花括号 } 不配对", "100%")
    for text in innocents:
        sheet = SheetContent(
            title="正常",
            blocks=(TableContent(header=("片区", "说明"), rows=(("南湾", text),)),),
        )
        XW.render_sheet(sheet, tmp_path / "innocent.xlsx")  # 不得抛错

    # 反向：写坏的槽位**必须**被拦（宽判据的价值所在）
    broken = SheetContent(
        title="正常",
        blocks=(TableContent(header=("片区", "合计"), rows=(("南湾", "{calc:sum(}"),)),),
    )
    with pytest.raises(XW.XlsxWriteError):
        XW.render_sheet(broken, tmp_path / "broken.xlsx")


# ---------------------------------------------------------------------------
# ⑤ ★出口登记表完整性（防"新增字段 ⇒ 静默泄漏"）
# ---------------------------------------------------------------------------


def _artifact_text(path: Path) -> str:
    """产物里全部 XML 文本（去 XML 转义后拼接）—— 供"字段到底进没进产物"实测用。"""
    import html  # noqa: PLC0415

    with zipfile.ZipFile(path) as zf:
        raw = "".join(
            zf.read(name).decode("utf-8", "ignore")
            for name in zf.namelist()
            if name.endswith((".xml", ".rels"))
        )
    return html.unescape(raw)


def _marker_reaches_xlsx(field: str) -> bool:
    """★实测：把标记放进 `TableContent` 的该字段，看它**是否真的进产物**。

    用**无非法字符**的标记（`ZZSLOTQQ`），否则会被 `_clean_title` 清洗掉、
    把"这是出口"误判成"不是出口"（我踩过：`{num:MARK}` 的 `:` 被吃掉）。

    返回 False 时**必须**区分「不是出口」与「是出口但被清洗」——
    故同时返回落点信息由调用方看 `sheet_names`。
    """
    marker = "ZZSLOTQQ"
    if field == "header":
        table = TableContent(header=(marker,), rows=(("r",),))
    elif field == "rows":
        table = TableContent(header=("H",), rows=((marker,),))
    elif field == "caption":
        table = TableContent(header=("H",), rows=(("r",),), caption=marker)
    elif field == "total_row_spec":
        return False  # 结构化 spec：不直接进单元格（列为非文本字段，见下）
    elif field == "aggregation_derivation":
        table = TableContent(header=("H",), rows=(("r",),), aggregation_derivation=marker)
    else:
        raise AssertionError(f"未知 TableContent 字段 {field!r}")
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "m.xlsx"
        try:
            XW.render_sheet(SheetContent(title="T", blocks=(table,)), out)
        except XW.XlsxWriteError:
            # 写入被拒 ⇒ 产物不存在 ⇒ 该标记当然**没**进产物。
            # ⚠️ 必须捕获：否则"守卫过度收紧"时本函数抛裸异常、
            # 调用方拿不到"过度收紧"这个诊断（我踩过：nc3 只报裸异常）。
            return False
        return marker in _artifact_text(out)


def _marker_reaches_docx(field: str) -> bool:
    """★实测：把标记放进 `SlideContent` 的该字段，看它**是否真的进产物**。"""
    marker = "ZZSLOTQQ"

    def _doc_with(**kw):
        return DocContent(
            title="T",
            blocks=(SlideContent(slide_kind=kw.pop("slide_kind", "content"), title="节", **kw),),
        )

    if field == "speaker_notes":
        doc = _doc_with(paragraph="正文", speaker_notes=marker)
    elif field == "title":
        doc = DocContent(
            title="T",
            blocks=(SlideContent(slide_kind="content", title=marker, paragraph="正文"),),
        )
    elif field == "paragraph":
        doc = _doc_with(paragraph=marker)
    elif field == "bullets":
        doc = _doc_with(bullets=(marker,))
    elif field == "slide_kind":
        return False  # 枚举字段，__post_init__ 已挡非法值（见下）
    elif field in ("table", "chart"):
        return False  # 嵌套对象：其内部字段另行逐个实测
    else:
        raise AssertionError(f"未知 SlideContent 字段 {field!r}")
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "m.docx"
        try:
            DW.render_doc(doc, out)
        except DW.DocxWriteError:
            return False  # 同上：被拒 ⇒ 标记没进产物
        return marker in _artifact_text(out)


#: ★「不进产物」豁免表 —— 每一条都由**实测**或**结构**支撑，不是猜的。
#:
#: 值 = 依据。`test_guard_rejects_exactly_the_measured_outlets` 会用
#: `_marker_reaches_*` **重新实测**并与之对账 ⇒ 这份表一旦过期就会变红。
_NOT_AN_OUTLET: dict[str, str] = {
    "aggregation_derivation": "实测：注入标记后产物里搜不到（xlsx/docx 都丢弃它）",
    "speaker_notes": "实测：docx 不写它；pptx 会写 notesSlide，故 pptx 清单里有",
    "slide_kind": "__post_init__ 白名单枚举，非法值直接 ValueError（无法注入自由文本）",
    "table": "嵌套对象，非文本载体；其 header/rows/caption 逐个实测",
    "chart": "嵌套对象，非文本载体；其 title/categories/series 逐个实测",
    "total_row_spec": "结构化 spec，不直接写入单元格",
}


def _guard_rejects_xlsx(field: str) -> bool:
    """★实测：把**真槽位**放进 `TableContent` 的该字段，看**守卫是否真的拒绝**。

    ⚠️ 这里调的是**守卫本身**（`render_sheet`），不是比对一张手写清单 ——
    只有这样，"清单漏了 caption" 之类的缺陷才会真的让测试变红。
    """
    slot = "{calc:sum(n1,n2)}"
    if field == "header":
        table = TableContent(header=(slot,), rows=(("r",),))
    elif field == "rows":
        table = TableContent(header=("H",), rows=((slot,),))
    elif field == "caption":
        table = TableContent(header=("H",), rows=(("r",),), caption=slot)
    elif field == "aggregation_derivation":
        table = TableContent(header=("H",), rows=(("r",),), aggregation_derivation=slot)
    elif field in ("total_row_spec",):
        return False  # 结构化 spec，构造槽位无意义（见豁免表）
    else:
        raise AssertionError(f"未知 TableContent 字段 {field!r}")
    with tempfile.TemporaryDirectory() as td:
        try:
            XW.render_sheet(SheetContent(title="T", blocks=(table,)), Path(td) / "g.xlsx")
        except XW.XlsxWriteError:
            return True
    return False


def _guard_rejects_docx(field: str) -> bool:
    """★实测：把**真槽位**放进 `SlideContent` 的该字段，看**守卫是否真的拒绝**。"""
    slot = "{calc:sum(n1,n2)}"
    if field == "speaker_notes":
        doc = DocContent(
            title="T",
            blocks=(SlideContent(slide_kind="content", title="节", paragraph="正", speaker_notes=slot),),
        )
    elif field == "title":
        doc = DocContent(title="T", blocks=(SlideContent(slide_kind="content", title=slot, paragraph="正"),))
    elif field == "paragraph":
        doc = DocContent(title="T", blocks=(SlideContent(slide_kind="content", title="节", paragraph=slot),))
    elif field == "bullets":
        doc = DocContent(title="T", blocks=(SlideContent(slide_kind="content", title="节", bullets=(slot,)),))
    elif field in ("slide_kind", "table", "chart"):
        return False  # 见豁免表（枚举 / 嵌套对象）
    else:
        raise AssertionError(f"未知 SlideContent 字段 {field!r}")
    with tempfile.TemporaryDirectory() as td:
        try:
            DW.render_doc(doc, Path(td) / "g.docx")
        except DW.DocxWriteError:
            return True
    return False


def test_guard_rejects_exactly_the_measured_outlets():
    """★★守卫拒绝的字段集合 == **实测会进产物**的字段集合（真正的差分判据）。

    ## 判据（每个字段两把尺子，必须一致）

    1. **可达性实测**：注入无非法字符的标记，看是否出现在产物 XML 里。
    2. **守卫实测**：注入真槽位，看写入器是否抛错。

    两者必须**逐字段一致**：

    | 可达 | 守卫拒绝 | 判定 |
    |---|---|---|
    | ✅ | ✅ | 正确 |
    | ✅ | ❌ | ★**静默泄漏**（新出口没人守）← 必须变红 |
    | ❌ | ✅ | ★**过度收紧**（拒绝产物干净的输入，R-55）← 必须变红 |

    ## 为什么这条比"比对手写清单"强

    我前两版都比对过一张手写清单 —— 那样**清单和清单比**，
    清单漏项时两边一起错，测试照样绿（R-50：两处登记表一致 ≠ 正确）。
    本版两把尺子**独立**：一个读产物 XML，一个看异常，任何一侧漂移都会变红。
    """
    mismatches: list[str] = []
    checked = 0

    for name in (f.name for f in dataclasses.fields(TableContent)):
        if name in _NOT_AN_OUTLET:
            reaches, rejects = False, _guard_rejects_xlsx(name)
        else:
            reaches, rejects = _marker_reaches_xlsx(name), _guard_rejects_xlsx(name)
        checked += 1
        if reaches != rejects:
            kind = "静默泄漏（进产物但守卫不拒）" if reaches else "过度收紧（被拒但不进产物）"
            mismatches.append(f"TableContent.{name}: {kind}")

    for name in (f.name for f in dataclasses.fields(SlideContent)):
        if name in _NOT_AN_OUTLET:
            reaches, rejects = False, _guard_rejects_docx(name)
        else:
            reaches, rejects = _marker_reaches_docx(name), _guard_rejects_docx(name)
        checked += 1
        if reaches != rejects:
            kind = "静默泄漏（进产物但守卫不拒）" if reaches else "过度收紧（被拒但不进产物）"
            mismatches.append(f"SlideContent.{name}: {kind}")

    assert checked >= 11, f"只对账了 {checked} 个字段 ⇒ 分母异常（R-32）"
    assert mismatches == [], (
        "★出口登记与守卫行为不一致：\n  " + "\n  ".join(mismatches)
        + "\n\n修法：进产物的字段必须加进 `_table_text_outlets()` / "
        "`block_text_outlets()`；不进产物的字段不得加入（否则过度收紧）。"
    )


def test_negative_control_the_reachability_probe_really_discriminates():
    """★负对照（R-24）：上面那条对账测试的**探针本身**必须有分辨力。

    若 `_marker_reaches_*` 永远返回 `False`（探针坏了），对账测试会把
    "静默泄漏"误判成"清单过期"—— 结论错一半，而它**照样绿**。
    ⇒ 必须证明探针在**已知出口**上返回 True、在**已知非出口**上返回 False。
    """
    # 已知会进产物（真实出口）
    for name in ("header", "rows", "caption"):
        assert _marker_reaches_xlsx(name) is True, (
            f"探针在已知出口 TableContent.{name} 上返回 False ⇒ 探针失效"
        )
    for name in ("title", "paragraph", "bullets"):
        assert _marker_reaches_docx(name) is True, (
            f"探针在已知出口 SlideContent.{name} 上返回 False ⇒ 探针失效"
        )
    # 已知不进产物（标记注入实测）
    assert _marker_reaches_xlsx("aggregation_derivation") is False
    assert _marker_reaches_docx("speaker_notes") is False


# ---------------------------------------------------------------------------
# ⑥ 三处粗筛判据必须一致（R-50：同一判据不得有两份形态）
# ---------------------------------------------------------------------------


def test_slot_residue_regex_is_identical_across_all_three_writers():
    """★pptx/xlsx/docx 三处的槽位粗筛必须**逐字相同**。

    R-50：「有没有登记不是判据，两处登记表是否一致才是」。
    若三份形态漂移，就会出现"pptx 拦得住、xlsx 拦不住"这类不对称 ——
    而**没有任何测试会因此变红**（每处各自测自己）。
    """
    # ★判据是"**同一个对象**"（`is`）而不是"pattern 字符串相等"。
    #
    # ⚠️ 我起初以为 `is` 比字符串相等**更严**，**实测并非如此**：
    # `re.compile` 对同一 pattern 返回**缓存的同一对象**（实测 `a is b == True`），
    # 故"字符串相等"与"同一对象"在当前实现下**等价**。
    # ⇒ 用 `is` 的真实好处是**语义直白**（"共用同一个 pattern"就是结构上不可能漂移），
    #   而不是"更严"。**不夸大判据强度**（R-59）。
    #
    # ⇒ 真正有分辨力的是负对照 `nc5`：把 xlsx 换成**形态略异**的副本
    #   （漏了 `\s*`）⇒ 本测试变红。若只换一份**逐字相同**的副本，
    #   由于 `re` 缓存，`is` **照样成立**、测试**照样绿** —— 那不是测试失效，
    #   而是"两份逐字相同的正则"在 Python 里本来就是同一个对象，
    #   故它对"漂移风险"确实没有分辨力（漂移必须是**形态差异**才叫漂移）。
    assert XW.SLOT_RESIDUE_RE is PW._SLOT_MAYBE_RE, (
        "xlsx 的槽位粗筛不是 pptx 的同一对象 ⇒ 存在两份形态（R-50 违例）"
    )
    assert DW.SLOT_RESIDUE_RE is PW._SLOT_MAYBE_RE, (
        "docx 的槽位粗筛不是 pptx 的同一对象 ⇒ 存在两份形态（R-50 违例）"
    )


def test_writers_do_not_depend_on_the_model_layer():
    """★分层（宪法 6.2）：xlsx/docx 写入器**不得**引用 model 层异常。

    C1 裁定的同款纪律（pptx 侧已由 AST 钉住）：产物层与 model 层**零耦合**，
    `ModelOutputInvalid` **不得**出现在写入器里。
    """
    import ast  # noqa: PLC0415

    for module, path in ((XW, XW.__file__), (DW, DW.__file__)):
        tree = ast.parse(Path(path).read_text(encoding="utf-8"))
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.add(node.module or "")
                names.update(f"{node.module}.{a.name}" for a in node.names)
            elif isinstance(node, ast.Name):
                names.add(node.id)
        offenders = sorted(n for n in names if "ModelOutputInvalid" in n or ".model" in n)
        assert offenders == [], (
            f"{module.__name__} 引用了 model 层（宪法 6.2 违例）：{offenders}"
        )


# ---------------------------------------------------------------------------
# ⑦ ★端到端：退出码必须是 3（这是用户真正看得见的那一层）
# ---------------------------------------------------------------------------


def test_end_to_end_slot_residue_makes_the_run_exit_3(tmp_path: Path):
    """★★端到端判据：xlsx 残留槽位 ⇒ **整体退出码 3**（不是 1、更不是 0）。

    ## 为什么这条不可省（本文件前面所有测试都够不到它）

    前面测的是"写入器抛 `XlsxWriteError`"。但用户看到的不是异常，是**退出码**：
    run3 的真实缺陷形态是 **exit=1（产物已交付）且无门禁报红** —— 即 fail-open。
    即使写入器抛了错，`_dispatch_item_isolated` **会兜住它**（这是 T058 的隔离设计，
    本身正确：一个条目失败不该让别的条目产物丢失）。
    ⇒ **"写入器抛错"到"退出码为 3"之间有一段接线**，
    这段接线没有任何别的地方在测。若它断了，缺陷以**新的形态**复发：
    写入器拒绝了、条目静默消失、整体仍然退出 0 或 1。

    ## 用真代码，不伪造接线

    - `ChecklistItem`：**真**类型（我第一版用自制 stub，撞上 `constraints` 属性缺失
      —— **那是我的器材错，不是上游缺陷**，R-25）。
    - `dispatch_item` / `_dispatch_item_isolated`：**真**函数（被测对象就是它）。
    - 只把**内容提供者**换成替身（直接喂一份带槽位的 `SheetContent`），
      这是"环境"层面的替身，符合本仓库既有的替身边界约定。
    """
    from bonsai_office import cli as cli_module  # noqa: PLC0415
    from bonsai_office.config import EXIT_RUNTIME_ERROR  # noqa: PLC0415
    from bonsai_office.orchestration.checklist import ChecklistItem  # noqa: PLC0415

    slotted = SheetContent(
        title="产量",
        blocks=(
            TableContent(
                header=("片区", "合计"),
                # ★run3 的真实形态：同行已有宿主通道算出的数值，只有这一格留槽位
                rows=(("南湾", "2762.6"), ("北岭", _REAL_AGR6)),
            ),
        ),
    )
    item = ChecklistItem(id="xlsx-01", artifact_type="xlsx")

    # ① 隔离层把写入器异常变成"失败说明"，**不**穿出（T058 的正确行为）
    result, failure = cli_module._dispatch_item_isolated(
        item,
        request_text="做个表",
        workdir=tmp_path,
        output_dir=tmp_path / "output",
        materials_dir=None,
        router=None,
        content=slotted,  # ★只替身"内容"这一层环境
    )
    assert failure is not None, (
        "条目失败被隔离层吞掉了 ⇒ 缺陷以新形态复发："
        "写入器拒绝了，但整体退出码不会变 3（run3 的 fail-open 正是这种形态）"
    )
    # ② 失败原因**如实**带上写入器异常（R-92：隔离 ≠ 掩盖）
    assert "XlsxWriteError" in failure, f"失败原因未如实记录：{failure}"
    assert _REAL_AGR6 in failure, f"失败原因未点名槽位：{failure}"
    # ③ 产物**不得**落盘（fail-closed 的干净形态；run3 的缺陷正是"产物已交付"）
    produced = list((tmp_path / "output").glob("*.xlsx")) if (tmp_path / "output").exists() else []
    assert produced == [], f"拒绝后仍产出了文件：{produced}"
    # ④ 退出码约定：运行时类失败 ⇒ 3（`cli.py:677-683`）
    assert EXIT_RUNTIME_ERROR == 3, "退出码约定变了（本测试的前提）"


# ---------------------------------------------------------------------------
# ⑧ ★为什么守卫必须在【写入器】而不在门禁（本任务的层位置论证）
# ---------------------------------------------------------------------------


def test_negative_control_without_guard_no_gate_reports_the_residue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """★★负对照 + **层位置论证**：没有写入器守卫时，**门禁对槽位残留完全无感**。

    ## 这条测试回答的问题

    Lead 已裁定"门禁侧不加新检查项"（模板残留由 `instruction_echo` 覆盖文本、
    xlsx 单元格由写入器入口守卫负责）。本测试把这条裁定的**依据**钉成证据：

    关掉写入器守卫后，产物**照样落盘**（含槽位原文），
    而**没有任何门禁检查提到它** ⇒ 缺陷对门禁**不可见**。
    这正是 run3 的 fail-open 成因：**exit=1、无门禁报红、产物已交付**。

    ## 判据

    1. 关掉守卫 ⇒ 产物文件**确实存在**于 `output/`（否则本负对照无分辨力）。
    2. 产物里**确实**有槽位原文（与 run3 实测形态一致）。
    3. 门禁返回的**全部**检查项原因文本里，**不含**该槽位
       ⇒ 门禁不是"看到了但判 pass"，而是**根本没看这个维度**。

    ⚠️ 第 3 条是"门禁**不**覆盖此维度"的证据，**不是**"门禁有缺陷"的指控 ——
    门禁没被要求做这件事（Lead 裁定）。本测试的意义是：
    **若去掉写入器守卫，整条管线里没有任何东西会拦住它** ⇒ 层位置正确。

    ⚠️ 用固定 materials 缺失的环境（`materials_dir=None`），
    故条目会因 `provenance=not_checked` 被拒 —— 但那与槽位**无关**。
    因此本测试**不**断言条目状态（那会与槽位混淆），只断言
    "产物落盘 + 门禁文本里没有槽位"这两件与槽位直接相关的事。
    """
    # ★R-185 之后拦住残留槽位的**有两道**：替换（`substitute_table_slots`）
    # 与残留守卫（`assert_no_slot_residue`）。负对照要构造"什么都不拦"的状态，
    # 必须**同时**关掉 —— 只关守卫时替换会先抛错，产物压根不落盘，负对照失去分辨力。
    monkeypatch.setattr(XW, "assert_no_slot_residue", lambda *a, **k: None)
    monkeypatch.setattr(XW, "substitute_table_slots", lambda table, table_map: table)

    from bonsai_office import cli as cli_module  # noqa: PLC0415
    from bonsai_office.orchestration.checklist import ChecklistItem  # noqa: PLC0415

    slotted = SheetContent(
        title="产量",
        blocks=(
            TableContent(
                header=("片区", "合计"),
                rows=(("南湾", "2762.6"), ("北岭", _REAL_AGR6)),
            ),
        ),
    )
    item = ChecklistItem(id="xlsx-01", artifact_type="xlsx")
    result, failure = cli_module._dispatch_item_isolated(
        item,
        request_text="做个表",
        workdir=tmp_path,
        output_dir=tmp_path / "output",
        materials_dir=None,
        router=None,
        content=slotted,
    )

    # ① 关掉守卫后产物**真的**落盘（否则本负对照失去分辨力）
    produced = sorted((tmp_path / "output").glob("*.xlsx"))
    assert produced, (
        "关掉守卫后产物**没有**落盘 ⇒ 本负对照无分辨力（写入在别处失败了）"
    )
    assert failure is None, f"关掉守卫后仍报运行时失败：{failure}"

    # ② 产物里**确实**是槽位原文（与 run3 实测形态一致）
    artifact_text = _artifact_text(produced[0])
    assert _REAL_AGR6 in artifact_text, "关掉守卫后产物里没有槽位 ⇒ 前提不成立"

    # ③ ★门禁**完全**没提到这个槽位
    reasons = " ".join(
        str(dict(r).get("reason", "")) for r in (getattr(result, "rejections", ()) or ())
    )
    checks = getattr(result, "checks", None) or ()
    all_text = reasons + " ".join(
        str(getattr(c, "reason", "")) for c in checks
    )
    assert _REAL_AGR6 not in all_text and "槽位" not in all_text, (
        "★门禁**居然**提到了槽位残留 —— 那说明门禁这一层会拦住它，"
        "本测试的『层位置论证』前提变了（应对照 Lead 的裁定复核，而不是直接改测试）"
    )



# ---------------------------------------------------------------------------
# ⑨ ★pptx 对「非法文法形态」的覆盖缺口（我在写本任务时**实测发现**）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "malformed",
    ["{calc:k1}", "{calc:sum(n1,n2}", "{num:", "{calc:foo(n1)}"],
)
def test_pptx_malformed_slot_forms_are_a_known_uncovered_gap(malformed: str):
    """★★**实测发现**：pptx（已冻结）对「非法文法形态」的槽位**不拦、不替换、写进产物**。

    ## 这个缺口是怎么来的（两处的判据不同）

    `pptx_writer` 的写法是**先替换、后按精确文法复查**：

    ```
    rendered = render_slots_in_text(text, table)          # 只换「合法文法」能匹配的
    leftover = _find_leftover_slot(rendered, SLOT_TEXT_RE)  # ★精确文法复查
    if leftover: raise PptxWriteError(...)
    ```

    ⇒ 若槽位**根本不匹配精确文法**（`{calc:k1}`：`k1` 不是 `sum|avg|pct|diff`），
    `render_slots_in_text` 换了 `0` 处（它按精确文法找），
    而 `_find_leftover_slot` **也按精确文法找** ⇒ 同样找不到
    ⇒ **两边都没看见它，于是原文进产物**。

    ## 为什么本任务的两份守卫**没有**这个问题

    xlsx/docx 用的是**粗筛**（`{num:` / `{calc:` 形态）做**入口拒绝**，
    判据是"像不像槽位"，刻意比精确文法**宽** ⇒ 把写坏的形态一并拦住。

    ## ★这条测试的定位：**钉住已知缺口，不是修它**

    Lead 的裁定是「**不**动 `pptx_writer.py`」（已验收冻结，且扩宽它的判据属 R-55
    边界变更，须由 Lead 另行裁定）。故本测试**记录并钉住**这个不对称：
    若将来有人扩宽 pptx 的判据，本测试会变红 ⇒ 提醒他同步更新结论，
    而不是让这条"已知缺口"悄悄变成一句**过期的假话**（R-79）。

    ⚠️ 因此本测试**断言缺口存在**（`leaked is True`）——
    这不是"期望缺陷"，而是**把观察写成可复现的判据**，
    并明确标注它**不在** task-73 的修复范围内。
    """
    deck = DeckContent(
        title="T",
        slides=(SlideContent(slide_kind="content", title="节", paragraph=malformed),),
    )
    table = {
        "n1": {"value": "35.30", "display": "35.30万元", "origin": "materials"},
        "n2": {"value": "18.60", "display": "18.60万元", "origin": "materials"},
    }
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "d.pptx"
        PW.render_deck(deck, out, number_table=table)  # 不抛错
        text = _artifact_text(out)
        assert "{calc" in text or "{num" in text, (
            f"★pptx **居然**拦住了非法文法形态 {malformed!r} —— "
            "那说明 pptx 的判据被扩宽过，本测试记录的『已知缺口』已失效，"
            "必须更新结论并通知 Lead（不得让过期结论留在文件里，R-79）"
        )

    # 对照组：**同一形态在我们负责的两个写入器上是被拦住的**（这才是 task-73 的成果）
    with pytest.raises(XW.XlsxWriteError):
        XW.render_sheet(
            SheetContent(
                title="T",
                blocks=(TableContent(header=("H",), rows=((malformed,),)),),
            ),
            Path(tempfile.mkdtemp()) / "x.xlsx",
        )
    with pytest.raises(DW.DocxWriteError):
        DW.render_doc(
            DocContent(
                title="T",
                blocks=(SlideContent(slide_kind="content", title="节", paragraph=malformed),),
            ),
            Path(tempfile.mkdtemp()) / "x.docx",
        )


# ---------------------------------------------------------------------------
# ⑨ ★跨层 E2E（Lead 裁定 2026-10-15）：docx / xlsx 走**真实 dispatch**
#
# ## 为什么必须补这一节（R-52：实现存在但不可达 = 尚未实现）
#
# 本文件前面所有测试都**直接**调 `render_sheet` / `render_doc`。
# 那只证明"守卫本身会拒"，**不证明真实管线会让它上岗** ——
# 若 `dispatch` 换成别的调用路径（或适配层把内容形态改了），
# 守卫就永远不被触发，而上面所有测试**照样全绿**。
#
# ⚠️ **pptx 有这条、docx/xlsx 没有** —— 这是 Lead 裁定的真缺口。
#    pptx 版见 `tests/test_pptx_slot.py::test_real_dispatch_link_substitutes_and_verifies`。
#
# ## 三件一起断言（缺一条就会放过一种失败形态）
#
#   ① 真实 dispatch 遇槽位 ⇒ **必须抛**（fail-closed，不是静默交付）；
#   ② 失败原因**不得**把槽位原文当作"已交付内容"（R-92：隔离 ≠ 掩盖）；
#   ③ **`total_row_spec` 通道不得被误伤** —— 它是宿主的结构化通道
#      （`total_column_index`/`addends` 是**列下标整数**，不是文本），
#      守卫**不得**因它存在而拒绝合法产物（R-55 防过度收紧）。
#      ★eval-curator 已实测过豁免，本测试把它**钉进判据**。
# ---------------------------------------------------------------------------


def _sheet_contract(rows: tuple[tuple[str, ...], ...], *, header: tuple[str, ...] | None = None):
    """构造**契约形态**（`kind` + `blocks`）的 xlsx 条目 —— 走真实 `xlsx_from_item`。"""
    return {
        "kind": "xlsx",
        "title": "产量",
        "blocks": [
            {
                "type": "table",
                "header": list(header or ("片区", "合计")),
                "rows": [list(r) for r in rows],
            }
        ],
    }


def _docx_contract(text: str):
    """构造**契约形态**的 docx 条目 —— 走真实 `doc_from_item`。

    ⚠️ block 必须同时有 `type`（`doc_from_item` 据此分派）—— 我第一次
    只写 `slide_kind` 就被以"block 类型是 None"拒掉（R-25：那是夹具错，不是缺陷）。
    """
    return {
        "kind": "docx",
        "title": "汇报",
        "blocks": [{"type": "paragraph", "text": text}],
    }


@pytest.mark.parametrize("artifact_type", ["xlsx", "docx"])
def test_real_dispatch_rejects_slot_residue_instead_of_delivering_it(
    tmp_path: Path, artifact_type: str
):
    """★① + ②：真实 `dispatch_item` 遇槽位 ⇒ **用户拿不到带槽位的产物**。

    ## 为什么这条不可省（run3 的真实缺陷形态）

    run3 的缺陷是 **exit=1 且产物已交付、无门禁报红** —— 即 fail-open：
    用户拿到的 xlsx 里赫然写着 `{calc:sum(n1,n2,n3)}`。
    "守卫会拒"与"真实管线不交付它"之间**隔着适配层与调用路径**，
    本测试测的正是那段。

    ## ★断言的是【结果】不是【实现】（Lead 2026-10-15 裁定 = 方案 A）

    槽位缺陷可能被**两条防线**中的任意一条拦下，而两者的**表现形态不同**：

      | 防线 | 谁拦 | 表现 |
      |---|---|---|
      | 1 · 写入器守卫（本文件主角）| `render_sheet`/`render_doc` | **抛** `XlsxWriteError`/`DocxWriteError` |
      | 2 · 契约层结构不变量（结构不变量批）| `*_from_item()` 适配层 | **不抛** —— `dispatch_item` 捕获后**返回** `DispatchResult`（`check="content_adaptation"`）|

    ⚠️ **防线 2 不抛异常**（`dispatch.py:932` 显式 catch `ItemContentRejected`，
    因为"这一条不合格"是 `dispatch_item` 的**正常返回值**之一，不是调用者的异常）。
    ⇒ 若本测试写死 `pytest.raises(XlsxWriteError)`，防线 2 上线后它**必然变红**
      —— 但那是**上游接管了**，不是守卫坏了。
    ⇒ 若只写 `pytest.raises(ItemContentRejected)` 同样错（防线 2 根本不抛它）。
    ⇒ **故两个分支都要接受**，只断言**结果**（用户拿不到带槽位的产物）：
      ① 必须是**有意拒绝**（不是任意崩溃）；② 错误里**点名槽位**（R-71）；
      ③ **产物不得落盘**（fail-closed 的干净形态）。
    三条在**任何防线组合**下都成立 ⇒ 防线演进不需改本测试，两条都失效时照样变红。

    ⚠️ ①的允许集合**不是**"随便什么异常都算"：`pytest.raises(Exception)` 会让
    一个拼错的 `AttributeError` 也绿灯。故显式限定为**有意的拒绝**。
    """
    from bonsai_office.artifacts import docx_writer as _DW  # noqa: PLC0415
    from bonsai_office.artifacts import xlsx_writer as _XW  # noqa: PLC0415
    from bonsai_office.orchestration import dispatch as _dispatch  # noqa: PLC0415
    from bonsai_office.orchestration.checklist import ChecklistItem  # noqa: PLC0415

    out_dir = tmp_path / "output"
    item = ChecklistItem(id=f"{artifact_type}-01", artifact_type=artifact_type)

    # 契约形态由**适配层**转成内容对象 —— 于是 `xlsx_from_item`/`doc_from_item`
    # 也在这条链路的判据覆盖内（不是只有写入器）
    if artifact_type == "xlsx":
        contract = _sheet_contract((("南湾", _REAL_AGR6),))
    else:
        contract = _docx_contract(f"两片区合计{_REAL_AGR6}万元。")

    #: 允许的"有意拒绝"异常 —— 防线 1（写入器守卫）的形态。
    #: **刻意不含** `Exception`：那会把任意崩溃也当通过。
    allowed_exc = (_XW.XlsxWriteError, _DW.DocxWriteError)

    def _rejection_text() -> tuple[str, str]:
        """跑一次真实 dispatch，返回 `(拒绝方, 拒绝文本)`；**未拒绝则响亮失败**。"""
        try:
            result = _dispatch.dispatch_item(
                item,
                request_text=f"出一份 {artifact_type}",
                workdir=tmp_path,
                output_dir=out_dir,
                materials_dir=None,
                content=contract,
            )
        except allowed_exc as error:
            # 防线 1：写入器守卫抛出
            return type(error).__name__, str(error)
        # 防线 2 的形态：**不抛**，以 `DispatchResult` + 拒因返回
        reasons = [str(r.get("reason", "")) for r in (result.rejections or [])]
        assert reasons, (
            f"★内容含槽位，但 dispatch **既没抛错也没给拒因** —— 静默交付（run3 的 fail-open 形态）"
        )
        return "DispatchResult", " ".join(reasons)

    rejected_by, message = _rejection_text()

    # ① 必须是有意的拒绝，且点名槽位（R-92 / R-71：不得把原因含糊掉）
    assert "{calc:" in message, (
        f"★错误信息没点名槽位 ⇒ 排查时看不出真实原因"
        f"（拒绝方={rejected_by}）：{message!r}"
    )
    # ② 产物**不得**落盘（fail-closed 的干净形态）
    produced = sorted(out_dir.glob(f"*.{artifact_type}")) if out_dir.exists() else []
    assert produced == [], (
        f"★拒绝后仍交付了产物（run3 的 fail-open 形态；拒绝方={rejected_by}）：{produced}"
    )


@pytest.mark.parametrize("artifact_type", ["xlsx", "docx"])
def test_total_row_spec_channel_is_not_a_slot_outlet(tmp_path: Path, artifact_type: str):
    """★③：`total_row_spec`（宿主结构化通道）**不得**被残留守卫误伤。

    ## 为什么这条是"防过度收紧"而不是"锦上添花"（R-55）

    `total_row_spec` 是**宿主填的结构化通道**（`artifacts/aggregation.py`，
    C-3.4 落地）：它的字段是
    `total_column_index`（整数）、`addends`（整数列表）、`total_row_index`（整数）、
    `aggregation`（枚举）—— **全是结构值，不是文本单元格**。
    ⇒ 它**根本不可能**携带 `{calc:…}` 文本，守卫不该因它而拒绝。

    **⇒ 风险在于"守卫写宽了"**：若守卫去扫整个 block 的 JSON 字符串
    （而不是逐文本出口），一个**合法**的 `total_row_spec` 表会被拒绝 ⇒
    真实请求开始失败，而所有"槽位被拒"的测试**照样全绿**（单向断言抓不到）。
    本测试补的就是那个反方向。

    ## ⚠️ 判据必须写准：写入器**不做任何运算**（FR-019），故不能断言"产物里有合计值"

    我第一版 docstring 写的是"产物里必须真的出现宿主算出的合计" —— **那是错的**，
    实测证伪：`xlsx_from_item` 的 docstring 明写「本函数只**搬运**单元格文本，
    **不判定、不覆盖、不重算合计**」（重算会让门禁的横向判据永远看不到不符，
    从防线退化成装饰）。`total_row_spec` 是交给**门禁**的**声明**
    （`total_column_index` + `addends` = 列下标），不是宿主填进单元格的值。
    ⇒ 若我照那句错 docstring 写断言，测试会**恒红**或（若我放宽到恒真）**什么都没测**。

    ## ⇒ 真正的判据（三条，都是"不得误伤"方向）

    ① 守卫**不得**因 `total_row_spec` 而抛（写入了 ⇒ 没误伤）；
    ② 拒因里**不得**出现"槽位残留"字样（拒因可以有别的，如缺材料导致
       `provenance=not_checked` —— 那是**另一个正确**的原因，不得张冠李戴，R-25）；
    ③ 产物里**不得**有槽位原文（没误伤 ≠ 放行真槽位）。
    """
    from bonsai_office.orchestration import dispatch as _dispatch  # noqa: PLC0415
    from bonsai_office.orchestration.checklist import ChecklistItem  # noqa: PLC0415

    out_dir = tmp_path / "output"
    item = ChecklistItem(id=f"{artifact_type}-02", artifact_type=artifact_type)

    if artifact_type == "xlsx":
        contract = {
            "kind": "xlsx",
            "title": "产量",
            "blocks": [
                {
                    "type": "table",
                    "header": ["片区", "面积", "合计"],
                    "rows": [["南湾", "12", ""], ["北岭", "8", ""]],
                    # ★宿主结构化通道：列下标整数，**不是**文本 ⇒ 不是槽位出口
                    "total_row_spec": {"total_column_index": 2, "addends": [1]},
                }
            ],
        }
    else:
        # docx 侧的对应形态：table 块内的 total_row_spec
        contract = {
            "kind": "docx",
            "title": "产量",
            "blocks": [
                {"type": "heading", "text": "产量"},
                {
                    "type": "table",
                    "header": ["片区", "面积", "合计"],
                    "rows": [["南湾", "12", ""], ["北岭", "8", ""]],
                    "total_row_spec": {"total_column_index": 2, "addends": [1]},
                },
            ],
        }

    # ★必须**成功**（不抛）。若这里抛了 ⇒ 守卫把合法产物拒了（过度收紧）
    result = _dispatch.dispatch_item(
        item,
        request_text=f"出一份 {artifact_type}",
        workdir=tmp_path,
        output_dir=out_dir,
        materials_dir=None,
        content=contract,
    )

    # ① 写入了 ⇒ 守卫**没误伤**宿主结构化通道（若守卫去扫整个 block 的 JSON 字符串，
    #    这个合法的 `total_row_spec` 会被拒绝 ⇒ 真实请求开始失败）
    produced = sorted(out_dir.glob(f"*.{artifact_type}"))
    assert produced, (
        f"★带 `total_row_spec` 的**合法**产物没落盘 ⇒ 守卫误伤了宿主结构化通道"
        f"（拒因={item.rejection_reason!r}，result={result!r}）"
    )

    # ② ★拒因里不得出现"槽位残留"—— 本条目可能因**别的**正确原因被拒
    #    （缺 materials ⇒ provenance=not_checked，那是 fail-closed 的正常结果），
    #    但**绝不能**是槽位守卫引起的（R-25：不能让"红的原因"张冠李戴）。
    reason = str(item.rejection_reason or "")
    assert "槽位" not in reason, (
        f"★守卫把带 `total_row_spec` 的合法表当成槽位残留拒了：{reason!r}"
    )

    # ③ 产物里不得出现槽位原文（没误伤 ≠ 放行真槽位）
    text = _artifact_text(produced[0])
    assert "{calc:" not in text and "{num:" not in text, (
        f"★合法产物里出现了槽位原文：{text[:200]!r}"
    )
