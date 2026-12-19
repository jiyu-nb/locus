"""分发（T045）：清单条目 → 产物生成器 → 逐项过门禁 → 绑定或拒交。

## 三条不可动摇的规则

1. **门禁说了算**（plan §13.2 第③层）：任何模型（含 Needle）都不得替代门禁。
   本模块只做"跑门禁、按门禁结论改状态"，不自己判质量。
2. **未通过不得绑定**：门禁未全通过 → 条目 `rejected`、`artifact_path` 置 `null`、
   拒因进 `rejections`（FR-017 / 宪法 6.5）。这条由 `ChecklistItem.reject()`
   强制，本模块无法绕过。
3. **没就绪就显式报错**（宪法 6.3 / FR-024）：写入器与门禁层由其它任务并行开发，
   未就绪时抛 `ArtifactEngineUnavailable`，**绝不静默跳过**生成或门禁 ——
   "跳过"会让报告看起来通过而磁盘上什么都没有，那是旧项目的老毛病。

## 为什么用延迟导入

`artifacts/*_writer.py` 与 `gates/report.py` 此刻可能还不存在。延迟导入让
"文件还没写"与"导入即崩"两种情况都变成**可读的错误**而不是 import 期的
连锁失败；等对方交付后，本模块**一行都不用改**就会自动接上。
"""

from __future__ import annotations

import hashlib
import importlib
import inspect
import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from bonsai_office.orchestration import numbers as numbers_module
from bonsai_office.orchestration.gate_content import content_for_gates
from bonsai_office.orchestration.checklist import Checklist, ChecklistItem
from bonsai_office.orchestration.router import RouteDecision, Router, get_router

#: 契约 `quality-report.schema.json#/$defs/CheckResult.name` 的枚举。
#: 本地缓存一份用作出参校验（门禁层返回的名字若不在此列，报告会不合契约）。
VALID_CHECK_NAMES: frozenset[str] = frozenset(
    {
        "placeholder_text",
        "provenance",
        "arithmetic",
        "repeated_slide",
        "content_amount",
        "chart_data_points",
        "count_semantics",
        "render_readback",
        "real_table",
        "cross_artifact_consistency",
        "instruction_echo",
        "template_residue",
        "total_section_summary",
        "outline_scaffold",
    }
)

VALID_CHECK_STATUSES: frozenset[str] = frozenset({"pass", "fail", "not_checked"})

@dataclass(frozen=True)
class GeneratorSpec:
    """某个产物写入器的**调用形态**声明（模块、入口、形参名、是否自己落盘）。

    为什么需要显式声明，而不是运行时"按签名猜"（R-40 / R-42 的根因修复）：

    * 写入器的形参名**不统一**是分层并行开发的正常结果 ——
      `write_pptx(deck, pptx_path)` / `write_docx(doc, docx_path)` /
      `render_svg(chart, width, height) -> str`。三者没有共同的参数名约定。
    * 「猜名字」（`_PATH_KEYS = ("path", "pptx_path", "docx_path", ...)`）**必然要
      为尚未交付的产物预先编造名字**。猜错了是**静默错**：名字不在真实签名里，
      就永远不会被注入，直到有人真去跑那条端到端。
    * 声明式则把"名字对不对"变成一个**可断言的事实** —— 见
      `generator_wiring_problems()`：声明与真实签名不一致就**报错**，
      而不是等到运行时才表现为一句难懂的 `TypeError`。

    Attributes:
        content_param: 内容对象传给哪个形参名。
        path_param: 产物**路径**传给哪个形参名；`None` = 该写入器不落盘
            （返回内容文本，由本模块 `_write_produced()` 落盘）。
        returns_path: `True` = 写入器自己落盘并返回 `Path`；
            `False` = 返回内容（如 SVG 文本）。
    """

    module: str
    attribute: str
    content_param: str
    path_param: str | None
    returns_path: bool


#: 产物生成器的**调用形态**表：`artifact_type -> GeneratorSpec`。
#:
#: ⚠️ 这些是产物层**真实**的对外入口与形参名（逐个用 `inspect.signature` 核对过，
#: 不是猜的）。真实签名（2026-10-12 实测，task-40 复核）：
#:   * `pptx_writer.write_pptx(deck: DeckContent, pptx_path) -> Path`
#:   * `docx_writer.write_docx(doc: DocContent, docx_path) -> Path`
#:   * `chart.render_svg(chart: ChartContent, width=960, height=540) -> str`（返回文本，本模块落盘）
#:   * `xlsx_writer.write_xlsx(sheet: SheetContent, xlsx_path) -> Path`
#:
#: ★**四类产物至此全部已交付**（`xlsx` 由 task-37 交付，见 `CONTENT_ADAPTER_TABLE`）。
#: 故上面不再有"尚未交付"的占位行 —— 早前那一行写的是
#: 「`xlsx_writer.write_xlsx(...)` —— **模块尚未交付**（合法 defer，见下）」，
#: **它随 task-37 的交付当天就变成了假话**，且没有任何测试会因此变红（R-79）。
#:
#: ⚠️ **这一条值得记住，它比"改个注释"重要**：那行假话位于**同一个文件**里，
#: 却**不在**那次交付被授权的**改动格子**里 ——
#: **⇒「按文件切分写范围」这种做法【本身】无法覆盖「因交付而陈旧的文本」。
#: 只有「交付时做反向影响清单」这个动作能覆盖。**（R-79）
#:
#: ## ★「未交付」与「接线错」是两类状态，不得混为一谈（R-42）
#:
#: 本文件原先这里写着「docx / xlsx 的写入器**尚未交付**（T049/T053）。
#: **故意留空**而不是指向一个猜出来的函数名」。这句注释**每次读起来都是对的**，
#: 但它把两类**性质完全不同**的状态混成了一句话：
#:
#: | 状态 | 含义 | 正确处置 |
#: |---|---|---|
#: | **模块不存在** | 产物层还没交付 | **合法 defer** —— 运行时显式报错（退出码 3），**不是缺陷** |
#: | **模块存在但接不上** | 形参名对不上 | **真实缺陷** —— 必须有人去修 |
#:
#: 混在一起的后果（R-40 的成因）：
#: **T049 交付后 `docx_writer.py` 已存在、`GENERATOR_TABLE` 也已登记 docx，
#: 但没人去跑 docx 端到端** —— 因为那句注释让"没有 docx"看起来仍然成立，
#: 而**接受这条注释的人不会去试一条据说还不存在的链路**。
#: 于是 `write_docx(doc, docx_path)` 的两个形参名从未被任何人核对过，
#: docx 端到端**从未跑通**，直到有人（Lead）碰巧用真实 docx 请求跑了一次。
#:
#: **修复的关键不是"再补几个名字"，而是让这两类状态变得可区分**：
#: `generator_wiring_problems()` 只对**已交付**的模块做校验，
#: 「模块不存在」直接跳过（合法 defer），**只有"存在但接不上"才会进问题列表**。
#: 于是 xlsx 交付当天，若其真实形参名与下面的声明不符，**测试立刻变红** ——
#: 不需要任何人预先猜 `xlsx_path`，也不需要再写一条注释来解释缺口。
#: ★R-187（开发者裁定 2026-10-19，方案 B2）：**按需求决定给不给数字表**。
#:
#: ## 为什么不能"总给表"
#:
#: 槽位机制的本意是**让宿主替模型算**（合计/平均/占比/差值）。但 `dispatch` 原先
#: **只要有 materials 就建表** ⇒ 提示词对所有 kind 注入"每个业务数字都必须用槽位"。
#: 实测代价（plan §15.26，同一批材料只改给不给表）：
#:
#: | 口径 | pptx 入库率 |
#: |---|---|
#: | 总给表 | **20–30%** |
#: | 不给表（材料比对） | **60%** |
#:
#: 两种口径**都是 fail-closed、都对着材料核对** —— 差别不在严格程度，而在
#: 模型要不要额外会写 `{num:nX}`。而这个能力对**没有算术需求**的请求毫无价值：
#: 逐字抄材料里的数字，`provenance` 的材料比对路径照样能核对。
#:
#: ## 判据（两条，任一成立才建表）
#:
#: 1. **清单约束要合计行**（`constraints.requires_total_row`）——宿主必须算；
#: 2. **请求里有算术意图**（合计/汇总/平均/占比/差值/同比…）——模型需要宿主代算。
#:
#: ⚠️ 只看**请求文本**，不看材料文本：材料里到处是数字不代表用户要算。
#: 把材料数字密度当判据（方案 B1）是**错的方向** —— "材料碰巧数字多"与
#: "用户要算数"是两件事，前者不该改变产物口径。
ARITHMETIC_REQUEST_KEYWORDS: tuple[str, ...] = (
    "合计", "总计", "小计", "汇总", "求和", "累计", "总额",
    "加总", "累加", "加和",
    "平均", "均值",
    "占比", "比重", "比例", "百分比",
    "差额", "差值", "相差", "增减",
    "同比", "环比",
    "占多少", "是多少",
)


def needs_number_table(request_text: str, item: Any) -> bool:
    """【已废弃 · R-214】按请求措辞判断要不要数字表。

    ⚠️ **不要再使用本函数做建表决策。** `dispatch` 已改为
    "材料里有数字就建表"（见下方数字表段落的注释）。保留它只为兼容
    既有外部调用方与测试；语义与生产行为**已经脱钩**。

    为什么废弃：旧假设是"请求没有算术意图 ⇒ 不需要表 ⇒ 走材料比对，
    判据不放松"。实测推翻了它 —— 没有表时模型可以写任意数字，门禁只能
    事后判它不在材料里；造数据侧实测 `provenance` 失败 **223 次**（占全部
    失败一半）。数字表的真实作用是**防编造的机械约束**，不是算数辅助。

    正确判据见 :func:`bonsai_office.orchestration.prompt_build.should_build_number_table`。
    """
    constraints = getattr(item, "constraints", None) or {}
    try:
        if constraints.get("requires_total_row"):
            return True
    except AttributeError:  # 约束不是 Mapping —— 不因它炸掉整条管线
        pass
    text = request_text or ""
    return any(keyword in text for keyword in ARITHMETIC_REQUEST_KEYWORDS)


GENERATOR_SPECS: dict[str, GeneratorSpec] = {
    "pptx": GeneratorSpec(
        "bonsai_office.artifacts.pptx_writer", "write_pptx",
        content_param="deck", path_param="pptx_path", returns_path=True,
    ),
    "docx": GeneratorSpec(
        "bonsai_office.artifacts.docx_writer", "write_docx",
        content_param="doc", path_param="docx_path", returns_path=True,
    ),
    "chart": GeneratorSpec(
        "bonsai_office.artifacts.chart", "render_svg",
        # ⚠️ chart 是**第三种形态**：返回 SVG 文本、不落盘 → `path_param=None`。
        # 单靠"按签名猜"看不出这一点（`render_svg` 的第 2 个形参是 `width`，
        # 若按位置注入路径，会把**路径当成宽度**传进去）。
        content_param="chart", path_param=None, returns_path=False,
    ),
    "xlsx": GeneratorSpec(
        "bonsai_office.artifacts.xlsx_writer", "write_xlsx",
        content_param="sheet", path_param="xlsx_path", returns_path=True,
    ),
}

#: 产物生成器表：`artifact_type -> (module, callable)`。
#:
#: **由 `GENERATOR_SPECS` 派生**，保持既有形状不变（有测试用
#: `monkeypatch.setitem(GENERATOR_TABLE, ...)` 人为制造"模块不可加载"）。
#: 调用形态（形参名等）的唯一真相源是 `GENERATOR_SPECS`。
GENERATOR_TABLE: dict[str, tuple[str, str]] = {
    kind: (spec.module, spec.attribute) for kind, spec in GENERATOR_SPECS.items()
}

#: 门禁汇总器的延迟导入位置（T044，另一任务）。
GATE_RUNNER_TABLE: tuple[tuple[str, str], ...] = (
    ("bonsai_office.gates.report", "run_gates"),
    ("bonsai_office.gates.report", "check_artifact"),
)

#: 默认产物扩展名（写入器返回 Path 时以它为准，返回文本时用这里的名字落盘）。
DEFAULT_SUFFIX: dict[str, str] = {
    "pptx": ".pptx",
    "docx": ".docx",
    "xlsx": ".xlsx",
    "chart": ".svg",
}

#: 模型层的**唯一**插入点：把某个清单条目变成产物层能消费的内容对象。
#:
#: plan §6 规定"模型输出必须是结构化 JSON（由 pydantic 校验）"，而
#: `artifacts/content.py` 是"模型输出与各产物写入器之间的唯一中间层"。
#: 故本模块只认这个函数名 —— 模型层交付后**无需改动本文件**即自动接上。
CONTENT_PROVIDER_TABLE: tuple[tuple[str, str], ...] = (
    ("bonsai_office.model.schema", "item_to_content"),
    ("bonsai_office.model.schema", "content_for_item"),
    ("bonsai_office.model.runtime", "item_to_content"),
)


class ArtifactEngineUnavailable(RuntimeError):
    """**运行级**：产物生成器或门禁层尚未就绪。

    CLI 把本异常映射为**退出码 3（运行时错误）**并写明缺什么 ——
    契约里 3 = "模型加载失败、推理引擎不可用"，未就绪的写入器同属此类。

    ⚠️ 与 `ItemContentRejected` 的**分界**（R-42 同族，本模块的第二次同类拆分）：
    本类 = 「**这一整套跑不了**」（模块不存在、引擎起不来、门禁汇总器缺失）；
    后者 = 「**这一条不合格**」（模型给的块与该产物对不上）。
    两类混同过一次，后果是**条目级内容问题升级成运行级中止** ——
    其余条目被连坐、已成功的产物从报告里消失（见 `ItemContentRejected`）。
    """


