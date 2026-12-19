"""Lightweight static OOXML layout & typography linter for generated `.pptx` decks.

Inspired by `HycJack/pptx-deck-kit` (`lint_pptx.py`, MIT). Checks:
- R1_OUT_OF_BOUNDS: text/table/chart shapes extending beyond slide bounds
- R2_TEXT_OVERLAP: two text-bearing shapes overlapping on the same slide
- R3_LOW_CONTRAST: explicit text color vs explicit shape/slide fill contrast < 3.0
- R4_EMPTY_SLIDE: slides with no readable text, table, or chart
- R5_HARD_WRAP_CJK: abnormal mid-word hard line breaks splitting Chinese phrases across paragraphs
- R6_MISSING_EA_FONT: CJK text runs lacking `<a:ea typeface="..."/>`
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pptx import Presentation
from pptx.oxml.ns import qn

_EMU_PER_IN = 914400.0
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_TERM_PUNCT = frozenset("。！？；：.!?;:）】》」』")


@dataclass(frozen=True)
class LintIssue:
    slide_index: int
    rule: str
    severity: str  # "error" | "warn"
    message: str


@dataclass(frozen=True)
class LintReport:
    path: Path
    slide_count: int
    issues: tuple[LintIssue, ...]

    @property
    def errors(self) -> list[LintIssue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[LintIssue]:
        return [i for i in self.issues if i.severity == "warn"]

    @property
    def ok(self) -> bool:
        return len(self.errors) == 0


def _rel_lum(hex_str: str) -> float:
    h = hex_str.lstrip("#")
    vals = []
    for idx in (0, 2, 4):
        c = int(h[idx : idx + 2], 16) / 255.0
        vals.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]


def _contrast_ratio(c1: str, c2: str) -> float:
    l1, l2 = _rel_lum(c1), _rel_lum(c2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def _solid_fill_hex(obj: Any) -> str | None:
    try:
        if obj.fill.type == 1:
            return str(obj.fill.fore_color.rgb)
    except Exception:
        pass
    return None


def _shape_box_in(sh: Any) -> tuple[float, float, float, float]:
    l = (sh.left or 0) / _EMU_PER_IN
    t = (sh.top or 0) / _EMU_PER_IN
    w = (sh.width or 0) / _EMU_PER_IN
    h = (sh.height or 0) / _EMU_PER_IN
    return (l, t, l + w, t + h)


def _has_visible_text(sh: Any) -> bool:
    if not getattr(sh, "has_text_frame", False):
        return False
    return bool(sh.text_frame.text.strip())


def lint_pptx(path: str | Path) -> LintReport:
    """Run all static OOXML checks on a `.pptx` file."""
    target = Path(path)
    prs = Presentation(str(target))
    sw = prs.slide_width / _EMU_PER_IN
    sh_h = prs.slide_height / _EMU_PER_IN
    tol = 0.08
    issues: list[LintIssue] = []

    for s_idx, slide in enumerate(prs.slides, start=1):
        slide_bg = _solid_fill_hex(slide.background)
        text_boxes: list[tuple[str, tuple[float, float, float, float]]] = []
        has_any_content = False

        for shape in slide.shapes:
            is_table = getattr(shape, "has_table", False)
            is_chart = getattr(shape, "has_chart", False)
            is_text = _has_visible_text(shape)

            if is_table or is_chart or is_text:
                has_any_content = True
                x0, y0, x1, y1 = _shape_box_in(shape)
                # R1: Out of bounds
                if x0 < -tol or y0 < -tol or x1 > sw + tol or y1 > sh_h + tol:
                    issues.append(LintIssue(
                        s_idx, "R1_OUT_OF_BOUNDS", "error",
                        f"形状 '{shape.name}' ({x0:.2f},{y0:.2f})-({x1:.2f},{y1:.2f}) 超出页面 {sw:.2f}×{sh_h:.2f}",
                    ))

            if is_text:
                box = _shape_box_in(shape)
                text_boxes.append((shape.name or "text", box))
                bg_hex = _solid_fill_hex(shape) or slide_bg

                # R3 Contrast & R6 EA font
                for para in shape.text_frame.paragraphs:
                    for run in para.runs:
                        txt = run.text or ""
                        if not txt.strip():
                            continue
                        if _CJK_RE.search(txt):
                            rpr = run.font._rPr
                            ea = rpr.find(qn("a:ea"))
                            if ea is None or not ea.get("typeface"):
                                issues.append(LintIssue(
                                    s_idx, "R6_MISSING_EA_FONT", "warn",
                                    f"中文片段 '{txt[:12]}' 缺少 a:ea 东亚字体声明",
                                ))
                        if bg_hex:
                            try:
                                if run.font.color and run.font.color.type == 1:
                                    fg_hex = str(run.font.color.rgb)
                                    ratio = _contrast_ratio(fg_hex, bg_hex)
                                    if ratio < 3.0:
                                        issues.append(LintIssue(
                                            s_idx, "R3_LOW_CONTRAST", "error",
                                            f"文本 '{txt[:12]}' 对比度过低 ({ratio:.2f}:1, fg=#{fg_hex}, bg=#{bg_hex})",
                                        ))
                            except Exception:
                                pass

                # R5 Hard-wrap CJK word splitting check
                paras = [p.text.strip() for p in shape.text_frame.paragraphs if p.text.strip()]
                for pi in range(len(paras) - 1):
                    cur, nxt = paras[pi], paras[pi + 1]
                    # Detect suspicious 1-2 char CJK orphan line split from an unterminated CJK line
                    if (
                        len(cur) >= 6
                        and _CJK_RE.match(cur[-1])
                        and cur[-1] not in _TERM_PUNCT
                        and 1 <= len(nxt) <= 2
                        and _CJK_RE.match(nxt[0])
                    ):
                        issues.append(LintIssue(
                            s_idx, "R5_HARD_WRAP_CJK", "error",
                            f"疑似硬折行断词: '...{cur[-4:]}\\n{nxt}'",
                        ))

        # R4 Empty slide
        if not has_any_content:
            issues.append(LintIssue(s_idx, "R4_EMPTY_SLIDE", "error", "空白页（无正文、表格或图表）"))

        # R2 Textbox overlap
        for i in range(len(text_boxes)):
            n1, (ax0, ay0, ax1, ay1) = text_boxes[i]
            a_area = max(0.0, ax1 - ax0) * max(0.0, ay1 - ay0)
            for j in range(i + 1, len(text_boxes)):
                n2, (bx0, by0, bx1, by1) = text_boxes[j]
                ox = min(ax1, bx1) - max(ax0, bx0)
                oy = min(ay1, by1) - max(ay0, by0)
                if ox > 0 and oy > 0:
                    ov = ox * oy
                    b_area = max(0.0, bx1 - bx0) * max(0.0, by1 - by0)
                    smaller = min(a_area, b_area)
                    if smaller > 0 and ov >= 0.05 and (ov / smaller) >= 0.10:
                        issues.append(LintIssue(
                            s_idx, "R2_TEXT_OVERLAP", "error",
                            f"文本框 '{n1}' 与 '{n2}' 重叠 {ov / smaller:.0%} ({ov:.2f} in²)",
                        ))

    return LintReport(path=target, slide_count=len(prs.slides), issues=tuple(issues))
