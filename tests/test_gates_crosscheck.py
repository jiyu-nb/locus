"""跨产物数字一致性门禁的测试（FR-021 / 契约检查项 `cross_artifact_consistency`）。

## 为什么这个门禁必须有【双向】负对照

FR-021 的形态很特殊：**两份产物各自内部都自洽**，
`provenance`（每个数字有出处）与 `arithmetic`（算式/合计对）都查不出问题 ——
**只有把两份放在一起看**才发现矛盾。

⇒ 两个方向的失败**都必须被证明**：

| 方向 | 要证明的事 | 若无此证据会怎样 |
|---|---|---|
| **① 该拒的拒了** | 真不一致 ⇒ `fail` + 指出冲突 | 门禁是个装饰，永远 `pass` |
| **② 不该拒的没误拒** | 一致 ⇒ **不** `fail` | 门禁过度收紧，**合格产物被拒交**（R-55） |

⚠️ **只做方向 ① 是不够的** —— 一个"永远返回 `fail`"的门禁在方向 ① 上完美通过。
本项目对这条已有明确纪律（R-24：双向负对照）。

## ★本文件的第二个重点：**空真不得记 `pass`**（R-41 家族）

「两份产物没有共同指标」**不能**证明"一致" —— 那是**空真**（vacuous truth）。
本项目已有一条纪律：**空壳产物是「多个门禁各自空真」叠加出来的结果**。
⇒ `test_no_shared_metric_is_not_checked_not_pass` 锁死这一点。

## ★第三个重点：**R-87 / R-83 —— 恒为某值的检查项 = 恒不满足的合取项**

报告层项在单产物入口上恒 `not_checked`，fail-closed 下 == 拒交。
若它被算进单产物合取式，`deliverable` **永久为 `false`**（实测三份产物都是）。
⇒ `test_single_artifact_entry_is_not_vetoed_by_the_report_level_item` 锁死分层。

## 测试纪律

- 走**真实入口** `crosscheck.check()`（`report.run_report_level_gates()` 调它）。
- 夹具是**真实文本**（含 C-3.4 的实测数字 `1.4457` / `1.43`），不是编造的字符串。
- **R-26**：需要构造"删掉某一层"时用 `monkeypatch`，**不改源码再还原**。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from bonsai_office.gates import crosscheck as CC  # noqa: E402
from bonsai_office.gates import report as RP  # noqa: E402

VALID_STATUSES = {"pass", "fail", "not_checked"}

#: 契约里本检查项的名字（`dispatch.VALID_CHECK_NAMES` 含它）。
CHECK_NAME = "cross_artifact_consistency"

#: ★C-3.4 的**真实实测数字**（不是编造的）——
#: 材料给总面积 1160、总产量 1677，故正确的亩产合计 = 1677/1160 = 1.4457。
#: 而真实产物里模型写的是 **1.43**（算术平均 (1.55+1.44+1.32)/3 = 1.4367 舍入）。
_REAL_CORRECT_RATIO = "1.4457"
_REAL_WRONG_RATIO = "1.43"


def _src(source_id: str, text: str) -> dict[str, str]:
    return {"id": source_id, "text": text}


# ===========================================================================
# 方向 ①：该拒的拒了
# ===========================================================================


def test_conflicting_numbers_are_rejected():
    """★FR-021 的本体：两份产物对同一指标给出不同数字 ⇒ 必须 `fail` 并指出冲突。

    夹具用**真实**的形态：docx 写 2430 吨、pptx 写 2500 吨。
    """
    result = CC.check(
        [
            _src("docx-01", "总产量：2430 吨"),
            _src("pptx-01", "总产量：2500 吨"),
        ]
    )
    assert result["name"] == CHECK_NAME
    assert result["status"] == "fail", result
    hits = " ".join(result.get("hits", []))
    # ★冲突必须**可定位**：既要指出指标名，也要指出**是哪一份**写了什么
    assert "总产量" in hits, hits
    assert "2430" in hits and "2500" in hits, hits
    assert "docx-01" in hits and "pptx-01" in hits, hits


def test_real_c3_4_ratio_conflict_is_caught():
    """★C-3.4 的实测反例：`1.4457`（正确口径）vs `1.43`（算术平均）⇒ 必须冲突。

    ⚠️ 这一条**特别重要**：两个数只差 0.0157。
    若比对用"相对容差 1e-9 之外一律相等"之类的宽松判据，**这条会漏**。
    """
    result = CC.check(
        [
            _src("docx-01", f"亩产合计：{_REAL_CORRECT_RATIO}"),
            _src("pptx-01", f"亩产合计：{_REAL_WRONG_RATIO}"),
        ]
    )
    assert result["status"] == "fail", result
    hits = " ".join(result.get("hits", []))
    assert _REAL_CORRECT_RATIO in hits and _REAL_WRONG_RATIO in hits, hits


def test_same_value_different_unit_is_rejected():
    """数值相同、**单位冲突**（2430 吨 vs 2430 公斤）⇒ 必须 `fail`。

    ⚠️ 量级差 1000 倍，而"数字看起来一样" —— 只看数值的判据会漏掉它。
    """
    result = CC.check(
        [
            _src("docx-01", "总产量：2430 吨"),
            _src("pptx-01", "总产量：2430 公斤"),
        ]
    )
    assert result["status"] == "fail", result
    hits = " ".join(result.get("hits", []))
    assert "吨" in hits and "公斤" in hits, hits
    assert "单位" in hits, hits


def test_three_way_conflict_is_caught():
    """三份产物里只要有两份矛盾就要报 —— 不得因为"多数一致"而放过。"""
    result = CC.check(
        [
            _src("docx-01", "总产量：2430 吨"),
            _src("pptx-01", "总产量：2430 吨"),
            _src("xlsx-01", "总产量：2500 吨"),
        ]
    )
    assert result["status"] == "fail", result
    hits = " ".join(result.get("hits", []))
    assert "2500" in hits, hits
    # ★报冲突时必须指出**是哪一份**不一致（R-88：可指认）
    assert "xlsx-01" in hits, hits


# ===========================================================================
# 方向 ②：不该拒的没误拒（R-55 防过度收紧）
# ===========================================================================


def test_agreeing_numbers_are_not_rejected():
    """★方向 ②：两份产物给出**相同**数字 ⇒ **不得** `fail`。"""
    result = CC.check(
        [
            _src("docx-01", "总产量：2430 吨\n总面积：1160 亩"),
            _src("pptx-01", "总产量：2430 吨\n总面积：1160 亩"),
        ]
    )
    assert result["status"] == "pass", result
    assert "2430" not in " ".join(result.get("hits", [])), result


def test_different_decimal_places_are_not_a_conflict():
    """★`2430` 与 `2430.0` 是**同一个数** ⇒ 不得因写法不同判冲突。

    ⚠️ 这是最典型的误杀形态：同一份数据在 docx 里写整数、在 pptx 里写一位小数，
    **完全正常**，但朴素的字符串/Decimal 精确比对会把它判成冲突。
    """
    result = CC.check(
        [
            _src("docx-01", "总产量：2430"),
            _src("pptx-01", "总产量：2430.0"),
        ]
    )
    assert result["status"] == "pass", result


def test_rounding_at_the_written_precision_is_not_a_conflict():
    """★按**写出来的位数**比：`1.4457` vs `1.44569` ⇒ 一致（不是冲突）。

    ⚠️ 一份写 4 位、一份写 5 位是**正常的**；
    用 `1e-9` 相对容差会把它判成冲突（误杀），而"必须逐字相等"更会。
    ⇒ 判据是"舍入到两者中**较粗**的位数再比"。
    """
    result = CC.check(
        [
            _src("docx-01", "亩产合计：1.4457"),
            _src("pptx-01", "亩产合计：1.44569"),
        ]
    )
    assert result["status"] == "pass", result


def test_metric_in_only_one_artifact_is_not_a_conflict():
    """只在一份产物里出现的指标**没有可比对象** ⇒ 不得判冲突。

    ⚠️ 反面形态：若把"只出现一次"也算成"不一致"，那**任何**两份产物
    都会因各自独有的指标而 `fail` —— 门禁变成"永远拒交"。
    """
    result = CC.check(
        [
            _src("docx-01", "总产量：2430 吨\n编制单位：东片区"),
            _src("pptx-01", "总产量：2430 吨\n汇报人：张三"),
        ]
    )
    assert result["status"] == "pass", result


def test_one_side_missing_the_unit_is_not_a_conflict():
    """一方写了单位、另一方没写 ⇒ **不判**冲突（保守，R-55）。

    ⚠️ 这是**有意**的漏判方向：`2430` 与 `2430 吨` 极可能只是少写了单位，
    把它判成冲突会误杀。**宁可漏判，不可误杀。**
    """
    result = CC.check(
        [
            _src("docx-01", "总产量：2430 吨"),
            _src("pptx-01", "总产量：2430"),
        ]
    )
    assert result["status"] == "pass", result


# ===========================================================================
# ★空真不得记 pass（R-41 家族）
# ===========================================================================


def test_no_shared_metric_is_not_checked_not_pass():
    """★★两份产物**没有任何共同指标** ⇒ `not_checked`，**绝不是** `pass`。

    **「没有共同指标」不能证明「一致」** —— 那是空真（vacuous truth）。
    本项目已有明确纪律：**空壳产物是「多个门禁各自空真」叠加出来的结果**。

    ⚠️ 这条断言同时锁住**理由**：`not_checked` 必须写明"扫描了多少、为什么比不了"
    （R-54：状态对、理由错也是缺陷）。
    """
    result = CC.check(
        [
            _src("docx-01", "总产量：2430 吨"),
            _src("pptx-01", "库存量：88 件"),
        ]
    )
    assert result["status"] == "not_checked", (
        f"★没有共同指标必须 not_checked（空真不得 pass）：{result}"
    )
    detail = result["detail"]
    # ★R-54 / R-97：必须报出**扫描量**（否则读者无法判断"查了没有"）
    assert "2 份产物" in detail, detail
    assert "没有" in detail and "标签" in detail, detail


def test_no_labeled_numbers_at_all_is_not_checked():
    """两份产物都**抽不出带标签数字** ⇒ `not_checked`（不是 `pass`）。"""
    result = CC.check(
        [
            _src("docx-01", "这是一段没有任何数字的散文。"),
            _src("pptx-01", "这也是散文，同样没有数字。"),
        ]
    )
    assert result["status"] == "not_checked", result
    assert "未抽出任何带标签数字" in result["detail"], result["detail"]


# ===========================================================================
# ★★报告层 / 单产物入口的分层（C-3.1 / R-87 / R-83）
# ===========================================================================


def test_single_artifact_is_not_checked_with_a_positive_reason():
    """★单产物 ⇒ `not_checked`，且理由必须是**正面判定「不适用」**。

    ⚠️ 若理由写成"无法判定"，读者会把它与"没去看"混为一谈（R-89：
    `not_checked` 只应表示【判不了】；这里是【正面判定为不适用】，
    故理由必须把这句话写出来）。
    """
    result = CC.check([_src("docx-01", "总产量：2430 吨")])
    assert result["status"] == "not_checked", result
    detail = result["detail"]
    assert "不适用" in detail, f"★必须是正面判定「不适用」，而不是「判不了」：{detail}"
    assert "不是" in detail and "没去看" in detail, detail
    # ★C-3.1：单产物入口上它不参与合取式 —— 这句话必须写进 detail
    assert "C-3.1" in detail, detail


def test_zero_artifacts_is_not_checked():
    """零份产物 ⇒ `not_checked`（不是 `pass`）。"""
    result = CC.check([])
    assert result["status"] == "not_checked", result


def test_single_artifact_entry_is_not_vetoed_by_the_report_level_item():
    """★★**R-87 / R-83 的核心断言**：报告层项**不得**单独否决单产物交付。

    ```
    恒为 not_checked 的报告层项（单产物入口上）
      ⇒ 等价于一个【恒不满足的合取项】
      ⇒ 若它被算进单产物合取式，deliverable 【永久为 false】
    ```
    实测形态：pptx 2 项 / docx 6 项 / xlsx 10 项 `not_checked` ⇒ **三份都是 `false`**。

    ⇒ 判据：`is_deliverable()`（单产物入口）**排除**报告层项；
    `is_deliverable_for_report()`（多产物入口）**要求**它 pass。
    **两者必须同时成立** —— 只做前者是**真的放宽标准**。
    """
    # 11 个逐产物项全 pass + 报告层项 not_checked（单产物入口的真实形态）
    checks = [
        {"name": name, "status": "pass", "detail": "ok"}
        for name in RP.PER_ARTIFACT_CHECK_NAMES
    ]
    checks.append(
        {"name": CHECK_NAME, "status": "not_checked", "detail": "单产物入口不适用"}
    )
    assert RP.is_deliverable(checks) is True, (
        "★单产物入口必须排除报告层项 —— 否则 deliverable 永久为 false（R-87）"
    )
    assert RP.is_deliverable_for_report(checks) is False, (
        "★多产物入口必须仍要求报告层项 pass —— 否则是真的放宽标准（C-3.1 边界 2）"
    )


def test_multi_artifact_entry_runs_crosscheck_for_real():
    """★R-52：`run_report_level_gates(artifacts)` 必须**真的**跑 crosscheck。

    ⚠️ 反面形态：它若只是**恒返回** `not_checked`，那么 FR-021
    "在多产物场景下核对一致性"就**永远没有运行** —— 只是"诚实地说没查"。
    **实现存在但不可达 = 尚未实现。**
    """
    result = RP.run_report_level_gates(
        [
            {"id": "docx-01", "text": "总产量：2430 吨"},
            {"id": "pptx-01", "text": "总产量：2500 吨"},
        ]
    )
    assert len(result) == 1, result
    assert result[0]["name"] == CHECK_NAME, result
    assert result[0]["status"] == "fail", (
        f"★多产物入口必须真的比对（两份不一致 ⇒ fail），实测 {result[0]['status']}"
    )


def test_report_level_gates_still_work_without_artifacts():
    """不传 `artifacts` 时**保持旧行为**（单产物入口的 `not_checked`）。

    ⚠️ 这是**兼容**要求：`check_artifact()` 的 ⑦b 步仍按旧方式调用它。
    """
    result = RP.run_report_level_gates()
    assert len(result) == 1
    assert result[0]["name"] == CHECK_NAME
    assert result[0]["status"] == "not_checked", result


# ===========================================================================
# 内部判据的自证（R-41 升级：先断言前提成立）
# ===========================================================================


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        ("2430", "2430", True),
        ("2430", "2430.0", True),          # 写法不同、值相同
        ("1.4457", "1.44569", True),       # 舍入到较粗位数相等
        ("1.4457", "1.43", False),         # ★C-3.4 实测反例
        ("2430", "2500", False),
        ("0", "0.0", True),
        ("-5", "-5.00", True),
    ],
)
def test_values_agree_criterion(left: str, right: str, expected: bool):
    """★判据 `values_agree()` 的**逐例**自证（含 C-3.4 的实测反例）。

    ⚠️ 用 `parametrize` 而不是一个大断言：失败时能直接看出**是哪一对**错了。
    """
    from decimal import Decimal

    assert CC.values_agree(Decimal(left), Decimal(right)) is expected, (
        f"{left} vs {right} 应为 {expected}"
    )


def test_extractor_finds_the_labeled_number():
    """★抽取判据的自证：`<标签><分隔符><数值><单位?>` 能被抽出。

    ⚠️ **先断言前提成立**（R-41 升级）：若抽取本身失效，
    上面所有"该拒的拒了"的测试都会因"抽不出东西 ⇒ not_checked"而**假通过**。
    ⇒ 这一条把"抽取真的工作"钉住。
    """
    from bonsai_office.gates.provenance import artifact_pages

    pages = artifact_pages("总产量：2430 吨\n亩产合计：1.4457")
    assert pages is not None
    found = CC.extract_labeled_numbers(pages, source_id="docx-01")
    labels = {item.label for item in found}
    assert "总产量" in labels, f"★抽取失效：{labels}"
    assert "亩产合计" in labels, f"★抽取失效：{labels}"
    by_label = {item.label: item for item in found}
    assert by_label["总产量"].value == 2430
    assert by_label["总产量"].unit == "吨"


def test_extractor_ignores_single_character_labels():
    """单字标签（`共 3 项` 的「共」）不得成为可比对指标。

    ⚠️ 理由：单字标签在行文里太常见，跨产物"同名"几乎必然是**巧合** ——
    判据钉在一个巧合上会静默失效（R-33 家族）。
    """
    from bonsai_office.gates.provenance import artifact_pages

    pages = artifact_pages("共 3 项，第 2 页，为 5 个")
    found = CC.extract_labeled_numbers(pages, source_id="docx-01")
    assert all(len(item.label) >= 2 for item in found), [
        item.label for item in found
    ]