class ItemContentRejected(ValueError):
    """**条目级**：模型交回的契约 `Item` 适配不成该产物的内容对象。

    ## 为什么它不该是 `ArtifactEngineUnavailable`（R-92）
    契约 `contracts/workdir-layout.md:31-41`：
    ```
    1 = 有产物未通过门禁（不是崩溃，是正常的"拒交"结果）
    3 = 运行时错误（模型加载失败、推理引擎不可用）
    ```
    「条目 `xlsx-01` 的表格第 1 行有 4 个单元格、超过表头 3 列」**不属于** 3 的定义：
    引擎好好的、产物层好好的，**只是这一条的内容不合格**。

    **⇒ 归条目级：该条目 `rejected`、其余条目继续、该轮正常结束 → 退出码 1。**

    ## 曾经的后果（实测，非推测）
    升级为运行级 ⇒ 异常穿出 `run_once` ⇒ CLI 的 `_best_effort_report` 用**新建的**
    `RunLog()` 覆盖轨迹、并写 `artifacts=[]` ⇒
    **已成功条目的产物从报告里消失，而文件仍在 `output/` 里**
    （"孤儿化"：存在、已过门禁、却不可见），且日志声称"本次运行未产出任何产物"——**那是假话**。
    """


@dataclass
class DispatchResult:
    """单条目的分发结果，供 CLI 汇总报告。"""

    item: ChecklistItem
    decision: RouteDecision
    #: 路由器是否可信到**跳过 LLM**（plan §13.3 的省调用路径）。
    skipped_llm: bool
    #: 契约 `ArtifactReport` 形状的 dict；生成/门禁未跑成时为 `None`。
    artifact_report: dict[str, Any] | None = None
    #: 本条目产生的拒因（契约 `QualityReport.rejections` 的元素）。
    rejections: list[dict[str, Any]] = field(default_factory=list)
    #: 生成侧定向补写的统计（KI-1）；未启用 / 未发生时 `None`。
    topup: dict[str, Any] | None = None
    #: 交付前结构检查（`model.delivery`）的探针：是否触发重试、重试后是否通过。
    #: 只有真实模型路径上的 pptx 条目会有值；其余情况 `None`。
    delivery: dict[str, Any] | None = None
    #: 宿主确定性兜底补的「合计节」（`model.total_section`）。未触发时为 `None`。
    #: 记在结果里而不是只写日志：**补过几节、每节多少字**是审计要用的事实。
    total_section_fix: dict[str, Any] | None = None
    #: 宿主从**材料表头**给图表补出的类目（`artifacts/chart_derive.py`）。未补时为 `None`。
    #: 记在结果里而不是只写日志：图表有没有横轴标签是**读者可见**的事实，
    #: 报告要能回答「这张图为什么有（没有）类目」。
    chart_categories: dict[str, Any] | None = None
    #: 生成侧确定性清洗掉的**自指元话语句数**（`topup_selfref`）。0 表示产物本来就干净。
    #: 单独记一个字段而不是只写日志：清洗会**减少字数**，与补写（增加字数）方向相反，
    #: 两者必须在报告里分开看，否则「这节为什么又变短了」无从归因。
    self_reference_stripped: int = 0


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _call_supported(func: Callable[..., Any], **kwargs: Any) -> Any:
    """按目标函数的**实际签名**过滤 kwargs 后调用。

    目的：让并行开发的两层不必反复对齐参数表 —— 写入器/门禁只要声明它需要的
    参数名（`item` / `request` / `constraints` / `kind` / `artifact_path`），
    多余的 kwargs 会被丢掉，而不是抛 `TypeError`。
    """
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):  # 内建/不可内省：原样调用
        return func(**kwargs)

    accepts_var_kwargs = any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in signature.parameters.values()
    )
    if accepts_var_kwargs:
        return func(**kwargs)

    applicable = {key: value for key, value in kwargs.items() if key in signature.parameters}
    return func(**applicable)


def _accepts_explicitly(func: Callable[..., Any], name: str) -> bool:
    """该函数**显式声明**了形参 `name` 吗（`**kwargs` **不算**）？

    ★与 `_call_supported` 的判据**刻意不同**，理由见 `dispatch_item` 里
    "数字表只传给显式声明了该形参的提供者"那段实测说明：
    `**kwargs` 只证明"能接住"，不证明"会消费"—— 接住之后往往是**转发**，
    而下游（`generate_model_output`）签名固定、没有 `**kwargs` ⇒ `TypeError`。
    """
    try:
        parameters = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False
    return name in parameters


def _load_callable(module_name: str, attribute: str) -> Callable[..., Any]:
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as error:
        raise ArtifactEngineUnavailable(
            f"运行时模块未就绪：{module_name}（导入失败：{error}）。"
            "该模块由其它任务并行交付；按 FR-024 显式报错，不静默跳过。"
        ) from error
    try:
        return getattr(module, attribute)
    except AttributeError as error:
        raise ArtifactEngineUnavailable(
            f"模块 {module_name} 已存在但缺少 {attribute}()。"
            "请确认该模块的对外函数名（见 dispatch.GENERATOR_TABLE / GATE_RUNNER_TABLE）。"
        ) from error


def get_generator(artifact_type: str) -> Callable[..., Any]:
    """取得某产物类型的生成器（延迟导入）。"""
    if artifact_type not in GENERATOR_TABLE:
        raise ArtifactEngineUnavailable(
            f"未知产物类型 {artifact_type!r}（已知：{sorted(GENERATOR_TABLE)}）"
        )
    module_name, attribute = GENERATOR_TABLE[artifact_type]
    return _load_callable(module_name, attribute)


#: `dispatch_item` 调用生成器时会**按名字**供给的键（除路径外）。
#:
#: ⚠️ 这份集合是 `generator_wiring_problems()` 的判据来源，而
#: `generator_non_path_kwargs()` 是**运行时实际**的供给来源 ——
#: 二者由 `test_generator_supplied_keys_match_registry` 断言一致，
#: 防止"检查器"与"被检查的真实行为"悄悄漂移（那会让本检查退化成假绿）。
GENERATOR_SUPPLIED_KEYS: frozenset[str] = frozenset(
    {
        "content",   # 内容对象（通用名）
        "item",      # 清单条目
        "kind",
        "artifact_type",
        "route_decision",
        "arguments",
        "number_table",  # ★§14.2：宿主数字表（写入器据此替换槽位，§14.4）
    }
)


def generator_non_path_kwargs(
    content: Any, *, item: Any, decision: Any, number_table: Any = None
) -> dict[str, Any]:
    """`dispatch_item` 调用生成器时供给的**非路径** kwargs。

    内容对象以 `content_param` 声明的名字传入（见 `GENERATOR_SPECS`）——
    **不再靠"把所有可能的名字都塞进去"**（R-40 的名单法）。

    `number_table`（§14.2 / §14.4）：产物层据此做槽位替换。
    ⚠️ 它**必须**出现在这里，否则 `generator_wiring_problems()` 会（正确地）
    报"必填形参无人供给"—— 那个静态自检正是为了防止"声明了却没接上"。
    """
    return {
        "content": content,
        "item": item,
        "kind": item.artifact_type,
        "artifact_type": item.artifact_type,
        "route_decision": decision,
        "arguments": dict(decision.arguments),
        "number_table": number_table,
    }


def get_generator_spec(artifact_type: str) -> GeneratorSpec | None:
    """取得某产物类型的调用形态声明；无法对应时返回 `None`。

    ⚠️ **按 `GENERATOR_TABLE` 的当前表项反查**，而不是直接 `GENERATOR_SPECS[type]` ——
    因为 `GENERATOR_TABLE` 可能被测试用 `monkeypatch.setitem` 改写
    （人为制造"模块不可加载"以锁住 fail-closed 防线）。
    表项被改写时不套用旧声明，交由写入器自己的签名决定。
    """
    entry = GENERATOR_TABLE.get(artifact_type)
    if entry is None:
        return None
    spec = GENERATOR_SPECS.get(artifact_type)
    if spec is not None and entry == (spec.module, spec.attribute):
        return spec
    for candidate in GENERATOR_SPECS.values():
        if entry == (candidate.module, candidate.attribute):
            return candidate
    return None


def _spec_problems(artifact_type: str, spec: GeneratorSpec) -> list[str]:
    """校验**单个**调用形态声明与真实签名是否一致（`generator_wiring_problems` 的实现）。

    **模块不存在 → 返回空列表（合法 defer，不是缺陷）**，理由见
    `GENERATOR_SPECS` 的 R-42 注释。
    """
    try:
        module = importlib.import_module(spec.module)
    except ModuleNotFoundError:
        return []  # 未交付 —— 合法 defer
    function = getattr(module, spec.attribute, None)
    if function is None:
        return [
            f"{artifact_type}: 模块 {spec.module} 已存在，但没有 {spec.attribute}()"
        ]

    try:
        parameters = inspect.signature(function).parameters
    except (TypeError, ValueError):  # 不可内省（内建/C 扩展）→ 无从校验
        return []

    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()):
        return []  # 收 **kwargs，任何名字都能接上

    problems: list[str] = []
    # 声明本身必须落在真实签名里 —— 否则就是"猜出来的名字"（静默错）。
    for label, declared in (
        ("content_param", spec.content_param),
        ("path_param", spec.path_param),
    ):
        if declared is not None and declared not in parameters:
            problems.append(
                f"{artifact_type}: 声明的 {label}={declared!r} 不在 "
                f"{function.__name__} 的真实形参 {list(parameters)} 里"
                "（声明写错 = 静默错：该参数永远不会被注入）"
            )

    # 不猜名字：只看「必填形参是否被供给集覆盖」。
    supplied = set(GENERATOR_SUPPLIED_KEYS) | {spec.content_param}
    if spec.path_param is not None:
        supplied.add(spec.path_param)
    missing = [
        name
        for name, parameter in parameters.items()
        if parameter.default is inspect.Parameter.empty
        and parameter.kind
        in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
        and name not in supplied
    ]
    if missing:
        problems.append(
            f"{artifact_type}: 真实写入器 {function.__name__} 的必填形参 {missing} "
            f"无人供给（声明给的是 content_param={spec.content_param!r}、"
            f"path_param={spec.path_param!r}）→ 真实端到端会以退出码 3 失败"
        )
    return problems


def generator_wiring_problems() -> list[str]:
    """校验每个**已交付**产物的「调用形态声明」与真实签名是否一致。

    ## 判据（不猜名字）
    写入器的每个**必填**形参，必须能被 `GENERATOR_SPECS` 的声明覆盖：
    内容形参由 `content_param` 供给，路径形参由 `path_param` 供给。
    覆盖不了 → 该产物真实端到端必然以退出码 3 失败。

    ## 「模块不存在」被**显式跳过**，不算问题（R-42）
    产物层尚未交付是**合法 defer**（运行时由 `_load_callable` 显式报错）。
    只有「模块存在但接不上」才是缺陷。
    **这正是 R-40 能藏住的原因**：两者原先混在一句话里，
    于是"没有 docx"读起来永远成立，没人去试那条其实已经接得上的链路。

    Returns:
        问题描述列表；空列表 = 全部已交付产物的接线都成立。
    """
    problems: list[str] = []
    for artifact_type, spec in sorted(GENERATOR_SPECS.items()):
        problems.extend(_spec_problems(artifact_type, spec))
    return problems


def get_gate_runner() -> Callable[..., Any]:
    """取得门禁汇总器（延迟导入）。"""
    errors: list[str] = []
    for module_name, attribute in GATE_RUNNER_TABLE:
        try:
            return _load_callable(module_name, attribute)
        except ArtifactEngineUnavailable as error:
            errors.append(str(error))
    raise ArtifactEngineUnavailable(
        "门禁汇总器未就绪：" + "；".join(errors) + "（T044 由其它任务交付）"
    )


def get_content_provider() -> Callable[..., Any]:
    """取得「清单条目 → 产物内容」的提供者（模型层，延迟导入）。

    这是**框架的最后一块拼图**：模型层不该由 dispatch 自己实现 ——
    plan §4 把"内容生成"划给 `model/`。本模块只负责把它的产出交给写入器。
    """
    errors: list[str] = []
    for module_name, attribute in CONTENT_PROVIDER_TABLE:
        try:
            return _load_callable(module_name, attribute)
        except ArtifactEngineUnavailable as error:
            errors.append(str(error))
    raise ArtifactEngineUnavailable(
        "模型层未就绪：找不到「清单条目 → 产物内容」的提供者（"
        + "；".join(errors)
        + "）。按 FR-024 显式报错 —— **不得**跳过内容生成直接产出空壳文件"
        "（那会让门禁对着空内容判 pass，是 fail-open）。"
    )


