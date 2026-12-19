# Locus

[English](README_EN.md) | 简体中文

**完全离线的本地小模型办公文档 Agent** —— 基于 **`openbmb/MiniCPM5-2B`**，输入自然语言请求与可选材料，自动产出可编辑的 **PPTX / DOCX / XLSX / SVG 图表**，附带**硬质量门禁报告**，并提供完整的 **GRPO (RLVR) 后训练框架**与开源 LoRA 权重。

---

## 核心特性

- **22 套开源风格与 `.pptx` 母版引擎**：
  - 12 套 MIT 代码驱动主题（`cobalt`、`slate`、`editorial`、`obsidian`、`editorial-forest`、`cobalt-grid`、`signal`、`bold-poster`、`monochrome`、`mat`、`studio`、`emerald-editorial`）；
  - 10 套清洗后的 MPL-2.0 LibreOffice 16:9 真实 `.pptx` 母版（`lo_midnightblue`、`lo_metropolis`、`lo_blueprint_plans`、`lo_grey_elegant` 等）；
  - 6+ 种差异化封面构图 + 10+ 种结构化内容版式（`kpi_metrics`、`card_grid`、`two_column`、`timeline`、`process_steps`、`split_feature`、`matrix_2x2`、`hero_quote`、`table_focus`、`chart_focus`、`closing_summary`）；
  - 支持用户传入自定义 `.pptx` 企业母版（`template_path`），自动检测明暗背景与标题安全区；
  - 内置 `pptx_lint.py` 静态 OOXML 检查（越界、重叠、对比度、空页、异常换行）。
- **硬质量门禁（不静默放行坏产物）**：
  - 确定性核验 `provenance`、`placeholder_text`、`content_amount`、`total_section_summary`、`repeated_slide`、`instruction_echo`、`real_table`、`chart_data_points` 及 LibreOffice 回读 `render_readback`。
- **端到端 GRPO (RLVR) 后训练闭环**：
  - `LocusEnv` 将生产规划器、文档写入器与硬门禁封装为单步强化学习环境；
  - 防 Reward-Hacking 的 PPTX 多样性奖励严格门控在 `all_gates_ok == True` 之上；
  - 单张 Tesla V100-32GB（FP16 LoRA, `r=16, alpha=32`）即可复现。
- **开箱即用对话工作台**：内置 React + Tailwind 前端构建产物，直连本地 OpenAI 兼容推理服务（`llama-server` / `vLLM`）。

---

## 视觉效果展示（LibreOffice 真实渲染）

| 暗黑科技封面 (`obsidian`) | 横向时间轴 (`timeline`) | 纸墨杂志封面 (`editorial`) | 四步流程 (`process_steps`) |
|---|---|---|---|
| ![tech cover](docs/showcase/tech_obsidian_cover.png) | ![tech timeline](docs/showcase/tech_obsidian_timeline.png) | ![editorial cover](docs/showcase/security_editorial_cover.png) | ![process steps](docs/showcase/security_editorial_steps.png) |

| 左右分屏商务 (`cobalt`) | 几何斜切封面 (`cobalt-grid`) | SWOT 四象限 (`matrix_2x2`) | 午夜蓝母版 KPI (`lo_midnightblue`) |
|---|---|---|---|
| ![cobalt cover](docs/showcase/sales_cobalt_cover.png) | ![grid cover](docs/showcase/matrix_cobalt_grid_cover.png) | ![swot](docs/showcase/matrix_swot_2x2.png) | ![lo_midnightblue](docs/showcase/gov_midnightblue_kpi.png) |

| 2B 模型自选母版 (`lo_metropolis`) | 2B 模型自选金句尾页 (`hero_quote`) |
|---|---|
| ![model metropolis](docs/showcase/model_lo_metropolis_cover.png) | ![model quote](docs/showcase/model_topic_hero_quote.png) |

---

## 实测结果（40 留出集 + 14 路由 + 6 通用问答）

在严格隔离的 40 题留出集（`holdout_task_ids(42)`）上，经多阶段 GRPO 训练的 `stage4_step_160` LoRA（96 MB）对比原始 `MiniCPM5-2B`：

| 阶段 | Format OK | Exec OK | All Gates Pass | Avg Reward | Chart | Docx | PPTX | XLSX | Router | QA |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Raw MiniCPM5-2B (初始) | 85.0% | 87.5% | 37.5% (15/40) | 0.741 | - | - | - | - | 14/14 | 6/6 |
| Raw MiniCPM5-2B (Phase-1) | 82.5% | 85.0% | 57.5% (23/40) | 0.776 | - | - | - | - | 14/14 | 6/6 |
| GRPO-v1 | 85.0% | 87.5% | 62.5% (25/40) | 0.807 | - | - | - | - | 14/14 | 6/6 |
| GRPO-v2 (旧白底引擎) | 95.0% | 97.5% | 75.0% (30/40) | 0.911 | - | - | - | - | 14/14 | 6/6 |
| GRPO-v3b (旧引擎) | 97.5% | 100.0% | 77.5% (31/40) | 0.938 | 12/12 | 10/12 | 5/12 | 4/4 | 14/14 | 6/6 |
| GRPO-v3b (零训练切 22 模板) | 97.5% | 100.0% | 80.0% (32/40) | 0.946 | 12/12 | 10/12 | 6/12 | 4/4 | 14/14 | 6/6 |
| **Stage-4 `step_160` (LoRA 冠军)** | **97.5%** | **100.0%** | **82.5% (33/40)** | **0.953** | **12/12** | **10/12** | **7/12** | **4/4** | **14/14** | **6/6** |

