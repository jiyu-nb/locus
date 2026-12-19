"""Agent 控制台 · 事件流、状态机与撤销（用假 CLI，不需要模型）。"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

from bonsai_office.webui.runner import JobRunner
from bonsai_office.webui.store import JobStore

FAKE_CLI = '''\
import json, os, sys
from pathlib import Path

args = sys.argv[sys.argv.index("run") + 1:]
workdir = Path(args[args.index("--workdir") + 1])
mode = os.environ.get("FAKE_MODE", "ok")
out = workdir / "output"
out.mkdir(exist_ok=True)
(out / "run.log").write_text(
    "[00:00:00] 工作目录 " + str(workdir) + "\\n"
    "[00:00:00] materials/ 只读快照：1 个文件（FR-027）\\n"
    "[00:00:01] 清单拆解：1 条 (docx-01:docx)\\n"
    "[00:00:01] 条目 docx-01（docx）→ status=done\\n"
    "[00:00:02] 结论：全部 1 条通过门禁，deliverable=true → 退出码 0\\n",
    encoding="utf-8",
)
(out / "docx-01.docx").write_bytes(b"PK\\x03\\x04fake-docx")
deliverable = mode != "reject"
report = {
    "version": "1.1.0",
    "workdir": str(workdir),
    "started_at": "2026-01-01T00:00:00+00:00",
    "finished_at": "2026-01-01T00:00:02+00:00",
    "deliverable": deliverable,
    "artifacts": [
        {
            "checklist_item_id": "docx-01",
            "kind": "docx",
            "path": "output/docx-01.docx",
            "sha256": "0" * 64,
            "deliverable": deliverable,
            "checks": [{"name": "placeholder_text", "status": "pass", "detail": "ok"}],
        }
    ],
}
if mode == "reject":
    report["rejections"] = [{"artifact_path": "output/docx-01.docx", "check": "content_amount", "reason": "内容不足"}]
(out / "quality-report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
if mode == "crash":
    sys.stderr.write("运行时错误：模型不可用\\n")
    sys.exit(3)
if mode == "reject":
    sys.exit(1)
sys.exit(0)
'''


def make_runner(tmp_path: Path, monkeypatch, mode: str) -> tuple[JobStore, JobRunner, Path]:
    store = JobStore(tmp_path / "jobs")
    cli = tmp_path / "fake_cli.py"
    cli.write_text(FAKE_CLI, encoding="utf-8")
    monkeypatch.setenv("FAKE_MODE", mode)
    runner = JobRunner(store, command=[sys.executable, str(cli)], cwd=tmp_path)
    return store, runner, cli


def wait_terminal(store: JobStore, job_id: str, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        meta = store.get(job_id)
        if meta["status"] in {"delivered", "rejected", "runtime_error", "input_error", "cancelled"}:
            return meta
        time.sleep(0.1)
    raise AssertionError(f"作业未在 {timeout}s 内结束：{store.get(job_id)}")


def test_delivered_job_and_events(tmp_path, monkeypatch):
    store, runner, _ = make_runner(tmp_path, monkeypatch, "ok")
    job = store.create("写一份报告", expect=["docx"])
    runner.submit(job["id"])
    meta = wait_terminal(store, job["id"])
    assert meta["status"] == "delivered"
    assert meta["exit_code"] == 0
    assert meta["deliverable"] is True
    assert meta["artifact_count"] == 1
    assert meta["kinds"] == ["docx"]
    assert meta["checks"]["pass"] == 1

    events = runner.bus(job["id"]).snapshot()
    types = [event["type"] for event in events]
    assert "status" in types and "report" in types
    # 清单拆解 → 结构化 plan 事件（前端据此画「任务清单」）
    plans = [event for event in events if event["type"] == "plan"]
    assert plans and plans[0]["count"] == 1
    assert plans[0]["items"] == [{"name": "docx-01", "kind": "docx"}]
    # 条目完成 → 结构化 item 事件（前端据此更新每个产物的状态）
    items = [event for event in events if event["type"] == "item"]
    assert items and items[-1]["name"] == "docx-01" and items[-1]["status"] == "done"
    logs = [event for event in events if event["type"] == "log"]
    assert any("materials/ 只读快照" in event["text"] for event in logs)
    assert any("结论" in event["text"] for event in logs)
    assert any(event.get("phase") == "read" for event in logs)


def test_rejected_job_keeps_artifact(tmp_path, monkeypatch):
    store, runner, _ = make_runner(tmp_path, monkeypatch, "reject")
    job = store.create("写一份报告", expect=["docx"])
    runner.submit(job["id"])
    meta = wait_terminal(store, job["id"])
    assert meta["status"] == "rejected"
    assert meta["exit_code"] == 1
    assert meta["deliverable"] is False
    assert meta["artifact_count"] == 1


def test_runtime_error_records_stderr(tmp_path, monkeypatch):
    store, runner, _ = make_runner(tmp_path, monkeypatch, "crash")
    job = store.create("写一份报告", expect=["docx"])
    runner.submit(job["id"])
    meta = wait_terminal(store, job["id"])
    assert meta["status"] == "runtime_error"
    assert meta["exit_code"] == 3
    assert "模型不可用" in (meta.get("error") or "")


def test_subscribers_receive_events(tmp_path, monkeypatch):
    store, runner, _ = make_runner(tmp_path, monkeypatch, "ok")
    job = store.create("写一份报告", expect=["docx"])
    bus = runner.bus(job["id"])
    subscriber = bus.subscribe()
    runner.submit(job["id"])
    wait_terminal(store, job["id"])
    received = []
    while True:
        try:
            received.append(subscriber.get_nowait())
        except Exception:
            break
    bus.unsubscribe(subscriber)
    assert any(event["type"] == "status" for event in received)
    assert any(event["type"] == "log" for event in received)
