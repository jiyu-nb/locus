"""Locus Modern PPTX Visual & Template Engine (Hybrid Open-Source Architecture).

Combines:
- 12 code-driven design systems (4 backward-compatible core themes + 8 MIT themes adapted from pptx-deck-kit)
- 10 cleaned real open-source `.pptx` master templates (LibreOffice Impress, MPL-2.0)
- Arbitrary user-provided `.pptx` master support (`template_path`) with auto dark/light contrast detection
- 7 distinct cover skeletons + 12 structured content layouts on a 12-column grid
- Natural PowerPoint word wrapping (zero mid-word CJK hard line breaks) & full gate compatibility
"""

from __future__ import annotations

import contextlib
import functools
import io
import json
import math
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.util import Inches, Pt

from .content import DeckContent, SlideContent
from .pptx_writer import (
    CSLD_NAME_SEP,
    EA_FONT,
    LATIN_FONT,
    SLIDE_HEIGHT_IN,
    SLIDE_WIDTH_IN,
    TITLE_SHAPE_NAME,
    _add_chart,
    _assert_renderable,
    _char_width_em,
    _boundary_gap_em,
    _parse_inline,
    _set_font,
    _set_paragraph_bullet,
    _split_figure_regions,
    decide_layout,
)

ASSETS_TEMPLATES_DIR = Path(__file__).resolve().parents[3] / "assets" / "pptx_templates"
REGISTRY_PATH = ASSETS_TEMPLATES_DIR / "registry.json"


@dataclass(frozen=True)
class ThemePalette:
    name: str
    canvas: str
    card: str
    card_alt: str
    border: str
    accent: str
    accent_soft: str
    accent_alt: str
    cover_bg: str
    cover_title: str
    cover_sub: str
    title: str
    body: str
    muted: str
    table_hdr: str
    table_hdr_text: str
    zebra: str
    header_text: str = ""


@dataclass(frozen=True)
class TemplateSpec:
    id: str
    name: str
    category: str
    source: str
    license: str
    pptx_file: str | None
    cover_style: str
    cover_master_idx: int
    content_master_idx: int
    safe_content_box: tuple[float, float, float, float]
    palette: ThemePalette
    latin_font: str = LATIN_FONT
    ea_font: str = EA_FONT
    header_box: tuple[float, float, float, float] | None = None
    header_bg: str | None = None

    @property
    def is_master_template(self) -> bool:
        return bool(self.pptx_file)

    @property
    def pptx_path(self) -> Path | None:
        if not self.pptx_file:
            return None
        p = Path(self.pptx_file)
        return p if p.is_absolute() else (ASSETS_TEMPLATES_DIR / p)


COVER_STYLES: tuple[str, ...] = (
    "split_left",
    "minimal_type",
    "top_band",
    "geometric_slash",
    "editorial_magazine",
    "dark_grid",
    "template_master",
)

ICON_KEYS: tuple[str, ...] = (
    "trend", "target", "shield", "users", "clock",
    "chart", "check", "layers", "spark", "briefcase",
)

# All supported content layouts (backward-compatible 4 + 8 new structured layouts)
VISUAL_LAYOUTS: tuple[str, ...] = (
    "kpi_metrics",
    "card_grid",
    "two_column",
    "timeline",
    "process_steps",
    "split_feature",
    "matrix_2x2",
    "hero_quote",
    "table_focus",
    "chart_focus",
    "closing_summary",
    "title_body",
)

ALL_LAYOUTS = VISUAL_LAYOUTS


def _palette_from_dict(name: str, d: dict[str, str]) -> ThemePalette:
    return ThemePalette(
        name=name,
        canvas=d["canvas"],
        card=d["card"],
        card_alt=d["card_alt"],
        border=d["border"],
        accent=d["accent"],
        accent_soft=d["accent_soft"],
        accent_alt=d["accent_alt"],
        cover_bg=d["cover_bg"],
        cover_title=d["cover_title"],
        cover_sub=d["cover_sub"],
        title=d["title"],
        body=d["body"],
        muted=d["muted"],
        table_hdr=d["table_hdr"],
        table_hdr_text=d["table_hdr_text"],
        zebra=d["zebra"],
        header_text=d.get("header_text") or d["title"],
    )


# Fallback built-in palettes if registry.json were ever absent
_FALLBACK_THEMES: dict[str, ThemePalette] = {
    "cobalt": ThemePalette(
        name="cobalt", canvas="F5F7FC", card="FFFFFF", card_alt="EEF2FF", border="DCE3F0",
        accent="2F4ED8", accent_soft="EBF0FF", accent_alt="1E40AF", cover_bg="0F172A",
        cover_title="FFFFFF", cover_sub="CBD5E1", title="0F172A", body="334155", muted="475569",
        table_hdr="1E3A8A", table_hdr_text="FFFFFF", zebra="F8FAFC",
    ),
    "slate": ThemePalette(
        name="slate", canvas="F7F9FB", card="FFFFFF", card_alt="EDF2F7", border="CBD5E1",
        accent="1E3A5F", accent_soft="E6EEF6", accent_alt="2B6CB0", cover_bg="10243E",
        cover_title="FFFFFF", cover_sub="CBD5E1", title="0F172A", body="334155", muted="475569",
        table_hdr="1E3A5F", table_hdr_text="FFFFFF", zebra="F1F5F9",
    ),
    "editorial": ThemePalette(
        name="editorial", canvas="FAF8F5", card="FFFFFF", card_alt="F2EFE9", border="DDD5C7",
        accent="1B5E4B", accent_soft="E6F2EE", accent_alt="9A450A", cover_bg="16362C",
        cover_title="FAF8F5", cover_sub="D6E5DF", title="1C1917", body="3F3B37", muted="57534E",
        table_hdr="1B5E4B", table_hdr_text="FFFFFF", zebra="F5F2EC",
    ),
    "obsidian": ThemePalette(
        name="obsidian", canvas="0F172A", card="1E293B", card_alt="253248", border="334155",
        accent="818CF8", accent_soft="273154", accent_alt="38BDF8", cover_bg="090E1A",
        cover_title="F8FAFC", cover_sub="CBD5E1", title="F8FAFC", body="E2E8F0", muted="94A3B8",
        table_hdr="312E81", table_hdr_text="FFFFFF", zebra="172235",
    ),
}


@functools.lru_cache(maxsize=1)
def load_template_registry() -> dict[str, TemplateSpec]:
    """Load all registered templates & code themes from assets/pptx_templates/registry.json."""
    specs: dict[str, TemplateSpec] = {}
    if REGISTRY_PATH.is_file():
        raw = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
        for item in raw.get("templates") or []:
            tid = str(item["id"]).strip()
            pal = _palette_from_dict(tid, item["palette"])
            box_raw = item.get("safe_content_box") or [0.58, 1.32, 12.17, 5.68]
            ff = item.get("font_family") or {}
            specs[tid] = TemplateSpec(
                id=tid,
                name=str(item.get("name") or tid),
                category=str(item.get("category") or "business"),
                source=str(item.get("source") or ""),
                license=str(item.get("license") or "MIT"),
                pptx_file=item.get("pptx_file"),
                cover_style=str(item.get("cover_style") or "split_left"),
                cover_master_idx=int(item.get("cover_master_idx", 0)),
                content_master_idx=int(item.get("content_master_idx", 0)),
                safe_content_box=(float(box_raw[0]), float(box_raw[1]), float(box_raw[2]), float(box_raw[3])),
                palette=pal,
                latin_font=str(ff.get("latin") or LATIN_FONT),
                ea_font=str(ff.get("ea") or EA_FONT),
                header_box=tuple(float(x) for x in item["header_box"]) if item.get("header_box") else None,
                header_bg=item.get("header_bg"),
            )
    if not specs:
        for k, pal in _FALLBACK_THEMES.items():
            specs[k] = TemplateSpec(
                id=k, name=k, category="business", source="Locus Core", license="MIT",
                pptx_file=None, cover_style="split_left", cover_master_idx=0, content_master_idx=0,
                safe_content_box=(0.58, 1.32, 12.17, 5.68), palette=pal,
            )
    return specs


def _build_themes_dict() -> dict[str, ThemePalette]:
    reg = load_template_registry()
    out = {k: v.palette for k, v in reg.items()}
    for k, pal in _FALLBACK_THEMES.items():
        out.setdefault(k, pal)
    return out


THEMES: dict[str, ThemePalette] = _build_themes_dict()


def get_template(template_id: str) -> TemplateSpec | None:
    key = (template_id or "").strip().lower()
    if not key:
        return None
    return load_template_registry().get(key)


def _rgb(hex_str: str) -> RGBColor:
    return RGBColor.from_string(hex_str.lstrip("#"))


def _rgba(hex_str: str, alpha: int = 255) -> tuple[int, int, int, int]:
    h = hex_str.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), alpha)


def _luminance(hex_str: str) -> float:
    h = hex_str.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _is_dark(hex_str: str) -> bool:
    return _luminance(hex_str) < 128.0


def pick_theme(title: str, subtitle: str = "", explicit: str = "") -> str:
    """Resolve theme/template id with backward compatibility for legacy 4 themes."""
    key = (explicit or "").strip().lower()
    if key in THEMES:
        return key
    joined = f"{title} {subtitle}"
    if any(w in joined for w in ("安全", "合规", "审计", "风控", "监管", "法务")):
        return "signal"
    if any(w in joined for w in ("预算", "决算", "财政", "政务", "政府", "政策", "公安")):
        return "lo_midnightblue"
    if any(w in joined for w in ("AI", "架构", "系统", "技术", "研发", "智能", "SaaS", "数字化", "工程", "蓝图")):
        return "obsidian"
    if any(w in joined for w in ("竞争", "矩阵", "SWOT", "市场", "营销", "发布", "增长")):
        return "cobalt-grid"
    if any(w in joined for w in ("战略", "复盘", "文化", "品牌", "教育", "环保", "转型", "年度")):
        return "editorial-forest"
    if any(w in joined for w in ("销售", "季度", "营收", "业绩", "回款")):
        return "cobalt"
    return "cobalt"


def pick_template(
    title: str,
    subtitle: str = "",
    *,
    theme: str = "",
    template_id: str = "",
    template_path: str = "",
) -> TemplateSpec:
    """Resolve the active TemplateSpec (explicit template_path > template_id > theme > auto-pick)."""
    if template_path and Path(template_path).is_file():
        return _detect_custom_template_spec(Path(template_path), fallback_theme=theme)
    reg = load_template_registry()
    for cand in (template_id, theme):
        k = (cand or "").strip().lower()
        if k in reg:
            return reg[k]
    auto_id = pick_theme(title, subtitle, "")
    return reg.get(auto_id) or reg["cobalt"]


