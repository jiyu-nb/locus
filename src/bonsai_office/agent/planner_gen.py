"""规划大纲：模型只做「分组与命名」，正文用材料原句。

为什么不让模型重写正文：2B 级本地模型会把数字写错、把页数写超，
而「材料里的数字必须原样保留」是这份产品的硬约束。这里让模型只决定
「哪几句归哪一页、每页叫什么」，正文一律取材料原句 —— 数字天然原样，
provenance 也能真判。
"""

from __future__ import annotations

import re
from typing import Any

from . import llm

SPLIT_RE = re.compile(r"(?<=[。！？；\n])")
NUM_RE = re.compile(r"\d+(?:\.\d+)?%?")
HEADING_RE = re.compile(r"^[一二三四五六七八九十]+[、.．]")

#: 每页正文（不含标题）的目标「有效字符」数：门禁下限 120（标点空白不计），
#: 这里按 140 组织句子，留出排版余量。
PAGE_TARGET = 150
#: 门禁下限 120 有效字符；这里按 130 设硬地板，留出排版差异的余量。
PAGE_FLOOR = 130
PAGE_MAX_BULLETS = 6

PLAN_SYSTEM = """你在根据用户要求编排一份 PPT。只输出 JSON：
{"title":"封面标题","subtitle":"一句话副标题","theme":"cobalt|slate|editorial|obsidian|editorial-forest|cobalt-grid|signal|bold-poster|monochrome|mat|studio|emerald-editorial","template_id":"可选母版ID(如lo_midnightblue|lo_blue_curve|lo_blueprint_plans|lo_focus|lo_grey_elegant|lo_growing_liberty|lo_inspiration|lo_metropolis|lo_portfolio|lo_vivid，可留空)",
 "pages":[{"heading":"页标题","use":["S1","S2","S4"],"layout":"kpi_metrics|card_grid|two_column|timeline|process_steps|split_feature|matrix_2x2|hero_quote|closing_summary","icon":"trend|target|shield|users|clock|chart|check|layers|spark|briefcase","close":false}]}
规则：
1. 只能用给定的句子编号，不许自己写内容、不许改写句子。
2. 每页 4 到 6 个编号，按逻辑分组；除结论页外，同一编号不要在两页重复用。
3. 最后一页 close=true，标题贴合主题并适合收尾，use 里选总结性内容（最多 4 句）。
4. 页数与要求的正文页数一致。
5. 标题与小标题必须提炼为简洁独立的正式短语（≤18字），禁止照抄用户指令原话，禁止出现“示例/模拟/草稿/待填/待补充/标题/正文”等字样。"""

TABLE_REQ_KWS = ("表格", "对比表", "汇总表", "明细表", "数据表", "列表", "清单", "该有的表格", "含表", "加表", "配表", "表格或图表", "表/图")
TOTAL_REQ_KWS = ("合计", "总计", "汇总页", "一页合计", "加一页汇总", "小计", "共计")


def wants_table(request: str) -> bool:
    req = str(request or "")
    return any(k in req for k in TABLE_REQ_KWS)


def wants_total(request: str) -> bool:
    req = str(request or "")
    return any(k in req for k in TOTAL_REQ_KWS)


