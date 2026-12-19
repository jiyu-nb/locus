"""检查项词条：只解释、不判定；未登记项如实回退，不许瞎编。"""

from __future__ import annotations

import json
import sys
import threading
import urllib.request

import pytest

from bonsai_office.webui.labels import CHECK_LABELS, describe
from bonsai_office.webui.runner import JobRunner
from bonsai_office.webui.server import asset_version, make_server
from bonsai_office.webui.store import JobStore

#: 真实质量报告里出现过的全部检查项（13 项 + 一个不存在的做回退对照）
REAL_CHECKS = [
    "placeholder_text", "repeated_slide", "content_amount", "total_section_summary",
    "real_table", "instruction_echo", "template_residue", "render_readback",
    "provenance", "arithmetic", "chart_data_points", "count_semantics",
    "cross_artifact_consistency",
]


@pytest.mark.parametrize("name", REAL_CHECKS)
def test_every_real_check_has_a_human_label(name: str) -> None:
    entry = describe(name)
    assert entry["known"] is True, f"{name} 没有词条 —— 用户会看到机器标识"
    assert entry["label"] and entry["label"] != name
    assert entry["what"].strip(), "「这项在查什么」不能空"
    assert entry["how"].strip(), "「没过怎么办」不能空"


def test_unknown_check_falls_back_without_inventing() -> None:
    entry = describe("brand_new_check")
    assert entry["known"] is False
    assert entry["label"] == "brand_new_check"
    assert entry["what"] == "" and entry["how"] == ""


def test_none_check_is_safe() -> None:
    assert describe(None)["label"] == "检查项"


def test_labels_do_not_claim_verdicts() -> None:
    """词条里不许出现「通过/未通过」这类判定词 —— 判据在 gates，不在这里。"""
    for key, (label, what, how) in CHECK_LABELS.items():
        blob = label + what + how
        assert "未通过" not in blob, key
        assert "判定通过" not in blob, key


def test_api_checks_lists_all_labels(tmp_path):
    store = JobStore(tmp_path / "jobs")
    runner = JobRunner(store, command=[sys.executable, "-c", "pass"], cwd=tmp_path)
    httpd = make_server("127.0.0.1", 0, store, runner)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/api/checks", timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    finally:
        httpd.shutdown()
    checks = payload["checks"]
    assert set(REAL_CHECKS) <= set(checks)
    assert checks["content_amount"]["label"] == "内容量"


def test_asset_version_changes_with_mtime(tmp_path, monkeypatch):
    import bonsai_office.webui.server as server_module

    fake = tmp_path / "static"
    fake.mkdir()
    (fake / "app.js").write_text("//", encoding="utf-8")
    monkeypatch.setattr(server_module, "STATIC_DIR", fake)
    first = server_module.asset_version()
    (fake / "app.js").write_text("// changed", encoding="utf-8")
    import os
    os.utime(fake / "app.js", (1, 2000000000))
    assert server_module.asset_version() != first


def test_index_html_has_versioned_assets():
    from pathlib import Path

    html = (Path(__file__).resolve().parents[1] / "src/bonsai_office/webui/static/index.html").read_text()
    assert "app.js?v=__ASSET_VERSION__" in html
    assert "style.css?v=__ASSET_VERSION__" in html


def test_asset_version_callable_without_arg():
    assert asset_version().isdigit()