def _inspect_master_image_stats(path: Path, master_idx: int) -> tuple[float | None, float | None, float, float]:
    """Read background image(s) linked to a slideMaster via PIL.

    Returns (top_lum, body_lum, corner_std, hdr_std). None when no image is found.
    """
    try:
        from lxml import etree
        import numpy as np

        with zipfile.ZipFile(path) as zf:
            rels_name = f"ppt/slideMasters/_rels/slideMaster{master_idx + 1}.xml.rels"
            media_targets: list[str] = []
            if rels_name in zf.namelist():
                root = etree.fromstring(zf.read(rels_name))
                for rel in root:
                    t = rel.get("Target", "")
                    if "media/" in t:
                        norm = "ppt/" + t.lstrip("./").replace("../", "")
                        if norm in zf.namelist():
                            media_targets.append(norm)
            if not media_targets:
                # Fallback: check largest raster image in ppt/media/
                imgs = [n for n in zf.namelist() if n.startswith("ppt/media/") and n.lower().endswith((".png", ".jpg", ".jpeg"))]
                if imgs:
                    imgs.sort(key=lambda n: zf.getinfo(n).file_size, reverse=True)
                    media_targets.append(imgs[0])
            for target in media_targets:
                try:
                    im = Image.open(io.BytesIO(zf.read(target))).convert("RGB")
                except Exception:
                    continue
                arr = np.array(im)
                h, w, _ = arr.shape
                if h < 20 or w < 20:
                    continue
                top_strip = arr[0 : max(1, int(h * 0.18)), :]
                body_area = arr[int(h * 0.22) : int(h * 0.84), int(w * 0.08) : int(w * 0.92)]
                corner = arr[0 : max(1, int(h * 0.20)), 0 : max(1, int(w * 0.18))]
                top_med = np.median(top_strip.reshape(-1, 3), axis=0)
                body_med = np.median(body_area.reshape(-1, 3), axis=0)
                top_lum = float(0.2126 * top_med[0] + 0.7152 * top_med[1] + 0.0722 * top_med[2])
                body_lum = float(0.2126 * body_med[0] + 0.7152 * body_med[1] + 0.0722 * body_med[2])
                return top_lum, body_lum, float(np.std(corner)), float(np.std(top_strip))
    except Exception:
        pass
    return None, None, 0.0, 0.0


def _detect_custom_template_spec(path: Path, fallback_theme: str = "") -> TemplateSpec:
    """Inspect a user-supplied .pptx master to auto-detect dark/light background, corner graphics & safe box."""
    is_dark_body = False
    is_dark_header = False
    is_dark_cover = False
    has_corner_art = False
    has_busy_header = False
    cover_m_idx = 0
    content_m_idx = 0

    try:
        prs = Presentation(str(path))
        n_m = len(prs.slide_masters)
        if n_m >= 2:
            content_m_idx = 1
        if n_m >= 1:
            m_cov = prs.slide_masters[cover_m_idx]
            if m_cov.background.fill.type == 1:
                is_dark_cover = _is_dark(str(m_cov.background.fill.fore_color.rgb))
            m_cnt = prs.slide_masters[content_m_idx]
            if m_cnt.background.fill.type == 1:
                c_hex = str(m_cnt.background.fill.fore_color.rgb)
                is_dark_body = _is_dark(c_hex)
                is_dark_header = is_dark_body
    except Exception:
        pass

    cov_top, cov_body, _, _ = _inspect_master_image_stats(path, cover_m_idx)
    if cov_body is not None and cov_body < 145.0:
        is_dark_cover = True
    cnt_top, cnt_body, corner_std, hdr_std = _inspect_master_image_stats(path, content_m_idx)
    if cnt_body is not None:
        is_dark_body = cnt_body < 140.0
    if cnt_top is not None:
        is_dark_header = cnt_top < 145.0
    if corner_std > 32.0:
        has_corner_art = True
    if hdr_std > 45.0:
        has_busy_header = True

    reg = load_template_registry()
    if fallback_theme and fallback_theme.strip().lower() in reg:
        base_pal = reg[fallback_theme.strip().lower()].palette
    else:
        base_pal = reg["obsidian"].palette if is_dark_body else reg["cobalt"].palette

    from dataclasses import replace as _dc_replace

    eff_header_text = "FFFFFF" if is_dark_header else base_pal.title
    eff_cover_title = "FFFFFF" if is_dark_cover else base_pal.title
    eff_cover_sub = "E2E8F0" if is_dark_cover else base_pal.body
    eff_pal = _dc_replace(
        base_pal,
        header_text=eff_header_text,
        cover_title=eff_cover_title,
        cover_sub=eff_cover_sub,
    )
    eff_header_box = (2.05, 0.34, 10.65, 0.84) if has_corner_art else (0.62, 0.34, 12.09, 0.84)
    eff_header_bg = (eff_pal.cover_bg if is_dark_header else eff_pal.card) if has_busy_header else None

    return TemplateSpec(
        id=f"custom:{path.stem}",
        name=f"自定义母版 ({path.name})",
        category="custom",
        source=str(path),
        license="User-Provided",
        pptx_file=str(path.resolve()),
        cover_style="template_master",
        cover_master_idx=cover_m_idx,
        content_master_idx=content_m_idx,
        safe_content_box=(0.62, 1.50, 12.09, 5.05),
        palette=eff_pal,
        header_box=eff_header_box,
        header_bg=eff_header_bg,
    )


def pick_icon(text: str, fallback_idx: int = 0, default: str = "") -> str:
    t = text or ""
    rules = (
        ("trend", ("增长", "同比", "环比", "营收", "收入", "销售", "业绩", "提升", "冲刺")),
        ("shield", ("风险", "安全", "合规", "审计", "法务", "隐患", "监管", "保障", "防控")),
        ("target", ("目标", "聚焦", "精准", "重点", "核心", "战略", "定位", "突破")),
        ("users", ("客户", "团队", "人员", "跨部门", "协作", "代表", "人才", "用户")),
        ("clock", ("时间", "周期", "季度", "节点", "按期", "效率", "响应", "提速", "计划", "里程碑")),
        ("chart", ("数据", "指标", "占比", "统计", "分析", "转化率", "预算", "份额")),
        ("check", ("完成", "达成", "验收", "通过", "落地", "执行", "成果", "成效")),
        ("layers", ("结构", "体系", "架构", "模块", "分层", "渠道", "机制", "制度")),
        ("briefcase", ("项目", "合同", "商务", "运营", "管理", "采购", "交付", "业务")),
    )
    for icon, kws in rules:
        if any(k in t for k in kws):
            return icon
    return default if default in ICON_KEYS else ICON_KEYS[fallback_idx % len(ICON_KEYS)]


# ---------------------------------------------------------------------------
# Coordinate Scaler & 12-Column Grid
# ---------------------------------------------------------------------------


class _Scaler:
    """Scales canonical 13.333×7.5 in coordinates to the loaded Presentation's dimensions."""

    def __init__(self, slide_w_in: float, slide_h_in: float) -> None:
        self.w = slide_w_in
        self.h = slide_h_in
        self.sx = slide_w_in / SLIDE_WIDTH_IN
        self.sy = slide_h_in / SLIDE_HEIGHT_IN
        self.sf = min(self.sx, self.sy)

    def box(self, b: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
        l, t, w, h = b
        return (l * self.sx, t * self.sy, w * self.sx, h * self.sy)

    def pt(self, size_pt: float) -> float:
        return max(9.5, round(size_pt * self.sf * 2.0) / 2.0)


class _Grid12:
    """12-column responsive grid inside a safe content box (canonical inches)."""

    def __init__(self, safe_box: tuple[float, float, float, float], gutter: float = 0.22) -> None:
        self.left, self.top, self.width, self.height = safe_box
        self.gutter = gutter
        self.col_w = (self.width - gutter * 11) / 12.0

    def cols(self, start: int, span: int, top: float | None = None, height: float | None = None
             ) -> tuple[float, float, float, float]:
        """0-indexed `start` (0..11), `span` (1..12) columns."""
        x = self.left + start * (self.col_w + self.gutter)
        w = span * self.col_w + max(span - 1, 0) * self.gutter
        y = self.top if top is None else top
        h = self.height if height is None else height
        return (x, y, w, h)


# ---------------------------------------------------------------------------
# Crisp Supersampled PNG Vector Assets (Badges, Step Numbers, Cover Art)
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=128)
def _icon_badge_bytes(icon: str, accent_hex: str, soft_hex: str) -> bytes:
    """4x supersampled crisp minimalist geometric icon badge PNG."""
    s = 256
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    bg = _rgba(soft_hex, 255)
    fg = _rgba(accent_hex, 255)
    d.rounded_rectangle((8, 8, s - 9, s - 9), radius=52, fill=bg)
    w = 16
    if icon == "trend":
        d.line([(56, 174), (104, 130), (138, 152), (196, 84)], fill=fg, width=w, joint="curve")
        d.line([(156, 84), (196, 84), (196, 124)], fill=fg, width=w, joint="curve")
    elif icon == "target":
        d.ellipse((54, 54, 202, 202), outline=fg, width=w)
        d.ellipse((94, 94, 162, 162), outline=fg, width=13)
        d.ellipse((118, 118, 138, 138), fill=fg)
    elif icon == "shield":
        d.polygon([(128, 48), (194, 74), (186, 146), (128, 204), (70, 146), (62, 74)], outline=fg, width=w)
        d.line([(98, 128), (120, 150), (160, 102)], fill=fg, width=14, joint="curve")
    elif icon == "users":
        d.ellipse((96, 60, 160, 124), outline=fg, width=14)
        d.arc((60, 136, 196, 224), start=180, end=360, fill=fg, width=15)
    elif icon == "clock":
        d.ellipse((54, 54, 202, 202), outline=fg, width=w)
        d.line([(128, 84), (128, 130), (164, 150)], fill=fg, width=14, joint="curve")
    elif icon == "chart":
        d.rounded_rectangle((62, 132, 92, 192), radius=8, fill=fg)
        d.rounded_rectangle((113, 94, 143, 192), radius=8, fill=fg)
        d.rounded_rectangle((164, 62, 194, 192), radius=8, fill=fg)
    elif icon == "check":
        d.ellipse((54, 54, 202, 202), outline=fg, width=w)
        d.line([(90, 128), (118, 158), (170, 98)], fill=fg, width=16, joint="curve")
    elif icon == "layers":
        d.polygon([(128, 56), (198, 92), (128, 128), (58, 92)], outline=fg, width=13)
        d.line([(58, 132), (128, 168), (198, 132)], fill=fg, width=13, joint="curve")
        d.line([(58, 166), (128, 202), (198, 166)], fill=fg, width=13, joint="curve")
    elif icon == "briefcase":
        d.rounded_rectangle((54, 88, 202, 190), radius=18, outline=fg, width=14)
        d.rounded_rectangle((98, 60, 158, 90), radius=10, outline=fg, width=12)
        d.line([(54, 132), (202, 132)], fill=fg, width=12)
    else:
        d.line([(128, 50), (128, 206)], fill=fg, width=14)
        d.line([(50, 128), (206, 128)], fill=fg, width=14)
        d.line([(76, 76), (180, 180)], fill=fg, width=11)
        d.line([(180, 76), (76, 180)], fill=fg, width=11)
    out = img.resize((96, 96), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, format="PNG")
    return buf.getvalue()


