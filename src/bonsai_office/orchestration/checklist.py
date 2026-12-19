"""清单状态机（T013 / FR-026 / 宪法 6.5 fail-closed）。

## 为什么这一层必须 fail-closed

契约 `contracts/checklist.schema.json` 写明：

    "artifact_path": {..., "description": "绑定到本条的产物路径。为 null 时 status 不得为 done。"}

这条不变式是**整个产品诚实性的支点**：如果一条只有 `intent`、没有任何产物文件的
条目能被置成 `done`，那么质控报告就可以宣称"全部通过"而**磁盘上什么都没有**
—— 旧项目的"30/30 假满分"正是这一类失败。故本模块把不变式编码进
`complete()`（唯一的置 done 入口）**并且**在 `validate()` 里再校验一遍全部状态，
两处互相独立：任一处被改坏，另一处仍会拦下（`tests/test_orchestration.py`
对两条路径各有一个负对照）。

## 状态机

    pending ──start()──> in_progress ──complete()──> done        （终态）
       │                      │
       └──────reject()────────┴──────reject()─────> rejected     （终态）

- `done` 必须携带非空 `artifact_path`；
- `rejected` 必须携带非空 `rejection_reason`，且**强制把 `artifact_path` 置回 null**
  （"未通过门禁的产物不得留在交付绑定里"，T045 的收尾动作就是它）；
- 终态不可回退（不得把 done 改回 pending —— 那会让报告与实际产物脱钩）。

契约之外的一切（额外键、未知状态、非法 id）一律拒绝，不"宽容解析"。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

#: 契约 `checklist.schema.json` 的固定版本号。
CHECKLIST_VERSION = "1.0.0"

STATUS_PENDING = "pending"
STATUS_IN_PROGRESS = "in_progress"
STATUS_DONE = "done"
STATUS_REJECTED = "rejected"

VALID_STATUSES: frozenset[str] = frozenset(
    {STATUS_PENDING, STATUS_IN_PROGRESS, STATUS_DONE, STATUS_REJECTED}
)

#: 契约 `ChecklistItem.artifact_type` 的枚举。
VALID_ARTIFACT_TYPES: frozenset[str] = frozenset({"docx", "pptx", "xlsx", "chart"})

#: 契约 `ChecklistItem.id` 的 pattern。
_ITEM_ID_RE = re.compile(r"^[a-z0-9_-]+$")

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

#: `Constraints` 允许的键（契约 `additionalProperties: false`）。
_ALLOWED_CONSTRAINT_KEYS: frozenset[str] = frozenset(
    {"page_count", "word_count", "required_sections", "must_include_numbers", "language"}
)

#: `CountConstraint` 允许的键与 mode 枚举。
_ALLOWED_COUNT_KEYS: frozenset[str] = frozenset({"mode", "value", "tolerance", "source_span"})
VALID_COUNT_MODES: frozenset[str] = frozenset(
    {"exact", "at_least", "at_most", "approximately"}
)


class ChecklistError(ValueError):
    """清单契约违规（结构非法、未知状态、额外键）。"""


class ChecklistInvariantError(ChecklistError):
    """清单**不变式**违规 —— 最典型的是「未绑定产物却要置 done」。

    单独成类是刻意的：这是宪法 6.5 fail-closed 的核心不变式，
    调用方（dispatch / CLI）应当把它的出现当作**代码缺陷**上报，
    而不是当普通参数错误吞掉（宪法 6.3：失败必须显式）。
    """


def _require(condition: bool, message: str, *, invariant: bool = False) -> None:
    if not condition:
        raise (ChecklistInvariantError if invariant else ChecklistError)(message)


def _normalize_path(path: str | None) -> str | None:
    """把产物路径归一化为「非空字符串」或 `None`。

    空串 / 全空白 / 非字符串都被视为**未绑定**（fail-closed：宁可不绑定，
    也不能拿一个空字符串冒充"已绑定"）。
    """
    if path is None:
        return None
    if not isinstance(path, str):
        raise ChecklistError(f"artifact_path 必须是 str 或 None，收到 {type(path).__name__}")
    stripped = path.strip()
    return stripped or None


@dataclass
class ChecklistItem:
    """契约 `ChecklistItem` 的可变内存表示。"""

    id: str
    artifact_type: str
    constraints: dict[str, Any] = field(default_factory=dict)
    status: str = STATUS_PENDING
    intent: str | None = None
    artifact_path: str | None = None
    rejection_reason: str | None = None

    def __post_init__(self) -> None:
        _require(
            isinstance(self.id, str) and bool(_ITEM_ID_RE.match(self.id)),
            f"清单条目 id 非法（须匹配 {_ITEM_ID_RE.pattern}）：{self.id!r}",
        )
        _require(
            self.artifact_type in VALID_ARTIFACT_TYPES,
            f"artifact_type 非法：{self.artifact_type!r}（合法值 {sorted(VALID_ARTIFACT_TYPES)}）",
        )
        _require(
            self.status in VALID_STATUSES,
            f"status 非法：{self.status!r}（合法值 {sorted(VALID_STATUSES)}）",
        )
        self.constraints = validate_constraints(self.constraints)
        self.artifact_path = _normalize_path(self.artifact_path)
        # 构造时就把不变式检查一遍：任何入口（含 from_contract）都绕不过去。
        self.validate()

    def validate(self) -> None:
        """校验本条目的不变式。**只读**，不改状态。"""
        _require(
            self.status in VALID_STATUSES,
            f"status 非法：{self.status!r}",
            invariant=True,
        )
        if self.status == STATUS_DONE:
            _require(
                self.artifact_path is not None,
                f"条目 {self.id!r} 未绑定 artifact_path，不得置为 done"
                "（契约 checklist.schema.json / 宪法 6.5 fail-closed）",
                invariant=True,
            )
            _require(
                self.rejection_reason is None,
                f"条目 {self.id!r} 为 done 却带着 rejection_reason={self.rejection_reason!r}",
                invariant=True,
            )
        if self.status == STATUS_REJECTED:
            _require(
                bool(self.rejection_reason and self.rejection_reason.strip()),
                f"条目 {self.id!r} 置为 rejected 必须给出 rejection_reason（FR-024：失败必须显式）",
                invariant=True,
            )
            _require(
                self.artifact_path is None,
                f"条目 {self.id!r} 已 rejected，artifact_path 必须置空，"
                f"实际为 {self.artifact_path!r}",
                invariant=True,
            )

    # -- 状态流转（唯一入口）------------------------------------------------

    def start(self) -> None:
        """`pending` → `in_progress`。"""
        _require(
            self.status == STATUS_PENDING,
            f"只有 pending 条目能开始，条目 {self.id!r} 当前为 {self.status!r}",
        )
        self.status = STATUS_IN_PROGRESS

    def complete(self, artifact_path: str) -> None:
        """`in_progress` → `done`。**必须**绑定产物路径。"""
        _require(
            self.status == STATUS_IN_PROGRESS,
            f"只有 in_progress 条目能完成，条目 {self.id!r} 当前为 {self.status!r}",
        )
        normalized = _normalize_path(artifact_path)
        _require(
            normalized is not None,
            f"条目 {self.id!r} 未绑定 artifact_path，不得置为 done"
            "（契约 checklist.schema.json / 宪法 6.5 fail-closed）",
            invariant=True,
        )
        self.artifact_path = normalized
        self.status = STATUS_DONE
        self.validate()

    def reject(self, reason: str) -> None:
        """→ `rejected`，并**强制清空** `artifact_path`（未通过的产物不得绑定）。"""
        _require(
            self.status in (STATUS_PENDING, STATUS_IN_PROGRESS),
            f"条目 {self.id!r} 已处于终态 {self.status!r}，不得再改判",
        )
        _require(
            bool(reason and reason.strip()),
            f"条目 {self.id!r} 置为 rejected 必须给出拒因（FR-024）",
            invariant=True,
        )
        self.status = STATUS_REJECTED
        self.rejection_reason = reason
        self.artifact_path = None
        self.validate()

    # -- 契约序列化 ---------------------------------------------------------

    def to_contract(self) -> dict[str, Any]:
        """转成契约 dict。

        `additionalProperties: false`，故仅输出契约列出的键；`None` 值**保留**
        （契约里 `artifact_path`/`rejection_reason` 显式允许 null），
        `intent` 为 None 时省略（它在契约里不是必需项，输出 null 反而不合类型）。
        """
        self.validate()
        payload: dict[str, Any] = {
            "id": self.id,
            "artifact_type": self.artifact_type,
            "constraints": dict(self.constraints),
            "status": self.status,
            "artifact_path": self.artifact_path,
            "rejection_reason": self.rejection_reason,
        }
        if self.intent is not None:
            payload["intent"] = self.intent
        return payload


def validate_constraints(constraints: Any) -> dict[str, Any]:
    """校验并归一化 `Constraints`（契约 `additionalProperties: false`）。

    **只接受契约里写明的字段**：多一个键就报错。理由是旧项目的真实教训 ——
    "宽容解析"让上游多写的字段静默消失，人工核对时看到的和实际判定用的不是一份数据。
    """
    if constraints is None:
        return {}
    if not isinstance(constraints, dict):
        raise ChecklistError(f"constraints 必须是 dict，收到 {type(constraints).__name__}")

    unknown = set(constraints) - _ALLOWED_CONSTRAINT_KEYS
    if unknown:
        raise ChecklistError(
            f"constraints 出现契约之外的键：{sorted(unknown)}"
            f"（契约 additionalProperties: false，合法键 {sorted(_ALLOWED_CONSTRAINT_KEYS)}）"
        )

    result: dict[str, Any] = {}
    for key, value in constraints.items():
        if key == "page_count":
            result[key] = _validate_count_constraint(value)
        elif key == "word_count":
            result[key] = _validate_word_count(value)
        elif key in ("required_sections", "must_include_numbers"):
            if not isinstance(value, (list, tuple)) or not all(
                isinstance(element, str) for element in value
            ):
                raise ChecklistError(f"{key} 必须是字符串数组")
            result[key] = list(value)
        elif key == "language":
            if value not in ("zh", "en"):
                raise ChecklistError(f"language 非法：{value!r}")
            result[key] = value
    return result


def _validate_count_constraint(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ChecklistError("page_count 必须是对象")
    unknown = set(value) - _ALLOWED_COUNT_KEYS
    if unknown:
        raise ChecklistError(f"page_count 出现契约之外的键：{sorted(unknown)}")
    mode = value.get("mode")
    if mode not in VALID_COUNT_MODES:
        raise ChecklistError(f"page_count.mode 非法：{mode!r}（合法值 {sorted(VALID_COUNT_MODES)}）")
    result: dict[str, Any] = {"mode": mode}
    if "value" in value and value["value"] is not None:
        if not isinstance(value["value"], int) or isinstance(value["value"], bool):
            raise ChecklistError(f"page_count.value 必须是整数，收到 {value['value']!r}")
        if value["value"] < 1:
            raise ChecklistError(f"page_count.value 必须 ≥1（契约 minimum: 1），收到 {value['value']}")
        result["value"] = value["value"]
    if "tolerance" in value and value["tolerance"] is not None:
        tolerance = value["tolerance"]
        if not isinstance(tolerance, int) or isinstance(tolerance, bool) or tolerance < 0:
            raise ChecklistError(f"page_count.tolerance 必须是非负整数，收到 {tolerance!r}")
        if mode != "approximately":
            raise ChecklistError(
                f"page_count.tolerance 仅 mode=approximately 时可用，当前 mode={mode!r}"
            )
        result["tolerance"] = tolerance
    if "source_span" in value and value["source_span"] is not None:
        if not isinstance(value["source_span"], str) or not value["source_span"].strip():
            raise ChecklistError("page_count.source_span 必须是非空字符串")
        result["source_span"] = value["source_span"]
    return result


def _validate_word_count(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ChecklistError("word_count 必须是对象")
    unknown = set(value) - {"min", "max"}
    if unknown:
        raise ChecklistError(f"word_count 出现契约之外的键：{sorted(unknown)}")
    result: dict[str, Any] = {}
    for key in ("min", "max"):
        if key in value and value[key] is not None:
            number = value[key]
            if not isinstance(number, int) or isinstance(number, bool) or number < 0:
                raise ChecklistError(f"word_count.{key} 必须是非负整数，收到 {number!r}")
            result[key] = number
    if result.get("min") is not None and result.get("max") is not None:
        if result["min"] > result["max"]:
            raise ChecklistError(f"word_count.min > max：{result}")
    return result


@dataclass
class Checklist:
    """一次请求的完整清单。契约 `checklist.schema.json` 的根对象。

    ⚠️ `items` 可以为空**仅在填充过程中**：契约要求 `minItems: 1`，
    故空清单不得被 `to_contract()` 序列化、也不得通过 `validate()`。
    这条区分很重要 —— 空清单不是"合法的空结果"，而是"还没拆解出东西"。
    """

    request_sha256: str
    items: list[ChecklistItem] = field(default_factory=list)
    version: str = CHECKLIST_VERSION

    def __post_init__(self) -> None:
        _require(
            self.version == CHECKLIST_VERSION,
            f"清单 version 必须是 {CHECKLIST_VERSION!r}，收到 {self.version!r}",
        )
        _require(
            isinstance(self.request_sha256, str) and bool(_SHA256_RE.match(self.request_sha256)),
            f"request_sha256 必须是 64 位小写十六进制，收到 {self.request_sha256!r}",
        )
        # 只校验已有条目；**空清单在构造期被容忍**（拆解过程是"先建后填"），
        # 但下面的 validate() / to_contract() 绝不放过空清单。
        for item in self.items:
            item.validate()

    # -- 查询 ---------------------------------------------------------------

    def get(self, item_id: str) -> ChecklistItem:
        for item in self.items:
            if item.id == item_id:
                return item
        raise ChecklistError(f"清单中没有条目 {item_id!r}")

    def by_status(self, status: str) -> list[ChecklistItem]:
        return [item for item in self.items if item.status == status]

    @property
    def rejected(self) -> list[ChecklistItem]:
        return self.by_status(STATUS_REJECTED)

    @property
    def all_done(self) -> bool:
        """全部条目是否都已 `done`（非空清单）。"""
        return bool(self.items) and all(item.status == STATUS_DONE for item in self.items)

    @property
    def unfinished(self) -> list[ChecklistItem]:
        """尚未进入终态的条目 —— 它们**必须**在报告里体现为未交付。"""
        return [item for item in self.items if item.status in (STATUS_PENDING, STATUS_IN_PROGRESS)]

    # -- 变更 ---------------------------------------------------------------

    def add_item(self, item: ChecklistItem) -> ChecklistItem:
        if any(existing.id == item.id for existing in self.items):
            raise ChecklistError(f"清单条目 id 重复：{item.id!r}")
        self.items.append(item)
        return item

    def start(self, item_id: str) -> ChecklistItem:
        item = self.get(item_id)
        item.start()
        return item

    def complete(self, item_id: str, artifact_path: str) -> ChecklistItem:
        item = self.get(item_id)
        item.complete(artifact_path)
        return item

    def reject(self, item_id: str, reason: str) -> ChecklistItem:
        item = self.get(item_id)
        item.reject(reason)
        return item

    # -- 校验与序列化 -------------------------------------------------------

    def validate(self) -> None:
        """全量校验：**每个条目**都过一遍不变式。

        这是第二道独立的闸门（第一道在 `ChecklistItem.complete`）。有人绕过
        `complete()` 直接改 `item.status = "done"` 时，这里必须能抓住 ——
        负对照测试正是针对这条路径。
        """
        _require(bool(self.items), "清单至少要有 1 个条目（契约 minItems: 1）", invariant=True)
        seen: set[str] = set()
        for item in self.items:
            _require(
                item.id not in seen,
                f"清单条目 id 重复：{item.id!r}",
                invariant=True,
            )
            seen.add(item.id)
            item.validate()

    def to_contract(self) -> dict[str, Any]:
        self.validate()
        return {
            "version": self.version,
            "request_sha256": self.request_sha256,
            "items": [item.to_contract() for item in self.items],
        }

    @classmethod
    def from_contract(cls, payload: Any) -> Checklist:
        """从契约 dict 还原（用于人工编辑后的复读与报告回溯）。"""
        if not isinstance(payload, dict):
            raise ChecklistError("清单必须是 JSON 对象")
        unknown = set(payload) - {"version", "request_sha256", "items"}
        if unknown:
            raise ChecklistError(f"清单出现契约之外的键：{sorted(unknown)}")
        if payload.get("version") != CHECKLIST_VERSION:
            raise ChecklistError(f"清单 version 必须是 {CHECKLIST_VERSION!r}")
        raw_items = payload.get("items")
        if not isinstance(raw_items, list):
            raise ChecklistError("清单 items 必须是数组")

        items: list[ChecklistItem] = []
        for raw in raw_items:
            if not isinstance(raw, dict):
                raise ChecklistError("清单条目必须是对象")
            unknown_item = set(raw) - {
                "id",
                "artifact_type",
                "constraints",
                "status",
                "intent",
                "artifact_path",
                "rejection_reason",
            }
            if unknown_item:
                raise ChecklistError(f"清单条目出现契约之外的键：{sorted(unknown_item)}")
            for required in ("id", "artifact_type", "constraints", "status"):
                if required not in raw:
                    raise ChecklistError(f"清单条目缺少必需字段：{required!r}")
            intent = raw.get("intent")
            items.append(
                ChecklistItem(
                    id=raw["id"],
                    artifact_type=raw["artifact_type"],
                    constraints=raw["constraints"],
                    status=raw["status"],
                    intent=intent if isinstance(intent, str) else None,
                    artifact_path=raw.get("artifact_path"),
                    rejection_reason=raw.get("rejection_reason"),
                )
            )
        return cls(
            request_sha256=payload.get("request_sha256", ""),
            items=items,
            version=payload.get("version", ""),
        )
