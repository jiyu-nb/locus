"""生成任务：把「做成 PPT/文档/表格/图」交给既有办公引擎，保留全部门禁。

本层不重写生成逻辑，只负责：准备 workdir（request.txt + materials/ + expect.json）、
起子进程跑 ``python -m bonsai_office.cli run --workdir``、把 run.log 翻成进度、
收拢 quality-report.json 与产物文件。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

TEXT_SUFFIXES = {".txt", ".md", ".csv", ".json", ".yaml", ".yml", ".log", ".xml", ".html"}

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
TOTAL_RE = re.compile(r"清单拆解：\s*(\d+)\s*条")
ITEM_RE = re.compile(r"条目\s*(\S+?)（\s*([a-z]+)\s*）\s*→\s*status=(\w+)")

KIND_EXT: dict[str, tuple[str, ...]] = {
    "pptx": (".pptx",),
    "docx": (".docx",),
    "xlsx": (".xlsx",),
    "chart": (".svg", ".png", ".jpg"),
}

EXIT_MEANING = {
    0: "全部产物通过检查",
    1: "有产物没通过检查（正常拒交，不是崩溃）",
    2: "输入有问题（请求或材料不满足要求）",
    3: "运行时出错（引擎或模型不可用）",
}


@dataclass
class GenerationJob:
    job_id: str
    sid: str
    kind: str
    brief: str
    workdir: Path
    repo_root: Path
    python: str
    engine_key: str = ""
    assets_root: str = ""
    materials: list[tuple[str, Path]] = field(default_factory=list)
    proc: subprocess.Popen | None = None
    cancelled: bool = False

    @property
    def log_path(self) -> Path:
        return self.workdir / "run.log"

    def prepare(self) -> None:
        if self.kind not in KIND_EXT:
            raise ValueError(f"不支持的产物类型：{self.kind}")
        if self.workdir.exists():
            shutil.rmtree(self.workdir, ignore_errors=True)
        (self.workdir / "materials").mkdir(parents=True, exist_ok=True)
        for name, path in self.materials:
            target = self.workdir / "materials" / name
            stem, suffix = target.stem, target.suffix
            index = 1
            while target.exists():
                index += 1
                target = self.workdir / "materials" / f"{stem}-{index}{suffix}"
            shutil.copyfile(path, target)
            # 办公引擎只读文本类后缀的材料；docx/pdf/pptx/xlsx 这类
            # 由本层先解析成等价文本，否则引擎「看不见材料」，
            # provenance 与数字补写都会落空（审计报告里的既有缺陷）。
            if suffix.lower() not in TEXT_SUFFIXES:
                from . import extract

                result = extract.extract(path, name)
                if result.ok and result.blocks:
                    body = "\n".join(block.text for block in result.blocks if block.text)
                    (target.parent / f"{target.stem}.txt").write_text(body, encoding="utf-8")
        (self.workdir / "request.txt").write_text(self.brief.strip() + "\n", encoding="utf-8")
        # 有 expect.json 时引擎不做关键词猜测，产物类型稳定（契约 §1.1）。
        (self.workdir / "expect.json").write_text(
            json.dumps({"artifacts": [self.kind]}, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(self.repo_root / "src")
        env["PYTHONUNBUFFERED"] = "1"
        env["BONSAI_ROOT"] = str(self.assets_root or os.environ.get("BONSAI_ASSETS_ROOT") or self.repo_root)
        if self.engine_key:
            env["BONSAI_ENGINE_KEY"] = self.engine_key
        return env

    def start(self) -> None:
        self.proc = subprocess.Popen(
            [self.python, "-m", "bonsai_office.cli", "run", "--workdir", str(self.workdir)],
            cwd=str(self.repo_root),
            env=self._env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

    def cancel(self) -> None:
        self.cancelled = True
        if self.proc is None or self.proc.poll() is not None:
            return
        try:
            if os.name == "nt":
                self.proc.terminate()
            else:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
        except OSError:
            pass

    @staticmethod
    def _tail(lines: list[str], count: int = 5) -> str:
        cleaned = [ANSI_RE.sub("", line).strip() for line in lines if line.strip()]
        return "\n".join(cleaned[-count:])

    def run(self, emit: Callable[..., None]) -> dict[str, Any]:
        self.prepare()
        emit("progress", phase="准备材料", items_total=0, items_done=0, detail="")
        self.start()
        assert self.proc is not None
        total = done = 0
        current = ""
        lines: list[str] = []
        offset = 0
        last_push = 0.0

        while True:
            if self.cancelled:
                break
            try:
                if self.log_path.exists():
                    with self.log_path.open("r", encoding="utf-8", errors="replace") as handle:
                        handle.seek(offset)
                        chunk = handle.read()
                        offset = handle.tell()
                    if chunk:
                        for raw in chunk.splitlines():
                            line = ANSI_RE.sub("", raw)
                            lines.append(line)
                            hit = TOTAL_RE.search(line)
                            if hit:
                                total = int(hit.group(1))
                                emit("progress", phase="拆解完成", items_total=total,
                                     items_done=done, detail=f"这份活拆成 {total} 条")
                            hit = ITEM_RE.search(line)
                            if hit:
                                item_id, item_kind, status = hit.groups()
                                current = f"{item_id}（{item_kind}）"
                                if status in ("done", "ok", "rejected", "failed"):
                                    done += 1
                                emit("progress", phase="生成中", items_total=total or done,
                                     items_done=done, detail=current)
            except OSError:
                pass
            now = time.time()
            if now - last_push > 1.2:
                last_push = now
                emit("progress", phase="生成中" if total else "拆解中", items_total=total,
                     items_done=done, detail=current, log=self._tail(lines, 4))
            if self.proc.poll() is not None:
                break
            time.sleep(0.35)

        code = self.proc.poll()
        if self.cancelled:
            try:
                self.proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                try:
                    if os.name == "nt":
                        self.proc.kill()
                    else:
                        os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
                except OSError:
                    pass
            return {"exit_code": None, "cancelled": True, "deliverable": False,
                    "artifacts": [], "report": {}, "log_tail": self._tail(lines, 12),
                    "message": "已按你的要求停止生成"}

        report: dict[str, Any] = {}
        report_path = self.workdir / "output" / "quality-report.json"
        if report_path.exists():
            try:
                report = json.loads(report_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                report = {}

        artifacts: list[dict[str, Any]] = []
        output_dir = self.workdir / "output"
        if output_dir.is_dir():
            for path in sorted(output_dir.iterdir()):
                for kind, suffixes in KIND_EXT.items():
                    if path.suffix.lower() in suffixes and path.is_file():
                        artifacts.append({"path": path, "kind": kind, "name": path.name})
        return {
            "exit_code": code,
            "cancelled": False,
            "deliverable": bool(report.get("deliverable")),
            "artifacts": artifacts,
            "report": report,
            "log_tail": self._tail(lines, 12),
            "message": EXIT_MEANING.get(code, f"未知退出码 {code}"),
        }