r"""Needle 3 运行时适配器 —— `router.Router` 契约的**真实实现**。

## 定位

`orchestration/router.py` 是**插槽**（契约 + `NullRouter`）；本模块是**插头**。
它把本机实测可行的 Needle 3 引擎（`reports/research-needle2.md`）包成一个
满足 `router.Router` Protocol 的对象，供 dispatch 层按需替换。

**唯一目的**：把「结构层决策」从 LLM 手里拿走，从而**减少 LLM 调用次数**
（plan §13.3）。它不做内容生成，也不做最终裁决。

## 硬性约束（plan §13.4，逐条对应实现）

1. **只做增益，不做单点依赖** —— `route()` / `available()` 的**任何**失败路径都
   返回弃权 `RouteDecision()`，**绝不抛异常给调用方**。调用方见 `item_id is None`
   即走 LLM 路径。
2. **`BONSAI_NEEDLE_DISABLE=1` 完整还原** —— 置位时**连子进程都不启动**
   （`available()` 直接 False，`route()` 直接弃权）。
3. **进程隔离** —— 用引擎的 HTTP 服务模式（`--serve`）而非进程内库调用。
   引擎崩溃/卡死只影响它自己的子进程，主进程按 fail-closed 落回 LLM。
4. **不以置信度作门禁判据** —— `confidence` 原样透传，可能是 `None`，
   `RouteDecision.is_trustworthy` 已正确处理（`router.py` 第 91 行）。
5. **每个决策留痕** —— `self.trace`（有界）记录每次决策的来源、耗时、原因。

## ⚠️ 本适配器修掉的两个真实引擎坑（均本机实测发现，非常重要）

### 坑 1：`/complete` 是**有状态**的，不 `reset` 会跨请求污染

引擎 help 原文：`turns accumulate as one conversation`。HTTP 服务把连续多次
`/complete` 当成**同一段对话**。实测（`gpu_tuned.cact`，顺序提问）：

| 顺序 | 请求 | 不 reset | 每次 reset |
|---|---|---|---|
| 1 | 8页PPT，主题成本管控 | `make_pptx{pages:8, topic:'成本管控'}` conf 1.0 | 同左 ✅ |
| 2 | 12页PPT，主题安全生产 | `make_pptx{pages:12, **topic:'成本管控'**}` conf 0.66 ❌ | `{pages:12, topic:'安全生产'}` conf 1.0 ✅ |
| 3 | 写一份Word文档，标题叫市场拓展 | `**make_pptx**{pages:8, topic:'市场拓展'}` conf 0.51 ❌ | `**make_docx**{title:'市场拓展'}` conf 0.97 ✅ |
| 4 | 生成一个20行的Excel表格 | `**make_pptx**{pages:20, topic:'成本管控'}` **conf 0.94** ❌ | `**make_xlsx**{rows:20}` conf 1.0 ✅ |
| 5 | 帮我做个PPT | `make_pptx{pages:8, topic:'市场拓展'}` **conf 0.94** ❌ | 弃权 conf 0.59 ✅ |

**注意第 4、5 行**：污染后的结果**置信度依然高达 0.94**，`is_trustworthy`
**拦不住**。所以 `route()` 里**每次请求前强制 `/reset`** —— 这是正确性前提，
不是性能优化。

### 坑 2：中文必须以**原始 UTF-8 字节**发送，`\uXXXX` 转义会静默错答

Python `json.dumps` 默认 `ensure_ascii=True`，会把中文转成 `\u6211\u505a...`。
引擎**不报错**，而是把这串字面量当普通 ASCII 文本喂给模型，
产出**语法合法、置信度接近 1.0、内容完全胡扯**的调用：

```
真实请求：帮我做一份8页的PPT，主题是成本管控
  原始 UTF-8  → {"name":"make_pptx","arguments":{"pages":8,"topic":"成本管控"}}  conf=1.0000  ✅
  \uXXXX 转义 → {"name":"make_xlsx","arguments":{"rows":5}}                      conf=1.0000  ❌
真实请求：生成一个20行的Excel表格
  原始 UTF-8  → {"name":"make_xlsx","arguments":{"rows":20}}                     conf=1.0000  ✅
  \uXXXX 转义 → {"name":"make_xlsx","arguments":{"rows":75}}  ungrounded=["make_xlsx.rows"]  ❌
```

**这是最危险的一类故障：静默的、高置信度的错误。**
置信度分流（plan §13.3）**完全拦不住它**（错误结果 conf 也是 1.0）。
因此本模块**强制** `ensure_ascii=False` 并对 payload 做字节级自检
（见 `_encode_payload`），把「客户端编码错误」变成**响亮失败**。

> 上述两个坑都是 Lead 的调研报告（`research-needle2.md` §10.2）**未覆盖**的：
> 报告里那三行「✅ 全对」的中文实测，是**每条单独启动一次进程**做的，
> 因此天然规避了坑 1；也避开了坑 2（curl 命令行传的是原始 UTF-8）。
> 换句话说，报告结论在「单请求」前提下成立，但**外推不到「一次进程服务多请求」**
> 的真实运行时形态。本适配器把这两条补上了。

## 已知的诚实局限（实测）

- **`function_calls` 非空 ≠ 语义正确**：上面的 `\uXXXX` 场景就是反例。
  引擎的 `confidence` 对这类错误毫无区分度。
- **本适配器只做「转发 + 契约映射」**，不判断语义对错；
  语义把关是**门禁层**的职责（plan §13.2 第③层），不在本模块。

用法::

    with NeedleRouter() as r:
        d = r.route("帮我做一份8页的PPT，主题是成本管控", None)
        if d.is_trustworthy:
            ...  # 跳过 LLM
"""

