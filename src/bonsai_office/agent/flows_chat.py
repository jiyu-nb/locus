"""聊天 / 读材料 / 追问 三类回答的落地。"""

from __future__ import annotations

import re
import time
from typing import Any

from . import llm, router

_THINK_BLOCK = re.compile(r"<think\b[^>]*>.*?</think\s*>", re.S | re.I)
_THINK_OPEN = re.compile(r"<think(?![a-zA-Z])", re.I)
_THINK_TAG = re.compile(r"</?think\b[^>]*>", re.I)
_SENT_SPLIT = re.compile(r"(?<=[。！？；\n])")


def _drop_duplicate_span(body: str, min_size: int = 30, stride: int = 4) -> str:
    """同一段（≥30 字）在一次回答里出现第二次时，删掉后一次出现的那一段。"""
    for _ in range(5):
        size = len(body)
        if size < 2 * min_size:
            return body
        seen: dict[str, int] = {}
        hit = None
        for i in range(0, size - min_size + 1, stride):
            frag = body[i:i + min_size]
            if not frag.strip():
                continue
            first = seen.get(frag)
            if first is None:
                seen[frag] = i
                continue
            if i - first >= min_size:
                hit = (first, i)
                break
        if hit is None:
            return body
        first, second = hit
        run = 0
        while second + run < size and body[first + run] == body[second + run]:
            run += 1
        body = body[:second] + body[second + run:]
    return body


def collapse_repeats(text: str) -> str:
    """确定性去掉模型自己复制出来的重复。"""
    body = (text or "").strip()
    size = len(body)
    if size >= 40 and size % 2 == 0 and body[: size // 2] == body[size // 2:]:
        body = body[: size // 2].strip()
    body = _drop_duplicate_span(body)
    parts = _SENT_SPLIT.split(body)
    kept: list[str] = []
    seen: set[str] = set()
    for part in parts:
        bare = part.strip()
        if bare:
            if kept and bare == kept[-1].strip():
                continue
            if len(bare) >= 20 and bare in seen:
                continue
            seen.add(bare)
        kept.append(part)
    return "".join(kept).strip()


def clean_model_text(text: str) -> str:
    """把模型漏出来的思维链标签/片段摘掉：用户只看结论，不看内部推理。"""
    out = _THINK_BLOCK.sub("", text or "")
    opened = _THINK_OPEN.search(out)
    if opened:  # 没闭合的 think 块：从标签起到结尾全部丢弃
        out = out[:opened.start()]
    return collapse_repeats(_THINK_TAG.sub("", out))


def stream_into(rt, sid: str, mid: str, block_id: str, messages: list[dict[str, Any]]) -> str:
    """把模型输出逐段写进 text 块；返回完整文本。中途停止或失败也保留已写内容。"""
    buffer: list[str] = []
    last = 0.0
    cancel_evt = getattr(rt, "cancel_event", lambda _sid: None)(sid)
    try:
        for piece in llm.stream_chat(messages, cancel_event=cancel_evt):
            buffer.append(piece)
            now = time.time()
            if now - last > 0.12:
                last = now
                rt._patch(sid, mid, block_id, text=clean_model_text("".join(buffer)))
    except llm.LLMCancelled:
        text = clean_model_text("".join(buffer)).strip()
        note = f"{text}\n\n（已停止生成）" if text else "已按你的要求停止生成。"
        rt._patch(sid, mid, block_id, text=note)
        return note
    except llm.LLMError as error:
        text = "".join(buffer).strip()
        note = f"\n\n（回答中断：{error}）" if text else f"本地模型没响应：{error}"
        rt._patch(sid, mid, block_id, text=text + note)
        return text + note
    text = clean_model_text("".join(buffer))
    rt._patch(sid, mid, block_id, text=text or "（模型没有返回内容）")
    return text


def do_chat(rt, sid: str, mid: str, text: str, decision: dict[str, Any]) -> None:
    block = rt._add_block(sid, mid, {"type": "text", "text": ""})
    session = rt.store.get(sid)
    history, note = rt._history_budgeted(session)
    system = router.ANSWER_SYSTEM if not note else router.ANSWER_SYSTEM + "\n" + note
    messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for item in history:
        messages.append({"role": item["role"], "content": item["text"]})
    if not any(item.get("role") == "user" and str(item.get("content") or "").strip() == text.strip()
               for item in messages):
        messages.append({"role": "user", "content": text})
    stream_into(rt, sid, mid, block, messages)


def do_reply(rt, sid: str, mid: str, text: str) -> None:
    block = rt._add_block(sid, mid, {"type": "text", "text": ""})
    rt._patch(sid, mid, block, text=text)


def do_read(rt, sid: str, mid: str, text: str, decision: dict[str, Any]) -> None:
    session = rt.store.get(sid)
    ctx, problems = rt._material_context(sid, session, text, [])
    if problems:
        rt._add_block(sid, mid, {
            "type": "text",
            "text": "这几份材料读不了：\n" + "\n".join(f"- {item}" for item in problems)
                    + "\n\n可以换成 .docx / .pdf / .pptx / .xlsx / .txt 再上传一次。",
        })
    if not ctx:
        if not problems:
            rt._add_block(sid, mid, {"type": "text",
                                     "text": "这个会话里还没有可读的材料。把文件拖进输入框，我再按你的问题去找。"})
        return

    rt._add_block(sid, mid, {
        "type": "activity", "label": "读取材料", "state": "done",
        "detail": "、".join(item["name"] for item in session["files"] if item.get("status") == "ok"),
    })
    block = rt._add_block(sid, mid, {"type": "text", "text": ""})
    messages = [
        {"role": "system", "content": router.READ_SYSTEM},
        {"role": "user", "content": f"材料：\n{ctx}\n\n我的问题：{text}"},
    ]
    stream_into(rt, sid, mid, block, messages)


def stopped(rt, sid: str, mid: str) -> None:
    session = rt.store.get(sid)
    message = next((m for m in session.get("messages") or [] if m.get("id") == mid), None)
    if message:
        for block in message.get("blocks") or []:
            if block.get("type") == "activity" and block.get("state") == "running":
                rt._patch(sid, mid, block["id"], state="failed", detail="已停止")
        if any(block.get("type") == "text" and "已停止" in (block.get("text") or "")
               for block in message.get("blocks") or []):
            return
    rt._add_block(sid, mid, {"type": "text", "text": "已按你的要求停止执行。"})


def fail(rt, sid: str, mid: str, message: str) -> None:
    rt._add_block(sid, mid, {
        "type": "text",
        "text": f"{message}\n\n下一步：点击左下角「设置」检查本地模型地址与连通性（默认 127.0.0.1:8818）。",
    })
