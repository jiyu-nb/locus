"""启动对话工作台：`python -m bonsai_office.agent --port 8808`。"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import sys
from pathlib import Path

from .events import EventBus
from .runtime import AgentRuntime
from .store import SessionStore
from .web import acquire_lock, recover_running, serve


def _repo_root() -> Path:
    env = os.environ.get("BONSAI_ROOT")
    if env and (Path(env) / "src" / "bonsai_office").is_dir():
        return Path(env)
    candidate = Path(__file__).resolve().parents[3]
    if (candidate / "src" / "bonsai_office").is_dir():
        return candidate
    return Path.cwd()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="locus", description="Locus 本地办公文档 Agent 工作台")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8808)
    parser.add_argument("--home", default=str(Path.home() / ".bonsai-office" / "agent"))
    parser.add_argument("--allow-client", type=ipaddress.IPv4Address, metavar="IP",
                        help="仅接受来自一个指定 IPv4 地址的连接")
    parser.add_argument("--no-lock", action="store_true")
    args = parser.parse_args(argv)

    home = Path(args.home).expanduser()
    store = SessionStore(home)
    settings: dict = {}
    if (home / "settings.json").exists():
        try:
            settings = json.loads((home / "settings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            settings = {}
    bus = EventBus()
    runtime = AgentRuntime(store, bus, repo_root=_repo_root(), python=sys.executable, settings=settings)
    if not args.no_lock:
        acquire_lock(home)
    repaired = recover_running(store)
    httpd = serve(store=store, rt=runtime, home=home,
                  static_dir=Path(__file__).resolve().parent / "static",
                  host=args.host, port=args.port,
                  allow_client=str(args.allow_client) if args.allow_client else None)
    print(f"Locus 工作台已启动：http://{args.host}:{args.port}/", flush=True)
    print(f"数据目录：{home}（修复中断会话 {repaired} 个）", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
