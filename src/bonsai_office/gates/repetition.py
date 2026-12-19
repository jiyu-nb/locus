"""页间重复度门禁（T036 / FR-013 / SC-005）。

逐对页面计算 **Jaccard 相似度** `|A∩B| / |A∪B|`（A/B 为两页的 token 集合），
任意一对 `>= REPETITION_THRESHOLD` 即 `fail`。

## 为什么 token 化必须包含数字（本模块的第一号约束）

旧项目实测缺陷（`/data/minicpm-agent拉取/reports/reports/round6_track_b_ppt_quality.md` §2）：
token 正则写成 `[A-Za-z_][A-Za-z0-9_./-]{1,60}` —— **要求首字符是字母，
裸数字完全不产生 token**：

```python
_tokens("2026 年第四季度")   # 缺陷版: {'季','第四','季度',...}  ← 没有 '2026'
```

后果：四页唯一差别只是 `section 1/2/3/4` 的数字时，数字被丢弃 → 四页 token 完全相同
→ Jaccard = **1.000** → 必然误判为重复页。修复（token 化纳入数字）后同一对页面
Jaccard 从 **1.000 → 0.857**。

因此本模块的 token 正则 `_TOKEN_RE` 以 `[A-Za-z0-9]` 开头 —— 数字是一等 token。
`tests/test_gates_pptx.py::test_pages_differing_only_by_number_are_not_identical`
用缺陷版正则做负对照把这个点锁死。

## 阈值

`REPETITION_THRESHOLD = 0.80`，**≥ 即拒**（spec C-1 定值；旧项目 0.78，本项目收紧）。
判据来源：旧项目实际拒因记录中出现过 `重复度 0.80` 与 `0.94`。

## fail-closed

- 输入缺失 / 结构不可识别 → `not_checked`
- 任一页 token 集合为空（0/0 无定义）→ `not_checked`，绝不返回 `pass`
  （Jaccard 的分母为 0 时任何"相似度"都是编出来的）
"""

from __future__ import annotations

import re
from itertools import combinations
from typing import Any

from bonsai_office.config import (
    REPETITION_THRESHOLD,
    SECTION_DUP_MIN_CHARS,
    SECTION_DUP_MIN_SIMILAR_CHARS,
    SECTION_DUP_SIMILARITY,
)
from bonsai_office.gates.placeholder import (
    SlideText,
    make_check_result,
    normalize_slides,
)

#: 契约 `CheckResult.name` 枚举值。
CHECK_NAME = "repeated_slide"

#: 阈值（唯一来源 config.REPETITION_THRESHOLD）。**≥ 即拒**。
THRESHOLD: float = REPETITION_THRESHOLD

#: token 正则。
#:
#: ⚠️ 首字符类**必须是** `[A-Za-z0-9]`。若退回 `[A-Za-z_]`，裸数字不再产生 token，
#: 就是旧项目那个 Jaccard=1.000 误判缺陷。
_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/%-]*|[\u4e00-\u9fff]")

#: CJK 二元组。中文没有空格，单字 token 粒度太粗（"季度" 与 "季度环比" 会共享
#: 太多单字），二元组能显著提升判别力。
_CJK_PAIR_RE = re.compile(r"[\u4e00-\u9fff]{2}")

#: 节内重复的归一化：去掉**全部**标点与空白，拉丁字母小写化。
#:
#: 判据来源（KI-2）：「标点/空白归一化后相等」才算**完全一致** ——
#: 同一段话仅标点/换行不同不算两段，否则改个句号就能绕过。
def _normalize_for_duplicate(text: str) -> str:
    return "".join(ch.lower() for ch in text if ch.isalnum())


