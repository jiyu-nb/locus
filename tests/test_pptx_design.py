from __future__ import annotations

import json
import shutil
from pathlib import Path

from pptx import Presentation

from bonsai_office.agent import deck
from bonsai_office.artifacts import pptx_design, pptx_writer
from bonsai_office.artifacts.content import ChartContent, DeckContent, SeriesContent, SlideContent, TableContent
from bonsai_office.artifacts.pptx_lint import _contrast_ratio, lint_pptx
from bonsai_office.gates.report import check_artifact


SHOWCASE_MATERIAL = (
    "2026年第三季度华东区营业收入达到1840万元，同比增长14.5%，整体回款率达到88.2%。\n"
    "华南区实现营收1120万元，同比提升2.1%，受大客户预算节奏影响回款周期为61天。\n"
    "华北区实现营收860万元，同比增长9.4%，新签重点客户18家，项目交付按期率保持96%。\n"
    "第三季度公司共完成交付项目42个，整体毛利率较上半年提升3.8个百分点。\n"
    "渠道拓展方面完成华东五省重点伙伴签约，建立周度项目跟踪与交付里程碑看板。\n"
    "供应链团队提前锁定核心模组备货额度，降低旺季突发断供风险并压缩运输成本。\n"
    "风险应对方面梳理2份补充协议审批流程，严格落实法务终审前置合规审查。\n"
    "下一阶段重点推进高毛利标杆客户复购、华南区回款专项督办及自动化报价工具上线。\n"
)


def _sample_plan(theme: str = "cobalt", *, template_id: str = "", template_path: str = "") -> dict:
    return {
        "title": "2026年第三季度区域经营复盘",
        "subtitle": "聚焦营收结构、关键风险防线与后续冲刺举措",
        "theme": theme,
        "template_id": template_id,
        "template_path": template_path,
        "slides": [
            {
                "heading": "核心经营指标总览",
                "layout": "kpi_metrics",
                "icon": "trend",
                "bullets": [
                    "2026年第三季度华东区营业收入达到1840万元，同比增长14.5%，整体回款率达到88.2%。",
                    "华南区实现营收1120万元，同比提升2.1%，受大客户预算节奏影响回款周期为61天。",
                    "第三季度公司共完成交付项目42个，整体毛利率较上半年提升3.8个百分点。",
                ],
            },
            {
                "heading": "重点推进与支撑举措",
                "layout": "card_grid",
                "icon": "layers",
                "bullets": [
                    "渠道拓展：完成华东五省重点伙伴签约，建立周度项目跟踪与交付里程碑看板。",
                    "供应链保障：提前锁定核心模组备货额度，降低旺季突发断供风险并压缩运输成本。",
                    "合规风控：梳理2份补充协议审批流程，严格落实法务终审前置合规审查。",
                    "客户增长：下一阶段重点推进高毛利标杆客户复购，华南区开展回款专项督办。",
                ],
            },
            {
                "heading": "区域协同与风控对策",
                "layout": "two_column",
                "icon": "shield",
                "bullets": [
                    "华北区实现营收860万元，同比增长9.4%，新签重点客户18家，项目交付按期率保持96%。",
                    "2026年第三季度华东区营业收入达到1840万元，渠道拓展完成华东五省重点伙伴签约。",
                    "华南区实现营收1120万元，受大客户预算节奏影响回款周期为61天，启动回款专项督办。",
                    "风险应对方面梳理2份补充协议审批流程，严格落实法务终审前置合规审查与工具上线。",
                ],
            },
            {
                "heading": "各区域指标对比明细",
                "bullets": [
                    "2026年第三季度华东区营业收入达到1840万元，同比增长14.5%，整体回款率达到88.2%。",
                    "华南区实现营收1120万元，同比提升2.1%，华北区实现营收860万元，同比增长9.4%。",
                ],
                "table": {
                    "header": ["区域", "第三季度营收", "同比增速", "关键指标"],
                    "rows": [
                        ["华东区", "1840万元", "14.5%", "回款率88.2%"],
                        ["华南区", "1120万元", "2.1%", "回款周期61天"],
                        ["华北区", "860万元", "9.4%", "按期率96%"],
                    ],
                },
            },
        ],
    }