from __future__ import annotations

import atexit
import json
import os
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
import weakref
from pathlib import Path
from typing import Any

from .router import RouteDecision, needle_enabled

# ---------------------------------------------------------------------------
# 默认资源路径（**唯一硬编码点**，全部可用环境变量或构造参数覆盖）
#
# 约定：路径常量集中在此处，不散落到逻辑里（宪法 6.4 单一事实源精神）。
# `config.py` 是门禁阈值的唯一来源，但那里没有 Needle 路径，
# 且本任务的写入范围不含 `config.py`，故默认值就近定义在此并可覆盖。
# ---------------------------------------------------------------------------

#: Needle 引擎可执行文件（1.55 MB ELF）。
DEFAULT_ENGINE_PATH = Path(
    os.environ.get("BONSAI_NEEDLE_ENGINE", "models/needle/needle")
)

#: 权重制品。**必须是 V100 微调后的 `gpu_tuned.cact`** ——
#: 零样本 base 在中文上会抽错（`12页`→`15`），实测见 `research-needle2.md` §10.2。
DEFAULT_MODEL_PATH = Path(
    os.environ.get("BONSAI_NEEDLE_MODEL", "models/needle/gpu_tuned.cact")
)

#: 工具 schema（引擎用它做文法约束解码）。
DEFAULT_TOOLS_PATH = Path(
    os.environ.get("BONSAI_NEEDLE_TOOLS", "models/needle/tools.json")
)

#: 引擎启动 + 首次推理的总预算（实测冷启动 0.52 s，给足余量）。
DEFAULT_STARTUP_TIMEOUT = 20.0

#: 单次 `/complete` 的读取超时（实测 90~140 ms）。
DEFAULT_REQUEST_TIMEOUT = 10.0

#: 关闭子进程时等待退出的秒数，超时则 SIGKILL。
SHUTDOWN_GRACE_SECONDS = 5.0

#: 启动重试次数。首次端口探测到启动之间可能有别的进程抢占（TOCTOU），
#: 故失败后换一个端口重试，而不是直接判死。
STARTUP_ATTEMPTS = 2

#: 留痕日志上限（防止长跑进程内存无界增长）。
MAX_TRACE_ENTRIES = 200

