"""CLI 入口（T016）：`bonsai-office run --workdir <path>`。

契约 `contracts/workdir-layout.md` 是本模块的**唯一接口约定**，逐条落实：

| 契约条款 | 本模块的落实 |
|---|---|
| `request.txt` 必须存在且非空 | 缺失/空/不可读 → 退出码 **2** |
| `materials/` 只读 | 流程前后逐文件 sha256 比对，不一致 → 退出码 **3** 且报告写明 |
| `output/` 可被覆盖，每次必须写报告 | 每次运行都重写 `quality-report.json`（FR-017） |
| 不改动 `request.txt` | 流程后复核其 sha256 |
| 不产生 `output/` 之外的临时文件 | 本模块**不创建任何临时文件**；全程只用内存与 `output/` |
| 运行时不联网 | 本模块不发起网络调用（需要的模型/引擎也均为本地路径） |

## 退出码（做错就废）

| 码 | 含义 | 本模块的触发条件 |
|---|---|---|
| **0** | 全部条目通过门禁，`deliverable: true` | 清单非空且全部 `done` |
| **1** | 有产物**未通过门禁** —— **正常的"拒交"，不是崩溃** | 存在 `rejected` 条目 |
| **2** | 输入错误 | `request.txt` 缺失/空/不可读 |
| **3** | 运行时错误 | 生成器/门禁未就绪、模型不可用、`materials/` 被改动 |

**退出码 1 绝不能被当作崩溃，也绝不能显示为成功**（宪法 6.3）。
`run.log` 的末行与 stderr 都显式写出"拒交"字样，报告里 `deliverable: false`。
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import sys
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

# 允许 `python src/bonsai_office/cli.py` 与 `python -m bonsai_office.cli` 两种跑法
if __package__ in (None, ""):  # pragma: no cover —— 仅脚本直跑时进入
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bonsai_office.config import (  # noqa: E402
    EXIT_INPUT_ERROR,
    EXIT_OK,
    EXIT_REJECTED,
    EXIT_RUNTIME_ERROR,
    MIN_MATERIAL_CONTENT_CHARS,
    MIN_MATERIAL_NUMERIC_TOKENS,
    MATERIALS_DIRNAME,
    OUTPUT_DIRNAME,
    QUALITY_REPORT_FILENAME,
    REQUEST_FILENAME,
)
from bonsai_office.model.runtime import ContextWindowExceeded  # noqa: E402
from bonsai_office.orchestration import dispatch as dispatch_module  # noqa: E402
from bonsai_office.orchestration import planner as planner_module  # noqa: E402
from bonsai_office.orchestration import numbers as numbers_module  # noqa: E402
from bonsai_office.orchestration.checklist import (  # noqa: E402
    STATUS_DONE,
    STATUS_REJECTED,
    Checklist,
)

#: 报告契约版本（`quality-report.schema.json`）。
REPORT_VERSION = "1.2.0"

#: run.log 文件名（契约 `workdir-layout.md` §1）。
RUN_LOG_FILENAME = "run.log"

#: `expect.json` 文件名（契约 `workdir-layout.md` **§1.1** / FR-028）。
#:
#: ⚠️ 定义在 `cli.py` 而非 `config.py`：`config.py` 不在本任务写入范围内。
#: 与 `RUN_LOG_FILENAME` 同处（那个也定义在这里，不在 `config.py`）。
EXPECT_FILENAME = "expect.json"


def _fmt_regressed(items: object) -> str:
    """把补写回滚的退化项渲染成 run.log 可读片段（无则空串）。"""
    if not isinstance(items, list) or not items:
        return ""
    parts = []
    for it in items:
        if isinstance(it, dict):
            parts.append("%s %s→%s" % (it.get("name"), it.get("before"), it.get("after")))
    return "，退化项：" + "、".join(parts) if parts else ""


def _utc_now() -> str:
    """契约 `format: date-time` 要求带时区的 RFC3339 时间戳。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class InputError(Exception):
    """输入错误 → 退出码 2。"""


class RuntimeFailure(Exception):
    """运行时错误 → 退出码 3。"""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def snapshot_materials(materials_dir: Path) -> dict[str, str]:
    """`materials/` 的全量校验和快照（相对路径 → sha256）。**只读**。"""
    if not materials_dir.exists():
        return {}
    if not materials_dir.is_dir():
        raise InputError(f"{materials_dir} 存在但不是目录（契约 §2：materials/ 不可读 → 退出码 2）")

    snapshot: dict[str, str] = {}
    for path in sorted(materials_dir.rglob("*")):
        if path.is_symlink() and not path.exists():
            raise InputError(f"materials/ 下有断链软链接：{path}")
        if path.is_file():
            try:
                snapshot[path.relative_to(materials_dir).as_posix()] = sha256_file(path)
            except OSError as error:
                raise InputError(
                    f"materials/ 下的文件不可读：{path}（{error}）"
                    "（契约 §2：materials/ 不可读 → 退出码 2）"
                ) from error
    return snapshot


def diff_snapshots(before: Mapping[str, str], after: Mapping[str, str]) -> list[str]:
    """比对两次快照，返回**人类可读的差异列表**。空列表 = 未被改动。"""
    differences: list[str] = []
    for name in sorted(set(before) | set(after)):
        if name not in before:
            differences.append(f"新增：{name}")
        elif name not in after:
            differences.append(f"删除：{name}")
        elif before[name] != after[name]:
            differences.append(f"内容被改动：{name}（{before[name][:12]}… → {after[name][:12]}…）")
    return differences


@dataclass
class RunLog:
    """`output/run.log` 的累积器（FR-024：每一步都必须留痕）。

    ``live_path`` 非空时，每行**同时追加**到该文件（供 Agent 控制台实时展示）。
    最终仍由 :func:`write_log` 用完整文本整体重写 ⇒ **落盘内容与不开启实时写入时逐字节相同**。
    """

    lines: list[str] = field(default_factory=list)
    #: 实时落盘目标（`output/run.log`）；None = 只在内存累积（默认，保持原行为）
    live_path: Path | None = None

    def add(self, message: str) -> None:
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {message}"
        self.lines.append(line)
        if self.live_path is not None:
            try:
                self.live_path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.live_path, "a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
            except OSError:
                # 实时落盘是**展示增强**，不允许影响主流程
                self.live_path = None

    def text(self) -> str:
        return "\n".join(self.lines) + "\n"


@dataclass
class RunOutcome:
    """一次运行的完整结果。"""

    exit_code: int
    report: dict[str, Any]
    log: RunLog
    report_path: Path | None = None
    #: 面向开发者的诊断（stderr 上也打印一份）
    message: str = ""


#: `output/` 下的**报告类**文件 —— 每次运行都会写，故判断"有没有产出过产物"时必须排除。
#:
#: ⚠️ `number-table.json`（§14.2）**必须在这里**，否则它会污染两处判据（实测踩到）：
#:
#: 1. `produced_files()` 会把宿主建的数字表数成"产物" ⇒
#:    `_log_production_summary` 在**什么都没产出**时谎报
#:    "本次运行已产出 1 个产物文件：number-table.json"（**R-92 同族：伪造判据**）。
#: 2. 它**不是**产物 —— 产物是模型生成、经写入器落盘、要过门禁的东西；
#:    数字表是宿主自己算的**输入附件**，落盘只为门禁核对与审计。
_REPORT_FILENAMES = frozenset(
    {QUALITY_REPORT_FILENAME, RUN_LOG_FILENAME, numbers_module.NUMBER_TABLE_FILENAME}
)


