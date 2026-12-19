"""会话运行时：消息块、历史、材料上下文、任务排队与取消控制。"""

from __future__ import annotations

import threading
import uuid
from pathlib import Path
from typing import Any

from . import extract, llm
from .events import EventBus
from .store import SessionStore, now_iso


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _stem(name: str) -> str:
    """材料显示名：去掉扩展名，避免自指文件名触发零容忍门禁。"""
    stem = Path(name).stem or name
    return stem


class AgentRuntime:
    def __init__(self, store: SessionStore, bus: EventBus, *, repo_root: Path,
                 python: str, settings: dict[str, Any] | None = None):
        self.store = store
        self.bus = bus
        self.repo_root = Path(repo_root)
        self.python = python
        self.settings: dict[str, Any] = dict(settings or {})
        self._locks: dict[str, threading.Lock] = {}
        self._jobs: dict[str, dict[str, Any]] = {}
        self._extracts: dict[tuple[str, str], extract.Extracted] = {}
        self._guard = threading.Lock()
        self._sync_llm_settings()

    def _sync_llm_settings(self) -> None:
        chat_api = self.settings.get("chat_api")
        chat_model = self.settings.get("chat_model")
        if chat_api is not None or chat_model is not None:
            llm.configure(
                api_base=str(chat_api) if chat_api is not None else None,
                model=str(chat_model) if chat_model is not None else None,
            )

    def apply_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        for key in ("engine_key", "chat_model", "chat_api", "generator", "assets_root"):
            if key in updates:
                self.settings[key] = str(updates[key] or "").strip()
        self._sync_llm_settings()
        return dict(self.settings)

    # ------------------------------------------------------------------ 基础
    def _lock(self, sid: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(sid, threading.Lock())

    def snapshot(self, sid: str) -> dict[str, Any]:
        session = self.store.get(sid)
        session["running"] = self.is_running(sid)
        return session

    def is_running(self, sid: str) -> bool:
        entry = self._jobs.get(sid)
        return bool(entry and entry.get("thread") and entry["thread"].is_alive())

    def cancel_event(self, sid: str) -> threading.Event | None:
        entry = self._jobs.get(sid)
        return entry.get("cancel") if entry else None

    @staticmethod
    def _title_for(session: dict[str, Any]) -> str:
        if session.get("title") and session["title"] != "新对话":
            return session["title"]
        for message in session.get("messages") or []:
            if message.get("role") == "user" and message.get("text"):
                return message["text"].strip().replace("\n", " ")[:24]
        return "新对话"

    def _save_message(self, sid: str, message: dict[str, Any]) -> None:
        with self._lock(sid):
            session = self.store.get(sid)
            for index, existing in enumerate(session["messages"]):
                if existing["id"] == message["id"]:
                    session["messages"][index] = message
                    break
            else:
                session["messages"].append(message)
            session["updated_at"] = now_iso()
            session["title"] = self._title_for(session)
            self.store.save(session)

    def _publish(self, sid: str, etype: str, **data: Any) -> None:
        self.bus.publish(sid, etype, **data)

    def _patch(self, sid: str, mid: str, block_id: str, **fields: Any) -> None:
        with self._lock(sid):
            session = self.store.get(sid)
            for message in session["messages"]:
                if message["id"] != mid:
                    continue
                for block in message.get("blocks") or []:
                    if block["id"] == block_id:
                        block.update(fields)
            session["updated_at"] = now_iso()
            self.store.save(session)
        self._publish(sid, "patch", mid=mid, block_id=block_id, fields=fields)

    def _add_block(self, sid: str, mid: str, block: dict[str, Any]) -> str:
        block.setdefault("id", new_id("b"))
        with self._lock(sid):
            session = self.store.get(sid)
            for message in session["messages"]:
                if message["id"] == mid:
                    message.setdefault("blocks", []).append(block)
            session["updated_at"] = now_iso()
            self.store.save(session)
        self._publish(sid, "block", mid=mid, block=block)
        return block["id"]

    # ------------------------------------------------------------------ 历史
    @staticmethod
    def _text_of(message: dict[str, Any]) -> str:
        parts = [block.get("text", "") for block in message.get("blocks") or []
                 if block.get("type") == "text"]
        return "\n".join(part for part in parts if part).strip()

    def _history(self, session: dict[str, Any], limit: int = 10) -> list[dict[str, str]]:
        history: list[dict[str, str]] = []
        for message in session.get("messages") or []:
            if message.get("role") not in ("user", "assistant"):
                continue
            text = message.get("text") or self._text_of(message)
            if not text:
                continue
            if message.get("status") in {"running", "queued", "unsent"}:
                continue
            history.append({"role": message["role"], "text": text[:1200]})
        return history[-limit:]

    def _history_budgeted(self, session: dict[str, Any], budget: int = 4000,
                          clip: int = 240) -> tuple[list[dict[str, str]], str]:
        """按字符预算裁历史，返回 (可发送消息, 系统备注)。"""
        raw: list[dict[str, str]] = []
        for message in session.get("messages") or []:
            if message.get("role") not in ("user", "assistant"):
                continue
            text = message.get("text") or self._text_of(message)
            if not text:
                continue
            if message.get("status") in {"running", "queued", "unsent"}:
                continue
            raw.append({"role": message["role"], "text": text})

        kept: list[dict[str, str]] = []
        used = 0
        dropped = 0
        for item in reversed(raw):
            cap = clip if item["role"] == "assistant" else 400
            body = item["text"]
            trimmed = body if len(body) <= cap else body[:cap] + "…（后文已压缩）"
            if kept and used + len(trimmed) > budget:
                dropped = len(raw) - len(kept)
                break
            kept.append({"role": item["role"], "text": trimmed})
            used += len(trimmed)
        kept.reverse()

        note = ""
        first_user = next((item["text"] for item in raw if item["role"] == "user"), "")
        if len(raw) >= 4 and first_user:
            anchor = first_user[:200] + ("…" if len(first_user) > 200 else "")
            note = f"（本次会话开场时用户说过：「{anchor}」。这条一直有效，用户回问时直接引用。"
            if dropped:
                note += f"更早的 {dropped} 条对话已压缩成上面的最近几轮。"
            note += "其它细节上下文里没有就说没有，不要另编。）"
        return kept, note

    def _set_message(self, sid: str, mid: str, **fields: Any) -> None:
        with self._lock(sid):
            session = self.store.get(sid)
            for message in session["messages"]:
                if message["id"] == mid:
                    message.update(fields)
            session["updated_at"] = now_iso()
            self.store.save(session)
        self._publish(sid, "message_fields", mid=mid, fields=fields)

    # ------------------------------------------------------------------ 材料
    def _extract_for(self, sid: str, record: dict[str, Any]) -> extract.Extracted:
        key = (sid, record["id"])
        with self._guard:
            cached = self._extracts.get(key)
        if cached is not None:
            return cached
        path = self.store.file_path(sid, record["id"])
        result = extract.extract(path, record.get("name", ""))
        with self._guard:
            self._extracts[key] = result
        return result

    def _material_context(self, sid: str, session: dict[str, Any], query: str,
                          file_ids: list[str], budget: int = 9000) -> tuple[str, list[str]]:
        records = [item for item in session.get("files") or [] if not file_ids or item["id"] in file_ids]
        ok = [item for item in records if item.get("status") == "ok"]
        problems = [f"{item.get('name')}：{item.get('error') or '读不了'}" for item in records
                    if item.get("status") == "failed"]
        if not ok:
            return "", problems
        share = max(budget // len(ok), 1500)
        chunks: list[str] = []
        for record in ok:
            result = self._extract_for(sid, record)
            blocks = extract.retrieve(result, query, budget=share)
            body = extract.render_blocks(blocks)
            if body:
                label = _stem(record.get("name") or "")
                chunks.append(f"【{label}｜定位单位：{result.locator_unit}】\n{body}")
        return "\n\n".join(chunks), problems

    # ------------------------------------------------------------------ 一轮
    def start_turn(self, sid: str, text: str, file_ids: list[str]) -> dict[str, Any]:
        with self._lock(sid):
            session = self.store.get(sid)
            queued = self.is_running(sid)
            user = {
                "id": new_id("m"), "role": "user", "text": text,
                "files": [item for item in session.get("files") or [] if item["id"] in file_ids],
                "blocks": [], "ts": now_iso(), "status": "queued" if queued else "done",
            }
            session["messages"].append(user)
            session["updated_at"] = now_iso()
            session["title"] = self._title_for(session)
            if queued:
                self.store.save(session)
                self._publish(sid, "message", session_id=sid, message=user)
                return {"message_id": user["id"], "queued": True, "session": self.snapshot(sid)}

            cancel_evt = threading.Event()
            mid = self._begin_turn(sid, session, user)
            thread = threading.Thread(target=self._drain_turns, args=(sid, mid, user, cancel_evt),
                                      name=f"turn-{sid[-4:]}", daemon=True)
            self._jobs[sid] = {"thread": thread, "job": None, "cancel": cancel_evt}
            thread.start()
            return {"message_id": mid, "queued": False, "session": self.snapshot(sid)}

    def cancel_queued(self, sid: str, mid: str) -> bool:
        with self._lock(sid):
            session = self.store.get(sid)
            before = len(session.get("messages") or [])
            session["messages"] = [
                m for m in session.get("messages") or []
                if not (m.get("id") == mid and m.get("status") == "queued")
            ]
            if len(session["messages"]) == before:
                return False
            self.store.save(session)
        self._publish(sid, "session_sync", session_id=sid)
        return True

    def regenerate(self, sid: str) -> dict[str, Any]:
        with self._lock(sid):
            if self.is_running(sid):
                raise ValueError("当前对话仍在生成中，请先停止或等待完成")
            session = self.store.get(sid)
            messages = session.get("messages") or []
            last_user_idx = -1
            for idx in range(len(messages) - 1, -1, -1):
                if messages[idx].get("role") == "user" and messages[idx].get("status") != "queued":
                    last_user_idx = idx
                    break
            if last_user_idx < 0:
                raise ValueError("没有可重新生成的上一条提问")
            user = messages[last_user_idx]
            session["messages"] = messages[:last_user_idx + 1]
            cancel_evt = threading.Event()
            mid = self._begin_turn(sid, session, user, publish_user=False)
            thread = threading.Thread(target=self._drain_turns, args=(sid, mid, user, cancel_evt),
                                      name=f"turn-{sid[-4:]}", daemon=True)
            self._jobs[sid] = {"thread": thread, "job": None, "cancel": cancel_evt}
            thread.start()
            return {"message_id": mid, "session": self.snapshot(sid)}

    def _begin_turn(self, sid: str, session: dict[str, Any], user: dict[str, Any],
                    *, publish_user: bool = True) -> str:
        assistant = {
            "id": new_id("m"), "role": "assistant", "text": "", "blocks": [],
            "ts": now_iso(), "status": "running", "route": {},
        }
        session["messages"].append(assistant)
        self.store.save(session)
        if publish_user:
            self._publish(sid, "message", session_id=sid, message=user)
        self._publish(sid, "message", session_id=sid, message=assistant)
        return assistant["id"]

    def _drain_turns(self, sid: str, mid: str, user: dict[str, Any],
                     cancel_evt: threading.Event | None = None) -> None:
        while True:
            self._turn(sid, mid, user["text"], [item["id"] for item in user.get("files", [])])
            with self._lock(sid):
                session = self.store.get(sid)
                if cancel_evt is not None and cancel_evt.is_set():
                    changed = False
                    for msg in session["messages"]:
                        if msg.get("status") == "queued":
                            msg["status"] = "unsent"
                            changed = True
                    if changed:
                        self.store.save(session)
                    self._jobs.pop(sid, None)
                    self._publish(sid, "done", mid=mid, session_id=sid, running=False)
                    return
                next_user = next((m for m in session["messages"] if m.get("status") == "queued"), None)
                if next_user is None:
                    self._jobs.pop(sid, None)
                    self._publish(sid, "done", mid=mid, session_id=sid, running=False)
                    return
                self._publish(sid, "done", mid=mid, session_id=sid, running=True)
                session["messages"].remove(next_user)
                next_user["status"] = "done"
                session["messages"].append(next_user)
                mid = self._begin_turn(sid, session, next_user)
                user = next_user

    def _turn(self, sid: str, mid: str, text: str, file_ids: list[str]) -> None:
        from . import flows_chat, flows_gen, flows_revise, llm, router

        status = "done"
        try:
            session = self.store.get(sid)
            decision = router.route(text, self._history(session), session.get("files") or [],
                                    session.get("artifacts") or [])
            self._set_message(sid, mid, route=decision)
            if self.cancel_event(sid) and self.cancel_event(sid).is_set():
                raise llm.LLMCancelled("已停止生成")
            action = decision.get("action")
            if action == "read":
                flows_chat.do_read(self, sid, mid, text, decision)
            elif action == "generate":
                flows_gen.do_generate(self, sid, mid, text, decision, file_ids)
            elif action == "revise":
                flows_revise.do_revise(self, sid, mid, text, decision)
            elif action == "clarify":
                flows_chat.do_reply(self, sid, mid, decision.get("question") or "想做成什么？说一句就行。")
            else:
                flows_chat.do_chat(self, sid, mid, text, decision)
        except llm.LLMCancelled:
            status = "stopped"
            flows_chat.stopped(self, sid, mid)
        except llm.LLMError as error:
            flows_chat.fail(self, sid, mid, f"本地模型没响应：{error}")
        except Exception as error:  # noqa: BLE001 —— 未预期异常也要如实告诉用户
            import traceback
            traceback.print_exc()
            flows_chat.fail(self, sid, mid, f"这一步出错了：{type(error).__name__}: {error}")
        finally:
            evt = self.cancel_event(sid)
            if evt is not None and evt.is_set():
                status = "stopped"
            self.finish(sid, mid, status)

    def finish(self, sid: str, mid: str, status: str = "done") -> None:
        session = self.store.get(sid)
        message = next((item for item in session["messages"] if item["id"] == mid), None)
        if message is not None:
            message["status"] = status
            message["text"] = self._text_of(message)
            self._save_message(sid, message)
            self._publish(sid, "message", session_id=sid, message=message)

    def cancel(self, sid: str) -> bool:
        entry = self._jobs.get(sid)
        if not entry:
            return False
        changed = False
        cancel_evt = entry.get("cancel")
        if cancel_evt is not None and not cancel_evt.is_set():
            cancel_evt.set()
            changed = True
        job = entry.get("job")
        if job is not None:
            job.cancel()
            changed = True
        thread = entry.get("thread")
        return changed or bool(thread and thread.is_alive())
