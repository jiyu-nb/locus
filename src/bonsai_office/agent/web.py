"""把路由挂到 HTTP 服务器上，并负责静态文件。"""

from __future__ import annotations

import json
import mimetypes
import os
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

if os.name == "nt":
    import msvcrt
else:
    import fcntl

from .api import ApiMixin
from .store import now_iso

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
    ".map": "application/json; charset=utf-8",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".txt": "text/plain; charset=utf-8",
}


class Handler(ApiMixin, BaseHTTPRequestHandler):
    server_version = "BonsaiAgent/0.1"
    protocol_version = "HTTP/1.1"
    store = None
    rt = None
    home = Path(".")
    static_dir = Path(".")

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/api/"):
            self._route("GET")
        else:
            self._static()

    def do_POST(self) -> None:  # noqa: N802
        self._route("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._route("PUT")

    def do_PATCH(self) -> None:  # noqa: N802
        self._route("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802
        self._route("DELETE")

    def _static(self) -> None:
        rel = self.path.split("?")[0].lstrip("/") or "index.html"
        if rel.startswith("static/"):
            rel = rel[len("static/"):]
        target = (self.static_dir / rel).resolve()
        try:
            target.relative_to(self.static_dir.resolve())
        except ValueError:
            self.send_error(403)
            return
        if not target.is_file():
            target = self.static_dir / "index.html"
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", MIME.get(target.suffix, "application/octet-stream"))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path, inline: bool = False, name: str = "") -> None:
        """把磁盘文件回给浏览器：下载用 attachment，预览图/页图用 inline。

        产物下载与 PPT 预览页图都走这里；文件名可能含中文，按 RFC 5987 编码，
        不给非 ASCII 字符留裸路径。
        """
        target = Path(path)
        if not target.is_file():
            self._error(404, "文件不在了")
            return
        body = target.read_bytes()
        shown = name or target.name
        mime = mimetypes.guess_type(shown)[0] or "application/octet-stream"
        disposition = "inline" if inline else "attachment"
        quoted = urllib.parse.quote(shown)
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Disposition", f"{disposition}; filename*=UTF-8''{quoted}")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args: Any) -> None:  # 静音访问日志
        return


def acquire_lock(home: Path):
    home.mkdir(parents=True, exist_ok=True)
    handle = (home / ".lock").open("a+")
    try:
        if os.name == "nt":
            handle.seek(0)
            if handle.tell() == 0 and (home / ".lock").stat().st_size == 0:
                handle.write(" ")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise SystemExit(f"这个数据目录已被另一个服务占用：{home}")
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    return handle


def recover_running(store) -> int:
    """上次进程被关掉时留下的「生成中」消息，改成如实的中断状态。"""
    count = 0
    for summary in store.list():
        session = store.get(summary["id"])
        changed = False
        for message in session.get("messages") or []:
            if message.get("status") == "queued":
                message["status"] = "unsent"
                changed = True
            elif message.get("status") == "running":
                message["status"] = "interrupted"
                message.setdefault("blocks", []).append(
                    {"id": f"b-{message['id'][-6:]}", "type": "text",
                     "text": "这次运行被中断了（服务重启）。可以再发一次，我会接着做。"})
                changed = True
        if changed:
            session["updated_at"] = now_iso()
            store.save(session)
            count += 1
    return count


def serve(*, store, rt, home: Path, static_dir: Path, host: str, port: int,
          allow_client: str | None = None) -> ThreadingHTTPServer:
    class WorkbenchHandler(Handler):
        def parse_request(self) -> bool:
            if not super().parse_request():
                return False
            if allow_client is None:
                return True
            authority = f"{host}:{port}"
            origin = self.headers.get("Origin")
            if self.headers.get("Host") != authority or (origin and origin != f"http://{authority}"):
                self.send_error(403, "Use the preview address directly")
                return False
            return True

    class WorkbenchServer(ThreadingHTTPServer):
        def verify_request(self, request, client_address) -> bool:
            return allow_client is None or client_address[0] == allow_client

    WorkbenchHandler.store = store
    WorkbenchHandler.rt = rt
    WorkbenchHandler.home = Path(home)
    WorkbenchHandler.static_dir = Path(static_dir)
    WorkbenchHandler.listen_host = host
    WorkbenchHandler.listen_port = port
    httpd = WorkbenchServer((host, port), WorkbenchHandler)
    httpd.daemon_threads = True
    return httpd