#: 契约 `Item` → 产物层内容对象的适配器：`artifact_type -> (module, callable)`。
#:
#: ## 为什么这一步必须在这里做（task-16 集成发现的真实约束）
#:
#: 模型层**不可能**合法地返回 `DeckContent`/`DocContent`：
#: `tests/test_model_layer.py::test_model_layer_does_not_import_upper_layers`
#: 在源码层禁止 `model/*.py` 里出现 `bonsai_office.artifacts` 字样。
#: 而 `write_pptx(deck: DeckContent, ...)` 要的正是 `DeckContent`。
#: 于是"契约 JSON → 产物内容对象"这一步**只能**由编排层（本模块，依赖方向
#: 编排 → 产物，合法）完成。模型层返回契约 Mapping，本模块负责适配。
#:
#: 这也纠正了本文件原先的一处**隐含错误假设**：`CONTENT_PROVIDER_TABLE` 的注释
#: 写着"模型层交付后无需改动本文件即自动接上"—— 实际上接不上，
#: 因为两侧的类型契约（Mapping vs DeckContent）不匹配。接线点必须存在，
#: 本表就是它。
CONTENT_ADAPTER_TABLE: dict[str, tuple[str, str]] = {
    "pptx": ("bonsai_office.artifacts.content", "deck_from_item"),
    "docx": ("bonsai_office.artifacts.content", "doc_from_item"),
    # chart（T024 §2）：`chart_from_item` 由产物层于 §1a 交付。
    # ⚠️ 这一格曾经是**空的**，于是"用户要一张柱状图"直接退出码 3（plan.md R-46）。
    # R-50 判据：「有没有登记」不是判据，「**两处登记表是否一致**」才是 ——
    # 当时 `GENERATOR_TABLE` 有 `chart` 而本表没有，单看任何一处都是对的。
    "chart": ("bonsai_office.artifacts.content", "chart_from_item"),
    # xlsx（T053 / task-37）：产物层已于 task-37 交付 `xlsx_from_item`。
    # ⚠️ 上一版这里写着「产物层**没有**对应的 `*_from_item`」并**故意留空** ——
    # 那是**合法 defer**（"写入器未交付"）。task-37 交付后，若继续留空，
    # 这一格就从【第一类】变成【第二类】= **真实缺陷**（R-42 的分界被跨过）。
    # **⇒ 交付写入器的同时必须补上本格**，否则 `unregistered_adapter_types()`
    # 会（正确地）报出"已交付却缺适配器"，且真实请求仍以退出码 3 失败。
    "xlsx": ("bonsai_office.artifacts.content", "xlsx_from_item"),
}


def unregistered_adapter_types() -> list[str]:
    """★R-50 一致性检查：**已交付**生成器但**缺适配器**的产物类型。

    ## 为什么"两处登记表是否一致"才是判据
    plan.md R-50：**单看任何一处登记表都是对的**，只有**对照**才发现少一个。
    实测踩到三次同形缺陷：

    | 表 A | 表 B | 后果 |
    |---|---|---|
    | `GENERATOR_TABLE` 有 `chart` | `CONTENT_ADAPTER_TABLE` **没有** | R-46：用户要柱状图 → 退出码 3 |
    | `KIND_BLOCK_GUIDE` 有 `chart` | `SKELETON_PAYLOADS` **没有** | R-48：模型照抄 docx 形状骨架 |
    | `ALL_CHECK_NAMES` 12 项 | 实际实现 11 项 | R-38：`cross_artifact_consistency` 消失 |

    ## 判据里必须排除"未交付"（R-42）
    生成器的**模块不存在** = 产物层还没交付 = **合法 defer**，此时没有适配器是正常的。
    只有**模块已存在**却缺适配器，才是"登记了但接不上"的真实缺陷。
    二者混同正是 R-40 能藏住的原因。

    Returns:
        缺适配器的产物类型列表；空 = 两处登记表一致。
    """
    problems: list[str] = []
    for artifact_type in sorted(GENERATOR_TABLE):
        if artifact_type in CONTENT_ADAPTER_TABLE:
            continue
        module_name, _attribute = GENERATOR_TABLE[artifact_type]
        try:
            importlib.import_module(module_name)
        except ModuleNotFoundError:
            continue  # 写入器未交付 —— 合法 defer
        problems.append(
            f"{artifact_type}: 生成器模块 {module_name} 已交付，但 "
            f"CONTENT_ADAPTER_TABLE 里没有 {artifact_type} 的条目 → "
            f"模型交回的契约 Item 无法适配成产物内容，真实请求会以退出码 3 失败"
        )
    return problems


def _looks_like_contract_item(content: Any) -> bool:
    """判断内容提供者的产出是不是**契约 `Item` 的 Mapping**。

    判据是同时含 `kind` 与 `blocks` 两个键 —— 这是契约 `Item` 的必备字段。
    不用 `isinstance(..., Item)`：那要求本模块导入模型层（依赖方向错误）。
    测试/自定义提供者传入的任意占位对象（如 `{"stub": True}`）会因此**不受影响**。
    """
    return isinstance(content, Mapping) and "kind" in content and "blocks" in content


def _adapt_content(content: Any, *, artifact_type: str, item_id: str) -> Any:
    """把模型层产出的契约 `Item`（Mapping）适配成产物写入器要的内容对象。

    非契约形态**原样返回**（自定义提供者/测试替身不应被本函数干预）。
    契约形态但无适配器时**显式报错**，不把 Mapping 硬塞给写入器 ——
    那会变成一句难懂的 `AttributeError`，掩盖"适配器未就绪"这个真实原因。
    """
    if not _looks_like_contract_item(content):
        return content

    entry = CONTENT_ADAPTER_TABLE.get(artifact_type)
    if entry is None:
        # ★仍属**运行级**：`GENERATOR_TABLE` 里有这个产物、适配器表里没有 ——
        # 这是"登记了但接不上"的接线缺口（R-50 判据的正是这一格），
        # 不是"这一条内容不好"。故保留 `ArtifactEngineUnavailable`。
        raise ArtifactEngineUnavailable(
            f"条目 {item_id!r}（{artifact_type}）暂无「契约 Item → 产物内容」的适配器："
            f"`artifacts/content.py` 里没有 {artifact_type} 对应的 `*_from_item()`。"
            "按宪法 6.3 显式报错 —— 不把契约 Mapping 直接交给写入器"
            "（那只会得到一句与真实原因无关的 AttributeError）。"
        )
    module_name, attribute = entry
    adapter = _load_callable(module_name, attribute)
    try:
        return adapter(dict(content))
    except Exception as error:  # noqa: BLE001 —— 适配失败必须显式，不得降级
        # ★条目级（R-92 / C-3.3）：适配器**跑了**、也**正常加载**了，
        # 只是这一条的块与该产物对不上 ⇒ 归条目级拒绝，不中止整轮。
        raise ItemContentRejected(
            f"条目 {item_id!r} 的契约内容无法适配成 {artifact_type} 产物内容："
            f"{type(error).__name__}: {error}。"
            "这通常意味着模型输出的块类型与该产物不匹配（契约允许、产物层拒绝），"
            "已按 FR-024 显式失败而不是产出错误产物。"
        ) from error



def _write_produced(produced: Any, *, artifact_type: str, output_dir: Path, item_id: str) -> Path:
    """把生成器的返回值变成磁盘上的文件路径。

    两种合法的返回形态：
      * `Path`/`str` —— 写入器已经落盘（pptx 就是这样）；
      * `str` 且像是 **SVG/XML 文本** —— 由本模块落盘（`chart.render_svg` 如此）。
    """
    if isinstance(produced, Path):
        return produced

    if isinstance(produced, str):
        candidate = Path(produced)
        looks_like_path = candidate.suffix.lower() in (".pptx", ".docx", ".xlsx", ".svg")
        if looks_like_path and candidate.exists():
            return candidate
        if not looks_like_path and produced.lstrip().startswith("<"):
            output_dir.mkdir(parents=True, exist_ok=True)
            path = output_dir / f"{item_id}{DEFAULT_SUFFIX.get(artifact_type, '.txt')}"
            path.write_text(produced, encoding="utf-8")
            return path
        return candidate

    if isinstance(produced, (bytes, bytearray)):
        output_dir.mkdir(parents=True, exist_ok=True)
        path = output_dir / f"{item_id}{DEFAULT_SUFFIX.get(artifact_type, '.bin')}"
        path.write_bytes(bytes(produced))
        return path

    raise ArtifactEngineUnavailable(
        f"生成器返回了无法落盘的类型 {type(produced).__name__}（条目 {item_id!r}）"
    )


def _normalize_checks(checks: Any, item_id: str) -> list[dict[str, Any]]:
    """校验门禁返回值是否符合契约 `CheckResult`。

    不符契约的返回值**必须显式报错**，不得"尽力解析"：报告是要给人看的交付物，
    写入一份不合契约的报告等于制造假证据（宪法 6.3）。
    """
    if checks is None:
        raise ArtifactEngineUnavailable(
            f"条目 {item_id!r} 的门禁返回 None —— 无法判定，按 fail-closed 显式报错"
        )
    if not isinstance(checks, Sequence) or isinstance(checks, (str, bytes)):
        raise ValueError(f"门禁返回值必须是 CheckResult 序列，收到 {type(checks).__name__}")

    normalized: list[dict[str, Any]] = []
    for raw in checks:
        if not isinstance(raw, Mapping):
            raise ValueError(f"CheckResult 必须是对象，收到 {type(raw).__name__}")
        name = raw.get("name")
        status = raw.get("status")
        if name not in VALID_CHECK_NAMES:
            raise ValueError(
                f"检查项名 {name!r} 不在契约枚举内（合法值 {sorted(VALID_CHECK_NAMES)}）"
            )
        if status not in VALID_CHECK_STATUSES:
            raise ValueError(
                f"检查项 {name!r} 的状态 {status!r} 非法（合法值 {sorted(VALID_CHECK_STATUSES)}）"
            )
        detail = raw.get("detail")
        if status in ("fail", "not_checked") and not (isinstance(detail, str) and detail.strip()):
            raise ValueError(f"检查项 {name!r} 状态为 {status!r} 时必须给出 detail 说明")
        entry: dict[str, Any] = {
            "name": name,
            "status": status,
            "detail": detail if isinstance(detail, str) else "",
        }
        hits = raw.get("hits")
        if hits:
            entry["hits"] = [str(hit) for hit in hits]
        normalized.append(entry)
    return normalized


def _report_module() -> Any:
    """延迟导入门禁汇总器（`gates/report.py`）。

    ⚠️ 延迟而非顶部导入：依赖方向是 `orchestration → gates`，
    与 `GATE_RUNNER_TABLE` 用**模块名+函数名**登记是同一个理由
    （产物层/门禁层未交付时，本模块仍应能导入并给出明确报错）。
    """
    return importlib.import_module("bonsai_office.gates.report")


def report_level_check_names() -> frozenset[str]:
    """**报告层**检查项的名字（如 `cross_artifact_consistency` / FR-021）。

    它们的判定对象是「多份产物之间」，**在单产物入口上结构性无法判定**。
    裁定 C-3.1：这类项**不参与单产物入口的合取式**（但仍必须出现在报告里）。
    """
    return frozenset(_report_module().REPORT_LEVEL_CHECK_NAMES)


def failing_checks(
    checks: Sequence[Mapping[str, Any]],
    *,
    kind: str | None = None,
    include_report_level: bool = False,
) -> list[Mapping[str, Any]]:
    """**本次入口下**真正导致不可交付的检查项（判定的单一真相源）。

    ## 为什么需要这个函数（R-99：共有几处判定点？）
    「哪些检查项算失败」此前在**两处**各写了一遍，且都是 `status != "pass"`：
    ```
    dispatch.py  failed = [c for c in checks if c["status"] != "pass"]   ← 绑定产物
    cli.py       for check in ...: if check["status"] != "pass"          ← 汇总报告
    ```
    两处**都**把报告层项算作失败 ⇒ 开发者裁定的 C-3.1（按入口区分判定范围）
    **对生产结论零影响** —— `is_deliverable()` 实现了分层，却**零个生产调用者**。

    ## ★★本函数【不自己实现】排除规则（2026-10-13 二次修复）

    本函数此前自己写了一遍"报告层项排除"，于是当「概念不适用」豁免
    被加进 `report.is_deliverable()` 时，**本函数不知道它** ——
    会把已排除的项**重新算成失败**，在 `cli.make_quality_report()` 的
    第二道复核里**把裁定推翻**。实测：`.svg` 的逐产物 `deliverable` 已是 `True`，
    而整轮 `deliverable` 仍是 `False`。
    **⇒ 这正是 R-52 的复发形态：规则实现了，但**生产路径上有第二处实现**。**
    **⇒ 现在委托给 `report.is_excluded_from_conjunction()`（规则的唯一实现）。**

    ## 判据
    * `include_report_level=False`（**单产物入口**，默认）：
      报告层项**不计入** —— 它们在单产物入口上恒为 `not_checked`，
      而「恒为某值的项 = 恒不满足的合取项」（R-87）会让整个合取式永远为 `false`。
    * `include_report_level=True`（**多产物/报告入口**）：
      报告层项**计入** —— 否则就是真的放宽标准（C-3.1 边界 2）。
    * **「概念不适用」项一律不计入**（两种入口都是）—— 须传 `kind`。

    ⚠️ 名字**未知**的检查项一律**计入**（保守方向：宁可拦住，不可放过）。
    与 `gates.report.is_deliverable()` 的第三条边界一致。
    """
    is_excluded = _report_module().is_excluded_from_conjunction
    return [
        check
        for check in checks
        if check.get("status") != "pass"
        and not is_excluded(
            check, kind=kind, include_report_level=include_report_level
        )
    ]