def intra_section_duplicates(
    normalized: list["SlideText"], *, unit: str = "页"
) -> list[str]:
    """扫描**同一 section 内**的重复句段（KI-2）。

    与 `check()` 的节间判据互补：`check()` 只比**节与节**之间的 Jaccard，
    同一节里把一段话复制三遍它看不见（KI-2 实测缺陷：21 对节最高 0.203）。
    ⇒ 本函数只比**节内**的文本字段：

    - **完全一致**：归一化（去标点/空白/大小写）后相等，且有效字符数
      ≥ `SECTION_DUP_MIN_CHARS`（默认 20）的字段出现 ≥2 次；
    - **高相似**：两个不同字段的 token Jaccard ≥ `SECTION_DUP_SIMILARITY`
      （默认 0.85），且较短一方有效字符数 ≥ `SECTION_DUP_MIN_SIMILAR_CHARS`
      （默认 40）。

    **只检测、不改写** —— 原文必须保留（KI-2 硬约束：不得静默丢弃原文）。
    返回人类可读的命中描述（供 `repeated_slide.detail/hits` 显式标注）。
    """
    hits: list[str] = []
    for slide in normalized:
        fields = [field for field in slide.non_empty_fields if field.strip()]
        # ① 完全一致（归一化后相等）
        groups: dict[str, list[int]] = {}
        for index, field in enumerate(fields):
            normalized_text = _normalize_for_duplicate(field)
            if len(normalized_text) >= SECTION_DUP_MIN_CHARS:
                groups.setdefault(normalized_text, []).append(index)
        for normalized_text, indices in groups.items():
            if len(indices) < 2:
                continue
            snippet = " ".join(fields[indices[0]].split())
            hits.append(
                f"第{slide.index + 1}{unit}内 **完全重复** {len(indices)} 段"
                f"（归一化后 {len(normalized_text)} 字 ≥ {SECTION_DUP_MIN_CHARS}）："
                f"第 {', '.join(str(i + 1) for i in indices)} 段"
                f"「{snippet[:40]}{'…' if len(snippet) > 40 else ''}」"
            )
        # ② 高相似（排除已计入的完全一致对）
        for left in range(len(fields)):
            for right in range(left + 1, len(fields)):
                a_norm = _normalize_for_duplicate(fields[left])
                b_norm = _normalize_for_duplicate(fields[right])
                if a_norm == b_norm:
                    continue
                if min(len(a_norm), len(b_norm)) < SECTION_DUP_MIN_SIMILAR_CHARS:
                    continue
                a_tokens = set(tokenize(fields[left]))
                b_tokens = set(tokenize(fields[right]))
                if not a_tokens or not b_tokens:
                    continue
                ratio = len(a_tokens & b_tokens) / len(a_tokens | b_tokens)
                if ratio >= SECTION_DUP_SIMILARITY:
                    snippet = " ".join(fields[left].split())
                    hits.append(
                        f"第{slide.index + 1}{unit}内 **高相似** {ratio:.3f} "
                        f"（阈值 ≥{SECTION_DUP_SIMILARITY:.2f}，"
                        f"第 {left + 1} 段 ↔ 第 {right + 1} 段）："
                        f"「{snippet[:30]}{'…' if len(snippet) > 30 else ''}」"
                    )
    return hits


_UNKNOWN_INPUT = (
    "缺少可判定的幻灯片输入（None / 空序列 / 无法识别的结构），"
    "按宪法 6.5 fail-closed 视为未检查（not_checked），不得视为通过"
)


def tokenize(text: str) -> list[str]:
    """把一段文本切成 token 列表（小写化；**包含数字**）。

    >>> "2026" in tokenize("2026 年第四季度")
    True
    """
    lowered = text.lower()
    tokens = _TOKEN_RE.findall(lowered)
    # CJK 滑窗二元组（对 "第四季度" 产出 "第四"/"四季"/"季度"）
    for run in re.findall(r"[\u4e00-\u9fff]+", lowered):
        tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


def slide_tokens(slide: SlideText) -> set[str]:
    """一页的 token 集合（**含标题**：两页标题与正文都相同才是真重复）。"""
    tokens: set[str] = set()
    for field in slide.all_fields:
        tokens.update(tokenize(field))
    return tokens


def jaccard(left: set[str], right: set[str]) -> float:
    """Jaccard 相似度。两侧都空时抛 `ValueError`（0/0 无定义，不得瞎编）。"""
    union = left | right
    if not union:
        raise ValueError("两页 token 集合均为空，Jaccard 无定义")
    return len(left & right) / len(union)


#: 节内重复判据适用的产物类型（D-6：**散文产物**）。
#:
#: `xlsx` 的"页"是工作表，行内标识/参数串是**结构性重复**（C-3.2 的计量
#: 单位是行/列），把散文的"节内复读"套上去会系统性误杀（2026-10-30 真实
#: 11-sheet xlsx 实测：22 处"页内重复"全部是标识串）。`chart`（.svg）同理。
#: `None` 保留给直接单测调用（行为同旧版）。
_INTRA_SECTION_KINDS = frozenset({"pptx", "docx"})