def test_template_registry_integrity_and_wcag_contrast():
    reg_path = pptx_design.REGISTRY_PATH
    assert reg_path.is_file(), "registry.json must exist"
    assert (pptx_design.ASSETS_TEMPLATES_DIR / "THIRD_PARTY_LICENSES.md").is_file()

    raw = json.loads(reg_path.read_text(encoding="utf-8"))
    templates = raw.get("templates") or []
    assert len(templates) >= 18

    reg = pptx_design.load_template_registry()
    for legacy in ("cobalt", "slate", "editorial", "obsidian"):
        assert legacy in reg and legacy in pptx_design.THEMES

    master_count = 0
    cover_styles_seen = set()
    for tid, spec in reg.items():
        cover_styles_seen.add(spec.cover_style)
        assert spec.cover_style in pptx_design.COVER_STYLES
        assert len(spec.safe_content_box) == 4
        pal = spec.palette
        assert _contrast_ratio(pal.body, pal.card) >= 4.5, f"{tid} body/card contrast < 4.5"
        assert _contrast_ratio(pal.title, pal.canvas) >= 4.5, f"{tid} title/canvas contrast < 4.5"
        assert _contrast_ratio(pal.table_hdr_text, pal.table_hdr) >= 4.5, f"{tid} table_hdr contrast < 4.5"
        assert _contrast_ratio(pal.cover_title, pal.cover_bg) >= 4.5, f"{tid} cover contrast < 4.5"
        if spec.is_master_template:
            master_count += 1
            assert spec.pptx_path is not None and spec.pptx_path.is_file()
            prs = Presentation(str(spec.pptx_path))
            assert len(prs.slides) == 0, f"{tid} master should have 0 sample slides"

    assert master_count >= 8
    assert len(cover_styles_seen) >= 6


def test_all_cover_styles_and_all_content_layouts_lint_clean(tmp_path: Path):
    # 1) Verify every cover style renders cleanly and passes pptx_lint
    cover_examples = {
        "split_left": "cobalt",
        "top_band": "slate",
        "editorial_magazine": "editorial-forest",
        "dark_grid": "obsidian",
        "minimal_type": "bold-poster",
        "geometric_slash": "cobalt-grid",
        "template_master": "lo_midnightblue",
    }
    for style_name, tid in cover_examples.items():
        spec = pptx_design.get_template(tid)
        assert spec is not None and spec.cover_style == style_name
        d = DeckContent(
            title="全风格封面验收演示",
            slides=(
                SlideContent(slide_kind="cover", title=f"{style_name} 风格封面构图验证", paragraph="副标题信息与关键摘要展示"),
                SlideContent(
                    slide_kind="content",
                    title="标准正文页验证",
                    bullets=(
                        "双重保障机制确保预算执行透明可控，避免跨部门协同出现信息孤岛。",
                        "重点项目按周度里程碑推进并建立量化考核看板，持续提升交付效率。",
                        "强化风险预警与法务合规前置审查，筑牢企业稳健经营安全底线。",
                        "面向核心业务场景沉淀可复用方法论与标准模板，支撑规模化推广。",
                    ),
                ),
            ),
        )
        out = tmp_path / f"cover_{style_name}.pptx"
        pptx_design.render_styled_deck(d, out, template_id=tid)
        rep = lint_pptx(out)
        assert rep.ok, f"cover {style_name} lint errors: {rep.errors}"
        assert not rep.warnings, f"cover {style_name} lint warnings: {rep.warnings}"

    # 2) Verify all 12 content layouts in a single comprehensive deck
    std_bullets = (
        "核心指标：华东区营业收入达到1840万元，同比增长14.5%，整体回款率达到88.2%。",
        "供应链保障：提前锁定核心模组备货额度，降低旺季突发断供风险并压缩运输成本。",
        "双重风控机制：梳理2份补充协议审批流程，严格落实预算执行与法务终审前置合规审查。",
        "增长冲刺：下一阶段重点推进高毛利标杆客户复购、华南区回款专项督办及工具上线。",
    )
    slides = [SlideContent(slide_kind="cover", title="全版式渲染验收总览", paragraph="覆盖12种结构化内容版式与无断词自然换行")]
    layouts_to_test = [
        "kpi_metrics", "card_grid", "two_column", "timeline",
        "process_steps", "split_feature", "matrix_2x2", "hero_quote",
        "closing_summary", "title_body",
    ]
    for lo in layouts_to_test:
        slides.append(SlideContent(slide_kind="content", title=f"版式验证：{lo}", bullets=std_bullets))
    # Add table_focus and chart_focus slides
    slides.append(
        SlideContent(
            slide_kind="content",
            title="表格聚焦版式验证",
            bullets=std_bullets[:2],
            table=TableContent(
                header=("区域", "营收", "同比增速"),
                rows=(("华东区", "1840万元", "14.5%"), ("华南区", "1120万元", "2.1%")),
            ),
        )
    )
    slides.append(
        SlideContent(
            slide_kind="content",
            title="图表聚焦版式验证",
            bullets=std_bullets[:3],
            chart=ChartContent(
                chart_type="bar",
                title="区域营收对比",
                categories=("华东", "华南", "华北"),
                series=(SeriesContent(name="营收(万元)", values=(1840.0, 1120.0, 860.0)),),
            ),
        )
    )
    full_deck = DeckContent(title="全版式渲染验收总览", slides=tuple(slides))
    out_all = tmp_path / "all_12_layouts.pptx"
    pptx_design.render_styled_deck(
        full_deck,
        out_all,
        theme="editorial-forest",
        slide_layouts=layouts_to_test + ["table_focus", "chart_focus"],
    )
    rep_all = lint_pptx(out_all)
    assert rep_all.ok, f"all_12_layouts lint errors: {rep_all.errors}"
    assert not rep_all.warnings, f"all_12_layouts lint warnings: {rep_all.warnings}"

    # Verify zero mid-word hard line breaks (every card bullet is a single paragraph with word_wrap=True)
    prs = Presentation(str(out_all))
    card_slide = prs.slides[2]  # card_grid
    bullet_shapes = [sh for sh in card_slide.shapes if getattr(sh, "has_text_frame", False) and sh.name != pptx_writer.TITLE_SHAPE_NAME]
    assert len(bullet_shapes) == 4
    for sh in bullet_shapes:
        assert sh.text_frame.word_wrap is True
        non_empty_paras = [p.text for p in sh.text_frame.paragraphs if p.text.strip()]
        assert len(non_empty_paras) == 1, f"Expected single natural paragraph, got hard-split: {non_empty_paras}"


