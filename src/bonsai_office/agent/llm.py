"""本地对话模型客户端（OpenAI 兼容 /v1）。

默认指向本机 ``llama-server``：``http://127.0.0.1:8818/v1``，模型名 ``minicpm5``。
支持运行时通过 ``configure()`` 切换，也可用环境变量 ``BONSAI_CHAT_API`` / ``BONSAI_CHAT_MODEL`` 覆盖。

只依赖标准库：普通电脑离线可用，不引入额外 HTTP 客户端依赖。
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Any

DEFAULT_CHAT_API = "http://127.0.0.1:8818/v1"
DEFAULT_CHAT_MODEL = "minicpm5"

_CONFIG_LOCK = threading.Lock()
_RUNTIME_API: str | None = None
_RUNTIME_MODEL: str | None = None


class LLMError(RuntimeError):
    """模型不可用或返回了无法解析的内容。"""


class LLMCancelled(LLMError):
    """用户主动停止了本次模型生成。"""


def configure(*, api_base: str | None = None, model: str | None = None) -> None:
    """在运行期更新模型地址或名称；空串会回退到环境变量或默认值。"""
    global _RUNTIME_API, _RUNTIME_MODEL
    with _CONFIG_LOCK:
        if api_base is not None:
            cleaned = api_base.strip().rstrip("/")
            _RUNTIME_API = cleaned or None
        if model is not None:
            cleaned_model = model.strip()
            _RUNTIME_MODEL = cleaned_model or None


def api_base() -> str:
    with _CONFIG_LOCK:
        configured = _RUNTIME_API
    return (configured or os.environ.get("BONSAI_CHAT_API") or DEFAULT_CHAT_API).strip().rstrip("/")


def model_name() -> str:
    with _CONFIG_LOCK:
        configured = _RUNTIME_MODEL
    return (configured or os.environ.get("BONSAI_CHAT_MODEL") or DEFAULT_CHAT_MODEL).strip()


def _request(path: str, payload: dict[str, Any] | None, *, timeout: float,
             base_override: str | None = None) -> urllib.request.Request:
    base = (base_override or api_base()).rstrip("/")
    url = f"{base}{path}"
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="POST" if payload is not None else "GET")
    request.add_header("Content-Type", "application/json")
    return request


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise LLMCancelled("已停止生成")


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _apply_local_perf_options(payload: dict[str, Any], *, enable_thinking: bool | None) -> None:
    if _env_bool("BONSAI_CACHE_PROMPT", default=True):
        payload.setdefault("cache_prompt", True)
    eff_think = enable_thinking
    if eff_think is None and _env_bool("BONSAI_DISABLE_THINKING", default=False):
        eff_think = False
    if eff_think is not None:
        payload["chat_template_kwargs"] = {"enable_thinking": bool(eff_think)}


def chat(
    messages: list[dict[str, Any]],
    *,
    temperature: float = 0.4,
    max_tokens: int = 1500,
    json_object: bool = False,
    timeout: float = 180.0,
    cancel_event: threading.Event | None = None,
    enable_thinking: bool | None = None,
) -> str:
    _check_cancel(cancel_event)
    payload: dict[str, Any] = {
        "model": model_name(),
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if json_object:
        # llama.cpp 支持 response_format；不支持的构建会忽略它，调用方仍需容错解析。
        payload["response_format"] = {"type": "json_object"}
    _apply_local_perf_options(payload, enable_thinking=enable_thinking)
    request = _request("/chat/completions", payload, timeout=timeout)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read()[:300].decode("utf-8", "replace")
        raise LLMError(f"模型接口返回 {error.code}：{detail}") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise LLMError(f"连不上本地模型（{api_base()}）：{error}") from error
    except ValueError as error:
        raise LLMError(f"模型返回的不是 JSON：{error}") from error
    _check_cancel(cancel_event)
    try:
        return str(body["choices"][0]["message"]["content"] or "")
    except (KeyError, IndexError, TypeError) as error:
        raise LLMError(f"模型返回结构异常：{str(body)[:200]}") from error


def stream_chat(
    messages: list[dict[str, Any]],
    *,
    temperature: float = 0.5,
    max_tokens: int = 2000,
    timeout: float = 300.0,
    cancel_event: threading.Event | None = None,
    enable_thinking: bool | None = None,
) -> Iterator[str]:
    _check_cancel(cancel_event)
    payload = {
        "model": model_name(),
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": True,
    }
    _apply_local_perf_options(payload, enable_thinking=enable_thinking)
    request = _request("/chat/completions", payload, timeout=timeout)
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        detail = error.read()[:300].decode("utf-8", "replace")
        raise LLMError(f"模型接口返回 {error.code}：{detail}") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise LLMError(f"连不上本地模型（{api_base()}）：{error}") from error

    with response:
        for raw in response:
            _check_cancel(cancel_event)
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data in ("", "[DONE]"):
                if data == "[DONE]":
                    break
                continue
            try:
                event = json.loads(data)
            except ValueError:
                continue
            choices = event.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            piece = delta.get("content")
            if piece:
                yield str(piece)


def probe_models(base_url: str, timeout: float = 2.5) -> dict[str, Any]:
    """探测指定 OpenAI 兼容服务是否可达并读取 /v1/models。"""
    base = (base_url or api_base()).strip().rstrip("/")
    started = time.monotonic()
    try:
        req = _request("/models", None, timeout=timeout, base_override=base)
        with urllib.request.urlopen(req, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
        names = [str(item.get("id")) for item in body.get("data") or [] if item.get("id")]
        return {
            "ok": True,
            "base": base,
            "served": names,
            "ms": int((time.monotonic() - started) * 1000),
        }
    except Exception as error:  # noqa: BLE001
        return {
            "ok": False,
            "base": base,
            "served": [],
            "error": str(error),
            "ms": int((time.monotonic() - started) * 1000),
        }


def availability(timeout: float = 1.5) -> dict[str, Any]:
    """快速探活；界面用它显示「模型就绪/不可用」，绝不阻塞页面。"""
    res = probe_models(api_base(), timeout=timeout)
    return {
        **res,
        "model": model_name(),
    }


def extract_json(text: str) -> dict[str, Any]:
    """从模型输出里取出第一个 JSON 对象；容忍 ```json 围栏与前后废话。"""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        raise LLMError(f"模型没有输出 JSON：{text[:200]}")
    try:
        value = json.loads(cleaned[start : end + 1])
    except ValueError as error:
        raise LLMError(f"模型输出 JSON 解析失败：{error}") from error
    if not isinstance(value, dict):
        raise LLMError("模型输出的 JSON 不是对象")
    return value