def _load_pil_font(size: int) -> Any:
    for p in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    ):
        if Path(p).is_file():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


@functools.lru_cache(maxsize=128)
def _number_badge_bytes(label: str, bg_hex: str, fg_hex: str, shape: str = "circle") -> bytes:
    """Render decorative step/milestone/quadrant badge as PNG (zero provenance interference)."""
    s = 220
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    bg = _rgba(bg_hex, 255)
    fg = _rgba(fg_hex, 255)
    if shape == "circle":
        d.ellipse((10, 10, s - 11, s - 11), fill=bg)
    elif shape == "pill":
        d.rounded_rectangle((8, 36, s - 9, s - 37), radius=48, fill=bg)
    else:
        d.rounded_rectangle((10, 10, s - 11, s - 11), radius=36, fill=bg)
    font = _load_pil_font(92 if len(label) <= 2 else 68)
    bbox = d.textbbox((0, 0), label, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    d.text(((s - tw) / 2 - bbox[0], (s - th) / 2 - bbox[1]), label, fill=fg, font=font)
    out = img.resize((88, 88), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, format="PNG")
    return buf.getvalue()


@functools.lru_cache(maxsize=32)
def _arrow_chevron_bytes(color_hex: str) -> bytes:
    """Minimal right-pointing chevron connector PNG for process_steps."""
    s = 128
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    fg = _rgba(color_hex, 210)
    d.line([(36, 26), (86, 64), (36, 102)], fill=fg, width=14, joint="curve")
    out = img.resize((48, 48), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, format="PNG")
    return buf.getvalue()


@functools.lru_cache(maxsize=32)
def _quote_mark_bytes(color_hex: str) -> bytes:
    """Oversized decorative quotation mark PNG for hero_quote."""
    s = 192
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    fg = _rgba(color_hex, 190)
    font = _load_pil_font(168)
    d.text((16, -12), "“", fill=fg, font=font)
    out = img.resize((72, 72), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, format="PNG")
    return buf.getvalue()


@functools.lru_cache(maxsize=64)
def _bar_png_bytes(hex_color: str, alpha: int = 255) -> bytes:
    img = Image.new("RGBA", (32, 32), _rgba(hex_color, alpha))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@functools.lru_cache(maxsize=32)
def _cover_art_dark_grid(accent: str, accent_alt: str, sub: str) -> bytes:
    """Coordinate dot grid & luminous orbital rings for dark_grid cover."""
    w, h = 460, 750
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for gx in range(40, w, 44):
        for gy in range(60, h - 40, 44):
            d.ellipse((gx - 2, gy - 2, gx + 2, gy + 2), fill=_rgba(sub, 45))
    d.ellipse((70, 125, 400, 455), outline=_rgba(accent, 75), width=4)
    d.ellipse((140, 195, 330, 385), outline=_rgba(accent_alt, 100), width=5)
    d.arc((30, 85, 440, 495), start=205, end=335, fill=_rgba(accent, 190), width=7)
    d.line([(235, 65), (235, 575)], fill=_rgba(sub, 50), width=3)
    d.line([(40, 290), (410, 290)], fill=_rgba(sub, 50), width=3)
    d.ellipse((223, 278, 247, 302), fill=_rgba(accent, 210))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@functools.lru_cache(maxsize=32)
def _cover_art_geometric_slash(accent: str, accent_alt: str, border: str) -> bytes:
    """Bold modernist diagonal block composition for geometric_slash cover."""
    w, h = 560, 750
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.polygon([(140, 0), (w, 0), (w, h), (30, h)], fill=_rgba(accent, 235))
    d.polygon([(260, 0), (w, 0), (w, 420), (150, 420)], fill=_rgba(accent_alt, 165))
    d.polygon([(80, 520), (390, 520), (330, 660), (20, 660)], fill=_rgba(border, 190))
    d.line([(105, 0), (0, 750)], fill=_rgba(accent_alt, 130), width=8)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@functools.lru_cache(maxsize=32)
def _cover_art_split_left_accent(accent: str, accent_alt: str, cover_sub: str) -> bytes:
    """Subtle vertical architectural bands on the dark left panel of split_left cover."""
    w, h = 420, 750
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, 26, h), fill=_rgba(accent, 235))
    d.rectangle((48, 95, 170, 107), fill=_rgba(accent, 220))
    d.rectangle((48, 125, 118, 133), fill=_rgba(accent_alt, 175))
    for i in range(5):
        y = 540 + i * 28
        d.line([(48, y), (340 - i * 32, y)], fill=_rgba(cover_sub, 60), width=3)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# KPI Extraction & Semantic Layout Scheduler
# ---------------------------------------------------------------------------


_METRIC_RE = re.compile(
    r"([\u4e00-\u9fffA-Za-z]{2,14})?\s*"
    r"(?:达到|实现|完成|保持在|保持|提高至|提升至|增长|同比|环比|约|达|为|至|超过|低于)?\s*"
    r"(-?\d+(?:\.\d+)?\s*(?:万亿元|亿元|万元|%|个百分点|倍|天|个|家|人|项))"
)


def extract_kpi_cards(bullets: tuple[str, ...], limit: int = 3) -> list[tuple[str, str]]:
    """Extract verbatim (metric_value, short_label) pairs strictly from slide bullets."""
    cards: list[tuple[str, str]] = []
    seen_vals: set[str] = set()
    for b in bullets:
        for m in _METRIC_RE.finditer(b or ""):
            val = re.sub(r"\s+", "", m.group(2))
            if val in seen_vals or re.fullmatch(r"20\d{2}年?", val):
                continue
            lbl = (m.group(1) or "").strip()
            lbl = re.sub(r"^(?:.*?(?:季度|年度|全年|月|日))", "", lbl)
            lbl = re.sub(r"(?:达到|实现|完成|保持|同比|环比|增长|提升|为|达|约)+$", "", lbl).strip()
            if len(lbl) < 2:
                lbl = "同比增速" if "%" in val else "核心指标"
            seen_vals.add(val)
            cards.append((val, lbl[:10]))
            if len(cards) >= limit:
                return cards
    return cards


def choose_slide_layout(
    slide: SlideContent,
    idx: int,
    prev_layout: str,
    explicit: str = "",
    *,
    total_content: int = 0,
) -> str:
    """Semantically select a content layout while strictly preventing adjacent duplicates."""
    if slide.table is not None:
        return "table_focus"
    if slide.chart is not None:
        return "chart_focus"

    exp = (explicit or "").strip().lower()
    if exp in VISUAL_LAYOUTS and exp not in ("table_focus", "chart_focus"):
        if exp == "kpi_metrics" and len(extract_kpi_cards(slide.bullets)) < 2:
            exp = "card_grid"
        elif exp == "matrix_2x2" and len(slide.bullets) < 3:
            exp = "two_column"
        elif exp in ("timeline", "process_steps") and len(slide.bullets) < 3:
            exp = "split_feature"
        if exp != prev_layout:
            return exp

    joined = f"{slide.title} {' '.join(slide.bullets)}"
    n_b = len(slide.bullets) + (1 if slide.paragraph.strip() else 0)
    is_last = total_content > 1 and idx == total_content - 1

    # Ranked semantic candidates
    candidates: list[str] = []
    if is_last or any(w in slide.title for w in ("总结", "结论", "行动", "下一步", "展望", "汇总", "收官")):
        candidates.append("closing_summary")
    if len(extract_kpi_cards(slide.bullets)) >= 2:
        candidates.append("kpi_metrics")
    if n_b >= 3 and any(w in joined for w in ("Q1", "Q2", "Q3", "Q4", "阶段", "里程碑", "路线图", "历程", "时间表", "演进")):
        candidates.append("timeline")
    if n_b >= 3 and any(w in joined for w in ("步骤", "流程", "路径", "方法", "治理", "闭环", "机制", "推进", "举措")):
        candidates.append("process_steps")
    if n_b == 4 and any(w in joined for w in ("矩阵", "象限", "SWOT", "风险", "机会", "挑战", "维度", "竞争")):
        candidates.append("matrix_2x2")
    if n_b >= 3 and any(w in slide.title for w in ("观点", "原则", "定位", "理念", "核心洞察", "愿景")):
        candidates.append("hero_quote")
    if n_b >= 2 and any(w in joined for w in ("对比", "差异", "协同", "双轮", "两方面", "优劣")):
        candidates.append("two_column")

    # Diverse fallback rotation shifted by slide index to maximize visual variety
    base_rot = ("split_feature", "card_grid", "process_steps", "two_column", "hero_quote", "matrix_2x2")
    shift = idx % len(base_rot)
    rotation = [
        r for r in (base_rot[shift:] + base_rot[:shift])
        if not (r == "matrix_2x2" and n_b < 4)
        and not (r in ("process_steps", "hero_quote", "split_feature", "card_grid") and n_b < 3)
    ]
    # Deduplicate while preserving semantic priority; on later slides (idx >= 2) interleave rotation
    # so decks whose slides share common keywords don't ping-pong between just 2 layouts.
    dedup_sem = list(dict.fromkeys(candidates))
    if not is_last and idx >= 2 and dedup_sem and rotation:
        ordered = list(dict.fromkeys([rotation[0]] + dedup_sem + rotation[1:] + ["title_body"]))
    else:
        ordered = list(dict.fromkeys(dedup_sem + rotation + ["title_body"]))
    candidates = ordered

    for cand in candidates:
        if cand != prev_layout:
            return cand
    return "card_grid" if prev_layout != "card_grid" else "split_feature"


# ---------------------------------------------------------------------------
# Natural Wrapping & Conservative CJK-Aware Font Sizing (Zero Hard-Wrap Bug)
# ---------------------------------------------------------------------------