@dataclass
class RunState:
    """**跨异常边界**累积的运行状态（R-92）。

    ## 为什么需要它
    异常穿出 `run_once` 时，函数内的局部变量（`log` / `artifacts` / `results`）
    随栈帧一起消失。而 CLI 的失败路径**仍然要写一份报告** ——
    于是它只能新建 `RunLog()` 并写 `artifacts=[]`，结果：
    * **已成功条目的产物从报告里消失**（而文件仍在 `output/` 里 —— "孤儿化"）；
    * **规划轨迹被覆盖**（真实案例里 13 行只剩 2 行）；
    * 日志无条件声称"本次运行未产出任何产物" —— **那是假话**。

    **⇒ 把状态放在一个由 `run()` 持有、`run_once()` 填充的对象里，
    异常路径就能读到"到目前为止真的发生了什么"。**
    """

    log: RunLog = field(default_factory=RunLog)
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    results: list[Any] = field(default_factory=list)


def count_numeric_tokens(texts: Any) -> int:
    """若干份正文里的**数字 token 数**（事实充分性判据，P1-A / spec D-8）。

    ## 为什么只调 `build_number_table`、不另写正则

    `numbers.build_number_table` 内部复用 `gates.provenance.extract_claims`
    —— 那是全项目**唯一**的数字抽取实现（含中文数字、千分位、单位后视、
    序数/年份/时刻判据，R-50）。在这里再写一个"数数字"的正则，必然与该实现
    漂移：入口判据说"材料有 3 个数字、放行"，而宿主数字表里只有 2 条 ——
    这类缺陷不报错，只会静默错配。故本函数**只做**"摊平 + 数条目"。

    Args:
        texts: 若干份正文（`str` 可迭代；通常是 `read_material_texts` 的 values）。

    Returns:
        数字 token 数（含重复值：同一数值出现两次算两个，与数字表口径一致）。
    """
    joined = "\n".join(str(value) for value in texts)
    if not joined.strip():
        return 0
    return len(numbers_module.build_number_table(joined))


def materials_shortfall(materials_dir: Path) -> tuple[int, int, int] | None:
    """KI-2 最小材料阈值：材料既**太短**又**没有足够事实**时返回
    `(可用字符, 字符阈值, 数字 token 数)`。

    ## 为什么要 fail-closed 拒交

    KI-2 实测：材料正文只有「本周完成 3 项修复。」（28 B / 8 有效字符）时，
    生成侧靠**节内重复段落**凑字数，产物 1,976 字但一段话逐字出现 3 次，
    全部检查项 pass、`deliverable=true`。**近空材料不可能支撑一次真实生成** ——
    与其产出空壳/复读机，不如在入口明确拒交（`EXIT_INPUT_ERROR` = 2）。

    ## P1-A（spec D-8）：字数下限 + 事实充分性，两者**同时**成立才拒交

    纯字数下限会误杀**短但事实充分**的合法请求（第三方审查 2026-10-30 实测）：
    请求「对比甲组、乙组、丙组的收入」+ 材料「甲组收入100万元，乙组收入200万元，
    丙组收入300万元。」= 27 有效字符 —— 这份材料**足够画那张柱状图**，
    却被 120 字下限拒交成 EXIT=2。

    ⇒ 判据改为：`0 < 可用字符 < 120` **且** `数字 token < 3` 才拒交。
    数字 token 由 `count_numeric_tokens` 数（复用 `build_number_table`，
    见 `config.MIN_MATERIAL_NUMERIC_TOKENS` 的注释）；放行后质量仍由门禁判
    —— 本判据只负责"这份材料有没有最最起码的事实密度"。

    ## 口径与豁免

    - 只统计**可读文本材料**（与生成侧 `runtime.read_material_texts` 同一份读取，
      后缀/大小上限一致），有效字符口径与 `content_amount` 相同（不含标点空白）。
    - **空材料不在此处处理**：没有材料是合法输入（也可由请求自带数据），
      空/不可读文本仍走既有的 fail-empty 路径（`EXIT_REJECTED`），行为不变。
      本函数只在 `0 < 可用 < 阈值` 时继续判数字 token —— 即「有材料但不足以支撑请求」。
    - 阈值 = `config.MIN_MATERIAL_CONTENT_CHARS`（默认 120，可用环境变量
      `BONSAI_MIN_MATERIAL_CHARS` 覆盖，见 KI-2 规格）；
      数字 token 下限 = `config.MIN_MATERIAL_NUMERIC_TOKENS`（默认 3，
      `BONSAI_MIN_MATERIAL_NUMBERS` 可覆盖）。
    """
    from bonsai_office.gates.content_amount import count_content_chars
    from bonsai_office.model import runtime as runtime_module

    texts = runtime_module.read_material_texts(materials_dir)
    usable = sum(count_content_chars(value) for value in texts.values())
    if not 0 < usable < MIN_MATERIAL_CONTENT_CHARS:
        return None
    numbers = count_numeric_tokens(texts.values())
    if numbers >= MIN_MATERIAL_NUMERIC_TOKENS:
        # 短但事实充分（≥3 个数字）⇒ 放行；产物质量交给门禁判（P1-A）。
        return None
    return usable, MIN_MATERIAL_CONTENT_CHARS, numbers


def produced_files(output_dir: Path) -> list[Path]:
    """`output/` 下的**产物**文件（排除 `quality-report.json` 与 `run.log`）。

    ⚠️ 判据为什么不能是"`output/` 里有文件"：这两个报告类文件**每次运行都会写**，
    于是"有没有产物"永远为真 —— **那是另一种假话**（把"恒说没有"改成"恒说有"）。
    """
    if not output_dir.is_dir():
        return []
    return [
        path
        for path in sorted(output_dir.iterdir())
        if path.is_file() and path.name not in _REPORT_FILENAMES
    ]


