"""作业执行器：在后台跑一次 ``bonsai-office run``，并把过程转成事件流。

设计约束（刻意保守）：

* **不改生成链路**：执行器只调用 CLI 子进程，不 import 生成/门禁模块，
  因此 UI 的存在不会改变任何产物字节或判定；
* **单并发**：本地模型只有一份显存，作业排队串行执行；
* **事件只读**：日志来自 ``output/run.log``（CLI 的既有产物），
  不额外往 output/ 写任何文件；
* **可取消**：取消 = 终止子进程组，状态记为 ``cancelled``（不是失败）。

测试时可以用 ``command=`` 注入一个假的 CLI（见 ``tests/test_webui_runner.py``），
从而在没有 GPU / 模型的环境里验证状态机与事件流。
"""

from __future__ import annotations

import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Iterable

from bonsai_office.webui.store import (
    EXIT_TO_STATUS,
    STATUS_CANCELLED,
    STATUS_CREATED,
    STATUS_QUEUED,
    STATUS_REJECTED,
    STATUS_RUNTIME_ERROR,
    STATUS_RUNNING,
    JobStore,
    utc_now,
)

#: 默认子进程：已安装的 CLI（editable 安装或源码树）。
DEFAULT_COMMAND: tuple[str, ...] = (sys.executable, "-m", "bonsai_office.cli")

#: 日志轮询间隔（秒）。0.35 s 足够做出「实时」观感，又不会拖慢机器。
POLL_SECONDS = 0.35

#: run.log 里的阶段提示（用于前端把日志折叠成「agent 轨迹」）。
PHASE_HINTS: tuple[tuple[str, str], ...] = (
    ("工作目录", "read"),
    ("读取 request.txt", "read"),
    ("materials/ 只读快照", "materials"),
    ("类型来源", "plan"),
    ("清单拆解", "plan"),
    ("页数语义", "plan"),
    ("条目 ", "generate"),
    ("补一节", "repair"),
    ("定向补写", "repair"),
    ("结论：", "conclude"),
    ("本次运行已产出", "conclude"),
)

#: 这些文件是**内部输入附件/证据**，不是给人交付的产物。
#: 值与 CLI 的 ``_REPORT_FILENAMES`` 同源（quality-report.json / run.log / number-table.json）。
INTERNAL_FILENAMES: frozenset[str] = frozenset(
    {"quality-report.json", "run.log", "number-table.json"}
)

#: `清单拆解：3 条 (docx-01:docx, chart-01:chart)` —— 只认这一种固定写法。
_PLAN_RE = re.compile(r"清单拆解：(?P<count>\d+) 条\s*(?:\((?P<items>[^)]*)\))?")
#: `条目 docx-01（docx）→ status=done`
_ITEM_RE = re.compile(r"条目 (?P<name>\S+?)（(?P<kind>[a-z]+)）→ status=(?P<status>[a-z_]+)")


