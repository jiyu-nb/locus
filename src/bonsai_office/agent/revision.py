"""改稿：在同一会话里只改需要改的那一页/那一节，其余内容原样保留。

刻意**不做**「整份重新生成」——那会让「只改结论页」变成「所有页都可能变」。
改完之后仍然跑原有门禁（``check_artifact``），结论如实回报。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

TITLE_TYPES = {"TITLE", "CENTER_TITLE", "VERTICAL_TITLE"}

#: 数字（含百分比、千分位、小数）。改稿时这些必须逐字保留，缺一个就是内容损坏。
NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*%?")
#: 一句被写入器拆成多段时的续行特征：上一行没收尾，下一行接着写。
TERMINALS = ("。", "！", "？", "；", "…", ":", "：", "%")

#: 文档尾部家具（编制/密级/来源定位/日期签名）。这些不是「某一节的正文」，
#: 改任何一节都不许碰 —— 实测改「整改与应对」把编制行和来源定位行一起删了。
TAIL_RE = re.compile(r"^(编制[:：]|编制单位|日期[:：]|密级[:：]|【[^】]*定位单位)")


def _merge_fragments(lines: list[str]) -> list[str]:
    """把被写入器拆断的句子拼回去。

    实测：`…全年支出预计达到 147 ` 与 `万元。` 是同一页文本框里的两段，
    只取前一段会把「万元」丢掉（数字被截断）。拼接只在上一行没有终止标点时发生，
    不做任何改写。
    """
    merged: list[str] = []
    for line in lines:
        text = (line or "").strip()
        if not text:
            continue
        if merged and not merged[-1].rstrip().endswith(TERMINALS):
            merged[-1] = merged[-1].rstrip() + text
        else:
            merged.append(text)
    return merged


def numbers_in(text: str) -> list[str]:
    return NUMBER_RE.findall(text or "")


def missing_numbers(before: str, after_lines: list[str]) -> list[str]:
    after = "\n".join(after_lines)
    return [token for token in dict.fromkeys(numbers_in(before)) if token not in after]


def _slide_text(slide) -> str:
    parts: list[str] = []
    for shape in slide.shapes:
        if shape.has_text_frame:
            text = shape.text_frame.text.strip()
            if text:
                parts.append(text)
    return "\n".join(parts)


def _slide_sentences(slide) -> list[str]:
    """页内句子（已把被拆断的续行拼回），给改稿选句与数字保真用。"""
    lines: list[str] = []
    for shape in slide.shapes:
        if shape.has_text_frame:
            lines.extend(shape.text_frame.text.splitlines())
    return _merge_fragments(lines)


def _is_title(shape) -> bool:
    # 本仓库写入器把标题形状命名为 `pptx-title`（不是 placeholder），
    # 只认 placeholder 会让「找标题」永远落到第一个文本框上（实测踩到）。
    if (shape.name or "").startswith("pptx-title"):
        return True
    try:
        if shape.is_placeholder:
            return str(shape.placeholder_format.type).split()[0] in TITLE_TYPES
    except (AttributeError, ValueError):
        pass
    return False


def pick_slide(prs, target: str) -> int:
    """按关键词找页；找不到就用最后一页（结论通常压轴）。"""
    if "最后一页" in target:
        return len(prs.slides) - 1
    numbered = re.search(r"第\s*(\d+)\s*页", target)
    if numbered:
        position = int(numbered.group(1))
        if not 1 <= position <= len(prs.slides):
            raise ValueError(f"这份 PPT 只有 {len(prs.slides)} 页，找不到第 {position} 页")
        return position - 1
    keywords = [word for word in ("结论", "总结", "小结", "摘要") if word in (target or "")]
    if keywords:
        for index, slide in enumerate(prs.slides):
            text = _slide_text(slide)
            if any(word in text for word in keywords):
                return index
    return len(prs.slides) - 1


def _set_frame(tf, lines: list[str]) -> None:
    while len(tf.paragraphs) < len(lines):
        tf.add_paragraph()
    for index, paragraph in enumerate(tf.paragraphs):
        text = lines[index] if index < len(lines) else ""
        runs = list(paragraph.runs)
        if runs:
            runs[0].text = text
            for run in runs[1:]:
                run.text = ""
        else:
            paragraph.text = text


def revise_pptx(source: Path, dest: Path, target: str, plan: dict[str, Any]) -> dict[str, Any]:
    from pptx import Presentation

    prs = Presentation(str(source))
    if not len(prs.slides):
        raise ValueError("这份 PPT 里没有页面，无法改稿")
    index = pick_slide(prs, target)
    slide = prs.slides[index]
    before = _slide_text(slide)

    title_shape = None
    body_shape = None
    for shape in slide.shapes:
        if not shape.has_text_frame:
            continue
        if _is_title(shape) and title_shape is None:
            title_shape = shape
        elif body_shape is None or len(shape.text_frame.text) > len(body_shape.text_frame.text):
            body_shape = shape
    if title_shape is None and plan.get("title_only"):
        raise ValueError("没有找到可独立修改的标题，原稿保留")
    if title_shape is None:
        for shape in slide.shapes:
            if shape.has_text_frame and shape.text_frame.text.strip():
                title_shape = shape
                break

    title = plan.get("title") or ""
    if title and title_shape is not None:
        _set_frame(title_shape.text_frame, [title])
    bullets = [str(item) for item in plan.get("bullets") or []]
    # 数字保真：这一页原有数字必须逐个出现在改写后的正文里。
    # 缺的用**原文句子**补回（仍是材料/原文里的话，不新造内容），并把补回情况如实回报。
    restored: list[str] = []
    gone = [] if plan.get("title_only") else missing_numbers(before, bullets)
    if gone:
        for sentence in _merge_fragments(before.splitlines()):
            if any(token in sentence for token in gone) and sentence not in bullets:
                bullets.append(sentence)
                restored.append(sentence)
        still = missing_numbers(before, bullets)
        if still:
            raise ValueError(
                "改稿会丢数字：" + "、".join(still) + "（原是这一页已有的数字）。已放弃这次改写，原版未动。")
    if bullets:
        if body_shape is not None:
            _set_frame(body_shape.text_frame, bullets)
        elif title_shape is not None and title_shape is not slide.shapes[0]:
            _set_frame(title_shape.text_frame, bullets)

    dest.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(dest))
    return {
        "slide": index + 1,
        "slides_total": len(prs.slides),
        "before": before,
        "after": _slide_text_from_file(dest, index),
        "title": title,
        "bullets": bullets,
        "restored": restored,
    }


def _slide_text_from_file(path: Path, index: int) -> str:
    try:
        from pptx import Presentation

        return _slide_text(Presentation(str(path)).slides[index])
    except Exception:  # noqa: BLE001 —— 只用于回读展示，失败不影响产物
        return ""


STOPWORDS = ("只改", "这一节", "这一页", "改成", "写得", "具体", "一点", "一点", "吧", "的", "请",
              "一节", "页", "段落", "部分")


#: 本仓库 docx 写入器把「节型」写进样式名（`KIND_STYLES`）。小标题就是这些样式，
#: 正文是 `List Bullet` / `List Number` / `Normal`。判小标题必须按这张表，
#: 不能按「非正文样式」猜 —— 猜错会把正文当小标题，节数膨胀、字数判定跟着崩。
HEADING_STYLES = {
    "Bonsai Content", "Bonsai Table", "Bonsai Chart",
    "Bonsai Section", "Bonsai Cover", "Bonsai Closing",
}
BODY_STYLE = "List Bullet"


def _style_name(paragraph) -> str:
    return (paragraph.style.name if paragraph.style is not None else "") or ""


def _is_heading(paragraph) -> bool:
    text = paragraph.text.strip()
    if not text:
        return False
    style = _style_name(paragraph)
    if style in HEADING_STYLES:
        return True
    return "heading" in style.lower() or style.startswith("标题")


def docx_sections(document) -> list[dict[str, Any]]:
    """把 docx 切成「小标题 + 正文区间」，用来定位要改的那一节。"""
    paragraphs = list(document.paragraphs)
    heads = [index for index, paragraph in enumerate(paragraphs)
             if paragraph.text.strip() and _is_heading(paragraph)]
    # 第 0 段是文档标题（写入器用 `Bonsai Doc Title`），不算小标题
    if len(heads) > 1 and heads[0] == 0:
        heads = heads[1:]
    # 尾部家具的起点：最后一节到文档末尾之间的「编制/密级/来源定位」段，
    # 不属于任何一节，任何改稿都不得删除（实测被删过）。
    tail_start = len(paragraphs)
    for index in range((heads[-1] + 1) if heads else 0, len(paragraphs)):
        if TAIL_RE.match(paragraphs[index].text.strip()):
            tail_start = index
            break
    sections: list[dict[str, Any]] = []
    for position, start in enumerate(heads):
        if position + 1 < len(heads):
            end = heads[position + 1]
        else:
            end = tail_start
        sections.append({"heading": paragraphs[start].text.strip(), "start": start, "end": end})
    return sections


def pick_section(document, target: str) -> dict[str, Any] | None:
    """按关键词找节：先精确包含，再按共同字打分，都找不到就用最后一节。"""
    sections = docx_sections(document)
    if not sections:
        return None
    wanted = (target or "").strip()
    for section in sections:
        if wanted and (wanted in section["heading"] or section["heading"] in wanted):
            return section
    cleaned = wanted
    for word in STOPWORDS:
        cleaned = cleaned.replace(word, "")
    cleaned = "".join(ch for ch in cleaned if not ch.isspace() and ch not in "，。、：:「」（）()")
    best, best_score = None, 0
    for section in sections:
        heading = section["heading"]
        score = sum(1 for ch in set(cleaned) if ch and ch in heading)
        if score > best_score:
            best, best_score = section, score
    return best or sections[-1]


def revise_docx(source: Path, dest: Path, target: str, plan: dict[str, Any]) -> dict[str, Any]:
    from docx import Document

    document = Document(str(source))
    section = pick_section(document, target)
    if section is None:
        raise ValueError("这份文档里没有可分节的小标题，没法只改一节")
    paragraphs = list(document.paragraphs)
    start, end = section["start"], section["end"]

    before = "\n".join(paragraph.text for paragraph in paragraphs[start:end])
    originals = [paragraph.text.strip() for paragraph in paragraphs[start + 1:end]
                 if paragraph.text.strip()]
    document_title = (paragraphs[0].text.strip() if paragraphs else "")
    # 正文段落必须沿用**正文样式**：拿小标题的样式去写要点，会让每一行都变成新小标题，
    # 节数膨胀、字数判定随之崩掉（实测 5 节变 11 节）。
    body_style = BODY_STYLE
    # 小标题默认保留原文：模型给的标题很容易把用户的指令原样抄进来（「只改预算这一节」），
    # 那既是回声也是错标题。只有当原标题本身是「这一页的标题」这类元描述时才替换。
    META = ("这一页", "本页", "这一节", "本节", "标题", "页面", "章节")
    heading = section["heading"]
    if any(word in heading for word in META) and plan.get("title"):
        paragraphs[start].text = plan["title"]
        section = {**section, "heading": plan["title"]}
    bullets = [str(item) for item in plan.get("bullets") or [] if str(item).strip()]
    # 文档标题不能被写成正文里的一个要点（实测：末尾多出一段重复标题）。
    if document_title:
        bullets = [item for item in bullets if item.strip() != document_title]
    # 数字保真：本节原有数字缺失时，用原文句子补回；补不回就放弃改写（不静默修补）。
    restored: list[str] = []
    gone = missing_numbers(before, bullets)
    if gone:
        for sentence in originals:
            if any(token in sentence for token in gone) and sentence not in bullets:
                bullets.append(sentence)
                restored.append(sentence)
        still = missing_numbers(before, bullets)
        if still:
            raise ValueError(
                "改稿会丢数字：" + "、".join(still) + "（原是这一节已有的数字）。已放弃这次改写，原版未动。")
    # 先把要改的区间清空，再按要点重写；区间外的段落一个字都不动。
    for paragraph in paragraphs[start + 1:end]:
        paragraph._p.getparent().remove(paragraph._p)
    anchor = paragraphs[start]
    for bullet in bullets:
        new_paragraph = document.add_paragraph(bullet, style=body_style)
        anchor._p.addnext(new_paragraph._p)
        anchor = new_paragraph

    headings_before = len(docx_sections(Document(str(source))))
    headings_after = len(docx_sections(document))
    if headings_after != headings_before:
        raise ValueError(
            f"改写后节数由 {headings_before} 变成 {headings_after}，说明新写入的段落被当成了小标题"
            "（正文样式没生效），已放弃这次改写")

    dest.parent.mkdir(parents=True, exist_ok=True)
    document.save(str(dest))
    return {"section": section["heading"], "before": before,
            "title": plan.get("title") or "", "bullets": bullets, "restored": restored}


def check(path: Path, kind: str, request: str) -> dict[str, Any]:
    """跑原有门禁；任何异常都如实记为「没检查」，绝不冒充通过。"""
    try:
        from bonsai_office.gates.report import check_artifact
    except Exception as error:  # noqa: BLE001
        return {"ok": None, "error": f"门禁不可用：{error}"}
    try:
        results = check_artifact(path=str(path), kind=kind, request=request)
    except Exception as error:  # noqa: BLE001
        return {"ok": None, "error": f"门禁执行失败：{error}"}
    passed = [item for item in results if str(item.get("status")) == "pass"]
    failed = [item for item in results if str(item.get("status")) == "fail"]
    skipped = [item for item in results if str(item.get("status")) == "not_checked"]
    return {
        "ok": not failed and not skipped,
        "total": len(results),
        "passed": len(passed),
        "failed": [str(item.get("name")) for item in failed],
        "not_checked": [str(item.get("name")) for item in skipped],
    }