def make_quality_report(
    *,
    workdir: Path,
    started_at: str,
    finished_at: str,
    artifacts: Sequence[Mapping[str, Any]],
    rejections: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """组装契约 `QualityReport`。

    `deliverable` **仅当**：至少有一份产物，且每份产物的**逐产物**检查项全部 `pass`。
    逐产物项存在 `not_checked` → 必须 `false`（宪法 6.5）。

    ★裁定 C-3.1（按入口区分判定范围）：**报告层项不参与单产物入口的合取式**。
    本函数是**单产物入口**的汇总点，故 `cross_artifact_consistency`（FR-021，
    在此入口上结构性恒为 `not_checked`）**不否决交付**。
    ⚠️ 它**仍然出现在**产物的 `checks` 里（不参与判定 ≠ 不存在）——
    由 `test_report_level_item_still_appears_in_the_report` 锁死。

    ## ⚠️ 判据来自哪（R-99：判定的单一真相源）
    逐产物项的判定委托给 `dispatch.failing_checks(checks)`，
    **不在此重新写一遍 `status != "pass"`** ——
    此前这里与 `dispatch` 各写一遍，两处**都**含报告层项，
    于是 C-3.1 在 `is_deliverable()` 里实现了、却**零个生产调用者**（R-52）。
    """
    artifact_list = [dict(artifact) for artifact in artifacts]
    rejection_list = [dict(rejection) for rejection in rejections]

    deliverable = bool(artifact_list) and all(
        artifact.get("deliverable") is True for artifact in artifact_list
    )
    if deliverable:
        # ★按**入口**复核每份产物：判定范围由产物份数决定（裁定 C-3.1）。
        #   1 份 = 单产物入口 → 报告层项**不计入**（结构性无法判定）
        #   ≥2 份 = 多产物入口 → 报告层项**必须**计入（否则就是真的放宽标准）
        include_report_level = len(artifact_list) >= 2
        for artifact in artifact_list:
            if dispatch_module.failing_checks(
                artifact.get("checks", []),
                # ⚠️ `kind` 必须传：否则「概念不适用」豁免在本处失效，
                #    而本处是**第二道复核**，会把逐产物层已排除的项重新算成失败
                #    ⇒ 裁定被推翻（实测：`.svg` 逐产物 True 而整轮 False）。
                kind=artifact.get("kind"),
                include_report_level=include_report_level,
            ):
                deliverable = False
                break
    # 存在任何拒因 → 一律不可交付。这条独立于产物自身的结论：
    # materials/ 被改动之类的问题不属于某个产物，却必须让整体结论变 false。
    if rejection_list:
        deliverable = False

    report: dict[str, Any] = {
        "version": REPORT_VERSION,
        "workdir": str(workdir.resolve()),
        "started_at": started_at,
        "finished_at": finished_at,
        "artifacts": artifact_list,
        "deliverable": deliverable,
    }
    if rejection_list:
        report["rejections"] = rejection_list
    return report


def write_report(workdir: Path, report: Mapping[str, Any]) -> Path:
    """写 `output/quality-report.json`（严格契约形状）。"""
    output_dir = workdir / OUTPUT_DIRNAME
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / QUALITY_REPORT_FILENAME
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return path


def write_log(workdir: Path, log: RunLog) -> Path:
    output_dir = workdir / OUTPUT_DIRNAME
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / RUN_LOG_FILENAME
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(log.text())
    return path


def read_request(workdir: Path) -> tuple[str, str]:
    """读 `request.txt`。返回 `(文本, sha256)`。

    契约 §3：缺失/不可读 → 退出码 2。**空文件也按输入错误处理** ——
    "空请求"不是"零个约束的请求"，无法拆解出任何清单条目，
    当成成功会违反 FR-024（不得静默降级）。
    """
    request_path = workdir / REQUEST_FILENAME
    if not request_path.exists():
        raise InputError(f"{REQUEST_FILENAME} 不存在：{request_path}（契约 §3 → 退出码 2）")
    if not request_path.is_file():
        raise InputError(f"{request_path} 不是普通文件（契约 §3 → 退出码 2）")
    try:
        text = request_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise InputError(
            f"{REQUEST_FILENAME} 不可读或不是合法 UTF-8：{error}（契约 §3 → 退出码 2）"
        ) from error
    if not text.strip():
        raise InputError(
            f"{REQUEST_FILENAME} 为空（或只有空白字符），无法拆解出任何清单条目"
            "（契约 §3 → 退出码 2）"
        )
    return text, hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_expect(workdir: Path) -> list[str] | None:
    """读 `expect.json` 并返回**声明顺序**的类型列表（契约 §1.1 / FR-028）。

    ## 返回值的三态（★这三态就是契约 §1.1 的判定顺序）

    | 返回 | 含义 | 后续 |
    |---|---|---|
    | `None` | 文件**不存在** | 情形②：退回关键词识别 + 路由器（向后兼容） |
    | `[...]` | 存在且**合法** | 情形①：以它为准，**不做**关键词识别 |
    | 抛 `InputError` | 存在但**非法** | 情形③：**退出码 2**，**不得**静默退回猜测 |

    ## ⚠️ 为什么非法时用 `InputError`（退出码 2）而不是 `PlanError`（退出码 3）

    契约 §1.1 明写"用户明确声明了意图却写错了，静默改用猜测会产出**用户没要的产物**
    且用户不知道 —— 这是宪法 6.5 fail-closed 要防的事"。
    而退出码语义（`contracts/workdir-layout.md:31-41`）里
    **2 = 输入错误**（调用方给的输入不对）、**3 = 运行时错误**（引擎不可用）。
    用户写坏 `expect.json` 属于**输入**问题，且**可被用户自己修好** ⇒ 2。
    这与 `read_request` 对坏 `request.txt` 用 `InputError` 是同一口径。

    ## ⚠️ 一个刻意的严格点：**非法时必须报错，不能"退回猜测"**

    最容易写错的地方是让解析失败时 `return None` —— 那样它会**静默走情形②**，
    于是用户声明 `["pptx"]` 却写成 `{"artifacts": "pptx"}`（漏了方括号）时，
    框架会去猜类型、产出别的东西，而用户以为声明生效了。
    **故本函数绝不吞掉解析错误。** 由
    `tests/test_expect_declaration.py::test_invalid_expect_never_falls_back_to_keywords` 钉住。
    """
    expect_path = workdir / EXPECT_FILENAME
    if not expect_path.exists():
        return None
    if not expect_path.is_file():
        raise InputError(
            f"{EXPECT_FILENAME} 存在但不是普通文件：{expect_path}"
            f"（契约 §1.1 情形③ → 退出码 2）"
        )
    try:
        raw = expect_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise InputError(
            f"{EXPECT_FILENAME} 不可读或不是合法 UTF-8：{error}"
            f"（契约 §1.1 情形③ → 退出码 2）"
        ) from error

    try:
        return planner_module.parse_expect_declaration(raw)
    except planner_module.ExpectDeclarationError as error:
        # ★不吞掉、不退回猜测 —— 转成退出码 2（输入错误）。
        raise InputError(
            f"{EXPECT_FILENAME} 非法：{error}（契约 §1.1 情形③ → 退出码 2，"
            f"**不**退回关键词猜测）"
        ) from error


def _dispatch_item_isolated(item: Any, **kwargs: Any) -> tuple[Any, str | None]:
    """★T058（FR-026 / SC-008）：**逐条目隔离**分发。

    返回 `(result, None)` 或 `(None, 失败说明)` —— **不让异常穿出**，
    这样调用方的循环能继续尝试后面的条目。

    ## 为什么必须隔离
    此前 `dispatch_item` 直接内联在循环里，条目 2 抛异常会穿出 `run_once`，
    于是**条目 3 根本没被尝试**（实测：3 条目请求只产出 1 份产物）。
    「每个子任务独立过门禁」不只是"各自判定"，还包括**各自的失败不互相牵连**。

    ## ⚠️ 隔离 ≠ 掩盖（R-92 / 契约 §2）
    失败说明**必须**被调用方记进拒因与日志，且**运行时类**失败仍让整体退出码为 3。
    二者是两件事：**产物不丢**（隔离）与**失败不掩盖**（退出码 3 + 显式原因）。

    ⚠️ 兜底范围是 `Exception`（含 `ArtifactEngineUnavailable`）：**产物层未就绪**
    在单产物入口上是运行级错误，但在**多产物入口上它是【条目级】的** ——
    某个类型的写入器没就绪，不该让其它类型已成功的产物丢失。
    `BaseException`（KeyboardInterrupt / SystemExit）**不**兜底，必须照常中断。
    """
    try:
        return dispatch_module.dispatch_item(item, **kwargs), None
    except ContextWindowExceeded:
        # ★D-11：**输入超限不是"这一条不合格"**，而是整份输入装不下本机上下文。
        #   必须让整轮以退出码 2（输入错误）收尾 —— 降级成条目级失败会变成
        #   退出码 3（运行时错误），把"材料太大、请拆分"误报成"引擎坏了"。
        raise
    except Exception as error:  # noqa: BLE001 —— 有意兜底，理由见上
        return None, f"{type(error).__name__}: {error}"


def _apply_report_level_gates(
    artifacts: Sequence[dict[str, Any]], workdir: Path, log: RunLog
) -> None:
    """★T051 / T052：**多产物入口**的报告层判定（FR-021 跨产物数字一致性）。

    ## 为什么必须有这一步（R-52：实现存在但不可达 = 尚未实现）
    `gates/report.py` 早就提供了 `run_report_level_gates()`，
    但在本改动之前**零个生产调用者** —— 于是 `cross_artifact_consistency`
    在生产报告里**恒为** `not_checked`（"诚实地说没查"），
    **FR-021 从未真正运行**。这与你 task-41 修的 R-92 同族：
    **判据实现了、也正确，但没有任何生产路径会走到它。**

    ## 为什么按产物数分流（裁定 C-3.1 的精确含义）
    ```
    1 份产物 → 单产物入口：报告层项**结构性无法判定** ⇒ 保持 not_checked，且不参与合取式
    ≥2 份产物 → 多产物入口：报告层项**能判也必须判** ⇒ 跑真判据，并参与合取式
    ```
    ⇒ 本函数只在 `len(artifacts) >= 2` 时才跑；单产物时**不动**（保持诚实）。

    ## ⚠️ 路径必须解析成绝对路径（实测踩到的坑）
    报告里的 `artifact["path"]` 是**相对 workdir** 的（契约要求，便于搬运）。
    而 `crosscheck` 用 `item["path"] or item["absolute_path"]` 去**读文件** ——
    相对路径会按**进程 cwd** 解析 ⇒ 读不到 ⇒ 静默退化成 `not_checked`。
    实测：传原样报告时 2 份真实产物被判「**2 份读不出文本**」。
    ⇒ 故这里传**解析过的副本**，不改动报告里那份（报告仍保持相对路径）。

    ## ⚠️ 失败必须 fail-closed 且留痕（FR-024 / 宪法 6.5）
    门禁不可用或抛异常时**不得**静默跳过，也不得记成 `pass` ——
    保留原有的 `not_checked` 并在日志里写明原因。
    """
    if len(artifacts) < 2:
        return  # 单产物入口：报告层项保持 not_checked（C-3.1）
    try:
        module = importlib.import_module("bonsai_office.gates.report")
    except ImportError as error:  # pragma: no cover —— 门禁层缺失时的可读报错
        log.add(
            f"⚠️ 报告层门禁不可用（{error!r}）—— cross_artifact_consistency "
            "保持 not_checked，**不得视为通过**（FR-021 未运行）"
        )
        return

    # ★给门禁的是**可读的**副本（绝对路径），报告里那份保持相对路径
    sources: list[dict[str, Any]] = []
    for artifact in artifacts:
        copy = dict(artifact)
        absolute = artifact.get("absolute_path")
        if not absolute and artifact.get("path"):
            absolute = workdir / str(artifact["path"])
        if absolute:
            copy["path"] = str(Path(absolute))
        sources.append(copy)

    try:
        verdicts = module.run_report_level_gates(sources)
    except Exception as error:  # noqa: BLE001 —— fail-closed：不得变成 pass
        log.add(
            f"⚠️ 报告层门禁运行失败：{error!r} —— cross_artifact_consistency "
            "保持 not_checked，**不得视为通过**（FR-024 不静默降级）"
        )
        return

    names = {str(verdict.get("name")) for verdict in verdicts}
    for artifact in artifacts:
        # ★用**真实结论**替换逐产物入口给出的那条 not_checked（同名只留一条）
        kept = [c for c in artifact.get("checks", []) if c.get("name") not in names]
        kept.extend(dict(verdict) for verdict in verdicts)
        artifact["checks"] = kept

    summary = "；".join(f"{v.get('name')}={v.get('status')}" for v in verdicts)
    log.add(f"报告层门禁（多产物入口，{len(artifacts)} 份产物）：{summary}（FR-021）")


def run_once(workdir: Path, state: RunState | None = None) -> RunOutcome:
    """跑一次完整流程并返回结果（**不调 sys.exit**，便于测试）。

    `state` 由 `run()` 传入 —— 它是**跨异常边界**的累积容器（R-92）：
    异常穿出本函数时，`run()` 仍能拿到已产出的产物与规划轨迹。
    不传则新建（测试可直接调用）。
    """
    state = RunState() if state is None else state
    log = state.log
    artifacts = state.artifacts
    results = state.results
    workdir = Path(workdir)
    started_at = _utc_now()

    if not workdir.exists() or not workdir.is_dir():
        raise InputError(f"工作目录不存在或不是目录：{workdir}（契约 §2 → 退出码 2）")

    if log.live_path is None and log.lines == []:
        log.live_path = workdir / OUTPUT_DIRNAME / RUN_LOG_FILENAME
    log.add(f"工作目录 {workdir.resolve()}")
    log.add("契约 contracts/workdir-layout.md v1.0.0；退出码语义 0=通过 1=拒交 2=输入错误 3=运行时错误")

    # ---- 1. 输入 ---------------------------------------------------------
    request_text, request_sha = read_request(workdir)
    log.add(f"读取 {REQUEST_FILENAME}：{len(request_text)} 字符，sha256={request_sha[:12]}…")

    materials_dir = workdir / MATERIALS_DIRNAME
    materials_before = snapshot_materials(materials_dir)
    log.add(f"materials/ 只读快照：{len(materials_before)} 个文件（FR-027）")

    # ---- 1.5 KI-2 最小材料阈值（fail-closed，先于任何生成）-----------------
    shortfall = materials_shortfall(materials_dir) if materials_before else None
    if shortfall is not None:
        usable, threshold, numbers = shortfall
        message = (
            f"materials/ 可用正文不足：{usable} 有效字符（汉字/字母/数字，不含标点空白）"
            f" < 阈值 {threshold}（config.MIN_MATERIAL_CONTENT_CHARS，"
            "环境变量 BONSAI_MIN_MATERIAL_CHARS 可覆盖），"
            f"且数字 token 只有 {numbers} 个 < {MIN_MATERIAL_NUMERIC_TOKENS}"
            "（config.MIN_MATERIAL_NUMERIC_TOKENS，"
            "环境变量 BONSAI_MIN_MATERIAL_NUMBERS 可覆盖）。"
            "材料既不够长、也没有足够事实（数字）支撑本次请求"
            " ⇒ 按 KI-2 fail-closed 拒交，不生成空壳/占位产物。"
        )
        log.add(f"❌ {message}")
        raise InputError(message)

    # ★契约 §1.1 情形③：`expect.json` 存在但非法 ⇒ 这里**立刻**抛 InputError（退出码 2）。
    #   刻意放在路由器之前 —— 声明非法时**根本不该**去问路由器或关键词（那是猜测）。
    declared_types = read_expect(workdir)
    if declared_types is not None:
        log.add(
            f"类型来源：**{EXPECT_FILENAME} 声明**（{declared_types}）"
            f"→ 以声明为准，**不做**关键词识别（契约 §1.1 情形① / FR-028）"
        )
    else:
        log.add(
            f"类型来源：无 {EXPECT_FILENAME} → 退回关键词识别 + 路由器"
            "（契约 §1.1 情形②，向后兼容）"
        )

    # ---- 2. 拆解 ---------------------------------------------------------
    router = planner_module.usable_router()
    try:
        route_decision = router.route(request_text, None)
        router_available = bool(router.available())
    except Exception as error:  # noqa: BLE001 —— 路由器违约不得打断主流程
        route_decision = None
        router_available = False
        log.add(f"⚠️ 路由器异常已兜底为弃权：{error!r}（plan §13.4 第 1 条）")

    if route_decision is not None and route_decision.is_trustworthy:
        log.add(
            f"结构层决策核：可采信（source={route_decision.source}，"
            f"artifact_type={route_decision.artifact_type}，arguments={dict(route_decision.arguments)}）"
            "→ 本条请求的类型判定跳过 LLM（plan §13.3）"
        )
    else:
        log.add(
            f"结构层决策核：弃权/不可采信（available={router_available}，"
            f"source={getattr(route_decision, 'source', 'none')}）→ 走确定性拆解/LLM 路径"
        )

    router_types = None
    router_arguments = None
    if route_decision is not None and route_decision.is_trustworthy:
        if route_decision.artifact_type:
            router_types = [route_decision.artifact_type]
        router_arguments = dict(route_decision.arguments)

    plan_result = planner_module.plan(
        request_text,
        request_sha=request_sha,
        artifact_types=router_types,
        declared_types=declared_types,
        router=router,
        router_arguments=router_arguments,
    )
    checklist = plan_result.checklist
    log.add(
        f"清单拆解：{len(checklist.items)} 条 "
        f"({', '.join(f'{item.id}:{item.artifact_type}' for item in checklist.items)})"
    )
    if plan_result.page_count:
        page_count = plan_result.page_count
        log.add(
            f"页数语义：mode={page_count.get('mode')} value={page_count.get('value')} "
            f"source_span={page_count.get('source_span')!r}（FR-011）"
        )
        if plan_result.page_count_overridden_by:
            log.add(f"⚠️ 页数由 {plan_result.page_count_overridden_by} 覆盖（已留痕，plan §13.4 第 5 条）")
    else:
        log.add("页数语义：请求未提出页数约束")

    # ---- 3. 分发（生成 → 门禁）-------------------------------------------
    # ⚠️ `artifacts` / `results` 来自 `state`（不是局部变量）——
    # 异常穿出时 `run()` 仍要能读到"到目前为止真的产出了什么"（R-92）。
    rejections: list[dict[str, Any]] = []
    #: ★T058 / FR-026：**逐条目隔离**后累积的"运行时类"失败。
    #: 它们不是门禁拒交（那 → 退出码 1），而是引擎/写入器/未预期异常（→ 退出码 3）。
    runtime_failures: list[str] = []
    #: ★KI-4 修复：交付前检查探针的逐条目观察（结尾汇总「第 1 轮产物是否回退 / 回退后 exit」）。
    delivery_notes: list[tuple[str, dict[str, Any]]] = []
    for item in checklist.items:
        # 逐条分发，写入范围严格限定在 output/（FR-027）
        #
        # ★T058（FR-026 / SC-008）：**逐条目隔离** —— 一个子任务失败不得让
        # 其它子任务的产物丢失（实测：3 条目请求原本只产出 1 份产物）。
        # ⚠️ R-92：隔离不等于掩盖 —— 失败原因**如实**记进拒因，
        #    且**运行时类**失败仍让整体退出码为 3（不得看起来像成功）。
        result, failure = _dispatch_item_isolated(
            item,
            request_text=request_text,
            workdir=workdir,
            output_dir=workdir / OUTPUT_DIRNAME,
            materials_dir=materials_dir,
            router=router,
        )
        if failure is not None:
            log.add(f"❌ 条目 {item.id}（{item.artifact_type}）运行时失败：{failure}")
            runtime_failures.append(f"条目 {item.id}（{item.artifact_type}）：{failure}")
            if item.status not in (STATUS_DONE, STATUS_REJECTED):
                item.reject(f"运行时失败：{failure}")
            rejections.append(
                {
                    "artifact_path": "",
                    "check": "run_failure",
                    "reason": f"条目 {item.id}（{item.artifact_type}）运行时失败：{failure}",
                }
            )
            continue
        results.append(result)
        if result.artifact_report is not None:
            artifacts.append(result.artifact_report)
        if result.skipped_llm:
            log.add(f"条目 {item.id}：路由器可采信 → 跳过 LLM 调用")
        log.add(f"条目 {item.id}（{item.artifact_type}）→ status={item.status}")
        if result.self_reference_stripped:
            log.add(
                f"条目 {item.id}：生成侧清洗掉元话语 {result.self_reference_stripped} 句"
                "（「本报告数据取自材料文件m.txt」「本节正文需严格依据材料原文」等；"
                "句子级删除，其余句子逐字不动）"
            )
        if result.chart_categories is not None:
            _cc = result.chart_categories
            _cats = "、".join(str(one) for one in (_cc.get("categories") or []))
            log.add(
                f"条目 {item.id}：图表类目由**材料表头**补全（{_cats}）"
                "—— 模型这次没给 categories，表头里写着，照抄而非编造"
            )
        if result.total_section_fix is not None:
            _fx = result.total_section_fix
            log.add(
                f"条目 {item.id}：请求要求合计节，产物没有 ⇒ 宿主补一节"
                f"「{_fx.get('title')}」{_fx.get('chars')} 字"
                f"（照录材料金额 {_fx.get('amounts_listed')} 个，未作推算）"
            )
        if result.topup is not None:
            top = result.topup
            _tbl = top.get("table_repair")
            if isinstance(_tbl, dict) and _tbl.get("enabled"):
                if _tbl.get("table_added"):
                    log.add(
                        f"条目 {item.id}：请求要表格而产物无 table 块 ⇒ 已补一节"
                        f"「{_tbl.get('title')}」（{_tbl.get('rows', 0)} 行 × "
                        f"{_tbl.get('columns', 0)} 列，第 {_tbl.get('rounds', 0)} 轮采纳）"
                    )
                    if _tbl.get("relabelled"):
                        # 数值列没有数字 ⇒ 表头「数值」改成「说明」（单元格一字不动）。
                        # 如实记一笔：读者看到的表头不是模型写的那个。
                        log.add(
                            f"条目 {item.id}：补表的数值列没有数字 ⇒ 表头「数值」改为「说明」"
                        )
                else:
                    _why = (_tbl.get("rejected") or ["未产出可解析的表格"])[-1]
                    log.add(f"条目 {item.id}：请求要表格但补表未成（{_why}）")
            if top.get("error"):
                log.add(f"条目 {item.id}：定向补写未生效（{top['error']}）")
            else:
                # docx 的单位是「节」，pptx 是「页」；共用同一行日志格式。
                if "short_pages_pass1" in top:
                    unit = f"短页 {top.get('short_pages_pass1', 0)}"
                else:
                    unit = f"短节 {top.get('short_sections_pass1', 0)}"
                # ★KI-4 三分列对账（2026-10-31）：`短节 = fixed + reverted + still_short + 余量`。
                #   旧写法把「修好过一次」按轮累加，31/135 行上 N ≠ F+S（算术不自洽）。
                _c = top.get("counts") or {}
                if _c:
                    log.add(
                        f"条目 {item.id}：定向补写 {unit}"
                        f" → fixed {_c.get('fixed', 0)} / reverted {_c.get('reverted', 0)}"
                        f" / still_short {_c.get('still_short', 0)}"
                        f"（余量 {_c.get('residual', 0)}；恒等"
                        f"{'成立' if _c.get('identity_ok') else '失败'}："
                        f"{_c.get('short', 0)} = {_c.get('fixed', 0)}"
                        f" + {_c.get('reverted', 0)} + {_c.get('still_short', 0)}"
                        f" + {_c.get('residual', 0)}）"
                        + (f"（{top['reverted']}）" if top.get("reverted") else "")
                        + _fmt_regressed(top.get("regressed"))
                    )
                    for _why in (_c.get("residual_detail") or []):
                        log.add(
                            f"条目 {item.id}：补写计数对账差异 index={_why.get('index')}"
                            f"（{_why.get('why')}）"
                        )
                    if not _c.get("identity_ok"):
                        # 余量非 0 才打两轮清单：正常路径不打，避免日志膨胀
                        for _rec in (top.get("sections") or [])[:12]:
                            log.add(
                                f"条目 {item.id}：补写明细"
                                f" {_rec.get('title') or _rec.get('index')}"
                                f" 前 {_rec.get('chars_before')} → 后 {_rec.get('chars_after')}"
                                f" ok={_rec.get('ok')} cov8={_rec.get('cov8', '-')}"
                            )
                else:
                    log.add(
                        f"条目 {item.id}：定向补写 {unit}"
                        f" → fixed {top.get('fixed', 0)} / still_short {top.get('still_short', 0)}"
                        + (f"（{top['reverted']}）" if top.get("reverted") else "")
                        + _fmt_regressed(top.get("regressed"))
                    )
                _dropped = top.get("dropped_lines") or []
                if _dropped:
                    _sample = "；".join(
                        f"{d.get('chars', 0)}字「{str(d.get('text', ''))[:12]}」{d.get('why')}"
                        for d in _dropped[:3]
                    )
                    log.add(
                        f"条目 {item.id}：补写剔除去重/脚手架 {len(_dropped)} 行（{_sample}）"
                    )
                _deck = top.get("deck")
                if isinstance(_deck, dict):
                    log.add(
                        f"条目 {item.id}：deck {_deck.get('slides', 0)} 页"
                        f"（cover/closing 跳过 {_deck.get('skipped_cover_closing', 0)}，"
                        f"正文页 {_deck.get('content_pages', 0)}）"
                        f" / 待补页 {_deck.get('short_pages', 0)}"
                    )
                # ★KI-6：补页（只补"页根本不存在"的形态）必须能从日志读出来。
                #   旧日志只有 deck 诊断（那是**补页前**的快照），
                #   读不出"到底加了没加、为什么没加"。
                _exp = top.get("expand")
                if isinstance(_exp, dict) and _exp.get("enabled"):
                    log.add(
                        f"条目 {item.id}：补页 内容页 {_exp.get('content_before', 0)}"
                        f" → {_exp.get('content_after', 0)}"
                        f"（计划 {_exp.get('requested', 0)}，新增 {_exp.get('added', 0)}，"
                        f"未成 {_exp.get('rejected', 0)}，"
                        f"表格页 {'已补' if _exp.get('table_added') else '未补'}）"
                    )
                    if _exp.get("table_rejected"):
                        log.add(f"条目 {item.id}：表格页未采纳（{_exp['table_rejected']}）")
                    for _rec in (_exp.get("records") or []):
                        if _rec.get("rejected"):
                            log.add(
                                f"条目 {item.id}：补页未采纳"
                                f"（{_rec.get('rejected')}；试 {_rec.get('rounds', 0)} 轮）"
                            )
                elif isinstance(_exp, dict) and _exp.get("why"):
                    log.add(f"条目 {item.id}：补页未启用（{_exp['why']}）")

        if result.delivery is not None:
            _del = result.delivery
            delivery_notes.append((item.id, _del))
            _attempts = int(_del.get("attempts", 0) or 0)
            _mode = str(_del.get("mode") or "probe")
            _problems = list(_del.get("problems") or [])
            _fallback = "是" if _del.get("fallback_round1") else "否"
            _first = _problems[0] if _problems else "无留痕"
            if _attempts:
                _tail = ("重试后通过" if _del.get("passed_on_retry")
                         else "重试仍不合格（已放行，交门禁裁决）")
                log.add(
                    f"条目 {item.id}：交付前检查(探针) 触发重试 {_attempts} 次 → {_tail}"
                    f"；第 1 轮产物是否回退={_fallback}（{_first}）"
                )
            else:
                # 探针行**必现**：没有这一行，验收无法区分「检查跑了但没问题」
                # 与「检查根本没接线」（8dd6df2 之前就是后者）。
                log.add(
                    f"条目 {item.id}：交付前检查(探针) {_mode} 模式，0 次重试，"
                    f"不合格 {len(_problems)} 项；第 1 轮产物是否回退={_fallback}"
                    f"（{_first}）"
                )

    rejections.extend(dispatch_module.collect_rejections(results))
    saved = dispatch_module.llm_calls_saved(results)
    log.add(f"LLM 调用节省：{saved}/{len(results)} 条（Needle 可信路由，plan §13.3）")

    # ---- 3b. 报告层判定（T051/T052：多产物入口才跑）------------------------
    # ⚠️ 必须在**所有**条目分发完之后 —— 跨产物一致性需要**全部**产物就位。
    _apply_report_level_gates(artifacts, workdir, log)

    # ---- 4. 收尾校验（materials 只读 + request 未改动）--------------------
    materials_after = snapshot_materials(materials_dir)
    differences = diff_snapshots(materials_before, materials_after)
    if differences:
        # 契约 §3：materials/ 只读。被改动属运行时错误（退出码 3），且必须显式报出。
        message = "materials/ 在流程中被改动（违反 FR-027 只读要求）：" + "；".join(differences)
        log.add(f"❌ {message}")
        for difference in differences:
            rejections.append(
                {"artifact_path": f"{MATERIALS_DIRNAME}/", "check": "provenance", "reason": difference}
            )
        finished_at = _utc_now()
        report = make_quality_report(
            workdir=workdir,
            started_at=started_at,
            finished_at=finished_at,
            artifacts=artifacts,
            rejections=rejections,
        )
        write_report(workdir, report)
        log.add("结论：运行时错误（materials/ 被改动）→ 退出码 3")
        write_log(workdir, log)
        return RunOutcome(
            exit_code=EXIT_RUNTIME_ERROR, report=report, log=log, message=message
        )

    after_request_path = workdir / REQUEST_FILENAME
    if sha256_file(after_request_path) != request_sha:
        message = f"{REQUEST_FILENAME} 在流程中被改动（违反契约 §3）"
        log.add(f"❌ {message}")
        finished_at = _utc_now()
        report = make_quality_report(
            workdir=workdir,
            started_at=started_at,
            finished_at=finished_at,
            artifacts=artifacts,
            rejections=rejections,
        )
        write_report(workdir, report)
        log.add("结论：运行时错误（request.txt 被改动）→ 退出码 3")
        write_log(workdir, log)
        return RunOutcome(
            exit_code=EXIT_RUNTIME_ERROR, report=report, log=log, message=message
        )
    log.add(f"materials/ 复核：{len(materials_after)} 个文件校验和一致（FR-027 ✅）")

    # ---- 5. 结论 ---------------------------------------------------------
    finished_at = _utc_now()
    report = make_quality_report(
        workdir=workdir,
        started_at=started_at,
        finished_at=finished_at,
        artifacts=artifacts,
        rejections=rejections,
    )
    report_path = write_report(workdir, report)

    #: ★T059（FR-024）：运行时失败的**显式**说明 —— 必须出现在 stderr 上。
    #: 逐条目隔离后失败不再穿出本函数，若不带出来，
    #: CLI 就只会说一句「失败：exit=3」而**不说是为什么**（看起来像原因不明）。
    failure_message = ""
    if runtime_failures:
        # ★T058 + 契约 §2：**运行时类**失败必须仍是退出码 3 ——
        # 逐条目隔离（不让一个子任务拖垮其它子任务）**不得**被读成"降级为普通拒交"。
        # 二者是两件事：**产物不丢**（隔离）与**失败不掩盖**（退出码 3 + 显式原因）。
        exit_code = EXIT_RUNTIME_ERROR
        failure_message = (
            f"运行时错误（产物层/门禁层未就绪或条目内异常）：{'；'.join(runtime_failures)}"
        )
        # ⚠️ 措辞必须区分【已产出】与【已通过门禁】——
        # `artifacts` 是**保留在报告里的产物条数**，其中可能有被门禁拒绝的。
        # 实测反例（多产物 E2E）：唯一那份产物 `deliverable=False`（被 content_amount /
        # provenance 拒绝），而此前的措辞写的是"已**成功**的 1 份产物"——**那是假话**。
        # 与 task-41 的 R-92 同族：日志字段必须能回答"这个值从哪来"。
        passed = sum(1 for a in artifacts if a.get("deliverable") is True)
        log.add(
            f"结论：**运行时错误**（{len(runtime_failures)} 个条目在生成/门禁阶段失败）"
            f"→ 退出码 3；已产出的 {len(artifacts)} 份产物**保留**在报告中"
            f"（其中通过门禁 {passed} 份）—— 不因失败而丢弃（FR-026）"
        )
        for line in runtime_failures:
            log.add(f"  ⚠️ {line}")
    elif report["deliverable"]:
        exit_code = EXIT_OK
        log.add(f"结论：全部 {len(checklist.items)} 条通过门禁，deliverable=true → 退出码 0")
    else:
        exit_code = EXIT_REJECTED
        rejected = [item.id for item in checklist.items if item.status == STATUS_REJECTED]
        not_done = [item.id for item in checklist.items if item.status != STATUS_DONE]
        log.add(
            "结论：**拒交**（流程正常完成，但产物未通过门禁）"
            f"deliverable=false，rejected={rejected or not_done} → 退出码 1"
        )
        log.add("说明：退出码 1 是正常的拒交结果，**不是崩溃**（契约 §2 / 宪法 6.3）")

    # ★KI-4 修复：交付前检查的「第 1 轮产物是否回退 / 回退后 exit」必须在**同一行**里
    # 可读 —— 否则验收只能从 exit 反推回退发生过，读不出「回退后是 1 还是 3」。
    if delivery_notes:
        _retried = sum(1 for _, d in delivery_notes if int(d.get("attempts", 0) or 0))
        _fallbacks = sum(1 for _, d in delivery_notes if d.get("fallback_round1"))
        _flagged = sum(1 for _, d in delivery_notes if (d.get("problems") or []))
        log.add(
            f"交付前检查(探针)汇总：{len(delivery_notes)} 条（不合格 {_flagged} 条，"
            f"触发重试 {_retried} 条，第 1 轮产物回退 {_fallbacks} 条）"
            f"→ 回退后 exit={exit_code}"
        )

    # ★R-92：正常收尾路径也**必须**如实说产出了什么 —— 此前只有异常路径说这句话。
    _log_production_summary(log, workdir / OUTPUT_DIRNAME)

    write_log(workdir, log)
    return RunOutcome(
        exit_code=exit_code,
        report=report,
        log=log,
        report_path=report_path,
        message=failure_message,
    )


def _failure_report(
    workdir: Path, started_at: str, reason: str, state: RunState | None = None
) -> dict[str, Any]:
    """输入错误/运行时错误也要落盘一份报告（FR-017：每次运行都必须有报告）。

    ★R-92：**保留** `state` 里已累积的产物与拒因，而不是写一份空报告。
    异常路径与正常路径必须**同等**维护报告真实性 ——
    否则已成功的产物会"孤儿化"（文件在 `output/` 里、报告里却没有）。

    ⚠️ **为什么不用顶层 `failure: {kind, reason}` 字段**：
    契约 `quality-report.schema.json` 顶层是 `additionalProperties: false`，
    允许的键只有 version / workdir / started_at / finished_at / model /
    artifacts / deliverable / rejections。
    **加一个顶层字段就是改契约** —— 而 `specs/` 不在本任务写范围内。
    ⇒ 故改为**在契约已有的 `rejections[]` 里如实表达**（见下）。
    """
    artifacts = list(state.artifacts) if state is not None else []
    rejections = (
        list(dispatch_module.collect_rejections(state.results)) if state is not None else []
    )
    rejections.append(
        {
            "artifact_path": "",
            # ★不得冒充门禁（R-92）：本条失败**没有任何门禁检查跑过**。
            # 原先这里写 `"provenance"` —— 那是一个真实门禁名，于是报告读起来像
            # "provenance 门禁判它不合格"。**那是伪造判据**：
            # 门禁连跑都没跑到（`ArtifactReport.checks[].name` 的 enum 里才有门禁名）。
            # 契约里 `rejections[].check` 是**自由字符串**，故此处用自述式的值：
            # 它陈述"整轮运行失败"，不冒充任何一个具体门禁。
            "check": "run_failure",
            "reason": reason,
        }
    )
    return make_quality_report(
        workdir=workdir,
        started_at=started_at,
        finished_at=_utc_now(),
        artifacts=artifacts,
        rejections=rejections,
    )


def run(workdir: Path) -> int:
    """CLI 主流程：返回**进程退出码**（唯一产出退出码的地方）。"""
    workdir = Path(workdir)
    started_at = _utc_now()
    # ★跨异常边界的累积状态（R-92）：异常路径也要能读到"真的产出了什么"。
    state = RunState()
    try:
        outcome = run_once(workdir, state)
    except InputError as error:
        print(f"输入错误：{error}", file=sys.stderr)
        print(f"退出码 {EXIT_INPUT_ERROR}（输入错误）", file=sys.stderr)
        _best_effort_report(workdir, started_at, f"输入错误：{error}", state)
        return EXIT_INPUT_ERROR
    except ContextWindowExceeded as error:
        # ★D-11：材料超出本机上下文上限 ⇒ 输入错误（2），不是运行时错误（3）。
        print(f"输入错误：{error}", file=sys.stderr)
        print(f"退出码 {EXIT_INPUT_ERROR}（输入错误）", file=sys.stderr)
        _best_effort_report(workdir, started_at, f"输入错误：{error}", state)
        return EXIT_INPUT_ERROR
    except dispatch_module.ArtifactEngineUnavailable as error:
        # 契约：3 = 运行时错误（模型加载失败、推理引擎不可用）。未就绪的写入器/门禁同属此类。
        print(f"运行时错误（产物层/门禁层未就绪）：{error}", file=sys.stderr)
        print(f"退出码 {EXIT_RUNTIME_ERROR}（运行时错误）", file=sys.stderr)
        _best_effort_report(workdir, started_at, f"运行时错误：{error}", state)
        return EXIT_RUNTIME_ERROR
    except planner_module.PlanError as error:
        print(f"运行时错误（请求无法拆解）：{error}", file=sys.stderr)
        print(f"退出码 {EXIT_RUNTIME_ERROR}（运行时错误）", file=sys.stderr)
        _best_effort_report(workdir, started_at, f"运行时错误：{error}", state)
        return EXIT_RUNTIME_ERROR
    except RuntimeFailure as error:
        print(f"运行时错误：{error}", file=sys.stderr)
        _best_effort_report(workdir, started_at, f"运行时错误：{error}", state)
        return EXIT_RUNTIME_ERROR
    except Exception as error:  # noqa: BLE001 —— 任何未预期异常都是运行时错误，且必须留痕
        traceback.print_exc()
        print(f"运行时错误（未预期异常）：{error!r}", file=sys.stderr)
        _best_effort_report(workdir, started_at, f"运行时错误（未预期异常）：{error!r}", state)
        return EXIT_RUNTIME_ERROR

    if outcome.message:
        print(outcome.message, file=sys.stderr)
    deliverable = outcome.report.get("deliverable")
    if outcome.exit_code == EXIT_OK:
        print(f"完成：deliverable=true，退出码 {EXIT_OK}")
    elif outcome.exit_code == EXIT_REJECTED:
        print(
            f"拒交：流程正常完成但 deliverable=false（{len(outcome.report.get('rejections', []))} 项拒因），"
            f"退出码 {EXIT_REJECTED}",
            file=sys.stderr,
        )
    else:
        print(f"失败：exit={outcome.exit_code}，deliverable={deliverable}", file=sys.stderr)
    return outcome.exit_code


def _log_production_summary(log: RunLog, output_dir: Path) -> None:
    """如实记一句「这次到底产出了什么」（R-92：**每条**路径都要维护这句话）。

    ⚠️ 判据必须是**磁盘事实**（`produced_files`），不是「代码走了哪条分支」——
    否则正常路径会漏报、异常路径会说反。
    ★T058 的教训：把这句话只挂在 `_best_effort_report` 上，
    一旦逐条目隔离让失败不再穿出异常路径，**它就不说了** ——
    "什么都没产出"于是变成一句只在部分路径出现的、不可靠的话。
    """
    produced = produced_files(output_dir)
    if produced:
        names = "、".join(path.name for path in produced)
        log.add(
            f"本次运行已产出 {len(produced)} 个产物文件：{names}（已列入报告，FR-017）"
        )
    else:
        log.add("本次运行未产出任何产物；报告已落盘以便追溯（FR-017）。")


def _best_effort_report(
    workdir: Path, started_at: str, reason: str, state: RunState | None = None
) -> None:
    """尽力写一份失败报告；写不进去也不能掩盖真实退出码。

    ★R-92：**不重建**日志 —— 若 `state` 带着已累积的轨迹，就在它后面**追加**，
    而不是 `log = RunLog()` 覆盖掉（真实案例里 13 行轨迹只剩 2 行）。
    """
    if not workdir.exists() or not workdir.is_dir():
        return
    try:
        report = _failure_report(workdir, started_at, reason, state)
        write_report(workdir, report)
        log = state.log if state is not None else RunLog()
        log.add(reason)
        _log_production_summary(log, workdir / OUTPUT_DIRNAME)
        write_log(workdir, log)
    except Exception as error:  # noqa: BLE001 —— 报告写失败只提示，不改变退出码
        print(f"（提示：失败报告未能落盘：{error!r}）", file=sys.stderr)


def build_parser() -> argparse.ArgumentParser:
    # 版本号取自**安装元数据**（`importlib.metadata`），不读 git、不读工作区文件：
    # 归档件（`git archive`）解包后在任意干净 venv 里装好，`--version` 都能答出同一个值
    # —— 这是 `WAIVER-cli-version-20261031.md` §4 的关闭条件。
    # 惰性导入：`bonsai_office/__init__` 只依赖标准库，不会与 cli 的其它导入形成环。
    from bonsai_office import __version__

    parser = argparse.ArgumentParser(
        prog="bonsai-office",
        description="面向轻薄本的本地办公 Agent（离线，CPU 可跑）",
    )
    # 放在**顶层** parser 上：argparse 的 `version` 是 eager 动作，先于子命令必填校验执行，
    # 故 `bonsai-office --version` 不会因缺 `run` 而落到 rc=2（WAIVER §1 的复现命令）。
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
        help="打印版本号（取安装元数据）并退出",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser(
        "run",
        help="按契约跑一次办公请求（workdir 内含 request.txt，产物落在 workdir/output/）",
    )
    run_parser.add_argument(
        "--workdir",
        required=True,
        type=Path,
        help="工作目录（契约 contracts/workdir-layout.md）",
    )

    serve_parser = subparsers.add_parser(
        "serve",
        help="启动 Agent 控制台（浏览器界面，默认 http://127.0.0.1:8765）",
    )
    serve_parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本机）")
    serve_parser.add_argument("--port", type=int, default=8765, help="端口（默认 8765）")
    serve_parser.add_argument(
        "--home",
        type=Path,
        default=None,
        help="作业目录（默认 ~/.bonsai-office/ui）",
    )
    serve_parser.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command == "run":
        return run(args.workdir)
    if args.command == "serve":
        from bonsai_office.webui.server import serve

        return serve(
            host=args.host,
            port=args.port,
            home=args.home,
            open_browser=not args.no_open,
        )
    parser.error(f"未知子命令：{args.command!r}")  # pragma: no cover
    return EXIT_INPUT_ERROR  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
