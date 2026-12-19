"""三套内置示例必须真能跑通（端到端，需模型）。

默认**跳过**（CI 无模型）。显式跑：

    BONSAI_E2E=1 PYTHONPATH=src python3 -m pytest -q tests/test_webui_samples_e2e.py

判据：`{"sample": key, "start": true}` 一条路走完，**`delivered`（exit 0）**。
哪一套退化，这里就红 —— 示例是「用户第一眼看到的产品」，不能静默烂掉。
"""

from __future__ import annotations

import json
import os
import time
import urllib.request

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("BONSAI_E2E") != "1",
    reason="需要真实模型与 GPU；设 BONSAI_E2E=1 才跑",
)

BASE = os.environ.get("BONSAI_UI_BASE", "http://127.0.0.1:8765")


def _call(method: str, path: str, body: bytes | None = None) -> dict:
    request = urllib.request.Request(
        BASE + path, data=body, method=method,
        headers={"Content-Type": "application/json"} if body else {},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read().decode("utf-8"))


@pytest.mark.parametrize("key", ["quarterly-report", "deck", "chart"])
def test_sample_runs_to_delivery(key: str) -> None:
    job = _call("POST", "/api/jobs", json.dumps({"sample": key, "start": True}).encode())["job"]
    deadline = time.time() + 900
    while time.time() < deadline:
        meta = _call("GET", f"/api/jobs/{job['id']}")["job"]
        if meta["status"] not in ("queued", "running"):
            break
        time.sleep(5)
    else:  # pragma: no cover
        pytest.fail(f"{key} 超时未结束")
    report = _call("GET", f"/api/jobs/{job['id']}/report")
    rejections = [item["check"] + ": " + (item.get("reason") or "")[:80]
                  for item in report.get("rejections") or []]
    assert meta["status"] == "delivered", f"{key} 未交付：{meta['status']} {rejections}"
    assert meta["artifact_count"] >= 1
