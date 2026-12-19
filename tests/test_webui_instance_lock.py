"""单实例锁：同一作业目录不允许两个控制台同时跑。"""

from __future__ import annotations

import os
import subprocess
import sys

from bonsai_office.webui.server import acquire_home_lock


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def test_lock_acquired_then_released(tmp_path):
    root = tmp_path / "home"
    lock = acquire_home_lock(root)
    assert lock is not None and lock.is_file()
    assert lock.read_text(encoding="utf-8").strip() == str(os.getpid())
    lock.unlink()
    assert acquire_home_lock(root) is not None


def test_second_instance_is_refused_while_owner_alive(tmp_path):
    root = tmp_path / "home"
    assert acquire_home_lock(root) is not None
    # 同一 pid（即自己）仍存活 ⇒ 第二个实例必须被拒
    assert acquire_home_lock(root) is None


def test_stale_lock_from_dead_pid_is_taken_over(tmp_path):
    root = tmp_path / "home"
    root.mkdir(parents=True)
    (root / ".console.lock").write_text(str(_dead_pid()), encoding="utf-8")
    lock = acquire_home_lock(root)
    assert lock is not None
    assert lock.read_text(encoding="utf-8").strip() == str(os.getpid())


def test_cli_serve_refuses_when_home_busy(tmp_path, capsys):
    """端到端：拿不到锁时 serve() 必须 rc=3 且不静默启动。"""
    from bonsai_office.webui import server as server_mod

    root = tmp_path / "home"
    assert acquire_home_lock(root) is not None
    code = server_mod.serve(port=0, home=root)
    assert code == 3
    err = capsys.readouterr().err
    assert "已被另一个控制台进程占用" in err