def check(
    slides: Any, *, unit: str = "页", kind: str | None = None
) -> dict[str, Any]:
    """扫描整个产物的重复度，返回契约 `CheckResult`（name=`repeated_slide`）。

    ★task-39：`unit` 只影响**措辞**（pptx="页" / docx="节"）。
    判据（Jaccard ≥ `THRESHOLD`）**与版式无关**，故两种产物复用同一条判据；
    但**计量单位同名不同义**（pptx 的页=版式单元，docx 的节=按 kind 分出的块），
    故 detail 必须用各自的单位（R-54）。

    ★D-6（2026-10-30）：`kind` 决定**节内重复**判据是否适用 —— 只对散文产物
    （`docx` / `pptx`）计算；`xlsx` / `chart` 的"页"是工作表/图形，行内标识/
    参数串属**结构性重复**（C-3.2 计量单位是行/列），套散文判据会系统性误杀。
    `kind=None`（直接单测调用）保留旧行为；节间 Jaccard 与 `kind` 无关，照旧跑。
    """
    normalized = normalize_slides(slides)
    if normalized is None:
        return make_check_result(CHECK_NAME, "not_checked", _UNKNOWN_INPUT)

    token_sets: dict[int, set[str]] = {}
    empty_pages: list[int] = []
    for slide in normalized:
        tokens = slide_tokens(slide)
        token_sets[slide.index] = tokens
        if not tokens:
            empty_pages.append(slide.index + 1)

    if empty_pages:
        # ★★R-54：理由必须**确定**，且必须报**扫描量**。
        #
        # ⚠️ 修复前这里只有一句「token 集合为空，相似度无定义（0/0）」——
        # **状态对，但理由不足以判断"这是产物的问题还是判据的问题"**。
        # "token 集合为空"有**两种成因**，处置完全不同：
        #   (a) 该页**根本没有任何文本**（连标题都空）⇒ 产物侧的事实，确定可判；
        #   (b) 该页**有文本，但分词后没有 token**（如整页只有标点/分隔线）
        #       ⇒ 是**分词判据**没覆盖这种文本，属判据侧缺口。
        # 把两者混成一句，读者无法分辨该去修产物还是修判据（R-42 家族）。
        empty_indices = [i for i, s in enumerate(normalized) if not token_sets[s.index]]
        no_text = [
            i + 1
            for i in empty_indices
            if not normalized[i].non_empty_fields and not normalized[i].title.strip()
        ]
        text_but_no_token = [i + 1 for i in empty_indices if i + 1 not in no_text]

        reason_parts = [
            f"扫描 {len(normalized)} {unit}，其中 {len(empty_pages)} {unit}的 token 集合为空，"
            f"{unit}间相似度无定义（0/0，Jaccard 的分母是并集）"
        ]
        if no_text:
            reason_parts.append(
                f"其中 {len(no_text)} {unit}**没有任何文本**（标题与正文皆空）"
                f"⇒ 确定可判的产物侧事实：第 {', '.join(map(str, no_text))} {unit}"
            )
        if text_but_no_token:
            reason_parts.append(
                f"其中 {len(text_but_no_token)} {unit}**有文本但分词后无 token**"
                f"（本判据的分词口径未覆盖该文本，属判据侧缺口）："
                f"第 {', '.join(map(str, text_but_no_token))} {unit}"
            )
        reason_parts.append(
            "按宪法 6.5 fail-closed 不得视为通过 —— 无法对涉及这些"
            f"{unit}的 {unit}对作相似度判定"
        )
        return make_check_result(CHECK_NAME, "not_checked", "；".join(reason_parts))

    hits: list[str] = []
    max_ratio = 0.0
    max_pair: tuple[int, int] | None = None
    for left_index, right_index in combinations(sorted(token_sets), 2):
        ratio = jaccard(token_sets[left_index], token_sets[right_index])
        if ratio > max_ratio:
            max_ratio, max_pair = ratio, (left_index + 1, right_index + 1)
        if ratio >= THRESHOLD:
            hits.append(
                f"第{left_index + 1}{unit} ↔ 第{right_index + 1}{unit} · 重复度 {ratio:.3f}"
                f"（阈值 ≥{THRESHOLD:.2f} 即拒）"
            )

    pair_count = len(normalized) * (len(normalized) - 1) // 2

    # ★KI-2：节内重复（同 section 内完全一致 / 高相似句段）——
    # 节间判据看不见「一节里把一段话复制三遍」，必须在此显式标注。
    # ★D-6：节内重复只对散文产物判 —— xlsx/chart 的结构性重复不是复读段。
    intra_hits = (
        intra_section_duplicates(normalized, unit=unit)
        if kind is None or kind in _INTRA_SECTION_KINDS
        else []
    )

    if hits or intra_hits:
        detail_parts: list[str] = []
        if hits:
            detail_parts.append(
                f"{len(hits)}/{pair_count} 对{unit}重复度 ≥ {THRESHOLD:.2f}"
                f" （最高 {max_ratio:.3f}，第{max_pair[0]}{unit} ↔ 第{max_pair[1]}{unit}）"
            )
        if intra_hits:
            detail_parts.append(
                f"{len(intra_hits)} 处{unit}内重复（同一{unit}里复制句段；"
                f"完全一致阈值 ≥{SECTION_DUP_MIN_CHARS} 字，"
                f"高相似阈值 ≥{SECTION_DUP_SIMILARITY:.2f} 且 ≥{SECTION_DUP_MIN_SIMILAR_CHARS} 字）"
            )
        return make_check_result(
            CHECK_NAME,
            "fail",
            "；".join(detail_parts),
            list(hits) + intra_hits,
        )

    if pair_count == 0:
        return make_check_result(
            CHECK_NAME,
            "pass",
            f"产物只有 1 {unit}，不存在{unit}间重复的可能（无{unit}对可比）",
        )

    return make_check_result(
        CHECK_NAME,
        "pass",
        f"{pair_count} 对{unit}全部低于阈值（最高 {max_ratio:.3f}"
        f"{f'，第{max_pair[0]}{unit} ↔ 第{max_pair[1]}{unit}' if max_pair else ''}）",
    )
