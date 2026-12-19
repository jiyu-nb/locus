# Locus

English | [简体中文](README.md)

> **Built for thin-and-light laptops without discrete GPUs.**
> **Local model + local agent · Works completely offline · 100% free & open-source · Zero cloud uploads, zero data leakage.**

Powered by **`openbmb/MiniCPM5-2B`**, Locus turns natural-language requests and optional local files into editable **PPTX / DOCX / XLSX / SVG charts** with **hard machine-readable quality gates** and an end-to-end **GRPO (RLVR) post-training framework**.

## Measured Laptop Performance (No Discrete GPU)

Tested on a real thin-and-light laptop: **Intel Core i7-12700H (6P+8E = 14C/20T) + Intel Iris Xe integrated graphics (no dGPU) + 15.73 GB RAM** (`llama.cpp b13468`, merged `MiniCPM5-2B + stage4_step_160 LoRA`). Full results: [docs/LAPTOP_BENCHMARK.md](docs/LAPTOP_BENCHMARK.md).

| Metric | Baseline (Default CPU `Q4_K_M`, `-t 20`) | Tuned Winner | Speedup |
|---|---:|---:|---:|
| **Prompt Processing (`pp512`)** | 156.67 t/s | **430.21 t/s** (Iris Xe Vulkan `Q4_0`) | **2.75×** |
| **Long Doc Prefill (`pp2048`)** | 111.08 t/s (tuned CPU) | **311.31 t/s** (Iris Xe Vulkan `Q4_0`) | **2.80×** |
| **CPU Generation (`tg64`)** | 23.17 t/s (20 threads) | **29.91 t/s** (12 threads) | **+29.1%** |
| **iGPU Generation (`tg128`)** | 23.17 t/s (default CPU) | **27.23 t/s** (Iris Xe Vulkan `Q4_0`) | **+17.5%** |
| **Warm System-Prompt Prefill** | 2,030 ms | **41 ms** (`cache_prompt: true`) | **~50×** |
| **6-Task Agent Suite (hidden `<think>` off)** | 85.80 s (5/6 JSON) | **47.46 s** (**6/6 JSON**) | **1.81×** |
| **5-Task End-to-End Total** | 61.97 s (prefill 16.57 s) | **42.88 s** (prefill **7.76 s**) | **-30.8% (2.14× prefill)** |
| **Full PPTX Generation (plan + build)** | — | **10.32 s** (10/10 gates pass, 0 lint errors) | — |
| **Resident Memory (`llama-server`)** | — | **~1.92 GB** (`c=4096`, `f16` KV) | Fits 16 GB laptops |

Key takeaway: use **`Q4_K_M` + `-t 12` + `-fa on`** for CPU-only mode, and **`Q4_0` + `-ngl 99` + `-t 6` + `-fa off` + `f16` KV + `--cache-ram 512`** on Intel Iris Xe Vulkan.

## Highlights

- **22-Template PPTX Engine**: 12 MIT code-driven themes + 10 cleaned MPL-2.0 LibreOffice 16:9 `.pptx` masters (`assets/pptx_templates/registry.json`), 6+ cover compositions, 10+ structured layouts (`kpi_metrics`, `card_grid`, `two_column`, `timeline`, `process_steps`, `split_feature`, `matrix_2x2`, `hero_quote`, `table_focus`, `chart_focus`, `closing_summary`), custom `.pptx` master support, and `pptx_lint.py`.
- **Hard Quality Gates**: Deterministic checks covering `provenance`, `placeholder_text`, `content_amount`, `total_section_summary`, `repeated_slide`, `instruction_echo`, `real_table`, `chart_data_points`, and LibreOffice `render_readback`.
- **Environment-in-the-Loop GRPO**: `LocusEnv` wraps production planners, writers, and gates as a single-step RLVR environment with an `all_gates_ok`-gated PPTX diversity bonus.
- **LoRA Results (40 Holdout + 14 Router + 6 QA)**: Improved `openbmb/MiniCPM5-2B` from **37.5% (15/40)** to **82.5% (33/40)** (`avg_reward=0.953`, `chart=12/12`, `xlsx=4/4`, `docx=10/12`, `pptx=7/12`, `router=14/14`, `general_qa=6/6`).

## Pretrained LoRA Weights

- **Hugging Face**: [zgcbkbx/locus-minicpm5-2b-lora](https://huggingface.co/zgcbkbx/locus-minicpm5-2b-lora)
- **ModelScope**: [jiyunb/locus-minicpm5-2b-lora](https://modelscope.cn/models/jiyunb/locus-minicpm5-2b-lora)

Base model: [`openbmb/MiniCPM5-2B`](https://huggingface.co/openbmb/MiniCPM5-2B) (Apache-2.0). Adapter size: ~96 MB (`r=16, alpha=32`).

## Quickstart

### Windows Thin-and-Light Laptop (One-Click, Auto Vulkan/CPU)

```powershell
git clone https://github.com/jiyu-nb/locus.git locus
cd locus
uv venv .venv --python 3.12
uv pip install --python .venv\Scripts\python.exe -e ".[dev]"
# Place llama.cpp Windows build in bin\vulkan\ (or bin\cpu\) and GGUF in models\
.\scripts\start_locus_laptop.ps1
# Open http://127.0.0.1:8808/ — works fully offline!
```

### Manual (Linux / macOS / Windows)

```bash
pip install -e ".[dev]"
export BONSAI_CHAT_API="http://127.0.0.1:8818/v1"
export BONSAI_CHAT_MODEL="minicpm5"
export BONSAI_CACHE_PROMPT="1"
export BONSAI_DISABLE_THINKING="1"

locus --host 127.0.0.1 --port 8808
```

See [README.md](README.md) for the showcase gallery and GRPO training command.

## License

- Core repository & LoRA adapter: **Apache-2.0** ([LICENSE](LICENSE), [NOTICE](NOTICE)).
- Third-party templates & design references: see [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) and [`assets/pptx_templates/THIRD_PARTY_LICENSES.md`](assets/pptx_templates/THIRD_PARTY_LICENSES.md).
