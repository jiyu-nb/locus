"""常驻推理后端：把「每次 spawn 一个 `llama-cli`」换成「一个常驻 `llama-server` + 运行时 LoRA 切换」。

## 为什么要有这个模块

`runtime.EngineSpec` 是**子进程**模型：每次生成都要
`spawn llama-cli → 加载 5GB 权重 → 生成 → 退出`。实测加载一次约 2–3 秒，
在**按类型路由**的场景下，每个请求还要换一次适配器 ⇒ 子进程模型下
"换适配器"等于"换一个模型文件"，代价是整次加载。

`llama-server` 支持：

- **模型常驻**（加载一次，之后每个请求只做 prefill + decode）
- **多 LoRA 同时载入 + 运行时按请求切换**（`POST /lora-adapters` 改 scale）
- 实测切换 **0.3–0.6 ms**（见 `decisions.md` R-391）

⇒ 单进程、单份权重、亚毫秒切换。这就是路由的正确实现方式。

## 关键设计：只替换"怎么调引擎"，不重写解码逻辑

`generate_model_output` 里那套**契约校验 / 数字槽位校验 / 失败重试 1 次**
是产品资产，绝不能因为换引擎而重写一遍（重写必然漂移）。
所以本模块只提供：

1. `HttpEngineSpec` —— 一个**形状兼容** `EngineSpec` 的登记项（`engine_path`/`model_path` 有值，供日志与断言用）
2. `generate_via_http()` —— 发一次 HTTP 请求，返回 `(正文, tps)`
3. `ROUTER` / `spec_for_kind()` —— **按产物类型选适配器**

`runtime.generate_model_output` 在调用引擎处**只加一个分支**：
`isinstance(resolved, HttpEngineSpec)` 时走 HTTP，否则走原来的子进程。
其余全部逻辑（提示词渲染、文法编译、契约校验、重试、tps 解析）**一行不改**。

## 路由依据必须是"请求 + 规划"，不能是"生成结果"

`spec_for_kind(kind)` 的 `kind` 只能来自 `planner.plan(request)` 的清单条目。
**不许**先让基座生成、看到内容像图再换适配器 —— 那是"看答案挑模型"，
在真实在线场景里做不到（生成已经发生，无法回退）。
本模块不提供任何"按生成结果选模型"的入口，是**故意的**。
"""

from __future__ import annotations

import json
import hashlib
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "HttpEngineSpec",
    "ResidentClient",
    "ROUTER",
    "spec_for_kind",
    "routing_table",
]

#: 产物类型 → 适配器 id（`None` 表示用基座，即把所有适配器 scale 归零）。
#:
#: ★为什么 chart 用专项、其余用基座：这是**已测出来的**事实，不是先验偏好 ——
#: B1（chart 专项）chart 可构建 109/110，而 docx/pptx/xlsx 在 B1 上明显更差
#: （92.0%/71.0%/50.0% vs 基座 98.0%/80.6%/100%）。见 decisions.md R-375/R-376。
#:
#: ⚠️ **B1 是 FP16 LoRA 产物，且训练时未开 `--production-prompt`**（R-385/R-386）。
#: 用它验证"接线"可以，但**不能**把它当成"量化基座上训练出来的专项适配器"。
ROUTER: dict[str, int | None] = {
    "chart": 0,
    "docx": None,
    "pptx": None,
    "xlsx": None,
}


def routing_table() -> dict[str, str]:
    """给人看的路由表（`None` → "base"）。"""
    return {k: ("base" if v is None else f"lora#{v}") for k, v in ROUTER.items()}


@dataclass(frozen=True)
class HttpEngineSpec:
    """一个常驻 HTTP 引擎项。字段名与 `EngineSpec` 对齐，便于日志/断言复用。"""

    key: str
    base_url: str
    lora_id: int | None = None
    note: str = ""
    #: 仅用于日志/断言的"伪路径"，不代表真实文件。
    engine_relpath: str = field(default="", compare=False)
    model_filename: str = field(default="", compare=False)

    @property
    def engine_path(self) -> Path:
        """形状兼容 `EngineSpec.engine_path`。真实含义是 HTTP 端点。"""
        return Path(self.base_url.replace("http://", "http_"))

    @property
    def model_path(self) -> Path:
        """形状兼容 `EngineSpec.model_path`。"""
        return Path(self.base_url)

    def missing(self) -> list[str]:
        """形状兼容 `EngineSpec.missing()`：HTTP 端点无法预检文件，永远返回空。"""
        return []


