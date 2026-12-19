"""作业存储：一个作业 = 一个符合 workdir 契约的目录 + 一份 UI 元数据。

目录布局（与 ``contracts/workdir-layout.md`` 完全一致，UI 不引入新契约）::

    <root>/<job-id>/
        request.txt          # 用户请求（CLI 读取）
        expect.json          # 可选：产物的类型声明（CLI 契约 §1.1）
        materials/           # 用户上传的材料（CLI 只读）
        output/              # 产物 + quality-report.json + run.log（CLI 写）
        ui/
            job.json         # 本模块的元数据（状态、时间、引擎…）
            stdout.log       # CLI 标准输出
            stderr.log       # CLI 标准错误
            preview/         # 预览转换缓存（PDF / PNG）

作业 ID 只允许 ``[A-Za-z0-9._-]``，且不允许以 ``.`` 开头 —— 所有外部传入的
ID 都要先过 :func:`validate_job_id`，路径一律用 :meth:`JobStore.job_path`
解析后再校验仍在作业目录内（防目录穿越）。
"""

from __future__ import annotations

import json
import re
import secrets
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

#: 作业 ID 白名单（不允许以点开头，避免 ``..`` / 隐藏目录）。
JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

#: 状态常量（与 CLI 退出码一一对应，UI 文案见 ``STATUS_LABELS``）。
STATUS_CREATED = "created"
STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_DELIVERED = "delivered"
STATUS_REJECTED = "rejected"
STATUS_INPUT_ERROR = "input_error"
STATUS_RUNTIME_ERROR = "runtime_error"
STATUS_CANCELLED = "cancelled"
#: 控制台进程被杀/重启后残留的作业。**只在 UI 侧产生**（CLI 没有这个退出码）：
#: 它的意思是「我们不知道它跑到哪了」，与 `runtime_error`（程序跑完但报错）不同。
#: 混为一谈会让用户以为是产品崩了，而实际是进程被掐断。
STATUS_INTERRUPTED = "interrupted"

#: 终态集合。
TERMINAL_STATUSES = frozenset(
    {
        STATUS_DELIVERED, STATUS_REJECTED, STATUS_INPUT_ERROR, STATUS_RUNTIME_ERROR,
        STATUS_CANCELLED, STATUS_INTERRUPTED,
    }
)

#: 中文状态文案（前端只展示，不参与判定）。
STATUS_LABELS = {
    STATUS_CREATED: "待开始",
    STATUS_QUEUED: "排队中",
    STATUS_RUNNING: "生成中",
    STATUS_DELIVERED: "已交付",
    STATUS_REJECTED: "未通过门禁",
    STATUS_INPUT_ERROR: "输入有误",
    STATUS_RUNTIME_ERROR: "运行失败",
    STATUS_CANCELLED: "已取消",
    STATUS_INTERRUPTED: "已中断",
}

#: 退出码 → 状态（0/1/2/3 的语义由 CLI 契约定义，UI 不重解释）。
EXIT_TO_STATUS = {
    0: STATUS_DELIVERED,
    1: STATUS_REJECTED,
    2: STATUS_INPUT_ERROR,
    3: STATUS_RUNTIME_ERROR,
}