def test_adjacent_layout_deduplication():
    bullets = ("第一条要点说明核心背景与现状分析。", "第二条要点说明关键路径与实施举措。", "第三条要点说明资源协同与保障机制。", "第四条要点说明验收标准与后续跟踪。")
    prev = ""
    chosen_seq = []
    for i in range(6):
        s = SlideContent(slide_kind="content", title=f"专题分析模块{i + 1}", bullets=bullets)
        cur = pptx_design.choose_slide_layout(s, i, prev, "", total_content=6)
        assert cur != prev, f"Adjacent slide {i} repeated layout {cur}"
        chosen_seq.append(cur)
        prev = cur
    assert len(set(chosen_seq)) >= 4


def test_styled_deck_passes_all_gates_across_themes_and_masters(tmp_path: Path):
    mat_dir = tmp_path / "materials"
    mat_dir.mkdir()
    (mat_dir / "材料.txt").write_text(SHOWCASE_MATERIAL, encoding="utf-8")

    # 1) Legacy cobalt full gate check + readback parity
    dest = tmp_path / "showcase_cobalt.pptx"
    info = deck.build_deck(_sample_plan("cobalt"), dest)
    assert info["pages"] == 5
    res = check_artifact(
        str(dest),
        kind="pptx",
        request="请做一份5页汇报PPT，需要包含表格。",
        materials_dir=str(mat_dir),
        constraints={"page_count": {"mode": "exact", "value": 5, "source_span": "5页"}},
    )
    fails = [(r["name"], r["detail"]) for r in res if r["status"] == "fail"]
    assert not fails, f"cobalt gates failed: {fails}"
    assert lint_pptx(dest).ok

    v1 = pptx_writer.read_deck_views(dest)
    v2 = pptx_writer.read_slide_xml_views(dest)
    assert len(v1) == 5 and len(v2) == 5
    assert [x.title for x in v1] == [x.title for x in v2]

    # 2) Legacy slate / editorial / obsidian + real LibreOffice master + custom user template_path
    custom_master = tmp_path / "custom_corp_master.pptx"
    shutil.copyfile(pptx_design.ASSETS_TEMPLATES_DIR / "lo_blue_curve.pptx", custom_master)

    cases = [
        ("slate", "", ""),
        ("editorial", "", ""),
        ("obsidian", "", ""),
        ("", "lo_midnightblue", ""),
        ("", "", str(custom_master)),
    ]
    for idx, (th, tid, tpath) in enumerate(cases):
        td = tmp_path / f"case_{idx}_{th or tid or 'custom'}.pptx"
        deck.build_deck(_sample_plan(th, template_id=tid, template_path=tpath), td)
        assert td.is_file() and td.stat().st_size > 10000
        chk = check_artifact(str(td), kind="pptx", request="请做一份汇报PPT，需要包含表格。", materials_dir=str(mat_dir))
        tfails = [(r["name"], r["detail"]) for r in chk if r["status"] == "fail"]
        assert not tfails, f"case {(th, tid, tpath)} failed: {tfails}"
        lrep = lint_pptx(td)
        assert lrep.ok, f"case {(th, tid, tpath)} lint failed: {lrep.errors}"


