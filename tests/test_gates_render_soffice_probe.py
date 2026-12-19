"""R-290 回归：`soffice` 存在但**起不来**时必须判 `not_checked`，不得判 `fail`。

## 事故背景（实测于集群 gpu1）

```
oosplash: error while loading shared libraries: libXinerama.so.1:
          cannot open shared object file: No such file or directory
```

`find_soffice()` 只做 `shutil.which`，找到路径就当"工具可用"。
于是 `convert_to_pdf` 必然失败，`check()` 判 **`fail`「产物无法渲染成 PDF」**
—— 把**环境缺库**说成**产物缺陷**。

这与本模块自己的规则（`soffice 不可用 → not_checked`）自相矛盾：
**装了却起不来的 soffice，与没装的 soffice，对判定的意义完全相同。**

危害：评测里 `render_readback` 会对**每一份产物**报 fail ⇒ `clean` 恒为 0，
而人会去修根本没坏的产物（E-14 同族：把工具问题当成对象问题）。
"""

from __future__ import annotations

import os
import pathlib
import sys

import pytest

from bonsai_office.gates import render


def _make_fake_soffice(dirpath: pathlib.Path, body: str) -> pathlib.Path:
    exe = dirpath / "soffice"
    exe.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    exe.chmod(0o755)
    return exe


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    render._SOFFICE_USABLE_CACHE.clear()
    yield
    render._SOFFICE_USABLE_CACHE.clear()


def test_missing_shared_library_is_not_checked(tmp_path: pathlib.Path, monkeypatch) -> None:
    """缺共享库 ⇒ not_checked（不是 fail）。"""
    exe = _make_fake_soffice(
        tmp_path,
        "echo 'oosplash: error while loading shared libraries: libXinerama.so.1: "
        "cannot open shared object file' >&2\nexit 127\n",
    )
    ok, why = render.soffice_usable(str(exe))
    assert ok is False
    assert "无法启动" in why
    assert "libXinerama" in why


def test_usable_soffice_returns_true(tmp_path: pathlib.Path) -> None:
    """能正常报版本的 soffice 判可用。"""
    exe = _make_fake_soffice(tmp_path, "echo 'LibreOffice 25.8.7.3'\nexit 0\n")
    ok, why = render.soffice_usable(str(exe))
    assert ok is True and why == ""


def test_check_returns_not_checked_when_soffice_cannot_start(
    tmp_path: pathlib.Path, monkeypatch
) -> None:
    """★核心断言：端到端 —— 起不来的 soffice 不得让产物被判 fail。"""
    exe = _make_fake_soffice(
        tmp_path,
        "echo 'oosplash: error while loading shared libraries: libXinerama.so.1' >&2\n"
        "exit 127\n",
    )
    monkeypatch.setattr(render, "find_soffice", lambda: str(exe))
    render._SOFFICE_USABLE_CACHE.clear()

    artifact = tmp_path / "a.docx"
    artifact.write_bytes(b"PK\x03\x04")          # 内容无关紧要：应停在工具探针

    result = render.check(artifact)
    assert result["status"] == "not_checked", (
        f"应为 not_checked，实得 {result['status']}：{result.get('detail')}"
    )
    assert "无法启动" in str(result["detail"])


def test_cache_avoids_repeated_probe(tmp_path: pathlib.Path, monkeypatch) -> None:
    """探针必须缓存：一次评测有几百个产物，不能每个都起一次 soffice。"""
    counter = tmp_path / "calls.txt"
    exe = _make_fake_soffice(
        tmp_path, f"echo x >> {counter}\necho 'LibreOffice 25.8.7.3'\nexit 0\n"
    )
    render.soffice_usable(str(exe))
    render.soffice_usable(str(exe))
    render.soffice_usable(str(exe))
    assert counter.read_text(encoding="utf-8").count("x") == 1