def utc_now() -> str:
    """当前 UTC 时间（ISO 8601，秒级）。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def validate_job_id(job_id: str) -> str:
    """校验作业 ID；不合法直接抛 :class:`ValueError`。"""
    if not isinstance(job_id, str) or not JOB_ID_RE.match(job_id):
        raise ValueError(f"非法作业 ID：{job_id!r}")
    return job_id


def _clean_title(request: str, fallback: str = "未命名任务") -> str:
    text = " ".join((request or "").split())
    if not text:
        return fallback
    return text if len(text) <= 40 else text[:40] + "…"


class JobStore:
    """作业目录的创建、读取、更新与删除（线程安全靠单写者约定）。"""

    def __init__(self, root: Path | str):
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ 路径
    def job_dir(self, job_id: str) -> Path:
        validate_job_id(job_id)
        return self.root / job_id

    def job_path(self, job_id: str, relative: str) -> Path:
        """把作业内相对路径解析为绝对路径，并确保仍在作业目录内。"""
        base = self.job_dir(job_id).resolve()
        candidate = (base / relative).resolve()
        if candidate != base and base not in candidate.parents:
            raise ValueError(f"路径越界：{relative!r}")
        return candidate

    # ------------------------------------------------------------------ 创建
    def create(
        self,
        request: str,
        *,
        expect: Iterable[str] | None = None,
        engine: str = "",
        title: str | None = None,
    ) -> dict[str, Any]:
        job_id = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
        directory = self.job_dir(job_id)
        (directory / "materials").mkdir(parents=True)
        (directory / "output").mkdir()
        (directory / "ui").mkdir()
        (directory / "request.txt").write_text(request if request is not None else "", encoding="utf-8")
        kinds = [kind for kind in (expect or []) if kind]
        if kinds:
            (directory / "expect.json").write_text(
                json.dumps({"artifacts": kinds}, ensure_ascii=False), encoding="utf-8"
            )
        meta: dict[str, Any] = {
            "id": job_id,
            "title": _clean_title(title or request),
            "request": request,
            "expect": kinds,
            "engine": engine,
            "status": STATUS_CREATED,
            "created_at": utc_now(),
            "started_at": None,
            "finished_at": None,
            "exit_code": None,
            "deliverable": None,
            "artifact_count": 0,
            "kinds": [],
            "checks": {"pass": 0, "fail": 0, "not_checked": 0},
            "seconds": None,
            "error": None,
            "cancelled": False,
            "material_count": 0,
        }
        self._write_meta(job_id, meta)
        return meta

    # ------------------------------------------------------------------ 读取
    def get(self, job_id: str) -> dict[str, Any]:
        path = self.job_dir(job_id) / "ui" / "job.json"
        if not path.is_file():
            raise KeyError(f"作业不存在：{job_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    def list(self, limit: int = 100) -> list[dict[str, Any]]:
        jobs: list[dict[str, Any]] = []
        for entry in self.root.iterdir():
            if not entry.is_dir() or not JOB_ID_RE.match(entry.name):
                continue
            meta_path = entry / "ui" / "job.json"
            if not meta_path.is_file():
                continue
            try:
                jobs.append(json.loads(meta_path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        jobs.sort(key=lambda item: item.get("created_at") or "", reverse=True)
        return jobs[:limit]

    # ------------------------------------------------------------------ 更新
    def update(self, job_id: str, **fields: Any) -> dict[str, Any]:
        meta = self.get(job_id)
        meta.update(fields)
        self._write_meta(job_id, meta)
        return meta

    def _write_meta(self, job_id: str, meta: dict[str, Any]) -> None:
        directory = self.job_dir(job_id)
        (directory / "ui").mkdir(exist_ok=True)
        target = directory / "ui" / "job.json"
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(target)

    # ------------------------------------------------------------------ 复制
    def clone(self, job_id: str, *, title: str | None = None) -> dict[str, Any]:
        """复制一个作业（请求 / 类型 / 引擎 / 材料），用于「重新运行」。"""
        source = self.job_dir(job_id)
        meta = self.get(job_id)
        created = self.create(
            meta.get("request") or "",
            expect=meta.get("expect") or [],
            engine=meta.get("engine") or "",
            title=title or meta.get("title"),
        )
        src_materials = source / "materials"
        if src_materials.is_dir():
            shutil.copytree(src_materials, self.job_dir(created["id"]) / "materials", dirs_exist_ok=True)
            count = sum(
                1 for path in (self.job_dir(created["id"]) / "materials").rglob("*") if path.is_file()
            )
            created = self.update(created["id"], material_count=count)
        return created

    # ------------------------------------------------------------------ 删除
    def delete(self, job_id: str) -> None:
        directory = self.job_dir(job_id)
        if directory.exists():
            shutil.rmtree(directory)

    # ------------------------------------------------------------------ 材料
    def add_material(self, job_id: str, relative_name: str, data: bytes) -> dict[str, Any]:
        """写入一个材料文件；``relative_name`` 允许子目录，但不允许越界。"""
        name = (relative_name or "").replace("\\", "/").lstrip("/")
        if not name or name.endswith("/"):
            raise ValueError("材料文件名不能为空")
        segments = [segment for segment in name.split("/") if segment not in ("", ".")]
        if any(segment == ".." for segment in segments):
            raise ValueError(f"材料名不允许包含 ..：{relative_name!r}")
        name = "/".join(segments)
        target = self.job_path(job_id, f"materials/{name}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        meta = self.get(job_id)
        count = sum(1 for path in (self.job_dir(job_id) / "materials").rglob("*") if path.is_file())
        self.update(job_id, material_count=count)
        return {"name": name, "bytes": len(data), "material_count": count}

    def materials(self, job_id: str) -> list[dict[str, Any]]:
        base = self.job_dir(job_id) / "materials"
        items: list[dict[str, Any]] = []
        if not base.exists():
            return items
        for path in sorted(base.rglob("*")):
            if path.is_file():
                items.append(
                    {
                        "name": path.relative_to(base).as_posix(),
                        "bytes": path.stat().st_size,
                    }
                )
        return items