def test_all_ten_lo_masters_and_custom_master_rendered_pixel_contrast(tmp_path: Path):
    """Render all 10 lo_* masters + custom blueprint master via LibreOffice and verify PIL contrast >= 4.5:1."""
    import subprocess
    import numpy as np
    from PIL import Image

    def _rel_lum(rgb) -> float:
        vals = []
        for c in rgb:
            s = float(c) / 255.0
            vals.append(s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4)
        return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]

    def _contrast(c1, c2) -> float:
        l1, l2 = _rel_lum(c1), _rel_lum(c2)
        return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)

    def _sample_box_contrast(png_path: Path, box_norm: tuple[float, float, float, float]) -> float:
        arr = np.array(Image.open(png_path).convert("RGB"))
        h, w, _ = arr.shape
        x0, y0, x1, y1 = int(w * box_norm[0]), int(h * box_norm[1]), int(w * box_norm[2]), int(h * box_norm[3])
        crop = arr[y0:y1, x0:x1].reshape(-1, 3)
        bg = np.median(crop, axis=0)
        lums = 0.2126 * crop[:, 0] + 0.7152 * crop[:, 1] + 0.0722 * crop[:, 2]
        bg_l = 0.2126 * bg[0] + 0.7152 * bg[1] + 0.0722 * bg[2]
        dists = np.abs(lums - bg_l)
        fg_pixels = crop[dists >= max(np.percentile(dists, 98.5), 1.0)]
        fg = np.median(fg_pixels, axis=0) if len(fg_pixels) else bg
        return _contrast(fg, bg)

    reg = pptx_design.load_template_registry()
    lo_ids = [tid for tid, s in reg.items() if s.is_master_template]
    assert len(lo_ids) == 10

    custom_copy = tmp_path / "user_blueprint.pptx"
    shutil.copyfile(pptx_design.ASSETS_TEMPLATES_DIR / "lo_blueprint_plans.pptx", custom_copy)

    deck_obj = DeckContent(
        title="母版视觉对比度全量验收演示",
        slides=(
            SlideContent(slide_kind="cover", title="母版标题高对比度与安全区验证", paragraph="覆盖全部十套开源母版与自定义母版自动检测"),
            SlideContent(
                slide_kind="content",
                title="内页标题可读性与版面安全区验证",
                bullets=(
                    "第一项要点：验证内页标题文字颜色与母版顶栏底色的实际像素对比度满足高可读性标准。",
                    "第二项要点：验证内容卡片安全区底边留足空间，确保不与母版页脚装饰图形发生重叠。",
                    "第三项要点：验证自定义母版自动识别背景明暗与角落装饰图，动态调整标题安全区位置。",
                    "第四项要点：验证中文自然换行与东亚字体渲染，确保无单字硬折行与越界溢出问题。",
                ),
            ),
        ),
    )

    cases = [(tid, tid, "") for tid in lo_ids] + [("custom_blueprint", "", str(custom_copy))]
    pptx_paths: list[str] = []
    specs_used = {}
    for name, tid, tpath in cases:
        out_p = tmp_path / f"{name}.pptx"
        pptx_design.render_styled_deck(deck_obj, out_p, template_id=tid, template_path=tpath)
        assert lint_pptx(out_p).ok, f"{name} lint failed"
        pptx_paths.append(str(out_p))
        specs_used[name] = pptx_design.pick_template(deck_obj.title, template_id=tid, template_path=tpath)

    subprocess.run(["soffice", "--headless", "--convert-to", "pdf", "--outdir", str(tmp_path)] + pptx_paths, check=True, capture_output=True)

    for name, _, _ in cases:
        subprocess.run(["pdftoppm", "-png", "-r", "120", str(tmp_path / f"{name}.pdf"), str(tmp_path / name)], check=True)
        sp = specs_used[name]
        hb = sp.header_box or (0.62, 0.34, 12.09, 0.84)
        c_box = (hb[0] / 13.333, hb[1] / 7.5, min((hb[0] + 6.5) / 13.333, 0.95), (hb[1] + hb[3]) / 7.5)
        cov_box = (0.10, 0.28, 0.82, 0.54)
        r_cov = _sample_box_contrast(tmp_path / f"{name}-1.png", cov_box)
        r_hdr = _sample_box_contrast(tmp_path / f"{name}-2.png", c_box)
        assert r_cov >= 4.5, f"{name} cover rendered contrast too low: {r_cov:.2f}:1"
        assert r_hdr >= 4.5, f"{name} header rendered contrast too low: {r_hdr:.2f}:1"
