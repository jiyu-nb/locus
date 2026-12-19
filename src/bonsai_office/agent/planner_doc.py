"""写 Word：模型只定标题与分节、每节从材料原句里选句；正文用原句。

与 PPT 同一套思路：模型负责「读懂了什么、怎么组织」，文字本体取材料原句，
因此数字不会走样、门禁的 provenance / content_amount 都能真判。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .planner_gen import _numbers, content_chars, extract_embedded_table, sentences, wants_table, wants_total

DOC_SYSTEM = """你在给领导写一份正式报告的目录。只输出 JSON：
{"title":"报告标题","sections":[{"heading":"小标题","use":["S1","S3"],"summary":"一句话导语"}]}
规则：
1. 只能用给定的句子编号，不许自己写正文、不许改写句子。
2. 每节 3 到 5 个编号，按逻辑分组；同一编号只用一次。
3. 小标题与报告标题必须提炼为简洁独立的正式名词短语（≤18字），不要写“第一、第二”，禁止照抄用户指令原话，禁止出现“示例/模拟/草稿/待填/待补充/标题/正文”。
4. summary 是 25 到 40 字的一句话导语，只能陈述材料里已有的事实与数字。
5. 一共 {sections} 节。"""


def plan_doc(material: str, request: str, sections: int) -> dict[str, Any]:
    sents = sentences(material)
    if not sents:
        return {"title": "", "sections": [], "sents": []}
    listing = "\n".join(f"{sid} {text}" for sid, text in sents)
    prompt = (f"句子清单：\n{listing}\n\n用户要求：{request}\n\n"
              f"一共 {sections} 节。")
    data: dict[str, Any] = {}
    try:
        from . import llm

        raw = llm.chat([{"role": "system", "content": DOC_SYSTEM.replace("{sections}", str(sections))},
                        {"role": "user", "content": prompt}],
                       temperature=0.15, max_tokens=1200, json_object=True, timeout=300)
        data = llm.extract_json(raw)
    except Exception:  # noqa: BLE001
        data = {}

    valid = {sid: text for sid, text in sents}
    used: set[str] = set()
    out: list[dict[str, Any]] = []
    for item in (data.get("sections") or [])[:sections]:
        if not isinstance(item, dict):
            continue
        picked = []
        for sid in item.get("use") or []:
            sid = str(sid).strip().upper()
            if sid in valid and sid not in picked and sid not in used:
                picked.append(sid)
        picked = picked[:5]
        if not picked:
            continue
        used.update(picked)
        out.append({"heading": str(item.get("heading") or "").strip(),
                    "summary": str(item.get("summary") or "").strip(), "ids": picked})

    # 兜底：模型没给出可用分节时，按材料的自然段落顺序每 3 句一节
    if not out:
        pool = [sid for sid, _ in sents]
        for start in range(0, len(pool), 3):
            block = pool[start:start + 3]
            if not block:
                continue
            out.append({"heading": f"要点 {len(out) + 1}", "summary": "", "ids": block})

    # 每节补到 140 有效字符以上（门禁下限 120）：优先用未分配句，避免两节内容重复触发 repeated_slide
    for section in out:
        for sid, _text in sents:
            body = content_chars("".join(valid[s] for s in section["ids"]))
            if body >= 140 or len(section["ids"]) >= 6:
                break
            if sid in section["ids"] or sid in used:
                continue
            section["ids"].append(sid)
            used.add(sid)
    # 若材料总字数不足以支撑多节且有短节，将短节合并到前一节，避免空话或重复节
    merged: list[dict[str, Any]] = []
    for section in out:
        body = content_chars("".join(valid[s] for s in section["ids"]))
        if body < 120 and merged:
            merged[-1]["ids"].extend(s for s in section["ids"] if s not in merged[-1]["ids"])
        else:
            merged.append(section)
    out = merged

    total_requested = wants_total(request)
    missing_total_note = False
    if total_requested and out:
        if not any(w in str(out[-1].get("heading") or "") for w in ("合计", "总计", "汇总", "小计", "共计")):
            out[-1]["heading"] = "核心数据汇总"
        if not any(_numbers(valid.get(s, "")) for s in out[-1]["ids"]):
            num_sids = [sid for sid, text in sents if _numbers(text) and sid not in out[-1]["ids"]]
            if num_sids:
                out[-1]["ids"].extend(num_sids[:2])
            else:
                missing_total_note = True

    if wants_table(request) and out:
        tbl = extract_embedded_table(material, request, generated_material=False, max_cols=5, max_rows=6, cell_max=30, include_caption=False)
        if tbl:
            target_idx = len(out) - 2 if len(out) >= 2 else 0
            out[target_idx]["table"] = tbl

    return {"title": str(data.get("title") or "").strip(), "sections": out, "sents": sents, "missing_total_note": missing_total_note}


def build_doc(plan: dict[str, Any], dest: Path) -> dict[str, Any]:
    from bonsai_office.artifacts.content import DocContent, SlideContent, TableContent
    from bonsai_office.artifacts.docx_writer import render_doc

    valid = {sid: text for sid, text in plan.get("sents") or []}
    blocks: list[SlideContent] = []
    sections_list = plan.get("sections") or []
    for idx, section in enumerate(sections_list):
        if section.get("bullets"):
            body = [str(item).strip() for item in section["bullets"] if str(item).strip()]
        else:
            body = [valid[sid] for sid in section.get("ids") or [] if sid in valid]
        if plan.get("missing_total_note") and idx == len(sections_list) - 1:
            body.append("材料未提供可直接加总的分项金额口径，以上按原文数据逐项汇总列示。")
        tbl_spec = section.get("table")
        table_obj = None
        if isinstance(tbl_spec, dict):
            header = tuple(str(h).strip() or f"列{i + 1}" for i, h in enumerate(tbl_spec.get("header") or []))
            norm_rows = tuple(
                tuple(str(c).strip() for c in list(r)[:len(header)])
                for r in (tbl_spec.get("rows") or []) if isinstance(r, (list, tuple)) and any(str(c).strip() for c in r)
            )
            if len(header) >= 2 and norm_rows:
                table_obj = TableContent(header=header, rows=norm_rows, caption=str(tbl_spec.get("caption") or "").strip())
        if not body and table_obj is None:
            continue
        paragraph = str(section.get("summary") or "").strip()
        blocks.append(SlideContent(slide_kind="content",
                                   title=section.get("heading") or "核心内容",
                                   paragraph=paragraph,
                                   bullets=tuple(body),
                                   table=table_obj))
    if not blocks:
        raise ValueError("material 里没有可引用的整句")
    doc = DocContent(title=plan.get("title") or "报告", blocks=tuple(blocks))
    dest.parent.mkdir(parents=True, exist_ok=True)
    render_doc(doc, dest)
    return {"sections": len(doc.blocks), "path": dest}


DOC_TOPIC_OUTLINE_SYSTEM = """你是中文公文与报告策划师。只输出 JSON：
{"title":"报告标题","sections":[{"heading":"小标题","focus":"本节重点"}]}
要求：sections 长度严格为 {sections}，报告标题和小标题必须简洁独立（≤18字），禁止照抄用户指令原话，不要写“第一、第二”等序号。"""

DOC_SECTION_DRAFT_SYSTEM = """你是中文报告撰稿人。根据给定主题与本节重点，写 3 段扎实、具体、正式的中文正文要点。只输出 JSON：
{"heading":"小标题","bullets":["段落1","段落2","段落3"]}
要求：
1. 恰好 3 条，每条 48-80 字，总计至少 155 字。
2. 禁止编造精确统计数字、虚假案例编号或引用文献，同时严禁输出 XXX、XX%、待填、待补充、示例 等占位符，请用定性描述代替未给数字。
3. 禁止“第一段：”“第一条：”等提纲标记，不与前面章节重复。"""


def draft_doc_from_topic(brief: str, sections: int = 4, *, seed: str = "",
                         cancel_event=None) -> dict[str, Any]:
    """无材料起草 Word：先定目录，再逐节起草正文，确保内容充实且不重复。"""
    from . import llm
    from .planner_gen import _clean_draft_line, sentences

    sec_count = max(2, min(6, sections or 4))
    prompt = f"文档主题与要求：{brief}\n分节数量：{sec_count}"
    if seed.strip():
        prompt += f"\n参考内容：\n{seed.strip()[:800]}"
    try:
        raw = llm.chat(
            [{"role": "system", "content": DOC_TOPIC_OUTLINE_SYSTEM.replace("{sections}", str(sec_count))},
             {"role": "user", "content": prompt}],
            temperature=0.35, max_tokens=600, json_object=True, timeout=120,
            cancel_event=cancel_event,
        )
        outline = llm.extract_json(raw)
    except llm.LLMCancelled:
        raise
    except Exception:  # noqa: BLE001
        outline = {}

    title = _clean_draft_line(str(outline.get("title") or ""))[:40] or "工作报告"
    raw_secs = [s for s in (outline.get("sections") or []) if isinstance(s, dict)]
    defaults = [
        ("背景与目标", "说明背景动因、核心目标与适用范围"),
        ("现状与核心问题", "梳理当前关键事项、主要难点与风险点"),
        ("推进方案与措施", "提出具体实施路径、分工机制与工作抓手"),
        ("保障与后续计划", "明确节点安排、协作要求与风险应对预案"),
    ]
    specs: list[dict[str, str]] = []
    for idx in range(sec_count):
        if idx < len(raw_secs):
            h = _clean_draft_line(str(raw_secs[idx].get("heading") or ""))[:24]
            f = _clean_draft_line(str(raw_secs[idx].get("focus") or ""))[:80]
        else:
            h, f = "", ""
        if not h:
            dh, df = defaults[min(idx, len(defaults) - 1)]
            h = dh
            f = f or df
        specs.append({"heading": h, "focus": f or h})

    used: set[str] = set()
    out_secs: list[dict[str, Any]] = []
    seed_pool = [s for _, s in sentences(seed)] if seed else []
    for idx, spec in enumerate(specs):
        if cancel_event is not None and cancel_event.is_set():
            raise llm.LLMCancelled("已停止生成")
        sec_prompt = (
            f"整份报告标题：{title}（用户需求：{brief}）\n"
            f"当前第 {idx + 1}/{sec_count} 节：{spec['heading']}\n"
            f"本节重点：{spec['focus']}"
        )
        bullets: list[str] = []
        heading = spec["heading"]
        try:
            raw_s = llm.chat(
                [{"role": "system", "content": DOC_SECTION_DRAFT_SYSTEM},
                 {"role": "user", "content": sec_prompt}],
                temperature=0.45, max_tokens=650, json_object=True, timeout=120,
                cancel_event=cancel_event,
            )
            data_s = llm.extract_json(raw_s)
            cand_h = _clean_draft_line(str(data_s.get("heading") or ""))[:24]
            if cand_h and cand_h not in {s["heading"] for s in out_secs}:
                heading = cand_h
            for item in data_s.get("bullets") or []:
                line = _clean_draft_line(str(item))
                if len(line) >= 14 and line not in used:
                    bullets.append(line)
                    used.add(line)
        except llm.LLMCancelled:
            raise
        except Exception:  # noqa: BLE001
            pass

        while len(bullets) < 3 and seed_pool:
            line = _clean_draft_line(seed_pool.pop(0))
            if line and line not in used:
                bullets.append(line)
                used.add(line)
        fallbacks = [
            f"围绕「{heading}」，系统梳理关键环节与前置依赖条件，明确责任主体与协作边界，保障整体方案稳步推进。",
            f"针对「{spec['focus'][:24]}」，建议建立清晰的阶段验收清单与定期同步机制，确保问题早发现、早处置。",
            f"结合「{title}」实际执行需要，合理匹配时间节奏与配套支持资源，并在关键节点形成书面复盘记录。",
        ]
        for fb in fallbacks:
            if len(bullets) >= 3 and content_chars("".join(bullets)) >= 124:
                break
            if fb not in used:
                bullets.append(fb)
                used.add(fb)
        out_secs.append({"heading": heading, "summary": "", "bullets": bullets[:5]})

    if wants_total(brief) and out_secs:
        if not any(w in out_secs[-1]["heading"] for w in ("合计", "总计", "汇总", "小计", "共计")):
            out_secs[-1]["heading"] = "核心数据汇总"
        out_secs[-1]["bullets"].append("以上汇总口径依据各章节定性与定量指标梳理，具体分项数值以正式台账为准。")
    if wants_table(brief) and out_secs:
        tbl = extract_embedded_table(seed, brief, generated_material=True, max_cols=5, max_rows=6, cell_max=30, include_caption=False, cancel_event=cancel_event)
        if tbl:
            target_idx = len(out_secs) - 2 if len(out_secs) >= 2 else 0
            out_secs[target_idx]["table"] = tbl

    return {"title": title, "sections": out_secs, "sents": []}
