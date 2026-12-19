"""本地 Agent 控制台服务：静态前端 + JSON API + SSE。

只依赖标准库（目标机器离线，不能假设能 ``pip install fastapi``）。
所有**生成行为**都在 CLI 子进程里，本模块不 import 生成链路 ——
这样「有 UI」与「没 UI」的产物字节完全一致。

安全边界（原型期）：

* 默认只绑定 ``127.0.0.1``；
* 所有作业路径经 :meth:`JobStore.job_path` 校验，拒绝目录穿越；
* 上传大小上限 200 MB/文件，材料只写入 ``materials/``。
"""

from __future__ import annotations

import html
import json
import mimetypes
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from bonsai_office import __version__
from bonsai_office.config import PROJECT_ROOT
from bonsai_office.webui.runner import (
    JobRunner,
    _artifact_entries,
    _count_checks,
    _report_brief,
)
from bonsai_office.webui.labels import CHECK_LABELS, describe
from bonsai_office.webui.samples import list_samples, load_sample
from bonsai_office.webui.store import (
    STATUS_DELIVERED,
    STATUS_INTERRUPTED,
    STATUS_LABELS,
    STATUS_QUEUED,
    STATUS_REJECTED,
    STATUS_RUNTIME_ERROR,
    STATUS_RUNNING,
    TERMINAL_STATUSES,
    JobStore,
    utc_now,
    validate_job_id,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_UPLOAD_BYTES = 200 * 1024 * 1024


class PayloadTooLarge(Exception):
    """请求体超过上限：必须回 413 并说人话，不能退化成 500 内部错误。"""
DEFAULT_HOME = Path.home() / ".bonsai-office" / "ui"

_SOFFICE_LOCK = threading.Lock()


_GPU_UTIL_CACHE: dict[str, Any] = {"at": 0.0, "value": None}
_GPU_NAME_CACHE: dict[str, Any] = {"at": 0.0, "value": None}


def gpu_utilization() -> int | None:
    """当前 GPU 利用率（%）。读不到就返回 None —— 只是提示，绝不阻塞。

    为什么要有：本机可能同时有别的推理在跑（评测/常驻服务），此时生成会明显变慢。
    界面必须**提前说明**「现在慢是因为 GPU 被别人占着」，否则用户会以为程序坏了。
    """
    now = time.monotonic()
    if now - float(_GPU_UTIL_CACHE["at"]) < 5.0:
        return _GPU_UTIL_CACHE["value"]  # type: ignore[return-value]
    value: int | None = None
    smi = shutil.which("nvidia-smi")
    if smi:
        try:
            output = subprocess.run(
                [smi, "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            ).stdout.strip()
            first = output.splitlines()[0] if output else ""
            if first.isdigit():
                value = int(first)
        except (OSError, subprocess.SubprocessError):
            value = None
    _GPU_UTIL_CACHE["at"] = now
    _GPU_UTIL_CACHE["value"] = value
    return value


def engine_options(gpu: str | None) -> list[dict[str, Any]]:
    """可选的推理引擎：**可用性按真实文件判定**，不让用户选一个必然失败的引擎。

    只读 ``ENGINE_REGISTRY`` 里的相对路径，不 import 生成链路、不加载模型。
    """
    # B14：「自动」不能恒为可用 —— 默认引擎缺文件时用户选了必然失败。
    auto_option: dict[str, Any] = {
        "key": "",
        "label": "自动（按本机可用引擎）",
        "available": False,
        "missing": ["本机没有可用引擎"],
        "resolved": "",
    }
    options: list[dict[str, Any]] = [auto_option]
    try:  # 延迟导入：避免 UI 启动时拉起模型层
        from bonsai_office.model.runtime import DEFAULT_ENGINE_KEY, ENGINE_REGISTRY
    except Exception:  # pragma: no cover - 模型层不可用时 UI 仍要能起
        auto_option["available"] = True
        auto_option["missing"] = []
        return options
    labels = {
        "minicpm5-2b-q4km-cuda": "CUDA（NVIDIA GPU）",
        "minicpm5-2b-q4km-cpu": "CPU（兼容模式，慢）",
    }
    for key, label in labels.items():
        spec = ENGINE_REGISTRY.get(key)
        if spec is None:  # pragma: no cover
            continue
        missing: list[str] = []
        for relpath in (spec.engine_relpath, spec.model_relpath):
            if not (PROJECT_ROOT / relpath).is_file():
                missing.append(relpath)
        if key == "minicpm5-2b-q4km-cuda" and not gpu:
            missing.append("GPU（nvidia-smi 未报告可用设备）")
        options.append(
            {
                "key": key,
                "label": label,
                "available": not missing,
                "missing": missing,
                "default": key == DEFAULT_ENGINE_KEY,
            }
        )
    # 推荐：有可用 GPU 就走 CUDA（同一模型，快一个数量级）；否则构建默认
    recommended = next(
        (
            item["key"]
            for item in options
            if item["key"] == "minicpm5-2b-q4km-cuda" and item["available"]
        ),
        "",
    )
    for item in options:
        item["recommended"] = bool(item["key"]) and item["key"] == recommended
    # 「自动」解析成这台机器上真能跑的引擎（提交时由 resolve_engine_key 落地）
    usable = [item for item in options if item["key"] and item["available"]]
    if usable:
        # 自动 = 本机可用的推荐引擎（CUDA 优先）；没有推荐才退回构建默认。
        chosen = next((item for item in usable if item["key"] == recommended), None)
        if chosen is None:
            chosen = next((item for item in usable if item["default"]), usable[0])
        auto_option["available"] = True
        auto_option["missing"] = []
        auto_option["resolved"] = chosen["key"]
        auto_option["label"] = f"自动（本机可用：{chosen['label']}）"
    return options


def resolve_engine_key(key: str) -> str:
    """空键 = 自动 ⇒ 解析成本机可用引擎；解析不出来就交回空键（让 CLI 报它自己的错）。"""
    if key:
        return key
    for item in engine_options(gpu_probe()):
        if item.get("key") == "":
            return str(item.get("resolved") or "")
    return ""


def _json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = f"BonsaiOfficeUI/{__version__}"
    protocol_version = "HTTP/1.1"

    store: JobStore
    runner: JobRunner

    # ------------------------------------------------------------------ 基础
    def log_message(self, fmt: str, *args: Any) -> None:  # pragma: no cover - 降噪
        sys.stderr.write("[ui] %s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, code: int, body: bytes, content_type: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        # ★extra 要能**覆盖**默认头（否则会出现两个 Cache-Control：
        #   默认 no-store + 静态资源的 immutable，浏览器行为看谁先到 —— 不可接受）。
        merged = {"Cache-Control": "no-store", **(extra or {})}
        for key, value in merged.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(self, payload: Any, code: int = 200) -> None:
        self._send(code, _json_bytes(payload), "application/json; charset=utf-8")

    def _error(self, code: int, message: str) -> None:
        self._send_json({"error": message, "code": code}, code)

    def handle_one_request(self) -> None:  # noqa: D401
        """每个请求开始时**清空**请求体缓存。

        ## 为什么必须在这里清（真实数据损坏，验收 B1）

        `BaseHTTPRequestHandler` 的实例在 `protocol_version = "HTTP/1.1"`
        （keep-alive）下**跨请求复用**。`_body_cache` 挂在 `self` 上，
        于是缓存会活到下一条请求：浏览器先 `POST /api/jobs`（请求体是
        创建 JSON），紧接着在**同一条连接**上 `PUT /api/jobs/<id>/materials`
        —— 第一个 PUT 读到的仍是上一条的 JSON，上传的 7,992 B 材料被静默
        换成 120 B 的请求体；且真正的 2,400 B 从未被读走，连接被撑坏，
        下一个请求回 501。

        生产历史已中两例（材料名对、内容错、界面无提示）。本修复把缓存
        的生存期钉死在「一个请求」内。
        """
        self._body_cache = None
        super().handle_one_request()

    def _read_body(self) -> bytes:
        """读取并**缓存**请求体；同一请求内可多次调用（跨请求必须不用旧值）。"""
        cached = getattr(self, "_body_cache", None)
        if cached is not None:
            return cached
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_UPLOAD_BYTES:
            self._body_cache = b""
            raise PayloadTooLarge(
                f"材料太大：{length / 1024 / 1024:.1f} MB，单个文件上限 "
                f"{MAX_UPLOAD_BYTES // 1024 // 1024} MB"
            )
        self._body_cache = self.rfile.read(length) if length else b""
        return self._body_cache

    def _read_json(self) -> dict[str, Any]:
        raw = self._read_body()
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    # ------------------------------------------------------------------ 路由
    def do_GET(self) -> None:  # noqa: N802
        try:
            self._route_get()
        except BrokenPipeError:  # pragma: no cover - 客户端断开
            pass
        except Exception as error:  # pragma: no cover - 兜底
            traceback.print_exc()
            self._error(500, f"服务器内部错误：{error!r}")

    def do_POST(self) -> None:  # noqa: N802
        try:
            self._read_body()
            self._route_post()
        except PayloadTooLarge as error:
            self.close_connection = True
            self._error(413, str(error))
        except Exception as error:  # pragma: no cover
            traceback.print_exc()
            self._error(500, f"服务器内部错误：{error!r}")

    def do_PUT(self) -> None:  # noqa: N802
        try:
            self._read_body()
            self._route_put()
        except PayloadTooLarge as error:
            self.close_connection = True
            self._error(413, str(error))
        except Exception as error:  # pragma: no cover
            traceback.print_exc()
            self._error(500, f"服务器内部错误：{error!r}")

    def do_DELETE(self) -> None:  # noqa: N802
        try:
            self._read_body()
            self._route_delete()
        except Exception as error:  # pragma: no cover
            traceback.print_exc()
            self._error(500, f"服务器内部错误：{error!r}")

    # ------------------------------------------------------------------ GET
    def _route_get(self) -> None:
        if urlparse(self.path).path == "/api/samples":
            return self._send_json({"samples": list_samples()})
        if urlparse(self.path).path == "/api/checks":
            # 检查项的人话词条：界面据此显示中文名与「没过怎么办」。
            # 判据仍在 gates/，这张表只解释，不参与判定。
            return self._send_json({"checks": {k: describe(k) for k in CHECK_LABELS}})

        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            return self._serve_static("index.html")
        if path.startswith("/static/"):
            return self._serve_static(path[len("/static/") :])

        if path == "/api/health":
            return self._send_json(self._health())
        if path == "/api/jobs":
            return self._send_json({"jobs": self.store.list()})

        parts = [unquote(part) for part in path.strip("/").split("/")]
        if len(parts) >= 3 and parts[0] == "api" and parts[1] == "jobs":
            job_id = parts[2]
            try:
                validate_job_id(job_id)
            except ValueError as error:
                return self._error(400, str(error))
            if len(parts) == 3:
                return self._job_detail(job_id)
            action = parts[3]
            if action == "events":
                return self._sse(job_id, since=int((query.get("since") or ["0"])[0]))
            if action == "report":
                return self._job_report(job_id)
            if action == "artifact":
                return self._job_file(job_id, (query.get("name") or [""])[0], download=True)
            if action == "preview":
                return self._job_preview(job_id, (query.get("name") or [""])[0], thumb=bool(query.get("thumb")))
            if action == "log":
                return self._job_log(job_id, (query.get("source") or ["run"])[0])
        return self._error(404, f"未找到：{path}")

    def _health(self) -> dict[str, Any]:
        gpu = None
        try:
            output = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if output.returncode == 0 and output.stdout.strip():
                gpu = output.stdout.strip().splitlines()[0]
        except (OSError, subprocess.SubprocessError):
            gpu = None
        return {
            "ok": True,
            "version": __version__,
            "python": sys.version.split()[0],
            "root": str(PROJECT_ROOT),
            "home": str(self.store.root),
            "gpu": gpu,
            "libreoffice": bool(shutil.which("soffice") or shutil.which("libreoffice")),
            "pdftoppm": bool(shutil.which("pdftoppm")),
            "busy": self.runner.is_busy(),
            "gpu_util": gpu_utilization(),
            "status_labels": STATUS_LABELS,
            "engines": engine_options(gpu),
        }

    def _serve_static(self, name: str) -> None:
        candidate = (STATIC_DIR / name).resolve()
        if STATIC_DIR not in candidate.parents and candidate != STATIC_DIR:
            return self._error(404, "静态文件不存在")
        if not candidate.is_file():
            return self._error(404, "静态文件不存在")
        content_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in {"application/javascript", "application/json"}:
            content_type += "; charset=utf-8"
        body = candidate.read_bytes()
        if candidate.name == "index.html":
            # ★升级陷阱（实测踩到）：改了 app.js 但浏览器还在跑缓存里的旧版本，
            #   界面看起来「新功能没生效」。⇒ 入口 HTML 里给静态资源带
            #   **内容指纹**（取静态文件最大 mtime）；资源本身可长缓存。
            body = body.replace(b"__ASSET_VERSION__", asset_version().encode("ascii"))
            self._send(200, body, content_type, extra={"Cache-Control": "no-cache"})
            return
        self._send(200, body, content_type, extra={"Cache-Control": "public, max-age=31536000, immutable"})

    def _job_detail(self, job_id: str) -> None:
        try:
            meta = self.store.get(job_id)
        except KeyError as error:
            return self._error(404, str(error))
        report = self._load_report(job_id)
        artifacts = _artifact_entries(self.store.job_dir(job_id), report) if report else []
        if report:
            meta["checks"] = _count_checks(report)
        payload = {
            "job": meta,
            "materials": self.store.materials(job_id),
            "artifacts": artifacts,
            "report": _report_brief(report) if report else None,
        }
        self._send_json(payload)

    def _load_report(self, job_id: str) -> dict[str, Any] | None:
        path = self.store.job_dir(job_id) / "output" / "quality-report.json"
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _job_report(self, job_id: str) -> None:
        report = self._load_report(job_id)
        if report is None:
            return self._error(404, "质量报告尚未生成")
        self._send_json(report)

    def _job_file(self, job_id: str, name: str, *, download: bool) -> None:
        try:
            path = self.store.job_path(job_id, f"output/{name}")
        except ValueError as error:
            return self._error(400, str(error))
        if not path.is_file():
            return self._error(404, "产物不存在")
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        extra = {}
        if download:
            extra["Content-Disposition"] = f'attachment; filename="{path.name}"'
        self._send(200, path.read_bytes(), content_type, extra)

    def _job_log(self, job_id: str, source: str) -> None:
        mapping = {
            "run": self.store.job_dir(job_id) / "output" / "run.log",
            "stdout": self.store.job_dir(job_id) / "ui" / "stdout.log",
            "stderr": self.store.job_dir(job_id) / "ui" / "stderr.log",
        }
        path = mapping.get(source)
        if path is None:
            return self._error(400, f"未知日志来源：{source}")
        if not path.is_file():
            return self._send(200, b"", "text/plain; charset=utf-8")
        self._send(200, path.read_bytes(), "text/plain; charset=utf-8")

    # ------------------------------------------------------------------ 预览
    def _job_preview(self, job_id: str, name: str, *, thumb: bool) -> None:
        try:
            source = self.store.job_path(job_id, f"output/{name}")
        except ValueError as error:
            return self._error(400, str(error))
        if not source.is_file():
            return self._error(404, "产物不存在")
        suffix = source.suffix.lower()
        cache = self.store.job_dir(job_id) / "ui" / "preview"
        cache.mkdir(parents=True, exist_ok=True)
        try:
            if suffix == ".svg":
                return self._send(200, source.read_bytes(), "image/svg+xml; charset=utf-8")
            if suffix in {".png", ".jpg", ".jpeg", ".gif"}:
                return self._send(200, source.read_bytes(), mimetypes.guess_type(source.name)[0] or "image/png")
            if suffix == ".pdf":
                return self._send(200, source.read_bytes(), "application/pdf")
            if suffix == ".xlsx":
                return self._send(200, _xlsx_html(source).encode("utf-8"), "text/html; charset=utf-8")
            if suffix in {".docx", ".pptx"}:
                pdf = _ensure_pdf(source, cache)
                if pdf is None:
                    return self._error(500, "预览转换失败（LibreOffice 不可用？）")
                if thumb:
                    png = _ensure_png(pdf, cache)
                    if png is None:
                        return self._error(500, "缩略图生成失败（pdftoppm 不可用？）")
                    return self._send(200, png.read_bytes(), "image/png")
                return self._send(200, pdf.read_bytes(), "application/pdf")
            return self._error(415, f"该类型不支持预览：{suffix or '未知'}")
        except subprocess.TimeoutExpired:
            return self._error(504, "预览转换超时")

    # ------------------------------------------------------------------ POST
    def _route_post(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/api/jobs":
            payload = self._read_json()
            sample_key = str(payload.get("sample") or "").strip()
            if sample_key:
                sample = load_sample(sample_key)
                if sample is None:
                    return self._error(404, f"没有这个示例：{sample_key}")
                engine = str(payload.get("engine") or "").strip()
                if not engine:
                    # ★示例默认走推荐引擎（见 recommended_engine_key 的实测表）：
                    #   CPU 引擎做 pptx 会只出封面页，拿它当「第一印象」不诚实。
                    engine = recommended_engine_key()
                meta = self.store.create(
                    str(sample["request"]),
                    expect=list(sample["expect"]),  # type: ignore[arg-type]
                    engine=engine,
                )
                for name, data in sample["materials"]:  # type: ignore[union-attr]
                    self.store.add_material(meta["id"], name, data)
                meta = self.store.get(meta["id"])
                if payload.get("start"):
                    meta = self.runner.submit(meta["id"])
                return self._send_json({"job": meta}, 201)
            request = str(payload.get("request") or "").strip()
            if not request:
                return self._error(400, "请求不能为空")
            expect = payload.get("expect") or []
            if not isinstance(expect, list):
                return self._error(400, "expect 必须是数组")
            allowed = {"docx", "pptx", "xlsx", "chart"}
            expect = [kind for kind in expect if kind in allowed]
            engine = resolve_engine_key(str(payload.get("engine") or "").strip())
            meta = self.store.create(request, expect=expect, engine=engine)
            return self._send_json({"job": meta}, 201)

        parts = [unquote(part) for part in path.strip("/").split("/")]
        if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "start":
            job_id = parts[2]
            try:
                meta = self.store.get(job_id)
            except (KeyError, ValueError) as error:
                return self._error(404, str(error))
            if meta.get("status") == STATUS_RUNNING:
                return self._error(409, "作业正在运行")
            if not (self.store.job_dir(job_id) / "request.txt").read_text(encoding="utf-8").strip():
                return self._error(400, "请求不能为空")
            meta = self.runner.submit(job_id)
            return self._send_json({"job": meta})
        if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "rerun":
            job_id = parts[2]
            try:
                self.store.get(job_id)
                created = self.store.clone(job_id)
            except (KeyError, ValueError) as error:
                return self._error(404, str(error))
            return self._send_json({"job": created}, 201)
        if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "cancel":
            job_id = parts[2]
            try:
                self.store.get(job_id)
            except (KeyError, ValueError) as error:
                return self._error(404, str(error))
            cancelled = self.runner.cancel(job_id)
            return self._send_json({"cancelled": cancelled})
        return self._error(404, f"未找到：{path}")

    # ------------------------------------------------------------------ PUT
    def _route_put(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        parts = [unquote(part) for part in parsed.path.strip("/").split("/")]
        if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "materials":
            job_id = parts[2]
            try:
                self.store.get(job_id)
            except (KeyError, ValueError) as error:
                return self._error(404, str(error))
            name = (query.get("name") or [""])[0]
            if not name:
                return self._error(400, "缺少材料文件名")
            data = self._read_body()
            try:
                result = self.store.add_material(job_id, name, data)
            except ValueError as error:
                return self._error(400, str(error))
            return self._send_json(result, 201)
        return self._error(404, f"未找到：{parsed.path}")

    # ------------------------------------------------------------------ DELETE
    def _route_delete(self) -> None:
        parts = [unquote(part) for part in urlparse(self.path).path.strip("/").split("/")]
        if len(parts) == 3 and parts[:2] == ["api", "jobs"]:
            job_id = parts[2]
            try:
                meta = self.store.get(job_id)
            except (KeyError, ValueError) as error:
                return self._error(404, str(error))
            if meta.get("status") in {STATUS_RUNNING, STATUS_QUEUED}:
                return self._error(409, "作业正在运行或排队，先在任务页点「取消」，结束再删除")
            # 草稿（created，没执行过）与终态都直接删；旧实现在这里对所有非终态回 409，
            # 而 /cancel 对 created 返回 cancelled:false ⇒ 草稿永远删不掉。
            self.store.delete(job_id)
            return self._send_json({"deleted": True})
        return self._error(404, "未找到")

    # ------------------------------------------------------------------ SSE
    def _sse(self, job_id: str, since: int = 0) -> None:
        try:
            self.store.get(job_id)
        except (KeyError, ValueError) as error:
            return self._error(404, str(error))
        bus = self.runner.bus(job_id)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        subscriber = bus.subscribe()
        try:
            for event in bus.snapshot(since):
                self.wfile.write(b"data: " + _json_bytes(event) + b"\n\n")
            self.wfile.flush()
            while True:
                try:
                    event = subscriber.get(timeout=15)
                except Exception:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                self.wfile.write(b"data: " + _json_bytes(event) + b"\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            bus.unsubscribe(subscriber)

    # ------------------------------------------------------------------ HEAD
    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()


def _xlsx_html(path: Path) -> str:
    """把工作簿首个工作表渲染成只读 HTML 表格（预览用）。"""
    try:
        from openpyxl import load_workbook
    except ImportError:  # pragma: no cover - openpyxl 是项目依赖
        return "<p>未安装 openpyxl，无法预览表格。</p>"
    workbook = load_workbook(filename=path, read_only=True, data_only=True)
    sheet = workbook.worksheets[0]
    rows: list[str] = []
    max_rows, max_cols = 300, 40
    for row_index, row in enumerate(sheet.iter_rows(values_only=True)):
        if row_index >= max_rows:
            rows.append(f"<tr><td colspan='{max_cols}'>…（仅预览前 {max_rows} 行）</td></tr>")
            break
        cells = []
        for value in row[:max_cols]:
            text = "" if value is None else str(value)
            cells.append(f"<td>{html.escape(text)}</td>")
        rows.append("<tr>" + "".join(cells) + "</tr>")
    workbook.close()
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<style>body{font-family:system-ui,'PingFang SC','Microsoft YaHei',sans-serif;"
        "margin:16px;color:#1f2328}table{border-collapse:collapse;font-size:13px}"
        "td{border:1px solid #e3e1da;padding:6px 10px;white-space:nowrap}"
        "tr:first-child td{background:#f3f1ea;font-weight:600}</style></head><body>"
        f"<h3>{html.escape(path.name)} · {html.escape(sheet.title)}</h3><table>{''.join(rows)}</table>"
        "</body></html>"
    )


def _ensure_pdf(source: Path, cache: Path) -> Path | None:
    """用 LibreOffice 把 docx/pptx 转成 PDF（带缓存）。"""
    target = cache / (source.stem + ".pdf")
    if target.is_file() and target.stat().st_mtime >= source.stat().st_mtime:
        return target
    binary = shutil.which("soffice") or shutil.which("libreoffice")
    if not binary:
        return None
    with _SOFFICE_LOCK:
        if target.is_file() and target.stat().st_mtime >= source.stat().st_mtime:
            return target
        env = dict(os.environ)
        env.setdefault("HOME", str(cache))
        subprocess.run(
            [binary, "--headless", "--norestore", "--convert-to", "pdf", "--outdir", str(cache), str(source)],
            capture_output=True,
            timeout=180,
            env=env,
        )
    return target if target.is_file() else None


def _ensure_png(pdf: Path, cache: Path) -> Path | None:
    """取 PDF 第一页做缩略图（pdftoppm）。"""
    prefix = cache / (pdf.stem + "-thumb")
    target = prefix.with_suffix(".png")
    if target.is_file() and target.stat().st_mtime >= pdf.stat().st_mtime:
        return target
    binary = shutil.which("pdftoppm")
    if not binary:
        return None
    subprocess.run(
        [binary, "-png", "-singlefile", "-r", "80", "-f", "1", "-l", "1", str(pdf), str(prefix)],
        capture_output=True,
        timeout=120,
    )
    return target if target.is_file() else None


def make_server(host: str, port: int, store: JobStore, runner: JobRunner) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"store": store, "runner": runner})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def acquire_home_lock(root: Path) -> Path | None:
    """单实例锁：同一个作业目录只允许一个控制台进程。

    ## 为什么必须有（真实事故）

    验收侧曾另起一个实例（`--port 8766`、不传 `--home`）⇒ 两个进程共享
    `~/.bonsai-office/ui`，各自从同一队列取作业，**同一个作业目录被两个进程
    同时执行**（实测两条 `bonsai_office.cli run` 并行），状态互相覆盖、
    「排队中」永远不动的假象。

    ## 规则

    * 锁文件：`<home>/.console.lock`，内容 = pid；
    * 已存在且 pid 仍存活 ⇒ 返回 None（调用方应拒绝启动）；
    * 已存在但 pid 已死（异常退出残留）⇒ 视为过期，接管；
    * 拿不到锁时**不静默继续**（宪法 6.3 fail-closed）。
    """
    root.mkdir(parents=True, exist_ok=True)
    lock = root / ".console.lock"
    for _ in range(2):
        try:
            handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            try:
                pid = int(lock.read_text(encoding="utf-8").strip() or 0)
            except (OSError, ValueError):
                pid = 0
            if pid and _pid_alive(pid):
                return None
            try:
                lock.unlink()
            except OSError:
                return None
            continue
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(str(os.getpid()))
        return lock
    return None


def recover_stale_jobs(store: "JobStore") -> int:
    """把上次进程崩溃/被杀时残留的作业标成「运行失败」，并清理 run.lock。

    ## 为什么必须有

    控制台是本地进程，用户会 `Ctrl-C`、会关终端、会 `kill`。如果不做恢复，
    这些作业会永远停在「生成中 / 排队中」：前端 SSE 一直重连、侧栏永远有个
    转圈的状态，用户以为程序还在跑。**状态必须反映现实**（宪法 6.3）。
    """
    fixed = 0
    for meta in store.list():
        if meta.get("status") not in (STATUS_RUNNING, STATUS_QUEUED):
            continue
        job_id = meta["id"]
        try:
            (store.job_dir(job_id) / "ui" / "run.lock").unlink()
        except OSError:
            pass

        # ★先看磁盘上的**质量报告**：CLI 可能已经把门禁跑完并写出报告，
        #   只是控制台进程在收尾时被掐断（实测 job 20261114-024725：产物与
        #   报告都在，界面却显示「已中断」+「未通过门禁」，自相矛盾）。
        #   状态必须反映现实：有报告 ⇒ 按报告落 delivered / rejected。
        report = _read_report_file(store, job_id)
        if report is not None:
            delivered = bool(report.get("deliverable"))
            artifacts = report.get("artifacts") or []
            counts = {"pass": 0, "fail": 0, "not_checked": 0}
            for artifact in artifacts:
                for check in artifact.get("checks") or []:
                    status_key = str(check.get("status") or "")
                    if status_key in counts:
                        counts[status_key] += 1
            store.update(
                job_id,
                status=STATUS_DELIVERED if delivered else STATUS_REJECTED,
                deliverable=delivered,
                exit_code=0 if delivered else 1,
                checks=counts,
                artifact_count=len(artifacts),
                finished_at=report.get("finished_at") or utc_now(),
                error=None,
            )
            fixed += 1
            continue

        store.update(
            job_id,
            status=STATUS_INTERRUPTED,
            exit_code=None,
            error="控制台进程已重启，上次运行没有跑完（可直接点「重新运行」）",
            finished_at=utc_now(),
        )
        fixed += 1
    return fixed


def _read_report_file(store: "JobStore", job_id: str) -> dict[str, Any] | None:
    """读磁盘上的 `output/quality-report.json`（不存在或读不动 ⇒ None）。"""
    try:
        path = store.job_path(job_id, "output/quality-report.json")
    except ValueError:
        return None
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def asset_version() -> str:
    """静态资源指纹：取 static/ 下最大 mtime。改过任何一个文件就换 URL。"""
    try:
        stamps = [path.stat().st_mtime for path in STATIC_DIR.rglob("*") if path.is_file()]
    except OSError:  # pragma: no cover
        return "0"
    return str(int(max(stamps))) if stamps else "0"


def recommended_engine_key() -> str:
    """这台机器上「跑得动且质量最好」的引擎键；都没有 ⇒ 空串（交给 CLI 默认）。

    ★为什么示例必须用它（实测 2026-11-14，同一提示词同一材料）：

    | 引擎 | 结果 |
    |---|---|
    | CUDA | exit 0，6 页，11 项门禁全过（示例的「好样子」） |
    | CPU  | exit 1，**只产出封面页**，`content_amount` 拒交（3/3 复现） |

    交付默认是 CPU（目标笔记本没有 GPU），但示例的职责是展示**产品能做到什么**；
    拿一根质量明显打折的引擎做「第一印象」是不诚实的展示。故示例默认走推荐引擎，
    并在作业卡里写明用的是哪个引擎 —— 用户自己建的任务仍按 CLI 默认（CPU）。
    """
    for item in engine_options(gpu_probe()):
        if item.get("recommended") and item.get("available"):
            return str(item["key"])
    return ""


def gpu_probe() -> str | None:
    """读一次 GPU 描述（缓存 60 s，避免每次建作业都起 nvidia-smi）。"""
    now = time.monotonic()
    cached = _GPU_NAME_CACHE.get("value")
    if cached is not None and now - float(_GPU_NAME_CACHE["at"]) < 60.0:
        return cached if cached != "none" else None
    value: str | None = None
    smi = shutil.which("nvidia-smi")
    if smi:
        try:
            output = subprocess.run(
                [smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=3, check=False,
            ).stdout.strip()
            first = output.splitlines()[0] if output else ""
            if first:
                value = first
        except (OSError, subprocess.SubprocessError):
            value = None
    _GPU_NAME_CACHE["at"] = now
    _GPU_NAME_CACHE["value"] = value if value else "none"
    return value


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # pragma: no cover - 别的用户的进程
        return True
    return True


def serve(
    host: str = "127.0.0.1",
    port: int = 8765,
    home: Path | str | None = None,
    open_browser: bool = False,
) -> int:
    """启动控制台；阻塞直到 Ctrl-C。返回进程退出码（0）。"""
    store = JobStore(home or DEFAULT_HOME)
    lock = acquire_home_lock(store.root)
    if lock is None:
        print(
            f"✗ 这个作业目录已被另一个控制台进程占用：{store.root}\n"
            f"  同一目录只允许一个实例（否则两个实例会同时执行同一批作业）。\n"
            f"  处理：关掉旧实例，或改用别的作业目录：--home <另一个目录>",
            file=sys.stderr,
        )
        return 3
    recovered = recover_stale_jobs(store)
    if recovered:
        print(f"已恢复 {recovered} 个上次未跑完的作业（标记为运行失败，可重新运行）")
    runner = JobRunner(store, cwd=PROJECT_ROOT)
    server = make_server(host, port, store, runner)
    url = f"http://{host}:{port}/"
    print(f"Bonsai Office · Agent 控制台已启动：{url}")
    print(f"作业目录：{store.root}")
    print("按 Ctrl-C 停止。")
    if open_browser:
        threading.Thread(target=lambda: (time.sleep(0.6), webbrowser.open(url)), daemon=True).start()
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        print("\n正在停止…")
    finally:
        server.shutdown()
        server.server_close()
        try:
            if lock.exists() and lock.read_text(encoding="utf-8").strip() == str(os.getpid()):
                lock.unlink()
        except OSError:
            pass
    return 0


__all__ = ["Handler", "make_server", "serve"]