def checks_deliverable(
    checks: Sequence[Mapping[str, Any]],
    *,
    kind: str | None = None,
) -> bool:
    """该产物自身是否可交付 —— **委托给门禁汇总器的产物层判据**。

    ## 为什么改成委托（而不是自己再算一遍）
    这里原本是 `all(status == "pass")`，与 `gates.report.is_deliverable()` **各写一遍**。
    后果：`is_deliverable()` 实现了 C-3.1 的分层，**却零个生产调用者**
    （gate-smith 查出），生产路径仍用旧判据 ⇒ 裁定落不了地。

    **⇒ 判据只能有【一处】实现。** 本函数现在是它的**生产调用者**，
    不再复制规则（旧项目的教训："同一条规则三份复制且已漂移"）。

    - 空检查列表 → `False`（没有证据 ≠ 通过）
    - 逐产物项存在 `fail` / `not_checked` → `False`（宪法 6.5）
    - **报告层项不计入**（C-3.1：单产物入口上它们结构性恒为 `not_checked`）
    - **「概念不适用」项不计入**（2026-10-13 裁定；须传 `kind` 且被矩阵声明）

    ⚠️ **`kind` 必须由调用方传入**：`make_artifact_report()` 有 `kind` 形参，
    它已经传了。**不传 ⇒ 「概念不适用」豁免失效** —— 那正是 R-52
    （"实现了却零个生产调用者"）的复发形态，由
    `test_chart_is_deliverable_through_the_production_path` 锁死。
    """
    return bool(_report_module().is_deliverable(checks, kind=kind))


def make_artifact_report(
    *,
    checklist_item_id: str,
    kind: str,
    path: str,
    checks: Sequence[Mapping[str, Any]],
    sha256: str | None = None,
    absolute_path: str | Path | None = None,
) -> dict[str, Any]:
    """构造契约 `ArtifactReport`（`additionalProperties: false`）。"""
    digest = sha256
    if digest is None:
        if absolute_path is None:
            raise ValueError("必须给出 sha256 或 absolute_path 之一")
        digest = file_sha256(absolute_path)
    return {
        "checklist_item_id": checklist_item_id,
        "kind": kind,
        "path": path,
        "sha256": digest,
        "checks": [dict(check) for check in checks],
        "deliverable": checks_deliverable(checks, kind=kind),
    }


def _report_path(artifact_path: str | Path, workdir: str | Path | None) -> str:
    """报告里写的产物路径：相对 workdir 的 POSIX 路径（便于人工按图索骥）。"""
    resolved = Path(artifact_path)
    if workdir is None:
        return resolved.as_posix()
    try:
        return resolved.resolve().relative_to(Path(workdir).resolve()).as_posix()
    except ValueError:
        return resolved.as_posix()


#: 门禁状态的可比序（用于判断「补写是否让结论变差」）。
_CHECK_STATUS_RANK = {"fail": 0, "not_checked": 1, "pass": 2}


def _checks_by_name(checks: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    return {str(check.get("name")): check for check in checks}


def _status_of(checks: Sequence[Mapping[str, Any]], name: str) -> str | None:
    check = _checks_by_name(checks).get(name)
    return str(check.get("status")) if check is not None else None


def _status_regressed(
    before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]]
) -> bool:
    """`after` 是否在**任意**检查项上比 `before` 差（pass > not_checked > fail）。

    补写只允许「持平或变好」：一旦把原本 pass 的检查改成 not_checked/fail，
    这份补写就不可接受 —— 用新 fail 换旧 fail 的净收益为零（R-404 的教训）。
    """
    after_map = _checks_by_name(after)
    for name, old in _checks_by_name(before).items():
        new = after_map.get(name)
        if new is None:
            return True
        old_rank = _CHECK_STATUS_RANK.get(str(old.get("status")), 1)
        new_rank = _CHECK_STATUS_RANK.get(str(new.get("status")), 1)
        if new_rank < old_rank:
            return True
    return False


def _maybe_dump_candidate(item: Any, artifact_path: Path) -> None:
    """`BONSAI_DUMP_CAND=<dir>` 时把**回滚之前**的候选产物留一份。

    ★为什么需要（2026-11-04）：退化回滚只留下"哪一项退化"，而"退化长什么样"
    （重复的是哪两段、哪个单元格相同）在字节被覆盖后就丢了，只能读代码猜。
    留一份副本把定位从"猜"变成"看"。默认关闭，不影响任何判定。
    """
    target = os.environ.get("BONSAI_DUMP_CAND")
    if not target:
        return
    try:
        dump_dir = Path(target)
        dump_dir.mkdir(parents=True, exist_ok=True)
        (dump_dir / f"{item.id}.{artifact_path.name}").write_bytes(artifact_path.read_bytes())
    except OSError:
        pass


def _regressed_checks(
    before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]]
) -> list[dict[str, str]]:
    """列出 `after` 里比 `before` 变差的检查项（名字 + 前后状态）。

    与 `_status_regressed()` 同判据，但**返回明细**：补写被回滚时必须能在
    run.log 里读出是哪一项退化，否则「补够了却回滚」永远无法定位。
    """
    after_map = _checks_by_name(after)
    out: list[dict[str, str]] = []
    for name, old in _checks_by_name(before).items():
        new = after_map.get(name)
        if new is None:
            out.append({"name": name, "before": str(old.get("status")), "after": "missing"})
            continue
        old_rank = _CHECK_STATUS_RANK.get(str(old.get("status")), 1)
        new_rank = _CHECK_STATUS_RANK.get(str(new.get("status")), 1)
        if new_rank < old_rank:
            out.append(
                {
                    "name": name,
                    "before": str(old.get("status")),
                    "after": str(new.get("status")),
                }
            )
    return out


def _topup_identity(
    *,
    unit: str,
    short1: Sequence[int],
    records: Sequence[Mapping[str, Any]],
    final_short: Sequence[int],
    key: str,
    reverted: bool,
) -> dict[str, Any]:
    """把补写计数从「按轮累加次数」改成「按节的最终状态对账」。

    ## 为什么必须改（KI-4，2026-10-31，三臂 135 行实测）
    `fixed` / `still_short` 原来是**按轮累加**的计数器：一节第 1 轮修好、第 2 轮又短回去，
    它已经被记进 `fixed` 且不回改；两遍诊断（pass1 / pass2）也会把同一节数两次。
    结果 `短节 N` 与 `fixed F + still_short S` 在 **31/135 行**上对不上（N ≠ F+S），
    日志算术本身不自洽 —— 这正是「计数与门禁不同源」的直接后果。

    ## 现在每一列各有**独立来源**（不是同一个数的三种写法）
    · `short`：门禁回读视图在第 1 遍看到的短节数；
    · `fixed` / `still_short`：补写记录里每节的声明（`ok=True/False`，按节去重，
      任一轮修好过就算修好过）；
    · 交叉验证：声明 `ok` 的节必须在**最终产物回读**里不再短，否则计入 `reverted`
      （补出来又丢了）；声明 `still_short` 的节必须在最终回读里仍然短，否则计入 `residual`。
    · `residual`（余量）**必须为 0**；非 0 就是「日志说的」和「门禁看到的」不是一回事。
    """
    claims: dict[int, bool] = {}
    for rec in records or []:
        idx = rec.get(key)
        if idx is None:
            continue
        claims[int(idx)] = claims.get(int(idx), False) or bool(rec.get("ok"))
    s1 = list(dict.fromkeys(int(i) for i in (short1 or [])))
    fin = {int(i) for i in (final_short or [])}
    fixed = reverted_n = still = 0
    residual: list[dict[str, Any]] = []
    for i in s1:
        if i not in claims:
            # 没尝试过：被上限截断（max_sections / max_pages）或提前 break
            if i in fin:
                still += 1
            else:
                residual.append({"index": i, "why": "未尝试但最终已不短"})
            continue
        if claims[i]:
            if reverted or i in fin:
                reverted_n += 1
            else:
                fixed += 1
        elif i in fin:
            still += 1
        else:
            residual.append({"index": i, "why": "日志记 still_short 但最终回读不短"})
    return {
        "unit": unit,
        "short": len(s1),
        "fixed": fixed,
        "reverted": reverted_n,
        "still_short": still,
        "residual": len(residual),
        "identity_ok": not residual,
        "residual_detail": residual[:8],
    }


def _merge_topup_stats(target: dict[str, Any], stats: Mapping[str, Any]) -> None:
    """把一轮补写的计数累加进 `target`（节级明细另存 `sections`）。"""
    for key in (
        "attempted", "fixed", "still_short", "rejected_duplicate", "rejected_no_gain",
        "rejected_overflow", "rejected_new_number", "rejected_cross_page",
        "rejected_prompt_echo", "rejected_redundant_line", "rejected_ungrounded",
    ):
        target[key] = int(target.get(key, 0)) + int(stats.get(key, 0) or 0)
    target["sections"] = list(target.get("sections", [])) + list(stats.get("pages") or [])
    dropped = list(stats.get("dropped_lines") or [])
    if dropped:
        target["dropped_lines"] = list(target.get("dropped_lines") or []) + dropped


#: 交付前检查的**重试开关**（默认关 = 只做探针）。
#:
#: ★KI-4 修复（2026-10-31）实测依据：8dd6df2 的 after 臂里，13 条 1 页 deck 中有
#: 11 条在「换提示词重试」后返回 `{"items": []}` ⇒ 产物被丢弃、退出码 3。
#: 「可构建但内容不足」换成「不可构建」是负收益（与 D1 的 8 条 A/B 同一教训）。
#: 故本轮把它降为**探针**：照常判定、照常留痕，但**不**驱动重试、**不**改终态。
#: 将来提示词层能稳定产出多页后，置 `BONSAI_DELIVERY_RETRY=1` 即可恢复；
#: 恢复后第 2 轮仍不可用时的回退安全网在 `runtime.generate_model_output` 里。
DELIVERY_RETRY_ENV = "BONSAI_DELIVERY_RETRY"


def _delivery_retry_enabled() -> bool:
    """重试模式开关（默认关闭）。只认显式真值，其余一律按探针处理。"""
    import os

    return str(os.environ.get(DELIVERY_RETRY_ENV, "")).strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _delivery_validator_for(kind: str) -> Callable[[Any], str | None] | None:
    """为**交付前结构检查**造一个「探针（默认）或重试一次（开关打开）」的校验器。

    ## 两种模式

    * **probe（默认）**：判定照做、问题逐条写进 `probe["problems"]`，但**恒返回
      `None`** —— 不触发重试、不影响终态。run.log 能看到「不合格 N 项」，
      门禁照旧裁决。这是本轮（KI-4 修复）的默认行为。
    * **retry（`BONSAI_DELIVERY_RETRY=1`）**：第 1 次返回问题 ⇒ 触发一次
      「换提示词重试」；第 2 次无论结果都放行（交门禁裁决，不制造 exit 3）。
      第 2 轮若拿不出可用产出，由 `runtime.generate_model_output` 回退到第 1 轮。

    ## 为什么默认不再是「重试」

    D1 的 8 条 A/B（`acceptance-20261027-2055/D1-RESULTS-REPORT.md`）证明严格拒绝
    会把非交付变成不可构建；8dd6df2 的 after 臂进一步证明**连重试都会**：1 页 deck
    触发重试后模型 11/13 次返回空 items ⇒ 11 条 exit 3。质量判据在门禁，
    这里只许留痕，不许改终态。

    ## 覆盖范围（有意收窄）

    只有 pptx 有明确结构下限（≥2 页且至少 1 页正文页）。docx/xlsx/chart 的
    「够不够」是质量判据，属于门禁，不在这里抢答。
    """
    if kind != "pptx":
        return None

    from bonsai_office.model.delivery import delivery_contract_problem

    retry_mode = _delivery_retry_enabled()
    probe: dict[str, Any] = {
        "enabled": True,
        "kind": kind,
        #: `probe` = 只留痕；`retry` = 允许触发一次重试（默认 probe）。
        "mode": "retry" if retry_mode else "probe",
        #: 真正**触发重试**的次数（probe 模式恒 0）。
        "attempts": 0,
        #: 校验器被调用次数（retry 模式下 = 实际尝试次数）。
        "calls": 0,
        #: 判定"不合格"的次数（含最终放行前那次）。
        "calls_with_problem": 0,
        "problems": [],
    }

    def validate(output: Any) -> str | None:
        probe["calls"] = int(probe["calls"]) + 1
        problem = delivery_contract_problem(output, kind=kind)
        if problem is None:
            if probe["calls_with_problem"] and retry_mode:
                probe["passed_on_retry"] = True
            return None
        probe["calls_with_problem"] = int(probe["calls_with_problem"]) + 1
        probe["problems"].append(str(problem)[:240])
        if not retry_mode:
            return None             # 探针：只留痕，不触发重试、不改终态
        if probe["calls_with_problem"] == 1:
            probe["attempts"] = 1
            return problem          # 触发一次「换提示词重试」
        probe["accepted_after_retry"] = str(problem)[:240]
        return None                 # 仍不合格也放行：交门禁裁决，不制造 exit 3

    validate.probe = probe          # type: ignore[attr-defined]  —— run.log 读它
    return validate