> 冠军权重还会自主调用真实 `.pptx` 母版（`lo_metropolis` / `lo_midnightblue` / `lo_grey_elegant`）与全部 9 种结构版式，不再千篇一律。

---


## 开源 LoRA 权重下载

- **Hugging Face**：[zgcbkbx/locus-minicpm5-2b-lora](https://huggingface.co/zgcbkbx/locus-minicpm5-2b-lora)
- **魔搭 ModelScope**：[jiyunb/locus-minicpm5-2b-lora](https://modelscope.cn/models/jiyunb/locus-minicpm5-2b-lora)

> 基座模型：[`openbmb/MiniCPM5-2B`](https://huggingface.co/openbmb/MiniCPM5-2B)（Apache-2.0），LoRA 权重约 96 MB（`r=16, alpha=32`）。

---
## 快速开始

### 1. 安装依赖

```bash
git clone https://github.com/jiyu-nb/locus.git locus
cd locus
pip install -e ".[dev]"
# 若需要 LibreOffice 渲染回读与 PNG 预览，请安装 libreoffice 与 poppler-utils (pdftoppm)
```

### 2. 配置本地推理服务

复制 `.env.example` 为 `.env`（或直接导出环境变量），指向本地 OpenAI 兼容服务端（如 `llama-server` / `vLLM`）：

```bash
export BONSAI_CHAT_API="http://127.0.0.1:8818/v1"
export BONSAI_CHAT_MODEL="minicpm5"
```

### 3. 启动 Web 对话工作台

```bash
locus --host 127.0.0.1 --port 8808
# 或：python -m bonsai_office.agent --port 8808
```

### 4. 一键渲染 6 题材 PPTX 多样性展示包

```bash
PYTHONPATH=.:src:scripts python scripts/render_pptx_showcase.py
```

### 5. 运行测试

```bash
PYTHONPATH=.:src:scripts pytest -q tests/
```

---

## GRPO 后训练与 LoRA 权重

安装训练依赖：`pip install -e ".[posttrain]"`。

```bash
export LOCUS_BASE_MODEL="openbmb/MiniCPM5-2B"
export LOCUS_VAL_PATH="path/to/your_val.jsonl"
export LOCUS_RAW_MATERIALS_DIR="path/to/your_materials"

# 运行 PPTX 专项 GRPO（160 steps, G=6, 防刷分多样化奖励）
PYTHONPATH=.:src:scripts python -u -m bonsai_office.posttrain.grpo \
  --out-dir outputs/grpo-pptx \
  --steps 160 \
  --group-size 6 \
  --lr 1.0e-5 \
  --min-lr 2.5e-6 \
  --kl-beta 0.04 \
  --include-quality \
  --pptx-focus \
  --save-checkpoints
```

> **数据说明**：出于版权合规考虑，本仓库不包含原始网页抓取材料；训练脚本支持接入你自己的 JSONL 任务与材料目录。

---

## 目录结构

```text
assets/pptx_templates/   # 22 套模板注册表、10 份 MPL-2.0 .pptx 母版与协议清单
docs/                    # 架构说明与实测渲染展示图
frontend/                # React + Tailwind + Vite 工作台源码
scripts/                 # 展示生成、评测、审计与分阶段 GRPO 脚本
specs/001-office-agent/contracts/  # 产物与质量报告 JSON Schema 契约
src/bonsai_office/       # Python 核心包（保留 bonsai_office 导入名以兼容）
  ├── agent/             # 路由、规划器、API 与内置静态前端
  ├── artifacts/         # PPTX/DOCX/XLSX/SVG 生成器与 pptx_lint
  ├── gates/             # 确定性质量门禁
  └── posttrain/         # LocusEnv 与 FP16 LoRA GRPO 训练器
tests/                   # 单元测试与渲染回归测试
```

---

## 开源协议与致谢

- **主仓库代码**：[Apache License 2.0](LICENSE)（详见 [NOTICE](NOTICE) 与 [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)）。
- **基座模型**：[`openbmb/MiniCPM5-2B`](https://huggingface.co/openbmb/MiniCPM5-2B)（Apache-2.0）。
- **内置 PPTX 母版**：精选自 [LibreOffice Impress 模板](https://www.libreoffice.org/)（MPL-2.0）。
- **代码风格与检查器参考**：[`HycJack/pptx-deck-kit`](https://github.com/HycJack/pptx-deck-kit)（MIT）、[`hugohe3/ppt-master`](https://github.com/hugohe3/ppt-master)（MIT）。