def _estimate_paragraph_lines(text: str, font_pt: float, box_w_in: float, *, bullet_indent_in: float = 0.0) -> int:
    """Conservatively estimate how many visual lines LibreOffice/PowerPoint will wrap `text` into."""
    eff_w_pt = max((box_w_in - bullet_indent_in) * 72.0 * 0.88, font_pt * 2.0)
    total_em = 0.0
    prev = ""
    for ch in (text or "").strip():
        w = _char_width_em(ch)
        # Slightly wider CJK factor (1.08) + Latin (0.58) absorbs YaHei vs Liberation metric variance
        total_em += (1.08 if w >= 0.9 else 0.58) + _boundary_gap_em(prev, ch)
        prev = ch
    total_pt = total_em * font_pt
    return max(1, math.ceil(total_pt / eff_w_pt))


def _fit_natural_pt(
    items: list[str],
    box_w_in: float,
    box_h_in: float,
    *,
    base_pt: float = 15.0,
    min_pt: float = 10.0,
    line_spacing: float = 1.24,
    space_after_pt: float = 4.0,
    bullet_indent_in: float = 0.0,
) -> float:
    """Select the largest font size in [min_pt, base_pt] that fits naturally wrapped paragraphs."""
    clean_items = [s.strip() for s in items if s and s.strip()]
    if not clean_items:
        return base_pt
    sz = float(base_pt)
    while sz >= min_pt:
        total_in = 0.0
        for s in clean_items:
            n_lines = _estimate_paragraph_lines(s, sz, box_w_in, bullet_indent_in=bullet_indent_in)
            total_in += (n_lines * sz * line_spacing + space_after_pt) / 72.0
        if total_in <= box_h_in * 0.86:
            return sz
        sz -= 0.5
    return float(min_pt)


def _write_natural_paragraphs(
    frame: Any,
    items: list[str],
    size_pt: float,
    pal: ThemePalette,
    *,
    align: str = "left",
    bold_prefix: bool = True,
    bold_all: bool = False,
    bullet: bool = False,
    text_color: str | None = None,
    bold_color: str | None = None,
    line_spacing: float = 1.20,
    space_after_pt: float = 4.0,
    latin_font: str = LATIN_FONT,
    ea_font: str = EA_FONT,
) -> None:
    """Write each item as ONE PowerPoint paragraph with native word_wrap=True (never hard-splits words)."""
    alignment = {"left": PP_ALIGN.LEFT, "center": PP_ALIGN.CENTER, "right": PP_ALIGN.RIGHT}[align]
    body_rgb = _rgb(text_color or pal.body)
    head_rgb = _rgb(bold_color or pal.title)

    frame.clear()
    frame.word_wrap = True
    frame.auto_size = MSO_AUTO_SIZE.NONE

    clean_items = [s.strip() for s in items if s and s.strip()] or [""]
    for idx, raw in enumerate(clean_items):
        para = frame.paragraphs[0] if idx == 0 else frame.add_paragraph()
        para.alignment = alignment
        para.line_spacing = line_spacing
        para.space_after = Pt(space_after_pt)
        _set_paragraph_bullet(para, "•" if (bullet and align != "center") else None)

        # Strip leading markdown bullet marker if present
        s = re.sub(r"^\s*[-*•]\s+", "", raw)
        inline_runs = _parse_inline(s)

        # If single plain run and bold_prefix requested, bold short clause before '：'
        if bold_prefix and not bold_all and len(inline_runs) == 1 and not inline_runs[0].bold:
            split_pos = inline_runs[0].text.find("：")
            if 2 <= split_pos <= 16:
                txt = inline_runs[0].text
                r1 = para.add_run()
                r1.text = txt[: split_pos + 1]
                _set_font(r1.font, size_pt, bold=True, color=head_rgb, name_latin=latin_font, name_ea=ea_font)
                r2 = para.add_run()
                r2.text = txt[split_pos + 1 :]
                _set_font(r2.font, size_pt, bold=False, color=body_rgb, name_latin=latin_font, name_ea=ea_font)
                continue

        for ir in inline_runs:
            r = para.add_run()
            r.text = ir.text
            is_b = bold_all or ir.bold
            _set_font(
                r.font,
                size_pt,
                bold=is_b,
                italic=ir.italic,
                color=head_rgb if is_b else body_rgb,
                name_latin="Consolas" if ir.code else latin_font,
                name_ea=ea_font,
            )


# ---------------------------------------------------------------------------
# Shape Helpers
# ---------------------------------------------------------------------------


def _set_bg(slide: Any, hex_color: str) -> None:
    fill = slide.background.fill
    fill.solid()
    fill.fore_color.rgb = _rgb(hex_color)


def _strip_slide_placeholders(page: Any) -> None:
    """Remove empty inherited layout placeholders so master graphics shine with zero text collision."""
    for ph in list(page.placeholders):
        sp = ph._element
        parent = sp.getparent()
        if parent is not None:
            parent.remove(sp)


def _add_clean_slide(prs: Presentation, spec: TemplateSpec, *, is_cover: bool = False) -> Any:
    if spec.is_master_template and prs.slide_masters:
        m_idx = spec.cover_master_idx if is_cover else spec.content_master_idx
        m_idx = max(0, min(m_idx, len(prs.slide_masters) - 1))
        master = prs.slide_masters[m_idx]
        layout = master.slide_layouts[0]
        page = prs.slides.add_slide(layout)
        _strip_slide_placeholders(page)
        return page
    # Standard blank layout
    blank_idx = 6 if len(prs.slide_layouts) > 6 else 0
    page = prs.slides.add_slide(prs.slide_layouts[blank_idx])
    _strip_slide_placeholders(page)
    return page


def _new_box(page: Any, box: tuple[float, float, float, float], sc: _Scaler, name: str | None = None) -> Any:
    l, t, w, h = sc.box(box)
    shape = page.shapes.add_textbox(Inches(l), Inches(t), Inches(w), Inches(h))
    if name is not None:
        shape.name = name
    tf = shape.text_frame
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.vertical_anchor = MSO_ANCHOR.TOP
    tf.margin_left = Inches(0.04 * sc.sx)
    tf.margin_right = Inches(0.04 * sc.sx)
    tf.margin_top = Inches(0.02 * sc.sy)
    tf.margin_bottom = Inches(0.02 * sc.sy)
    return shape


def _add_pic(page: Any, data: bytes, box: tuple[float, float, float, float], sc: _Scaler) -> Any:
    l, t, w, h = sc.box(box)
    return page.shapes.add_picture(io.BytesIO(data), Inches(l), Inches(t), Inches(w), Inches(h))


def _make_card(
    page: Any,
    box: tuple[float, float, float, float],
    pal: ThemePalette,
    sc: _Scaler,
    *,
    fill_hex: str | None = None,
    border_hex: str | None = None,
    rounded: bool = True,
    margins: tuple[float, float, float, float] = (0.20, 0.16, 0.20, 0.14),
) -> tuple[Any, float, float]:
    l, t, w, h = sc.box(box)
    shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
    shape = page.shapes.add_shape(shape_type, Inches(l), Inches(t), Inches(w), Inches(h))
    if rounded:
        with contextlib.suppress(Exception):
            shape.adjustments[0] = 0.04
    shape.fill.solid()
    shape.fill.fore_color.rgb = _rgb(fill_hex or pal.card)
    if border_hex == "none":
        shape.line.fill.background()
    else:
        shape.line.color.rgb = _rgb(border_hex or pal.border)
        shape.line.width = Pt(1.0)
    tf = shape.text_frame
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.vertical_anchor = MSO_ANCHOR.TOP
    ml, mt, mr, mb = margins
    tf.margin_left = Inches(ml * sc.sx)
    tf.margin_top = Inches(mt * sc.sy)
    tf.margin_right = Inches(mr * sc.sx)
    tf.margin_bottom = Inches(mb * sc.sy)
    # Return canonical inner width & height
    return shape, max(box[2] - ml - mr, 0.5), max(box[3] - mt - mb, 0.4)


def _add_rect(page: Any, box: tuple[float, float, float, float], fill_hex: str, sc: _Scaler) -> Any:
    l, t, w, h = sc.box(box)
    sh = page.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(l), Inches(t), Inches(w), Inches(h))
    sh.fill.solid()
    sh.fill.fore_color.rgb = _rgb(fill_hex)
    sh.line.fill.background()
    return sh


# ---------------------------------------------------------------------------
# 7 Distinct Cover Skeletons
# ---------------------------------------------------------------------------


def _cover_body_lines(slide: SlideContent) -> list[str]:
    out: list[str] = []
    if slide.paragraph.strip():
        out.extend(ln.strip() for ln in slide.paragraph.splitlines() if ln.strip())
    out.extend(b.strip() for b in slide.bullets if b.strip())
    return out


