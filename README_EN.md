# Locus

English | [简体中文](README.md)

**Offline-first local office document agent** built on **`openbmb/MiniCPM5-2B`**. Turn natural-language requests and optional source files into editable **PPTX / DOCX / XLSX / SVG charts** with **hard machine-readable quality gates** and an end-to-end **GRPO (RLVR) post-training framework**.

## Highlights

- **22-Template PPTX Engine**: 12 MIT code-driven themes + 10 cleaned MPL-2.0 LibreOffice 16:9 `.pptx` masters (`assets/pptx_templates/registry.json`), 6+ cover compositions, 10+ structured layouts (`kpi_metrics`, `card_grid`, `two_column`, `timeline`, `process_steps`, `split_feature`, `matrix_2x2`, `hero_quote`, `table_focus`, `chart_focus`, `closing_summary`), custom `.pptx` master upload support, and `pptx_lint.py`.
- **Hard Quality Gates**: Deterministic verification covering `provenance`, `placeholder_text`, `content_amount`, `total_section_summary`, `repeated_slide`, `instruction_echo`, `real_table`, `chart_data_points`, and LibreOffice `render_readback`.
- **Environment-in-the-Loop GRPO**: `LocusEnv` wraps production planners, writers, and gates as a single-step RLVR environment with an `all_gates_ok`-gated PPTX diversity bonus.
- **LoRA Results (40 Holdout + 14 Router + 6 QA)**: Improved `openbmb/MiniCPM5-2B` from **37.5% (15/40)** to **82.5% (33/40)** (`avg_reward=0.953`, `chart=12/12`, `xlsx=4/4`, `docx=10/12`, `pptx=7/12`, `router=14/14`, `general_qa=6/6`).


## Pretrained LoRA Weights

- **Hugging Face**: [zgcbkbx/locus-minicpm5-2b-lora](https://huggingface.co/zgcbkbx/locus-minicpm5-2b-lora)
- **ModelScope**: [jiyunb/locus-minicpm5-2b-lora](https://modelscope.cn/models/jiyunb/locus-minicpm5-2b-lora)

Base model: [`openbmb/MiniCPM5-2B`](https://huggingface.co/openbmb/MiniCPM5-2B) (Apache-2.0). Adapter size: ~96 MB (`r=16, alpha=32`).
## Quickstart

```bash
pip install -e ".[dev]"
export BONSAI_CHAT_API="http://127.0.0.1:8818/v1"
export BONSAI_CHAT_MODEL="minicpm5"

# Start workbench UI
locus --host 127.0.0.1 --port 8808

# Run tests
PYTHONPATH=.:src:scripts pytest -q tests/

# Render 6-deck PPTX showcase (requires LibreOffice + poppler-utils)
PYTHONPATH=.:src:scripts python scripts/render_pptx_showcase.py
```

See [README.md](README.md) for the full benchmark table, showcase gallery, and GRPO training command.

## License

- Core repository & LoRA adapter: **Apache-2.0** ([LICENSE](LICENSE), [NOTICE](NOTICE)).
- Third-party templates & design references: see [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) and [`assets/pptx_templates/THIRD_PARTY_LICENSES.md`](assets/pptx_templates/THIRD_PARTY_LICENSES.md).
