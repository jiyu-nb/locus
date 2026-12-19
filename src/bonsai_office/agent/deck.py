"""写 PPT：内容由对话模型规划，写盘走本仓库产物层的 `render_styled_deck`。

为什么不用自己拼 python-pptx：本仓库的写入器会在产物里留下门禁可回读的
自证标记（`cSld@name` 记页型、标题形状名 `pptx-title`）。自己拼的 pptx
没有这些标记，`content_amount` 会把封面当正文页判「内容不足」——
不是门禁苛刻，是产物没按契约写。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def build_deck(
    plan: dict[str, Any],
    dest: Path,
    *,
    template_id: str = "",
    template_path: str = "",
) -> dict[str, Any]:
    """plan = {title, subtitle, theme?, template_id?, template_path?, cover_points?, slides:[{heading, bullets, layout?, icon?, table?, chart?}]}"""
    from bonsai_office.artifacts.content import ChartContent, SeriesContent, DeckContent, SlideContent, TableContent
    from bonsai_office.artifacts.pptx_design import render_styled_deck

    slides: list[SlideContent] = []
    slide_layouts: list[str] = []
    slide_icons: list[str] = []
    subtitle = str(plan.get("subtitle") or "").strip()
    cover_points = [str(item).strip() for item in plan.get("cover_points") or [] if str(item).strip()]
    cover_body = subtitle + (("\n" + "\n".join(cover_points)) if cover_points else "")
    slides.append(SlideContent(slide_kind="cover", title=str(plan.get("title") or "演示文稿"),
                               paragraph=cover_body))

    for item in plan.get("slides") or []:
        bullets = tuple(str(b).strip() for b in item.get("bullets") or [] if str(b).strip())
        tbl_spec = item.get("table")
        table_obj = None
        if isinstance(tbl_spec, dict):
            header = tuple(str(h).strip() or f"列{i + 1}" for i, h in enumerate(tbl_spec.get("header") or []))
            rows_raw = tbl_spec.get("rows") or []
            norm_rows = tuple(
                tuple(str(c).strip() for c in list(r)[:len(header)])
                for r in rows_raw if isinstance(r, (list, tuple)) and any(str(c).strip() for c in r)
            )
            if len(header) >= 2 and norm_rows:
                table_obj = TableContent(
                    header=header,
                    rows=norm_rows,
                    caption=str(tbl_spec.get("caption") or "").strip(),
                )

        chart_obj = None
        ch_spec = item.get("chart")
        if isinstance(ch_spec, dict) and table_obj is None:
            cats = tuple(str(c).strip() for c in ch_spec.get("categories") or [] if str(c).strip())
            series_raw = ch_spec.get("series") or []
            series_objs = []
            for s in series_raw:
                if isinstance(s, dict) and s.get("values"):
                    vals = tuple(float(v) for v in s["values"])
                    series_objs.append(SeriesContent(name=str(s.get("name") or "系列"), values=vals))
            if cats and series_objs:
                chart_obj = ChartContent(
                    chart_type=str(ch_spec.get("chart_type") or "bar"),
                    title=str(ch_spec.get("title") or "").strip(),
                    categories=cats,
                    series=tuple(series_objs),
                )

        if not bullets and table_obj is None and chart_obj is None:
            continue
        slides.append(SlideContent(
            slide_kind="content",
            title=str(item.get("heading") or "核心内容"),
            bullets=bullets,
            table=table_obj,
            chart=chart_obj,
        ))
        slide_layouts.append(str(item.get("layout") or "").strip())
        slide_icons.append(str(item.get("icon") or "").strip())

    deck = DeckContent(title=str(plan.get("title") or "演示文稿"), slides=tuple(slides))
    dest.parent.mkdir(parents=True, exist_ok=True)
    eff_template_id = str(template_id or plan.get("template_id") or "").strip()
    eff_template_path = str(template_path or plan.get("template_path") or "").strip()
    render_styled_deck(
        deck,
        dest,
        theme=str(plan.get("theme") or "").strip(),
        slide_layouts=slide_layouts,
        slide_icons=slide_icons,
        template_id=eff_template_id,
        template_path=eff_template_path,
    )
    return {"pages": len(deck.slides), "kinds": deck.kinds, "path": dest}