def _docx_topup_after_gate(
    *,
    item: ChecklistItem,
    model_output: Any,
    content: Any,
    checks: list[dict[str, Any]],
    artifact_path: Path,
    output_dir: Path,
    generator_fn: Callable[..., Any],
    generator_kwargs: dict[str, Any],
    spec: "GeneratorSpec | None",
    run_gate: Callable[[Path, Any], list[dict[str, Any]]],
    materials_dir: str | Path,
    topup_generate: Callable[[str, int], str] | None,
    request_text: str = "",
) -> tuple[Any, Any, Path, list[dict[str, Any]], dict[str, Any]]:
    """docx 内容不足时的**生成侧定向补写**（KI-1 / KI-7）。

    只做一件事：把「正文不够的节」按材料补足，再重跑门禁。三条纪律：

      1. **门禁判据不动** —— 补写后仍由门禁裁决（这里不判质量，只补内容）；
      2. **补写不得新增数字** —— 由 `topup.apply_docx_topup` 逐字比对（R-402）；
      3. **只允许持平或变好** —— 若补写让任何检查项变差，恢复补写前的字节，
         结论仍用补写前那一份（R-404：用新 fail 换旧 fail 的净收益为零）。
    """
    from bonsai_office import topup as topup_module
    from bonsai_office import topup_expand as topup_expand_module
    from bonsai_office import topup_selfref as topup_selfref_module
    from bonsai_office.artifacts.docx_writer import read_doc_views
    from bonsai_office.model import runtime as runtime_module

    info: dict[str, Any] = {"enabled": True}
    # ★W1：补页层（prompt + 「不得新增数字」取舍基线）只看清洗后的材料视图；
    #   门禁仍读 raw —— 见 `materials_clean` 的注入面表。
    from bonsai_office.materials_clean import strip_for_prompt

    material = "\n\n".join(
        strip_for_prompt(text)
        for text in runtime_module.read_material_texts(materials_dir).values()
    )
    if not material.strip():
        info["error"] = "materials/ 无可用文本，跳过补写"
        return model_output, content, artifact_path, checks, info

    # ⚠️ `topup` 层按 `generate_fn(prompt, max_tokens)` **位置**传参；这里包一层
    # 把 token 预算统一转成 int，注入的桩函数不必自己处理类型。
    # （实测教训：`runtime.generate_text` 的 `max_tokens` 一度是 keyword-only，
    #  每一轮都抛 TypeError，被补写层记成「补写返回空」而**静默失效** ——
    #  run.log 仍写着「定向补写 短节 2 → fixed 0」，看不出是调用协议错了。
    #  故 `tests/test_docx_gate_topup_ki1.py` 直接钉住这个签名。）
    # ★D-10（P2 真实接线缺陷，2026-10-30 16:00 实跑证据）：
    #   `BONSAI_ENGINE_KEY=minicpm5-2b-q4km-cuda` 时**主生成走 CUDA、补写挂 CPU**。
    #   这里原先直接取 `runtime_module.generate_text`，而它内部 `_resolve_spec(None)`
    #   恒取 `DEFAULT_ENGINE_KEY`（CPU）⇒ 每个 docx 条目都在一条
    #   `build-cpu/bin/llama-cli … -ngl 0` 上多挂 3–9 分钟（199 条评测实测）。
    #   ⇒ 补写必须与主生成**同后端**：用 `default_engine_key_for(...)`（函数，
    #   不写死常量）注入 `spec=`。补写是 docx-only（调用点已按
    #   `item.artifact_type == "docx"` 守卫），故取到的就是基础键；
    #   显式传入 `topup_generate` 的调用方（测试/扩展）**不注入**，原样使用。
    if topup_generate is not None:
        raw_generate = topup_generate
    else:
        _topup_engine_key = runtime_module.default_engine_key_for(item.artifact_type)

        def raw_generate(prompt: str, max_tokens: int) -> str:
            return runtime_module.generate_text(
                prompt, int(max_tokens), spec=_topup_engine_key
            )

    def gen_fn(prompt: str, max_tokens: int = 0) -> str:
        return raw_generate(prompt, int(max_tokens))

    original_bytes = artifact_path.read_bytes()
    candidate_item = model_output
    candidate_content = content
    changed = False
    try:
        # ---- ⓪ 请求要表格、产物却没有 table 块（KI-7）-----------------------
        # 实测（/data/ki7c-full199，HEAD f7cf9f4）：「该有的表格要有」这一类
        # docx 请求 21 条里 17 条在 `real_table` 上 fail，产物 `<w:tbl>` = 0
        # —— 模型的结构化输出里**根本没有 table 块**（提示词骨架里本来就有
        # 一个 table 示例，模型不抄）。提示词侧已实测修不动（`model/prompt.py`
        # 的 R-6/R-20：写成硬性要求会让模型整块丢掉表格），故与 pptx 的
        # `expand_deck(want_table=True)` 同路：**生成侧补一节真表格**。
        # 门禁判据一字不改；补出来的表仍由 `real_table` 自己裁决。
        from bonsai_office.gates import real_table as real_table_module

        wants_table = (
            real_table_module._request_table_intent(
                request_text, dict(item.constraints) if item.constraints else None
            )
            == "wants"
        )
        if wants_table:
            # `_facts_in` 是门禁 `content_amount` 的**同一份**判据，它吃**未清洗**原文；
            # 这里补写用的 `material` 是 `strip_for_prompt` 之后的视图（W1 注入面），
            # 两者不能混用 —— 否则"补出来的表能不能溯源"与门禁会各判各的。
            raw_material = "\n\n".join(
                runtime_module.read_material_texts(materials_dir).values()
            )
            repaired, table_stats = topup_expand_module.add_docx_table_section(
                candidate_item,
                generate_fn=gen_fn,
                material=material,
                fact_material=raw_material or material,
            )
            info["table_repair"] = table_stats
            if repaired != candidate_item:
                repaired = topup_module.sanitize_reader_terms(repaired)
                repaired, _stripped_table = topup_selfref_module.strip_self_reference(repaired)
                # SPEC 009 §5.3②：补表产出的文本同样要先规范化（只删标记 token）。
                from bonsai_office.textquality.scaffold import (
                    normalize_item_text as _normalize_outline,
                )

                repaired, _outline_table = _normalize_outline(
                    repaired, materials_text=raw_material or material
                )
                if _outline_table:
                    info["outline_markers_removed_in_table"] = _outline_table
                if _stripped_table:
                    info["self_reference_stripped_in_table"] = _stripped_table
                table_content = _adapt_content(
                    repaired, artifact_type=item.artifact_type, item_id=item.id
                )
                table_kwargs = dict(generator_kwargs)
                if spec is not None and spec.content_param is not None:
                    table_kwargs[spec.content_param] = table_content
                table_produced = _call_supported(generator_fn, **table_kwargs)
                artifact_path = _write_produced(
                    table_produced,
                    artifact_type=item.artifact_type,
                    output_dir=output_dir,
                    item_id=item.id,
                )
                candidate_item, candidate_content = repaired, table_content
                changed = True

        # 两遍：第一遍用 item 口径补；第二遍用**门禁回读视图**复核后补最后一格
        # （R-407：写入器会把 block 合并/改写，item 口径与门禁口径可能差几个字）。
        for attempt in range(2):
            views = read_doc_views(artifact_path)
            short = topup_module.docx_shortfall_sections(candidate_item, views=views)
            info[f"short_sections_pass{attempt + 1}"] = len(short)
            if attempt == 0:
                # 只收**结构化**短节（单测会用字符串桩，不能让对账代码抛异常）
                info["short1_indexes"] = [
                    sec["heading_index"] for sec in short
                    if isinstance(sec, Mapping) and "heading_index" in sec
                ]
            if not short:
                break
            fixed, stats = topup_module.apply_docx_topup(
                candidate_item,
                generate_fn=gen_fn,
                material=material,
                views=views,
                max_rounds=2 if attempt == 0 else 1,
            )
            _merge_topup_stats(info, stats)
            if fixed == candidate_item:
                break
            fixed = topup_module.sanitize_reader_terms(fixed)
            # ★补写**也要**清洗自指元话语：补写是模型临时生成的正文，
            #   它同样可能写出「本报告的数据取自材料文件m.txt」。
            #   `topup._drop_redundant_lines` 只在**整行**命中可删集时才丢，
            #   ⑤「报告自指」整行不丢（只摘主语）⇒ 必须在这一层再走一次。
            fixed, _stripped_here = topup_selfref_module.strip_self_reference(fixed)
            # SPEC 009 §5.3③：补写产出先规范化，再测量/记 fixed（§5.5 不许倒序）。
            from bonsai_office.textquality.scaffold import (
                normalize_item_text as _normalize_outline,
            )

            fixed, _outline_fixed = _normalize_outline(
                fixed, materials_text=material
            )
            if _stripped_here:
                info["self_reference_stripped_after_topup"] = (
                    info.get("self_reference_stripped_after_topup", 0) + _stripped_here
                )
            new_content = _adapt_content(
                fixed, artifact_type=item.artifact_type, item_id=item.id
            )
            kwargs = dict(generator_kwargs)
            if spec is not None and spec.content_param is not None:
                kwargs[spec.content_param] = new_content
            produced = _call_supported(generator_fn, **kwargs)
            artifact_path = _write_produced(
                produced,
                artifact_type=item.artifact_type,
                output_dir=output_dir,
                item_id=item.id,
            )
            candidate_item, candidate_content = fixed, new_content
            changed = True
    except Exception as error:  # noqa: BLE001 —— 补写是增强，失败必须如实记录
        try:
            artifact_path.write_bytes(original_bytes)
        except OSError:
            pass
        info["error"] = f"{type(error).__name__}: {error}"[:200]
        return model_output, content, artifact_path, checks, info

    if not changed:
        info["counts"] = _topup_identity(
            unit="节",
            short1=info.get("short1_indexes") or [],
            records=info.get("sections") or [],
            final_short=info.get("short1_indexes") or [],
            key="heading_index",
            reverted=False,
        )
        return model_output, content, artifact_path, checks, info

    _maybe_dump_candidate(item, artifact_path)
    new_checks = run_gate(artifact_path, candidate_content)
    if _status_regressed(checks, new_checks):
        artifact_path.write_bytes(original_bytes)
        info["reverted"] = "补写引入新的门禁退化，已恢复补写前产物"
        info["regressed"] = _regressed_checks(checks, new_checks)
        _final_views = read_doc_views(artifact_path)
        info["counts"] = _topup_identity(
            unit="节",
            short1=info.get("short1_indexes") or [],
            records=info.get("sections") or [],
            final_short=[sec["heading_index"]
                         for sec in topup_module.docx_shortfall_sections(model_output,
                                                                        views=_final_views)],
            key="heading_index",
            reverted=True,
        )
        return model_output, content, artifact_path, checks, info
    _final_views = read_doc_views(artifact_path)
    info["counts"] = _topup_identity(
        unit="节",
        short1=info.get("short1_indexes") or [],
        records=info.get("sections") or [],
        final_short=[sec["heading_index"]
                     for sec in topup_module.docx_shortfall_sections(model_output,
                                                                    views=_final_views)],
        key="heading_index",
        reverted=False,
    )
    return candidate_item, candidate_content, artifact_path, new_checks, info


def _deck_shortfall_diagnostics(
    item: Any, minimum: int, topup_module: Any
) -> dict[str, Any]:
    """deck 补写的**覆盖面诊断**：总页数 / 各页 kind / cover-closing 跳过数 / 待补页数。

    存在的理由：KI-3 的 `4881f3a` 臂 16/16 与 cuda3 逐例相同（零改善），
    真因是 `shortfall_pages` 把 cover/closing 排除后**待补集合为空**。
    当时 run.log 里只有「短页 0」，读不出是"没有短页"还是"有页但被跳过"。
    本函数就是补这一格可观测性 —— 不改任何补写逻辑，只报数。
    """
    blocks = [b for b in (item.get("blocks") or []) if isinstance(b, Mapping)]
    slides = [b for b in blocks if b.get("type") == "slide"]
    kinds = [str(b.get("slide_kind") or "content") for b in slides]
    short = topup_module.shortfall_pages(item, minimum=minimum)
    skipped = [k for k in kinds if k in ("cover", "closing")]
    return {
        "slides": len(slides),
        "kinds": kinds[:12],
        "skipped_cover_closing": len(skipped),
        "content_pages": len([k for k in kinds if k not in ("cover", "closing")]),
        "short_pages": len(short),
        "min_chars": minimum,
    }


