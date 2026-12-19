"""进程内事件总线：按会话隔离的事件队列，SSE 客户端按 since 续传。"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any


class EventBus:
    def __init__(self, capacity: int = 3000):
        self._seq = 0
        self._capacity = capacity
        self._by_sid: dict[str, deque[dict[str, Any]]] = {}
        self._cond = threading.Condition()

    def publish(self, sid: str, etype: str, **data: Any) -> dict[str, Any]:
        with self._cond:
            self._seq += 1
            event = {"seq": self._seq, "sid": sid, "type": etype, **data}
            bucket = self._by_sid.get(sid)
            if bucket is None:
                bucket = deque(maxlen=self._capacity)
                self._by_sid[sid] = bucket
            bucket.append(event)
            self._cond.notify_all()
            return event

    def since(self, sid: str, since: int, timeout: float = 20.0) -> list[dict[str, Any]]:
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._cond:
            while True:
                bucket = self._by_sid.get(sid)
                events = [event for event in bucket if event["seq"] > since] if bucket else []
                if events:
                    return events
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return []
                self._cond.wait(remaining)

    def last_seq(self) -> int:
        with self._cond:
            return self._seq
