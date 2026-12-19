"""bonsai-office Agent 控制台（浏览器界面）。

本包只做**展示与编排入口**，不改变生成、门禁、阈值与质量报告契约：

- :mod:`bonsai_office.webui.store` —— 作业目录与元数据（纯标准库）；
- :mod:`bonsai_office.webui.runner` —— 在后台调用既有 CLI（``bonsai-office run``），
  把 ``output/run.log`` 与退出码转成事件流；
- :mod:`bonsai_office.webui.server` —— 本地 HTTP 服务 + 静态前端 + SSE。

启动方式：``bonsai-office serve``（默认 127.0.0.1:8765）。
"""

from __future__ import annotations

__all__ = ["serve"]


def serve(*args, **kwargs):  # pragma: no cover - 惰性转发，避免导入期副作用
    """启动控制台服务（转发到 :func:`bonsai_office.webui.server.serve`）。"""
    from bonsai_office.webui.server import serve as _serve

    return _serve(*args, **kwargs)