def _render_cover(slide: SlideContent, prs: Presentation, spec: TemplateSpec, sc: _Scaler) -> None:
    page = _add_clean_slide(prs, spec, is_cover=True)
    page._element.cSld.set("name", f"{slide.slide_kind}{CSLD_NAME_SEP}cover")
    pal = spec.palette
    style = spec.cover_style if spec.cover_style in COVER_STYLES else "split_left"
    body_lines = _cover_body_lines(slide)

    if style == "template_master" and spec.is_master_template:
        # Preserve master background & vector graphics; add clean high-contrast backing card on vivid/busy covers
        needs_cover_panel = spec.id in ("lo_midnightblue", "lo_focus", "lo_blueprint_plans", "lo_growing_liberty") or spec.id.startswith("custom:")
        if needs_cover_panel and _is_dark(pal.cover_bg):
            panel_box = (0.85, 1.85, 11.60, 4.35)
            _make_card(page, panel_box, pal, sc, fill_hex=pal.cover_bg, border_hex="none", rounded=True, margins=(0.30, 0.25, 0.30, 0.25))
            _add_pic(page, _bar_png_bytes(pal.accent_alt), (0.85, 1.85, 0.12, 4.35), sc)
            title_box = (1.25, 2.15, 10.90, 1.95)
            bar_y, sub_y = 4.22, 4.46
        else:
            title_box = (0.95, 2.05, 11.40, 2.05)
            bar_y, sub_y = 4.22, 4.48

        t_pt = _fit_natural_pt([slide.title], title_box[2], title_box[3], base_pt=38.0, min_pt=22.0)
        _write_natural_paragraphs(
            _new_box(page, title_box, sc, TITLE_SHAPE_NAME).text_frame,
            [slide.title], sc.pt(t_pt), pal,
            align="left", bold_all=True, text_color=pal.cover_title, bold_color=pal.cover_title,
            latin_font=spec.latin_font, ea_font=spec.ea_font,
        )
        _add_pic(page, _bar_png_bytes(pal.accent), (title_box[0], bar_y, 1.80, 0.06), sc)
        if body_lines:
            sub_box = (title_box[0], sub_y, title_box[2], 1.55)
            s_pt = _fit_natural_pt(body_lines, sub_box[2], sub_box[3], base_pt=18.0, min_pt=12.0)
            _write_natural_paragraphs(
                _new_box(page, sub_box, sc).text_frame,
                body_lines, sc.pt(s_pt), pal,
                align="left", bold_prefix=False, text_color=pal.cover_sub, bold_color=pal.cover_sub,
                latin_font=spec.latin_font, ea_font=spec.ea_font,
            )
        return

    if style == "split_left":
        _set_bg(page, pal.canvas)
        _add_rect(page, (0.0, 0.0, 4.65, 7.50), pal.cover_bg, sc)
        _add_pic(page, _cover_art_split_left_accent(pal.accent, pal.accent_alt, pal.cover_sub), (0.0, 0.0, 4.20, 7.50), sc)
        _add_pic(page, _icon_badge_bytes("layers", pal.cover_title, pal.accent), (0.56, 2.15, 0.72, 0.72), sc)
        title_box = (5.20, 1.95, 7.40, 2.25)
        t_pt = _fit_natural_pt([slide.title], title_box[2], title_box[3], base_pt=36.0, min_pt=22.0)
        _write_natural_paragraphs(
            _new_box(page, title_box, sc, TITLE_SHAPE_NAME).text_frame,
            [slide.title], sc.pt(t_pt), pal,
            align="left", bold_all=True, text_color=pal.title, bold_color=pal.title,
            latin_font=spec.latin_font, ea_font=spec.ea_font,
        )
        _add_pic(page, _bar_png_bytes(pal.accent), (5.20, 4.34, 1.65, 0.06), sc)
        if body_lines:
            sub_box = (5.20, 4.60, 7.40, 1.85)
            s_pt = _fit_natural_pt(body_lines, sub_box[2], sub_box[3], base_pt=17.5, min_pt=12.0)
            _write_natural_paragraphs(
                _new_box(page, sub_box, sc).text_frame,
                body_lines, sc.pt(s_pt), pal,
                align="left", bold_prefix=False, text_color=pal.body, bold_color=pal.title,
                latin_font=spec.latin_font, ea_font=spec.ea_font,
            )
        return

    if style == "top_band":
        _set_bg(page, pal.canvas)
        band, tw, th = _make_card(
            page, (0.0, 0.0, 13.333, 3.25), pal, sc,
            fill_hex=pal.cover_bg, border_hex="none", rounded=False,
            margins=(0.85, 0.85, 0.85, 0.30),
        )
        band.name = TITLE_SHAPE_NAME
        _add_pic(page, _bar_png_bytes(pal.accent_alt), (0.0, 3.25, 13.333, 0.09), sc)
        _add_rect(page, (0.0, 6.85, 13.333, 0.65), pal.accent_soft, sc)
        t_pt = _fit_natural_pt([slide.title], tw, th, base_pt=38.0, min_pt=23.0)
        _write_natural_paragraphs(
            band.text_frame,
            [slide.title], sc.pt(t_pt), pal,
            align="left", bold_all=True, text_color=pal.cover_title, bold_color=pal.cover_title,
            latin_font=spec.latin_font, ea_font=spec.ea_font,
        )
        if body_lines:
            sub_box = (0.85, 3.85, 11.20, 2.25)
            s_pt = _fit_natural_pt(body_lines, sub_box[2], sub_box[3], base_pt=19.0, min_pt=12.0)
            _write_natural_paragraphs(
                _new_box(page, sub_box, sc).text_frame,
                body_lines, sc.pt(s_pt), pal,
                align="left", bold_prefix=False, text_color=pal.body, bold_color=pal.title,
                latin_font=spec.latin_font, ea_font=spec.ea_font,
            )
        return

    if style == "minimal_type":
        _set_bg(page, pal.canvas)
        _add_pic(page, _bar_png_bytes(pal.accent), (0.85, 0.72, 11.63, 0.05), sc)
        _add_pic(page, _bar_png_bytes(pal.border), (0.85, 6.72, 11.63, 0.03), sc)
        title_box = (0.85, 1.75, 11.40, 2.55)
        t_pt = _fit_natural_pt([slide.title], title_box[2], title_box[3], base_pt=42.0, min_pt=24.0)
        _write_natural_paragraphs(
            _new_box(page, title_box, sc, TITLE_SHAPE_NAME).text_frame,
            [slide.title], sc.pt(t_pt), pal,
            align="left", bold_all=True, text_color=pal.title, bold_color=pal.title,
            latin_font=spec.latin_font, ea_font=spec.ea_font,
        )
        _add_pic(page, _bar_png_bytes(pal.accent), (0.85, 4.52, 2.20, 0.07), sc)
        if body_lines:
            sub_box = (0.85, 4.82, 10.60, 1.65)
            s_pt = _fit_natural_pt(body_lines, sub_box[2], sub_box[3], base_pt=18.0, min_pt=12.0)
            _write_natural_paragraphs(
                _new_box(page, sub_box, sc).text_frame,
                body_lines, sc.pt(s_pt), pal,
                align="left", bold_prefix=False, text_color=pal.muted, bold_color=pal.title,
                latin_font=spec.latin_font, ea_font=spec.ea_font,
            )
        return

    if style == "geometric_slash":
        _set_bg(page, pal.canvas)
        _add_pic(page, _cover_art_geometric_slash(pal.accent, pal.accent_alt, pal.border), (7.73, 0.0, 5.60, 7.50), sc)
        _add_pic(page, _bar_png_bytes(pal.accent), (0.82, 1.50, 0.90, 0.10), sc)
        title_box = (0.82, 1.85, 6.75, 2.50)
        t_pt = _fit_natural_pt([slide.title], title_box[2], title_box[3], base_pt=36.0, min_pt=22.0)
        _write_natural_paragraphs(
            _new_box(page, title_box, sc, TITLE_SHAPE_NAME).text_frame,
            [slide.title], sc.pt(t_pt), pal,
            align="left", bold_all=True, text_color=pal.title, bold_color=pal.title,
            latin_font=spec.latin_font, ea_font=spec.ea_font,
        )
        if body_lines:
            sub_box = (0.82, 4.60, 6.75, 1.90)
            s_pt = _fit_natural_pt(body_lines, sub_box[2], sub_box[3], base_pt=17.5, min_pt=12.0)
            _write_natural_paragraphs(
                _new_box(page, sub_box, sc).text_frame,
                body_lines, sc.pt(s_pt), pal,
                align="left", bold_prefix=False, text_color=pal.body, bold_color=pal.title,
                latin_font=spec.latin_font, ea_font=spec.ea_font,
            )
        return

    if style == "editorial_magazine":
        _set_bg(page, pal.canvas)
        # Magazine framing rules + issue badge PNG
        _add_pic(page, _bar_png_bytes(pal.accent), (0.65, 0.55, 12.03, 0.05), sc)
        _add_pic(page, _bar_png_bytes(pal.border), (0.65, 6.90, 12.03, 0.03), sc)
        _add_pic(page, _number_badge_bytes("01", pal.accent, pal.cover_title, "square"), (0.65, 0.92, 0.72, 0.72), sc)
        title_box = (0.65, 2.00, 11.80, 2.30)
        t_pt = _fit_natural_pt([slide.title], title_box[2], title_box[3], base_pt=40.0, min_pt=24.0)
        _write_natural_paragraphs(
            _new_box(page, title_box, sc, TITLE_SHAPE_NAME).text_frame,
            [slide.title], sc.pt(t_pt), pal,
            align="left", bold_all=True, text_color=pal.title, bold_color=pal.title,
            latin_font=spec.latin_font, ea_font=spec.ea_font,
        )
        _add_pic(page, _bar_png_bytes(pal.accent_alt), (0.65, 4.62, 0.08, 1.55), sc)
        if body_lines:
            sub_box = (0.95, 4.62, 10.80, 1.75)
            s_pt = _fit_natural_pt(body_lines, sub_box[2], sub_box[3], base_pt=18.0, min_pt=12.0)
            _write_natural_paragraphs(
                _new_box(page, sub_box, sc).text_frame,
                body_lines, sc.pt(s_pt), pal,
                align="left", bold_prefix=False, text_color=pal.body, bold_color=pal.title,
                latin_font=spec.latin_font, ea_font=spec.ea_font,
            )
        return

    # dark_grid (default dark tech cover)
    _set_bg(page, pal.cover_bg)
    _add_pic(page, _cover_art_dark_grid(pal.accent, pal.accent_alt, pal.cover_sub), (8.70, 0.0, 4.60, 7.50), sc)
    _add_pic(page, _bar_png_bytes(pal.accent), (0.85, 2.15, 0.09, 1.50), sc)
    title_box = (1.12, 2.05, 7.45, 2.15)
    t_pt = _fit_natural_pt([slide.title], title_box[2], title_box[3], base_pt=36.0, min_pt=22.0)
    _write_natural_paragraphs(
        _new_box(page, title_box, sc, TITLE_SHAPE_NAME).text_frame,
        [slide.title], sc.pt(t_pt), pal,
        align="left", bold_all=True, text_color=pal.cover_title, bold_color=pal.cover_title,
        latin_font=spec.latin_font, ea_font=spec.ea_font,
    )
    _add_pic(page, _bar_png_bytes(pal.accent), (1.12, 4.35, 1.45, 0.05), sc)
    if body_lines:
        sub_box = (1.12, 4.60, 7.45, 1.85)
        s_pt = _fit_natural_pt(body_lines, sub_box[2], sub_box[3], base_pt=18.0, min_pt=12.0)
        _write_natural_paragraphs(
            _new_box(page, sub_box, sc).text_frame,
            body_lines, sc.pt(s_pt), pal,
            align="left", bold_prefix=False, text_color=pal.cover_sub, bold_color=pal.cover_title,
            latin_font=spec.latin_font, ea_font=spec.ea_font,
        )


# ---------------------------------------------------------------------------
# Content Slide Header (Style-Aware)
# ---------------------------------------------------------------------------


