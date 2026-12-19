"""HTTP 路由：会话、上传、消息、SSE、产物预览与下载、设置与模型探测。"""

from __future__ import annotations

import json
import os
import urllib.parse
from pathlib import Path
from typing import Any

from . import extract, jobs, llm, preview
from .store import SessionStore

DEVICE_KINDS = ("docx", "pdf", "pptx", "xlsx", "txt", "md", "csv", "json", "png", "jpg", "jpeg", "svg")

MODEL_PRESETS = [
    {
        "id": "minicpm5",
        "label": "MiniCPM5-2B（本机轻量推荐 · 8818）",
        "chat_api": "http://127.0.0.1:8818/v1",
        "chat_model": "minicpm5",
    },
    {
        "id": "flint",
        "label": "Flint-40B（强推理模型 · 8761）",
        "chat_api": "http://127.0.0.1:8761/v1",
        "chat_model": "flint",
    },
]


def _engine_list() -> list[dict[str, Any]]:
    try:
        from bonsai_office.model.runtime import ENGINE_REGISTRY

        items = []
        for key, spec in ENGINE_REGISTRY.items():
            items.append({"key": key, "label": getattr(spec, "label", key),
                          "device": getattr(getattr(spec, "device", ""), "value", getattr(spec, "device", ""))})
        return items
    except Exception:  # noqa: BLE001
        return []