class EventLog:
    """单个作业的事件缓冲 + 订阅（SSE 用）。"""

    def __init__(self, job_id: str, max_events: int = 4000):
        self.job_id = job_id
        self.max_events = max_events
        self.events: list[dict[str, Any]] = []
        self._subscribers: set[queue.Queue] = set()
        self._lock = threading.Lock()
        self._seq = 0

    def publish(self, event_type: str, **fields: Any) -> dict[str, Any]:
        with self._lock:
            self._seq += 1
            event = {"seq": self._seq, "ts": utc_now(), "type": event_type}
            event.update(fields)
            self.events.append(event)
            if len(self.events) > self.max_events:
                del self.events[: len(self.events) - self.max_events]
            subscribers = list(self._subscribers)
        for subscriber in subscribers:
            try:
                subscriber.put_nowait(event)
            except queue.Full:  # pragma: no cover - 慢客户端直接丢事件，不阻塞作业
                pass
        return event

    def subscribe(self) -> queue.Queue:
        subscriber: queue.Queue = queue.Queue(maxsize=1000)
        with self._lock:
            self._subscribers.add(subscriber)
        return subscriber

    def unsubscribe(self, subscriber: queue.Queue) -> None:
        with self._lock:
            self._subscribers.discard(subscriber)

    def snapshot(self, since: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            return [event for event in self.events if event["seq"] > since]


class JobRunner:
    """串行执行作业；每 ``submit`` 一次排一个。"""

    def __init__(
        self,
        store: JobStore,
        *,
        command: Iterable[str] | None = None,
        cwd: Path | str | None = None,
        env: dict[str, str] | None = None,
    ):
        self.store = store
        self.command = list(command) if command else list(DEFAULT_COMMAND)
        self.cwd = str(cwd) if cwd else None
        self.env = dict(env or {})
        self._buses: dict[str, EventLog] = {}
        self._buses_lock = threading.Lock()
        self._jobs: queue.Queue[str] = queue.Queue()
        self._procs: dict[str, subprocess.Popen] = {}
        self._cancel_requested: set[str] = set()
        self._worker = threading.Thread(target=self._loop, name="bonsai-ui-worker", daemon=True)
        self._worker.start()

    # ------------------------------------------------------------------ 事件
    def bus(self, job_id: str) -> EventLog:
        with self._buses_lock:
            bus = self._buses.get(job_id)
            if bus is None:
                bus = EventLog(job_id)
                self._buses[job_id] = bus
            return bus

    # ------------------------------------------------------------------ 提交
    def submit(self, job_id: str) -> dict[str, Any]:
        meta = self.store.update(job_id, status=STATUS_QUEUED, cancelled=False, error=None)
        self.bus(job_id).publish("status", status=STATUS_QUEUED, label="排队中")
        self._jobs.put(job_id)
        return meta

    def cancel(self, job_id: str) -> bool:
        self._cancel_requested.add(job_id)
        proc = self._procs.get(job_id)
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                proc.terminate()
            return True
        # 还没开跑（草稿/排队）：直接标记取消（执行线程会跳过）
        meta = self.store.get(job_id)
        if meta.get("status") in {STATUS_QUEUED, STATUS_CREATED}:
            self._finish(job_id, STATUS_CANCELLED, None, "已取消")
            return True
        return False

    def is_busy(self) -> bool:
        return any(proc.poll() is None for proc in self._procs.values())

    # ------------------------------------------------------------------ 执行
    def _loop(self) -> None:  # pragma: no cover - 线程循环
        while True:
            job_id = self._jobs.get()
            try:
                self._run_one(job_id)
            except Exception as error:  # noqa: BLE001 - 任何异常都要落到作业状态里
                try:
                    self._finish(job_id, STATUS_RUNTIME_ERROR, None, f"执行器异常：{error!r}")
                except Exception:
                    pass
            finally:
                self._jobs.task_done()

    def _run_one(self, job_id: str) -> None:
        meta = self.store.get(job_id)
        if job_id in self._cancel_requested or meta.get("status") == STATUS_CANCELLED:
            self._finish(job_id, STATUS_CANCELLED, None, "已取消")
            return

        workdir = self.store.job_dir(job_id)
        bus = self.bus(job_id)
        started = time.monotonic()
        self.store.update(job_id, status=STATUS_RUNNING, started_at=utc_now())
        bus.publish("status", status=STATUS_RUNNING, label="生成中")

        ui_dir = workdir / "ui"
        ui_dir.mkdir(exist_ok=True)
        # 双保险：即使作业目录被两个实例共享，同一个作业也只会被执行一次
        run_lock = ui_dir / "run.lock"
        try:
            guard = os.open(run_lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            self._finish(job_id, STATUS_RUNTIME_ERROR, None, "该作业已在另一个控制台实例中运行")
            return
        else:
            os.close(guard)
        stdout_path = ui_dir / "stdout.log"
        stderr_path = ui_dir / "stderr.log"
        env = os.environ.copy()
        env.update(self.env)
        engine = (meta.get("engine") or "").strip()
        if engine:
            env["BONSAI_ENGINE_KEY"] = engine
        # 让子进程的输出即时落盘（Python 默认块缓冲）
        env.setdefault("PYTHONUNBUFFERED", "1")

        command = self.command + ["run", "--workdir", str(workdir)]
        with open(stdout_path, "wb") as stdout_file, open(stderr_path, "wb") as stderr_file:
            proc = subprocess.Popen(
                command,
                cwd=self.cwd,
                env=env,
                stdout=stdout_file,
                stderr=stderr_file,
                start_new_session=True,
            )
            self._procs[job_id] = proc
            bus.publish("log", text=f"$ {' '.join(command)}")
            offset = 0
            while proc.poll() is None:
                offset = self._tail_run_log(workdir, offset, bus)
                time.sleep(POLL_SECONDS)
            offset = self._tail_run_log(workdir, offset, bus)
            exit_code = proc.returncode
        self._procs.pop(job_id, None)

        seconds = round(time.monotonic() - started, 1)
        if job_id in self._cancel_requested:
            self._finish(job_id, STATUS_CANCELLED, exit_code, "已取消", seconds=seconds)
            return

        report = self._read_report(workdir)
        status = EXIT_TO_STATUS.get(exit_code, STATUS_RUNTIME_ERROR)
        error = None
        if exit_code in (2, 3):
            error = self._stderr_tail(stderr_path) or None
        if report is not None:
            deliverable = bool(report.get("deliverable"))
            if exit_code == 0 and not deliverable:  # 防御：退出码与报告不一致时以报告为准并留痕
                status = STATUS_REJECTED
            checks = _count_checks(report)
            artifacts = _artifact_entries(workdir, report)
            known = {"docx", "pptx", "xlsx", "chart"}
            kinds = sorted(
                {
                    item.get("kind")
                    for item in artifacts
                    if item.get("kind") in known and not item.get("internal")
                }
            )
            bus.publish(
                "report",
                report=_report_brief(report),
                artifacts=artifacts,
                deliverable=deliverable,
            )
            self.store.update(
                job_id,
                status=status,
                exit_code=exit_code,
                deliverable=deliverable,
                artifact_count=len([item for item in artifacts if not item.get("internal")]),
                kinds=kinds,
                checks=checks,
                seconds=seconds,
                finished_at=utc_now(),
                error=error,
            )
        else:
            self.store.update(
                job_id,
                status=status,
                exit_code=exit_code,
                deliverable=False,
                artifact_count=0,
                seconds=seconds,
                finished_at=utc_now(),
                error=error,
            )
        bus.publish(
            "status",
            status=status,
            label=status,
            exit_code=exit_code,
            seconds=seconds,
            deliverable=bool(report.get("deliverable")) if report else False,
        )

    def _finish(
        self,
        job_id: str,
        status: str,
        exit_code: int | None,
        reason: str,
        *,
        seconds: float | None = None,
    ) -> None:
        try:
            (self.store.job_dir(job_id) / "ui" / "run.lock").unlink()
        except OSError:
            pass
        self.store.update(
            job_id,
            status=status,
            exit_code=exit_code,
            finished_at=utc_now(),
            error=None if status == STATUS_CANCELLED else reason,
            seconds=seconds,
        )
        self.bus(job_id).publish("status", status=status, exit_code=exit_code, message=reason)

    # ------------------------------------------------------------------ 工具
    def _tail_run_log(self, workdir: Path, offset: int, bus: EventLog) -> int:
        """从上次偏移继续读 ``output/run.log``，按**字节**推进（防多字节截断）。"""
        path = workdir / "output" / "run.log"
        if not path.is_file():
            return offset
        try:
            size = path.stat().st_size
            if size <= offset:
                return offset
            with open(path, "rb") as handle:
                handle.seek(offset)
                chunk = handle.read(size - offset)
            last_newline = chunk.rfind(b"\n")
            if last_newline < 0:
                return offset
            for raw in chunk[:last_newline].split(b"\n"):
                line = raw.decode("utf-8", errors="replace").strip()
                if line:
                    _publish_line(bus, line)
            return offset + last_newline + 1
        except OSError:
            return offset

    def _read_report(self, workdir: Path) -> dict[str, Any] | None:
        path = workdir / "output" / "quality-report.json"
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    @staticmethod
    def _stderr_tail(path: Path, limit: int = 1200) -> str:
        try:
            text = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return ""
        return text[-limit:]


def _phase_of(line: str) -> str | None:
    for needle, phase in PHASE_HINTS:
        if needle in line:
            return phase
    return None


def _publish_line(bus: "EventLog", line: str) -> None:
    """把一行 run.log 转成事件：日志本体 + 可选的**结构化**进度事件。"""
    phase = _phase_of(line)
    plan = _PLAN_RE.search(line)
    if plan:
        raw_items = plan.group("items") or ""
        items = []
        for chunk in raw_items.split(","):
            chunk = chunk.strip()
            if not chunk or ":" not in chunk:
                continue
            name, _, kind = chunk.partition(":")
            items.append({"name": name.strip(), "kind": kind.strip()})
        bus.publish("plan", count=int(plan.group("count")), items=items, text=line, phase=phase)
        return
    item = _ITEM_RE.search(line)
    if item:
        bus.publish(
            "item",
            name=item.group("name"),
            kind=item.group("kind"),
            status=item.group("status"),
            text=line,
            phase=phase,
        )
        return
    bus.publish("log", text=line, phase=phase)


def _count_checks(report: dict[str, Any]) -> dict[str, int]:
    counts = {"pass": 0, "fail": 0, "not_checked": 0}
    for artifact in report.get("artifacts") or []:
        for check in artifact.get("checks") or []:
            status = str(check.get("status") or "").lower()
            if status in counts:
                counts[status] += 1
    return counts


def _artifact_entries(workdir: Path, report: dict[str, Any]) -> list[dict[str, Any]]:
    """报告里的产物 + output/ 下未入报告的辅助文件。"""
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for artifact in report.get("artifacts") or []:
        raw_path = str(artifact.get("path") or "")
        relative = raw_path[7:] if raw_path.startswith("output/") else raw_path
        full = workdir / "output" / relative
        if not full.is_file():
            continue
        seen.add(relative)
        checks = artifact.get("checks") or []
        entries.append(
            {
                "name": full.name,
                "relative": relative,
                "kind": artifact.get("kind") or full.suffix.lstrip("."),
                "bytes": full.stat().st_size,
                "sha256": artifact.get("sha256"),
                "deliverable": artifact.get("deliverable"),
                "checks": checks,
                "previewable": _previewable(full),
                "internal": full.name in INTERNAL_FILENAMES,
            }
        )
    output_dir = workdir / "output"
    for path in sorted(output_dir.glob("*")):
        if not path.is_file():
            continue
        relative = path.name
        if relative in seen or relative in {"quality-report.json", "run.log"}:
            continue
        entries.append(
            {
                "name": path.name,
                "relative": relative,
                "kind": path.suffix.lstrip(".") or "file",
                "bytes": path.stat().st_size,
                "sha256": None,
                "deliverable": None,
                "checks": [],
                "previewable": _previewable(path),
                "internal": path.name in INTERNAL_FILENAMES,
            }
        )
    return entries


def _previewable(path: Path) -> bool:
    return path.suffix.lower() in {".svg", ".png", ".jpg", ".jpeg", ".gif", ".pdf", ".docx", ".pptx", ".xlsx"}


def _report_brief(report: dict[str, Any]) -> dict[str, Any]:
    """给前端的最小报告（完整报告走 /report 接口）。"""
    return {
        "version": report.get("version"),
        "deliverable": report.get("deliverable"),
        "started_at": report.get("started_at"),
        "finished_at": report.get("finished_at"),
        "rejections": report.get("rejections") or [],
        "artifacts": [
            {
                "name": ((item.get("path") or "").split("/")[-1]),
                "kind": item.get("kind"),
                "deliverable": item.get("deliverable"),
                "checks": [
                    {
                        "name": check.get("name"),
                        "status": check.get("status"),
                        "detail": check.get("detail"),
                    }
                    for check in item.get("checks") or []
                ],
            }
            for item in report.get("artifacts") or []
        ],
    }


__all__ = ["DEFAULT_COMMAND", "EventLog", "JobRunner", "PHASE_HINTS"]