def _render_content_header(
    page: Any,
    title: str,
    spec: TemplateSpec,
    sc: _Scaler,
    compat_layout: str,
    slide_kind: str,
) -> None:
    page._element.cSld.set("name", f"{slide_kind}{CSLD_NAME_SEP}{compat_layout}")
    pal = spec.palette
    sx_l, sx_t, sx_w, _ = spec.safe_content_box

    if not spec.is_master_template:
        _set_bg(page, pal.canvas)
        if spec.cover_style in ("editorial_magazine", "minimal_type"):
            _add_pic(page, _bar_png_bytes(pal.accent), (sx_l, 1.12, sx_w, 0.03), sc)
        else:
            _add_pic(page, _bar_png_bytes(pal.accent), (0.0, 0.0, SLIDE_WIDTH_IN, 0.06), sc)
            _add_pic(page, _bar_png_bytes(pal.accent), (sx_l, 0.36, 0.08, 0.48), sc)

    hdr_color = pal.header_text or pal.title
    if spec.header_box is not None:
        title_box = spec.header_box
    else:
        title_left = sx_l + (0.0 if (spec.is_master_template or spec.cover_style in ("editorial_magazine", "minimal_type")) else 0.20)
        title_top = 0.34 if not spec.is_master_template else 0.34
        title_h = max(sx_t - title_top - 0.18, 0.76)
        title_box = (title_left, title_top, sx_w - (title_left - sx_l), title_h)

    if spec.header_bg:
        hdr_card, hw, hh = _make_card(
            page, title_box, pal, sc,
            fill_hex=spec.header_bg, border_hex="none", rounded=True,
            margins=(0.24, 0.10, 0.24, 0.10),
        )
        hdr_card.name = TITLE_SHAPE_NAME
        hdr_card.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
        t_pt = _fit_natural_pt([title], hw, hh, base_pt=25.0, min_pt=17.0)
        _write_natural_paragraphs(
            hdr_card.text_frame,
            [title], sc.pt(t_pt), pal,
            align="left", bold_all=True, text_color=hdr_color, bold_color=hdr_color,
            latin_font=spec.latin_font, ea_font=spec.ea_font,
        )
    else:
        t_pt = _fit_natural_pt([title], title_box[2], title_box[3], base_pt=26.0, min_pt=18.0)
        tb = _new_box(page, title_box, sc, TITLE_SHAPE_NAME)
        tb.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
        _write_natural_paragraphs(
            tb.text_frame,
            [title], sc.pt(t_pt), pal,
            align="left", bold_all=True, text_color=hdr_color, bold_color=hdr_color,
            latin_font=spec.latin_font, ea_font=spec.ea_font,
        )


# ---------------------------------------------------------------------------
# 11+ Structured Content Layouts (12-Column Grid)
# ---------------------------------------------------------------------------


def _slide_items(slide: SlideContent) -> list[str]:
    items = [b.strip() for b in slide.bullets if b.strip()]
    if slide.paragraph.strip():
        items.insert(0, slide.paragraph.strip())
    return items


def _use_rounded_cards(spec: TemplateSpec) -> bool:
    return spec.cover_style not in ("editorial_magazine", "minimal_type", "geometric_slash")


def _render_kpi_metrics(slide: SlideContent, page: Any, spec: TemplateSpec, sc: _Scaler, grid: _Grid12, slide_icon: str) -> None:
    pal = spec.palette
    kpis = extract_kpi_cards(slide.bullets, limit=3)
    n = max(len(kpis), 1)
    span = 12 // n
    kpi_h = min(1.56, grid.height * 0.30)
    rnd = _use_rounded_cards(spec)

    for i, (val, lbl) in enumerate(kpis):
        box = grid.cols(i * span, span, top=grid.top, height=kpi_h)
        card, _, _ = _make_card(page, box, pal, sc, rounded=rnd, margins=(0.22, 0.18, 0.68, 0.14))
        icon = slide_icon or pick_icon(lbl, i)
        _add_pic(page, _icon_badge_bytes(icon, pal.accent, pal.accent_soft), (box[0] + box[2] - 0.54, box[1] + 0.18, 0.38, 0.38), sc)
        tf = card.text_frame
        tf.clear()
        p0 = tf.paragraphs[0]
        p0.alignment = PP_ALIGN.LEFT
        p0.space_after = Pt(4)
        _set_paragraph_bullet(p0, None)
        r0 = p0.add_run()
        r0.text = val
        v_pt = 25.0 if len(val) <= 7 else (21.0 if len(val) <= 10 else 17.5)
        _set_font(r0.font, sc.pt(v_pt), bold=True, color=_rgb(pal.accent), name_latin=spec.latin_font, name_ea=spec.ea_font)

        p1 = tf.add_paragraph()
        p1.alignment = PP_ALIGN.LEFT
        _set_paragraph_bullet(p1, None)
        r1 = p1.add_run()
        r1.text = lbl
        _set_font(r1.font, sc.pt(12.5), bold=False, color=_rgb(pal.muted), name_latin=spec.latin_font, name_ea=spec.ea_font)

    body_top = grid.top + kpi_h + 0.22
    body_h = max(grid.height - kpi_h - 0.22, 2.6)
    b_card, bw, bh = _make_card(page, grid.cols(0, 12, top=body_top, height=body_h), pal, sc, rounded=rnd, margins=(0.26, 0.22, 0.26, 0.18))
    items = _slide_items(slide)
    sz = _fit_natural_pt(items, bw, bh, base_pt=15.5, min_pt=10.5, bullet_indent_in=0.28)
    _write_natural_paragraphs(
        b_card.text_frame, items, sc.pt(sz), pal,
        bullet=True, bold_prefix=True, latin_font=spec.latin_font, ea_font=spec.ea_font,
    )


def _render_card_grid(slide: SlideContent, page: Any, spec: TemplateSpec, sc: _Scaler, grid: _Grid12, slide_icon: str) -> None:
    pal = spec.palette
    items = _slide_items(slide)
    n = len(items)
    if n <= 3:
        cols, rows = max(n, 1), 1
    elif n == 4:
        cols, rows = 2, 2
    else:
        cols, rows = 3, 2
    items = items[: cols * rows]
    span = 12 // cols
    gap_y = 0.22
    row_h = (grid.height - gap_y * (rows - 1)) / rows
    rnd = _use_rounded_cards(spec)

    for idx, text in enumerate(items):
        r, c = idx // cols, idx % cols
        box = grid.cols(c * span, span, top=grid.top + r * (row_h + gap_y), height=row_h)
        card, iw, ih = _make_card(page, box, pal, sc, rounded=rnd, margins=(0.20, 0.66, 0.20, 0.16))
        _add_pic(page, _bar_png_bytes(pal.accent if idx % 2 == 0 else pal.accent_alt), (box[0] + 0.16, box[1] + 0.04, box[2] - 0.32, 0.04), sc)
        icon = pick_icon(text, idx, default=slide_icon)
        _add_pic(page, _icon_badge_bytes(icon, pal.accent, pal.accent_soft), (box[0] + 0.18, box[1] + 0.16, 0.38, 0.38), sc)
        sz = _fit_natural_pt([text], iw, ih, base_pt=15.5 if rows == 1 else 14.5, min_pt=10.0)
        _write_natural_paragraphs(
            card.text_frame, [text], sc.pt(sz), pal,
            bold_prefix=True, latin_font=spec.latin_font, ea_font=spec.ea_font,
        )


