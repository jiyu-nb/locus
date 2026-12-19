# Third-Party Licenses & Template Asset Provenance

This directory contains Locus's curated PPTX template registry (`registry.json`) and cleaned open-source `.pptx` master files. All third-party assets have been vetted for open-source license compatibility, absence of watermarks, clean slide-master structure, and WCAG AA text contrast.

---

## 1. LibreOffice Impress Presentation Templates (10 `.pptx` Masters)

- **Files**:
  - `lo_blue_curve.pptx` (converted & cleaned from `Blue_Curve.otp`)
  - `lo_blueprint_plans.pptx` (converted & cleaned from `Blueprint_Plans.otp`)
  - `lo_focus.pptx` (converted & cleaned from `Focus.otp`)
  - `lo_grey_elegant.pptx` (converted & cleaned from `Grey_Elegant.otp`)
  - `lo_growing_liberty.pptx` (converted & cleaned from `Growing_Liberty.otp`)
  - `lo_inspiration.pptx` (converted & cleaned from `Inspiration.otp`)
  - `lo_metropolis.pptx` (converted & cleaned from `Metropolis.otp`)
  - `lo_midnightblue.pptx` (converted & cleaned from `Midnightblue.otp`)
  - `lo_portfolio.pptx` (converted & cleaned from `Portfolio.otp`)
  - `lo_vivid.pptx` (converted & cleaned from `Vivid.otp`)
- **Upstream Source**: The Document Foundation — LibreOffice Impress built-in templates (`/usr/lib/libreoffice/share/template/common/presnt/*.otp`, https://www.libreoffice.org/)
- **License**: Mozilla Public License 2.0 (MPL-2.0) — https://www.mozilla.org/en-US/MPL/2.0/
- **Copyright**: Copyright © The Document Foundation and LibreOffice contributors.
- **Modifications**: Converted from `.otp` to `.pptx` via `soffice --headless --convert-to pptx`; all sample slides were stripped so only clean slide masters, layouts, and background graphics remain.

---

## 2. Code-Based Multi-Style Palettes & Layout/Lint Design References

### 2.1 `HycJack/pptx-deck-kit`
- **Upstream Source**: https://github.com/HycJack/pptx-deck-kit
- **License**: MIT License
- **Copyright**: Copyright (c) 2026 HycJack
- **Usage**:
  - 8 code-driven design palettes in `registry.json` (`editorial-forest`, `cobalt-grid`, `signal`, `bold-poster`, `monochrome`, `mat`, `studio`, `emerald-editorial`) adapted from `skill/assets/themes.json` (with contrast adjustments to ensure WCAG AA ≥ 4.5:1 on card/canvas surfaces).
  - 12-column grid layout philosophy and OOXML static linting rule design (`pptx_lint.py` inspired by `skill/scripts/lint_pptx.py`).

### 2.2 `zarazhangrui/beautiful-html-templates` (via `pptx-deck-kit`)
- **Upstream Source**: https://github.com/zarazhangrui/beautiful-html-templates
- **License**: MIT License
- **Usage**: Original aesthetic palette inspiration inherited through `HycJack/pptx-deck-kit`'s `themes.json`.

### 2.3 `hugohe3/ppt-master`
- **Upstream Source**: https://github.com/hugohe3/ppt-master
- **License**: MIT License
- **Usage**: Architectural reference for separating template identity (brand/palette), layout grammar, and native OOXML slide-master preservation.

---

## 3. Screening & Exclusion Notes

- **LibreOffice 4:3 / Busy Templates Excluded**: `Nature_Illustration.otp`, `Vintage.otp` (4:3 aspect ratio), and decorative-heavy templates (`Candy.otp`, `Freshes.otp`, `Yellow_Idea.otp`, `Forestbird.otp`, `Beehive.otp`, `DNA.otp`, `Pencil.otp`, `Piano.otp`, `Sunset.otp`, `Lights.otp`, `Progress.otp`) were inspected and excluded in favor of the 10 cleanest, highest-contrast 16:9 masters.
- **`ai-ppt-template/free-ppt-template` (CC BY 4.0) Evaluated & Excluded**: Sampled 12 `.pptx` files from `cdn.ppttemplate.ai` across 6 categories (`business`, `finance`, `pitch-deck`, `aesthetic-and-minimal`, `education`, `project-management`). Structural OOXML inspection showed each slide contained a single full-slide rasterized `PICTURE(13.3x7.5)` with baked-in English text rather than editable slide-master vector backgrounds, making them unsuitable as clean reusable masters for Chinese presentations.
