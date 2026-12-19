"""推理运行时（T014）—— 本项目**唯一**接触推理引擎的模块（宪法 6.2）。

## 职责边界

    model/schema.py   校验（不知道引擎存在）
    model/prompt.py   拼提示（不知道引擎存在）
    model/runtime.py  ← 本模块：加载 GGUF、调用引擎、取回文本、交给 schema 校验
    model/__init__.py 包标记

本模块**不** import `artifacts/`、`gates/`、`orchestration/`。它只把
「提示词」变成「**已通过契约校验**的 `ModelOutput`」。

## 三条硬规则，全部来自宪法/契约，且都有对应测试

1. **引擎不可用 → 显式报错，不静默回退**（宪法 6.3）。
   引擎二进制不存在、模型文件不存在、进程非零退出、超时 —— 各自抛
   `ModelEngineUnavailable`，**绝不**返回空字符串或 `{"items": []}` 冒充成功。
   为什么强调这点：静默回退会让下游门禁对着空内容判 pass，是典型的 fail-open。

2. **输出不合 schema → 重试恰好一次 → 仍不合 → 显式失败**（plan §7）。
   `ModelOutputInvalid` 携带两次的真实错误。**不做**任何「修一下 JSON」的补救，
   **不做**正则从自由文本里抠 JSON（契约禁止）。原因：抠出来的东西无法保证
   与原意一致，而宪法 6.5 要求未通过检查不得视为通过。

   注意：本项目的解码是 `--temp 0`（贪心）。同提示词必然逐字节复现同一输出，
   故重试**必须**换提示词（`prompt.render_retry_prompt` 把失败原因回灌），
   否则「重试」只是白等一次。

3. **必须施加 chat template**（实测教训）。
   Ling 的 GGUF **没有**内置 `tokenizer.chat_template`（实测 42 个 metadata
   键里没有该键）。raw prompt 下模型会在 **10/10** 任务里泄漏
   `[Start thinking]...[/End thinking]` 推理链。故本模块强制传
   `--chat-template-file` + `--chat-template-kwargs '{"enable_thinking":false}'`，
   且**校验模板文件存在**，缺失即显式报错。

   2026-10-29 补充：MiniCPM5-2B 的 GGUF **自带**内嵌模板（`/props` 实测
   content-only 格式）。此时的配置是 `needs_chat_template=False` +
   `chat_template_kwargs='{"enable_thinking":false}'`：只关掉模板**文件**，
   kwargs 照传 —— 实测不传仍会吐 `[Start thinking]` 思考链。

## 输出取回：字节级回显剥离，而不是「找 JSON」

引擎（chat 模式）会在 stdout 打印 `\\n> <提示词前 500 字节>` 作为回显。
本模块的做法是**按字节重建**这段回显并精确匹配、要求**恰好出现一次**，
再取其后到噪声行为止的文本。若匹配失败则**显式报错**，不猜。

为什么不「找第一个 `{` 到最后一个 `}`」：那正是契约禁止的自由文本抽取，
且当模型输出两个对象、或提示词里含 `{` 时会静默取错。

`--no-escape` 是**必需**的：不加它，引擎会把提示词里的换行/制表符转义后再回显，
字节重建就匹配不上（实测：带 `\\n`/`\\t`/引号的提示词，加 `--no-escape`
匹配成功，不加则失败）。

## 引擎与模型的登记表为什么在这里而不是 `config.py`

| 事实 | 核对结果 |
|---|---|
| `config.py` 现有常量 | 只有 `PROJECT_ROOT`/`ARTIFACTS_DIR`/`MODELS_DIR` 等**目录**常量 |
| `config.py` 里的引擎路径/模型文件名常量 | **不存在**（`grep -cE "llama-cli&#124;ENGINE" config.py` = 0） |
| 本任务能否改 `config.py` | **不能**（写入范围仅 `model/` 与 `tests/test_model_layer.py`） |

故本模块自持登记表，但**目录仍取自 config**（`PROJECT_ROOT`/`MODELS_DIR`），
只把「哪个二进制、哪个模型、哪些参数」放在这里，并把「此处应迁往 config.py」
记在 `ENGINE_REGISTRY` 的注释与本任务报告的第 5 项里 —— 不装作冲突不存在。

## 实测记录（本机，用于校准默认参数）

* 上游 CPU 构建 + Ling IQ2_M：`Maximum resident set size` **2.84 GB**（`-lm auto`）
  / **2.84 GB**（`-lm none`），均在宪法 2.2 的 3 GB 之内；
  生成速度 **50–57 t/s**，高于 2.3 的 15 t/s 下限。
* 上游 CUDA 构建 + `-lv 4`：stderr 出现 `using device CUDA0 (Tesla V100-PCIE-32GB)`。
  **`-lv 4` 是能看见后端的最低详细度**（`-lv 2` 只有 410 B，看不到）。
* CPU 构建 + `-lv 4`：stderr 有 CPU 特性行，**无 CUDA 段** —— 可作判别依据。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import subprocess
import tempfile
import time
import warnings
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bonsai_office import config
from bonsai_office.model import prompt as prompt_mod
from bonsai_office.model import schema

__all__ = [
    "ModelEngineUnavailable",
    "ModelOutputInvalid",
    "UnsupportedSchemaError",
    "EngineSpec",
    "ENGINE_REGISTRY",
    "DEFAULT_ENGINE_KEY",
    "DEFAULT_N_PREDICT",
    "DEFAULT_CTX",
    "CTX_CAP",
    "ContextWindowExceeded",
    "adaptive_context",
    "count_prompt_tokens",
    "DEFAULT_REPEAT_PENALTY",
    "BackendInfo",
    "GenerationResult",
    "compile_contract_to_gbnf",
    "audit_gbnf_coverage",
    "unenforced_constraints",
    "load_contract_gbnf",
    "write_grammar_file",
    "probe_backend",
    "extract_completion",
    "generate",
    "generate_model_output",
    "generate_text",
    "read_material_texts",
    "item_to_content",
]


class ModelEngineUnavailable(RuntimeError):
    """推理引擎不可用（二进制/模型/模板缺失、进程失败、超时）。

    对应退出码 `config.EXIT_RUNTIME_ERROR`（3）。**调用方不得吞掉它去走别的路径** ——
    plan §7「推理引擎不可用 → 显式报错并退出，不静默回退」。
    """


class ModelOutputInvalid(ValueError):
    """重试一次后输出**仍然**不合契约。携带两次的真实错误，供报告与门禁记录。"""

    def __init__(self, message: str, *, attempts: list[str] | None = None) -> None:
        super().__init__(message)
        #: 每次尝试的失败原因，按顺序。用于质量报告与复盘。
        self.attempts: list[str] = list(attempts or [])


# ---------------------------------------------------------------------------
# 引擎登记表
# ---------------------------------------------------------------------------

#: 时间线噪声行：`[ Prompt: 126.0 t/s | Generation: 51.4 t/s ]`。
#:
#: `--no-show-timings` 本可关掉它（实测有效），但仍保留这条清洗规则：
#: 引擎版本变化/参数被覆盖时，多出来的噪声行不该污染 JSON。
#: **这是删除已知 UI 噪声行，不是从自由文本里抽取内容** —— 两者性质不同。
_TIMING_LINE = re.compile(r"^\[\s*Prompt:\s*[\d.]+ t/s\s*\|\s*Generation:\s*[\d.]+ t/s\s*\]$")

#: 退出横幅（引擎收尾时打印）。
_EXITING_LINE = re.compile(r"^Exiting\.\.\.$")

#: stderr 里表示「模型没加载成功」的特征串（实测于坏路径）。
_LOAD_FAILURE_MARKERS = (
    "failed to load model",
    "model loading error",
    "error loading model",
)

#: stderr 里出现即说明用了 CUDA 后端（实测）。
_CUDA_MARKER = re.compile(r"(using device CUDA\d+|CUDA : ARCHS)")
#: stderr 里出现即说明是纯 CPU 路径（实测）。
_CPU_MARKER = re.compile(r"system_info:.*(CPU :|n_threads)")

#: 回显截断阈值：引擎只回显提示词前 500 字节。
_ECHO_PREFIX_BYTES = 500
_ECHO_MARKER = b"\n> "


@dataclass(frozen=True)
class EngineSpec:
    """一个「引擎二进制 + 模型」组合的完整描述。

    设计要点：**所有路径由 `config.PROJECT_ROOT` / `config.MODELS_DIR` 组合而来**，
    不写字面绝对路径，仓库换位置时这里跟着走。
    """

    #: 登记键（供 CLI/测试按名选择）。
    key: str
    #: 引擎二进制（相对 `PROJECT_ROOT`）。
    engine_relpath: str
    #: 模型目录名（相对 `MODELS_DIR`）。仅当未设置 `model_relpath` 时使用。
    model_dirname: str = ""
    #: 模型文件名。
    model_filename: str = "model.gguf"
    #: 模型相对 `PROJECT_ROOT` 的路径（**优先于** `model_dirname`/`model_filename`）。
    #:
    #: 为什么需要它：真实生产资产在 `checkpoints/`（`.gitignore:13` 忽略），
    #: 而 `config.MODELS_DIR` 指向 `artifacts/models/` —— 用旧的
    #: `model_dirname + model_filename` 组合**永远到不了** `checkpoints/`。
    #: 与 `engine_relpath` 一样只写相对路径，由 `PROJECT_ROOT` 组合。
    model_relpath: str | None = None
    #: LoRA 适配器（相对 `PROJECT_ROOT`）；`None` = 不加载（基座）。
    lora_relpath: str | None = None
    #: 即便模型自带 chat template 也要传给模板的 kwargs（JSON 文本）。
    #:
    #: 为什么单独一个字段：`needs_chat_template=False` 只表示**不传模板文件**，
    #: 但 MiniCPM5 的内嵌模板仍需要 `enable_thinking:false` 才不吐思考链。
    #: 「有没有外部模板文件」与「模板要不要 kwargs」是两件事。
    chat_template_kwargs: str | None = None
    #: 引擎二进制期望 sha256（`None` = 不校验）。
    #: 不符时可用 `BONSAI_ALLOW_ENGINE_MISMATCH=1` 显式旁路（换构建用）。
    engine_sha256: str | None = None
    #: 模型期望 sha256（`None` = 不校验）。模型身份**不提供**旁路：
    #: 拿错模型只会让输出质量悄悄变差，必须显式失败（宪法 6.3）。
    model_sha256: str | None = None
    #: 卸载到 GPU 的层数（`llama-cli -ngl`）。CPU 路径显式 **0**，CUDA 变体 99。
    #:
    #: 为什么必须显式传：本仓库的 llama.cpp 构建 `-ngl` 默认值是 **`auto`**
    #: （`llama-cli --help` 实测，2026-10-29），不是 0 —— 在带核显/独显的
    #: 轻薄本上会「偷偷」尝试卸载，模型 1.5 GB 一旦塞进显存或触发统一内存
    #: 换页，表现是又慢又卡，而不是报错。CPU 交付路径必须钉死 0。
    n_gpu_layers: int = 0
    #: 模型 GGUF 的期望 `general.name`（`None` = 不校验）。
    model_expected_name: str | None = None
    #: 模型 GGUF 的期望 `general.file_type` 展示名（如 `Q4_K - Medium`）。
    model_expected_file_type: str | None = None
    #: 是否必须显式传 `-lm none`。
    #: Bonsai 的 PQ2_0 张量依赖 repack，在 prism 构建上必须 `-lm none`
    #: （实测该组合输出正常；不加会走 repack 路径）。
    require_load_mode_none: bool = False
    #: 是否强制施加 chat template（带内嵌模板的模型可关）。
    needs_chat_template: bool = True
    #: 说明，写清为什么这样配。
    note: str = ""

    @property
    def engine_path(self) -> Path:
        """引擎二进制路径。

        `engine_relpath` 为**绝对**路径时按绝对路径处理 —— 这是给测试用的：
        单元测试需要指向一个桩引擎（stub），而桩不可能放在仓库的
        `third_party/` 里（那是真实引擎的位置，且不入 git）。
        生产登记项一律用相对路径，见 `ENGINE_REGISTRY`。
        """
        candidate = Path(self.engine_relpath)
        return candidate if candidate.is_absolute() else config.PROJECT_ROOT / candidate

    @property
    def model_path(self) -> Path:
        """模型文件路径。

        优先 `model_relpath`（相对 `PROJECT_ROOT`，生产资产在 `checkpoints/`）；
        否则沿用 `MODELS_DIR / model_dirname / model_filename`（历史登记项与测试桩）。
        绝对路径按原样处理（测试用桩）。
        """
        if self.model_relpath:
            candidate = Path(self.model_relpath)
            return candidate if candidate.is_absolute() else config.PROJECT_ROOT / candidate
        base = Path(self.model_dirname)
        directory = base if base.is_absolute() else config.MODELS_DIR / base
        return directory / self.model_filename

    @property
    def lora_path(self) -> Path | None:
        """LoRA 适配器路径；未登记适配器时为 `None`。"""
        if not self.lora_relpath:
            return None
        candidate = Path(self.lora_relpath)
        return candidate if candidate.is_absolute() else config.PROJECT_ROOT / candidate

    def missing(self) -> list[str]:
        """返回缺失的必需文件（空列表 = 齐备）。存在性检查**不抛异常**，便于探测。"""
        absent: list[str] = []
        if not self.engine_path.is_file():
            absent.append(f"引擎 {self.engine_path}")
        if not self.model_path.is_file():
            absent.append(f"模型 {self.model_path}")
        # LoRA **不在**这里：B1 chart LoRA 是可选增强，缺失只告警不阻塞
        # （由 `verify_assets` 发 RuntimeWarning）。否则「装了基座没装 LoRA」
        # 会让所有非 chart 请求一起起不来。
        if self.needs_chat_template and not CHAT_TEMPLATE_PATH.is_file():
            absent.append(f"chat template {CHAT_TEMPLATE_PATH}")
        return absent


    def spawn_env(self, engine: Path | None = None) -> dict[str, str]:
        """引擎子进程的环境变量：`LD_LIBRARY_PATH` = 引擎二进制所在目录。

        **由 spec 自己派生，不继承调用方 shell 的既有值** —— 理由见
        `_engine_spawn_env`：`build-cpu/bin/llama-cli` 的 RUNPATH 是绝对路径，
        换安装位置后只能靠这个变量兜底；若把继承来的旧值一起带上，loader
        可能先命中别的构建的同名 `libggml*`。

        `engine` 供测试或换构建指向另一份二进制，缺省用登记的 `engine_path`。
        """
        binary = self.engine_path if engine is None else Path(engine)
        return _engine_spawn_env(binary)

#: chat template —— Ling 的 GGUF 没有内置模板，必须外部施加（见模块 docstring 规则 3）。
CHAT_TEMPLATE_PATH: Path = config.ARTIFACTS_DIR / "templates" / "ling.jinja"

#: `{"enable_thinking": false}` 让 Ling 不进入思考模式。
#: 实测：不加则 `ling.jinja` 默认 `'on'`，输出会带思考链。
CHAT_TEMPLATE_KWARGS = '{"enable_thinking":false}'

# ---------------------------------------------------------------------------
# 资产身份（R-4）：模型与引擎二进制都**不入 git**，必须校验到 sha256
# ---------------------------------------------------------------------------
#
# 为什么不能只检查「文件存在」：`checkpoints/`（`.gitignore:13`）与
# `third_party/`（`.gitignore:14`）都被忽略，用户手上可能是任何版本。
# 拿错模型的表现是「输出质量莫名变差」，而不是报错 —— 典型的 fail-open。
#
# 实测（V100，2026-10-29）：
#   checkpoints/quant/base-q4km.gguf                        1,561,314,624 B
#   checkpoints/lora_gguf/b1_chart_lora.gguf                   17,226,336 B
#   third_party/llama.cpp-upstream/build-cpu/bin/llama-cli      1,287,896 B
MINICPM5_MODEL_SHA256 = "8b9051d22e3b68e522711fc8ef0e276c871479a33fdcc568db336f5213ca92e6"
MINICPM5_MODEL_NAME = "MiniCPM5 2B"
MINICPM5_MODEL_FILE_TYPE = "Q4_K - Medium"
MINICPM5_ENGINE_SHA256_CPU = "56161ff1770e7f53b8a6cce5c5d607c6eb57bf530f6ebf898236d07baa593fdb"
MINICPM5_ENGINE_SHA256_CUDA = "840a9b564bfc6f2802ee8d0a0b281492f56d82d98f37bcd2b73fe6a406dcf082"

#: 引擎换构建时的**显式**旁路（模型身份不提供旁路）。
ENGINE_MISMATCH_BYPASS_ENV = "BONSAI_ALLOW_ENGINE_MISMATCH"

#: sha256 缓存：`(路径, 大小, mtime_ns) -> 摘要`。模型 1.5 GB，重复算会拖慢每次生成。
_SHA256_CACHE: dict[tuple[str, int, int], str] = {}

#: GGUF 元数据类型 → 字节数；8=STRING、9=ARRAY 单独处理。
_GGUF_TYPE_SIZES: dict[int, int] = {
    0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8,
}
_GGUF_TYPE_FORMATS: dict[int, str] = {
    0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?",
    10: "<Q", 11: "<q", 12: "<d",
}

#: `general.file_type`（GGUF 枚举）→ llama.cpp 的展示名。
_GGUF_FILE_TYPE_NAMES: dict[int, str] = {
    0: "all F32",
    1: "F16",
    2: "Q4_0",
    3: "Q4_1",
    7: "Q8_0",
    8: "Q5_0",
    9: "Q5_1",
    10: "Q2_K - Medium",
    11: "Q3_K - Small",
    12: "Q3_K - Medium",
    13: "Q3_K - Large",
    14: "Q4_K - Small",
    15: "Q4_K - Medium",
    16: "Q5_K - Small",
    17: "Q5_K - Medium",
    18: "Q6_K",
    32: "BF16",
}

#: 引擎/模型登记表。
#:
#: ⚠️ **此处应迁往 `config.py`**：`config.py` 的定位是「阈值的唯一来源」，
#: 而「哪个引擎、哪个模型」同属部署配置。本任务写入范围不允许改 `config.py`，
#: 故暂放此处，已在任务报告中作为「契约/范围冲突」上报，不静默绕过。
ENGINE_REGISTRY: dict[str, EngineSpec] = {
    # ⚠️ 2026-10-29 deprecated：下面三项（Ling ×2 / Bonsai ×1）指向
    #    2026-10-23 已删除的资产（`artifacts/models/MANIFEST.md` 登记），
    #    只为历史对照与回滚保留，**不再是默认**。生产默认见下方 MiniCPM5 条目。
    # 历史主选：Ling-3.0-tiny IQ2_M + 上游 CPU 构建。
    # 依据 reports/quality/model-comparison.md：无缺陷 8/10（Bonsai 6/10）、
    # 56.2 t/s（Bonsai 26.1）、重复率 0.023（Bonsai 0.057）—— 三项全胜。
    "ling-iq2m-cpu": EngineSpec(
        key="ling-iq2m-cpu",
        engine_relpath="third_party/llama.cpp-upstream/build-cpu/bin/llama-cli",
        model_dirname="ling-3.0-tiny-iq2m-v0",
        needs_chat_template=True,
        note="主选。IQ2_M 满足宪法 2b.2（非 IQ2_XXS）；实测常驻 2.84 GB < 3 GB，"
        "速度 50–57 t/s > 15 t/s。GGUF 无内置 chat template，必须外部施加。",
    ),
    # 备选：Bonsai PQ2_0 + prism 构建，必须 `-lm none`。
    # IQ2_M 之下的第二选（宪法 2b.2 允许的更低比特方案）。
    "bonsai-pq2-prism-cpu": EngineSpec(
        key="bonsai-pq2-prism-cpu",
        engine_relpath="third_party/llama.cpp-prism/build-cpu/bin/llama-cli",
        model_dirname="ternary-bonsai-8b-q2_0_g128-v0",
        require_load_mode_none=True,
        needs_chat_template=True,
        note="备选。prism 构建支持 -lm/--load-mode；实测 PQ2_0 需 -lm none 才正常。"
        "无 CUDA 构建，故只能 CPU。",
    ),
    # CUDA 构建。**宪法 2b.5 要求确认 GPU 后端**：本机有 V100-PCIE-32GB 且空闲，
    # 就必须把 GPU 路径跑通并留下实测证据（不能只在 CPU 上跑完就宣布完成）。
    # 与主选同模型同量化，只有构建不同 —— 便于把「后端」这一个变量单独对比。
    "ling-iq2m-cuda": EngineSpec(
        key="ling-iq2m-cuda",
        engine_relpath="third_party/llama.cpp-upstream/build-cuda/bin/llama-cli",
        model_dirname="ling-3.0-tiny-iq2m-v0",
        needs_chat_template=True,
        note="GPU 路径（宪法 2b.5）。与主选同模型同量化，仅构建不同。"
        "实测 stderr 出现 `using device CUDA0 (Tesla V100-PCIE-32GB)`。"
        "注意：目标机器可能无 GPU —— 故 GPU 是**验证路径**，CPU 仍是保底交付路径。",
    ),
    # ======================================================================
    # ★2026-10-29 R-4 修复：真实生产组合（用户硬约束：只能用 MiniCPM5 2B）。
    #
    # 资产实测（V100）：`checkpoints/quant/base-q4km.gguf` = 1,561,314,624 B
    # / sha256 `8b9051d2…92e6`，Q4_K_M，general.name = `MiniCPM5 2B`，
    # n_params 2,516,756,480，**自带内嵌 chat template**（/props 实测）。
    # `checkpoints/lora_gguf/b1_chart_lora.gguf` = 17,226,336 B / `0184379f…105d`。
    #
    # 为什么用 `model_relpath` 而不是 `model_dirname`：`checkpoints/` 被
    # `.gitignore:13` 忽略、不在 `config.MODELS_DIR`（= `artifacts/models/`）下。
    # ======================================================================
    "minicpm5-2b-q4km-cuda": EngineSpec(
        key="minicpm5-2b-q4km-cuda",
        engine_relpath="third_party/llama.cpp-upstream/build-cuda/bin/llama-cli",
        model_relpath="checkpoints/quant/base-q4km.gguf",
        engine_sha256=MINICPM5_ENGINE_SHA256_CUDA,
        model_sha256=MINICPM5_MODEL_SHA256,
        model_expected_name=MINICPM5_MODEL_NAME,
        model_expected_file_type=MINICPM5_MODEL_FILE_TYPE,
        n_gpu_layers=99,
        needs_chat_template=False,
        chat_template_kwargs=CHAT_TEMPLATE_KWARGS,
        note="MiniCPM5 2B Q4_K_M + CUDA 构建。实测 Prompt 208.0 t/s / Generation 123.9 t/s。"
        "内嵌 chat template（content-only），不传 --chat-template-file，只传 kwargs 关思考链。"
        "注意：该目录的 llama-cli 无 rpath，必须由 _engine_env 注入 LD_LIBRARY_PATH。",
    ),
    "minicpm5-2b-q4km-cuda-chart": EngineSpec(
        key="minicpm5-2b-q4km-cuda-chart",
        engine_relpath="third_party/llama.cpp-upstream/build-cuda/bin/llama-cli",
        model_relpath="checkpoints/quant/base-q4km.gguf",
        engine_sha256=MINICPM5_ENGINE_SHA256_CUDA,
        model_sha256=MINICPM5_MODEL_SHA256,
        model_expected_name=MINICPM5_MODEL_NAME,
        model_expected_file_type=MINICPM5_MODEL_FILE_TYPE,
        n_gpu_layers=99,
        lora_relpath="checkpoints/lora_gguf/b1_chart_lora.gguf",
        needs_chat_template=False,
        chat_template_kwargs=CHAT_TEMPLATE_KWARGS,
        note="同 minicpm5-2b-q4km-cuda + B1 chart LoRA。"
        "仅 chart 类请求应选它（resident.ROUTER 实测：docx/pptx/xlsx 用 B1 明显更差）。",
    ),
    "minicpm5-2b-q4km-cpu": EngineSpec(
        key="minicpm5-2b-q4km-cpu",
        engine_relpath="third_party/llama.cpp-upstream/build-cpu/bin/llama-cli",
        model_relpath="checkpoints/quant/base-q4km.gguf",
        engine_sha256=MINICPM5_ENGINE_SHA256_CPU,
        model_sha256=MINICPM5_MODEL_SHA256,
        model_expected_name=MINICPM5_MODEL_NAME,
        model_expected_file_type=MINICPM5_MODEL_FILE_TYPE,
        n_gpu_layers=0,
        needs_chat_template=False,
        chat_template_kwargs=CHAT_TEMPLATE_KWARGS,
        note="MiniCPM5 2B Q4_K_M + CPU 构建（保底路径：目标机型无可用 GPU）。",
    ),
    "minicpm5-2b-q4km-cpu-chart": EngineSpec(
        key="minicpm5-2b-q4km-cpu-chart",
        engine_relpath="third_party/llama.cpp-upstream/build-cpu/bin/llama-cli",
        model_relpath="checkpoints/quant/base-q4km.gguf",
        engine_sha256=MINICPM5_ENGINE_SHA256_CPU,
        model_sha256=MINICPM5_MODEL_SHA256,
        model_expected_name=MINICPM5_MODEL_NAME,
        model_expected_file_type=MINICPM5_MODEL_FILE_TYPE,
        n_gpu_layers=0,
        lora_relpath="checkpoints/lora_gguf/b1_chart_lora.gguf",
        needs_chat_template=False,
        chat_template_kwargs=CHAT_TEMPLATE_KWARGS,
        note="MiniCPM5 2B Q4_K_M + CPU 构建 + B1 chart LoRA（仅 chart 用）。",
    ),
}

#: 默认引擎键。
#:
#: 选 **CPU 变体**而不是 CUDA：README 的产品定位是「轻薄本、离线、CPU 可跑」，
#: 目标机型没有可用 GPU —— 默认成 CUDA 会在目标机上直接起不来。
#: 有 GPU 的机器显式选 `minicpm5-2b-q4km-cuda`。
DEFAULT_ENGINE_KEY = "minicpm5-2b-q4km-cpu"


def default_engine_key_for(kind: str | None) -> str:
    """按**产物类型**选默认引擎键（P1-B / spec D-9）。

    ## 为什么需要它（真实接线缺陷）

    两个带 B1 chart LoRA 的登记项（`minicpm5-2b-q4km-cpu-chart` /
    `minicpm5-2b-q4km-cuda-chart`）此前**没有任何调用方会选中**：
    `_resolve_spec(None)` 恒取 `DEFAULT_ENGINE_KEY`（基础键），于是
    chart / docx / pptx / xlsx 四类全部 `lora=None` —— B1 chart LoRA 的收益
    在新 CLI 入口结构性归零（第三方独立审查 2026-10-30 实测复现）。

    ## 规则（刻意保守：不猜、不回退）

    * 基础键 = 环境变量 `BONSAI_ENGINE_KEY`，未设/空串则 `DEFAULT_ENGINE_KEY`；
    * **仅** `kind == "chart"`、基础键**没有** `-chart` 后缀、且
      `基础键 + "-chart"` 在 `ENGINE_REGISTRY` 中已登记时，返回带后缀键；
    * 其它情况原样返回基础键 —— 基础键未登记时由 `_resolve_spec` 显式报错
      （宪法 6.3：不静默回退到别的引擎）。

    ## `BONSAI_ENGINE_KEY` = 显式后端开关

    评测/开发想让**同一条产品链路**跑 CUDA，设
    `BONSAI_ENGINE_KEY=minicpm5-2b-q4km-cuda` 即可（chart 会自动拿到
    `minicpm5-2b-q4km-cuda-chart`）；**交付默认仍是 CPU**
    （目标机型无可用 GPU）。显式传 `spec=` 的调用方优先级最高 ——
    本函数只补默认值，不覆盖显式选择。
    """
    base = os.environ.get("BONSAI_ENGINE_KEY") or DEFAULT_ENGINE_KEY
    if kind == "chart" and not base.endswith("-chart"):
        candidate = f"{base}-chart"
        if candidate in ENGINE_REGISTRY:
            return candidate
    return base


# ---------------------------------------------------------------------------
# 约束解码：把契约编译成 GBNF（task-8 的核心修复）
# ---------------------------------------------------------------------------
#
# ## 为什么提示词写对了结构，模型还是写错
#
# 实测（12 条真实中文请求 × 真实引擎 × Ling-3.0-tiny IQ2_M，`request_context` 整句）：
#
# | 方案 | 通过契约校验 |
# |---|---|
# | 纯提示词（含完整 JSON 骨架示例） | **0 / 12** |
# | 加 GBNF 约束解码 | **7 / 12** |
# | 加 GBNF + `--repeat-penalty 1.05` | **11 / 12** |
#
# 关键事实：**提示词里本来就有完整 JSON 结构示例，模型照样写坏结构**
# （`blocks` 写成 `items` 的平级兄弟、缺闭合括号）。这不是「提示词没写清楚」，
# 是 2B 模型在长输出上的**格式服从能力不足**。故修复方向是
# **在解码层保证结构**（约束解码），而不是继续加提示词文字 ——
# 后者实测反而有害：A/B 对照显示，仅仅是**增加提示词长度**
# （等长中性填充也复现）就会让输出从 3/3 可解析跌到 0/3。
#
# ## 为什么自己编译 GBNF，而不是用引擎自带的 `-j`/`-jf`
#
# 引擎（build 0.6.0-dev）有 `-j` / `-jf`（JSON schema 直填），但实测**是坏的**：
# 连 `{"type":"object"}` 这种最简 schema 都报
# `common_sampler_init: error initializing grammar sampler` +
# `Failed to initialize samplers: std::exception`。
# `--grammar-file` 则正常（简繁语法均实测可用）。故必须自行编译。
#
# ## 本机实测得到的三条 GBNF 硬约束（踩过的坑）
#
# 1. **规则名只允许 `[A-Za-z0-9-]`，下划线非法** → 引擎报
#    `expecting newline or end at ...` 且 **rc=-6** 崩溃。
#    故规则名统一为「字母前缀 + 自增序号」，绝不嵌入属性名。
# 2. **分隔符必须是字面量，不能依赖 `space`**：`space` 含空产生式
#    （我生成的是 `space ::= | " " | ...`），写成松散连接时实测产出
#    `"a" "b"`（缺逗号）这种**非法 JSON**。故一律显式写 `","`。
# 3. **规则名必须全局唯一**：早期版本用固定 `t0/t1/...` 命名「可选字段尾链」，
#    多个对象重复定义同名规则，解析器只认其中一份 —— 结果 `ParagraphBlock`
#    的可选尾继承成了**根对象**的 `notes` 字段，产出
#    `{"type":"paragraph",...,"notes":""}` 被契约以 `extra_forbidden` 拒掉。
#    这是**静默放宽约束**，故 `_gbnf_compile` 里有重名断言。
#
# ## 可选字段为什么不能简单用 `?`
#
# `?` 会变成「按声明顺序、全部出现」，**诱使模型凭空编造**
# `source_refs`/`caption`/`speaker_notes`（宪法 3.x 禁止编造）。
# 故用「按声明顺序、取任意子集、不重复」的链式规则。不允许「任意顺序」是因为
# 那会产生**重复键**，而 `json.loads` 静默取最后一个 —— 属静默修补（宪法 6.3）。


class UnsupportedSchemaError(ValueError):
    """契约里出现了 GBNF 编译器不认识的构造。

    **刻意显式报错，不静默跳过**：静默跳过会让生成的语法**比契约更宽**，
    于是「约束解码」变成假保证 —— 输出看着合语法，实际不合契约。
    """


#: 编译器**真正**会翻译成语法的关键字（其余约束性关键字一律视为「未表达」）。
#:
#: 为什么需要这张表：`compile` 只按 `type`/`const`/`enum`/`oneOf` 分支，
#: 落在分支外的关键字会被**无声忽略** —— 语法于是比契约宽。
#: 这正是本项目反复踩的「装置静默放宽」缺陷（`errors="replace"` 把字节问题
#: 伪装成结构问题是同一家族）。
_GBNF_COMPILED_KEYWORDS: frozenset[str] = frozenset({
    "type", "const", "enum", "properties", "required", "additionalProperties",
    "items", "minItems", "maxItems", "minLength", "minimum", "maximum", "oneOf", "$ref", "$defs",
    # §14.20.1（S1，2026-10-16）：槽位白名单专用构造 —— 编译器为它生成
    # 「自由文本 + 白名单槽位」的防御式文法（wordchar 原理，标尺
    # /data/tmp/eval-curator/s1-grammar/defensive-vF.gbnf）。进这张表意味着
    # audit 报它 compiled_in，而 _string_body 真的会表达它 —— 两句都必须真。
    "x-slot-text",
})

#: **纯注释性**关键字：不影响取值集合，忽略它们是安全的。
_GBNF_ANNOTATION_KEYWORDS: frozenset[str] = frozenset({
    "$schema", "$id", "title", "description", "default", "examples", "$comment",
})

#: 已知**未被语法表达**、由 `schema.py` 兜底的约束关键字。
#:
#: 这些是**跨字段的条件约束**（`allOf`/`if`/`then`/`not`/`anyOf` 组合），
#: 编译成 GBNF 需要「按某个字段的取值枚举允许的字段子集」，属另一量级的工作。
#: 当前契约里它们只出现在 `SlideBlock`（禁止 cover/section/closing 带表格图表、
#: 禁止同页既有表格又有图表）。
#:
#: ⚠️ **这不是「已处理」，是「已知未表达」** —— 故有
#: `test_gbnf_unenforced_constraints_are_locked` 把这份清单锁死：
#: 契约一旦新增此类关键字，测试立刻变红，必须由人判断是「实现它」还是「接受兜底」。
_GBNF_KNOWN_UNENFORCED: frozenset[str] = frozenset({"allOf", "anyOf", "if", "then", "not"})


def _reachable_keywords(contract: dict[str, Any]) -> set[str]:
    """★R-128：契约里**真正会被编译器遍历到**的关键字集合。

    ## 为什么需要它（缺陷：审计与编译器走**不同的遍历范围**）

    编译器的入口是根，**只在遇到 `$ref` 时才下钻 `$defs`**（`_GbnfCompiler._resolve`）。
    而旧审计的 `walk` 对 `$defs` 的**每一个值**都下钻 ⇒ 判据实质是
    「关键字在契约**文本**里出现过」，而不是「它**进了语法**」。

    **实测**（真实契约）：往 `$defs` 加一个**没人 `$ref`** 的条目
    ⇒ 编译出的 GBNF **字节完全相同**（12,728 字符），
    但旧审计仍报 `enum`/`minItems`/`oneOf` 为 `enforced` —— **假 enforced**（R-52 / R-116 同族）。

    ## ★必须做 `$ref` **传递闭包**，不能只算一层

    实测：`A →$ref→ B →$ref→ C` 时，**C 独有的值确实出现在 GBNF 里**。
    ⇒ 只统计"被根**直接** `$ref` 到的条目"会把 `B`/`C` 误判成孤儿。
    ⚠️ **Lead 第一遍扫描就是在这里算错的**（把 `$defs` **内部**的互相引用也算"指向"，
    得到 11 个孤儿；按"从根出发 + 传递闭包"正确结果是 **0**）。
    ⇒ 判据的**起点必须是根**，且 `$defs` 条目的键本身**不算**"被引用"。

    ## 三个实现要点

    1. **起点是根**：`walk` 从 `contract` 去掉 `$defs` 之后的形态开始。
    2. **`stack` 防环**：自引用/互引用会让朴素递归无限展开。
    3. **顶层 `$defs` 本身算"被遍历到"**（编译器确实读了它），
       **但它的条目不算** —— 这个区分正是修复点。
    """
    defs = contract.get("$defs")
    defs = defs if isinstance(defs, dict) else {}

    seen: set[str] = set()

    def walk(node: Any, stack: frozenset[str]) -> None:
        if isinstance(node, dict):
            if "$ref" in node:
                seen.add("$ref")
                ref = node["$ref"]
                key = ref.rsplit("/", 1)[-1] if isinstance(ref, str) else None
                # ★传递闭包：沿着 $ref 链继续走（防环用 stack）
                if key is not None and key in defs and key not in stack:
                    walk(defs[key], stack | {key})
            for key, value in node.items():
                if key == "$defs":
                    # ★顶层 $defs：只声明它存在，**不遍历其条目**（孤儿不算）
                    seen.add(key)
                    continue
                if key in ("properties", "patternProperties") and isinstance(value, dict):
                    seen.add(key)
                    for sub in value.values():  # 键是字段名，跳过；值是子 schema
                        walk(sub, stack)
                else:
                    seen.add(key)
                    walk(value, stack)
        elif isinstance(node, list):
            for item in node:
                walk(item, stack)

    walk({k: v for k, v in contract.items() if k != "$defs"}, frozenset())
    if defs:
        seen.add("$defs")
    return seen


def audit_gbnf_coverage(contract: dict[str, Any]) -> dict[str, list[str]]:
    """审计契约里哪些约束关键字**没有**被编译进语法。

    ## ★★`compiled_in` 的语义边界（**务必读完再引用这个字段**）

    **`compiled_in` 只保证「该关键字出现在编译器会遍历到的子树里」，
    不保证「它真的被表达进了语法」。** 两件事，别混。

    * 本字段回答的是：**这段契约被编译了吗**（可达性）
    * 它**不**回答：**这段契约被完整表达了吗**（表达完整性）

    后者是 **R-116** 的领域：编译器**看到了**关键字却**静默丢弃**它 ——
    `minimum`/`maximum` 曾经就在 `_GBNF_COMPILED_KEYWORDS` 里、却被
    `_integer_body` 的一个兜底分支默默不表达（见 `_range_inexpressible`）。
    ⇒ **那种缺陷本字段查不出来**，靠的是逐关键字的表达测试（R-116）。

    ## ★改名历史（R-79：为什么叫 `compiled_in` 而不是 `enforced`）

    旧名 `enforced` **承诺了它给不出的东西** —— 实测：往 `$defs` 加一个
    **没人 `$ref`** 的条目，GBNF **字节完全相同**，而旧审计仍报 `enforced`。
    **词太强是这类缺陷的温床**（读者会照着字段名做判断，而不是读实现）。
    ⇒ 改名为 `compiled_in`：**它只声称"进了编译范围"，不声称"被强制"**。
    ⚠️ 旧名 `enforced` 作为**别名保留**（见下方返回值），以免既有调用方静默失效。

    Args:
        contract: 契约（JSON Schema dict）。

    Returns:
        `{"compiled_in": [...], "unenforced": [...], "unknown": [...], "enforced": [...]}`
        （均为去重排序后的关键字名）。
        * `compiled_in`：**可达**且编译器会翻译的关键字（★见上面的语义边界）
        * `enforced`：`compiled_in` 的**旧名别名**，**仅为向后兼容**，新代码请用 `compiled_in`
        * `unknown`：既不在已表达集、也不是注释、也不在已知未表达集里的关键字 ——
          出现即说明契约引入了编译器没见过的构造，需要人判断，不应沉默放过。
    """
    # ★R-128：走**可达性闭包**（与编译器的遍历范围一致），而不是全文遍历。
    # 旧实现 `walk(contract)` 会把 `$defs` 里**从未被 $ref** 的条目也收进来
    # ⇒ 那些条目的关键字被报成「已表达」，而它们**根本没进语法**。
    seen = _reachable_keywords(contract)
    compiled_in = sorted(seen & _GBNF_COMPILED_KEYWORDS)
    return {
        "compiled_in": compiled_in,
        # ⚠️ 向后兼容别名 —— 语义**弱于**名字所暗示的（见 docstring 的语义边界）
        "enforced": compiled_in,
        "unenforced": sorted(seen & _GBNF_KNOWN_UNENFORCED),
        "unknown": sorted(
            seen - _GBNF_COMPILED_KEYWORDS - _GBNF_ANNOTATION_KEYWORDS - _GBNF_KNOWN_UNENFORCED
        ),
    }


def unenforced_constraints(contract: dict[str, Any]) -> list[str]:
    """返回**未进语法**的约束关键字（= 语法比契约宽的那些点）。"""
    return audit_gbnf_coverage(contract)["unenforced"]


#: JSON 允许的空白。**注意它能匹配空串** —— 所以绝不能当分隔符（见上文第 2 条）。
_GBNF_SPACE = 'space ::= | " " | "\\n"{1,2} [ \\t]{0,20}'
#: JSON 字符串里的合法字符（含转义形式）。
_GBNF_CHAR = 'char ::= [^"\\\\\\x7F\\x00-\\x1F] | [\\\\] (["\\\\bfnrt] | "u" [0-9a-fA-F]{4})'


class _GbnfCompiler:
    """把 JSON Schema 递归编译成 GBNF 规则。"""

    def __init__(self, root: dict[str, Any], slot_ids: list[str] | None = None) -> None:
        self._root = root
        self._defs: dict[str, Any] = root.get("$defs", {})
        self._rules: list[tuple[str, str]] = []
        self._counter = 0
        # §14.20.1（S1）：本次请求的真实数字表 id（强档枚举来源）。
        # 空表/未传 ⇒ None ⇒ x-slot-text 退化为纯自由文本（R-55 无表档）。
        self._slot_ids = sorted(set(slot_ids or []))

    def _new(self, prefix: str) -> str:
        """生成**全局唯一**且**只含合法字符**的规则名（见模块注释第 1、3 条）。"""
        self._counter += 1
        return f"{prefix}{self._counter}"

    def _emit(self, name: str, body: str) -> str:
        self._rules.append((name, body))
        return name

    @staticmethod
    def _literal(value: Any) -> str:
        """把 Python 值渲染成 GBNF 里的引号字面量（双层 `json.dumps`）。"""
        return json.dumps(json.dumps(value, ensure_ascii=False), ensure_ascii=False)

    def _resolve(self, node: dict[str, Any]) -> dict[str, Any]:
        if "$ref" in node:
            ref = node["$ref"]
            key = ref.rsplit("/", 1)[-1]
            if key not in self._defs:
                raise UnsupportedSchemaError(f"$ref 指向未定义的 $defs 条目：{ref}")
            return self._defs[key]
        return node

    def compile(self, node: dict[str, Any]) -> str:
        node = self._resolve(node)
        if "const" in node:
            return self._emit(self._new("c"), self._literal(node["const"]))
        if "enum" in node:
            alts = " | ".join(self._literal(v) for v in node["enum"])
            return self._emit(self._new("e"), alts)
        kind = node.get("type")
        if kind == "string":
            if "x-slot-text" in node:
                # §14.20.1（S1）：该节点声明了槽位白名单 —— 按本次的真实
                # id 枚举生成防御式文法。id 清单由 compile() 的调用方
                # （compile_contract_to_gbnf）按次传入。
                return self._emit(self._new("s"), self._slot_text_body(self, node, self._slot_ids))
            return self._emit(self._new("s"), self._string_body(node))
        if kind == "integer":
            return self._emit(self._new("i"), self._integer_body(node))
        if kind == "number":
            return self._emit(self._new("n"), self._number_body(node))
        if kind == "boolean":
            return self._emit(self._new("b"), '"true" | "false"')
        if kind == "array":
            return self._emit(self._new("a"), self._array_body(node))
        if "oneOf" in node:
            alts = [self.compile(sub) for sub in node["oneOf"]]
            return self._emit(self._new("o"), " | ".join(alts))
        if kind == "object":
            return self._emit(self._new("u"), self._object_body(node))
        raise UnsupportedSchemaError(
            "不支持的契约构造（不静默跳过 —— 那会让语法比契约更宽，"
            f"约束解码就成了假保证）：{json.dumps(node, ensure_ascii=False)[:160]}"
        )

    @staticmethod
    def _range_inexpressible(keyword: str, node: dict[str, Any], why: str) -> "UnsupportedSchemaError":
        """构造「范围约束无法精确表达」的显式失败。

        ★R-116：`minimum` / `maximum` / `minLength` **在
        `_GBNF_COMPILED_KEYWORDS` 里**（故 `audit_gbnf_coverage` 报它们 `enforced`），
        但 `_integer_body` 原来有一个**静默丢弃**的兜底分支：

            return '"-"? [0-9]+'      # ← 范围不在这条能展开的窗口里就【默默不表达】

        于是 `{"type":"integer","minimum":10,"maximum":20}` 编译成 `"-"? [0-9]+`，
        **接受 -999999**，而审计报告说 `minimum`/`maximum` 是 `enforced`。
        ⇒ 这是本项目最忌讳的一类缺陷：**观测装置（审计）与被测对象（语法）说了同一句假话**。

        与 `UnsupportedSchemaError` 的既有语义一致：**不静默跳过**。
        表达不了就显式拒绝，让 `enforced` 清单**按构造成真**。
        """
        return UnsupportedSchemaError(
            f"契约里的 {keyword} 无法精确表达成 GBNF：{why}"
            f"（节点：{json.dumps(node, ensure_ascii=False)[:160]}）。"
            "按 fail-closed 拒绝编译 —— 静默丢掉范围会让语法比契约宽，"
            "而审计仍会报它 enforced，于是「结构由解码层保证」成了假保证（R-116）。"
        )

    # ---- §14.20.1（S1）：`x-slot-text` —— 自由文本中的槽位白名单 -------------
    #
    # 为什么需要它：契约字符串字段（如 ParagraphBlock.text）原本编译成 `char*`，
    # 槽位标记 `{calc:sum(n1,n2)}` 在语法层**完全合法** ⇒ 约束解码拦不住它，
    # 只能等生成后的 `check_slots` 兜底 —— 这是「劝阻」而非「不可能」。
    #
    # 本构造把它变成**生成时拦截**：编译器生成「自由文本 + 白名单槽位」的
    # 防御式文法，非法形态（写值 `{num:494}` / op 越界 / 括号不配平）在
    # **解码阶段**就无法产生。
    #
    # 三条原理（每条对应一次实测返工，证据链见 plan §14.20.5 与
    # /data/tmp/eval-curator/s1-grammar/README.md）：
    #   原理1 wordchar：abort 分支只能以**词字符**收尾 —— 锚到契约
    #          `_SLOT_MARKER_START_RE` 的 `\b` 语义。关键字后跟词字符
    #          （如 `{number}`）是散文，契约不检查 ⇒ 文法也必须放行；
    #          关键字后跟非词字符 ⇒ 契约必检查 ⇒ 文法必须在白名单里给出
    #          合法形态，否则整串 reject。**不能写成字面排除**（那样
    #          `{   num  _x}` 的 `_` 会被 abort 消费掉 ⇒ 白名单被绕过，
    #          全量语料实测 120/1307 破，R-145）。
    #   原理2 白名单**小写字面量**：与契约 `parse_slot` 完全一致（大小写
    #          敏感）。大写族（{NUM:...}）由 abort 排除得更宽 —— 分工是
    #          "白名单 = 契约认的；abort = 排除得更宽"。
    #   原理3 否定类必须**同时排除空白**：`sp` 可匹配零宽 ⇒ 若否定类
    #          允许空格，abort 会消费掉空格而被绕过 ⇒ `{ num:494}` 被
    #          accept（实测踩 3 次的坑）。
    #
    # 宽度契约（裁定 A，2026-10-16）：与 `schema.SLOT_TEXT_RE` 同宽 ——
    # `{` 后、关键字后、`:` 前后均容忍空白，否则"结构上不可能"的承诺
    # 会被空格变体漏到下游守卫层兜底。
    #
    # ★JSON 合法性（R-153，run6 实测 P0 回退，2026-10-16）：旧文法 `char` 是一个
    # **析取**——排除非法（`"` `\` 控制字符 `\x7F` `\x00-\x1F`）+ 显式允许合法转义
    # （`[\\] (["\\bfnrt] | "u" [0-9a-fA-F]{4})`）。初版 slot-free 只排除 `{`，
    # **两半都丢了** ⇒ 裸 `"` 被当正文吞进 ⇒ JSON 字符串提前闭合 ⇒ 产出非法 JSON
    # （真实引擎复现：run6 3 条 "Expecting property name"，run5 同三条 JSON 合法）。
    # 修法 = 复用 char 的完整析取，只额外排除 `{`，抽成共享规则 **slot-char**：
    # slot-free（串中）与 slotfree1（串首）都引用它——两处各写一份正是本缺陷根因
    # （R-142）。**两半都必须在**：丢前件 = ⑤破（裸引号放行），丢后件 = ⑤b破
    # （合法转义写不出）。
    _SLOT_CHAR = (
        '[^{"\\\\\\x7F\\x00-\\x1F]'
        ' | [\\\\] (["\\\\bfnrt] | "u" [0-9a-fA-F]{4})'
    )
    _SLOT_FREE = '( slot-char | slot-abort )*'
    _SLOT_ABORT = (
        '"{" slot-sp slot-notkey'
        ' | "{" slot-sp "}"'
        ' | "{" slot-sp [nN] slot-notu'
        ' | "{" slot-sp [nN][uU] slot-notm'
        ' | "{" slot-sp [cC] slot-nota'
        ' | "{" slot-sp [cC][aA] slot-notl'
        ' | "{" slot-sp [nN][uU][mM] slot-w'
        ' | "{" slot-sp [cC][aA][lL][cC] slot-w'
    )
    _SLOT_HELPERS = [
        # ★R-158 通道③（orch-smith，run7 实测 1 案 Invalid control character）：
        #   slot-sp 只留**空格** —— JSON 串内唯一合法的空白就是空格，裸 TAB/LF/CR
        #   一律 Invalid control character。修前 `{\tnum:n1\t}`（契约 parse_slot
        #   认合法！）会被文法引导着生成非法 JSON —— 三条通道里唯一"契约与 JSON
        #   语法直接冲突"的一条。提示词示范实测 0 处 TAB/CR（orch-smith 扫
        #   prompt.py/schema.py/numbers.py），收紧不与教学冲突。
        '[ ]*',
        # 原理3：全部否定类必须排除空白；notKeyStart 另须排除 } 与 "
        # （否则 abort 会吃掉字符串/对象的收尾引号，破坏 JSON 结构）。
        # ★R-158（orch-smith，run7 实测 1 例 Invalid control character）：
        #   abort 否定类还必须排除 `\`、`\x7F` 与 `\x00-\x1F` —— 否则
        #   `{`+危险字符 走 abort 分支时把裸控制字符/反斜杠当散文吃掉，
        #   产出非法 JSON（与 R-153 同根因的第二条通道：R-153 堵了
        #   slot-char 的串中/串首通道，abort 族是另一条）。"{"+控制字符
        #   实测 29 个全部 accept。斥集与 slot-char 保持一致（R-142：
        #   不抽共享是本类缺陷反复的根因；此处因否定类各自还须排除
        #   关键字首字母，无法直接引用 slot-char，但排斥集部分逐字相同）。
        '[^nNcC{}"\\\\\\x7F\\x00-\\x1F \\t\\n\\r]',
        '[^uU"\\\\\\x7F\\x00-\\x1F \\t\\n\\r]',
        '[^mM"\\\\\\x7F\\x00-\\x1F \\t\\n\\r]',
        '[^aA"\\\\\\x7F\\x00-\\x1F \\t\\n\\r]',
        '[^lL"\\\\\\x7F\\x00-\\x1F \\t\\n\\r]',
        # 原理1：词字符 —— 关键字 + 词字符 = 散文（契约的 \\b 边界之外）
        '[A-Za-z0-9_]',
    ]

    @classmethod
    def _slot_text_body(cls, self: "_GbnfCompiler", node: dict[str, Any], slot_ids: list[str]) -> str:
        """生成「自由文本 + 白名单槽位」规则体（node 为携带 x-slot-text 的字符串节点）。

        Args:
            node: 契约节点（其 minLength 照旧支持 0/1 两档）。
            slot_ids: 该次请求的**真实**数字表 id（强档枚举来源）。
                      空表 ⇒ 不注入任何白名单 ⇒ 退化为纯自由文本（R-55：
                      无表是合法旧路径，不得因无表让文法生成不出任何文本）。
        """
        min_len = node.get("minLength", 0)
        if min_len not in (0, 1):
            raise _GbnfCompiler._range_inexpressible(
                "x-slot-text minLength", node, f"minLength={min_len}；只支持 0/1 两档"
            )
        # ★固定规则名：abort/sp/否定类是**语义固定的共享构造**（与具体 id 无关），
        # 多个 x-slot-text 字段共用同一套 —— 既省规则数，又保证"排除族"只有一份
        # 定义（R-50：同一判据不写两份）。固定名不会与 _new("slotfree") 系列冲突
        # （那些是每字段唯一的白名单枚举）。
        if "slot-free" not in {n for n, _ in self._rules}:
            self._emit("slot-char", cls._SLOT_CHAR)
            self._emit("slot-free", cls._SLOT_FREE)
            self._emit("slot-abort", cls._SLOT_ABORT)
            helper_names = ["slot-sp", "slot-notkey", "slot-notu",
                            "slot-notm", "slot-nota", "slot-notl", "slot-w"]
            for name, body in zip(helper_names, cls._SLOT_HELPERS):
                self._emit(name, body)
        free = "slot-free"

        if slot_ids:
            # num 槽：{ sp num sp : sp <id> sp } —— 每个 id 一条（强档）
            # ★单层 json.dumps（缺陷 A，orch-smith 实测定位）：槽位 id 在
            # `{num:n1}` 原文里是**裸 id**，GBNF 需要 `"n1"`（一层引号）。
            # `_literal()` 的双层 dumps 是给 const/enum 的（JSON 值本身
            # 带引号 ⇒ `"\"docx\""`）——这里照搬就变成匹配字面 `"n1"`，
            # 全部合法槽位被拒（表内 12/12 误拒的根因）。
            num_alts = [
                '"{" slot-sp "num" slot-sp ":" slot-sp '
                + json.dumps(sid, ensure_ascii=False)
                + ' slot-sp "}"'
                for sid in slot_ids
            ]
            num_ref = self._emit(self._new("slotnum"), " | ".join(num_alts))
            # calc 槽：op 白名单 + 括号配平 + digits 可选（两条规则：有/无）
            ops = ["sum", "avg", "pct", "diff"]
            op_alts = " | ".join(
                json.dumps(op, ensure_ascii=False)
                for op in ops
            )
            op_ref = self._emit(self._new("slotop"), op_alts)
            id_ref = self._emit(self._new("slotidalt"), " | ".join(
                json.dumps(sid, ensure_ascii=False)
                for sid in slot_ids
            ))
            cald_ref = self._emit(self._new("slotcald"), (
                '"{" slot-sp "calc" slot-sp ":" slot-sp ' + op_ref
                + ' slot-sp "(" slot-sp ' + id_ref
                + ' (slot-sp "," slot-sp ' + id_ref + ')* slot-sp ")" slot-sp '
                # ★缺陷 C（orch-smith 实测，被 A 掩盖——A 修完才暴露）：
                # digits 在 parse_slot 只接受 0..10，原 `[0-9]+` 无界 ⇒
                # digits:11/99/12345 文法可生成而契约判非法 = 破不变式②。
                # 修法用精确表达 `[0-9] | "10"`（单字符或恰 "10"），不用近似
                # `[0-9] | [1-9][0-9]`（那会同时接受 11，仍是破口）。
                + '("," slot-sp "digits" slot-sp ":" slot-sp ([0-9] | "10") slot-sp)? "}"'
            ))
            caln_ref = self._emit(self._new("slotcaln"), (
                '"{" slot-sp "calc" slot-sp ":" slot-sp ' + op_ref
                + ' slot-sp "(" slot-sp ' + id_ref
                + ' (slot-sp "," slot-sp ' + id_ref + ')* slot-sp ")" slot-sp "}"'
            ))
            slot_ref = self._emit(self._new("slotslot"), f"{num_ref} | {cald_ref} | {caln_ref}")
            core = f'{free} ( slot-sp {slot_ref} slot-sp {free} )*'
        else:
            core = free
        if min_len == 1:
            # 非空：至少一个字符。slotfree1 = slot-free 的非空版。
            # ★R-153（orch-smith 装置抓到的残口）：首字符的类**必须与 slot-free
            # 的同一析取**（排斥 `"`/`\`/控制字符 + 显式允许合法转义）——
            # 只修 slot-free 时，串首引号（'"ab'/'"'/'",'）仍走这里的 `[^{]`
            # 放行 ⇒ 缺口变窄未关闭，且能通过 run6 复测（错误位置 column 176
            # 不在串首）——"变绿的原因必须是你守的那条防线"。
            # 采纳 orch-smith 的共享建议：两条规则都引用同一个 slot-char，
            # 从结构上消除两处漂移（R-142）。
            free1 = self._emit(
                self._new("slotfree1"),
                '( slot-char slot-free | slot-abort slot-free )',
            )
            return f'"\\"" ( {core} | {free1} ) "\\""'
        return f'"\\"" {core} "\\""'

    @staticmethod
    def _string_body(node: dict[str, Any]) -> str:
        """字符串体。`minLength` **只在 0/1 两档能精确表达**。

        * `minLength` 缺省或 0 → `char*`（可空）
        * `minLength == 1`     → `char+`（非空）

        ★`minLength >= 2` **拒绝**，不用 `char{N,}` 近似：`char` 数的是**源元素**，
        而 JSON Schema 的 `minLength` 数的是**解码后的字符数**。`"\\u0041"` 是 6 个源元素、
        1 个解码字符 ⇒ `char{5,}` 会**接受**一个解码后只有 1 个字符的串，
        仍是放宽（只是更窄）。宁拒绝，不近似。
        """
        min_len = node.get("minLength", 0)
        if min_len in (0, None):
            return '"\\"" char* "\\""'
        if min_len == 1:
            return '"\\"" char+ "\\""'
        raise _GbnfCompiler._range_inexpressible(
            "minLength", node,
            f"minLength={min_len}；GBNF 的 char 数源元素、minLength 数解码字符，"
            "用 char{N,} 近似仍是放宽",
        )

    @classmethod
    def _integer_body(cls, node: dict[str, Any]) -> str:
        """整数体。**只表达能精确表达的区间**，其余显式拒绝（见 `_range_inexpressible`）。"""
        low, high = node.get("minimum"), node.get("maximum")
        if low is None and high is None:
            return '"-"? [0-9]+'
        # 小范围整数（如 heading 的 level 1..6）展开成字符类，保证落在区间内。
        if low is not None and high is not None and 0 <= low <= high <= 9:
            return "[" + "".join(str(d) for d in range(low, high + 1)) + "]"
        # 只有下限且下限在 0..9：首位取 [low-9]，其余位任意数字 ⇒ 恰好是 >= low 的非负数。
        if low is not None and high is None and 0 <= low <= 9:
            return "[" + "".join(str(d) for d in range(low, 10)) + "] [0-9]*"
        raise cls._range_inexpressible(
            "minimum/maximum", node,
            f"minimum={low} maximum={high}；可精确表达的只有"
            "「0..9 闭区间」与「下限在 0..9 且无上限」两种",
        )

    @classmethod
    def _number_body(cls, node: dict[str, Any]) -> str:
        """浮点体。★`minimum` / `maximum` **一律拒绝** —— GBNF 层无法表达浮点区间。

        （llama.cpp 官方文档亦明示：`minimum`/`maximum` 目前**只支持 `"type":"integer"`**，
        不支持 `number`。故这里不能"接受但静默不表达"。）
        """
        if node.get("minimum") is not None or node.get("maximum") is not None:
            raise cls._range_inexpressible(
                "minimum/maximum", node,
                "type=number 的浮点区间在 GBNF 层无法表达"
                "（llama.cpp 的 minimum/maximum 只支持 integer）",
            )
        return '"-"? [0-9]+ ("." [0-9]+)?'

    def _array_body(self, node: dict[str, Any]) -> str:
        item = self.compile(node["items"])
        min_items = node.get("minItems", 0)
        max_items = node.get("maxItems")
        if max_items is not None:
            # ★R-184：`maxItems` 让"数组有上界"成为**语法级**保证。
            #   起因：pptx 的 `blocks` 没有上界 ⇒ 清单只有 1 条时模型没有停止信号，
            #   实测同一组 5 个幻灯片标题重复 11 次、打到 2,600 token 上限被截断
            #   （R-182）。GBNF 里 `{n,m}` 是闭区间重复，正好表达这个上界。
            if max_items < min_items:
                raise UnsupportedSchemaError(
                    f"maxItems({max_items}) 小于 minItems({min_items})，契约自相矛盾")
            lo = max(min_items - 1, 0)
            hi = max(max_items - 1, 0)
            if min_items == 0:
                if hi == 0:
                    return f'"[" space ({item})? space "]"'
                return f'"[" space ({item} ("," {item}){{0,{hi}}})? space "]"'
            return f'"[" space {item} ("," {item}){{{lo},{hi}}} space "]"'
        if min_items == 0:
            return f'"[" space ({item} ("," {item})*)? space "]"'
        return f'"[" space {item} ("," {item}){{{min_items - 1},}} space "]"'

    def _object_body(self, node: dict[str, Any]) -> str:
        if node.get("additionalProperties", True) is not False:
            raise UnsupportedSchemaError(
                "只支持 additionalProperties:false 的对象 —— 否则语法无法封闭，"
                "约束解码会给模型留下编造字段的空间。"
            )
        props: dict[str, Any] = node.get("properties", {})
        required = set(node.get("required", []))
        req = [k for k in props if k in required]
        opt = [k for k in props if k not in required]

        kv: dict[str, str] = {}
        for key, sub in props.items():
            subname = self.compile(sub)
            kv[key] = self._emit(self._new("k"), f'{self._literal(key)} ":" {subname}')

        # 逗号由元素自己带，且**终止分支不带** —— 否则会产出 `"x", }` 尾逗号。
        if req:
            inner = f"({kv[req[0]]})"
            for key in req[1:]:
                inner += f' "," ({kv[key]})'
            if opt:
                inner += f' ({self._optional_tail(opt, kv, leading_comma=True)})'
        elif opt:
            inner = f"({self._optional_tail(opt, kv, leading_comma=False)})"
        else:
            inner = '""'
        return f'"{{" space {inner} space "}}"'

    def _optional_tail(self, opt: list[str], kv: dict[str, str], *, leading_comma: bool) -> str:
        """可选字段：按声明顺序取任意子集、不重复（见上文「可选字段为什么不能简单用 ?」）。"""
        count = len(opt)
        names = [self._new("t") for _ in range(count + 1)]
        for i in range(count):
            alts = []
            for j in range(i, count):
                sep = '"," ' if leading_comma else ""
                alts.append(f"{sep}({kv[opt[j]]}) {names[j + 1]}")
            alts.append('""')
            self._emit(names[i], " | ".join(alts))
        self._emit(names[count], '""')
        return names[0]

    def build(self) -> str:
        root_name = self.compile(self._root)
        names = [name for name, _ in self._rules]
        duplicates = sorted({n for n in names if names.count(n) > 1})
        if duplicates:
            raise AssertionError(
                f"GBNF 规则名重复，会让解析器只认一份定义从而**静默放宽约束**：{duplicates}"
            )
        lines = [f"root ::= {root_name}", _GBNF_SPACE, _GBNF_CHAR]
        lines += [f"{name} ::= {body}" for name, body in self._rules]
        return "\n".join(lines) + "\n"


def compile_contract_to_gbnf(
    contract: dict[str, Any], slot_ids: list[str] | None = None
) -> str:
    """把 JSON Schema 编译成 GBNF 文本。

    Args:
        contract: 契约（JSON Schema dict）。
        slot_ids: 本次请求的真实数字表 id（§14.20.1 S1）。携带 `x-slot-text`
            的字符串字段会按它做**强档枚举**；为空/未传 ⇒ 槽位字段退化为
            纯自由文本（R-55：无表是合法旧路径）。

    Raises:
        UnsupportedSchemaError: 契约含不支持的构造（显式失败，不静默放宽）。
        TypeError: `contract` 不是 dict。
    """
    if not isinstance(contract, dict):
        raise TypeError(f"contract 必须是 dict，收到 {type(contract).__name__}")
    # **fail-closed**：契约里出现编译器没见过的关键字就拒绝，而不是忽略它。
    # 忽略 = 语法比契约宽 = 「约束解码」是假保证（本项目反复踩的静默放宽缺陷）。
    unknown = audit_gbnf_coverage(contract)["unknown"]
    if unknown:
        raise UnsupportedSchemaError(
            f"契约含 GBNF 编译器不认识的关键字：{unknown}。"
            "按 fail-closed 拒绝编译 —— 忽略它们会让语法比契约宽，"
            "「结构由解码层保证」就成了假保证。"
            "请显式实现该关键字，或把它加入 _GBNF_COMPILED_KEYWORDS / "
            "_GBNF_KNOWN_UNENFORCED 并说明为何可接受。"
        )
    return _GbnfCompiler(contract, slot_ids=slot_ids).build()


def _contract_path() -> Path:
    """契约文件路径。

    **此处应迁往 `config.py`**（同 `ENGINE_REGISTRY` 的情况）：
    `config.py` 里没有 `SPECS_DIR`/契约路径常量，而本任务写入范围不允许改它。
    """
    return config.PROJECT_ROOT / "specs" / "001-office-agent" / "contracts" / "model-output.schema.json"


def load_contract_gbnf() -> str:
    """读契约文件并编译成 GBNF。

    契约文件缺失或内容非法 → **显式报错**，绝不返回空语法
    （空语法等于不约束，会让「结构正确」的保证无声消失）。
    """
    path = _contract_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ModelEngineUnavailable(
            f"契约文件无法读取：{path}（{exc}）。约束解码需要契约才能编译语法，"
            "按宪法 6.3 显式失败 —— 不使用空语法静默降级。"
        ) from exc
    try:
        contract = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ModelEngineUnavailable(f"契约文件不是合法 JSON：{path}（{exc}）") from exc
    return compile_contract_to_gbnf(contract)


def write_grammar_file(grammar_text: str) -> Path:
    """把 GBNF 写进临时文件，返回路径（调用方负责清理）。

    写在 `config.DATA_DIR` 下：根分区只剩 2.8 GB（宪法 4.1 要求不落 `/`）。
    """
    fd, name = tempfile.mkstemp(prefix="contract-", suffix=".gbnf", dir=_temp_dir())
    with os.fdopen(fd, "wb") as handle:
        handle.write(grammar_text.encode("utf-8"))
    return Path(name)


def _resolve_spec(spec: EngineSpec | str | None) -> EngineSpec:
    """把 `None`/键名/`EngineSpec` 统一成 `EngineSpec`，并做**存在性**前置检查。"""
    if spec is None:
        spec = DEFAULT_ENGINE_KEY
    if isinstance(spec, str):
        try:
            spec = ENGINE_REGISTRY[spec]
        except KeyError as exc:
            known = "、".join(sorted(ENGINE_REGISTRY))
            raise ModelEngineUnavailable(
                f"未登记的引擎键 {spec!r}。已登记：{known}"
            ) from exc
    if not isinstance(spec, EngineSpec):
        # ★常驻 HTTP 引擎项（`resident.HttpEngineSpec`）不是 `EngineSpec`，
        #   但它**必须走同一条** `generate_model_output` 主流程（契约/槽位/重试
        #   全在那里）。放行，而不是逼调用方另写一条会漂移的路径。
        from bonsai_office.model.resident import HttpEngineSpec

        if isinstance(spec, HttpEngineSpec):
            return spec                       # type: ignore[return-value]
        raise TypeError(f"spec 必须是 EngineSpec 或键名，收到 {type(spec).__name__}")

    absent = spec.missing()
    if absent:
        # 显式报错，绝不静默回退到别的引擎（宪法 6.3）。
        raise ModelEngineUnavailable(
            f"引擎配置 {spec.key!r} 不完整，缺少：" + "；".join(absent)
            + "。按宪法 6.3 显式失败 —— 不静默回退到其它引擎或空输出。"
            + _asset_placement_hint(spec)
        )
    # 存在性之后的第二关：身份（sha256 / GGUF 元数据 / ldd 缺库）。
    verify_assets(spec)
    return spec


# ---------------------------------------------------------------------------
# 命令行构造
# ---------------------------------------------------------------------------


def build_command(
    spec: EngineSpec,
    *,
    prompt_path: Path,
    n_predict: int,
    ctx: int,
    threads: int,
    seed: int,
    verbose_backend: bool,
    show_timings: bool = True,
    grammar_path: Path | None = None,
    repeat_penalty: float | None = None,
) -> list[str]:
    """构造 `llama-cli` 调用参数。

    每个参数都有理由（不是抄来的默认值）：

    | 参数 | 理由 |
    |---|---|
    | `-f <文件>` | 提示词走文件而非 `-p`：避开 `ARG_MAX`，且免去 shell 引号问题 |
    | `-st` | 单轮：只要一次补全，不要交互循环 |
    | `-n` | 上限，防止模型失控生成长文本 |
    | `-c` | 上下文；材料+提示词必须装得下 |
    | `-t` | 线程数；物理核数与 8 取小（超线程不计数） |
    | `-ngl` | GPU 卸载层数：CPU 路径 **0**（构建默认是 `auto`，必须钉死）、CUDA 变体 99 |
    | `--no-warmup` | 省一次空跑（冷启动预算见宪法 2.4 的 60 s 上限） |
    | `--temp 0` | 贪心解码 —— 可复现（宪法 6.4） |
    | `--seed` | 固定种子，配合贪心保证同输入同输出 |
    | `--no-escape` | **必需**：否则回显被转义，字节重建匹配不上 |
    | `--chat-template-file` / `--chat-template-kwargs` | 见模块 docstring 规则 3 |
    | `--grammar-file` | 约束解码：结构由契约编译出的 GBNF 保证（见 GBNF 注释块） |
    | `--repeat-penalty` | 打破长输出里的重复循环（见 `repeat_penalty` 说明） |
    | `-lv 4` | 仅探测后端时加；实测这是能看见 `using device CUDA0` 的最低详细度 |

    Args:
        show_timings: 是否保留引擎的 `[ Prompt: .. t/s | Generation: .. t/s ]` 行。
            **默认 True**（即**不**传 `--no-show-timings`）：那一行是宪法 2.3
            「≥15 tok/s」唯一的现场实测证据。`_parse_tps` 会把它读进
            `GenerationResult.generation_tps`，`extract_completion` 再**按整行**
            剔除它，所以「留下速度证据」与「交出的正文干净」两者可以兼得。
            置 False 才传 `--no-show-timings`（输出更干净，但拿不到速度实测值 ——
            那样就只能报「未实测」，违反宪法 2.5）。
        grammar_path: GBNF 文件路径；给了就加 `--grammar-file`。`None` 表示不约束
            （**仅用于对照实验**；生产路径应始终传，见 `DEFAULT_REPEAT_PENALTY`）。
        repeat_penalty: 重复惩罚；`None` 或 `1.0` 表示不加该参数。
    """
    cmd: list[str] = [
        str(spec.engine_path),
        "-m", str(spec.model_path),
        "-f", str(prompt_path),
        "-n", str(n_predict),
        "-st",
        "-c", str(ctx),
        "-t", str(threads),
        "-ngl", str(spec.n_gpu_layers),
        "--no-warmup",
        "--temp", "0",
        "--seed", str(seed),
        "--no-escape",
    ]

    if not show_timings:
        cmd.append("--no-show-timings")

    if spec.require_load_mode_none:
        cmd += ["-lm", "none"]

    lora = spec.lora_path
    if lora is not None:
        cmd += ["--lora", str(lora)]

    if spec.needs_chat_template:
        cmd += ["--chat-template-file", str(CHAT_TEMPLATE_PATH)]
    # `needs_chat_template=False` 只表示不传模板**文件**；内嵌模板仍要 kwargs
    # —— 否则 MiniCPM5 会吐 `[Start thinking]` 思考链（2026-10-29 实测）。
    template_kwargs = spec.chat_template_kwargs or (
        CHAT_TEMPLATE_KWARGS if spec.needs_chat_template else None
    )
    if template_kwargs:
        cmd += ["--chat-template-kwargs", template_kwargs]

    if grammar_path is not None:
        # 约束解码：结构由语法保证，而不是靠模型「听话」（见本模块 GBNF 注释块）。
        cmd += ["--grammar-file", str(grammar_path)]

    if repeat_penalty is not None and repeat_penalty != 1.0:
        # 打破重复循环。实测（grammar 已开）：
        #   不加 → 5/12 条在字符串里无限重复同一句（`129.60,129.60,...` 47 次）直到撞上限，
        #          产出未闭合的 JSON。
        #   加 1.05 → 12 条中 11 条通过契约；且内容长度正常（未被压扁）。
        # 取值偏小是**有意的**：实测 1.15 会把某条请求的正文压到 137 字符
        # （内容量不足，反被 gates/content_amount 拒绝），1.3 同样偏短。
        # 1.05 是「足以打断循环、又不损伤内容」的最小值。
        # 注意：本参数**不影响可复现性**（惩罚是确定性的函数，配合 `--temp 0` 仍逐字节可复现）。
        cmd += ["--repeat-penalty", f"{repeat_penalty:g}"]

    if verbose_backend:
        cmd += ["-lv", "4"]

    return cmd


# ---------------------------------------------------------------------------
# 输出取回：字节级回显剥离
# ---------------------------------------------------------------------------


def _expected_echo_block(prompt_bytes: bytes) -> bytes:
    """按引擎源码规则重建回显块（`tools/cli/cli-ui.h` 的 `user_turn::echo`）。

    源码实测行为（`cli-ui.h:161`）：回显为 `"\\n> %s ... (truncated)\\n"`，
    其中 `%s` 是提示词**前 500 字节**；未超长时结尾只有一个 `\\n`。
    """
    if len(prompt_bytes) > _ECHO_PREFIX_BYTES:
        return _ECHO_MARKER + prompt_bytes[:_ECHO_PREFIX_BYTES] + b" ... (truncated)\n"
    return _ECHO_MARKER + prompt_bytes + b"\n"


def extract_completion(stdout: bytes, prompt_text: str) -> str:
    """从引擎 stdout 中取出**模型生成的正文**。

    步骤（全部确定性，无启发式猜测）：

    1. 重建回显块的**精确字节**（`_expected_echo_block`）。
    2. 在 stdout 中定位它。要求**恰好出现一次** —— 出现 0 次说明引擎行为变了，
       出现多次说明分隔假设不成立。两种情况都**显式报错**（fail-closed）。
    3. 取回显块之后的字节，按**整行**删除已知噪声行（时间线、`Exiting...`）。
    4. 去首尾空白后返回。

    第 3 步只删「整行且完整匹配已知模板」的行，不做「找第一个 `{`」之类的抽取 ——
    契约禁止从自由文本里正则抠 JSON。

    Raises:
        ModelEngineUnavailable: 回显块无法唯一定位，或 buf 为空。
    """
    prompt_bytes = prompt_text.encode("utf-8")
    echo = _expected_echo_block(prompt_bytes)

    occurrences = stdout.count(echo)
    if occurrences != 1:
        head = stdout[:400]
        raise ModelEngineUnavailable(
            f"无法唯一定位提示词回显块（找到 {occurrences} 次，期望 1 次）。"
            "说明引擎输出格式已变（可能是版本或参数变化）。"
            "按宪法 6.3 显式失败 —— 不猜测、不用启发式从自由文本里抠 JSON。"
            f" stdout 前 400 字节：{head!r}"
        )

    after = stdout.split(echo, 1)[1]

    kept: list[bytes] = []
    for raw_line in after.split(b"\n"):
        try:
            line = raw_line.decode("utf-8")
        except UnicodeDecodeError:
            # 正文里的非 UTF-8 字节：保留下去，让下面统一报**可诊断**的错误，
            # 而不是在这里悄悄丢掉（丢字节会改变模型原话）。
            kept.append(raw_line)
            continue
        if _TIMING_LINE.match(line) or _EXITING_LINE.match(line):
            continue
        kept.append(raw_line)

    body = b"\n".join(kept)
    # 这里**不**用 errors="replace"：静默替换会把非法字节变成 U+FFFD，
    # 然后 JSON 解析在别处报一个「Expecting ',' delimiter」之类的错 ——
    # 排查者会去查模型的结构能力，而真正的病根是「字节不是合法 UTF-8」。
    # 实测踩过这个坑（task-8）：报告里据此误判过失败原因。
    # 故此处显式报错，并把**字节偏移 + 原始字节 + 上下文**一并给出。
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ModelEngineUnavailable(
            f"引擎输出含**非法 UTF-8** 字节：{exc}。"
            f"出错字节 {body[exc.start:exc.end]!r}（偏移 {exc.start}–{exc.end}），"
            f"前 60 字节上下文：{body[max(0, exc.start - 60):exc.start]!r}。"
            "按宪法 6.3 显式失败 —— 不做 errors='replace' 静默修补"
            "（那会把字节问题伪装成 JSON 结构问题，误导排查方向）。"
        ) from exc

    if not text.strip():
        raise ModelEngineUnavailable(
            "引擎输出里没有正文（回显之后为空）。按宪法 6.3 显式失败，"
            "不返回空字符串冒充成功（那会让下游门禁对着空内容判 pass）。"
        )
    return text.strip()


# ---------------------------------------------------------------------------
# 后端确认（宪法 2b.5）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BackendInfo:
    """实测到的计算后端。宪法 2b.5 要求「有 GPU 时必须确认计算后端」。"""

    #: `"cuda"` / `"cpu"` / `"unknown"`。
    kind: str
    #: 从 stderr 提取到的证据行（截断保留）。
    evidence: tuple[str, ...] = ()

    @property
    def is_gpu(self) -> bool:
        return self.kind == "cuda"

    def describe(self) -> str:
        if self.kind == "cuda":
            first = self.evidence[0] if self.evidence else "(无证据行)"
            return f"CUDA/GPU —— {first}"
        if self.kind == "cpu":
            return "纯 CPU —— stderr 中无 CUDA 设备行"
        return "未知 —— 未在 stderr 中找到后端证据"


def classify_backend(stderr: bytes) -> BackendInfo:
    """从 `-lv 4` 的 stderr 判定计算后端（纯函数，可离线单测）。"""
    text = stderr.decode("utf-8", errors="replace")
    lines = text.splitlines()

    cuda_lines: list[str] = []
    for line in lines:
        if _CUDA_MARKER.search(line):
            cuda_lines.append(line.strip()[:200])
        elif "CUDA0" in line and line.strip() not in cuda_lines:
            cuda_lines.append(line.strip()[:200])

    if cuda_lines:
        return BackendInfo(kind="cuda", evidence=tuple(cuda_lines[:6]))

    for line in lines:
        if _CPU_MARKER.search(line):
            return BackendInfo(kind="cpu", evidence=(line.strip()[:200],))

    return BackendInfo(kind="unknown")


def probe_backend(spec: EngineSpec | str | None = None, *, n_predict: int = 1) -> BackendInfo:
    """实际加载模型并确认后端（宪法 2b.5：「禁止静默退回 CPU」）。

    用最小生成（`-n 1`）触发一次真实加载，`-lv 4` 让后端信息落到 stderr。
    代价约等于一次冷启动，故**不**在每次 `generate` 里自动调用；
    由 CLI / 冒烟测试在开始推理前调一次并记录。

    Raises:
        ModelEngineUnavailable: 引擎不可用或进程失败。
    """
    resolved = _resolve_spec(spec)
    prompt_path = _write_temp_prompt("回")
    try:
        cmd = build_command(
            resolved,
            prompt_path=prompt_path,
            n_predict=n_predict,
            ctx=1024,
            threads=_default_threads(),
            seed=42,
            verbose_backend=True,
        )
        completed = _run(cmd, timeout=config.MAX_COLD_START_SECONDS * 4)
        return classify_backend(completed.stderr)
    finally:
        prompt_path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# 调用引擎
# ---------------------------------------------------------------------------


def _physical_core_count_from_text(text: str) -> int:
    """从 `/proc/cpuinfo` 文本数**物理核**：`(physical id, core id)` 去重后的对数。

    为什么不用 `os.cpu_count()` / `sched_getaffinity()`：它们数的是**逻辑** CPU，
    开了超线程就翻倍。轻薄本 4 核 8 线程按 8 起线程，两个兄弟核抢同一组执行
    单元，实测只增加发热不增加吞吐。没有 `core id` 的架构（如部分 ARM）返回 0，
    由调用方回退到逻辑核。
    """
    pairs: set[tuple[str, str]] = set()
    physical: str | None = None
    core: str | None = None
    for line in text.splitlines():
        if line.startswith("physical id"):
            physical = line.partition(":")[2].strip()
        elif line.startswith("core id"):
            core = line.partition(":")[2].strip()
        elif not line.strip():
            if physical is not None and core is not None:
                pairs.add((physical, core))
            physical = core = None
    if physical is not None and core is not None:  # 文件末尾没有空行
        pairs.add((physical, core))
    return len(pairs)


def _physical_core_count() -> int:
    """物理核数；读不到 `/proc/cpuinfo` 或没有 core id 时返回 0。"""
    try:
        text = Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace")
    except OSError:  # pragma: no cover - 非 Linux
        return 0
    return _physical_core_count_from_text(text)


def _default_threads() -> int:
    """线程数：物理核数与 8 取小。实测 8 线程已跑满，再多无收益且抢显存/带宽。"""
    physical = _physical_core_count()
    if physical:
        return max(1, min(8, physical))
    try:
        logical = len(os.sched_getaffinity(0))
    except AttributeError:  # pragma: no cover - 非 Linux
        logical = os.cpu_count() or 4
    return max(1, min(8, logical))


#: 提示词临时文件目录（位于 `/data`，遵守根分区不落盘的约束，宪法 4.1）。
_TMP_DIRNAME = "model-tmp"


def _temp_dir() -> Path:
    """提示词临时目录。优先 `config.DATA_DIR`（在 `/data` 上），否则系统临时目录。"""
    candidate = config.DATA_DIR / _TMP_DIRNAME
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        return candidate
    except OSError:
        return Path(tempfile.gettempdir())


def _write_temp_prompt(text: str) -> Path:
    """把提示词写进临时文件，返回路径（调用方负责清理）。"""
    fd, name = tempfile.mkstemp(prefix="prompt-", suffix=".txt", dir=_temp_dir())
    with os.fdopen(fd, "wb") as handle:
        handle.write(text.encode("utf-8"))
    return Path(name)


#: 默认生成上限。契约要求结构化 JSON，实测单条目产物约 300–600 token。
#: task-8 起默认提高：约束解码下模型**必须**走完整个语法才停，
#: 1024 会在多条目/带表格的产物上被截断（实测 2500 覆盖 12 条真实请求）。
DEFAULT_N_PREDICT = 2500
#: 默认上下文。实测 4096 装得下「提示词 + 全部材料 + 单条目产物」，
#: 但加上语法约束后的完整产物会更长，故默认抬到 8192（V100/CPU 上都实测跑通）。
DEFAULT_CTX = 8192

#: 上下文上限（token）。与旧链路常驻 `llama-server -c 20480 -np 1` 对齐。
#:
#: ## 为什么必须是 20480（2026-10-30 实测定标，不是拍脑袋）
#: 同一批 199 条评测、同一模型，两臂对比 chart 条目：
#:   * 旧 harness（常驻服务 `-c 20480`）：**109/110 可构建、92/110 可交付**；
#:   * 新 CLI（固定 `-c 8192`）：**47/110 / 43/110**，62 条失败**全部**是
#:     `ModelOutputInvalid`（第一次截断在 char 160、第二次空串）。
#: 实测失败样例（/data/eval199-cuda2/038，材料 22,666 B）的提示词就有
#: **8,113 token**，`-c 8192` 连提示词本身都装不下 ⇒ 模型在截断的输入上
#: 吐半截 JSON。根因是上下文，不是 LoRA、不是门禁、不是模型能力。
CTX_CAP = 20480

#: 自适应上下文的固定余量（token）。吸收 llama-cli 应用 chat template /
#: BOS 与 `llama-tokenize` 纯文本计数之间的差异（实测 < 30 token，取 256 留余量）。
CTX_SAFETY_MARGIN = 256

#: `BONSAI_CTX_CAP`：**仅供测试/诊断**把上限调小（验证 fail-closed 路径用）。
#: 生产不设该变量 ⇒ 默认 `CTX_CAP`。不放进 config.py：它不是门禁阈值，
#: 而是引擎内存预算，随模型/机器走。
CTX_CAP_ENV = "BONSAI_CTX_CAP"


class ContextWindowExceeded(RuntimeError):
    """输入超出本机上下文上限（D-11）。

    对应 CLI **退出码 2（输入错误）**，不是 3（运行时错误）：材料本身太大，
    用户拆分材料/缩短请求后可以成功；报成 3 会让人以为引擎坏了。
    """


def _ctx_cap() -> int:
    """本次运行的上下文上限（`BONSAI_CTX_CAP` 可调小，仅诊断用）。"""
    raw = os.environ.get(CTX_CAP_ENV)
    if not raw:
        return CTX_CAP
    try:
        value = int(raw)
    except ValueError:
        return CTX_CAP
    return value if value > 0 else CTX_CAP


def _next_power_of_two(value: int) -> int:
    if value <= 1:
        return 1
    return 1 << (value - 1).bit_length()


def _tokenizer_path(spec: "EngineSpec") -> Path | None:
    """找到 `llama-tokenize`：优先引擎同目录，否则退回仓库里的 CPU 构建。

    CUDA 构建**没有** `llama-tokenize`（2026-10-30 实测 `build-cuda/bin/`
    只有 llama-cli/llama-bench），但分词器由 GGUF 词表决定、与后端无关 ——
    用 CPU 构建的 tokenizer 数 CUDA 推理的提示词，结果完全相同。
    """
    candidates = [Path(spec.engine_path).parent / "llama-tokenize"]
    root = Path(config.PROJECT_ROOT)
    candidates.append(
        root / "third_party/llama.cpp-upstream/build-cpu/bin/llama-tokenize"
    )
    candidates.append(
        root / "third_party/llama.cpp-upstream/build-cpu-portable/bin/llama-tokenize"
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _looks_like_gguf(path: Path) -> bool:
    """模型文件是否是 GGUF（避免对测试桩模型白跑一次 tokenizer 子进程）。"""
    try:
        with open(path, "rb") as handle:
            return handle.read(4) == b"GGUF"
    except OSError:
        return False


def _estimate_tokens(text: str) -> int:
    """没有可用分词器时的**保守**估算（宁可提前拒交，绝不喂截断提示词）。

    实测依据（MiniCPM5-2B / Q4_K_M，2026-10-30，`llama-tokenize`）：
    中文约 0.93 token/字、ASCII 约 0.3 token/字符。这里按 1 token/汉字、
    1 token/3 ASCII 字符估算，系统性高估约 10–30%（偏安全一侧）。
    """
    cjk = 0
    ascii_count = 0
    other = 0
    for char in text:
        code = ord(char)
        if code < 128:
            ascii_count += 1
        elif (
            0x4E00 <= code <= 0x9FFF      # CJK 统一表意
            or 0x3400 <= code <= 0x4DBF   # 扩展 A
            or 0x3000 <= code <= 0x30FF   # CJK 标点/假名
            or 0xF900 <= code <= 0xFAFF
        ):
            cjk += 1
        else:
            other += 1
    return cjk + (ascii_count + 2) // 3 + (other + 1) // 2 + 16


def count_prompt_tokens(prompt_text: str, *, spec: "EngineSpec") -> int:
    """提示词的 token 数：**优先 llama.cpp 自带分词器**，失败才保守估算。

    为什么不在 Python 里自己写一套 BPE：词表在 GGUF 里，重新实现必然与引擎
    漂移 —— "计数说装得下、引擎却截断"是最难查的一类缺陷。
    `llama-tokenize --show-count` 是 llama.cpp 自己的实现，实测 0.6 s/次
    （只加载词表），相对一次生成（8–46 s）可忽略。

    ⚠️ 刻意**不走 `_run`**：`_run` 会把非零退出转成 `ModelEngineUnavailable`，
    而这里失败必须能降级到估算；同时避免占用测试里 `_run` 的桩调用序列。
    """
    binary = _tokenizer_path(spec)
    model_path = Path(spec.model_path)
    if binary is None or not _looks_like_gguf(model_path):
        return _estimate_tokens(prompt_text)

    path = _write_temp_prompt(prompt_text)
    try:
        cmd = [
            str(binary), "-m", str(model_path), "-f", str(path), "--show-count",
        ]
        try:
            completed = subprocess.run(
                cmd,
                capture_output=True,
                timeout=120.0,
                check=False,
                env=_engine_env(cmd),
            )
        except (OSError, subprocess.TimeoutExpired):
            return _estimate_tokens(prompt_text)
    finally:
        path.unlink(missing_ok=True)

    if completed.returncode != 0:
        return _estimate_tokens(prompt_text)
    output = completed.stdout.decode("utf-8", errors="replace")
    match = re.search(r"Total number of tokens:\s*(\d+)", output)
    if match is None:
        return _estimate_tokens(prompt_text)
    return int(match.group(1))


def adaptive_context(prompt_text: str, n_predict: int, *, spec: "EngineSpec") -> int:
    """按提示词真实长度算上下文（D-11）：

        ctx = min(CTX_CAP, max(DEFAULT_CTX, next_pow2(prompt_tokens + n_predict + 256)))

    短材料仍走 `DEFAULT_CTX`（8192），不牺牲小机器内存；长材料按需抬到
    16384 / 20480。**超限 fail-closed**：`prompt_tokens + n_predict > CTX_CAP`
    直接抛 `ContextWindowExceeded`（CLI 退出码 2），绝不把装不下的提示词交给
    引擎 —— 那只会得到"截断输入上的半截 JSON"，错误信息完全指不到真因。
    """
    tokens = count_prompt_tokens(prompt_text, spec=spec)
    cap = _ctx_cap()
    need = tokens + n_predict
    if need > cap:
        raise ContextWindowExceeded(
            f"输入约 {tokens} token（提示词全文，含材料/契约/规则），加上本次生成长度 "
            f"{n_predict} token 共 {need} token，超出本机上下文上限 {cap}。"
            f"请拆分材料或缩短请求后重试。"
        )
    return min(cap, max(DEFAULT_CTX, _next_power_of_two(need + CTX_SAFETY_MARGIN)))


#: 默认重复惩罚（实测调参结果，见 `build_command` 里的说明）。
DEFAULT_REPEAT_PENALTY = 1.05


def _engine_spawn_env(binary: Path) -> dict[str, str]:
    """给引擎子进程准备环境：`LD_LIBRARY_PATH` **精确等于**二进制所在目录。

    为什么必须做（实测，不是防御性编程）：
    `third_party/llama.cpp-upstream/build-cuda/bin/llama-cli` **没有 rpath**，
    `ldd` 直接报 `libllama-cli-impl.so => not found` —— 子进程会以
    `error while loading shared libraries` 失败，看起来却像「模型坏了」。

    为什么是**精确赋值**而不是「把目录前置、保留继承值」：
    CPU 构建的 `llama-cli` 的 RUNPATH 是**绝对路径**
    （`…/third_party/llama.cpp-upstream/build-cpu/bin:`，即**安装时**的绝对
    路径、无 `$ORIGIN`），只在「原目录还留在盘上」时解析成功 —— 换安装位置后
    必须靠 `LD_LIBRARY_PATH` 兜底。若把调用方继承来的旧值一起带上，
    loader 会先命中**别的构建**（例如 CUDA 版或旧安装目录）的同名
    `libggml*`，表现是「同一份 llama-cli 行为诡异」，且极难归因。
    实测（`LD_DEBUG=libs` 的 `calling init:` 行）：把 `bin/` 整目录复制到
    临时路径后，不注入 env 时 libggml*/libllama* **全部从原路径加载**
    （所以「复制目录再跑 --version 通过」是假 PASS）；注入后全部从复制目录加载。
    ⇒ 由程序自己派生该变量，不依赖外部 shell 的正确性。

    代价诚实记录：CUDA 构建若把 `libcudart` 之类装在非标准路径，需要用户用
    `ldconfig`/系统默认路径安装，而不是靠继承来的环境变量 —— 否则 loader
    可能加载到与引擎不匹配的库版本，比「缺库」更难查。
    """
    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = str(Path(binary).resolve().parent)
    return env


def _engine_env(cmd: list[str]) -> dict[str, str]:
    """`_engine_spawn_env` 的命令行形态（`cmd[0]` 即引擎二进制）。"""
    return _engine_spawn_env(Path(cmd[0]))


def _sha256_file(path: Path) -> str:
    """流式计算文件 sha256（按 `(路径, 大小, mtime)` 缓存）。

    模型 1.5 GB，每次生成都重算会白等 1–2 秒；缓存键带 mtime，
    文件被替换后自动失效（不会拿旧摘要冒充新文件）。
    """
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    cached = _SHA256_CACHE.get(key)
    if cached is not None:
        return cached
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    value = digest.hexdigest()
    _SHA256_CACHE[key] = value
    return value


def read_gguf_metadata(path: Path, keys: Iterable[str]) -> dict[str, Any]:
    """只读 GGUF 头部 KV 区，取出 `keys` 里的元数据（**不**读张量）。

    为什么要自己解析：校验 `general.name` / `general.file_type` 不能靠文件名
    —— 用户可以把任意模型改名成 `base-q4km.gguf`。头部结构见 GGUF 规范：
    magic/version/n_tensors/n_kv，随后是 n_kv 个 (key, type, value)。

    只支持 GGUF v2/v3（实测该模型为 v3）；凑齐所需键即停，
    避免把 3 万个 tokenizer 词条也读进内存。
    """
    wanted = set(keys)
    found: dict[str, Any] = {}

    def _read_string(handle: Any) -> str:
        length = struct.unpack("<Q", handle.read(8))[0]
        return handle.read(length).decode("utf-8", "replace")

    def _read_value(handle: Any, type_id: int) -> Any:
        if type_id == 8:
            return _read_string(handle)
        if type_id == 9:
            elem_type, count = struct.unpack("<IQ", handle.read(12))
            return [_read_value(handle, elem_type) for _ in range(count)]
        if type_id not in _GGUF_TYPE_SIZES:
            raise ValueError(f"未知的 GGUF 元数据类型 {type_id}")
        size = _GGUF_TYPE_SIZES[type_id]
        return struct.unpack(_GGUF_TYPE_FORMATS[type_id], handle.read(size))[0]

    with path.open("rb") as handle:
        if handle.read(4) != b"GGUF":
            raise ValueError(f"{path} 不是 GGUF 文件（magic 不是 'GGUF'）")
        version = struct.unpack("<I", handle.read(4))[0]
        if version not in (2, 3):
            raise ValueError(f"{path} 的 GGUF 版本 {version} 不受支持（仅支持 2/3）")
        _n_tensors, n_kv = struct.unpack("<QQ", handle.read(16))
        for _ in range(n_kv):
            key = _read_string(handle)
            type_id = struct.unpack("<I", handle.read(4))[0]
            value = _read_value(handle, type_id)
            if key in wanted:
                found[key] = value
                if wanted.issubset(found):
                    break
    return found


def _ldd_missing_libraries(binary: Path) -> list[str]:
    """`ldd` 探针：返回 `=> not found` 的库行（**已注入**引擎目录到 LD_LIBRARY_PATH）。

    为什么先注入再探：CUDA 构建的 `llama-cli` 没有 rpath，裸 `ldd` 必然报
    `libllama-cli-impl.so => not found` —— 那是**预期行为**，不代表资产坏了。
    探针要回答的是「即使注入了，还缺什么」。
    """
    try:
        completed = subprocess.run(
            ["ldd", str(binary)],
            capture_output=True,
            timeout=30,
            check=False,
            env=_engine_env([str(binary)]),
        )
    except (OSError, subprocess.SubprocessError):
        return []                    # 无 ldd 的平台不阻塞（静态链接/裁剪容器）
    text = (completed.stdout or b"").decode("utf-8", "replace")
    return [line.strip() for line in text.splitlines() if "not found" in line]


def _asset_placement_hint(spec: "EngineSpec") -> str:
    """缺资产时的补充指引：写清「该放哪个路径 / 期望 sha256」。"""
    hints: list[str] = []
    if spec.engine_sha256:
        hints.append(
            f"引擎应放在 {spec.engine_path}（sha256 {spec.engine_sha256}；"
            "third_party/ 被 .gitignore 忽略，需单独获取 llama.cpp 构建）"
        )
    if spec.model_sha256:
        hints.append(
            f"模型应放在 {spec.model_path}（1,561,314,624 B / sha256 {spec.model_sha256}；"
            "checkpoints/ 被 .gitignore 忽略，不随仓库分发）"
        )
    return ("\n  " + "；\n  ".join(hints)) if hints else ""


def verify_assets(spec: EngineSpec) -> None:
    """启动前的**身份**校验（存在性之外的第二个关口）。

    顺序刻意从便宜到昂贵：引擎 sha256（1.2 MB）→ ldd 缺库 → 模型 sha256
    （1.5 GB）→ GGUF 元数据。失败一律转 `ModelEngineUnavailable`
    （CLI 退出码 3），消息写清「该放哪个路径 / 期望值 / 怎么旁路」。

    LoRA 缺失**只警告不失败**：B1 chart LoRA 是可选增强（见 `EngineSpec.missing`）。
    """
    engine = spec.engine_path
    if not engine.is_file():
        raise ModelEngineUnavailable(
            f"找不到引擎二进制：{engine}\n"
            "  该文件不随仓库分发（.gitignore:14 忽略 third_party/），"
            "需要单独获取 llama.cpp 构建：\n"
            f"  {config.PROJECT_ROOT / 'third_party/llama.cpp-upstream/build-cpu/bin/llama-cli'}"
            f"（sha256 {MINICPM5_ENGINE_SHA256_CPU}）"
        )

    if spec.engine_sha256:
        actual = _sha256_file(engine)
        if actual != spec.engine_sha256:
            if os.environ.get(ENGINE_MISMATCH_BYPASS_ENV) == "1":
                warnings.warn(
                    f"引擎二进制 sha256 不符（{engine}）：期望 {spec.engine_sha256}，"
                    f"实际 {actual}；已按 {ENGINE_MISMATCH_BYPASS_ENV}=1 继续。",
                    RuntimeWarning,
                    stacklevel=2,
                )
            else:
                raise ModelEngineUnavailable(
                    f"引擎二进制身份不符：{engine}\n"
                    f"  期望 sha256 {spec.engine_sha256}\n"
                    f"  实际 sha256 {actual}\n"
                    f"  若确认是等价构建，设 {ENGINE_MISMATCH_BYPASS_ENV}=1 显式旁路。"
                )

    missing_libs = _ldd_missing_libraries(engine)
    if missing_libs:
        raise ModelEngineUnavailable(
            f"引擎二进制缺少动态库：{engine}\n  " + "\n  ".join(missing_libs)
            + f"\n  正常由本程序把 {engine.parent} 注入 LD_LIBRARY_PATH；"
            "若仍报错，说明该目录的 .so 不完整，需要重新获取完整构建。"
        )

    model = spec.model_path
    if not model.is_file():
        raise ModelEngineUnavailable(
            f"找不到模型文件：{model}\n"
            f"  请把 MiniCPM5-2B Q4_K_M（1,561,314,624 B / sha256 {MINICPM5_MODEL_SHA256}）\n"
            f"  放到 {config.PROJECT_ROOT / 'checkpoints/quant/base-q4km.gguf'}"
            "（checkpoints/ 被 .gitignore 忽略，不随仓库分发）。"
        )

    if spec.model_sha256:
        actual = _sha256_file(model)
        if actual != spec.model_sha256:
            raise ModelEngineUnavailable(
                f"模型文件身份不符：{model}\n"
                f"  期望 sha256 {spec.model_sha256}\n"
                f"  实际 sha256 {actual}\n"
                "  模型身份不提供旁路：拿错模型只会让输出质量悄悄变差（宪法 6.3）。"
            )

    if spec.model_expected_name or spec.model_expected_file_type:
        try:
            meta = read_gguf_metadata(model, ["general.name", "general.file_type"])
        except (OSError, ValueError, struct.error) as exc:
            raise ModelEngineUnavailable(
                f"无法读取模型元数据：{model}（{exc}）。"
                "请确认它是完整的 GGUF 文件，而不是下载中断的残片。"
            ) from exc
        name = meta.get("general.name")
        raw_type = meta.get("general.file_type")
        file_type = _GGUF_FILE_TYPE_NAMES.get(raw_type, f"file_type={raw_type}")
        problems: list[str] = []
        if spec.model_expected_name and name != spec.model_expected_name:
            problems.append(
                f"general.name = {name!r}（期望 {spec.model_expected_name!r}）"
            )
        if spec.model_expected_file_type and file_type != spec.model_expected_file_type:
            problems.append(
                f"general.file_type = {file_type!r}"
                f"（期望 {spec.model_expected_file_type!r}）"
            )
        if problems:
            raise ModelEngineUnavailable(
                f"模型元数据不符：{model}\n  " + "\n  ".join(problems)
                + "\n  请改用 MiniCPM5-2B 的 Q4_K_M 权重"
                "（general.name='MiniCPM5 2B'，general.file_type='Q4_K - Medium'）。"
            )

    lora = spec.lora_path
    if lora is not None and not lora.is_file():
        warnings.warn(
            f"LoRA 适配器缺失，已按基座模型继续：{lora}（chart 类输出质量会下降）",
            RuntimeWarning,
            stacklevel=2,
        )


def _run(cmd: list[str], *, timeout: float) -> subprocess.CompletedProcess[bytes]:
    """执行引擎，把**所有**失败形态转成 `ModelEngineUnavailable`。

    注意：引擎二进制缺失要用 `subprocess` 抛的 `FileNotFoundError` 判定，
    **不能**靠 shell 退出码 —— shell 下 `$?` 会被管道里后一个命令覆盖（实测踩过）。
    """
    try:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            check=False,
            env=_engine_env(cmd),
        )
    except FileNotFoundError as exc:
        raise ModelEngineUnavailable(
            f"引擎二进制不存在或不可执行：{cmd[0]}。"
            "按宪法 6.3 显式失败 —— 不静默回退到其它引擎，也不返回空输出。"
        ) from exc
    except PermissionError as exc:
        raise ModelEngineUnavailable(f"引擎二进制无执行权限：{cmd[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ModelEngineUnavailable(
            f"引擎超时（{timeout}s）：{cmd[0]}。生成的产物无法保证，按宪法 6.3 显式失败。"
        ) from exc

    if completed.returncode != 0:
        stderr_text = completed.stderr.decode("utf-8", errors="replace")
        marker = next(
            (m for m in _LOAD_FAILURE_MARKERS if m in stderr_text), None
        )
        detail = f"（stderr 命中 {marker!r}）" if marker else ""
        raise ModelEngineUnavailable(
            f"引擎非零退出 rc={completed.returncode}{detail}。"
            f"命令：{' '.join(cmd[:6])} ... stderr 尾部：{stderr_text[-500:]!r}"
        )

    return completed


@dataclass
class GenerationResult:
    """一次（或两次）推理的完整实测记录。

    这些字段是给**证据链**用的（宪法 3.2：数字必须可溯源）
    以及给质量报告用的（重试次数要如实记录，不能只报最后一次）。
    """

    output: schema.ModelOutput
    #: 最终采用的正文（已剥离回显与噪声）。
    text: str
    #: 实际执行的命令行（不含提示词正文）。
    command: list[str]
    #: 重试次数（0 = 首次即通过）。
    retry_count: int
    #: 各次尝试的失败原因（成功则最后一次不在其中）。
    attempts: list[str] = field(default_factory=list)
    #: 墙钟耗时（秒），含重试。
    wall_seconds: float = 0.0
    #: 引擎用时行里解析出的生成速度（t/s），可能为 `None`。
    generation_tps: float | None = None
    #: 实测后端（未探测则为 `None`）。
    backend: BackendInfo | None = None

    @property
    def used_retry(self) -> bool:
        return self.retry_count > 0


#: 从引擎 stderr/stdout 里读回速度行（`--no-show-timings` 会关掉它，故可选）。
_TPS_LINE = re.compile(r"Generation:\s*([\d.]+)\s*t/s")


def _parse_tps(completed: subprocess.CompletedProcess[bytes]) -> float | None:
    """从输出里解析生成速度，用于宪法 2.3（≥15 t/s）的现场核对。"""
    blob = completed.stdout + completed.stderr
    match = _TPS_LINE.search(blob.decode("utf-8", errors="replace"))
    return float(match.group(1)) if match else None


#: 常驻服务客户端缓存：同一 `base_url` 复用一个客户端，
#: 这样「当前 LoRA scale」这份进程级状态才是**同一份**（否则每次新建客户端
#: 都会以为自己是干净的，于是每个请求都真去 POST 一次切换）。
_RESIDENT_CLIENTS: dict[str, Any] = {}


def _is_resident_spec(spec: Any) -> bool:
    """是不是常驻 HTTP 引擎项。懒导入避免与 `resident` 形成循环。"""
    from bonsai_office.model.resident import HttpEngineSpec

    return isinstance(spec, HttpEngineSpec)


def _resident_client(base_url: str) -> Any:
    from bonsai_office.model.resident import ResidentClient

    client = _RESIDENT_CLIENTS.get(base_url)
    if client is None:
        client = ResidentClient(base_url)
        _RESIDENT_CLIENTS[base_url] = client
    return client


def _generate_resident(
    spec: Any,
    prompt: str,
    *,
    n_predict: int,
    seed: int,
    grammar_path: Path | None,
    repeat_penalty: float | None,
    timeout: float | None,
    capture_backend: bool,
) -> dict[str, Any]:
    """走常驻 HTTP 服务生成一次。**只负责"发请求 + 取正文"**。

    契约校验、槽位校验、重试判定全部由调用方（`generate_model_output`）负责 ——
    这里绝不重复实现，否则两条路径必然漂移。

    ## 两个必须在这里做的事

    1. **切换 LoRA**：`spec.lora_id` 是路由决定的（来自规划结果），
       必须在**发请求之前**设好，否则会用上一个请求的适配器生成。
    2. **读回 GBNF 文本**：调用方已经把文法写进了临时文件（`grammar_path`），
       HTTP 接口要的是**文本**。不读就等于静默关掉约束解码。
    """
    client = _resident_client(spec.base_url)
    # `set_lora` 会**读回**验证 scale 真的生效（不是"POST 成功就算"），
    # 并把生效后的 scale 表带回来 —— 下游要拿它做路由正确性断言。
    grammar_text: str | None = None
    if grammar_path is not None:
        grammar_text = Path(grammar_path).read_text(encoding="utf-8")
        if not grammar_text.strip():
            raise ValueError(
                f"文法文件 {grammar_path} 为空 ⇒ 会把约束解码静默关掉，拒绝继续")

    rec, switch_ms, applied_scales = client.generate_for_adapter(
        spec.lora_id, prompt, n_predict=n_predict, seed=seed,
        grammar=grammar_text, repeat_penalty=repeat_penalty, timeout=timeout)
    rec["backend"] = "cuda" if capture_backend else None
    rec["lora_switch_ms"] = switch_ms
    rec["lora_id"] = spec.lora_id
    #: 切换后**读回**的真实 scale 表 —— 让"路由到底有没有生效"可断言，
    #: 而不是靠"我发过 POST 了"这种记账式自信。
    rec["lora_scale_after"] = applied_scales
    return rec


def generate_model_output(
    prompt_text: str,
    *,
    spec: EngineSpec | str | None = None,
    n_predict: int = DEFAULT_N_PREDICT,
    ctx: int | None = None,
    threads: int | None = None,
    seed: int = 42,
    timeout: float | None = None,
    capture_backend: bool = False,
    constrained: bool = True,
    repeat_penalty: float | None = DEFAULT_REPEAT_PENALTY,
    number_table: Any = None,
    retry_empty_items: bool = False,
    output_validator: Callable[[schema.ModelOutput], str | None] | None = None,
) -> GenerationResult:
    """跑一次推理并返回**已通过契约校验**的结构化输出。

    失败语义（严格按 plan §7 / 宪法 6.3）：

    * 引擎不可用（缺文件、非零退出、超时）→ `ModelEngineUnavailable`，**不重试**
      （重试不会让缺失的二进制出现）。
    * 输出不是合法 JSON / 不合契约 → 用**带错误说明的新提示词**重试**一次**
      → 仍失败 → `ModelOutputInvalid`（携带两次的真实错误）。
    * `retry_empty_items=True` 且输出是**合法但空的** `items: []` → 同样用
      **带错误说明的新提示词**重试**一次**；第二次仍为空 ⇒ **本函数不抛**
      （终态判据 R-19 属于"知道清单内容"的那一层，见 `item_to_content`），
      而是把 `retry_count=1` 与两次的真实原因**如实**带回给调用方。

    Args:
        prompt_text: 完整提示词（由 `prompt.render_prompt` 产出）。
        spec: 引擎登记键或 `EngineSpec`；`None` 用默认主选。
        ctx: 上下文 token 数。**`None`（默认）= 自适应**（D-11）：按提示词
            真实 token 数算 `min(CTX_CAP, max(DEFAULT_CTX,
            next_pow2(prompt_tokens + n_predict + 256)))`；超 `CTX_CAP` 抛
            `ContextWindowExceeded`（CLI 退出码 2）。显式传值（评测/测试）
            则原样使用，不做自适应。
        capture_backend: 是否同时解析 stderr 判定后端（宪法 2b.5）。
            默认关（每次加载都解析会拖慢批量生成）；CLI/冒烟测试应打开。
        constrained: **是否启用约束解码**（把契约编译成 GBNF 交给引擎）。
            **默认 True**，理由见本模块 GBNF 注释块的实测表：
            不约束时 12 条真实请求**一条都过不了契约**（0/12），约束后 11/12。
            只有做**对照实验**时才置 False —— 生产路径不该关掉结构保证。
        repeat_penalty: 重复惩罚。`None` 或 `1.0` 表示关闭。默认取
            `DEFAULT_REPEAT_PENALTY`（见 `build_command` 里的调参说明）。
        number_table: 宿主数字表（§14.2）。用于校验产出里的槽位引用
            （§14.1：模型不得写自由数字）。`None`/空 ⇒ 任何槽位引用都算
            "未知 id"（fail-closed），而**不含槽位的旧格式输出仍然合法**。
        retry_empty_items: **调用方显式声明"清单里有活"**（R-19 前提），
            置 True 才把空 `items: []` 当成可重试失败。默认 False ——
            本函数**只拿到提示词**，无从知道清单是否真为空，故**不许猜**
            （R-127：前提由调用方声明）。清单真为空时 `[]` 是正确输出，
            那时必须保持 False，否则会把正确输出误判成失败（R-55 防过度收紧）。

    Raises:
        ModelEngineUnavailable: 引擎层失败（不可重试），或契约无法读取。
        ModelOutputInvalid: 两次输出都不合契约。
        UnsupportedSchemaError: 契约含 GBNF 编译器不支持的构造。
    """
    if not isinstance(prompt_text, str) or not prompt_text.strip():
        raise ValueError("prompt_text 不得为空")

    resolved = _resolve_spec(spec)
    effective_timeout = float(timeout if timeout is not None else config.MAX_COLD_START_SECONDS * 10)
    n_threads = threads if threads is not None else _default_threads()

    started = time.monotonic()
    attempts: list[str] = []
    current_prompt = prompt_text
    last_text = ""
    last_cmd: list[str] = []
    tps: float | None = None
    backend: BackendInfo | None = None
    #: ★KI-4 修复（2026-10-31）：第 1 轮**只因交付前检查不合格**的合法产物。
    #: 8dd6df2 的 after 臂实测：1 页 deck 触发「换提示词重试」后，模型 11/13 次
    #: 返回 `{"items": []}` ⇒ **可构建产物被丢掉**、退出码 3。重试不得净损失：
    #: 第 2 轮拿不出可用产出时必须回退到这一轮，交门禁裁决（不制造 exit 3）。
    fallback_output: schema.ModelOutput | None = None
    fallback_text = ""
    fallback_command: list[str] = []

    def _fallback_result(reason: str) -> GenerationResult:
        """第 2 轮不可用 ⇒ 回退到第 1 轮产物。

        ⚠️ 只在「第 1 轮**只因交付前检查**不合格」时可用：那种输出的结构与槽位
        都已通过校验，只是内容不足 —— 由门禁裁决才符合「质量判据不搬家」。
        第 1 轮本身就不合契约时 `fallback_output` 是 `None`，这里不会被调用。
        """
        attempts.append(reason)
        probe = getattr(output_validator, "probe", None)
        if isinstance(probe, dict):
            probe["fallback_round1"] = True
        return GenerationResult(
            output=fallback_output,  # type: ignore[arg-type]
            text=fallback_text,
            command=fallback_command,
            retry_count=1,
            attempts=attempts,
            wall_seconds=time.monotonic() - started,
            generation_tps=tps,
            backend=backend,
        )

    # 语法只需编译一次；两次尝试共用同一个文件。
    # §14.20.1（S1）：按本次请求的真实 number_table 枚举槽位白名单（强档）。
    # 文法无缓存 ⇒ 每次请求重新编译，白名单天然按次对齐（使能条件实测：
    # 文法编译 <50ms，可接受）。无表 ⇒ 白名单不注入（R-55）。
    grammar_path: Path | None = None
    if constrained:
        # ★形状自证（R-138，orch-smith 实测）：本函数要的是【扁平】
        # {slot_id: entry}。若误传 build_table_document 的嵌套表文档
        # {slots:…, calcs:…}，白名单会退化成 ['slots','calcs'] ⇒
        # {num:n1} 等合法槽位被封死、只放行垃圾（实测：'slots' 出现
        # 58 次、'n1' 出现 0 次）。今日 dispatch 链实测只传扁平表，
        # 但无测试钉住 —— 用前断言形状，让误用立刻可见。
        if (
            isinstance(number_table, Mapping)
            and {"slots", "calcs"} & set(number_table)
            and not (set(number_table) - {"slots", "calcs"})
        ):
            raise ValueError(
                "number_table 是嵌套表文档（只含 slots/calcs 键）⇒ 槽位白名单"
                "会退化成 ['slots','calcs']，合法槽位全部被封死；"
                "请传 build_number_table 的扁平返回值"
            )
        _table_ids = (
            [str(k) for k in number_table]
            if isinstance(number_table, Mapping) and number_table
            else []
        )
        grammar_path = write_grammar_file(
            compile_contract_to_gbnf(json.loads(_contract_path().read_text(encoding="utf-8")), slot_ids=_table_ids)
        )

    try:
        # 最多两次：首次 + 一次重试。循环上界写死为 2，与 plan §7「重试 1 次」一致。
        for attempt_index in range(2):
            # ★常驻 HTTP 后端（R-391）：只替换「怎么调引擎」这一段，
            #   下面那套契约校验 / 槽位校验 / 重试**一行不动** ——
            #   重写一遍必然与子进程路径漂移，那是本项目反复踩过的坑。
            #
            # ⚠️ **这里绝不能用 `continue`**：`continue` 会跳过循环后半段的
            #   「契约校验 → 成功 break / 失败换提示词重试」，于是跑完两次
            #   既没结果也没异常，外层只看到「重试逻辑异常：未产出结果也未抛出」。
            #   必须用 if/else 让两条路径**汇合**到同一段校验。
            if _is_resident_spec(resolved):
                resident_rec = _generate_resident(
                    resolved, current_prompt,
                    n_predict=n_predict, seed=seed,
                    grammar_path=grammar_path,
                    repeat_penalty=repeat_penalty,
                    timeout=effective_timeout,
                    capture_backend=capture_backend,
                )
                last_text = resident_rec["text"]
                tps = resident_rec.get("tps") or tps
                if capture_backend:
                    backend = resident_rec.get("backend") or backend
                last_cmd = [f"POST {resolved.base_url}/completion"]
            else:
                # ★D-11：**先数 token、再落盘提示词** —— 超限时连引擎用的临时
                #   提示词都不会被写出（tokenizer 自己的临时文件在计数函数里删），
                #   更不会启动 llama-cli（"落盘前先数"）。
                #   必须按次算：重试的提示词会多出错误说明，长度不同。
                attempt_ctx = ctx
                if attempt_ctx is None:
                    attempt_ctx = adaptive_context(
                        current_prompt, n_predict, spec=resolved
                    )
                prompt_path = _write_temp_prompt(current_prompt)
                try:
                    cmd = build_command(
                        resolved,
                        prompt_path=prompt_path,
                        n_predict=n_predict,
                        ctx=attempt_ctx,
                        threads=n_threads,
                        seed=seed,
                        verbose_backend=capture_backend,
                        grammar_path=grammar_path,
                        repeat_penalty=repeat_penalty,
                    )
                    last_cmd = cmd
                    completed = _run(cmd, timeout=effective_timeout)
                    if capture_backend:
                        backend = classify_backend(completed.stderr)
                    tps = _parse_tps(completed) or tps
                    last_text = extract_completion(completed.stdout, current_prompt)
                finally:
                    prompt_path.unlink(missing_ok=True)

            #: 本轮「不合格」是否**只因**交付前检查（决定它能不能当回退候选）。
            validator_problem: str | None = None
            try:
                output = schema.loads_model_output(last_text)
                # ---- 数字槽位校验（§14.1 / §14.3 / task-69）----
                # ⚠️ **必须放在同一个 try 里**：槽位不合法与结构不合法
                # 是**同一类**失败（"模型没按协议说话"），必须走**同一条**
                # 重试/失败路径。若另起一条，会出现"结构错误重试 1 次、
                # 槽位错误直接抛"这种没人设计过的语义分裂。
                #
                # ⚠️ `check_slots` 在 `number_table` 为空时**仍然有效**：
                # 那时任何槽位引用都是"未知 id"（fail-closed）——
                # 没有表 ⇒ 宿主替换不出任何槽位 ⇒ 产物里会留下 `{num:n1}`。
                slot_problems = schema.check_slots(output, number_table)
                if slot_problems:
                    raise schema.SchemaContractError(
                        "模型输出里的数字槽位不合法：\n  - " + "\n  - ".join(slot_problems)
                    )
                if output_validator is not None:
                    problem = output_validator(output)
                    if problem:
                        validator_problem = str(problem)
                        raise schema.SchemaContractError(
                            "交付前检查未通过：" + validator_problem
                        )
            except schema.SchemaContractError as exc:
                attempts.append(str(exc))
                if attempt_index == 0:
                    # 只因交付前检查不合格 ⇒ 这一轮是**合法内容**，留作回退候选。
                    # ⚠️ 空 items **不是**可回退的产物：那等于把「什么都没产出」
                    # 伪装成可交付（R-19 的反例）。只有非空且合法的一轮才配当候选。
                    if validator_problem is not None and output.items:
                        fallback_output, fallback_text, fallback_command = (
                            output, last_text, last_cmd,
                        )
                    # 贪心解码下同提示词必得同输出 —— 必须换提示词，否则重试无意义。
                    current_prompt = prompt_mod.render_retry_prompt(prompt_text, str(exc))
                    continue
                if fallback_output is not None:
                    return _fallback_result(
                        "第 2 轮输出不合契约 ⇒ 回退到第 1 轮产物（交门禁裁决）"
                    )
                raise ModelOutputInvalid(
                    "模型输出两次都不符合契约，已显式失败（宪法 6.3/6.5：不得放行未通过校验的内容，"
                    "不得用正则从自由文本里抽取 JSON 兜底）。"
                    f"第一次：{attempts[0]}\n第二次：{attempts[1]}",
                    attempts=attempts,
                ) from exc

            # ---- 空 items 可重试（臂 5 变量 2 / §14.14 缺陷 A）----
            # 现象：模型对"清单里有活"的条目 8-11s 返回 `{"items": []}` 且**重试 0 次**。
            # 根因：契约顶层 `items` **无 `minItems`**（清单真为空时 `[]` 是对的）
            # ⇒ 空 items 是 schema 合法输出 ⇒ 不进上面那条 SchemaContractError 分支
            # ⇒ 直落 `item_to_content` 的 `if not produced` 显式失败。
            # **不是重试路径失效，是空 items 从未被设计成可重试。**
            #
            # 为什么重试是对的：run2/run3 实测同一条目一次空、一次正常产出
            # （R-137：`--temp 0` + 固定种子仍跨进程不可复现）—— 空产出是
            # **非确定性**的一种表现，换提示词再问一次正是对症的手段。
            #
            # ⚠️ 这里**只负责"再问一次"**，不负责终态判定：R-19 的终态判据
            # （"清单里有活却什么都没产出 ⇒ 显式失败"）必须由**知道清单内容**的
            # 那一层来做，本函数只拿到 `prompt_text`，无从判断清单是否真为空。
            # 故两次都空时**不抛**，把 `retry_count=1` 与真实原因带回调用方。
            if retry_empty_items and not output.items:
                reason = (
                    "模型返回了空的 items 列表（清单里有活，不得以空产出成功）。"
                )
                attempts.append(reason)
                if attempt_index == 0:
                    current_prompt = prompt_mod.render_retry_prompt(prompt_text, reason)
                    continue
                if fallback_output is not None:
                    return _fallback_result(
                        "第 2 轮返回空 items ⇒ 回退到第 1 轮产物（交门禁裁决）"
                    )
                # 两次都空：不是"没重试过"，而是"重试过了仍然空" —— 如实带回。
                return GenerationResult(
                    output=output,
                    text=last_text,
                    command=last_cmd,
                    retry_count=attempt_index,
                    attempts=attempts,
                    wall_seconds=time.monotonic() - started,
                    generation_tps=tps,
                    backend=backend,
                )

            return GenerationResult(
                output=output,
                text=last_text,
                command=last_cmd,
                retry_count=attempt_index,
                attempts=attempts,
                wall_seconds=time.monotonic() - started,
                generation_tps=tps,
                backend=backend,
            )
    finally:
        if grammar_path is not None:
            grammar_path.unlink(missing_ok=True)

    # 循环上界为 2 且两次都在 except 里 continue/raise，正常不可达。
    raise ModelOutputInvalid(  # pragma: no cover - 防御性
        "重试逻辑异常：未产出结果也未抛出。", attempts=attempts
    )


def generate_text(
    prompt: str,
    max_tokens: int = 512,
    *,
    spec: EngineSpec | str | None = None,
    seed: int = 42,
    repeat_penalty: float | None = DEFAULT_REPEAT_PENALTY,
    timeout: float | None = None,
) -> str:
    """自由文本生成（**不套 JSON 契约**）：给定完整提示词，返回模型正文。

    这是「定向补写」层（`bonsai_office.topup`）的引擎入口。与
    `generate_model_output` 的区别只在**不**编译/施加 GBNF、**不**校验槽位：
    补写要的是几段自然语言，不是契约 JSON。

    失败语义与主生成一致（宪法 6.3）：引擎不可用 / 超时 / 回显无法定位
    → `ModelEngineUnavailable`，**不返回空串冒充成功**（空串会让补写层
    以为"模型什么都没写"，把一个引擎故障伪装成内容不足）。
    """
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("prompt 不得为空")

    resolved = _resolve_spec(spec)
    effective_timeout = float(
        timeout if timeout is not None else config.MAX_COLD_START_SECONDS * 10
    )

    if _is_resident_spec(resolved):
        rec = _generate_resident(
            resolved, prompt,
            n_predict=max_tokens,
            seed=seed,
            grammar_path=None,
            repeat_penalty=repeat_penalty,
            timeout=effective_timeout,
            capture_backend=False,
        )
        text = rec.get("text") or ""
        if not text.strip():
            raise ModelEngineUnavailable("常驻引擎没有返回正文（补写请求）")
        return text.strip()

    # ★D-11：先数 token 再落盘（超限时连临时提示词都不写、不启引擎）。
    attempt_ctx = adaptive_context(prompt, max_tokens, spec=resolved)
    prompt_path = _write_temp_prompt(prompt)
    try:
        cmd = build_command(
            resolved,
            prompt_path=prompt_path,
            n_predict=max_tokens,
            ctx=attempt_ctx,
            threads=_default_threads(),
            seed=seed,
            verbose_backend=False,
            show_timings=False,
            repeat_penalty=repeat_penalty,
        )
        completed = _run(cmd, timeout=effective_timeout)
    finally:
        prompt_path.unlink(missing_ok=True)
    return extract_completion(completed.stdout, prompt)


def generate(
    request: str,
    materials: Any = None,
    checklist: Any = None,
    *,
    kind_hint: str | None = None,
    max_prompt_chars: int | None = None,
    number_table: Any = None,
    output_validator: Callable[[schema.ModelOutput], str | None] | None = None,
    **kwargs: Any,
) -> GenerationResult:
    """便捷入口：`render_prompt` + `generate_model_output`。

    这是 `orchestration/dispatch.py` 那条链路的自然入口（内容生成）。

    ⚠️ `number_table` **必须显式声明**（不能只靠 `**kwargs` 转发）：
    它要**同时**去两个地方 —— 提示词注入（`render_prompt`，§14.3）
    与产出校验（`generate_model_output`，§14.1）。只转发给后者会导致
    "模型从没被告知有哪些 id，却被要求只能引用它们"—— 那是**不可满足**的约束。

    ## R-19 前提在这里判定（空 items 可重试）

    `generate_model_output` **只拿到提示词**，无从知道清单里有没有活，故**不许猜**。
    本函数手里**有** `checklist` ⇒ 由这里显式声明 `retry_empty_items`：
    清单里真有活（`checklist` 非空）时，空 `items: []` 是"该产出却没产出"
    ⇒ 允许重试一次；清单为空时 `[]` 正是**正确**输出 ⇒ 保持不重试，
    免得把正确输出误判成失败（R-55 防过度收紧）。
    """
    # ⚠️ 先把可能的一次性迭代器**materialize**：`render_prompt` 内部会遍历它，
    # 若原样传下去，这里再判真值就会看到"空"—— 判据静默失效（缺陷 A 复发）。
    # 也**刻意不** import `prompt` 的私有归一化函数：那是别人的内部实现
    # （且 `prompt.py` 正由措辞 v2 改动中），本层只需要"有没有条目"这一个事实。
    if checklist is None or isinstance(checklist, (str, bytes)):
        checklist_entries: list[Any] = [] if checklist is None else [checklist]
    elif isinstance(checklist, Mapping):
        checklist_entries = [checklist]
    elif isinstance(checklist, (list, tuple)):
        checklist_entries = list(checklist)
    else:
        checklist_entries = list(checklist)
    has_work = bool(checklist_entries)

    prompt_text = prompt_mod.render_prompt(
        request,
        materials,
        checklist_entries,
        kind_hint=kind_hint,
        max_chars=max_prompt_chars,
        number_table=number_table,
    )
    # ★R-215：追加**质量附加要求**（篇幅 / 数字纪律 / 图表硬规则）。
    #
    #   这段文字原本只存在于 `scripts/collect_sample.py` —— 也就是说，
    #   **训练标签是在带它的提示词下生成的，而推理时没有它**。
    #   模型学到的"该写多长、数字该怎么处理"在推理时失去指令支撑，
    #   属于 R-211 同族漂移（训练看到 ≠ 推理看到）。
    #
    #   现在训练 / 推理 / 评测 / 造数据四方共用
    #   `model.prompt_build.build_artifact_prompt`，本函数是生产侧的落点。
    # ★R-279（本轮自查发现的 P0 级训练/推理不一致）：
    #   这里原本是**一份重复实现** —— 自己 `QUALITY_ADDENDUM.format(extent=…, table_rule=…)`，
    #   并且整个包在 `except Exception: pass` 里。后果：
    #     · 只要格式串多出一个占位符（本轮 B-4 加了 `{min_chars}`），
    #       这里就抛 `KeyError`，**被裸 except 静默吞掉**；
    #     · 于是**整块"数据质量附加要求"（篇幅/数字纪律/图表硬规则）在生产提示词里消失**，
    #       实测生产提示词比 direct 短 1700 字符，直接少了 30+ 行指令。
    #   这与本函数上方注释自称的"四方共用 build_artifact_prompt"**不符** ——
    #   注释说的是终态，代码是第二份实现。R-79 的同族缺陷。
    #   ⇒ 改为**唯一实现** `append_quality_addendum`，并且**不再吞异常**：
    #     提示词拼装失败就该红，而不是悄悄少给模型半页指令。
    from bonsai_office.model.prompt_quality import (
        append_quality_addendum,
        page_count_from_entries,
    )

    # `runtime.generate` also builds the prompt directly (not through
    # `prompt_build`), so it must pass the same planner constraint; otherwise
    # the production path would still say “至少 8 页” while the direct
    # builder says the user's page count.
    prompt_text = append_quality_addendum(
        prompt_text, kind_hint, page_count=page_count_from_entries(checklist_entries)
    )
    # ⚠️ 由本层**权威**判定，不接受外部覆盖：这条前提是从数据推出来的**事实**，
    # 不是策略开关。允许覆盖等于给"悄悄关掉缺陷 A 的修复"留了一个入口。
    kwargs.pop("retry_empty_items", None)
    # ★T117 配套：预算跟着篇幅走。生产默认 `DEFAULT_N_PREDICT=2500` 是**定值**，
    # 而提示词现在会要求"至少 N 个内容页/节" ⇒ 定值预算**必然截断**（实测
    # 契约通过率 83%→58%，5 条全是未闭合 JSON）。调用方显式给了就不覆盖。
    if "n_predict" not in kwargs:
        derived = prompt_mod.derive_n_predict(kind_hint, checklist_entries)
        if derived is not None:
            kwargs["n_predict"] = derived
    # ★R-224：**生产侧必须与训练/评测喂同一种格式**。
    #   MiniCPM5-2B 是思考型对话模型：裸文本会被当成续写任务 ⇒ 模型复读提示词
    #   或在段落内无限循环（实测 docx 可构建率 0/7）。包成它自己的对话格式并
    #   用 `<|thought_end|>` 跳过思考后，同一基座模型 5/5 可构建、1,586 token 自然收尾。
    #   本文件属于 `model/` 层，不能 import `orchestration/`，故 `wrap_chat`
    #   放在 `model/prompt_quality.py`，与 `orchestration/prompt_build.py` 共用同一份。
    from bonsai_office.model.prompt_quality import wrap_chat

    return generate_model_output(
        wrap_chat(prompt_text), number_table=number_table,
        retry_empty_items=has_work, output_validator=output_validator, **kwargs
    )


# ===========================================================================
# 内容生成桥（task-16）—— 把「清单条目」变成「产物内容」
# ===========================================================================
#
# ⚠️⚠️ 请在读下面这段代码前先读这条说明 ⚠️⚠️
#
# **这块将来会被骨架层替换。** 现在它是"模型层自己拼提示词、自己挑条目"的桥接实现，
# 之所以长这样，是因为**当前仓库里还没有骨架层**（`orchestration/skeleton.py` 不存在）。
# 不要把它当成终态设计，也不要认为"模型层负责决定产物结构"是既定架构 ——
# 路线 B 的裁定是：**骨架由宿主代码组装，模型只负责填文字**。
# 骨架层落地后，本节的 `item_to_content` 应当退化为"给骨架填字段"的小函数，
# 而"该有哪些页 / 哪些块"的判断要移到骨架层去。
#
# 现状（诚实记录，不是设计意图）：
#   * 结构与页数**当前由模型输出决定**（受约束解码保证结构合法），
#     "3 页"这种页数要求只是喂给模型的文字期望，宿主**没有**校验/补齐页数 ——
#     这是 R-6/R-20 记录的已知缺口。
#   * 本函数返回的是**契约 `Item` 的普通 Mapping**，不返回产物层类型
#     （`DeckContent` 等）。这是**分层强制**的结果，不是偏好：
#     `tests/test_model_layer.py::test_model_layer_does_not_import_upper_layers`
#     用**源码文本扫描**禁止 `model/*.py` 里出现产物层/门禁层/编排层的模块路径字样。
#     注意这条约束比"不 import"更严：连注释里写出那些模块名都会让它失败
#     （本注释的初稿就因此挂过一次，是**刻意**不改守卫、改措辞）。
#     所以模型层**不可能**合法地产出 `DeckContent`——契约 Mapping 到产物类型的那一步
#     必须由编排层（`orchestration/dispatch.py` 的接线点）完成。


def read_material_texts(materials_dir: str | Path | None) -> dict[str, str]:
    """把 `materials/` 目录读成 `{相对路径: 正文}`，供 `render_prompt` 直接用。

    后缀策略**刻意与 `gates/report.py::_read_materials_dir` 保持一致**
    （只读文本类后缀、单文件 8 MB 上限、读不了就跳过）—— 两处若不一致，
    会出现"模型看得见材料、门禁却看不见"的错配，那会让 `provenance`/`arithmetic`
    无谓地落 `not_checked`。

    与门禁实现的唯一差别：这里返回 Mapping（`render_prompt` 接受该形态），
    门禁返回 `[{"name","text"}]`。**内容一致，形态不同**。

    Returns:
        材料文件名 → 正文。目录不存在或没有可读文本文件时返回 `{}`（不抛异常：
        "没有材料"是合法输入，不是错误）。
    """
    if materials_dir is None:
        return {}
    directory = Path(materials_dir)
    if not directory.is_dir():
        return {}

    texts: dict[str, str] = {}
    for entry in sorted(directory.rglob("*")):
        if not entry.is_file() or entry.suffix.lower() not in _MATERIAL_TEXT_SUFFIXES:
            continue
        try:
            if entry.stat().st_size > _MAX_MATERIAL_BYTES:
                continue
            texts[entry.relative_to(directory).as_posix()] = entry.read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError:
            continue
    return texts


def item_to_content(
    *,
    item: Any,
    request: str = "",
    constraints: Any = None,
    kind: str | None = None,
    artifact_type: str | None = None,
    route_decision: Any = None,
    arguments: Any = None,
    materials_dir: str | Path | None = None,
    number_table: Any = None,
    #: 交付前结构检查（`model.delivery`）。**必须显式声明**：`dispatch._accepts_explicitly`
    #: 只对"显式声明"的提供者传参（`**kwargs` 只证明能接住、不证明会消费）。
    output_validator: Any = None,
    **engine_kwargs: Any,
) -> dict[str, Any]:
    """**清单条目 → 契约 `Item`（普通 Mapping）**，即 dispatch 的"内容提供者"。

    这是 `dispatch.CONTENT_PROVIDER_TABLE` 里登记的名字之一。
    参数表刻意与 `dispatch_item` 真实传入的 kwargs 对齐（`_call_supported`
    按签名过滤，多余的不传）。

    ⚠️ **该函数返回 Mapping 而不是 `DeckContent`** —— 理由见上方大段注释
    （分层禁令）。适配到产物类型由编排层的接线点负责。

    Args:
        item: `ChecklistItem`（或带同名属性的对象）。用的是它的
            `id` / `artifact_type` / `constraints` / `intent`。
        request: 用户请求原文。
        materials_dir: `materials/` 目录；用于把材料正文喂给模型
            （不喂材料的后果：模型只能编数字，`arithmetic` 门禁必挂）。
        kind/artifact_type/route_decision/arguments: 由 dispatch 传入。
            `kind` 优先于 `artifact_type`，两者都用于 `kind_hint`。

    Returns:
        契约 `Item` 的 Mapping 形态（`Item.model_dump(mode="json")`）。

    Raises:
        ModelOutputInvalid: 输出里**没有**本条目 id 对应的元素，或元素为空
            （R-19：`items: []` 必须显式失败，不得静默产出空壳产物）。
        ModelEngineUnavailable: 引擎层失败。
    """
    item_id = str(_attr(item, "id", "") or "")
    item_kind = str(kind or artifact_type or _attr(item, "artifact_type", "") or "")
    if not item_id:
        raise ModelOutputInvalid("内容生成被调用时清单条目缺少 id，无法与输出对齐")

    # ★W1（P1-C / P1-D）：**生成侧**材料骨架剥离 —— 模型只看到清洗后的视图，
    #   门禁（provenance / arithmetic）仍读 raw（`gates/report._read_materials_dir`
    #   不动）。零剥离样本原样返回（逐字节不变），见 `materials_clean` 模块注释。
    from bonsai_office.materials_clean import strip_for_prompt

    raw_materials = read_material_texts(materials_dir)
    materials = {
        name: strip_for_prompt(text)
        for name, text in raw_materials.items()
    }
    # 只把**这一条**清单条目喂给模型：本函数一次服务一条，
    # 让模型为其它条目产出的元素在这里是噪声（下面按 id 取用，不用就丢弃）。
    checklist = [
        {
            "id": item_id,
            "artifact_type": item_kind,
            "constraints": dict(constraints or _attr(item, "constraints", {}) or {}),
            "intent": str(_attr(item, "intent", "") or ""),
        }
    ]

    # ★P1-B（spec D-9）：**调用方没显式给 `spec` 时**才按产物类型注入默认引擎键。
    #   chart ⇒ 带 B1 chart LoRA 的 `…-chart` 登记项；其它类型 ⇒ 基础键。
    #   显式传入必须优先（评测/调试要能钉死某个引擎）—— 用 setdefault 语义，不覆盖。
    if "spec" not in engine_kwargs:
        engine_kwargs["spec"] = default_engine_key_for(item_kind or None)

    result = generate(
        request,
        materials,
        checklist,
        kind_hint=item_kind or None,
        max_prompt_chars=None,
        number_table=number_table,
        output_validator=output_validator,
        **engine_kwargs,
    )

    # ★ki7c P0：W1 清洗后的材料若让模型两轮都返回空 items，改用原始材料
    # 再尝试一次（generate 内部仍保留一次空 items 重试）。只有材料确实被
    # 清洗且结构化输出为空时才触发；正常清洗结果、非空内容、W1 关闭均不变。
    # 原材料只用于恢复生成证据，不改变门禁读取路径，也不把空产出伪装成成功。
    if not result.output.items and any(
        raw_materials.get(name) != text for name, text in materials.items()
    ):
        stripped_attempt = result
        try:
            result = generate(
                request,
                raw_materials,
                checklist,
                kind_hint=item_kind or None,
                max_prompt_chars=None,
                number_table=number_table,
                output_validator=output_validator,
                **engine_kwargs,
            )
        except ModelOutputInvalid as exc:
            fallback_attempts = [
                "W1 清洗材料两轮返回空 items；已切回原始材料重试，但仍未通过契约。",
                *stripped_attempt.attempts,
                *getattr(exc, "attempts", []),
            ]
            raise ModelOutputInvalid(
                "W1 清洗材料返回空 items；原始材料回退重试仍失败。 " + str(exc),
                attempts=fallback_attempts,
            ) from exc
        result.attempts[:0] = [
            "W1 清洗材料两轮返回空 items；已切回原始材料重试。",
            *stripped_attempt.attempts,
        ]
        result.retry_count += stripped_attempt.retry_count + 1
        result.wall_seconds += stripped_attempt.wall_seconds

    produced = result.output.items
    if not produced:
        # ---- R-19：契约允许 `items: []`，但"清单里有活、模型什么都没产出"
        # 绝不能当成成功。契约层没有 `minItems`（因为清单真为空时 `[]` 是对的），
        # 所以这道判断必须由**知道清单内容**的这一层来做。fail-closed。
        raise ModelOutputInvalid(
            f"模型对条目 {item_id!r} 返回了空的 items 列表"
            f"（重试 {result.retry_count} 次后仍为空）。"
            "按 FR-024 显式失败 —— **不得**把空内容交给门禁（门禁对着空内容会判 pass，"
            "那是 fail-open），也不得产出空壳产物。"
            + (f" 各次失败原因：{result.attempts}" if result.attempts else "")
        )

    for candidate in produced:
        if candidate.checklist_item_id == item_id:
            # ⚠️ `exclude_none=True` 不是风格偏好，是**正确性必需**（实测发现）：
            # `model-output.schema.json` 里 `paragraph`/`speaker_notes`/`table`/`chart`
            # 都声明为不可空的 `string`/`object`，而 pydantic 的默认 dump 会把未填的
            # 可选字段写成 `null` —— 于是"过了 `schema.py` 校验"的实例，
            # dump 出来却**过不了契约自己的 JSON Schema**（实测：
            # `None is not of type 'object'` at `blocks[0].chart`）。
            # 下游 `SlideContent.from_mapping` 用 `item.get(k, default)` 取值，
            # 键存在但值为 `None` 时**默认值不生效**，直接报"必须是字符串"。
            # 这条是契约层内部两套定义（pydantic 模型 vs JSON Schema）宽严不一
            # 导致的落差，已作为 R-20 的输入回报 Lead。
            return candidate.model_dump(mode="json", exclude_none=True)

    raise ModelOutputInvalid(
        f"模型输出里没有 checklist_item_id={item_id!r} 的元素"
        f"（实际产出 {[c.checklist_item_id for c in produced]}）。"
        "按 FR-024 显式失败 —— 不拿别的条目的内容顶替（那会把 A 的内容写到 B 的产物里）。"
    )


#: 视为"材料文本"的后缀 —— **与 `gates/report.py::_TEXT_SUFFIXES` 逐项一致**，
#: 刻意重复而不是去 import 门禁层（分层禁令禁止 model 依赖 gates）。
#: 若门禁层改了这份清单，`tests/test_model_layer.py` 里有一条测试会失败并提醒同步。
_MATERIAL_TEXT_SUFFIXES = frozenset(
    {".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".yaml", ".yml", ".rst", ".log"}
)

#: 单个材料文件的读取上限（与门禁层同值）。超出则**跳过**，不静默截断（宪法 6.3）。
_MAX_MATERIAL_BYTES = 8 * 1024 * 1024


def _attr(obj: Any, name: str, default: Any = None) -> Any:
    """同时接受 Mapping 与带属性的对象（清单条目既可能是 dataclass 也可能是 dict）。"""
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


#: 供探测/诊断用（不参与主流程）：列出各登记项的齐备情况。
def registry_status() -> dict[str, list[str]]:
    """返回 `{键: [缺失文件, ...]}`，空列表表示齐备。供 CLI 与自检使用。"""
    status: dict[str, list[str]] = {}
    for key, spec in ENGINE_REGISTRY.items():
        status[key] = spec.missing()
    return status
