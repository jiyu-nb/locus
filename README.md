# Locus

[English](README_EN.md) | 简体中文

> **专为轻薄本 / 无独显笔记本打造的本地办公文档 Agent。**
> **本地模型 + 本地 Agent · 断网可运行 · 完全免费 · 所有数据留在本机，零上传、零泄露。**

基于 **`openbmb/MiniCPM5-2B`**，输入一句自然语言要求和可选材料，全离线自动产出可编辑的 **PPTX / DOCX / XLSX / SVG 图表**，附带**硬质量门禁报告**，并提供完整的 **GRPO (RLVR) 后训练框架**与开源 LoRA 权重。

---

## 为什么选择 Locus？（核心定位）

| 特性 | 说明 |
|---|---|
| **面向轻薄本 / 无独显** | 专为核显或纯 CPU 笔记本优化（16 GB 内存即可流畅运行，常驻约 **1.92 GB**），无需昂贵独显 |
| **本地模型 + 本地 Agent** | 推理、规划、文档排版、质量门禁与 Web 工作台全部运行在你的电脑上，不依赖任何云端 API |
| **断网可运行** | 下载好模型后即可完全拔网使用（出差、飞机、内网、涉密办公环境同样可用） |
| **完全免费** | 代码、22 套模板与 LoRA 权重全部免费开源（Apache-2.0），无订阅费、无按 Token 计费 |
| **完全无泄露** | 财报、合同、内部汇报、个人材料绝不离开本机硬盘，零遥测、零云端上传 |

---

## 轻薄本实测速度与优化（无独显真实实验机）

实验机：**Intel Core i7-12700H（6P+8E = 14 核 20 线程）+ Intel Iris Xe 核显（无独显）+ 15.73 GB 内存**（`llama.cpp b13468`，模型：`MiniCPM5-2B + stage4_step_160 LoRA`）。完整数据见 [docs/LAPTOP_BENCHMARK.md](docs/LAPTOP_BENCHMARK.md)。

| 对比维度 | 优化前（默认 CPU `Q4_K_M`, `-t 20`） | 优化后（最优调优方案） | 提升幅度 |
|---|---:|---:|---:|
| **短文本处理速度 `pp512`** | 156.67 t/s | **430.21 t/s**（Iris Xe Vulkan `Q4_0`） | **2.75×** |
| **长文档处理速度 `pp2048`** | 111.08 t/s（调优 CPU） | **311.31 t/s**（Iris Xe Vulkan `Q4_0`） | **2.80×** |
| **纯 CPU 输出速度 `tg64`** | 23.17 t/s（20 线程） | **29.91 t/s**（12 线程） | **+29.1%** |
| **核显输出速度 `tg128`** | 23.17 t/s（默认 CPU） | **27.23 t/s**（Iris Xe Vulkan `Q4_0`） | **+17.5%** |
| **系统提示词二次命中 Prefill** | 2,030 ms | **41 ms**（`cache_prompt: true`） | **~50×** |
| **6 任务应用层耗时（关闭无效 `<think>`）** | 85.80 s（JSON 5/6） | **47.46 s**（JSON **6/6**） | **1.81×** |
| **5 任务端到端总耗时（同场实测）** | 61.97 s（Prefill 16.57 s） | **42.88 s**（Prefill **7.76 s**） | **-30.8%（Prefill 2.14×）** |
| **单份完整 PPTX 生成 + 排版落盘** | — | **10.32 s**（门禁 10/10 过，0 错） | — |
| **常驻内存占用（`llama-server`）** | — | **约 1.92 GB**（`c=4096` + `f16` KV） | 适合 16 GB 轻薄本 |

> **关键发现**：同一台无独显笔记本上，**纯 CPU 最优是 `Q4_K_M + -t 12 + -fa on`**，而 **Intel Iris Xe 核显 Vulkan 最优是 `Q4_0 + -ngl 99 + -t 6 + -fa off + f16 KV + --cache-ram 512`**（[详报与踩坑说明](docs/LAPTOP_BENCHMARK.md)）。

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
- **开箱即用对话工作台**：内置 React + Tailwind 前端构建产物，原生支持 **Windows / Linux / macOS**，直连本地 OpenAI 兼容推理服务（`llama-server` / `vLLM`）。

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

## 实测效果（40 留出集 + 14 路由 + 6 通用问答）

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

### 方式一：Windows 轻薄本一键启动（推荐，自动选核显 Vulkan / CPU）

1. 安装依赖：
   ```powershell
   git clone https://github.com/jiyu-nb/locus.git locus
   cd locus
   uv venv .venv --python 3.12
   uv pip install --python .venv\Scripts\python.exe -e ".[dev]"
   ```
2. 下载 `llama.cpp` Windows 便携版（推荐 Vulkan 版用于核显加速，或 CPU 版）解压到 `bin\vulkan\`（或 `bin\cpu\`），并将合并量化后的 GGUF 模型放到 `models\`：
   - 核显 Vulkan 推荐：`models\locus-minicpm5-2b-q4_0.gguf`
   - 纯 CPU 推荐：`models\locus-minicpm5-2b-q4_k_m.gguf`
3. 一键启动（启动后可完全断网使用）：
   ```powershell
   .\scripts\start_locus_laptop.ps1
   # 浏览器打开 http://127.0.0.1:8808/
   # 停止服务：.\scripts\stop_locus_laptop.ps1
   ```

### 方式二：通用手动启动（Linux / macOS / Windows）

```bash
pip install -e ".[dev]"
# 若需要 LibreOffice 渲染回读与 PNG 预览，请安装 libreoffice 与 poppler-utils (pdftoppm)

export BONSAI_CHAT_API="http://127.0.0.1:8818/v1"
export BONSAI_CHAT_MODEL="minicpm5"
export BONSAI_CACHE_PROMPT="1"        # 开启前缀缓存复用
export BONSAI_DISABLE_THINKING="1"    # 关闭无效隐藏 <think>，轻薄本显著提速

locus --host 127.0.0.1 --port 8808
# 或：python -m bonsai_office.agent --port 8808
```

### 渲染 6 题材 PPTX 多样性展示包 / 运行测试

```bash
PYTHONPATH=.:src:scripts python scripts/render_pptx_showcase.py
PYTHONPATH=.:src:scripts pytest -q tests/
```

---

## GRPO 后训练与复现

安装训练依赖：`pip install -e ".[posttrain]"`。

```bash
export LOCUS_BASE_MODEL="openbmb/MiniCPM5-2B"
export LOCUS_VAL_PATH="path/to/your_val.jsonl"
export LOCUS_RAW_MATERIALS_DIR="path/to/your_materials"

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
docs/                    # 架构说明、轻薄本实测报告与渲染展示图
frontend/                # React + Tailwind + Vite 工作台源码
scripts/                 # Windows 轻薄本一键启停、展示生成、评测、审计与分阶段 GRPO 脚本
specs/001-office-agent/contracts/  # 产物与质量报告 JSON Schema 契约
src/bonsai_office/       # Python 核心包（保留 bonsai_office 导入名以兼容）
  ├── agent/             # 跨平台工作台、路由、规划器、缓存与思考开关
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