def _expand_deck_pages(
    *,
    item: ChecklistItem,
    candidate_item: Any,
    material: str,
    generate_fn: Callable[[str, int], str],
    request_text: str = "",
) -> tuple[Any, dict[str, Any]]:
    """按请求的篇幅要求补**缺失的内容页**（只有封面的 deck 走这条）。

    页数上限用**门禁口径**（总页数，含封面/封底），不是提示词里的"内容页"
    口径 —— `count_semantics` 数的是 `len(prs.slides)`，两者混用会让
    「照提示词写满 10 个内容页 + 封面」的产物因 11 页被判 fail（实测 idx 176）。
    """
    from bonsai_office import topup_expand

    constraints = dict(getattr(item, "constraints", {}) or {})
    page_count = constraints.get("page_count")
    if not isinstance(page_count, Mapping):
        # ★「只有封面」是**结构性不可交付**（读者拿到的是一张标题页），
        #   与「短了几页」不同：后者交给门禁判，前者必须在生成侧救。
        #   请求没写页数 ⇒ 用默认下限补内容页；请求写了上限而超了，仍按原逻辑。
        blocks0 = [b for b in (candidate_item.get("blocks") or []) if isinstance(b, Mapping)]
        body = [
            b for b in blocks0
            if str(b.get("slide_kind") or "content") not in ("cover", "closing")
        ]
        if body:
            return candidate_item, {"enabled": False, "why": "请求未提出页数约束"}
        from bonsai_office.model import prompt as prompt_module
        from bonsai_office.gates import real_table as real_table_module

        from bonsai_office import topup_expand

        floor = int(getattr(prompt_module, "EXTENT_FLOOR", 3))
        wants_table = (
            real_table_module._request_table_intent(request_text, constraints) == "wants"
        )
        expanded, stats = topup_expand.expand_deck(
            candidate_item,
            generate_fn=generate_fn,
            material=material,
            min_content_pages=floor,
            max_content_pages=None,
            want_table=wants_table,
        )
        stats = dict(stats)
        stats["why"] = (
            "请求未提页数约束，但产物正文页为 0（结构性不可交付）⇒ 按默认下限补内容页"
        )
        stats["content_before"] = stats.get("content_before", 0)
        return expanded, stats

    from bonsai_office.model import prompt as prompt_module

    target = prompt_module._derive_extent_target(page_count)
    if target is None:
        return candidate_item, {"enabled": False, "why": "页数约束不可派生"}

    blocks = [b for b in (candidate_item.get("blocks") or []) if isinstance(b, Mapping)]
    non_content = len([
        b for b in blocks
        if isinstance(b, Mapping)
        and str(b.get("slide_kind") or "content") in ("cover", "closing")
    ])
    total_max = page_count.get("value") if page_count.get("mode") in ("at_most", "exact") else None
    content_max = (int(total_max) - non_content) if isinstance(total_max, int) else None
    lo, _hi = prompt_module.EXTENT_FLOOR, None
    content_min = max(int(target["min"]), lo)
    if content_max is not None:
        content_min = min(content_min, max(content_max, 0))

    # 「请求要表格吗」用门禁**同一份**意图判据（`real_table._request_table_intent`），
    # 不在这里另写一份关键词表 —— 两份判据漂移会让补出来的表格与门禁的判据对不上。
    from bonsai_office.gates import real_table as real_table_module

    wants_table = (
        real_table_module._request_table_intent(request_text, constraints) == "wants"
    )

    return topup_expand.expand_deck(
        candidate_item,
        generate_fn=generate_fn,
        material=material,
        min_content_pages=content_min,
        max_content_pages=content_max,
        want_table=wants_table,
    )


def _deck_topup_after_gate(
    *,
    item: ChecklistItem,
    request_text: str = "",
    model_output: Any,
    content: Any,
    checks: list[dict[str, Any]],
    artifact_path: Path,
    output_dir: Path,
    generator_fn: Callable[..., Any],
    generator_kwargs: dict[str, Any],
    spec: "GeneratorSpec | None",
    run_gate: Callable[[Path, Any], list[dict[str, Any]]],
    materials_dir: str | Path,
    topup_generate: Callable[[str, int], str] | None,
) -> tuple[Any, Any, Path, list[dict[str, Any]], dict[str, Any]]:
    """pptx 内容不足时的**生成侧定向补写**（KI-3）。

    与 `_docx_topup_after_gate` 同一套纪律，区别只有"单位"：

      · docx 按**节**（`apply_docx_topup`），pptx 按**页**（`apply_topup`）；
      · **门禁判据一字不改** —— 补写后重跑同一套门禁，由门禁裁决；
      · 补写不得新增数字（`topup` 层逐字比对，R-402）；
      · **只允许持平或变好**：任一项退化就恢复补写前字节（R-404），
        并把退化项写进 `info["regressed"]`（cli 落到 run.log）。

    为什么必须接线：`apply_topup` 与 `shortfall_pages` 早已交付并有 19 条单测，
    但生产链路 **0 调用点** —— 补写守卫只按 `artifact_type == "docx"` 放行，
    于是 pptx 的 19/31 `content_amount` fail 一次都没被补过（/data/eval199-cuda3）。
    """
    from bonsai_office import topup as topup_module
    from bonsai_office.model import runtime as runtime_module

    info: dict[str, Any] = {"enabled": True}
    # ★W1：补页层（prompt + 「不得新增数字」取舍基线）只看清洗后的材料视图；
    #   门禁仍读 raw —— 见 `materials_clean` 的注入面表。
    from bonsai_office.materials_clean import strip_for_prompt

    material = "\n\n".join(
        strip_for_prompt(text)
        for text in runtime_module.read_material_texts(materials_dir).values()
    )
    if not material.strip():
        info["error"] = "materials/ 无可用文本，跳过补写"
        return model_output, content, artifact_path, checks, info

    # 与主生成**同后端**（D-10）：不写死常量，按产物类型取当前键。
    # 显式传入 `topup_generate` 的调用方（测试/扩展）不注入，原样使用。
    if topup_generate is not None:
        raw_generate = topup_generate
    else:
        _topup_engine_key = runtime_module.default_engine_key_for(item.artifact_type)

        def raw_generate(prompt: str, max_tokens: int) -> str:
            return runtime_module.generate_text(
                prompt, int(max_tokens), spec=_topup_engine_key
            )

    def gen_fn(prompt: str, max_tokens: int = 0) -> str:
        return raw_generate(prompt, int(max_tokens))

    lo, _hi = topup_module.limits_for(item.artifact_type)
    # ★KI-3 复盘（2026-10-31）：`shortfall_pages` **跳过 cover/closing** ——
    #   1 页空壳 deck 的"待补集合"因此为空，补写被调起也零动作。
    #   这件事**必须能从 run.log 读出来**，不能再靠读代码推断：
    #   下面把「总页数 / 各页 kind / 跳过数 / 待补页数」写进 `info["deck"]`。
    info["deck"] = _deck_shortfall_diagnostics(model_output, lo, topup_module)
    original_path = artifact_path
    original_bytes = artifact_path.read_bytes()
    candidate_item = model_output
    candidate_content = content
    # R-404 rollback checkpoint: artifact bytes, item, and content must describe
    # the same accepted state. This checkpoint advances only after a gate pass
    # completes for the expanded deck.
    rollback_item = model_output
    rollback_content = content
    changed = False
    try:
        # ---- ⓪ 先补**缺失的页**（KI-6）-----------------------------------
        # `apply_topup` 只能补「已存在但太短」的页；只有封面的 deck 待补集合为空
        # （实测 27 份 pptx 里 12 份只有 1 页）。这一步按材料生成新内容页，
        # 插在封底之前；后续 shortfall 补写再处理新页自己的字数。
        expanded_item, expand_stats = _expand_deck_pages(
            item=item,
            candidate_item=candidate_item,
            material=material,
            generate_fn=gen_fn,
            request_text=request_text,
        )
        info["expand"] = expand_stats
        if expand_stats.get("added"):
            candidate_item = expanded_item
            candidate_content = _adapt_content(
                candidate_item, artifact_type=item.artifact_type, item_id=item.id
            )
            kwargs = dict(generator_kwargs)
            if spec is not None and spec.content_param is not None:
                kwargs[spec.content_param] = candidate_content
            produced = _call_supported(generator_fn, **kwargs)
            artifact_path = _write_produced(
                produced,
                artifact_type=item.artifact_type,
                output_dir=output_dir,
                item_id=item.id,
            )
            changed = True
            # ★R-404 的"只允许持平或变好"必须**以补页后的产物为基线**。
            #   否则补写层一旦退化，就会把补页的整份成果一起回滚：
            #   实测 idx 62 补出 7 个内容页后，补写层因 provenance 退化回滚，
            #   `original_bytes` 还是"1 页封面"⇒ 7 页全丢、回到空白 deck。
            #   基线挪到这里，回滚最多撤掉**补写自己**加的东西。
            # Gate the expanded artifact before advancing the rollback checkpoint.
            # If this gate raises, the exception path restores the original artifact.
            expanded_checks = run_gate(artifact_path, candidate_content)
            original_path = artifact_path
            original_bytes = artifact_path.read_bytes()
            checks = expanded_checks
            rollback_item = candidate_item
            rollback_content = candidate_content

        # 两遍：`apply_topup` 每页内部已最多 max_rounds 轮；外层第二遍只处理
        # 「第一遍补完仍有短页」的残余（写入器会按版式重排，字面可能回收几个字）。
        for attempt in range(2):
            short = topup_module.shortfall_pages(candidate_item, minimum=lo)
            info[f"short_pages_pass{attempt + 1}"] = len(short)
            if attempt == 0:
                info["short1_indexes"] = [
                    page["index"] for page in short
                    if isinstance(page, Mapping) and "index" in page
                ]
            if not short:
                break
            fixed, stats = topup_module.apply_topup(
                candidate_item,
                generate_fn=gen_fn,
                material=material,
                kind=item.artifact_type,
                max_rounds=2 if attempt == 0 else 1,
            )
            _merge_topup_stats(info, stats)
            if fixed == candidate_item:
                break
            new_content = _adapt_content(
                fixed, artifact_type=item.artifact_type, item_id=item.id
            )
            kwargs = dict(generator_kwargs)
            if spec is not None and spec.content_param is not None:
                kwargs[spec.content_param] = new_content
            produced = _call_supported(generator_fn, **kwargs)
            artifact_path = _write_produced(
                produced,
                artifact_type=item.artifact_type,
                output_dir=output_dir,
                item_id=item.id,
            )
            candidate_item, candidate_content = fixed, new_content
            changed = True
    except Exception as error:  # noqa: BLE001 —— 补写是增强，失败必须如实记录
        try:
            original_path.write_bytes(original_bytes)
        except OSError:
            pass
        info["error"] = f"{type(error).__name__}: {error}"[:200]
        return rollback_item, rollback_content, original_path, checks, info

    if not changed:
        info["counts"] = _topup_identity(
            unit="页",
            short1=info.get("short1_indexes") or [],
            records=info.get("sections") or [],
            final_short=info.get("short1_indexes") or [],
            key="index",
            reverted=False,
        )
        return model_output, content, artifact_path, checks, info

    _maybe_dump_candidate(item, artifact_path)
    new_checks = run_gate(artifact_path, candidate_content)
    if _status_regressed(checks, new_checks):
        artifact_path.write_bytes(original_bytes)
        info["reverted"] = "补写引入新的门禁退化，已恢复补写前产物"
        info["regressed"] = _regressed_checks(checks, new_checks)
        info["counts"] = _topup_identity(
            unit="页",
            short1=info.get("short1_indexes") or [],
            records=info.get("sections") or [],
            final_short=[page["index"]
                         for page in topup_module.shortfall_pages(model_output, minimum=lo)],
            key="index",
            reverted=True,
        )
        return rollback_item, rollback_content, original_path, checks, info
    # ★P1（验收侧 13:50 反证，2026-10-31）：**成功分支也必须写 counts**。
    #   此前只有「未变更」与「退化回滚」两个分支写 `info["counts"]`，成功分支直接 return，
    #   于是 `cli._log_topup` 落空 → 退回旧两列「短页 N → fixed F / still_short S」，
    #   读不出 `reverted` 与 `residual`。26ee528 全量里恰好只有 176/189 两例走成功分支，
    #   它们因此是全 64 行里唯一的 2 行旧格式（62 行新格式）。
    #   ⚠️ final_short 必须按**补写后的候选产物**（`candidate_item`）算 —— 回滚分支用
    #   `model_output` 是因为那时产物已被回滚成原件，两者不可互换。
    info["counts"] = _topup_identity(
        unit="页",
        short1=info.get("short1_indexes") or [],
        records=info.get("sections") or [],
        final_short=[
            page["index"]
            for page in topup_module.shortfall_pages(candidate_item, minimum=lo)
        ],
        key="index",
        reverted=False,
    )
    return candidate_item, candidate_content, artifact_path, new_checks, info


