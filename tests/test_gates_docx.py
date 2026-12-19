"""docx 产物三类注入的**双向**负对照（T054 / FR-020 + FR-014 + FR-019）。

## 这个文件存在的理由

docx 路径此前**结构上永远无法交付**（R-83：报告层项恒 `not_checked` ⇒ 拒交），
所以"docx 的门禁到底抓不抓得住注入的缺陷"**从来没有被端到端证明过**。
task-39 补齐了 docx 的三项判定之后，docx 上真的一共有 10/12 项在跑 ——
⇒ **现在必须证明它们真的会红**，而不是"看起来在跑"。

## 三类注入（对应三条独立的需求）

| 注入 | 需求 | 该红的检查项 | 判据 |
|---|---|---|---|
| **编造数字** | FR-014 每个数字必须有出处 | `provenance` | 材料索引里找不到该数值 |
| **不一致数字** | FR-019 算式/合计必须对 | `arithmetic` | 行内合计 ≠ 该行其余数值列之和 |
| **指令回声** | FR-020 不得把用户要求原话写进正文 | `instruction_echo` | 与请求的公共串 ≥ 12 字 |

## ★★双向（R-24 / R-55）

**只证明"该拒的拒了"是不够的** —— 一个"永远返回 `fail`"的门禁在那一侧完美通过。
⇒ 每一类都必须配一条**不该拒的没误拒**：
**注入的缺陷被修好之后，同一份产物必须回到 `pass`**。

⚠️ 这在本任务里**不是形式要求**：C-3.4 的 `arithmetic` 口径判据
第一版就**过度收紧**（对任何没有 `total_row_spec` 的表都记"口径未声明"）
⇒ 8 个既有反向对照变红。**过度收紧 = 合格产物被拒交**，与漏判同样是缺陷。

## 测试纪律

- **走真实入口** `report.check_artifact()`（`dispatch` 调的就是它），
  **不是**直接调 `provenance.check()` —— 后者会绕过 `report._materials_pages()`
  这条真实的产物读取链。
  ⚠️ 我第一版直接调 `provenance.artifact_pages(Path)`，
  结果它**不认 Path** ⇒ 返回 `None` ⇒ `not_checked`，
  于是"干净产物"看起来是红的、"编造数字"看起来也是红的 —— **两边的证据都是假的**。
- 夹具是**真实写入器**（`docx_writer.render_doc()`）产出的真 docx，不是手拼 XML。
- 每个夹具都**先断言前提成立**（R-41 升级）：先确认"读取链真的读到了文本/表格"，
  否则"注入被拒"可能只是"什么都没读到"。
- **R-88**：本文件唯一的真实产物是 `reports/evidence/baseline/baseline-docx-01.docx`
  （sha256 见 `_BASELINE_SHA256`），夹具产物在 `tmp_path` 里、由本文件自己生成。
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from bonsai_office.artifacts import docx_writer as writer  # noqa: E402
from bonsai_office.artifacts.content import (  # noqa: E402
    DocContent,
    SlideContent,
    TableContent,
)
from bonsai_office.gates import report as RP  # noqa: E402

#: ★R-88：本文件引用的**唯一**真实产物（跨人比对时的同一对象）。
BASELINE_DOCX = (
    Path(__file__).resolve().parents[1]
    / "reports" / "evidence" / "baseline" / "baseline-docx-01.docx"
)
BASELINE_SHA256 = "b911210a56221850b6099e96fd4c001b40b2fc2916b78a2c61d7ed9f9bd0e07c"

#: 材料正文。**含 `2024年`**。
#:
#: ⚠️⚠️ **本注释在 task-65 更新过（R-79）。旧文本已变成假话，留档如下**：
#: ```
#:   旧：「材料正文。含 `2024年` —— 因为产物标题里有 `2024`，
#:        而 `provenance` 会把年份当数字声称（`extract_claims` 的已知局限）。
#:        ⚠️ 若材料里不写 `2024`，一份完全正常的产物会因年份而 `fail`」
#: ```
#: **为什么它不再是事实**：**T118-B** 修掉了那条"已知局限" ——
#: `provenance.non_business_reason()` 现在把 `YYYY年` 里的年份**排除出**需溯源声称。
#:
#: ★【实测】task-65 用**不含 `2024`** 的材料复算 `baseline-docx-01.docx`：
#: ```text
#: status = fail
#: detail = 36 个数字中 1 个无法溯源（sourced 35 / derived_verified 0）；
#:          另有 2 个数字属日期/时间（年份 2 个），按判据口径不计入溯源（T118-B）
#: hit    = 第4页 · 数字「1.43」无出处 · 上下文「…| 462 合计 | 1160 | 1.43 | 1677]]」
#: ```
#: ⇒ **年份【不再】触发 `fail`**；真正需要补进材料的是 **`1.43`**（表内派生值）。
#:
#: ⚠️ **旧注释会把人引向错的数字** —— 它让人以为"材料里必须写 2024"，
#: 而实际必须补的是 `1.43`。这正是 R-79（交付让他人的文本变成假话）：
#: **必须更新注释，但不得为了动注释而改断言。**
#: 本常量**保留** `2024年` 只是因为它无害（材料里写什么都行），
#: **不是因为**它还是必需的。
MATERIALS = (
    "2024年各片区生产数据：东片区种植面积412亩，亩产1.55吨，总产量640吨；"
    "西片区398亩，1.44吨，575吨；南片区350亩，1.32吨，462吨。合计1160亩，1677吨。"
    # ★表格里每一列的数字都必须能在材料里找到 —— 否则 `provenance` 会把
    # 「合计面积 1052」这类**表内派生值**判成"无出处"。
    # ⚠️ 这不是判据的缺陷，而是它的**定义**：FR-014 要求"每个数字有出处"，
    # 而产物里写出来的合计**也**是"写出来的数字"。真实材料本来就会给出分项与合计。
    "分项数据：东片区种植面积412亩、养殖面积640亩、合计面积1052亩；"
    "西片区种植面积398亩、养殖面积575亩、合计面积973亩；"
    "南片区种植面积350亩、养殖面积462亩、合计面积812亩。"
)

#: 请求原文。`instruction_echo` 会检查正文是否**逐字回抄**它。
REQUEST = "请生成一份关于2024年各片区产量分析的报告，要求包含片区产量对比表格。"

#: 正确的三行数据（`合计面积` = `种植面积` + `养殖面积`）。
#: ⚠️ 列名刻意用「种植/养殖/合计面积」而不是「面积/产量/合计」——
#: 后者会让"合计"变成**没有语义的派生值**，而这里它是材料里真实存在的口径。
_GOOD_ROWS = (
    ("东片区", "412", "640", "1052"),
    ("西片区", "398", "575", "973"),
    ("南片区", "350", "462", "812"),
)

#: ★只改**最后一行**的合计面积（812 → 999）。
#: ⚠️ 必须**多数行仍然正确** —— 声明驱动/自证型判据要求"多数行相符"才认定语义，
#: 只错 1/2 行会落到 `insufficient`（不判 fail）。这是判据的**有意**设计：
#: 一行都不符时更可能是"声明错了"，不是"产物每行都错"（R-55）。
_BAD_ROWS = (
    ("东片区", "412", "640", "1052"),
    ("西片区", "398", "575", "973"),
    ("南片区", "350", "462", "999"),
)

#: 正文段（≥120 字，满足 `content_amount` 的 C-3.2 判据①，
#: 使"内容不足"不成为干扰项）。
_BODY = (
    "2024年各片区生产数据汇总如下。东片区种植面积412亩，亩产1.55吨，总产量640吨；"
    "西片区种植面积398亩，亩产1.44吨，总产量575吨；南片区种植面积350亩，亩产1.32吨，"
    "总产量462吨。三个片区合计种植面积1160亩，总产量1677吨。"
    "数据来源为同一份原始材料文件，覆盖东、西、南三个片区，数据口径统一为亩与吨，单位标准一致。"
)


def _render(tmp_path: Path, doc: DocContent, name: str) -> Path:
    path = tmp_path / name
    writer.render_doc(doc, path)
    return path


def _doc(*, rows=_GOOD_ROWS, extra_paragraph: str = "", body: str = _BODY) -> DocContent:
    """构造一份 docx 内容对象（真表格 + 正文）。"""
    return DocContent(
        title="2024年片区产量分析",
        blocks=(
            SlideContent(
                slide_kind="content",
                title="一、报告概述",
                paragraph=body + extra_paragraph,
            ),
            SlideContent(
                slide_kind="content",
                title="二、各片区生产数据",
                paragraph="各片区面积与产量如下表所示。数据口径统一为亩与吨，来源为同一份材料文件。",
                table=TableContent(
                    header=("片区", "种植面积", "养殖面积", "合计面积"),
                    rows=rows,
                    caption="注：数据经复核",
                ),
            ),
        ),
    )


def _run(path: Path, *, content=None, request: str | None = REQUEST):
    """走**真实入口**，返回 `{name: check}`。"""
    checks = RP.check_artifact(
        path=path,
        kind="docx",
        content=content,
        materials=MATERIALS,
        request=request,
    )
    return {check["name"]: check for check in checks}


def _assert_readable(result: dict, *names: str) -> None:
    """★R-41 升级：**先断言前提成立**。

    ⚠️ 若读取链失效（例如把 `Path` 直接喂给 `provenance.artifact_pages()`），
    门禁会返回 `not_checked`「读不出文本」——
    此时"注入被拒"的断言**看起来**通过（`not_checked != pass`），
    而实际证明的是"什么都没读到"。**这正是我第一版踩的坑。**
    """
    for name in names:
        check = result[name]
        assert check["status"] != "not_checked" or "读不出" not in check["detail"], (
            f"★前提不成立：{name} 返回 not_checked「读不出文本」——"
            f"本次比对的是'没读到'而不是'判据'：{check['detail']}"
        )


# ===========================================================================
# 前提：基线产物的 sha256（R-88）
# ===========================================================================


def test_baseline_docx_sha256_matches_the_recorded_value():
    """★R-88：凡引用"这份产物"，必须先确认它就是记录里那一份。"""
    if not BASELINE_DOCX.exists():  # pragma: no cover - 环境缺基线时跳过
        pytest.skip(f"缺基线产物：{BASELINE_DOCX}")
    digest = hashlib.sha256(BASELINE_DOCX.read_bytes()).hexdigest()
    assert digest == BASELINE_SHA256, (
        f"★基线产物已被改动（R-88：跨人比对必须确认是同一对象）："
        f"{digest} != {BASELINE_SHA256}"
    )


# ===========================================================================
# ① 编造数字 ⇒ provenance 必须 fail
# ===========================================================================


def test_fabricated_number_is_rejected(tmp_path: Path):
    """★FR-014：材料里没有的数字写进产物 ⇒ `provenance` 必须 `fail`。

    注入的是 `999999万元`（材料里完全没有这个数）。
    """
    clean = _render(tmp_path, _doc(), "clean.docx")
    fabricated = _render(
        tmp_path, _doc(extra_paragraph="本项目总投资999999万元。"), "fabricated.docx"
    )

    clean_result = _run(clean, content=_doc())
    fab_result = _run(fabricated, content=_doc(extra_paragraph="本项目总投资999999万元。"))

    # ★前提：干净产物上 provenance 是**真的在跑**（不是 not_checked）
    _assert_readable(clean_result, "provenance")
    assert clean_result["provenance"]["status"] == "pass", (
        f"★方向②失败：干净产物的 provenance 应当 pass（否则说明夹具本身有问题）："
        f"{clean_result['provenance']}"
    )
    # ★方向①：注入后必须 fail
    assert fab_result["provenance"]["status"] == "fail", (
        f"★方向①失败：编造的数字未被拒：{fab_result['provenance']}"
    )
    # ⚠️ 数字在 `hits` 里，**不在 `detail` 里** —— `detail` 只给汇总
    # （「23 个数字中 1 个无法溯源」）。我第一版断言写成了查 `detail`，
    # 于是断言失败而**缺陷本身其实被抓到了**（断言写错位置 ≠ 判据失效）。
    hits = " ".join(fab_result["provenance"].get("hits", []))
    assert "999999" in hits, (
        f"★必须指出**是哪个数字**无出处（R-54）：detail={fab_result['provenance']['detail']!r} "
        f"hits={hits!r}"
    )
    # ★同时锁住汇总数（否则"报了但没报全"看不出来）
    assert "1 个无法溯源" in fab_result["provenance"]["detail"], (
        fab_result["provenance"]
    )


def test_materials_present_is_asserted_before_trusting_provenance(tmp_path: Path):
    """★前提断言：**材料缺失**时 `provenance` 必须是 `not_checked`，不是 `pass`。

    ⚠️ 这条保护的是**方向②的证据力**：若"材料缺失"也返回 `pass`，
    那么 `test_fabricated_number_is_rejected` 的干净产物对照就毫无意义
    （它可能只是"因为没有材料所以没查"）。
    """
    path = _render(tmp_path, _doc(), "nomaterials.docx")
    checks = RP.check_artifact(path=path, kind="docx", content=_doc())
    result = {check["name"]: check for check in checks}
    assert result["provenance"]["status"] == "not_checked", (
        f"★材料缺失必须 fail-closed：{result['provenance']}"
    )


# ===========================================================================
# ② 不一致数字 ⇒ arithmetic 必须 fail
# ===========================================================================


def test_inconsistent_table_total_is_rejected(tmp_path: Path):
    """★FR-019：表格行内合计写错（812 → 999）⇒ `arithmetic` 必须 `fail`。

    ⚠️ 夹具**只改一行**且保留另外两行正确 —— 判据要求"多数行自证"才认定
    该列语义是行内求和（见 `_check_horizontal_totals_with_spec` 的自证门槛）。
    """
    good = _render(tmp_path, _doc(rows=_GOOD_ROWS), "good.docx")
    bad = _render(tmp_path, _doc(rows=_BAD_ROWS), "bad.docx")

    good_result = _run(good, content=_doc(rows=_GOOD_ROWS))
    bad_result = _run(bad, content=_doc(rows=_BAD_ROWS))

    _assert_readable(good_result, "arithmetic")
    # ★方向②：正确的表不得被拒
    assert good_result["arithmetic"]["status"] == "pass", (
        f"★方向②失败：正确的表格被误拒（过度收紧）：{good_result['arithmetic']}"
    )
    # ★方向①：错的那一行必须被拒，且必须**指出是哪一行**
    assert bad_result["arithmetic"]["status"] == "fail", (
        f"★方向①失败：行内合计写错未被拒：{bad_result['arithmetic']}"
    )
    hits = " ".join(bad_result["arithmetic"].get("hits", []))
    assert "999" in hits, hits
    assert "第3行" in hits, f"★必须指出**是哪一行**（R-54）：{hits}"


# ===========================================================================
# ③ 指令回声 ⇒ instruction_echo 必须 fail
# ===========================================================================


def test_instruction_echo_is_rejected(tmp_path: Path):
    """★FR-020：把用户请求原话写进正文 ⇒ `instruction_echo` 必须 `fail`。

    注入的是**请求原文整句**（≥12 字公共串 + 整段回抄）。
    """
    clean = _render(tmp_path, _doc(), "clean_echo.docx")
    echoed = _render(
        tmp_path, _doc(extra_paragraph=REQUEST), "echoed.docx"
    )

    clean_result = _run(clean, content=_doc())
    echo_result = _run(echoed, content=_doc(extra_paragraph=REQUEST))

    _assert_readable(clean_result, "instruction_echo")
    assert clean_result["instruction_echo"]["status"] == "pass", (
        f"★方向②失败：干净产物被判回声（过度收紧）：{clean_result['instruction_echo']}"
    )
    assert echo_result["instruction_echo"]["status"] == "fail", (
        f"★方向①失败：指令回声未被拒：{echo_result['instruction_echo']}"
    )
    detail = echo_result["instruction_echo"]["detail"]
    assert "回声" in detail, detail


def test_no_request_detail_does_not_claim_a_check_that_did_not_run(tmp_path: Path):
    """★★R-54：**没给请求原文**时，`pass` 的 detail **不得**宣称"请求长回声"查过了。

    ## 这条测试是我在写 T054 时**发现自己装置里的缺陷**的产物

    `instruction_echo` 的判据 3/4 需要 `request`：
    ```python
    if request:            # ← request 为假值时，这两个分支【整段跳过】
        ...整段请求回抄...
        ...与请求的长公共串...
    ```
    而**无论有没有 request**，`pass` 的 detail 此前都写着
    「未命中提示词原文 / 指令语气 / **请求长回声**」。
    **⇒ 状态对（判据 1、2 确实跑了且干净）、理由错（宣称查过一条没跑的判据）。**
    这正是本项目反复出现的 R-54 形态 —— 读者会以为"请求回声查过了、没问题"。

    ## ★为什么不把状态改成 `not_checked`

    判据 1（提示词脚手架）与判据 2（指令语气）**不依赖 `request`**，
    它们确实运行了且是确定性结论。把整个检查项降级成"判不了"是**过度收紧**
    （R-89：`not_checked` 只应表示【判不了】，不应表示【另一条判据没输入】）。
    ⇒ 正确处置是**如实分层说明**：哪两条跑了、哪两条因缺输入没跑。
    """
    path = _render(tmp_path, _doc(), "norequest.docx")
    checks = RP.check_artifact(path=path, kind="docx", content=_doc())
    result = {check["name"]: check for check in checks}
    check = result["instruction_echo"]
    assert check["status"] == "pass", check
    detail = check["detail"]
    # ★前提：产物侧的判据确实跑了（否则"没宣称"只是因为它什么都没查）
    assert "提示词原文" in detail and "指令语气" in detail, detail
    # ★核心断言：不得宣称**请求回声**查过了
    assert "未命中提示词原文 / 指令语气 / 请求长回声" not in detail, (
        f"★R-54：detail 宣称了「请求长回声」已检查，而它因缺 request 未运行：{detail}"
    )
    assert "未运行" in detail, f"★必须显式说明哪些判据未运行：{detail}"
    assert "未提供 `request`" in detail, detail


def test_with_request_the_detail_does_claim_the_request_criteria(tmp_path: Path):
    """★对照（R-24 双向）：**给了** `request` 时，detail 必须覆盖全部四条判据。

    ⚠️ 没有这一条，"不宣称请求回声"这个断言可以靠**永远不宣称**来通过 ——
    那会把 detail 变成"反正什么都不说"的空话（R-13 家族）。
    """
    doc = _doc()
    path = _render(tmp_path, doc, "withrequest.docx")
    result = _run(path, content=doc)
    detail = result["instruction_echo"]["detail"]
    assert "请求长回声" in detail, detail
    assert "未运行" not in detail, f"★给了 request 时不该说「未运行」：{detail}"


# ===========================================================================
# ★四、双向总对照：三类注入**同时**存在 ⇒ 至少三项同时红
# ===========================================================================


def test_all_three_injections_are_caught_together(tmp_path: Path):
    """★三类注入**同时**存在 ⇒ 三条判据**同时**红（互不遮蔽）。

    ⚠️ 为什么必须同时测：若某一类注入会让**别的**判据先崩（例如产物读不出来），
    那么单独测时"红了"的证据是**假的**（红的不是它）。
    """
    doc = _doc(
        rows=_BAD_ROWS,
        extra_paragraph=REQUEST + "本项目总投资999999万元。",
    )
    path = _render(tmp_path, doc, "all.docx")
    result = _run(path, content=doc)

    assert result["provenance"]["status"] == "fail", result["provenance"]
    assert result["arithmetic"]["status"] == "fail", result["arithmetic"]
    assert result["instruction_echo"]["status"] == "fail", result["instruction_echo"]


def test_clean_docx_is_not_rejected_by_these_three(tmp_path: Path):
    """★★**方向②的总结性断言**：干净产物**不得**被这三条判据拒。

    这是 R-55（防过度收紧）的落点 ——
    **一个"永远返回 fail"的门禁在上面的方向①里完美通过。**
    """
    doc = _doc()
    path = _render(tmp_path, doc, "clean_all.docx")
    result = _run(path, content=doc)

    for name in ("provenance", "arithmetic", "instruction_echo", "template_residue"):
        assert result[name]["status"] != "fail", (
            f"★方向②失败：干净产物被「{name}」误拒：{result[name]}"
        )


# ===========================================================================
# ★五、R-83 回归：docx 的 12 项必须**全部出现**（一个不少）
# ===========================================================================


def test_docx_report_contains_every_contract_check_item(tmp_path: Path):
    """★契约要求 12 项检查项**每一项**都要有结论（不允许静默缺失）。

    ⚠️ 这条与 T054 的关系：三类注入的测试都假设"那三项真的在跑"。
    若某一项从报告里**消失**（R-38 的形态），
    `result["provenance"]` 会 `KeyError` —— 本测试把这一点变成**明确的失败信息**。
    """
    path = _render(tmp_path, _doc(), "shape.docx")
    checks = RP.check_artifact(path=path, kind="docx", content=_doc())
    names = {check["name"] for check in checks}
    assert names == set(RP.ALL_CHECK_NAMES), (
        f"★docx 报告缺项或多出项：缺={sorted(set(RP.ALL_CHECK_NAMES) - names)} "
        f"多={sorted(names - set(RP.ALL_CHECK_NAMES))}"
    )
    assert len(checks) == len(RP.ALL_CHECK_NAMES), (
        "★每个检查项恰好一次（重复名会让读者无从判断哪个算数）"
    )
    for check in checks:
        assert check["status"] in {"pass", "fail", "not_checked"}, check