class ResidentError(RuntimeError):
    """常驻服务不可用（连不上 / 超时 / 非 200）。"""


class ResidentClient:
    """常驻 `llama-server` 的 HTTP 客户端。

    ## 为什么在客户端里记住"当前 scale"
    切换 LoRA 是**进程级状态**。如果每个请求都无脑 POST 一次，
    在 chart/docx 交替的批量里会来回切换；虽然单次只要 0.3ms，
    但**无谓的切换会让"同一请求的可复现性"依赖请求顺序**（隐患）。
    这里只在目标状态与当前不同时才发请求，并统计真实切换次数，
    让"路由是否频繁抖动"可观测。
    """

    def __init__(self, base_url: str, *, timeout: float = 600.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._current: dict[int, float] = {}
        self.switch_count = 0
        self.switch_ms_total = 0.0

    # ---- 基础 HTTP ----
    def _call(self, path: str, payload: dict | list | None = None,
              *, method: str | None = None, timeout: float | None = None) -> object:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            self.base_url + path, data=data,
            method=method or ("POST" if data is not None else "GET"),
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8")[:300]
            except Exception:  # noqa: BLE001
                pass
            raise ResidentError(
                f"常驻服务 {self.base_url}{path} 返回 HTTP {exc.code}：{body}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise ResidentError(
                f"连不上常驻服务 {self.base_url}{path}：{type(exc).__name__}: {exc}"
                "（服务没起？端口不对？）") from exc
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ResidentError(f"{path} 返回的不是 JSON：{raw[:200]}") from exc

    def healthy(self) -> bool:
        try:
            self._call("/health", timeout=5.0)
            return True
        except ResidentError:
            return False

    def adapters(self) -> list[dict]:
        out = self._call("/lora-adapters")
        return list(out) if isinstance(out, list) else []

    # ---- LoRA 切换 ----
    def set_lora(self, lora_id: int | None) -> tuple[float, dict[int, float]]:
        """把指定适配器 scale 设为 1、其余归零。返回 `(耗时毫秒, 生效后的 scale 表)`。

        `lora_id is None` ⇒ 全部归零（走基座）。

        ## ★为什么必须**读回**验证，而不是"POST 成功就算生效"
        本轮实测（R-393）出现过一次"切换次数报 0"的假象：调用方自己的
        `ResidentClient` 与 `runtime` 内部缓存的那个**不是同一个对象**，
        于是"报告里的切换数"根本不含真实切换。这说明**状态断言不能靠记账，
        必须读回真实状态**。这里 POST 之后再 GET 一次 `/lora-adapters`，
        确认 scale 真的落到了目标值；不一致就抛 —— 宁可失败，
        也不要"以为切了、其实还是上一个适配器"这种静默串味
        （在按类型路由里，串味的后果是 chart 请求用 docx 的适配器，
        成绩看起来只是"略降"，极难查）。
        """
        ads = self.adapters()
        if not ads:
            if lora_id is None:
                return 0.0, {}
            raise ResidentError(
                "服务没有加载任何 LoRA，但路由要求 lora#"
                f"{lora_id} —— 启动时漏了 `--lora`？")
        loaded = {int(a["id"]) for a in ads}
        if lora_id is not None and lora_id not in loaded:
            raise ResidentError(f"适配器 #{lora_id} 未加载；可用编号：{sorted(loaded)}")
        target = {int(a["id"]): (1.0 if lora_id is not None and int(a["id"]) == lora_id
                                 else 0.0) for a in ads}
        current = {int(a["id"]): float(a.get("scale", 0.0)) for a in ads}
        if current == target:
            self._current = dict(current)
            return 0.0, dict(current)
        started = time.time()
        self._call("/lora-adapters",
                   [{"id": i, "scale": s} for i, s in sorted(target.items())])
        applied = {int(a["id"]): float(a.get("scale", 0.0)) for a in self.adapters()}
        elapsed_ms = (time.time() - started) * 1000.0
        wrong = {i: (s, applied.get(i)) for i, s in target.items()
                 if abs(applied.get(i, -1.0) - s) > 1e-6}
        if wrong:
            raise ResidentError(
                f"LoRA 切换**没有真正生效**：要求 {target}，读回 {applied}"
                f"（不一致项 {wrong}）。拒绝继续 —— 否则会用错适配器生成。")
        self._current = dict(target)
        self.switch_count += 1
        self.switch_ms_total += elapsed_ms
        return elapsed_ms, dict(target)

    # ---- 生成 ----
    def generate_for_adapter(self, lora_id: int | None, prompt: str, **kwargs):
        """Serialize adapter selection and generation among local clients.

        All clients of a server must use this method; direct HTTP clients do
        not participate in the lock. A file lock also protects separate local
        processes; the server address must use one canonical URL.
        """
        from filelock import FileLock

        parsed = urllib.parse.urlsplit(self.base_url)
        host = (parsed.hostname or "").lower()
        if host in {"localhost", "::1"}:
            host = "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        identity = f"{parsed.scheme.lower()}://{host}:{port}{parsed.path.rstrip('/')}"
        key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        lock_path = Path(tempfile.gettempdir()) / f"bonsai-resident-{key}.lock"
        with FileLock(str(lock_path), timeout=self.timeout):
            switch_ms, applied = self.set_lora(lora_id)
            result = self.generate(prompt, **kwargs)
            return result, switch_ms, applied

    def generate(self, prompt: str, *, n_predict: int, seed: int = 42,
                 grammar: str | None = None, repeat_penalty: float | None = None,
                 timeout: float | None = None) -> dict:
        """发一次补全请求，返回 `{text, tps, n_prompt, n_pred, stop, wall}`。"""
        payload: dict = {
            "prompt": prompt,
            "n_predict": int(n_predict),
            "temperature": 0.0,          # 贪心，与 CLI 的 `--temp 0` 同义
            "top_k": 1,
            "seed": int(seed),
            "cache_prompt": False,       # 强制真实 prefill，避免缓存掩盖性能
            "stream": False,
        }
        if grammar:
            payload["grammar"] = grammar
        if repeat_penalty is not None and repeat_penalty != 1.0:
            payload["repeat_penalty"] = float(repeat_penalty)
        started = time.time()
        raw = self._call("/completion", payload, timeout=timeout)
        wall = time.time() - started
        if not isinstance(raw, dict):
            raise ResidentError(f"/completion 返回非对象：{str(raw)[:200]}")
        timings = raw.get("timings") or {}
        return {
            "text": raw.get("content") or "",
            "tps": timings.get("predicted_per_second"),
            "n_prompt": timings.get("prompt_n"),
            "n_pred": timings.get("predicted_n"),
            "stop": raw.get("stop_type") or raw.get("stop_reason"),
            "truncated": raw.get("truncated"),
            "wall": wall,
        }


def spec_for_kind(kind: str, *, base_url: str, note: str = "") -> HttpEngineSpec:
    """按产物类型取引擎项。**路由的唯一入口。**

    `kind` 必须来自规划结果（`planner.plan(request).checklist.items[*].artifact_type`）。
    未知类型 ⇒ 抛 `KeyError`（fail-closed，不静默退回基座 ——
    静默退回会让"路由表漏了一项"变成"成绩莫名下降"这种极难查的现象）。
    """
    if kind not in ROUTER:
        raise KeyError(
            f"路由表没有 {kind!r}；已知类型 {sorted(ROUTER)}。"
            "fail-closed：不静默退回基座")
    lora = ROUTER[kind]
    return HttpEngineSpec(
        key=f"resident-{kind}-{'base' if lora is None else f'lora{lora}'}",
        base_url=base_url, lora_id=lora,
        note=note or f"{kind} → {'基座' if lora is None else f'适配器 #{lora}'}")