def dispatch_item(
    item: ChecklistItem,
    *,
    request_text: str,
    workdir: str | Path | None = None,
    output_dir: str | Path | None = None,
    materials_dir: str | Path | None = None,
    router: Router | None = None,
    generator: Callable[..., Any] | None = None,
    gate_runner: Callable[..., Any] | None = None,
    content: Any = None,
    content_provider: Callable[..., Any] | None = None,
    topup_generate: Callable[[str, int], str] | None = None,
) -> DispatchResult:
    """处理**一条**清单条目：路由 → 内容 → 生成 → 过门禁 → 绑定或拒交。

    ## 三种结局（R-42 的分界在本函数里落成两条路径）
    | 结局 | 触发 | 表现 |
    |---|---|---|
    | **成功** | 全部门禁 `pass` | `item.done` + `artifact_report` |
    | **条目级拒绝** | 门禁未通过；**或内容适配不成** | `item.rejected` + `result.rejections`，**返回**（不抛） |
    | **运行级中止** | 生成器/门禁层**未就绪** | **抛** `ArtifactEngineUnavailable` → CLI 退出码 3 |

    ⚠️ 生成器/内容提供者未就绪时抛 `ArtifactEngineUnavailable`（→ CLI 退出码 3），
    **不会**把条目改成 `rejected`：那是"这一整套跑不了"，与"这一条不合格"是两回事，
    混在一起会污染质控报告（宪法 6.3 要求失败显式且分类正确）。

    ★反之，「内容适配不成」（`ItemContentRejected`）是**条目级**的：
    它在这里被转成 `rejected` 并**返回**，让其余条目继续跑（C-3.3）。
    **若让它穿出去，调用方只能中止整轮** —— 而调用方（CLI 循环）并不知道
    "这一条不合格"与"整套不可用"的区别，于是已成功的产物会被连坐丢弃。
    """
    # 产物输出目录：显式给出优先，否则落在 <workdir>/output（契约的唯一可写位置）
    if output_dir is None and workdir is not None:
        output_dir = Path(workdir) / "output"
    output_dir = Path(output_dir) if output_dir is not None else Path(".")

    # ---- 数字表（§14.2 / FR-028 家族）--------------------------------------
    # 宿主从 materials/ 建表，随请求下发给模型层，并落盘供门禁与审计。
    # ⚠️ 建表失败**不得**打断管线：数字表是**增强**，不是前置条件。
    #    空表 ⇒ 退回现状路径（§14.5：无表时行为与现状完全一致）。
    #
    # ★表分两半，**构建时机不同**（Lead 裁定 2026-10-15 第 2 条）：
    #   `slots`（材料值）—— 生成**之前**就要有（模型与写入器都要用它替换）；
    #   `calcs`（派生表达式）—— 只能**生成之后**收集（它来自模型输出）。
    # 故此处只建 `slots`；`calcs` 在内容产出后收集，再一起落盘/传门禁。
    number_table: dict[str, Any] = {}
    # ★R-214：**材料里有数字就建表**，不再看"请求里有没有算术词"。
    #
    #   旧判据（R-187 B2）认为：不需要算术时不建表 ⇒ 提示词不注入槽位规则、
    #   门禁走材料比对，"判据不放松"。**这个假设已被实测推翻**：
    #     * 没有表时模型可以写任意数字，门禁只能**事后**判它不在材料里；
    #     * 造数据侧实测：不建表 ⇒ `provenance` 失败 **223 次**（占全部失败一半），
    #       另有 117 次未替换槽位异常。
    #   数字表的真实作用是**防编造的机械约束**——有表时提示词要求"每个业务数字
    #   必须用槽位引用"，宿主机械替换，数字在结构上就不可能编造。
    #
    #   ⚠️ 截断到 `MAX_SLOTS` 与训练/评测保持一致，否则"提示词给 n1..n60、
    #      替换时用完整表"会静默错位。
    if materials_dir is not None:
        try:
            _raw = numbers_module.build_number_table(
                numbers_module.materials_text_from_dir(materials_dir)
            )
            if _raw:
                from bonsai_office.orchestration.prompt_build import MAX_SLOTS
                number_table = dict(list(_raw.items())[:MAX_SLOTS])
        except Exception:  # noqa: BLE001 —— 建表失败降级为空表，不炸条目
            number_table = {}

    #: 只有 CLI 的真实模型路径才启用「生成侧增强」；测试/自定义提供者的
    #: 内容原样透传，不得被静默拉去调真引擎。
    real_content_path = content is None and content_provider is None

    # 路由器契约：失败必然返回弃权、不抛异常。此处仍防御性兜底 ——
    # 第三方实现若违约抛异常，不得让它打断主流程（plan §13.4 第 1 条）。
    active_router = router if router is not None else get_router()
    try:
        decision = active_router.route(request_text, item)
    except Exception as error:  # noqa: BLE001 —— 有意兜底，理由见上
        decision = RouteDecision(source="none", reasoning=f"路由器异常已兜底：{error!r}")

    if decision.item_id is not None and decision.item_id != item.id:
        # 路由器认领的是别的条目 —— 说明它没听懂这一条，按弃权处理（不误用参数）
        decision = RouteDecision(
            source=decision.source,
            reasoning=f"路由器 item_id={decision.item_id!r} 与本条目 {item.id!r} 不符，弃权",
        )

    skipped_llm = decision.is_trustworthy

    # ---- 内容（模型层）----------------------------------------------------
    #: 交付前检查的探针（真实模型路径 + pptx 才有值）；由 `_delivery_validator_for` 填。
    delivery_probe: dict[str, Any] | None = None
    if content is None:
        provider = content_provider if content_provider is not None else get_content_provider()
        provider_kwargs: dict[str, Any] = {
            "item": item,
            "request": request_text,
            "constraints": dict(item.constraints),
            "kind": item.artifact_type,
            "artifact_type": item.artifact_type,
            "route_decision": decision,
            "arguments": dict(decision.arguments),
            "materials_dir": Path(materials_dir) if materials_dir is not None else None,
        }
        # ★★ 数字表只传给【显式声明】了该形参的提供者 —— 这条守卫是**必需的**，
        #    不是防御性冗余。实测（本机，2026-10-15）：
        #
        #      model.runtime.item_to_content  → 有 **engine_kwargs
        #      model.runtime.generate         → 有 **kwargs
        #      model.runtime.generate_model_output → **没有** **kwargs（签名固定）
        #
        #    而 `_call_supported` 对"有 VAR_KEYWORD 的函数"是**原样全传**。
        #    于是把 `number_table` 塞给 `item_to_content`，它会一路转发到
        #    `generate_model_output` ⇒ `TypeError: unexpected keyword argument`
        #    ⇒ **每一个条目都变成运行时失败（退出码 3）** —— 整条管线全红。
        #
        #    故判据是"提供者**显式**声明了 `number_table`"（而非"有 **kwargs"）：
        #    只有显式声明才证明它**消费**这个参数，而不是把它转发下去。
        #    这是**向前兼容**的：model-smith 在 `item_to_content` 上加上该形参后，
        #    本接线自动生效，无需再改这里（§14.3）。
        if _accepts_explicitly(provider, "number_table"):
            provider_kwargs["number_table"] = number_table
        # ★交付前结构检查（D1 `delivery_contract_problem`）接线。
        #   判据与 `number_table` **同一套**（见上方实测注）：只有提供者**显式声明**
        #   `output_validator` 才传 —— `**kwargs` 只证明"能接住"，接住后转发给
        #   签名固定的 `generate_model_output` 会 TypeError 让整轮全红。
        #   只在真实模型路径生效：自定义 content_provider 不替它重试。
        if real_content_path and _accepts_explicitly(provider, "output_validator"):
            _delivery_validator = _delivery_validator_for(item.artifact_type)
            if _delivery_validator is not None:
                provider_kwargs["output_validator"] = _delivery_validator
                delivery_probe = _delivery_validator.probe  # type: ignore[attr-defined]
        content = _call_supported(provider, **provider_kwargs)
    if content is None:
        raise ArtifactEngineUnavailable(
            f"内容生成对条目 {item.id!r} 返回 None（FR-024：不得静默产出空壳产物）"
        )

    # 模型层交回的是**契约 Item（Mapping）**；写入器要的是产物内容对象。
    # 这一步是 task-16 的接线点，理由见 `CONTENT_ADAPTER_TABLE` 的注释。
    #
    # ★保留适配前的**模型层原始产出**：`calcs` 只能从它里面收集。
    # 适配器（`artifacts/content.py` 的 `*_from_item()`）把它转成写入器的
    # `DeckContent` 等对象，**槽位 JSON 在那一步就没了** ——
    # 若在适配后再收集，`calcs` 恒为空（实测踩到：calcs=0，
    # 而"门禁独立复算派生值"正是 C 桶 150 条 / 82% 的解法 ⇒ 静默失效）。
    model_output = content
    # ---- 生成侧：读者向措辞（KI-1）---------------------------------------
    # `instruction_echo` 的 `gate_vocab` 对「门禁/数字溯源/…」零容忍，而材料
    # 本身可能写着这些内部术语（如「覆盖十二个门禁检查项」）。模型照抄材料是
    # **正确**行为，产物却会被判指令回声 ⇒ 写产物前统一改写成读者向说法。
    # ⚠️ 必须同时改 `content`：紧随其后的 `_adapt_content(content, ...)` 读的是
    #    `content`，只改 `model_output` 会变成**只在走了补写时才生效**的假修复
    #    （实测踩到：不补写的长材料场景仍带内部术语）。
    # 只在真实模型路径做：自定义 content_provider 的文本原样透传（不替它做主）。
    # ---- 宿主确定性兜底：合计节 -------------------------------------------
    # 请求点了「加总」而产物没有合计节时，**由宿主补一节**（内容全部照录材料）。
    # 为什么不让模型补：提示词加条款实测更差（idx 7 丢合计、72/60 出现截断符、
    # 41 输出非法 JSON），详见 `model/total_section.py` 的模块 docstring。
    # ⚠️ 位置必须在 `_adapt_content` **之前** —— 适配器吃的是 `content`，
    #    补晚了对产物零影响（且日志会撒谎）。
    total_section_fix: dict[str, Any] | None = None
    if (real_content_path and item.artifact_type in ("docx", "pptx")
            and _looks_like_contract_item(model_output)):
        from bonsai_office.model import total_section as total_section_module
        _materials_text = ""
        if materials_dir is not None:
            try:
                _materials_text = (
                    numbers_module.materials_text_from_dir(materials_dir) or "")
            except Exception:  # noqa: BLE001 —— 读不到材料就按「没有金额」处理
                _materials_text = ""
        _fixed, total_section_fix = total_section_module.ensure_total_section(
            model_output, request=request_text, materials_text=_materials_text)
        if total_section_fix is not None:
            model_output = _fixed
            content = _fixed

    # ---- 生成侧确定性清洗：自指元话语 --------------------------------------
    # 门禁 `instruction_echo` 判据 5 会把「本报告数据取自材料文件m.txt」
    # 「本节正文需严格依据材料原文进行撰写」判 fail —— **判得对**，用户真能看到。
    # 但这类句子是**句子级**的，可以在写进产物**之前**确定性地摘掉，
    # 而不是产出后判 fail 少交三条（实测 37/41/72）。
    #
    # ⚠️ 顺序：**先清洗、后补写**。先删再判短 ⇒ `topup` 用真内容补到 ≥120；
    #    先补写再删 ⇒ 删完掉到 44 字 ⇒ `content_amount` fail（`final199` 里
    #    idx 72 的反向死循环就是这样来的）。
    self_reference_stripped = 0
    if real_content_path and _looks_like_contract_item(model_output):
        from bonsai_office import topup_selfref as topup_selfref_module
        model_output, self_reference_stripped = (
            topup_selfref_module.strip_self_reference(model_output))
        if self_reference_stripped:
            content = model_output

    if (real_content_path and item.artifact_type == "docx"
            and _looks_like_contract_item(model_output)):
        from bonsai_office import topup as topup_module
        model_output = topup_module.sanitize_reader_terms(model_output)
        content = model_output

    # ---- 生成侧确定性清洗：正文提纲标记（SPEC 009 §5.3① / §5.5）----------
    # 只删 token 本身，其余字节不动；材料里原样出现的法条式「第一条：」不删。
    # ⚠️ **必须同时更新 `model_output` 与 `content`**：只改 content ⇒
    #    `topup.shortfall_pages()` 仍按 item 口径看到旧字数 ⇒ 待补页 = 0
    #    ⇒ 静默不补 ⇒ 页面停在 108 字（§5.5 的头号 kill-surface）。
    outline_markers_removed = 0
    if real_content_path and _looks_like_contract_item(model_output):
        from bonsai_office.textquality import scaffold as scaffold_module

        _outline_materials = ""
        if materials_dir is not None:
            try:
                _outline_materials = (
                    numbers_module.materials_text_from_dir(materials_dir) or ""
                )
            except Exception:  # noqa: BLE001 —— 读不到材料就按「没有法条豁免」处理
                _outline_materials = ""
        model_output, outline_markers_removed = (
            scaffold_module.normalize_item_text(
                model_output, materials_text=_outline_materials
            )
        )
        if outline_markers_removed:
            content = model_output
    try:
        content = _adapt_content(content, artifact_type=item.artifact_type, item_id=item.id)
    except ItemContentRejected as error:
        # ★条目级拒绝（R-92 / C-3.3）：**本条目**不合格，但整轮继续跑。
        #
        # 为什么在这里 catch 而不是让 CLI 接：`dispatch_item` 的契约就是
        # 「处理**一条**条目 → 返回 `DispatchResult`」。条目不合格是它**正常的返回值之一**
        # （与"门禁未通过"同级），不是它的调用者需要处理的异常。
        # 让异常穿出去，等于把"这一条不合格"交给一个**不知道其余条目存在**的层去决定，
        # 而它只能中止整轮 —— 那正是本次要修的缺陷。
        #
        # ⚠️ 状态用 `start()` 再 `reject()`：条目确实被处理过（内容已产出、适配已尝试），
        # 只是没通过。这与"从未开始"（`pending`）在报告里必须可区分。
        item.start()
        item.reject(f"内容无法适配：{error}")
        result = DispatchResult(item=item, decision=decision, skipped_llm=skipped_llm)
        result.total_section_fix = total_section_fix
        result.self_reference_stripped = self_reference_stripped
        result.rejections.append(
            {
                # 无产物可指 —— 产物从未生成（契约 `rejections[].artifact_path` 要求 string）。
                "artifact_path": "",
                # ★`check` 必须是**真的跑过的步骤名**，不得冒充门禁（R-92）。
                # 这不是门禁检查：适配是 `_adapt_content` 这一步，门禁根本没跑到。
                "check": "content_adaptation",
                "reason": str(error),
            }
        )
        return result

    # ---- 宿主确定性兜底：图表类目 -----------------------------------------
    # 现场（2026-11-14）：示例「把各季度营业收入做成柱状图」在主模型 + 数字表
    # 的提示词下**丢了 `categories`**（不带数字表时又给），渲染器按 R-60/A2
    # 如实留空 ⇒ 三根柱子没有横轴标签，而 `chart_data_points` 只数数据点 ⇒ pass
    # ⇒ 界面显示「已交付」。全量 199 里 95/108 份是这种无标签形态。
    #
    # 材料表头里就写着 `一季度/二季度/三季度` —— **照抄表头不是编造**。
    # 判据与放弃条件见 `artifacts/chart_derive.py`（对不上就一个也不补）。
    chart_categories_fix: dict[str, Any] | None = None
    if (real_content_path and item.artifact_type == "chart"
            and materials_dir is not None):
        from bonsai_office.artifacts import chart_derive as chart_derive_module

        derived = chart_derive_module.derive_categories_from_materials(
            content, materials_dir=materials_dir
        )
        if derived:
            content = replace(content, categories=derived)
            chart_categories_fix = {
                "categories": list(derived),
                "source": "materials-header",
            }

    generator_fn = generator if generator is not None else get_generator(item.artifact_type)
    gate_fn = gate_runner if gate_runner is not None else get_gate_runner()

    item.start()

    # ---- 生成 -------------------------------------------------------------
    # ⚠️ 调用形态**来自 `GENERATOR_SPECS` 的声明**，不再靠"把所有可能的名字都塞进去"
    # 的名单法（R-40 的成因）。声明与真实签名是否一致由
    # `generator_wiring_problems()` 静态校验，详见 `GENERATOR_SPECS` 的注释。
    produced: Any
    spec = get_generator_spec(item.artifact_type)
    generator_kwargs = generator_non_path_kwargs(
        content, item=item, decision=decision, number_table=number_table
    )
    if spec is not None:
        # 按声明把内容对象放到写入器**实际**的形参名下。
        generator_kwargs.setdefault(spec.content_param, content)
        if spec.path_param is not None:
            generator_kwargs[spec.path_param] = (
                output_dir / f"{item.id}{DEFAULT_SUFFIX.get(item.artifact_type, '.bin')}"
            )
    try:
        produced = _call_supported(generator_fn, **generator_kwargs)
    except TypeError as error:
        raise ArtifactEngineUnavailable(
            f"生成器 {getattr(generator_fn, '__name__', generator_fn)!r} 的调用签名与本模块不符："
            f"{error}。请核对 dispatch.GENERATOR_SPECS 里的 "
            f"content_param/path_param 声明（可用 generator_wiring_problems() 自检）。"
        ) from error

    if produced is None:
        raise ArtifactEngineUnavailable(
            f"生成器 {getattr(generator_fn, '__name__', generator_fn)!r} 对条目 {item.id!r} "
            "返回 None：未能产出文件，按 FR-024 显式报错（不静默跳过，不置 done）"
        )

    artifact_path = _write_produced(
        produced, artifact_type=item.artifact_type, output_dir=output_dir, item_id=item.id
    )
    if not artifact_path.exists():
        raise ArtifactEngineUnavailable(
            f"生成器 {getattr(generator_fn, '__name__', generator_fn)!r} 声称产出 "
            f"{artifact_path}，但文件不存在"
        )

    # ---- `calcs` 收集（Lead 裁定 2026-10-15 第 2 条）------------------------
    # 门禁要**独立复算**派生值（§14.0 的 C 桶 150 条 / 82%），而复算需要知道
    # "这个数本该等于什么" —— 那个"本该"就是模型输出里的 calc 槽位。
    # ⇒ 从内容对象里收集，随 `slots` 一起落盘并传门禁。
    #
    # ⚠️ 放在这里（生成之后、门禁之前）是**必须**的：`calcs` 来自模型输出，
    #    生成之前根本不存在。这也是"表分两半、时机不同"的原因。
    # ⚠️ 收集失败不得打断管线（少收几条 ⇒ 门禁多判 not_checked，偏严方向）。
    calcs: dict[str, Any] = {}
    try:
        # ★从**适配前**的模型层产出收集（`model_output`），不是适配后的写入器对象 ——
        # 槽位 JSON 在适配那一步已被转成写入器的数据结构（见 `model_output` 处注释）。
        calcs = numbers_module.collect_calcs_from_content(model_output)
    except Exception:  # noqa: BLE001 —— 收集失败降级为空（不炸条目）
        calcs = {}
    if number_table or calcs:
        # 落盘供门禁/审计（§14.2 / §14.8 的 `{slots, calcs}` 形态）。
        # 写不了不算错（不打断管线）。空表空 calcs ⇒ 不落盘（§14.5 向后兼容）。
        numbers_module.write_table_document(output_dir, number_table, calcs)

    def _run_gate(path: Path, content: Any) -> list[dict[str, Any]]:
        """跑一次全量门禁（补写前后各用一次，判据完全一致）。"""
        raw_checks = _call_supported(
            gate_fn,
            artifact_path=str(path),
            path=str(path),
            kind=item.artifact_type,
            item=item,
            request=request_text,
            constraints=dict(item.constraints),
            # ★门禁判的必须是**读者看到的内容**：槽位替换后的对象。
            #   否则 pptx 表格里的 `{num:n1}` 会被当成"取不到数值"⇒ 合计列
            #   fail-closed 成 not_checked，而产物其实是对的（实测 job 20261114-012958）。
            content=content_for_gates(content, number_table),
            workdir=Path(workdir) if workdir is not None else None,
            materials_dir=Path(materials_dir) if materials_dir is not None else None,
            route_decision=decision,
            # ★R-124（缺口 A）：**这里**才是"宿主是否拿到内容对象"的真相源 ——
            # 本函数真的去取了 content，取不到（None）就是 fail-closed 场景。
            # ⚠️ 必须**显式**声明，不能让 `report` 侧按 `content is not None` 猜：
            # `report.make_quality_report()` 是**另一个**调用者，它的入参本来就不含
            # content，`None` 在那里只表示"这个入口不带它"。
            content_available=content is not None,
            # ★§14.5 / §14.9.5：宿主数字表**必须**透传到门禁，否则表核对整条链路是死的
            # （`gates/provenance.py` 的 `_number_table_sources()` 拿到 `None` ⇒
            #  走旧路径 ⇒ 门禁**看不出**派生值算错，而那正是 C 桶 150 条 / 82% 的缺陷）。
            # 缺省 `None` = 无表 = 旧行为（R-55 向后兼容）。
            #
            # ★形态是 `{slots, calcs}` 包装（§14.8 / §14.9.1），**不是**扁平表：
            # 门禁的 `_number_table_sources()` 读这两个键；它内部会取 `slots`
            # 传给 `eval_calc`（§14.9.1 明令包装不得直喂 `eval_calc`）。
            number_table=(
                numbers_module.build_table_document(number_table, calcs)
                if (number_table or calcs)
                else None
            ),
        )
        return _normalize_checks(raw_checks, item.id)

    checks = _run_gate(artifact_path, content)

    # ---- 生成侧定向补写（KI-1：短材料 docx 被自己的门禁拒交）---------------
    # 只在「真实模型路径 + docx + 有材料 + content_amount 已判 fail」时触发。
    # 补写是**增强**：失败/无增益就保持原样，门禁结论照旧（不伪造、不放宽）。
    topup_info: dict[str, Any] | None = None
    if (
        real_content_path
        and item.artifact_type == "docx"
        and materials_dir is not None
        and spec is not None
        and spec.content_param is not None
        and (
            _status_of(checks, "content_amount") == "fail"
            # ★KI-7：`real_table` fail 但 `content_amount` pass 的 docx（请求要表格、
            #   产物没表格）以前**根本进不了补写层**，于是 17 条同类样本一次都没被
            #   补过。表格补写只在这一支生效，短节补写仍按原判据触发。
            or _status_of(checks, "real_table") == "fail"
        )
    ):
        model_output, content, artifact_path, checks, topup_info = _docx_topup_after_gate(
            item=item,
            model_output=model_output,
            content=content,
            checks=checks,
            artifact_path=artifact_path,
            output_dir=output_dir,
            generator_fn=generator_fn,
            generator_kwargs=generator_kwargs,
            spec=spec,
            run_gate=_run_gate,
            materials_dir=materials_dir,
            topup_generate=topup_generate,
            request_text=request_text,
        )

    # ---- 生成侧定向补写（KI-3：pptx 短页被 content_amount 拒交）-------------
    # 与 docx 同一套纪律（见 `_docx_topup_after_gate`）：补写后重跑同一套门禁，
    # 只允许持平或变好；退化就恢复原字节，并把退化项写进 run.log。
    if (
        topup_info is None
        and real_content_path
        and item.artifact_type == "pptx"
        and materials_dir is not None
        and spec is not None
        and spec.content_param is not None
        and _status_of(checks, "content_amount") == "fail"
    ):
        model_output, content, artifact_path, checks, topup_info = _deck_topup_after_gate(
            item=item,
            request_text=request_text,
            model_output=model_output,
            content=content,
            checks=checks,
            artifact_path=artifact_path,
            output_dir=output_dir,
            generator_fn=generator_fn,
            generator_kwargs=generator_kwargs,
            spec=spec,
            run_gate=_run_gate,
            materials_dir=materials_dir,
            topup_generate=topup_generate,
        )

    report = make_artifact_report(
        checklist_item_id=item.id,
        kind=item.artifact_type,
        path=_report_path(artifact_path, workdir),
        checks=checks,
        absolute_path=artifact_path,
    )

    result = DispatchResult(item=item, decision=decision, skipped_llm=skipped_llm)
    result.total_section_fix = total_section_fix
    result.chart_categories = chart_categories_fix
    result.self_reference_stripped = self_reference_stripped
    if delivery_probe:
        result.delivery = dict(delivery_probe)

    # ★C-3.1（裁定）：**单产物入口**的合取式只含**逐产物**检查项。
    #
    # 此前这里是 `[c for c in checks if c["status"] != "pass"]` —— 把**报告层**项
    # （`cross_artifact_consistency` / FR-021，单产物入口上**结构性恒为** `not_checked`）
    # 也算作失败 ⇒ 该条目**必然**被 reject、`artifact_path` 置 None、
    # 产物从报告里消失。后果：`is_deliverable()` 虽然实现了分层，
    # **生产结论却完全不经过它**（R-52：实现存在但不可达 = 尚未实现）。
    #
    # ⚠️ 报告层项**仍然在** `checks` 里（由 `make_artifact_report` 原样带入报告）——
    # C-3.1 是「不参与单产物入口的合取式」，**不是「不存在」**（R-79 家族）。
    #
    # ★kind **必须传**（R-52 第四处复发，2026-10-16 pptx-smith 发现 / Lead 亲核）：
    # 同函数 :798 的 `checks_deliverable(checks, kind=kind)` 传了 kind，这里漏了 ⇒
    # chart 类产物的 C-3.2 豁免项（content_amount/real_table）被误判为失败 ⇒
    # 误写 `rejections` ⇒ 整轮 `deliverable=False` ⇒ exit 1。
    # 实测（run7 eval-bst6_006-svg-068）：不传 = 2 项误拒；传 kind='chart' = []。
    # kind 传递已由 grep 哨兵测试钉住（tests/test_chart_delivery.py）。
    failed = failing_checks(checks, kind=item.artifact_type)
    if not failed:
        # 逐产物项全通过 → 绑定产物，置 done（唯一合法路径）
        item.complete(_report_path(artifact_path, workdir))
        result.artifact_report = report
        result.topup = topup_info
        return result

    reasons = "；".join(
        f"{check['name']}={check['status']}（{check.get('detail') or '无说明'}）" for check in failed
    )
    item.reject(f"门禁未通过：{reasons}")
    result.artifact_report = report
    result.topup = topup_info
    for check in failed:
        entry: dict[str, Any] = {
            "artifact_path": report["path"],
            "check": check["name"],
            "reason": check.get("detail") or f"{check['name']} 判定为 {check['status']}",
        }
        hits = check.get("hits")
        if hits:
            entry["location"] = "；".join(str(hit) for hit in hits)
        result.rejections.append(entry)
    return result


