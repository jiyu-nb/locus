"""B1 回归测试：keep-alive 下换请求必须换请求体（跨请求缓存泄漏 = 材料被静默替换）。

## 现场（验收侧真实复现，生产历史 2 例）

同一条 keep-alive 连接先 `POST /api/jobs`（体=创建 JSON），再
`PUT /api/jobs/<id>/materials?name=…`（体=7,992 B 材料）：
落盘的材料变成 **120 B 的创建 JSON**，界面还显示「7.8 KB」（浏览器本地 File 大小），
用户完全看不出。且真正的 body 从未被读走，连接被撑坏，紧接着的请求回 501。

根因：`Handler._read_body()` 把体缓存在 `self._body_cache`，而
`BaseHTTPRequestHandler` 实例在 HTTP/1.1 keep-alive 下**跨请求复用**。

本测试用**一条 `http.client.HTTPConnection`** 连发多个请求（默认 keep-alive），
断言第二个请求读到的是它自己的体。
"""

from __future__ import annotations

import http.client
import json
import threading
from pathlib import Path

import pytest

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


def test_material_body_survives_keep_alive_after_create(server) -> None:
    conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
    try:
        payload = json.dumps({"request": "整理成 Excel 汇总表", "expect": ["xlsx"]}).encode()
        conn.request(
            "POST", "/api/jobs", body=payload,
            headers={"Content-Type": "application/json", "Content-Length": str(len(payload))},
        )
        created = _json(conn.getresponse())
        job_id = created["job"]["id"]

        material = ("材料正文 " * 400).encode("utf-8")  # ~4 KB，远大于创建 JSON
        conn.request(
            "PUT", f"/api/jobs/{job_id}/materials?name=%E6%9D%90%E6%96%99.txt",
            body=material,
            headers={"Content-Type": "application/octet-stream", "Content-Length": str(len(material))},
        )
        uploaded = _json(conn.getresponse())
        assert uploaded["bytes"] == len(material), (
            f"落盘字节数 {uploaded['bytes']} != 上传 {len(material)} —— "
            "请求体缓存跨请求泄漏（材料被换成上一条 POST 的 JSON）"
        )

        stored = (server.store.job_dir(job_id) / "materials" / "材料.txt").read_bytes()
        assert stored == material
        assert b'"request"' not in stored, "落盘材料里出现了创建请求 JSON"
    finally:
        conn.close()


def test_second_post_on_same_connection_uses_its_own_body(server) -> None:
    conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
    try:
        for text in ("第一条请求", "第二条请求"):
            payload = json.dumps({"request": text, "expect": []}).encode()
            conn.request(
                "POST", "/api/jobs", body=payload,
                headers={"Content-Type": "application/json", "Content-Length": str(len(payload))},
            )
            created = _json(conn.getresponse())
            job_id = created["job"]["id"]
            assert created["job"]["request"] == text, (
                f"第二条 POST 的 request 变成了 {created['job']['request']!r}（应为 {text!r}）"
            )
            stored = (server.store.job_dir(job_id) / "request.txt").read_text(encoding="utf-8")
            assert stored == text
    finally:
        conn.close()
