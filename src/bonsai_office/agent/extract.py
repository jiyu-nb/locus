"""真实文件解析：把 Word / PDF / PPT / Excel / 文本读成带定位标记的块。

每条块都带一个**用户能核对的位置**（第几页、第几段、第几张幻灯片、工作表第几行），
回答里的引用就用这个标记，避免「模型说自己读过」而实际没读。
"""

from __future__ import annotations

import csv
import io
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

SUPPORTED = {".docx", ".pdf", ".pptx", ".xlsx", ".xlsm", ".txt", ".md", ".csv", ".json", ".log"}


@dataclass
class Block:
    locator: str
    text: str


@dataclass
class Extracted:
    ok: bool
    kind: str = ""
    chars: int = 0
    locator_unit: str = ""
    blocks: list[Block] = field(default_factory=list)
    error: str = ""
    detail: str = ""

    @property
    def summary(self) -> str:
        if not self.ok:
            return self.error
        return f"{self.kind} · {self.chars} 字 · {len(self.blocks)} 个定位块"


def _count_chars(text: str) -> int:
    return len(re.findall(r"[\u4e00-\u9fffA-Za-z0-9]", text))


def _read_docx(path: Path) -> Extracted:
    from docx import Document

    document = Document(str(path))
    blocks: list[Block] = []
    for index, paragraph in enumerate(document.paragraphs, start=1):
        text = (paragraph.text or "").strip()
        if not text:
            continue
        style = (paragraph.style.name if paragraph.style is not None else "") or ""
        if style.lower().startswith("heading") or style.startswith("标题"):
            locator = f"第{index}段（小标题）"
        else:
            locator = f"第{index}段"
        blocks.append(Block(locator, text))
    for table_index, table in enumerate(document.tables, start=1):
        rows: list[str] = []
        for row in table.rows:
            cells = [(cell.text or "").strip().replace("\n", " ") for cell in row.cells]
            if any(cells):
                rows.append(" | ".join(cells))
        if rows:
            blocks.append(Block(f"表{table_index}", "\n".join(rows)))
    chars = sum(_count_chars(block.text) for block in blocks)
    if not blocks:
        return Extracted(False, "docx", error="这个 Word 文件里没有可读的文字（可能是纯图片或空文档）。")
    return Extracted(True, "Word", chars, "段", blocks)


