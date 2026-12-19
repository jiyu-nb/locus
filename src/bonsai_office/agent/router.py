"""意图识别与提示词：谁来决定「聊天 / 读材料 / 生成 / 改稿 / 澄清」。

针对 2B 本地小模型优化：规则清晰紧凑，所有路径都有确定性兜底，
不会因为模型 JSON 漏字段而跑偏或卡死。
"""

from __future__ import annotations

import json
import re
import threading
from typing import Any

from . import llm

EXPLICIT_KIND_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("xlsx", ("excel", "xlsx", ".xlsx", "工作表", "台账", "数据表", "清单表", "明细表", "统计表")),
    ("chart", ("图表", "柱状图", "条形图", "折线图", "趋势图", "饼图", "占比图", "svg", "画个图", "画张图", "画图", "可视化")),
    ("pptx", ("pptx", "ppt", "幻灯片", "演示文稿", "演示稿", "路演")),
    ("docx", ("docx", "word", "报告", "方案", "纪要", "文档", "总结文档")),
)

SOFT_KIND_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("xlsx", ("表格", "清单")),
    ("pptx", ("汇报",)),
)

GENERATE_WORDS = (
    "做一个", "做一份", "做个", "做成", "生成", "出一份", "写一份", "写个", "写成",
    "帮我做", "帮我写", "整理成", "转成", "排成", "制作", "起草", "画一个", "画个",
    "画一张", "画张", "画成", "建一个", "建个", "放进", "放入",
)
REVISE_WORDS = (
    "只改", "改一下", "修改", "换成", "替换", "删掉", "去掉", "加上",
    "补一句", "调整", "改成", "改为", "重做", "重写", "润色", "改得",
    "加一页", "加一节", "加一行", "加一条",
)
READ_WORDS = ("这份", "材料", "文件", "文档里", "附件", "上面", "根据", "依据", "风险", "第几页", "第几段", "哪个")

ROUTER_SYSTEM = """你是 Locus 的意图分类器。只输出一个 JSON 对象，不要输出其他任何文字。

action 只能取以下 5 个值之一：
- "chat"：普通问答、概念解释、闲聊、文字润色、追问上一轮回答。
- "read"：需要读取已上传材料来回答问题、提取要点或标注依据位置。
- "generate"：新建一份文件（PPT / Word / Excel / 图表）。
- "revise"：修改本会话里已经生成过的某份文件。
- "clarify"：既没有材料、也没有说清主题，必须问一个最短的问题才能做。

JSON 格式：
{"action":"chat|read|generate|revise|clarify","kind":"pptx|docx|xlsx|chart|","pages":0,"target":"","brief":"","question":"","use_files":false,"reason":""}

判定原则：
1. 用户明确要做成/生成/画出 PPT、Word、Excel 或图表 → generate；把页数、图表类型、保留数字等要求写进 brief。
2. 本会话已有文件产物，用户说改第几页/改结论页/改标题/改得更具体/换成折线图 → revise；target 写位置（如"结论页"、"第3页"）。
3. 用户询问已上传材料的内容、风险、数字或依据位置 → read（没有材料时不得选 read）。
4. 只要用户说出了主题（例如"讲项目复盘的PPT"、"季度销售统计表"），就不要 clarify，直接 generate。只有完全没说主题也没有材料时才 clarify，只问一个问题。
5. 同一会话继续追问上一轮聊天答案 → chat。
6. kind 映射：PPT/幻灯片→pptx；Word/文档/报告→docx；Excel/表格→xlsx；图表/柱状图/折线图/饼图→chart。
7. pages 只填用户明确提到的数字页数，没提填 0。"""

ANSWER_SYSTEM = """你是 Locus，运行在用户电脑上的本地办公助手。用中文回答，清晰、直接、实用，不讲空洞客套话。
- 概念或问答：先给一句话结论，再用简洁要点或简短例子说明。
- 办公写作/润色/提纲：直接给出可直接使用的结构化中文内容。
- 绝不编造具体统计数字、文献出处或并不存在的附件内容。
- 仅在用户回问之前对话内容时检索历史记录；如果上下文确实没有，诚实说明，不猜测编造。
- 禁止输出 <think> 标签或内部推理过程。
- 同一段话不要重复两遍。需要列条目时用「- 」或数字编号。"""

