"""Agent 控制台 · 作业存储测试（纯标准库）。"""

from __future__ import annotations

import json

import pytest

from bonsai_office.webui.store import (
    STATUS_CREATED,
    JobStore,
    validate_job_id,
)


def make_store(tmp_path):
    return JobStore(tmp_path / "jobs")


def test_create_writes_workdir_contract(tmp_path):
    store = make_store(tmp_path)
    meta = store.create("写一份报告", expect=["docx"], engine="k")
    job_dir = store.job_dir(meta["id"])
    assert (job_dir / "request.txt").read_text(encoding="utf-8") == "写一份报告"
    assert json.loads((job_dir / "expect.json").read_text(encoding="utf-8")) == {"artifacts": ["docx"]}
    assert (job_dir / "materials").is_dir()
    assert (job_dir / "output").is_dir()
    assert (job_dir / "ui").is_dir()
    assert meta["status"] == STATUS_CREATED
    assert meta["title"].startswith("写一份报告")


def test_list_and_update_and_delete(tmp_path):
    store = make_store(tmp_path)
    first = store.create("A")
    second = store.create("B")
    jobs = store.list()
    assert {job["id"] for job in jobs} == {first["id"], second["id"]}
    store.update(first["id"], status="running", exit_code=None)
    assert store.get(first["id"])["status"] == "running"
    store.delete(second["id"])
    assert [job["id"] for job in store.list()] == [first["id"]]


def test_materials_allow_subdir_but_block_traversal(tmp_path):
    store = make_store(tmp_path)
    meta = store.create("A")
    result = store.add_material(meta["id"], "sub/dir/a.txt", b"hello")
    assert result["material_count"] == 1
    assert (store.job_dir(meta["id"]) / "materials" / "sub" / "dir" / "a.txt").read_bytes() == b"hello"
    with pytest.raises(ValueError):
        store.add_material(meta["id"], "../escape.txt", b"x")
    with pytest.raises(ValueError):
        store.job_path(meta["id"], "../../etc/passwd")


def test_clone_copies_request_and_materials(tmp_path):
    store = make_store(tmp_path)
    meta = store.create("写报告", expect=["docx"], engine="e")
    store.add_material(meta["id"], "m.txt", b"data")
    cloned = store.clone(meta["id"])
    assert cloned["id"] != meta["id"]
    assert cloned["request"] == "写报告"
    assert cloned["expect"] == ["docx"]
    assert cloned["engine"] == "e"
    assert cloned["material_count"] == 1
    assert (store.job_dir(cloned["id"]) / "materials" / "m.txt").read_bytes() == b"data"


def test_validate_job_id_rejects_unsafe_values():
    for bad in ["", "..", "../x", ".hidden", "a/b", "a" * 65]:
        with pytest.raises(ValueError):
            validate_job_id(bad)
    assert validate_job_id("20261114-001203-abcdef") == "20261114-001203-abcdef"
