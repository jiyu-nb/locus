"""产物预览：docx/pptx → PDF → 逐页 PNG；xlsx → HTML 表格；图/文本直接渲染。

缓存键 = 源文件路径 + mtime；同一版本只转一次。
"""

from __future__ import annotations

import html
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path

_SOFFICE_LOCK = threading.Lock()
MAX_PAGES = 60


def _soffice() -> str | None:
    return shutil.which("soffice") or shutil.which("libreoffice")


def ensure_pdf(source: Path, cache: Path) -> Path | None:
    target = cache / (source.stem + ".pdf")
    if target.is_file() and target.stat().st_mtime >= source.stat().st_mtime:
        return target
    binary = _soffice()
    if not binary:
        return None
    cache.mkdir(parents=True, exist_ok=True)
    with _SOFFICE_LOCK:
        if target.is_file() and target.stat().st_mtime >= source.stat().st_mtime:
            return target
        env = dict(os.environ)
        env.setdefault("HOME", str(cache))
        try:
            subprocess.run(
                [binary, "--headless", "--norestore", "--convert-to", "pdf", "--outdir", str(cache), str(source)],
                capture_output=True,
                timeout=240,
                env=env,
                check=False,
            )
        except subprocess.SubprocessError:
            return None
    return target if target.is_file() else None


def page_count(pdf: Path) -> int:
    binary = shutil.which("pdfinfo")
    if binary:
        try:
            output = subprocess.run([binary, str(pdf)], capture_output=True, text=True, timeout=30, check=False)
            match = re.search(r"^Pages:\s+(\d+)", output.stdout, re.M)
            if match:
                return int(match.group(1))
        except subprocess.SubprocessError:
            pass
    return 0


def ensure_png_pages(pdf: Path, cache: Path, *, dpi: int = 110) -> list[Path]:
    """把 PDF 每一页转成 PNG（按页缓存）。返回可用页路径列表。"""
    binary = shutil.which("pdftoppm")
    if not binary:
        return []
    cache.mkdir(parents=True, exist_ok=True)
    total = page_count(pdf) or 1
    total = min(total, MAX_PAGES)
    pages: list[Path] = []
    for index in range(1, total + 1):
        target = cache / f"{pdf.stem}-p{index}.png"
        if not (target.is_file() and target.stat().st_mtime >= pdf.stat().st_mtime):
            try:
                subprocess.run(
                    [binary, "-png", "-r", str(dpi), "-f", str(index), "-l", str(index), "-singlefile", str(pdf), str(target.with_suffix(""))],
                    capture_output=True,
                    timeout=120,
                    check=False,
                )
            except subprocess.SubprocessError:
                break
        if target.is_file():
            pages.append(target)
        else:
            break
    return pages


def xlsx_html(path: Path) -> str:
    from openpyxl import load_workbook

    workbook = load_workbook(filename=str(path), read_only=True, data_only=True)
    parts: list[str] = []
    try:
        for sheet in workbook.worksheets[:4]:
            rows: list[str] = []
            for row_index, row in enumerate(sheet.iter_rows(values_only=True), start=1):
                if row_index > 200:
                    rows.append("<tr><td colspan='12'>…（仅预览前 200 行）</td></tr>")
                    break
                cells = []
                for value in row[:12]:
                    text = "" if value is None else str(value)
                    cells.append(f"<td>{html.escape(text)}</td>")
                rows.append("<tr>" + "".join(cells) + "</tr>")
            parts.append(
                f"<section><h4>{html.escape(sheet.title)}</h4>"
                f"<table>{''.join(rows)}</table></section>"
            )
    finally:
        workbook.close()
    return _html_doc(f"{path.name}", "".join(parts), table=True)


def text_html(path: Path) -> str:
    text = path.read_text(encoding="utf-8", errors="replace")[:120_000]
    return _html_doc(path.name, f"<pre>{html.escape(text)}</pre>")


def _html_doc(title: str, body: str, *, table: bool = False) -> str:
    table_css = (
        "table{border-collapse:collapse;font-size:13px;margin:0 0 22px}"
        "td{border:1px solid #e7e3da;padding:6px 10px;white-space:nowrap}"
        "tr:first-child td{background:#f2efe7;font-weight:600}"
        "h4{margin:18px 0 8px;font-size:14px}"
        if table
        else ""
    )
    return (
        "<!doctype html><html><head><meta charset='utf-8'><style>"
        "body{font-family:system-ui,'PingFang SC','Microsoft YaHei',sans-serif;"
        "margin:20px;color:#22201c;background:#fff}" 
        "pre{white-space:pre-wrap;line-height:1.7;font-size:13px;font-family:ui-monospace,monospace}"
        f"{table_css}</style></head><body><h3>{html.escape(title)}</h3>{body}</body></html>"
    )
