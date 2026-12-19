# Locus Architecture

Locus separates **planning**, **native document rendering**, **hard quality verification**, and **RLVR post-training** into modular layers:

1. **Agent & Web Workbench (`src/bonsai_office/agent/`, `frontend/`)**
   - Routes natural-language requests (`chat`, `read`, `generate`, `revise`, `clarify`).
   - Talks to any local OpenAI-compatible server (`llama-server`, `vLLM`, etc.) via stdlib HTTP (`llm.py`).
   - Serves the React + Tailwind workbench UI (pre-built static bundle included under `src/bonsai_office/agent/static/`).

2. **Native Document & 22-Template PPTX Engine (`src/bonsai_office/artifacts/`)**
   - `pptx_design.py`: 12 MIT code-driven themes + 10 cleaned MPL-2.0 LibreOffice `.pptx` masters (`assets/pptx_templates/registry.json`), 6+ distinct cover compositions, 10+ structured content layouts (`kpi_metrics`, `card_grid`, `two_column`, `timeline`, `process_steps`, `split_feature`, `matrix_2x2`, `hero_quote`, `table_focus`, `chart_focus`, `closing_summary`), custom user `.pptx` master support (`template_path`), and native `word_wrap=True` sizing.
   - `pptx_lint.py`: OOXML static linter checking bounds, overlaps, contrast, empty slides, and abnormal line breaks.
   - `docx_writer.py`, `xlsx_writer.py`, `chart.py`: Native editable Word, Excel, and SVG charts.

3. **Hard Quality Gates (`src/bonsai_office/gates/`)**
   - Deterministic, machine-readable checks: `provenance`, `placeholder_text`, `content_amount`, `total_section_summary`, `repeated_slide`, `instruction_echo`, `real_table`, `chart_data_points`, `render_readback` (LibreOffice round-trip).
   - Writes structured pass/fail reports rather than silently accepting broken outputs.

4. **Environment-in-the-Loop GRPO Post-Training (`src/bonsai_office/posttrain/`)**
   - `env.py` (`LocusEnv`): Single-step RLVR Gym executing production planners, writers, and gates on non-holdout tasks (`holdout_task_ids(42)` strictly excluded).
   - `grpo.py`: FP16 LoRA GRPO trainer (`G=6`, cosine LR, KL regularization, checkpoint tournaments, `all_gates_ok`-gated PPTX diversity reward).