READ_SYSTEM = """你在阅读用户上传的真实材料，并严格依据材料回答。规则：
1. 只使用下面提供的材料片段，绝不编造材料里没有的事实和数字。
2. 每条结论后必须给出可核对的位置，格式固定为：（依据：第N段）或（依据：第N页）或（依据：表N）或（依据：工作表「X」第N行）。
3. 理解用户语义而非死抠字面（例如「找三个风险」要找出材料中最重要的三条风险，不要因为没出现「三个风险」四字就说找不到）。
4. 要几条给几条，每条先一句话结论 + 原文关键句（数字一字不改）+ 依据位置。
5. 如果材料确实不包含此类内容，直说「材料里没有这部分内容」，并简述材料实际写了什么。
6. 直接给答案，不要复述指令或解释答题思路。
7. 回答里用到「第几段」时，开头用一句话说明口径：段号按正文非空段落计（空段和表格内容不计入段号）。"""

REVISE_JSON_SYSTEM = """你在修改文档里的某一个页面或章节。只输出 JSON：
{"title":"标题","bullets":["要点1","要点2","要点3"]}
要求：保留原有事实与数字，严格落实用户修改要求；3-5 条要点，每条简洁具体。"""


def _kind_from_text(text: str) -> str:
    lowered = (text or "").lower()
    for kind, words in EXPLICIT_KIND_WORDS:
        if any(word in lowered for word in words):
            return kind
    for kind, words in SOFT_KIND_WORDS:
        if any(word in lowered for word in words):
            return kind
    return ""


def _pages_from_text(text: str) -> int:
    match = re.search(r"(\d+)\s*页", text)
    if match:
        return int(match.group(1))
    chinese = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
    match = re.search(r"([一二两三四五六七八九十]+)\s*页", text)
    if match:
        value = match.group(1)
        if value in chinese:
            return chinese[value]
        if len(value) == 2 and value[0] == "十" and value[1] in chinese:
            return 10 + chinese[value[1]]
    return 0


GENERIC_WORDS = (
    "帮我", "麻烦", "请", "给我", "做", "写", "整", "搞", "弄", "画", "建", "生成", "制作", "起草",
    "一份", "一个", "一张", "个", "份", "张", "这个", "那个", "的", "吧", "呀", "啊", "一下",
    "pptx", "ppt", "docx", "word", "xlsx", "excel", "svg", "文档", "报告", "演示", "文稿",
    "表格", "工作表", "幻灯片", "汇报", "图表", "柱状图", "折线图", "饼图", "图",
)


def has_topic(text: str) -> bool:
    """判断用户请求里是否已经包含「要写/做什么主题」。"""
    rest = (text or "").lower()
    for word in GENERIC_WORDS:
        rest = rest.replace(word, "")
    rest = re.sub(r"[0-9一二两三四五六七八九十]+\s*页", "", rest)
    rest = re.sub(r"[\s，。、,.!？?：:；;（）()\[\]「」“”\"']", "", rest)
    return len(rest) >= 2


