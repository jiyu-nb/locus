"""Agent 控制台 · HTTP API 测试（起真实 server，用假 CLI）。"""

from __future__ import annotations

import json
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

from bonsai_office.webui.runner import JobRunner
from bonsai_office.webui.server import make_server
from bonsai_office.webui.store import JobStore

FAKE_CLI = '''\
import json, sys
from pathlib import Path

args = sys.argv[sys.argv.index("run") + 1:]
workdir = Path(args[args.index("--workdir") + 1])
out = workdir / "output"
out.mkdir(exist_ok=True)
(out / "run.log").write_text("[00:00:00] 清单拆解：1 条 (docx-01:docx)\\n[00:00:01] 结论：通过\\n", encoding="utf-8")
(out / "docx-01.docx").write_bytes(b"PK\\x03\\x04fake")
(out / "chart-01.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'><rect width='10' height='10'/></svg>", encoding="utf-8")
report = {
    "version": "1.1.0",
    "workdir": str(workdir),
    "started_at": "2026-01-01T00:00:00+00:00",
    "finished_at": "2026-01-01T00:00:01+00:00",
    "deliverable": True,
    "artifacts": [
        {"checklist_item_id": "docx-01", "kind": "docx", "path": "output/docx-01.docx",
         "sha256": "0" * 64, "deliverable": True,
         "checks": [{"name": "placeholder_text", "status": "pass", "detail": "ok"}]},
        {"checklist_item_id": "chart-01", "kind": "chart", "path": "output/chart-01.svg",
         "sha256": "0" * 64, "deliverable": True,
         "checks": [{"name": "chart_data_points", "status": "pass", "detail": "ok"}]},
    ],
}
(out / "quality-report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
sys.exit(0)
'''


@pytest.fixture()
def live_server(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONUNBUFFERED", "1")
    store = JobStore(tmp_path / "jobs")
    cli = tmp_path / "fake_cli.py"
    cli.write_text(FAKE_CLI, encoding="utf-8")
    runner = JobRunner(store, command=[sys.executable, str(cli)], cwd=tmp_path)
    httpd = make_server("127.0.0.1", 0, store, runner)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    host, port = httpd.server_address[:2]
    base = f"http://127.0.0.1:{port}"
    try:
        yield base, store, runner
    finally:
        httpd.shutdown()
        httpd.server_close()


def http_json(base, method, path, payload=None, raw=None):
    data = raw if raw is not None else (json.dumps(payload).encode() if payload is not None else None)
    request = urllib.request.Request(base + path, data=data, method=method)
    if payload is not None or raw is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as error:
        body = error.read().decode()
        try:
            return error.code, json.loads(body)
        except ValueError:
            return error.code, {"raw": body}


def wait_job(base, job_id, timeout=20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, detail = http_json(base, "GET", f"/api/jobs/{job_id}")
        if detail["job"]["status"] in {"delivered", "rejected", "runtime_error", "input_error", "cancelled"}:
            return detail
        time.sleep(0.1)
    raise AssertionError("job did not finish")


def test_health_and_static(live_server):
    base, _, _ = live_server
    with urllib.request.urlopen(base + "/api/health", timeout=5) as response:
        payload = json.loads(response.read().decode())
    assert payload["ok"] is True
    assert "version" in payload and "engines" in payload
    with urllib.request.urlopen(base + "/", timeout=5) as response:
        html = response.read().decode()
    assert "Bonsai Office" in html
    with urllib.request.urlopen(base + "/static/app.js", timeout=5) as response:
        assert len(response.read()) > 1000


def test_full_job_lifecycle(live_server):
    base, store, _ = live_server
    status, payload = http_json(base, "POST", "/api/jobs", {"request": "写一份报告", "expect": ["docx"]})
    assert status == 201
    job_id = payload["job"]["id"]

    # 上传材料
    request = urllib.request.Request(
        base + f"/api/jobs/{job_id}/materials?name=" + urllib.parse.quote("m.txt"),
        data=b"hello materials",
        method="PUT",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        assert response.status == 201

    status, payload = http_json(base, "POST", f"/api/jobs/{job_id}/start", {})
    assert status == 200
    detail = wait_job(base, job_id)
    assert detail["job"]["status"] == "delivered"
    assert detail["job"]["deliverable"] is True
    assert len(detail["artifacts"]) == 2
    assert detail["report"]["artifacts"][0]["checks"][0]["status"] == "pass"

    # 下载产物
    with urllib.request.urlopen(
        base + f"/api/jobs/{job_id}/artifact?name=docx-01.docx&download=1", timeout=5
    ) as response:
        assert response.read() == b"PK\x03\x04fake"

    # SVG 预览
    with urllib.request.urlopen(base + f"/api/jobs/{job_id}/preview?name=chart-01.svg", timeout=5) as response:
        assert response.headers["Content-Type"].startswith("image/svg+xml")
        assert b"<svg" in response.read()

    # 删除
    status, payload = http_json(base, "DELETE", f"/api/jobs/{job_id}")
    assert status == 200 and payload["deleted"] is True
    status, payload = http_json(base, "GET", f"/api/jobs/{job_id}")
    assert status == 404


def test_upload_rejects_path_traversal(live_server):
    base, _, _ = live_server
    _, payload = http_json(base, "POST", "/api/jobs", {"request": "x"})
    job_id = payload["job"]["id"]
    status, body = http_json(
        base,
        "PUT",
        f"/api/jobs/{job_id}/materials?name=" + urllib.parse.quote("../evil.txt"),
        raw=b"bad",
    )
    assert status == 400
    assert "不允许" in body["error"] or "越界" in body["error"]


def test_empty_request_rejected(live_server):
    base, _, _ = live_server
    status, body = http_json(base, "POST", "/api/jobs", {"request": "   "})
    assert status == 400


def test_rerun_clones_materials(live_server):
    base, store, _ = live_server
    _, payload = http_json(base, "POST", "/api/jobs", {"request": "写一份报告", "expect": ["docx"]})
    job_id = payload["job"]["id"]
    request = urllib.request.Request(
        base + f"/api/jobs/{job_id}/materials?name=m.txt", data=b"abc", method="PUT"
    )
    urllib.request.urlopen(request, timeout=10).close()
    status, payload = http_json(base, "POST", f"/api/jobs/{job_id}/rerun", {})
    assert status == 201
    cloned = payload["job"]
    assert cloned["id"] != job_id
    assert cloned["material_count"] == 1
    assert (store.job_dir(cloned["id"]) / "materials" / "m.txt").read_bytes() == b"abc"


def test_preview_unknown_file_404(live_server):
    base, _, _ = live_server
    _, payload = http_json(base, "POST", "/api/jobs", {"request": "x"})
    job_id = payload["job"]["id"]
    status, _ = http_json(base, "GET", f"/api/jobs/{job_id}/preview?name=nope.docx")
    assert status == 404
