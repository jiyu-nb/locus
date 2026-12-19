"""恢复时**先看磁盘上的报告**：有报告就按报告落状态，不许把已完成的说成中断。

## 现场（真实，job 20261114-024725）

作业被 `kill -9` 掐断，但 CLI 其实已经把门禁跑完、写出了
`output/quality-report.json`（deliverable=false，占位符残留）。旧恢复逻辑
不看磁盘，一律标 `interrupted` ⇒ 界面同时显示「已中断」和「为什么没有交付：
占位符残留」，自相矛盾。
"""

from __future__ import annotations

import json
from pathlib import Path

from bonsai_office.webui.server import recover_stale_jobs
from bonsai_office.webui.store import STATUS_DELIVERED, STATUS_INTERRUPTED, STATUS_REJECTED, JobStore


def _report(deliverable: bool) -> dict:
    return {
        "version": "1.1.0",
        "started_at": "2026-11-14T00:00:00+00:00",
        "finished_at": "2026-11-14T00:00:30+00:00",
        "deliverable": deliverable,
        "artifacts": [
            {
                "checklist_item_id": "pptx-01",
                "kind": "pptx",
                "path": "output/pptx-01.pptx",
                "deliverable": deliverable,
                "checks": [
                    {"name": "placeholder_text", "status": "fail" if not deliverable else "pass"},
                    {"name": "render_readback", "status": "pass"},
                    {"name": "arithmetic", "status": "not_checked"},
                ],
            }
        ],
        "rejections": [] if deliverable else [{"check": "placeholder_text", "reason": "命中占位文本"}],
    }


def _job_with_report(root: Path, deliverable: bool) -> str:
    store = JobStore(root / "jobs")
    job_id = store.create("把材料做成汇报演示", expect=["pptx"], engine="fake")["id"]
    store.update(job_id, status="running")
    out = store.job_dir(job_id) / "output"
    out.mkdir(parents=True, exist_ok=True)
    (out / "quality-report.json").write_text(
        json.dumps(_report(deliverable), ensure_ascii=False), encoding="utf-8"
    )
    return job_id


def test_finished_rejected_job_recovers_as_rejected(tmp_path: Path) -> None:
    job_id = _job_with_report(tmp_path, deliverable=False)
    store = JobStore(tmp_path / "jobs")
    assert recover_stale_jobs(store) == 1
    job = store.get(job_id)
    assert job["status"] == STATUS_REJECTED, job["status"]
    assert job["deliverable"] is False
    assert job["exit_code"] == 1
    assert job["checks"] == {"pass": 2, "fail": 1, "not_checked": 0} or job["checks"]["fail"] >= 1
    assert job["artifact_count"] == 1


def test_finished_delivered_job_recovers_as_delivered(tmp_path: Path) -> None:
    job_id = _job_with_report(tmp_path, deliverable=True)
    store = JobStore(tmp_path / "jobs")
    recover_stale_jobs(store)
    job = store.get(job_id)
    assert job["status"] == STATUS_DELIVERED
    assert job["deliverable"] is True
    assert job["exit_code"] == 0


def test_no_report_still_marks_interrupted(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    store = JobStore(root)
    job_id = store.create("把材料做成汇报演示", expect=["pptx"], engine="fake")["id"]
    store.update(job_id, status="running")
    recover_stale_jobs(store)
    assert store.get(job_id)["status"] == STATUS_INTERRUPTED


def test_broken_report_does_not_crash_recovery(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    store = JobStore(root)
    job_id = store.create("把材料做成汇报演示", expect=["pptx"], engine="fake")["id"]
    store.update(job_id, status="running")
    out = store.job_dir(job_id) / "output"
    out.mkdir(parents=True, exist_ok=True)
    (out / "quality-report.json").write_text("{ 这不是 JSON", encoding="utf-8")
    recover_stale_jobs(store)
    assert store.get(job_id)["status"] == STATUS_INTERRUPTED