def extract_embedded_table(material: str, request: str, *, generated_material: bool = False,
                           max_cols: int = 4, max_rows: int = 5, cell_max: int = 22,
                           include_caption: bool = False, cancel_event=None) -> dict[str, Any] | None:
    """复用 xlsx 结构化规划提取核心表格，裁剪列/行规模以适配 PPT/Word 版面且避免溢出。"""
    from . import planner_xlsx

    plan_data = planner_xlsx.plan_xlsx(
        material,
        f"请提取最核心的一张结构化对比/汇总表格用于报告展示：{request}",
        generated_material=generated_material,
        cancel_event=cancel_event,
    )
    sheets = [s for s in (plan_data.get("sheets") or []) if isinstance(s, dict)]
    if not sheets:
        return None
    best = max(sheets, key=lambda s: len(s.get("rows") or []) * max(len(s.get("header") or []), 1))
    header = [_smart_clip(str(h or "").strip(), 16) or f"列{i + 1}" for i, h in enumerate((best.get("header") or [])[:max_cols])]
    if len(header) < 2:
        return None
    eff_cell_max = max(cell_max, 38) if len(header) <= 2 else (max(cell_max, 28) if len(header) == 3 else cell_max)
    norm_rows: list[list[str]] = []
    seen_rows: set[tuple[str, ...]] = set()
    for row in (best.get("rows") or [])[:max_rows]:
        if not isinstance(row, (list, tuple)):
            continue
        cells = [_smart_clip(str(c or "").strip(), eff_cell_max) for c in row[:len(header)]]
        while len(cells) < len(header):
            cells.append("")
        key = tuple(cells)
        if any(cells) and key not in seen_rows:
            seen_rows.add(key)
            norm_rows.append(cells)
    if len(norm_rows) < 2:
        return None
    cap = str(best.get("name") or "").strip()[:20] if include_caption else ""
    return {
        "caption": cap,
        "header": header,
        "rows": norm_rows,
    }


def strip_locators(text: str) -> str:
    """去掉解析层加的 `[[第N段]]` 位置标记 —— 那是给人核对引用用的，
    写进产物就是占位符（门禁会按 FR-012 拦下）。"""
    lines = [line for line in (text or "").splitlines() if not line.strip().startswith("[[")]
    return "\n".join(lines).strip()


BAD_BODY_HEADINGS = frozenset({"封面", "封底", "标题", "正文", "目录", "幻灯片", "内容"})


def _is_nav_noise(text: str) -> bool:
    if any(m in text for m in ("当前位置：", "首页 >", "当前页", "跳转到", "上一页", "下一页")):
        return True
    toks = [t for t in text.split() if t]
    if len(toks) >= 8:
        short_cnt = sum(1 for t in toks if len(t) <= 3)
        if short_cnt / len(toks) >= 0.75:
            return True
    return False


def _clean_body_heading(heading: str, idx: int = 1) -> str:
    h = str(heading or "").strip()
    if not h or h in BAD_BODY_HEADINGS:
        return f"核心要点 {idx}" if idx > 1 else "核心要点"
    return h


def _smart_clip(text: str, limit: int) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(s) <= limit:
        return s
    cut = limit
    while cut > 6 and s[cut - 1].isascii() and s[cut - 1].isalnum() and cut < len(s) and s[cut].isascii() and s[cut].isalnum():
        cut -= 1
    cand = s[:cut].rstrip()
    for _ in range(2):
        cand = re.sub(r"(?:关于|以及|和|与|及|的|、|，|：|-)+$", "", cand).rstrip()
    return cand if len(cand) >= 4 else s[:limit].rstrip()