def _fallback(text: str, has_files: bool, has_artifact: bool,
              artifact_kinds: set[str] | None = None) -> dict[str, Any]:
    kind = _kind_from_text(text)
    existing_kinds = artifact_kinds or set()
    wants_new_format = bool(kind and existing_kinds and kind not in existing_kinds
                            and any(word in text for word in GENERATE_WORDS))
    wants_revise = has_artifact and not wants_new_format and any(word in text for word in REVISE_WORDS)
    if wants_revise:
        target = "结论页" if "结论" in text else ""
        return {"action": "revise", "kind": kind or "", "target": target, "pages": 0,
                "brief": text, "question": "", "use_files": has_files, "reason": "关键词：改稿"}
    if kind and any(word in text for word in GENERATE_WORDS) and not has_files and not has_topic(text):
        return {"action": "clarify", "kind": kind, "target": "", "pages": 0, "brief": "",
                "question": "这份内容要围绕什么主题？给我一句话主题或要点，或者直接把材料拖进来。",
                "use_files": False, "reason": "没说主题、也没材料"}
    if kind and any(word in text for word in GENERATE_WORDS):
        return {"action": "generate", "kind": kind, "target": "", "pages": _pages_from_text(text),
                "brief": text, "question": "", "use_files": has_files, "reason": "关键词：生成"}
    if has_files and any(word in text for word in READ_WORDS):
        return {"action": "read", "kind": "", "target": "", "pages": 0,
                "brief": text, "question": "", "use_files": True, "reason": "关键词：读材料"}
    return {"action": "chat", "kind": "", "target": "", "pages": 0,
            "brief": "", "question": "", "use_files": False, "reason": "兜底：聊天"}