class ApiMixin:
    store: SessionStore
    rt: Any
    home: Path
    static_dir: Path
    listen_host: str = "127.0.0.1"
    listen_port: int = 8808

    # ------------------------------------------------------------------ 基础
    def _json(self, data: Any, code: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, code: int, message: str) -> None:
        self._json({"error": message}, code)

    def _read_body(self, limit: int = 80 * 1024 * 1024) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            raise ValueError("文件太大了（超过 80MB）")
        return self.rfile.read(length) if length else b""

    def _parts(self) -> tuple[list[str], dict[str, str]]:
        parsed = urllib.parse.urlparse(self.path)
        query = {key: values[-1] for key, values in urllib.parse.parse_qs(parsed.query).items()}
        return [chunk for chunk in parsed.path.split("/") if chunk], query

    # ------------------------------------------------------------------ 会话
    def _sessions(self, method: str, rest: list[str], query: dict[str, str]) -> None:
        if method == "GET" and not rest:
            items = []
            for item in self.store.list():
                if not item.get("message_count") and not item.get("artifact_count"):
                    if not self.store.get(item["id"]).get("files"):
                        continue
                session = self.store.get(item["id"])
                items.append({"id": item["id"], "title": item.get("title"),
                              "updated_at": item.get("updated_at"),
                              "created_at": item.get("created_at"),
                              "count": item.get("message_count", 0),
                              "messages": item.get("message_count", 0),
                              "artifacts": item.get("artifact_count", 0),
                              "preview": self._preview_line(session)})
            self._json({"sessions": items})
            return
        if method == "POST" and not rest:
            for item in self.store.list():
                if item.get("message_count") or item.get("artifact_count"):
                    continue
                draft = self.store.get(item["id"])
                if draft.get("files"):
                    continue
                self._json({"session": self.rt.snapshot(item["id"])}, 200)
                return
            session = self.store.create()
            self._json({"session": self.rt.snapshot(session["id"])}, 201)
            return
        if not rest:
            self._error(405, "不支持的方法")
            return
        sid = rest[0]
        try:
            self.store.session_dir(sid)
        except ValueError:
            self._error(400, "会话 id 不合法")
            return
        if method == "GET" and len(rest) == 1:
            self._json({"session": self.rt.snapshot(sid)})
            return
        if method == "PATCH" and len(rest) == 1:
            payload = json.loads(self._read_body().decode("utf-8") or "{}")
            title = str(payload.get("title") or "").strip()[:60]
            session = self.store.rename(sid, title) if title else self.store.get(sid)
            self._json({"session": session})
            return
        if method == "DELETE" and len(rest) == 1:
            self.store.delete(sid)
            self._json({"ok": True})
            return
        self._error(404, "没有这个接口")

    @staticmethod
    def _preview_line(session: dict[str, Any]) -> str:
        for message in reversed(session.get("messages") or []):
            if message.get("role") == "user" and message.get("text"):
                return message["text"].strip().replace("\n", " ")[:40]
        return ""

    # ------------------------------------------------------------------ 文件
    def _files(self, method: str, rest: list[str], query: dict[str, str]) -> None:
        sid = rest[0]
        if method == "PUT" and len(rest) == 2:
            name = urllib.parse.unquote(query.get("name") or "") or "未命名文件"
            data = self._read_body()
            if not data:
                self._error(400, "空文件")
                return
            record = self.store.add_file(sid, name, data)
            result = extract.extract(self.store.file_path(sid, record["id"]), record["name"])
            if result.ok:
                record = self.store.update_file(sid, record["id"], status="ok", kind=result.kind,
                                                chars=result.chars, locator=result.locator_unit,
                                                error="")
            else:
                record = self.store.update_file(sid, record["id"], status="failed", kind=result.kind,
                                                chars=0, error=result.error)
            self._json({"file": record})
            return
        if method == "GET" and len(rest) == 3:
            record = next((item for item in self.store.get(sid).get("files") or []
                           if item.get("id") == rest[2]), None)
            self._send_file(self.store.file_path(sid, rest[2]),
                            name=(record or {}).get("name") or "")
            return
        if method == "DELETE" and len(rest) == 3:
            self.store.delete_file(sid, rest[2])
            self._json({"ok": True})
            return
        self._error(404, "没有这个接口")

    # ------------------------------------------------------------------ 产物
    def _artifacts(self, method: str, rest: list[str], query: dict[str, str]) -> None:
        sid, aid = rest[0], rest[2]
        session = self.store.get(sid)
        record = self.store.find_artifact(session, aid)
        if record is None:
            self._error(404, "没有这个产物")
            return
        path = self.store.artifact_path(sid, aid)
        action = rest[3] if len(rest) > 3 else ""
        if method == "GET" and not action:
            self._json({"artifact": record})
            return
        if action == "download":
            self._send_file(path)
            return
        if action == "raw":
            self._send_file(path, inline=True)
            return
        if action == "view" and method == "GET":
            payload = self._view(sid, aid, record, path)
            payload["artifact"] = record
            self._json(payload)
            return
        if action == "page" and method == "GET":
            cache = path.parent / ".preview"
            pdf = preview.ensure_pdf(path, cache)
            if pdf is None:
                self._error(404, "这份文件暂时转不了图片")
                return
            pages = preview.ensure_png_pages(pdf, cache)
            index = int((rest[4] if len(rest) > 4 else "1").split(".")[0])
            if not 1 <= index <= len(pages):
                self._error(404, "没有这一页")
                return
            self._send_file(pages[index - 1], inline=True)
            return
        self._error(404, "没有这个接口")

    def _view(self, sid: str, aid: str, record: dict[str, Any], path: Path) -> dict[str, Any]:
        kind = (record.get("kind") or path.suffix.lstrip(".")).lower()
        suffix = path.suffix.lstrip(".").lower()
        base = f"/api/sessions/{sid}/artifacts/{aid}"
        if kind == "chart" or kind in ("png", "jpg", "jpeg", "svg", "pdf") or suffix in ("png", "jpg", "jpeg", "svg", "pdf"):
            return {"type": "file", "kind": suffix or kind, "url": f"{base}/raw", "count": 1}
        if kind == "xlsx":
            return {"type": "html", "kind": kind, "html": preview.xlsx_html(path), "count": 1}
        cache = path.parent / ".preview"
        pdf = preview.ensure_pdf(path, cache)
        if pdf is None:
            return {"type": "unsupported", "kind": kind, "count": 0}
        pages = preview.ensure_png_pages(pdf, cache)
        return {"type": "images", "kind": kind, "count": len(pages),
                "pages": [f"{base}/page/{index}.png" for index in range(1, len(pages) + 1)]}

    # ------------------------------------------------------------------ 消息
    def _messages(self, method: str, rest: list[str], query: dict[str, str]) -> None:
        sid = rest[0]
        if len(rest) == 3 and rest[2] == "cancel" and method == "POST":
            self._json({"ok": self.rt.cancel(sid)})
            return
        if len(rest) == 3 and rest[2] == "regenerate" and method == "POST":
            try:
                result = self.rt.regenerate(sid)
                self._json(result, 202)
            except ValueError as error:
                self._error(409, str(error))
            return
        if len(rest) == 3 and method == "DELETE":
            ok = self.rt.cancel_queued(sid, rest[2])
            if not ok:
                self._error(404, "未找到可取消的排队消息")
                return
            self._json({"ok": True})
            return
        if method == "POST" and len(rest) == 2:
            payload = json.loads(self._read_body().decode("utf-8") or "{}")
            text = str(payload.get("text") or "").strip()
            file_ids = [str(item) for item in payload.get("file_ids") or []]
            if not text:
                self._error(400, "说点什么再发")
                return
            result = self.rt.start_turn(sid, text, file_ids)
            self._json(result, 202)
            return
        self._error(404, "没有这个接口")

    # ------------------------------------------------------------------ 事件
    def _events(self, query: dict[str, str]) -> None:
        sid = urllib.parse.unquote(query.get("sid") or "")
        since = int(query.get("since") or 0)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        try:
            while True:
                events = self.rt.bus.since(sid, since, timeout=15)
                if not events:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                for event in events:
                    since = event["seq"]
                    payload = json.dumps(event, ensure_ascii=False)
                    self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return

    # ------------------------------------------------------------------ 其他
    def _health(self) -> None:
        model = llm.availability()
        is_local = self.listen_host in ("127.0.0.1", "localhost", "::1")
        self._json({
            "model": model,
            "engines": _engine_list(),
            "default_engine": self.rt.settings.get("engine_key") or os.environ.get("BONSAI_ENGINE_KEY") or "",
            "generator": self.rt.settings.get("generator") or "planner",
            "libreoffice": bool(preview._soffice()),
            "kinds": list(jobs.KIND_EXT),
            "presets": MODEL_PRESETS,
            "deployment": {
                "host": self.listen_host,
                "port": self.listen_port,
                "mode": "local" if is_local else "remote",
            },
        })

    def _settings(self, method: str, rest: list[str] | None = None) -> None:
        if rest == ["test-model"] and method == "POST":
            payload = json.loads(self._read_body().decode("utf-8") or "{}")
            chat_api = str(payload.get("chat_api") or llm.api_base()).strip()
            self._json(llm.probe_models(chat_api))
            return
        if method == "GET":
            self._json({
                "settings": self.rt.settings,
                "effective": {
                    "chat_api": llm.api_base(),
                    "chat_model": llm.model_name(),
                    "generator": self.rt.settings.get("generator") or "planner",
                    "engine_key": self.rt.settings.get("engine_key") or os.environ.get("BONSAI_ENGINE_KEY") or "",
                },
                "engines": _engine_list(),
                "model": llm.availability(),
                "presets": MODEL_PRESETS,
            })
            return
        if method == "POST":
            payload = json.loads(self._read_body().decode("utf-8") or "{}")
            updated = self.rt.apply_settings(payload)
            target = self.home / "settings.json"
            target.write_text(json.dumps(updated, ensure_ascii=False, indent=2), encoding="utf-8")
            self._json({"settings": updated, "model": llm.availability()})
            return
        self._error(405, "不支持的方法")

    # ------------------------------------------------------------------ 分发
    def _dispatch(self, method: str) -> None:
        parts, query = self._parts()
        if parts[:2] == ["api", "health"]:
            self._health()
            return
        if parts[:2] == ["api", "settings"]:
            self._settings(method, parts[2:])
            return
        if parts[:2] == ["api", "events"]:
            self._events(query)
            return
        if parts[:2] == ["api", "sessions"]:
            rest = parts[2:]
            if len(rest) >= 2 and rest[1] == "files":
                self._files(method, rest, query)
                return
            if len(rest) >= 2 and rest[1] == "artifacts":
                self._artifacts(method, rest, query)
                return
            if len(rest) >= 2 and rest[1] == "messages":
                self._messages(method, rest, query)
                return
            self._sessions(method, rest, query)
            return
        self._error(404, "没有这个接口")

    def _route(self, method: str) -> None:
        try:
            self._dispatch(method)
        except Exception as error:  # noqa: BLE001 —— 接口异常也要回一句人话
            try:
                self._json({"error": f"{type(error).__name__}: {error}"}, 500)
            except Exception:
                pass
