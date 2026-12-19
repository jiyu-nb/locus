"""bonsai-office —— 面向轻薄本的本地办公文档生成 Agent。

版本号解析规则（WAIVER-cli-version-20261031 的关闭条件）：

- **唯一来源**是安装元数据（`importlib.metadata.version("bonsai-office")`），
  即 `pyproject.toml` 的 `project.version`。
- **不读 git**：归档件（`git archive`）解包后在任意干净 venv 里安装，
  都不能依赖 `.git/` 存在，否则 `--version` 会在分发场景里再次失效。
- 源码树未安装（`PackageNotFoundError`）时退化为 ``"0.0.0+source"``：
  这个值**只表示"没装"**，不得被当作真实版本对外报。
"""

from __future__ import annotations

__all__ = ["__version__"]


def _resolve_version() -> str:
    """从安装元数据取版本；未安装时返回 ``0.0.0+source``。"""
    try:
        from importlib.metadata import PackageNotFoundError, version
    except ImportError:  # pragma: no cover —— Python < 3.8，本项目不支持
        return "0.0.0+source"
    try:
        return version("bonsai-office")
    except PackageNotFoundError:  # pragma: no cover —— 仅源码树直跑时进入
        return "0.0.0+source"


__version__: str = _resolve_version()