def route(text: str, history: list[dict[str, str]], files: list[dict[str, Any]],
          artifacts: list[dict[str, Any]],
          *, cancel_event: threading.Event | None = None) -> dict[str, Any]:
    has_files = any(item.get("status") in ("ok", "failed") for item in files)
    has_artifact = bool(artifacts)
    artifact_kinds = {str(item.get("kind") or "") for item in artifacts if item.get("kind")}
    fallback = _fallback(text, has_files, has_artifact, artifact_kinds)

    digest: list[str] = []
    for message in history[-6:]:
        role = "用户" if message.get("role") == "user" else "助手"
        digest.append(f"{role}：{message.get('text', '')[:300]}")
    file_note = "无" if not files else "；".join(
        f"{item.get('name')}（{item.get('kind') or '未识别'}，{item.get('chars', 0)} 字）" for item in files
    )
    artifact_note = "无" if not artifacts else "；".join(
        f"{item.get('name')} v{item.get('version')} ({item.get('kind')})" for item in artifacts[-4:]
    )
    prompt = (
        f"本会话材料：{file_note}\n本会话已生成产物：{artifact_note}\n\n"
        f"最近对话：\n" + ("\n".join(digest) if digest else "（新会话）") + f"\n\n用户刚说：{text}"
    )
    try:
        raw = llm.chat(
            [{"role": "system", "content": ROUTER_SYSTEM}, {"role": "user", "content": prompt}],
            temperature=0.1,
            max_tokens=260,
            json_object=True,
            timeout=45,
            cancel_event=cancel_event,
        )
        decision = llm.extract_json(raw)
    except llm.LLMCancelled:
        raise
    except llm.LLMError:
        return fallback

    action = str(decision.get("action") or "").strip()
    if action not in ("chat", "read", "generate", "revise", "clarify"):
        return fallback
    kind = str(decision.get("kind") or "").strip()
    if kind not in ("pptx", "docx", "xlsx", "chart", ""):
        kind = ""
    explicit_kind = _kind_from_text(text)
    if explicit_kind and action in ("generate", "clarify"):
        kind = explicit_kind
    try:
        pages = int(decision.get("pages") or 0)
    except (TypeError, ValueError):
        pages = 0
    if action == "read" and not has_files:
        action = "chat"
    if action == "revise" and not has_artifact:
        action = "generate" if (kind or explicit_kind) else "chat"
    if action == "revise" and explicit_kind and explicit_kind not in artifact_kinds and any(w in text for w in GENERATE_WORDS):
        action = "generate"
        kind = explicit_kind
    if action == "generate" and not kind:
        kind = explicit_kind or "docx"
    if action in ("generate", "revise") and not pages:
        pages = _pages_from_text(text)

    result = {
        "action": action,
        "kind": kind,
        "pages": pages,
        "target": str(decision.get("target") or "").strip()[:40],
        "brief": str(decision.get("brief") or text).strip()[:1200],
        "question": str(decision.get("question") or "").strip()[:200],
        "use_files": bool(decision.get("use_files")) or action == "read",
        "reason": str(decision.get("reason") or "")[:40],
    }

    # 明确指定了目标产物与主题，无需反问，直接生成
    if (not has_files and not has_artifact and explicit_kind
            and any(word in text for word in GENERATE_WORDS) and has_topic(text)):
        return {**result, "action": "generate", "kind": explicit_kind, "brief": text,
                "pages": _pages_from_text(text), "question": "", "use_files": False}

    # 明确说生成 Excel / Chart 且已有材料时，2B 有时会误判成 read 或 chat，兜底纠正
    if explicit_kind in ("pptx", "docx", "xlsx", "chart") and any(word in text for word in GENERATE_WORDS):
        if action in ("chat", "read"):
            if has_files or has_topic(text):
                return {**result, "action": "generate", "kind": explicit_kind,
                        "brief": text, "use_files": has_files, "question": ""}
            return {**result, "action": "clarify", "kind": explicit_kind, "brief": "",
                    "question": "这份内容要围绕什么主题或哪些数据？说一句或把材料拖进来。",
                    "reason": "没说主题、也没材料"}

    # 承接用户对澄清问题的简短回答
    previous = [m for m in history if m.get("role") in ("user", "assistant")]
    if (not has_files and not has_artifact and len(previous) >= 3
            and previous[-1].get("role") == "user"
            and previous[-2].get("role") == "assistant"
            and ("？" in previous[-2].get("text", "") or "?" in previous[-2].get("text", ""))):
        original = next((m["text"] for m in reversed(previous[:-2])
                         if m.get("role") == "user" and _kind_from_text(m.get("text", ""))
                         and any(w in m.get("text", "") for w in GENERATE_WORDS)), "")
        answer = text.strip()
        if original and answer and len(answer) <= 80:
            brief = original + "。用户补充的具体主题：" + answer
            return {**result, "action": "generate", "kind": _kind_from_text(original),
                    "brief": brief, "pages": _pages_from_text(original), "question": "",
                    "use_files": False, "reason": "承接用户对主题的补充"}

    if action == "clarify" and has_files:
        if fallback["action"] in ("generate", "read", "revise"):
            return fallback
        if fallback["action"] == "chat":
            return {**fallback, "action": "generate", "kind": explicit_kind or "docx",
                    "brief": text, "use_files": True, "reason": "有材料 → 直接生成"}
    if action == "clarify" and not result["question"]:
        result["question"] = "想做成什么主题、给谁看？说一句就行。"
    if action == "generate" and not has_files and not has_topic(text) and kind in ("pptx", "docx", "xlsx", "chart"):
        return {**result, "action": "clarify", "brief": "",
                "question": "这份内容要讲什么主题？给我一句话主题或要点，或者把材料拖进来。",
                "reason": "没说主题、也没材料"}
    return result


def revise_plan(target_text: str, instruction: str, material_hint: str = "",
                *, cancel_event: threading.Event | None = None) -> dict[str, Any]:
    """让模型给出「改这一页」后的标题与要点。失败时退回原文。"""
    prompt = (
        f"这一页现在的文字：\n{target_text[:1200]}\n\n"
        f"用户要求：{instruction}\n\n"
        + (f"材料里可用的数字/事实：{material_hint[:800]}\n" if material_hint else "")
    )
    try:
        raw = llm.chat(
            [{"role": "system", "content": REVISE_JSON_SYSTEM}, {"role": "user", "content": prompt}],
            temperature=0.3,
            max_tokens=500,
            json_object=True,
            timeout=120,
            cancel_event=cancel_event,
        )
        data = llm.extract_json(raw)
    except llm.LLMCancelled:
        raise
    except llm.LLMError:
        return {}
    bullets = [str(item).strip() for item in (data.get("bullets") or []) if str(item).strip()][:6]
    if not bullets:
        return {}
    return {"title": str(data.get("title") or "").strip()[:60], "bullets": bullets}


def json_dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False)