#: 匹配 JSON 里的 `\uXXXX` 转义序列（见 `_encode_payload` 坑 2 说明）。
_ESCAPE_RE = re.compile(rb"\\u[0-9a-fA-F]{4}")


def _pdeathsig_setter() -> None:
    """在 `fork()` 之后、`exec()` 之前设置 `PR_SET_PDEATHSIG`。

    ⚠️ **这是「不留孤儿引擎」的真正保障，不是锦上添花。**

    实测复现（`/data/tmp/needle-smoke/orphan_repro.py`）：测试进程被 `SIGKILL`
    （CI 超时强杀、OOM killer、开发者 `kill -9`）时，**任何 `__del__` / `atexit`
    都不会执行**，于是引擎子进程**必然泄漏**。实测到的孤儿进程 `ppid=69198`
    已被其它进程收养，继续占着端口与 130 MB 内存。

    由于本模块用 `start_new_session=True` 做进程组隔离（该选项**保留 PPID**，
    已实测确认），Linux 的 `PR_SET_PDEATHSIG` 就能精确地「父死子亡」：
    父进程无论以何种方式消失，内核都会给引擎发 `SIGTERM`。

    非 Linux 或调用失败时**静默跳过** —— 这是防御性加固，不是功能依赖。
    """
    try:
        import ctypes
        import signal as _signal

        PR_SET_PDEATHSIG = 1
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.prctl(PR_SET_PDEATHSIG, _signal.SIGTERM, 0, 0, 0)
    except Exception:  # noqa: BLE001 —— 加固失败不得影响正常启动
        pass

#: 工具名 → 产物类型。`make_pptx` → `pptx`；不在表内则回退到去掉 `make_` 前缀。
_TOOL_ARTIFACT_TYPES: dict[str, str] = {
    "make_pptx": "pptx",
    "make_docx": "docx",
    "make_xlsx": "xlsx",
    "make_chart": "chart",
    "make_svg": "chart",
    "slide_spec": "pptx",
}

# ---------------------------------------------------------------------------
# 存活实例登记（弱引用）—— 保证**解释器退出时不留孤儿引擎进程**
#
# 只用 `__del__` 不够：若对象在退出时仍被引用（如模块级单例），
# `__del__` 可能永不执行，引擎子进程就会变孤儿。故额外挂一个 atexit 兜底。
# ---------------------------------------------------------------------------

_LIVE: "weakref.WeakSet[NeedleRouter]" = weakref.WeakSet()


def _close_all_live() -> None:
    for r in list(_LIVE):
        try:
            r.close()
        except Exception:  # noqa: BLE001 —— 退出路径，任何异常都不得阻断
            pass


atexit.register(_close_all_live)


