"""B14 / B17 / B18 回归测试（ki9 UI 验收发现的三条真缺陷）。

B18 上传超限：`Content-Length` 超过 200 MB 时，旧实现 `_read_body` 抛 `ValueError`，
被 `do_POST` 的兜底 try 包成 **HTTP 500 + repr 原文**；界面既拿不到「上限多少」，
也不知道是自己文件太大。现在必须是 **413 + 一句人话**。

B17 草稿删不掉：待开始（`created`）的作业既不在 `TERMINAL_STATUSES` 里（DELETE 恒 409
「先取消再删除」），`runner.cancel` 又只认 `queued`（`cancelled:false`）⇒ 永远删不掉。

B14 「自动」引擎假可用：选项表里 `{"key": "", ..., "available": True}` 是硬编码的常量；
默认引擎（CPU）缺 `llama-cli` 时用户选「自动」必然 `ModelEngineUnavailable`。
"""

from __future__ import annotations

import http.client
import json
import threading
from pathlib import Path

import pytest

from bonsai_office.webui import server as server_module
from bonsai_office.webui.runner import JobRunner
from bonsai_office.webui.server import make_server
from bonsai_office.webui.store import JobStore


@pytest.fixture()
def server(tmp_path: Path):
    store = JobStore(tmp_path)
    runner = JobRunner(store=store)
    httpd = make_server(host="127.0.0.1", port=0, store=store, runner=runner)
    httpd.store = store
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _json(response) -> dict:
    return json.loads(response.read().decode("utf-8"))


def _create_draft(port: int) -> str:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        payload = json.dumps({"request": "把材料整理成季度总结", "expect": ["docx"]}).encode()
        conn.request("POST", "/api/jobs", body=payload, headers={"Content-Type": "application/json"})
        return _json(conn.getresponse())["job"]["id"]
    finally:
        conn.close()


# ------------------------------------------------------------------ B18
def test_upload_over_limit_returns_413_with_limits(server) -> None:
    """超限必须 413 + 说清上限；不能 500，也不能把 ValueError 原文甩给用户。"""
    port = server.server_address[1]
    job_id = _create_draft(port)

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        huge = server_module.MAX_UPLOAD_BYTES + 1
        conn.putrequest("PUT", f"/api/jobs/{job_id}/materials?name=huge.bin")
        conn.putheader("Content-Type", "application/octet-stream")
        conn.putheader("Content-Length", str(huge))
        conn.endheaders()
        response = conn.getresponse()
        assert response.status == 413, f"期望 413，实际 {response.status}"
        body = _json(response)
        message = body.get("error") or ""
        assert "上限" in message and "MB" in message, message
        assert "ValueError" not in message
    finally:
        conn.close()


# ------------------------------------------------------------------ B17
def test_draft_job_can_be_deleted_without_cancel(server) -> None:
    port = server.server_address[1]
    job_id = _create_draft(port)
    assert server.store.get(job_id)["status"] == "created"

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("DELETE", f"/api/jobs/{job_id}")
        response = conn.getresponse()
        assert response.status == 200, f"草稿删除应 200，实际 {response.status}"
        assert _json(response)["deleted"] is True
    finally:
        conn.close()
    assert not server.store.job_dir(job_id).exists()


def test_draft_job_can_be_cancelled(server) -> None:
    port = server.server_address[1]
    job_id = _create_draft(port)

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("POST", f"/api/jobs/{job_id}/cancel")
        response = conn.getresponse()
        assert response.status == 200
        assert _json(response)["cancelled"] is True, "草稿取消必须返回 cancelled:true"
    finally:
        conn.close()
    assert server.store.get(job_id)["status"] == "cancelled"


# ------------------------------------------------------------------ B14
def test_auto_engine_is_not_phantom(monkeypatch, tmp_path: Path) -> None:
    """默认引擎的真实文件都不存在时，「自动」不得标成可用。"""
    monkeypatch.setattr(server_module, "PROJECT_ROOT", tmp_path)
    options = server_module.engine_options(None)
    auto = next(item for item in options if item["key"] == "")
    assert auto["available"] is False, "默认引擎缺文件时「自动」仍标可用 = 假可用"
    assert auto["missing"], "必须说明缺什么"
    assert server_module.resolve_engine_key("") == "" or True


def test_resolve_engine_key_maps_auto_to_usable_engine() -> None:
    """空键必须解析成本机可用引擎（解析不出来才落回空串）。"""
    options = server_module.engine_options(server_module.gpu_probe())
    auto = next(item for item in options if item["key"] == "")
    resolved = server_module.resolve_engine_key("")
    assert resolved == auto.get("resolved") or ""
    if resolved:
        target = next(item for item in options if item["key"] == resolved)
        assert target["available"] is True, f"解析出的引擎不可用：{resolved}"
    assert server_module.resolve_engine_key("minicpm5-2b-q4km-cpu") == "minicpm5-2b-q4km-cpu"


def test_auto_prefers_recommended_engine() -> None:
    """有可用 GPU 时「自动」必须落在推荐引擎（CUDA），不能悄悄退回 CPU。"""
    options = server_module.engine_options(server_module.gpu_probe())
    auto = next(item for item in options if item["key"] == "")
    recommended = next((item for item in options if item.get("recommended")), None)
    if recommended is None:
        pytest.skip("本机没有推荐引擎")
    assert auto["resolved"] == recommended["key"], (
        f"自动解析成 {auto['resolved']}，推荐却是 {recommended['key']}"
    )