def _read_pdf(path: Path) -> Extracted:
    binary = shutil.which("pdftotext")
    if not binary:
        return Extracted(False, "pdf", error="这台机器没有 pdftotext，无法读取 PDF 正文。")
    result = subprocess.run(
        [binary, "-layout", "-enc", "UTF-8", str(path), "-"],
        capture_output=True,
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        message = result.stderr.decode("utf-8", "replace").strip()
        return Extracted(False, "pdf", error=f"PDF 解析失败：{message[:200] or '文件可能已加密'}")
    text = result.stdout.decode("utf-8", "replace")
    pages = text.split("\f")
    blocks: list[Block] = []
    for index, page in enumerate(pages, start=1):
        page_text = page.strip()
        if not page_text:
            continue
        # 一页太长时按空行切段，定位仍指回页码
        chunks = [chunk.strip() for chunk in re.split(r"\n\s*\n", page_text) if chunk.strip()]
        for chunk_index, chunk in enumerate(chunks or [page_text], start=1):
            suffix = f"·{chunk_index}" if len(chunks) > 1 else ""
            blocks.append(Block(f"第{index}页{suffix}", chunk))
    chars = sum(_count_chars(block.text) for block in blocks)
    if not blocks:
        return Extracted(
            False,
            "pdf",
            error="PDF 没有可提取的文字（扫描件需要 OCR，本机暂未接入）。",
        )
    return Extracted(True, "PDF", chars, "页", blocks)


def _read_pptx(path: Path) -> Extracted:
    from pptx import Presentation

    presentation = Presentation(str(path))
    blocks: list[Block] = []
    for index, slide in enumerate(presentation.slides, start=1):
        texts: list[str] = []
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                value = (shape.text_frame.text or "").strip()
                if value:
                    texts.append(value)
            if getattr(shape, "has_table", False):
                for row in shape.table.rows:
                    cells = [(cell.text or "").strip() for cell in row.cells]
                    if any(cells):
                        texts.append(" | ".join(cells))
        if texts:
            blocks.append(Block(f"第{index}张幻灯片", "\n".join(texts)))
    chars = sum(_count_chars(block.text) for block in blocks)
    if not blocks:
        return Extracted(False, "pptx", error="这个 PPT 里没有可读文字。")
    return Extracted(True, "PPT", chars, "张", blocks)


def _read_xlsx(path: Path) -> Extracted:
    from openpyxl import load_workbook

    workbook = load_workbook(filename=str(path), read_only=True, data_only=True)
    blocks: list[Block] = []
    try:
        for sheet in workbook.worksheets:
            rows = 0
            for row_index, row in enumerate(sheet.iter_rows(values_only=True), start=1):
                values = ["" if value is None else str(value) for value in row[:20]]
                if not any(value.strip() for value in values):
                    continue
                rows += 1
                if rows > 400:
                    blocks.append(Block(f"工作表「{sheet.title}」", "…（只读取前 400 行）"))
                    break
                blocks.append(Block(f"工作表「{sheet.title}」第{row_index}行", " | ".join(values).strip(" |")))
    finally:
        workbook.close()
    chars = sum(_count_chars(block.text) for block in blocks)
    if not blocks:
        return Extracted(False, "xlsx", error="这个表格是空的。")
    return Extracted(True, "Excel", chars, "行", blocks)


def _read_text(path: Path) -> Extracted:
    raw = path.read_bytes()
    for encoding in ("utf-8", "gb18030", "utf-16"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        return Extracted(False, "text", error="文本编码无法识别（试过 UTF-8 / GB18030）。")
    blocks: list[Block] = []
    if path.suffix.lower() == ".csv":
        rows = list(csv.reader(io.StringIO(text)))
        for index, row in enumerate(rows, start=1):
            joined = " | ".join(cell.strip() for cell in row if cell.strip())
            if joined:
                blocks.append(Block(f"第{index}行", joined))
    else:
        paragraphs = [chunk.strip() for chunk in re.split(r"\n\s*\n", text) if chunk.strip()]
        if not paragraphs:
            paragraphs = [line.strip() for line in text.splitlines() if line.strip()]
        for index, paragraph in enumerate(paragraphs, start=1):
            blocks.append(Block(f"第{index}段", paragraph))
    chars = sum(_count_chars(block.text) for block in blocks)
    if not blocks:
        return Extracted(False, "text", error="文件里没有文字。")
    return Extracted(True, "文本", chars, "段", blocks)


def extract(path: Path, name: str = "") -> Extracted:
    suffix = path.suffix.lower()
    display = name or path.name
    if suffix not in SUPPORTED:
        if suffix == ".doc":
            return Extracted(False, suffix, error="旧版 .doc 暂不支持，请用 Word「另存为 .docx」后再上传。")
        if suffix in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic"}:
            return Extracted(False, suffix, error="图片里的文字需要 OCR，本机暂未接入；请上传可复制文字的文档。")
        return Extracted(False, suffix or "未知", error=f"暂不支持读取 {suffix or '这种'} 格式：{display}")
    try:
        if suffix == ".docx":
            return _read_docx(path)
        if suffix == ".pdf":
            return _read_pdf(path)
        if suffix == ".pptx":
            return _read_pptx(path)
        if suffix in {".xlsx", ".xlsm"}:
            return _read_xlsx(path)
        return _read_text(path)
    except Exception as error:  # noqa: BLE001 - 解析失败必须变成人话，而不是 500
        return Extracted(False, suffix.lstrip("."), error=f"读取失败：{type(error).__name__}: {error}")


def _tokens(text: str) -> set[str]:
    lowered = text.lower()
    words = set(re.findall(r"[a-z0-9]+", lowered))
    chinese = re.findall(r"[\u4e00-\u9fff]", lowered)
    words.update("".join(chinese[i : i + 2]) for i in range(len(chinese) - 1))
    return {word for word in words if len(word) >= 2}


def retrieve(extracted: Extracted, query: str, *, budget: int = 9000) -> list[Block]:
    """按关键词挑出最相关的块，并带上邻近块；文档短就整篇给。"""
    blocks = extracted.blocks
    if not blocks:
        return []
    total = sum(len(block.text) for block in blocks)
    if total <= budget:
        return blocks
    wanted = _tokens(query)
    scored: list[tuple[float, int]] = []
    for index, block in enumerate(blocks):
        block_tokens = _tokens(block.text)
        overlap = len(wanted & block_tokens)
        score = overlap / (1 + len(block.text) / 500)
        if re.search(r"\d", block.text):
            score += 0.15
        scored.append((score, index))
    scored.sort(reverse=True)
    picked: set[int] = set()
    used = 0
    for score, index in scored:
        if used >= budget:
            break
        if score <= 0 and picked:
            continue
        for neighbor in (index - 1, index, index + 1):
            if 0 <= neighbor < len(blocks) and neighbor not in picked:
                picked.add(neighbor)
                used += len(blocks[neighbor].text)
    return [blocks[index] for index in sorted(picked)]


def render_blocks(blocks: list[Block]) -> str:
    return "\n\n".join(f"[[{block.locator}]]\n{block.text}" for block in blocks)