def _free_port() -> int:
    """向内核要一个当前空闲的端口。

    注意这是**探测**而非**预留**：探测与子进程 bind 之间存在 TOCTOU 窗口，
    故调用方必须容忍「启动失败 → 换端口重试」（见 `STARTUP_ATTEMPTS`）。
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


def _artifact_type_for(tool_name: str) -> str:
    """从工具名推导产物类型。"""
    if tool_name in _TOOL_ARTIFACT_TYPES:
        return _TOOL_ARTIFACT_TYPES[tool_name]
    if tool_name.startswith("make_"):
        return tool_name[len("make_") :]
    return tool_name


def _encode_payload(payload: dict[str, Any]) -> bytes:
    """把 payload 编成 UTF-8 字节，**强制不转义非 ASCII**。

    ⚠️ 这里是本模块最关键的一行防御。见模块 docstring 坑 2：
    引擎对 `\\uXXXX` 转义的中文会**静默给出高置信度的错误答案**。
    故这里不仅 `ensure_ascii=False`，还**自检**产出文本里不含 `\\uXXXX` 转义序列。

    自检失败时抛 `ValueError`（由 `route()` 捕获 → 弃权落回 LLM），
    把「静默错答」变成「响亮失败」。失败方向是安全的（宁可不问，不可错答）。

    ⚠️ 已知的**唯一**误报场景：用户请求正文里**字面**包含 `\\u` + 4 位十六进制
    （例如 Windows 路径 `C:\\uabcd`）。此时会弃权走 LLM —— 代价是少省一次调用，
    而不是错答，方向安全。
    """
    text = json.dumps(payload, ensure_ascii=False)
    data = text.encode("utf-8")
    if _ESCAPE_RE.search(data):
        raise ValueError(
            r"payload 含 \uXXXX 转义；Needle 引擎会静默给出高置信度错误答案，"
            "拒绝发送（见 needle_runtime 模块 docstring 坑 2）"
        )
    return data


class NeedleRouter:
    """基于引擎 HTTP 服务模式的 Needle 路由器。

    生命周期：**惰性启动**。构造时不做任何 I/O；首次 `route()` 或 `available()`
    时才拉起子进程。这样 `import` 本模块不会产生副作用，测试里可以自由构造成员。

    子进程的关闭发生在：`close()` / `with` 退出 / `__del__` / 解释器退出（atexit）。
    **四条路径都覆盖**，以满足「异常路径下也不留僵尸进程」。
    """

    def __init__(
        self,
        *,
        engine_path: str | os.PathLike[str] | None = None,
        model_path: str | os.PathLike[str] | None = None,
        tools_path: str | os.PathLike[str] | None = None,
        startup_timeout: float = DEFAULT_STARTUP_TIMEOUT,
        request_timeout: float = DEFAULT_REQUEST_TIMEOUT,
        enabled: bool | None = None,
    ) -> None:
        self.engine_path = Path(engine_path or DEFAULT_ENGINE_PATH)
        self.model_path = Path(model_path or DEFAULT_MODEL_PATH)
        self.tools_path = Path(tools_path or DEFAULT_TOOLS_PATH)
        self.startup_timeout = float(startup_timeout)
        self.request_timeout = float(request_timeout)
        #: 显式覆盖开关。None = 每次调用时读 `BONSAI_NEEDLE_DISABLE`（便于测试）。
        self._enabled_override = enabled

        self._proc: subprocess.Popen[bytes] | None = None
        self._port: int | None = None
        self._lock = threading.RLock()
        #: 启动已判定失败（引擎缺失/起不来/健康检查不过）→ 不再反复重试。
        self._start_failed = False
        #: 留痕：每次决策一条。plan §13.4 第 5 条。
        self.trace: list[dict[str, Any]] = []
        _LIVE.add(self)

    # -- 开关 ---------------------------------------------------------------

    def _is_enabled(self) -> bool:
        if self._enabled_override is not None:
            return bool(self._enabled_override)
        return needle_enabled()

    # -- 留痕 ---------------------------------------------------------------

    def _record(self, event: str, **fields: Any) -> None:
        entry = {"event": event, "ts": time.time(), **fields}
        self.trace.append(entry)
        if len(self.trace) > MAX_TRACE_ENTRIES:
            del self.trace[: len(self.trace) - MAX_TRACE_ENTRIES]

    @property
    def last_trace(self) -> dict[str, Any] | None:
        return self.trace[-1] if self.trace else None

    # -- 生命周期 -----------------------------------------------------------

    @property
    def pid(self) -> int | None:
        """当前子进程 PID；未启动或已退出则为 None。**供测试断言用。**"""
        proc = self._proc
        if proc is None:
            return None
        return proc.pid if proc.poll() is None else None

    @property
    def port(self) -> int | None:
        return self._port

    def available(self) -> bool:
        """引擎是否可用。**不抛异常**：任何问题一律 False。"""
        if not self._is_enabled():
            self._record("disabled", reason="BONSAI_NEEDLE_DISABLE")
            return False
        if self._start_failed:
            return False
        return self._ensure_started()

    def _ensure_started(self) -> bool:
        """确保子进程在跑且通过了健康检查。返回是否可用。**不抛异常**。"""
        with self._lock:
            proc = self._proc
            if proc is not None and proc.poll() is None:
                return True
            # 进程已死（或从未启动）→ 清掉残留再重来
            if proc is not None:
                self._record("engine_exited", returncode=proc.returncode)
                self._discard_proc()
            return self._spawn()

    def _spawn(self) -> bool:
        """拉起引擎并做健康检查。失败则记 `_start_failed` 并返回 False。"""
        missing = [
            str(p)
            for p in (self.engine_path, self.model_path, self.tools_path)
            if not p.exists()
        ]
        if missing:
            # 引擎/权重/schema 缺失 —— 「引擎不存在」路径。
            self._start_failed = True
            self._record("unavailable", reason="missing_resource", missing=missing)
            return False

        last_error = ""
        for attempt in range(1, STARTUP_ATTEMPTS + 1):
            port = _free_port()
            cmd = [
                str(self.engine_path),
                "--model", str(self.model_path),
                "--tools", str(self.tools_path),
                "--serve",
                "--port", str(port),
            ]
            proc: subprocess.Popen[bytes] | None = None
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    # 独立进程组：主进程被 Ctrl-C 打断时，子进程不会漏网。
                    # 已实测确认它**保留 PPID**（`/proc/<pid>/stat` 第 4 字段 == 父 PID），
                    # 故下面的 PR_SET_PDEATHSIG 与之配合有效。
                    start_new_session=True,
                    # ⚠️ 父进程被 SIGKILL 时 `__del__`/`atexit` 都不会跑，
                    #    只有内核级的 PDEATHSIG 能拦住孤儿（实测复现见 `_pdeathsig_setter`）。
                    preexec_fn=_pdeathsig_setter,
                )
            except OSError as exc:  # 无执行权限 / 动态库缺失 / ENOENT 竞态
                last_error = f"spawn failed: {exc}"
                self._record("startup_failed", attempt=attempt, error=last_error)
                continue

            if self._await_ready(proc, port):
                self._proc = proc
                self._port = port
                self._record("started", pid=proc.pid, port=port, attempt=attempt)
                return True

            # 启动失败：**必须先收尸**，否则每次重试留一个僵尸。
            last_error = (
                f"not ready within {self.startup_timeout}s "
                f"(rc={proc.poll()})"
            )
            self._record("startup_failed", attempt=attempt, error=last_error)
            _terminate(proc)

        self._start_failed = True
        self._record("unavailable", reason="startup_failed", error=last_error)
        return False

    def _await_ready(self, proc: subprocess.Popen[bytes], port: int) -> bool:
        """轮询等到「端口可连」且「真实 /complete 能返回合法 JSON」。"""
        deadline = time.monotonic() + self.startup_timeout
        connected = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return False  # 进程已经死了，不必再等
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    connected = True
                break
            except OSError:
                time.sleep(0.05)
        if not connected:
            return False

        # 健康检查 = 真跑一次推理并校验 JSON 契约。
        # 只测端口通是不够的：引擎可能起来了但模型加载失败、之后每问必挂。
        try:
            probe = self._post(
                "/complete",
                {"input": "hi"},
                port=port,
                timeout=min(self.startup_timeout, self.request_timeout),
            )
        except Exception:  # noqa: BLE001
            return False
        if not isinstance(probe, dict) or "function_calls" not in probe:
            return False
        try:
            self._post("/reset", {}, port=port, timeout=self.request_timeout)
        except Exception:  # noqa: BLE001 —— 清会话失败不该拦住可用性判定
            pass
        return True

    def close(self) -> None:
        """关闭子进程。幂等，**不抛异常**。"""
        with self._lock:
            proc = self._proc
            self._proc = None
            self._port = None
        if proc is not None:
            _terminate(proc)
            self._record("closed", pid=proc.pid, returncode=proc.returncode)

    def _discard_proc(self) -> None:
        proc = self._proc
        self._proc = None
        self._port = None
        if proc is not None:
            _terminate(proc)

    def __enter__(self) -> "NeedleRouter":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __del__(self) -> None:  # pragma: no cover —— 时机不确定，由测试间接覆盖
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass

    # -- HTTP ---------------------------------------------------------------

    def _post(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        port: int | None = None,
        timeout: float | None = None,
    ) -> Any:
        """POST 一个 JSON 到引擎。**会抛异常** —— 由调用方决定如何降级。"""
        target_port = port if port is not None else self._port
        if target_port is None:
            raise RuntimeError("engine not started")
        body = _encode_payload(payload)
        req = urllib.request.Request(
            f"http://127.0.0.1:{target_port}{path}",
            data=body,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        with urllib.request.urlopen(
            req, timeout=timeout if timeout is not None else self.request_timeout
        ) as resp:
            raw = resp.read()
        text = raw.decode("utf-8", errors="replace")
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"engine returned non-JSON: {text[:200]!r}") from exc

    # -- 契约实现 -----------------------------------------------------------

    def route(self, request: str, item: Any = None) -> RouteDecision:
        """给一条请求路由意见。**任何失败都返回弃权，绝不抛异常。**

        `item` 目前**不参与**推理：Needle 的工具 schema 只描述「用户说了什么」，
        把材料正文塞进去会污染这个 45M 模型的输入分布（实测它连中文 span 都刚
        勉强学会）。材料相关的判定属于门禁层，不属于路由层。

        返回的 `RouteDecision`：
          - `item_id`   = 工具名（如 `make_pptx`）
          - `artifact_type` = 由工具名推导（如 `pptx`）
          - `arguments` = 引擎给的参数**原样**
          - `ungrounded` = `validation.ungrounded` **原样透传，一个都不过滤**
          - `confidence` = 引擎置信度，**可能是 None，且不参与可信判定**
          - `source`    = `"needle"`；失败弃权时为 `"none"`（`RouteDecision()` 默认）
        """
        if not self.available():
            return RouteDecision()

        # ⚠️ **每次请求前必须 `/reset`**。引擎的 HTTP 服务把多次 `/complete`
        # 当作**同一段对话**累积（官方 help：`turns accumulate as one conversation`）。
        # 不做 reset 会导致**跨请求上下文污染**，实测：
        #
        #   顺序问「8页PPT 成本管控」→「12页PPT 安全生产」：
        #     不 reset → make_pptx{pages:12, topic:'成本管控'}   ← topic 是上一条的！
        #     有 reset → make_pptx{pages:12, topic:'安全生产'}   ✅
        #
        # 更糟的是它**不报错**，只是信心下降（conf 1.0 → 0.66），
        # 低置信度还能被 `is_trustworthy` 拦住，但 conf 仍高的污染案例也存在
        # （上例「生成一个20行的Excel表格」污染后 conf=0.9418 且被判可信）。
        # 路由层要的是「单次请求的无状态判定」，故 reset 是**正确性前提**，不是优化。
        t0 = time.monotonic()
        try:
            self._post("/reset", {})
        except Exception as exc:  # noqa: BLE001 —— 会话清不掉就别冒险问
            self._record(
                "reset_failed",
                error=f"{type(exc).__name__}: {exc}",
                elapsed_ms=round((time.monotonic() - t0) * 1000, 1),
            )
            return RouteDecision()

        try:
            resp = self._post("/complete", {"input": request})
        except Exception as exc:  # noqa: BLE001 —— 超时/连接断/非法 JSON 全在此
            self._record(
                "request_failed",
                error=f"{type(exc).__name__}: {exc}",
                elapsed_ms=round((time.monotonic() - t0) * 1000, 1),
            )
            return RouteDecision()

        elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
        return self._to_decision(resp, elapsed_ms=elapsed_ms)

    def _to_decision(self, resp: Any, *, elapsed_ms: float) -> RouteDecision:
        """把引擎 JSON 映射成 `RouteDecision`。**不抛异常。**"""
        if not isinstance(resp, dict):
            self._record("bad_response", reason="not a dict", elapsed_ms=elapsed_ms)
            return RouteDecision()

        if resp.get("success") is False or resp.get("error"):
            self._record(
                "engine_error",
                error=resp.get("error"),
                error_code=resp.get("error_code"),
                elapsed_ms=elapsed_ms,
            )
            return RouteDecision()

        validation = resp.get("validation")
        validation = validation if isinstance(validation, dict) else {}
        raw_ungrounded = validation.get("ungrounded")
        # **原样透传，不过滤、不去重、不裁剪**：这是喂给数字溯源门禁的原始证据。
        ungrounded = (
            tuple(str(u) for u in raw_ungrounded)
            if isinstance(raw_ungrounded, list)
            else ()
        )

        confidence = _as_float(resp.get("confidence"))
        reasoning = resp.get("reasoning") or ""
        reasoning = reasoning if isinstance(reasoning, str) else str(reasoning)

        calls = resp.get("function_calls")
        # ⚠️ `suppressed_calls` 是**引擎拦下的**调用（无据/低置信）→ 绝不返回。
        #    这里刻意只读 `function_calls`，且下面断言名字非空。
        if not isinstance(calls, list) or not calls:
            self._record(
                "no_opinion",
                suppressed=len(resp.get("suppressed_calls") or []),
                confidence=confidence,
                ungrounded=list(ungrounded),
                elapsed_ms=elapsed_ms,
            )
            # 引擎跑通了但没给出可执行调用 → 弃权（但保留 ungrounded 作证据）。
            return RouteDecision(
                reasoning=reasoning,
                ungrounded=ungrounded,
                confidence=confidence,
                source="needle",
            )

        first = calls[0]
        if not isinstance(first, dict):
            self._record("bad_response", reason="call not a dict", elapsed_ms=elapsed_ms)
            return RouteDecision()

        tool_name = first.get("name")
        if not isinstance(tool_name, str) or not tool_name:
            self._record("bad_response", reason="call has no name", elapsed_ms=elapsed_ms)
            return RouteDecision()

        args = first.get("arguments")
        args = dict(args) if isinstance(args, dict) else {}

        decision = RouteDecision(
            item_id=tool_name,
            artifact_type=_artifact_type_for(tool_name),
            arguments=args,
            reasoning=reasoning,
            ungrounded=ungrounded,
            confidence=confidence,
            source="needle",
        )
        self._record(
            "decision",
            tool=tool_name,
            artifact_type=decision.artifact_type,
            trustworthy=decision.is_trustworthy,
            confidence=confidence,
            ungrounded=list(ungrounded),
            suppressed=len(resp.get("suppressed_calls") or []),
            elapsed_ms=elapsed_ms,
        )
        return decision


def _as_float(value: Any) -> float | None:
    """宽松数值化。拿不准就返回 None（`None` 在契约里是合法且不致命的）。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _terminate(proc: subprocess.Popen[bytes]) -> None:
    """终止子进程（含进程组），**保证不留僵尸**。不抛异常。"""
    if proc.poll() is not None:
        proc.wait()  # 回收已退出进程的僵尸项
        return
    try:
        # 优先杀整个进程组（`start_new_session=True` 让 pgid == pid）。
        try:
            os.killpg(os.getpgid(proc.pid), 15)  # SIGTERM
        except (ProcessLookupError, PermissionError, OSError):
            proc.terminate()
        try:
            proc.wait(timeout=SHUTDOWN_GRACE_SECONDS)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(os.getpgid(proc.pid), 9)  # SIGKILL
        except (ProcessLookupError, PermissionError, OSError):
            proc.kill()
        try:
            proc.wait(timeout=SHUTDOWN_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            pass
    except Exception:  # noqa: BLE001 —— 收尸路径，任何异常都不得外溢
        pass


def get_needle_router(**kwargs: Any) -> NeedleRouter:
    """构造一个 `NeedleRouter`。

    **注意**：与 `router.get_router()` 不同，本函数**不**在禁用时改返回 `NullRouter` ——
    禁用语义由 `NeedleRouter` 自己处理（不启动子进程 + 一律弃权），
    这样调用方拿到的对象类型稳定，A/B 脚本可以统一按 `Router` 协议使用。
    """
    return NeedleRouter(**kwargs)
