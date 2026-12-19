"""会话存储：对话、附件、产物版本。

设计要点：

* 一个会话一个目录，``session.json`` 是唯一真相；写盘用临时文件 + rename，
  刷新页面/重启服务都不会看到半截 JSON。
* 附件原样存 ``files/``，产物按版本存 ``artifacts/<aid>/``，删会话即整目录删除。
* 这里**不做**任何生成/解析，只负责「把东西放好、按 id 取回来」。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

SESSION_ID_RE = re.compile(r"^s-\d{8}-\d{6}-[0-9a-f]{4}$")
FILE_ID_RE = re.compile(r"^f-[0-9a-f]{8}$")
ARTIFACT_ID_RE = re.compile(r"^a-[0-9a-f]{8}$")


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _new(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _safe_name(name: str) -> str:
    """只保留文件名本身，挡掉 ``../`` 与路径分隔符。"""
    name = os.path.basename(str(name).replace("\\", "/")).strip()
    name = re.sub(r"[\x00-\x1f]", "", name)
    return name[:120] or "未命名文件"


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


class SessionStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "sessions").mkdir(exist_ok=True)
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ 会话
    def session_dir(self, sid: str) -> Path:
        if not SESSION_ID_RE.match(sid or ""):
            raise ValueError(f"非法会话 id：{sid!r}")
        return self.root / "sessions" / sid

    def create(self, title: str = "") -> dict[str, Any]:
        with self._lock:
            sid = "s-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
            session = {
                "id": sid,
                "title": (title or "新对话").strip()[:40],
                "created_at": now_iso(),
                "updated_at": now_iso(),
                "messages": [],
                "files": [],
                "artifacts": [],
                "pinned": False,
            }
            self.save(session)
            return session

    def list(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        base = self.root / "sessions"
        if not base.is_dir():
            return items
        for entry in base.iterdir():
            if not entry.is_dir() or not SESSION_ID_RE.match(entry.name):
                continue
            try:
                data = json.loads((entry / "session.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            items.append(
                {
                    "id": data.get("id", entry.name),
                    "title": data.get("title") or "新对话",
                    "updated_at": data.get("updated_at", ""),
                    "created_at": data.get("created_at", ""),
                    "message_count": len(data.get("messages") or []),
                    "artifact_count": len(data.get("artifacts") or []),
                    "pinned": bool(data.get("pinned")),
                }
            )
        items.sort(key=lambda item: (item["pinned"], item["updated_at"]), reverse=True)
        return items

    def get(self, sid: str) -> dict[str, Any]:
        with self._lock:
            path = self.session_dir(sid) / "session.json"
            if not path.is_file():
                raise KeyError(f"没有这个会话：{sid}")
            return json.loads(path.read_text(encoding="utf-8"))

    def save(self, session: dict[str, Any]) -> None:
        with self._lock:
            session["updated_at"] = now_iso()
            path = self.session_dir(session["id"]) / "session.json"
            _atomic_write(path, json.dumps(session, ensure_ascii=False, indent=1).encode("utf-8"))

    def delete(self, sid: str) -> None:
        with self._lock:
            directory = self.session_dir(sid)
            if directory.is_dir():
                shutil.rmtree(directory)

    def rename(self, sid: str, title: str) -> dict[str, Any]:
        with self._lock:
            session = self.get(sid)
            session["title"] = _safe_name(title)[:40] or session["title"]
            self.save(session)
            return session

    # ------------------------------------------------------------------ 附件
    def add_file(self, sid: str, filename: str, data: bytes) -> dict[str, Any]:
        with self._lock:
            session = self.get(sid)
            # 同一份文件重复拖进来时复用旧记录：两份一模一样的材料会让
            # 选材变噪（同一句话被引用两次），也让「用了几份材料」说不清。
            for existing in session["files"]:
                if existing.get("size") == len(data) and existing.get("name") == _safe_name(filename):
                    path = self.session_dir(sid) / existing["path"]
                    if path.is_file() and path.read_bytes() == data:
                        return existing
            fid = _new("f")
            safe = _safe_name(filename)
            target = self.session_dir(sid) / "files" / f"{fid}__{safe}"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            record = {
                "id": fid,
                "name": safe,
                "size": len(data),
                "path": str(target.relative_to(self.session_dir(sid))),
                "status": "stored",
                "kind": "",
                "chars": 0,
                "locator": "",
                "error": "",
                "created_at": now_iso(),
            }
            session["files"].append(record)
            self.save(session)
            return record

    def update_file(self, sid: str, fid: str, **fields: Any) -> dict[str, Any]:
        with self._lock:
            session = self.get(sid)
            for record in session["files"]:
                if record["id"] == fid:
                    record.update(fields)
                    self.save(session)
                    return record
            raise KeyError(f"没有这个附件：{fid}")

    def file_path(self, sid: str, fid: str) -> Path:
        session = self.get(sid)
        for record in session["files"]:
            if record["id"] == fid:
                return self.session_dir(sid) / record["path"]
        raise KeyError(f"没有这个附件：{fid}")

    def delete_file(self, sid: str, fid: str) -> None:
        with self._lock:
            session = self.get(sid)
            keep = []
            removed: dict[str, Any] | None = None
            for record in session["files"]:
                if record["id"] == fid:
                    removed = record
                else:
                    keep.append(record)
            if removed is not None:
                try:
                    (self.session_dir(sid) / removed["path"]).unlink(missing_ok=True)
                except OSError:
                    pass
                session["files"] = keep
                self.save(session)

    # ------------------------------------------------------------------ 产物
    def add_artifact(
        self,
        sid: str,
        *,
        source_path: Path,
        name: str,
        kind: str,
        version: int,
        job_id: str = "",
        quality: dict[str, Any] | None = None,
        note: str = "",
        parent: str = "",
        source_name: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            session = self.get(sid)
            aid = _new("a")
            safe = _safe_name(name)
            extension = Path(safe).suffix or Path(source_path).suffix
            if not Path(safe).suffix:
                safe = f"{safe}{extension}"
            target_dir = self.session_dir(sid) / "artifacts" / aid
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / safe
            shutil.copyfile(source_path, target)
            record = {
                "id": aid,
                "name": safe,
                "kind": kind,
                "version": version,
                "path": str(target.relative_to(self.session_dir(sid))),
                "size": target.stat().st_size,
                "sha256": _sha256(target),
                "created_at": now_iso(),
                "job_id": job_id,
                "quality": quality or {},
                "deliverable": bool((quality or {}).get("deliverable")),
                "note": note,
                "parent": parent,
                "source_name": source_name or Path(source_path).name,
                "report": {},
            }
            session["artifacts"].append(record)
            self.save(session)
            return record

    def update_artifact(self, sid: str, aid: str, **fields: Any) -> dict[str, Any]:
        with self._lock:
            session = self.get(sid)
            for record in session["artifacts"]:
                if record["id"] == aid:
                    record.update(fields)
                    self.save(session)
                    return record
            raise KeyError(f"没有这个产物：{aid}")

    def artifact_path(self, sid: str, aid: str) -> Path:
        session = self.get(sid)
        for record in session["artifacts"]:
            if record["id"] == aid:
                return self.session_dir(sid) / record["path"]
        raise KeyError(f"没有这个产物：{aid}")

    def find_artifact(self, session: dict[str, Any], aid: str) -> dict[str, Any] | None:
        for record in session.get("artifacts") or []:
            if record["id"] == aid:
                return record
        return None

    def session_workspace(self, sid: str, name: str) -> Path:
        target = self.session_dir(sid) / name
        target.mkdir(parents=True, exist_ok=True)
        return target


def _sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()