def _render_two_column(slide: SlideContent, page: Any, spec: TemplateSpec, sc: _Scaler, grid: _Grid12, slide_icon: str) -> None:
    pal = spec.palette
    items = _slide_items(slide)
    mid = max(1, (len(items) + 1) // 2)
    groups = [items[:mid], items[mid:]] if len(items) > 1 else [items, []]
    rnd = _use_rounded_cards(spec)

    for col_i, grp in enumerate(groups):
        if not grp:
            continue
        box = grid.cols(col_i * 6, 6, top=grid.top, height=grid.height)
        card, iw, ih = _make_card(page, box, pal, sc, rounded=rnd, margins=(0.24, 0.72, 0.24, 0.20))
        bar_hex = pal.accent if col_i == 0 else pal.accent_alt
        _add_pic(page, _bar_png_bytes(bar_hex), (box[0] + 0.18, box[1] + 0.04, box[2] - 0.36, 0.06), sc)
        icon = slide_icon or pick_icon(" ".join(grp), col_i)
        _add_pic(page, _icon_badge_bytes(icon, bar_hex, pal.accent_soft), (box[0] + 0.22, box[1] + 0.20, 0.38, 0.38), sc)
        sz = _fit_natural_pt(grp, iw, ih, base_pt=15.5, min_pt=10.5, bullet_indent_in=0.28)
        _write_natural_paragraphs(
            card.text_frame, grp, sc.pt(sz), pal,
            bullet=True, bold_prefix=True, latin_font=spec.latin_font, ea_font=spec.ea_font,
        )


def _render_timeline(slide: SlideContent, page: Any, spec: TemplateSpec, sc: _Scaler, grid: _Grid12, slide_icon: str) -> None:
    """Horizontal milestone track with numbered PNG nodes & aligned detail cards."""
    pal = spec.palette
    items = _slide_items(slide)
    # Cap visible timeline columns to 4 (merge extra items into last node if > 4 so nothing is dropped!)
    if len(items) > 4:
        grouped = [[x] for x in items[:3]] + [items[3:]]
    else:
        grouped = [[x] for x in items] if items else [[""]]
    n = len(grouped)
    rnd = _use_rounded_cards(spec)

    track_y = grid.top + 0.34
    _add_pic(page, _bar_png_bytes(pal.border), (grid.left + 0.45, track_y + 0.18, grid.width - 0.90, 0.05), sc)

    gap = 0.20
    cw = (grid.width - gap * (n - 1)) / n
    card_top = track_y + 0.78
    card_h = max(grid.height - (card_top - grid.top), 2.8)

    for i, grp in enumerate(grouped):
        cx = grid.left + i * (cw + gap)
        node_bg = pal.accent if i % 2 == 0 else pal.accent_alt
        node_fg = "FFFFFF" if _is_dark(node_bg) else "141414"
        _add_pic(page, _number_badge_bytes(f"{i + 1:02d}", node_bg, node_fg, "circle"), (cx + cw / 2 - 0.24, track_y - 0.04, 0.48, 0.48), sc)
        _add_pic(page, _bar_png_bytes(node_bg), (cx + cw / 2 - 0.015, track_y + 0.46, 0.03, 0.30), sc)
        card, iw, ih = _make_card(page, (cx, card_top, cw, card_h), pal, sc, rounded=rnd, margins=(0.18, 0.22, 0.18, 0.16))
        _add_pic(page, _bar_png_bytes(node_bg), (cx, card_top, cw, 0.05), sc)
        sz = _fit_natural_pt(grp, iw, ih, base_pt=14.5, min_pt=10.0)
        _write_natural_paragraphs(
            card.text_frame, grp, sc.pt(sz), pal,
            bullet=(len(grp) > 1), bold_prefix=True, latin_font=spec.latin_font, ea_font=spec.ea_font,
        )


def _render_process_steps(slide: SlideContent, page: Any, spec: TemplateSpec, sc: _Scaler, grid: _Grid12, slide_icon: str) -> None:
    """Progressive numbered step cards with directional chevron connectors."""
    pal = spec.palette
    items = _slide_items(slide)
    if len(items) > 4:
        grouped = [[x] for x in items[:3]] + [items[3:]]
    else:
        grouped = [[x] for x in items] if items else [[""]]
    n = len(grouped)
    rnd = _use_rounded_cards(spec)

    gap = 0.34
    cw = (grid.width - gap * (n - 1)) / n
    ch = grid.height

    for i, grp in enumerate(grouped):
        cx = grid.left + i * (cw + gap)
        accent_c = pal.accent if i % 2 == 0 else pal.accent_alt
        badge_fg = "FFFFFF" if _is_dark(accent_c) else "141414"
        card, iw, ih = _make_card(page, (cx, grid.top, cw, ch), pal, sc, rounded=rnd, margins=(0.18, 0.86, 0.18, 0.18))
        _add_rect(page, (cx, grid.top, cw, 0.14), accent_c, sc)
        _add_pic(page, _number_badge_bytes(f"{i + 1:02d}", accent_c, badge_fg, "square"), (cx + 0.18, grid.top + 0.24, 0.44, 0.44), sc)
        if i < n - 1:
            _add_pic(page, _arrow_chevron_bytes(pal.muted), (cx + cw + 0.05, grid.top + ch * 0.46, 0.24, 0.24), sc)
        sz = _fit_natural_pt(grp, iw, ih, base_pt=14.5, min_pt=10.0)
        _write_natural_paragraphs(
            card.text_frame, grp, sc.pt(sz), pal,
            bullet=(len(grp) > 1), bold_prefix=True, latin_font=spec.latin_font, ea_font=spec.ea_font,
        )


def _render_split_feature(slide: SlideContent, page: Any, spec: TemplateSpec, sc: _Scaler, grid: _Grid12, slide_icon: str) -> None:
    """Left 4-column highlighted conclusion/lead panel + right 8-column structured detail stack."""
    pal = spec.palette
    items = _slide_items(slide)
    lead = items[0] if items else ""
    rest = items[1:] if len(items) > 1 else []
    rnd = _use_rounded_cards(spec)

    left_box = grid.cols(0, 4, top=grid.top, height=grid.height)
    l_card, lw, lh = _make_card(page, left_box, pal, sc, fill_hex=pal.card_alt, rounded=rnd, margins=(0.26, 0.88, 0.24, 0.24))
    _add_rect(page, (left_box[0], left_box[1], 0.10, left_box[3]), pal.accent, sc)
    icon = slide_icon or pick_icon(lead, 0)
    _add_pic(page, _icon_badge_bytes(icon, pal.accent, pal.accent_soft), (left_box[0] + 0.26, left_box[1] + 0.22, 0.48, 0.48), sc)
    lsz = _fit_natural_pt([lead], lw, lh, base_pt=17.5, min_pt=11.0)
    _write_natural_paragraphs(
        l_card.text_frame, [lead], sc.pt(lsz), pal,
        bold_prefix=True, text_color=pal.title, bold_color=pal.accent,
        latin_font=spec.latin_font, ea_font=spec.ea_font,
    )

    if rest:
        right_box = grid.cols(4, 8, top=grid.top, height=grid.height)
        n_r = len(rest)
        if n_r <= 4:
            gap_y = 0.18
            rh = (right_box[3] - gap_y * (n_r - 1)) / n_r
            for i, text in enumerate(rest):
                rbox = (right_box[0], right_box[1] + i * (rh + gap_y), right_box[2], rh)
                rc, rw, r_ih = _make_card(page, rbox, pal, sc, rounded=rnd, margins=(0.68, 0.16, 0.22, 0.14))
                b_fg = "FFFFFF" if _is_dark(pal.accent) else "141414"
                _add_pic(page, _number_badge_bytes(f"{i + 1:02d}", pal.accent, b_fg, "circle"), (rbox[0] + 0.16, rbox[1] + max(0.14, (rh - 0.36) / 2), 0.36, 0.36), sc)
                rsz = _fit_natural_pt([text], rw, r_ih, base_pt=15.0, min_pt=10.0)
                _write_natural_paragraphs(
                    rc.text_frame, [text], sc.pt(rsz), pal,
                    bold_prefix=True, latin_font=spec.latin_font, ea_font=spec.ea_font,
                )
        else:
            rc, rw, r_ih = _make_card(page, right_box, pal, sc, rounded=rnd, margins=(0.26, 0.22, 0.24, 0.18))
            rsz = _fit_natural_pt(rest, rw, r_ih, base_pt=15.0, min_pt=10.5, bullet_indent_in=0.28)
            _write_natural_paragraphs(
                rc.text_frame, rest, sc.pt(rsz), pal,
                bullet=True, bold_prefix=True, latin_font=spec.latin_font, ea_font=spec.ea_font,
            )


def _render_matrix_2x2(slide: SlideContent, page: Any, spec: TemplateSpec, sc: _Scaler, grid: _Grid12, slide_icon: str) -> None:
    """2×2 four-quadrant matrix with crisp cross dividers and quadrant badges."""
    pal = spec.palette
    items = _slide_items(slide)
    # Distribute items into 4 quadrants without losing any item
    quads: list[list[str]] = [[], [], [], []]
    for i, it in enumerate(items):
        quads[i % 4].append(it)
    rnd = _use_rounded_cards(spec)

    gap_y = 0.24
    qh = (grid.height - gap_y) / 2.0
    # Crosshair divider accent lines
    mid_x = grid.left + grid.width / 2.0
    mid_y = grid.top + qh + gap_y / 2.0
    _add_pic(page, _bar_png_bytes(pal.border), (mid_x - 0.015, grid.top + 0.05, 0.03, grid.height - 0.10), sc)
    _add_pic(page, _bar_png_bytes(pal.border), (grid.left + 0.05, mid_y - 0.015, grid.width - 0.10, 0.03), sc)

    for qi in range(4):
        r, c = qi // 2, qi % 2
        box = grid.cols(c * 6, 6, top=grid.top + r * (qh + gap_y), height=qh)
        q_accent = pal.accent if (qi in (0, 3)) else pal.accent_alt
        q_fg = "FFFFFF" if _is_dark(q_accent) else "141414"
        card, iw, ih = _make_card(page, box, pal, sc, fill_hex=pal.card_alt if qi == 0 else pal.card, rounded=rnd, margins=(0.22, 0.62, 0.22, 0.16))
        _add_pic(page, _bar_png_bytes(q_accent), (box[0], box[1], box[2], 0.06), sc)
        _add_pic(page, _number_badge_bytes(f"Q{qi + 1}", q_accent, q_fg, "pill"), (box[0] + 0.18, box[1] + 0.14, 0.42, 0.42), sc)
        grp = quads[qi]
        if grp:
            sz = _fit_natural_pt(grp, iw, ih, base_pt=14.5, min_pt=10.0, bullet_indent_in=0.22 if len(grp) > 1 else 0.0)
            _write_natural_paragraphs(
                card.text_frame, grp, sc.pt(sz), pal,
                bullet=(len(grp) > 1), bold_prefix=True, latin_font=spec.latin_font, ea_font=spec.ea_font,
            )


def _render_hero_quote(slide: SlideContent, page: Any, spec: TemplateSpec, sc: _Scaler, grid: _Grid12, slide_icon: str) -> None:
    """Prominent top thesis/quote callout + supporting argument cards below."""
    pal = spec.palette
    items = _slide_items(slide)
    quote = items[0] if items else ""
    supports = items[1:] if len(items) > 1 else []
    rnd = _use_rounded_cards(spec)

    q_h = grid.height * (0.42 if supports else 0.85)
    q_box = grid.cols(0, 12, top=grid.top, height=q_h)
    q_card, qw, qh = _make_card(page, q_box, pal, sc, fill_hex=pal.accent_soft, rounded=rnd, margins=(0.82, 0.28, 0.34, 0.24))
    _add_rect(page, (q_box[0], q_box[1], 0.12, q_box[3]), pal.accent, sc)
    _add_pic(page, _quote_mark_bytes(pal.accent), (q_box[0] + 0.22, q_box[1] + 0.20, 0.46, 0.46), sc)
    q_pt = _fit_natural_pt([quote], qw, qh, base_pt=19.0, min_pt=11.5)
    _write_natural_paragraphs(
        q_card.text_frame, [quote], sc.pt(q_pt), pal,
        bold_prefix=True, text_color=pal.title, bold_color=pal.accent,
        latin_font=spec.latin_font, ea_font=spec.ea_font,
    )

    if supports:
        s_top = grid.top + q_h + 0.24
        s_h = max(grid.height - q_h - 0.24, 2.2)
        n = min(len(supports), 3)
        cols_grp: list[list[str]] = [[] for _ in range(n)]
        for i, st in enumerate(supports):
            cols_grp[i % n].append(st)
        span = 12 // n
        for i, grp in enumerate(cols_grp):
            cbox = grid.cols(i * span, span, top=s_top, height=s_h)
            cc, cw, ch = _make_card(page, cbox, pal, sc, rounded=rnd, margins=(0.20, 0.22, 0.20, 0.16))
            _add_pic(page, _bar_png_bytes(pal.accent if i % 2 == 0 else pal.accent_alt), (cbox[0] + 0.18, cbox[1] + 0.04, cbox[2] - 0.36, 0.05), sc)
            sz = _fit_natural_pt(grp, cw, ch, base_pt=14.5, min_pt=10.0)
            _write_natural_paragraphs(
                cc.text_frame, grp, sc.pt(sz), pal,
                bullet=(len(grp) > 1), bold_prefix=True, latin_font=spec.latin_font, ea_font=spec.ea_font,
            )


def _render_closing_summary(slide: SlideContent, page: Any, spec: TemplateSpec, sc: _Scaler, grid: _Grid12, slide_icon: str) -> None:
    """Distinct closing/action-items slide with left summary pillar + right numbered action cards."""
    pal = spec.palette
    items = _slide_items(slide)
    rnd = _use_rounded_cards(spec)

    # Left anchor banner (3 cols)
    pillar_box = grid.cols(0, 3, top=grid.top, height=grid.height)
    pillar_card, pw, ph = _make_card(page, pillar_box, pal, sc, fill_hex=pal.cover_bg, border_hex="none", rounded=rnd, margins=(0.24, 1.42, 0.24, 0.24))
    _add_pic(page, _icon_badge_bytes(slide_icon or "check", pal.cover_title, pal.accent), (pillar_box[0] + 0.28, pillar_box[1] + 0.34, 0.62, 0.62), sc)
    _add_pic(page, _bar_png_bytes(pal.accent), (pillar_box[0] + 0.28, pillar_box[1] + 1.18, 1.20, 0.06), sc)
    # Put 1st item directly inside pillar_card.text_frame if >= 4 items (clean fill contrast + zero extra shape)
    if len(items) >= 4:
        lead_item = items[0]
        action_items = items[1:]
        lsz = _fit_natural_pt([lead_item], pw, ph, base_pt=15.0, min_pt=10.5)
        _write_natural_paragraphs(
            pillar_card.text_frame, [lead_item], sc.pt(lsz), pal,
            bold_prefix=False, text_color=pal.cover_title, bold_color=pal.cover_title,
            latin_font=spec.latin_font, ea_font=spec.ea_font,
        )
    else:
        action_items = items

    right_box = grid.cols(3, 9, top=grid.top, height=grid.height)
    n_a = max(len(action_items), 1)
    if n_a <= 4:
        gap_y = 0.18
        rh = (right_box[3] - gap_y * (n_a - 1)) / n_a
        for i, text in enumerate(action_items):
            rbox = (right_box[0], right_box[1] + i * (rh + gap_y), right_box[2], rh)
            rc, rw, r_ih = _make_card(page, rbox, pal, sc, rounded=rnd, margins=(0.74, 0.14, 0.22, 0.14))
            rc.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
            b_bg = pal.accent if i % 2 == 0 else pal.accent_alt
            b_fg = "FFFFFF" if _is_dark(b_bg) else "141414"
            _add_pic(page, _number_badge_bytes(f"{i + 1:02d}", b_bg, b_fg, "square"), (rbox[0] + 0.18, rbox[1] + max(0.12, (rh - 0.38) / 2.0), 0.38, 0.38), sc)
            rsz = _fit_natural_pt([text], rw, r_ih, base_pt=15.0, min_pt=10.0)
            _write_natural_paragraphs(
                rc.text_frame, [text], sc.pt(rsz), pal,
                bold_prefix=True, space_after_pt=0.0, latin_font=spec.latin_font, ea_font=spec.ea_font,
            )
    else:
        rc, rw, r_ih = _make_card(page, right_box, pal, sc, rounded=rnd, margins=(0.28, 0.24, 0.24, 0.20))
        rsz = _fit_natural_pt(action_items, rw, r_ih, base_pt=15.0, min_pt=10.5, bullet_indent_in=0.28)
        _write_natural_paragraphs(
            rc.text_frame, action_items, sc.pt(rsz), pal,
            bullet=True, bold_prefix=True, latin_font=spec.latin_font, ea_font=spec.ea_font,
        )


def _render_title_body(slide: SlideContent, page: Any, spec: TemplateSpec, sc: _Scaler, grid: _Grid12) -> None:
    pal = spec.palette
    items = _slide_items(slide)
    card, bw, bh = _make_card(page, grid.cols(0, 12), pal, sc, rounded=_use_rounded_cards(spec), margins=(0.30, 0.24, 0.30, 0.20))
    sz = _fit_natural_pt(items, bw, bh, base_pt=16.5, min_pt=10.5, bullet_indent_in=0.28)
    _write_natural_paragraphs(
        card.text_frame, items, sc.pt(sz), pal,
        bullet=(len(items) > 1), bold_prefix=True, latin_font=spec.latin_font, ea_font=spec.ea_font,
    )


def _style_table_colors(page: Any, pal: ThemePalette, spec: TemplateSpec) -> None:
    for sh in page.shapes:
        if not sh.has_table:
            continue
        tbl = sh.table
        for r_i, row in enumerate(tbl.rows):
            for cell in row.cells:
                cell.fill.solid()
                cell.fill.fore_color.rgb = _rgb(pal.table_hdr if r_i == 0 else (pal.zebra if r_i % 2 == 1 else pal.card))
                for para in cell.text_frame.paragraphs:
                    for run in para.runs:
                        run.font.color.rgb = _rgb(pal.table_hdr_text if r_i == 0 else pal.body)
                        _set_font(
                            run.font,
                            run.font.size.pt if run.font.size else 12.0,
                            bold=(r_i == 0 or bool(run.font.bold)),
                            color=_rgb(pal.table_hdr_text if r_i == 0 else pal.body),
                            name_latin=spec.latin_font,
                            name_ea=spec.ea_font,
                        )


# ---------------------------------------------------------------------------
# Main Public Entry Point
# ---------------------------------------------------------------------------


def render_styled_deck(
    deck: DeckContent,
    dest: str | Path,
    *,
    theme: str = "",
    slide_layouts: list[str] | None = None,
    slide_icons: list[str] | None = None,
    template_id: str = "",
    template_path: str = "",
) -> Path:
    """Render DeckContent with Locus hybrid design & open-source `.pptx` master engine."""
    from .pptx_writer import _add_table

    target = Path(dest)
    target.parent.mkdir(parents=True, exist_ok=True)

    cover = deck.slides[0] if deck.slides else None
    spec = pick_template(
        deck.title,
        cover.paragraph if cover else "",
        theme=theme,
        template_id=template_id,
        template_path=template_path,
    )
    pal = spec.palette

    # Load real .pptx master if configured, else create fresh 16:9 Presentation
    if spec.is_master_template and spec.pptx_path and spec.pptx_path.is_file():
        prs = Presentation(str(spec.pptx_path))
        while len(prs.slides) > 0:
            r_id = prs.slides._sldIdLst[0].rId
            prs.part.drop_rel(r_id)
            del prs.slides._sldIdLst[0]
    else:
        prs = Presentation()
        prs.slide_width = Inches(SLIDE_WIDTH_IN)
        prs.slide_height = Inches(SLIDE_HEIGHT_IN)

    slide_w_in = prs.slide_width / 914400.0
    slide_h_in = prs.slide_height / 914400.0
    sc = _Scaler(slide_w_in, slide_h_in)
    grid = _Grid12(spec.safe_content_box)

    total_content = sum(1 for s in deck.slides if s.slide_kind != "cover")
    prev_layout = ""
    content_idx = 0

    for slide in deck.slides:
        _assert_renderable(slide)
        if slide.slide_kind == "cover":
            _render_cover(slide, prs, spec, sc)
            continue

        compat_layout = decide_layout(slide).name
        page = _add_clean_slide(prs, spec, is_cover=False)
        _render_content_header(page, slide.title, spec, sc, compat_layout, slide.slide_kind)

        exp_layout = slide_layouts[content_idx] if slide_layouts and content_idx < len(slide_layouts) else ""
        exp_icon = slide_icons[content_idx] if slide_icons and content_idx < len(slide_icons) else ""
        if exp_icon not in ICON_KEYS:
            exp_icon = ""

        if slide.table is not None:
            body_box = spec.safe_content_box
            prose_items = [x for x in slide.prose_fields() if x.strip()]
            caption_items = [x for x in slide.caption_fields() if x.strip()]
            lead_box, fig_box, cap_box = _split_figure_regions(
                body_box, has_prose=bool(prose_items), has_caption=bool(caption_items),
            )
            if lead_box is not None:
                sz = _fit_natural_pt(prose_items, lead_box[2], lead_box[3], base_pt=14.0, min_pt=10.0)
                _write_natural_paragraphs(
                    _new_box(page, lead_box, sc).text_frame, prose_items, sc.pt(sz), pal,
                    bullet=(len(prose_items) > 1), bold_prefix=False,
                    latin_font=spec.latin_font, ea_font=spec.ea_font,
                )
            _add_table(page, slide, sc.box(fig_box))
            _style_table_colors(page, pal, spec)
            if cap_box is not None:
                _write_natural_paragraphs(
                    _new_box(page, cap_box, sc).text_frame, caption_items, sc.pt(11.0), pal,
                    bold_prefix=False, text_color=pal.muted, bold_color=pal.muted,
                    latin_font=spec.latin_font, ea_font=spec.ea_font,
                )
            prev_layout = "table_focus"
        elif slide.chart is not None:
            # Chart focus: chart on left 7.5 cols, interpretation bullets on right 4.5 cols (if prose exists)
            prose_items = [x for x in slide.prose_fields() if x.strip() and x.strip() != slide.chart.title.strip()]
            if prose_items:
                c_box = grid.cols(0, 8, top=grid.top, height=grid.height)
                r_box = grid.cols(8, 4, top=grid.top, height=grid.height)
                _add_chart(page, slide.chart, sc.box(c_box))
                rc, rw, rh = _make_card(page, r_box, pal, sc, fill_hex=pal.card_alt, rounded=_use_rounded_cards(spec), margins=(0.22, 0.24, 0.20, 0.18))
                sz = _fit_natural_pt(prose_items, rw, rh, base_pt=14.5, min_pt=10.5, bullet_indent_in=0.25)
                _write_natural_paragraphs(
                    rc.text_frame, prose_items, sc.pt(sz), pal,
                    bullet=True, bold_prefix=True, latin_font=spec.latin_font, ea_font=spec.ea_font,
                )
            else:
                _add_chart(page, slide.chart, sc.box(grid.cols(0, 12)))
            prev_layout = "chart_focus"
        elif slide.slide_kind == "closing":
            _render_closing_summary(slide, page, spec, sc, grid, exp_icon)
            prev_layout = "closing_summary"
        elif slide.slide_kind == "section":
            _render_hero_quote(slide, page, spec, sc, grid, exp_icon)
            prev_layout = "hero_quote"
        else:
            chosen = choose_slide_layout(slide, content_idx, prev_layout, exp_layout, total_content=total_content)
            if chosen == "kpi_metrics":
                _render_kpi_metrics(slide, page, spec, sc, grid, exp_icon)
            elif chosen == "card_grid":
                _render_card_grid(slide, page, spec, sc, grid, exp_icon)
            elif chosen == "two_column":
                _render_two_column(slide, page, spec, sc, grid, exp_icon)
            elif chosen == "timeline":
                _render_timeline(slide, page, spec, sc, grid, exp_icon)
            elif chosen == "process_steps":
                _render_process_steps(slide, page, spec, sc, grid, exp_icon)
            elif chosen == "split_feature":
                _render_split_feature(slide, page, spec, sc, grid, exp_icon)
            elif chosen == "matrix_2x2":
                _render_matrix_2x2(slide, page, spec, sc, grid, exp_icon)
            elif chosen == "hero_quote":
                _render_hero_quote(slide, page, spec, sc, grid, exp_icon)
            elif chosen == "closing_summary":
                _render_closing_summary(slide, page, spec, sc, grid, exp_icon)
            else:
                _render_title_body(slide, page, spec, sc, grid)
            prev_layout = chosen

        content_idx += 1

    prs.save(str(target))
    return target
