"""中断与恢复：进程被 kill -9 后，重启不得把「跑到一半」显示成「已交付」。

## 为什么这条必须有测试

界面上的状态标签会直接决定用户敢不敢用产物。一个被 `kill -9` 掐死的作业，
磁盘上可能已经有半份 pptx —— 如果重启后显示「已交付」，用户会拿它去汇报。
这不是「显示问题」，是**产品在说谎**。

## 为什么是 `interrupted` 而不是 `runtime_error`

`runtime_error` 的语义是「程序跑完了但报错」（exit 3）。进程被掐断时我们
**不知道它跑到哪了**，把它归成「运行失败」会让用户以为产品崩了。两者在
界面上的处置也不同：中断可以「重新运行」，运行失败要先看错误。

恢复动作由 `recover_stale_jobs` 完成（server 启动时调用一次）—— 测试也走这个
真实入口，不假设「构造 JobStore 就会自动恢复」。
"""

from __future__ import annotations

from pathlib import Path

from bonsai_office.webui.server import recover_stale_jobs
from bonsai_office.webui.store import STATUS_INTERRUPTED, JobStore


def _running_job(store: JobStore) -> str:
    job_id = store.create("把材料做成汇报演示", expect=["pptx"], engine="fake")["id"]
    store.update(job_id, status="running", started_at="2026-11-14T00:00:00+00:00")
    return job_id


def test_running_job_becomes_interrupted_after_restart(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    first = JobStore(root)
    job_id = _running_job(first)

    # ← 等价于进程重启：新的 store 实例 + server 启动时的恢复动作
    second = JobStore(root)
    assert recover_stale_jobs(second) == 1
    job = second.get(job_id)
    assert job["status"] == STATUS_INTERRUPTED, job["status"]
    assert job["status"] != "delivered"
    assert job.get("finished_at"), "中断也必须记下时间，否则用户无法判断什么时候断的"
    assert "重新运行" in (job.get("error") or "")


def test_interrupted_job_does_not_claim_delivery(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    first = JobStore(root)
    job_id = _running_job(first)

    second = JobStore(root)
    recover_stale_jobs(second)
    job = second.get(job_id)
    assert not job.get("deliverable", False)
    # 中断不给「检查结果」，避免 0/0 被误读成「全过」
    checks = job.get("checks") or {}
    assert not (checks.get("pass") or 0), checks


def test_not_started_job_is_not_marked_interrupted(tmp_path: Path) -> None:
    """还没开跑的作业不该被标成中断 —— 它没丢任何工作。"""
    root = tmp_path / "jobs"
    job_id = JobStore(root).create("生成图表", expect=["chart"], engine="fake")["id"]
    second = JobStore(root)
    recover_stale_jobs(second)
    assert second.get(job_id)["status"] in {"created", "queued"}


def test_delivered_job_is_not_touched_by_restart(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    first = JobStore(root)
    job_id = first.create("生成图表", expect=["chart"], engine="fake")["id"]
    first.update(job_id, status="delivered", deliverable=True)
    second = JobStore(root)
    recover_stale_jobs(second)
    job = second.get(job_id)
    assert job["status"] == "delivered"
    assert job["deliverable"] is True


def test_interrupted_is_terminal_so_ui_stops_polling(tmp_path: Path) -> None:
    """终态集合必须包含 interrupted：否则前端 SSE 会永远重连。"""
    from bonsai_office.webui.store import TERMINAL_STATUSES

    assert STATUS_INTERRUPTED in TERMINAL_STATUSES