def dispatch_all(
    checklist: Checklist,
    *,
    request_text: str,
    workdir: str | Path | None = None,
    output_dir: str | Path | None = None,
    materials_dir: str | Path | None = None,
    router: Router | None = None,
    generator_for: Callable[[str], Callable[..., Any]] | None = None,
    gate_runner: Callable[..., Any] | None = None,
    content_provider: Callable[..., Any] | None = None,
) -> list[DispatchResult]:
    """按清单顺序处理全部条目。

    任何一条抛 `ArtifactEngineUnavailable` 都会**向上传播**（CLI → 退出码 3）；
    已处理条目的状态保留在 `checklist` 里，便于 `run.log` 记录"卡在哪一条"。
    """
    results: list[DispatchResult] = []
    for item in checklist.items:
        generator = generator_for(item.artifact_type) if generator_for is not None else None
        if generator is None:
            generator = get_generator(item.artifact_type)
        results.append(
            dispatch_item(
                item,
                request_text=request_text,
                workdir=workdir,
                output_dir=output_dir,
                materials_dir=materials_dir,
                router=router,
                generator=generator,
                gate_runner=gate_runner,
                content_provider=content_provider,
            )
        )
    return results


def collect_rejections(results: Sequence[DispatchResult]) -> list[dict[str, Any]]:
    """汇总所有拒因（契约 `QualityReport.rejections`）。"""
    collected: list[dict[str, Any]] = []
    for result in results:
        collected.extend(result.rejections)
    return collected


def llm_calls_saved(results: Sequence[DispatchResult]) -> int:
    """路由器可信而跳过 LLM 的条目数（plan §13.3「省 LLM 调用」的可审计计数）。"""
    return sum(1 for result in results if result.skipped_llm)
