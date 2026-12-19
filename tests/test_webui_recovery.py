"""进程重启后的残留状态恢复：残留的 running/queued 标成「已中断」。"""

from __future__ import annotations

from bonsai_office.webui.server import recover_stale_jobs
from bonsai_office.webui.store import JobStore


def test_stale_running_and_queued_are_marked_failed(tmp_path):
    store = JobStore(tmp_path / "jobs")
    running = store.create("A")
    queued = store.create("B")
    done = store.create("C")
    store.update(running["id"], status="running")
    store.update(queued["id"], status="queued")
    store.update(done["id"], status="delivered")
    (store.job_dir(running["id"]) / "ui" / "run.lock").write_text("1", encoding="utf-8")

    assert recover_stale_jobs(store) == 2
    for job_id in (running["id"], queued["id"]):
        meta = store.get(job_id)
        # ★语义修正（2026-11-14）：进程被掐断 ≠ 运行失败。
        #   `runtime_error` 的语义是「程序跑完但报错」（exit 3）；被 kill -9 时
        #   我们不知道它跑到哪了，界面要说「已中断」并可「重新运行」。
        assert meta["status"] == "interrupted"
        assert "重新运行" in (meta.get("error") or "")
    assert store.get(done["id"])["status"] == "delivered"
    # 锁文件被清掉，重新运行不会被自己拦住
    assert not (store.job_dir(running["id"]) / "ui" / "run.lock").exists()


def test_no_stale_jobs_is_noop(tmp_path):
    store = JobStore(tmp_path / "jobs")
    store.create("A")
    assert recover_stale_jobs(store) == 0