def sentences(material: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw_chunk in SPLIT_RE.split(material):
        parts = re.split(r"\s{2,}", raw_chunk) if len(raw_chunk) > 180 else [raw_chunk]
        for sub in parts:
            text = re.sub(r"\s+", " ", sub.strip().replace("\u3000", " "))
            if not text or HEADING_RE.match(text) or len(text) < 12 or text in seen:
                continue
            if _is_nav_noise(text):
                continue
            seen.add(text)
            out.append((f"S{len(out) + 1}", text))
    return out


def _numbers(text: str) -> list[str]:
    return NUM_RE.findall(text or "")


def content_chars(text: str) -> int:
    """与门禁同口径的有效字符数：CJK / 拉丁字母 / 数字，标点与空白不计。"""
    try:
        from bonsai_office.gates.content_amount import count_content_chars

        return count_content_chars(text)
    except Exception:  # noqa: BLE001
        return len([ch for ch in text or "" if ch.isalnum()])


def _sanitize_visual_field(value: Any, allowed: tuple[str, ...]) -> str:
    raw = str(value or "").strip().lower()
    return raw if raw in allowed else ""


def _sanitize_theme_or_template(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return ""
    try:
        from bonsai_office.artifacts.pptx_design import THEMES, load_template_registry
        if raw in THEMES or raw in load_template_registry():
            return raw
    except Exception:
        pass
    return ""


def plan(material: str, request: str, body_pages: int) -> dict[str, Any]:
    sents = sentences(material)
    if not sents:
        return {"title": "", "subtitle": "", "pages": [], "sents": []}
    valid = {sid: text for sid, text in sents}
    listing = "\n".join(f"{sid} {text}" for sid, text in sents)
    total_hint = "\n注意：用户明确要求末页为合计/汇总页，请确保最后一页（close=true）的标题包含「汇总」或「合计」，并优先选取带数字/金额的原句。" if wants_total(request) else ""
    prompt = (f"句子清单：\n{listing}\n\n用户要求：{request}\n\n"
              f"正文写 {body_pages} 页（不含封面）。{total_hint}")
    try:
        raw = llm.chat([{"role": "system", "content": PLAN_SYSTEM},
                        {"role": "user", "content": prompt}],
                       temperature=0.15, max_tokens=1100, json_object=True, timeout=240)
        data = llm.extract_json(raw)
    except llm.LLMError:
        data = {}

    def length(ids: list[str]) -> int:
        return content_chars("".join(valid[sid] for sid in ids if sid in valid))

    pages: list[dict[str, Any]] = []
    used: set[str] = set()
    for item in (data.get("pages") or [])[:body_pages]:
        if not isinstance(item, dict):
            continue
        close = bool(item.get("close"))
        picked: list[str] = []
        for sid in item.get("use") or []:
            sid = str(sid).strip().upper()
            if sid not in valid or sid in picked or (sid in used and not close):
                continue
            picked.append(sid)
        picked = picked[:4 if close else PAGE_MAX_BULLETS]
        if not picked:
            continue
        if not close:
            used.update(picked)
        pages.append({"heading": str(item.get("heading") or "").strip(),
                      "ids": picked, "close": close,
                      "layout": str(item.get("layout") or "").strip(),
                      "icon": str(item.get("icon") or "").strip()})

    if not pages:
        return {"title": "", "subtitle": "", "pages": [], "sents": sents}

    # 1) 结论页至少 3 句：从带数字的原句里补
    for page in pages:
        if not page["close"]:
            continue
        for sid, text in sents:
            if len(page["ids"]) >= 4:
                break
            if sid in page["ids"] or not _numbers(text):
                continue
            page["ids"].append(sid)

    # 2) 每页补足：先用没分配过的原句，再向最长的那页借
    for page in pages:
        if page["close"]:
            continue
        for sid, _text in sents:
            if length(page["ids"]) >= PAGE_TARGET or len(page["ids"]) >= PAGE_MAX_BULLETS:
                break
            if sid in page["ids"] or sid in used:
                continue
            page["ids"].append(sid)
            used.add(sid)
        while length(page["ids"]) < int(PAGE_TARGET * 0.7):
            donors = [other for other in pages
                      if other is not page and not other["close"]
                      and len(other["ids"]) > 3 and length(other["ids"]) >= PAGE_TARGET + 40]
            if not donors:
                break
            donor = max(donors, key=lambda item: length(item["ids"]))
            moved = donor["ids"].pop()
            page["ids"].append(moved)

    # 3) 页数不足就再开一页，保证「说几页就是几页」
    while len(pages) < body_pages:
        spare = [sid for sid, _ in sents if sid not in used]
        if not spare:
            break
        block = spare[:PAGE_MAX_BULLETS]
        used.update(block)
        pages.insert(len(pages) - 1 if pages[-1]["close"] else len(pages),
                     {"heading": "补充说明", "ids": block, "close": False})

    if not any(page["close"] for page in pages):
        pages[-1]["close"] = True
        if "结论" not in pages[-1]["heading"]:
            pages[-1]["heading"] = "总结"

    # 4) 硬地板：门禁要求每页 ≥120 有效字符，差 1 个字也是 fail（实测 119 被判失败）。
    #    先从最富的页借，借不到就把这一页并进相邻页 —— 宁可少一页，也不发一页凑不够的。
    for _ in range(6):
        short = [page for page in pages if length(page["ids"]) < PAGE_FLOOR]
        if not short:
            break
        page = short[0]
        donors = [other for other in pages
                  if other is not page and length(other["ids"]) >= PAGE_FLOOR + 60]
        if donors:
            donor = max(donors, key=lambda item: length(item["ids"]))
            page["ids"].append(donor["ids"].pop())
            continue
        if len(pages) == 1:
            break
        index = pages.index(page)
        target_page = pages[index - 1] if index > 0 else pages[index + 1]
        target_page["ids"].extend(page["ids"])
        target_page["close"] = target_page["close"] or page["close"]
        pages.remove(page)

    # 5) 地板合并会把页数压少；只要材料够，按目标页数重新均分，说几页就做几页。
    if len(pages) < body_pages:
        pages = _rebalance(pages, sents, body_pages)

    pages = pages[:body_pages]

    total_requested = wants_total(request)
    missing_total_note = False
    if total_requested and pages:
        last_page = pages[-1]
        if not any(w in str(last_page.get("heading") or "") for w in ("合计", "总计", "汇总", "小计", "共计")):
            last_page["heading"] = "核心数据汇总"
        if not any(_numbers(valid.get(sid, "")) for sid in last_page["ids"]):
            num_sids = [sid for sid, text in sents if _numbers(text) and sid not in last_page["ids"]]
            if num_sids:
                last_page["ids"] = (last_page["ids"][:2] + num_sids[:2])[:4]
            else:
                missing_total_note = True

    table_data = None
    if wants_table(request) and pages:
        table_data = extract_embedded_table(material, request, generated_material=False, max_cols=4, max_rows=5, cell_max=22, include_caption=False)

    return {"title": str(data.get("title") or "").strip(),
            "subtitle": str(data.get("subtitle") or "").strip(),
            "theme": _sanitize_theme_or_template(data.get("theme")),
            "template_id": _sanitize_theme_or_template(data.get("template_id")),
            "template_path": str(data.get("template_path") or "").strip(),
            "pages": pages, "sents": sents, "table": table_data,
            "missing_total_note": missing_total_note}


def _rebalance(pages: list[dict[str, Any]], sents: list[tuple[str, str]],
               body_pages: int) -> list[dict[str, Any]]:
    """页数不够、又没有剩余原句时，把已用原句按字数重新分组。

    为什么需要：模型常把 770 字材料塞进 4 页，此后「每页 ≥120 有效字符」
    的地板又会把小页并掉，于是「说 6 页做 5 页」。只要材料字数和句子粒度
    撑得住，就应当按用户要的页数做满，而且**不新增一个字**——只重新分组。
    分组用「最小化最大页字数」的动态规划，保持材料原有顺序，不跳读。
    """
    MIN_PAGE = 124  # 门禁下限 120 有效字符，留 4 字余量
    if body_pages < 2:
        return pages
    close = next((page for page in pages if page["close"]), None)
    body = [page for page in pages if not page["close"]]
    if not body:
        return pages
    raw_ids: list[str] = [sid for page in body for sid in page["ids"]]
    # 结论页按设计会重复引用正文原句；这里只按正文去重，不能因此放弃重排。
    used = list(dict.fromkeys(raw_ids))
    order = {sid: index for index, (sid, _text) in enumerate(sents)}
    used = sorted(used, key=lambda sid: order.get(sid, 9999))
    valid = dict(sents)

    def length(ids: list[str]) -> int:
        return content_chars("".join(valid.get(sid, "") for sid in ids))

    want = body_pages - (1 if close else 0)
    if want < 1 or length(used) < want * MIN_PAGE:
        return pages

    n = len(used)
    pref = [0]
    for sid in used:
        pref.append(pref[-1] + length([sid]))
    inf = 10 ** 9
    dp = [[inf] * (want + 1) for _ in range(n + 1)]
    cut = [[0] * (want + 1) for _ in range(n + 1)]
    dp[0][0] = 0
    for group in range(1, want + 1):
        for index in range(1, n + 1):
            for prev in range(index):
                if group > 1 and dp[prev][group - 1] == inf:
                    continue
                span = pref[index] - pref[prev]
                if span < MIN_PAGE:
                    continue
                candidate = max(dp[prev][group - 1] if group > 1 else 0, span)
                if candidate < dp[index][group]:
                    dp[index][group] = candidate
                    cut[index][group] = prev
    if dp[n][want] == inf:
        return pages

    groups: list[list[str]] = []
    index = n
    for group in range(want, 0, -1):
        prev = cut[index][group]
        groups.append(used[prev:index])
        index = prev
    groups.reverse()

    headings = [page["heading"] for page in body]
    rebuilt = [{"heading": headings[index] if index < len(headings) else "其他要点",
                "ids": ids, "close": False} for index, ids in enumerate(groups)]
    if close:
        rebuilt.append(close)
    if any(length(page["ids"]) < MIN_PAGE for page in rebuilt):
        return pages
    return rebuilt


def to_deck_plan(result: dict[str, Any]) -> dict[str, Any]:
    """转成产物层能直接渲染的结构。正文一律是材料原句。"""
    valid = {sid: text for sid, text in result.get("sents") or []}
    slides: list[dict[str, Any]] = []
    for page in result.get("pages") or []:
        bullets = [valid[sid] for sid in page["ids"] if sid in valid]
        if not bullets:
            continue
        if page.get("close"):
            bullets = [f"结论：{item.rstrip('。')}。" for item in bullets]
        slides.append({"heading": _clean_body_heading(page.get("heading") or "", len(slides) + 1), "bullets": bullets, "layout": page.get("layout", ""), "icon": page.get("icon", "")})
    if result.get("missing_total_note") and slides:
        slides[-1]["bullets"].append("材料未提供可直接加总的分项金额口径，以上按原文数据逐项汇总列示。")
    tbl = result.get("table")
    if isinstance(tbl, dict) and tbl.get("header") and tbl.get("rows") and slides:
        # 放到倒数第 2 页（若有），避免占用末页汇总/结论页；仅在表格行本身不足 128 字时保留少量完整原句，既达标 content_amount 又避免 LEAD_IN 溢出。
        target_idx = len(slides) - 2 if len(slides) >= 2 else 0
        tbl_chars = content_chars(" ".join(" ".join(r) for r in tbl["rows"]))
        if tbl_chars >= 128:
            slides[target_idx]["bullets"] = []
        else:
            lead: list[str] = []
            acc = tbl_chars
            for b in (slides[target_idx].get("bullets") or []):
                if not b.strip():
                    continue
                lead.append(b)
                acc += content_chars(b)
                if acc >= 128 or len(lead) >= 3:
                    break
            slides[target_idx]["bullets"] = lead
        slides[target_idx]["table"] = tbl
    return {"title": result.get("title") or "演示文稿",
            "subtitle": result.get("subtitle") or "",
            "theme": _sanitize_theme_or_template(result.get("theme")),
            "template_id": _sanitize_theme_or_template(result.get("template_id")),
            "template_path": str(result.get("template_path") or "").strip(),
            "slides": slides}


def capacity(material: str) -> int:
    """这份材料**实打实**能撑起几页正文（按每页 140 有效字符算）。"""
    return max(1, content_chars(material) // PAGE_TARGET)


def coverage(result: dict[str, Any]) -> tuple[int, int]:
    used = {sid for page in result.get("pages") or [] for sid in page["ids"]}
    total = len(result.get("sents") or [])
    return len(used), total


OUTLINE_TOPIC_SYSTEM = """你是中文演示文稿策划师。只输出一个 JSON 对象，不要任何解释：
{"title":"主标题（≤18字）","subtitle":"一句话副标题","theme":"cobalt|slate|editorial|obsidian|editorial-forest|cobalt-grid|signal|bold-poster|monochrome|mat|studio|emerald-editorial","template_id":"","slides":[{"heading":"页标题","focus":"这一页要讲什么","layout":"kpi_metrics|card_grid|two_column|timeline|process_steps|split_feature|matrix_2x2|hero_quote|closing_summary","icon":"trend|target|shield|users|clock|chart|check|layers|spark|briefcase"}]}
要求：
1. slides 数组长度严格等于 {body_pages}。
2. 每页 heading 简短有力（4-12 字），禁止照抄用户指令原话，不要写“第1页”“第一部分”等编号。
3. 最后一页必须是行动建议或总结页。"""

SLIDE_DRAFT_SYSTEM = """你是中文演示文稿撰稿人。根据给定主题与本页定位，写 4 条可以直接放进 PPT 的要点。只输出 JSON：
{"heading":"页标题","bullets":["要点1","要点2","要点3","要点4"]}
硬要求：
1. 必须恰好 4 条要点，每条是完整中文句子（28-48 字），总计至少 145 个字。
2. 内容具体、有方法论或可落地细节，避免空洞套话。
3. 不要编造虚假年份、具体百分比或不存在的调研数据，同时严禁输出 XXX、XX%、待填、待补充、示例 等占位符，请用定性描述代替未给数字。
4. 不要输出“第一段：”“第一条：”等提纲标记，不要与前几页重复。"""


def _clean_draft_line(line: str) -> str:
    cleaned = re.sub(r"^(?:[·•\-*]|\d+[.)、])\s*", "", (line or "").strip())
    try:
        from bonsai_office.textquality.scaffold import strip_outline_markers

        cleaned = strip_outline_markers(cleaned)
    except Exception:  # noqa: BLE001
        pass
    return cleaned.strip()


def draft_deck_from_topic(brief: str, total_pages: int = 6, *, seed: str = "",
                          cancel_event=None) -> dict[str, Any]:
    """无材料主题起草：先定逐页大纲，再逐页生成 4 条完整要点，避免 2B 模型产 2 页或重复页。"""
    target_total = max(2, min(12, total_pages or 6))
    body_pages = target_total - 1

    prompt = f"主题与要求：{brief}\n正文页数（不含封面）：{body_pages}"
    if seed.strip():
        prompt += f"\n参考草稿要点：\n{seed.strip()[:800]}"
    try:
        raw = llm.chat(
            [{"role": "system", "content": OUTLINE_TOPIC_SYSTEM.replace("{body_pages}", str(body_pages))},
             {"role": "user", "content": prompt}],
            temperature=0.35, max_tokens=700, json_object=True, timeout=120,
            cancel_event=cancel_event,
        )
        outline = llm.extract_json(raw)
    except llm.LLMCancelled:
        raise
    except Exception:  # noqa: BLE001
        outline = {}

    title = _clean_draft_line(str(outline.get("title") or ""))[:40] or re.sub(r"^.*?(?:做|写|生成)(?:一份|一个|个|份)?", "", brief).strip()[:28] or "专题汇报"
    subtitle = _clean_draft_line(str(outline.get("subtitle") or ""))[:60] or "专题汇报材料"

    raw_slides = [item for item in (outline.get("slides") or []) if isinstance(item, dict)]
    default_slots = [
        ("背景与核心定位", "交代主题背景、当前面临的核心痛点与总体目标"),
        ("关键洞察与分析", "拆解主要影响因素、核心矛盾与常见误区"),
        ("核心方法与路径", "提出分阶段推进策略、关键抓手与执行重点"),
        ("实践场景与应用", "说明典型落地场景、配合机制与协作方式"),
        ("保障措施与落地", "明确资源支持、风险防线与节点跟踪方式"),
        ("下一步行动计划", "总结核心结论并给出近期可执行的行动清单"),
    ]
    plan_slides: list[dict[str, str]] = []
    for idx in range(body_pages):
        if idx < len(raw_slides):
            h = _clean_draft_line(str(raw_slides[idx].get("heading") or ""))[:24]
            f = _clean_draft_line(str(raw_slides[idx].get("focus") or ""))[:80]
        else:
            h, f = "", ""
        if not h:
            slot_idx = -1 if idx == body_pages - 1 else min(idx, len(default_slots) - 2)
            h, default_f = default_slots[slot_idx]
            f = f or default_f
        lo = str(raw_slides[idx].get("layout") or "").strip() if idx < len(raw_slides) else ""
        ic = str(raw_slides[idx].get("icon") or "").strip() if idx < len(raw_slides) else ""
        plan_slides.append({"heading": h, "focus": f or h, "layout": lo, "icon": ic})

    used_bullets: set[str] = set()
    final_slides: list[dict[str, Any]] = []
    for idx, spec in enumerate(plan_slides):
        if cancel_event is not None and cancel_event.is_set():
            raise llm.LLMCancelled("已停止生成")
        slide_prompt = (
            f"整份PPT主题：{title}（用户需求：{brief}）\n"
            f"当前第 {idx + 1}/{body_pages} 页：{spec['heading']}\n"
            f"本页重点：{spec['focus']}\n"
            + (f"已用过的页标题（避免重复）：{', '.join(s['heading'] for s in final_slides)}\n" if final_slides else "")
        )
        bullets: list[str] = []
        heading = spec["heading"]
        try:
            raw_s = llm.chat(
                [{"role": "system", "content": SLIDE_DRAFT_SYSTEM},
                 {"role": "user", "content": slide_prompt}],
                temperature=0.45, max_tokens=550, json_object=True, timeout=120,
                cancel_event=cancel_event,
            )
            data_s = llm.extract_json(raw_s)
            cand_h = _clean_draft_line(str(data_s.get("heading") or ""))[:24]
            if cand_h and cand_h not in {s["heading"] for s in final_slides}:
                heading = cand_h
            for item in data_s.get("bullets") or []:
                line = _clean_draft_line(str(item))
                if len(line) >= 12 and line not in used_bullets:
                    bullets.append(line)
                    used_bullets.add(line)
        except llm.LLMCancelled:
            raise
        except Exception:  # noqa: BLE001
            pass

        seed_sents = [s for _, s in sentences(seed) if s not in used_bullets] if seed else []
        while len(bullets) < 4 and seed_sents:
            line = _clean_draft_line(seed_sents.pop(0))
            if line and line not in used_bullets:
                bullets.append(line)
                used_bullets.add(line)
        fallback_templates = [
            f"围绕「{heading}」，明确关键参与方职责分工与阶段性验收标准，确保任务推进有据可依。",
            f"在{spec['focus'][:24]}方面，优先解决高频卡点并建立常态化复盘机制，及时纠正偏差。",
            f"结合「{title}」整体目标，将核心事项拆解为可执行的近期动作与周度跟踪节点。",
            f"针对「{heading}」执行过程中的潜在风险，提前预留缓冲资源并设立明确升级路径。",
        ]
        for tpl in fallback_templates:
            if len(bullets) >= 4 and content_chars("".join(bullets)) >= PAGE_FLOOR:
                break
            if tpl not in used_bullets:
                bullets.append(tpl)
                used_bullets.add(tpl)

        final_slides.append({"heading": _clean_body_heading(heading, len(final_slides) + 1), "bullets": bullets[:6], "layout": spec.get("layout", ""), "icon": spec.get("icon", "")})

    if wants_total(brief) and final_slides:
        if not any(w in final_slides[-1]["heading"] for w in ("合计", "总计", "汇总", "小计", "共计")):
            final_slides[-1]["heading"] = "核心数据汇总"
        final_slides[-1]["bullets"].append("以上汇总口径依据各章节定性与定量指标梳理，具体分项数值以正式台账为准。")
    if wants_table(brief) and final_slides:
        tbl = extract_embedded_table(seed, brief, generated_material=True, max_cols=4, max_rows=5, cell_max=22, include_caption=False, cancel_event=cancel_event)
        if tbl:
            target_idx = len(final_slides) - 2 if len(final_slides) >= 2 else 0
            tbl_chars = content_chars(" ".join(" ".join(r) for r in tbl["rows"]))
            if tbl_chars >= 128:
                final_slides[target_idx]["bullets"] = []
            else:
                lead = []
                acc = tbl_chars
                for b in final_slides[target_idx]["bullets"]:
                    lead.append(b)
                    acc += content_chars(b)
                    if acc >= 128 or len(lead) >= 3:
                        break
                final_slides[target_idx]["bullets"] = lead
            final_slides[target_idx]["table"] = tbl

    return {"title": title, "subtitle": subtitle,
            "theme": _sanitize_theme_or_template(outline.get("theme")),
            "template_id": _sanitize_theme_or_template(outline.get("template_id")),
            "slides": final_slides}
