"""W1 材料骨架剥离 —— **只作用于生成侧**（模型看到什么），门禁仍读 raw。

## 为什么要有这一层（P1-C / P1-D 的根因）

一批网页存档材料（人民网 / 党网等）在正文前后夹着**站点骨架**：频道导航条、
合作网站名单、播放器脚本行、版权/备案页脚，以及正文之后的「推荐阅读」编号列表。
模型会把这些行当成「材料原文」抄进产物：

* P1-C：059 / 062 / 186 把**合作网站名单**拼进正文（机构名堆成一页）；
* P1-D：060 / 175 / 191 的「材料开篇的原文为「…」」取到了**导航条 / 页脚**；
* 附带：062 的 `12380`、175 的 `2023`、9 篇 docx 的 `828/12380` 这类
  **唯一出处是骨架**的数字会被一并抄进产物。

W1 的做法是**只改「模型看到什么」**：把骨架行从**生成侧输入视图**里去掉，
让模型可写的事实成为门禁可溯源事实的**子集** —— 只减少「编译即失败」，
不会制造新的 provenance fail。

## ★★注入面（谁可以调本模块，谁禁止）

| 读取器 | 允许？ | 理由 |
|---|---|---|
| `model.runtime.item_to_content`（主生成 prompt 的材料视图） | ✅ | 生成侧 |
| `orchestration.numbers.materials_text_from_dir`（合计节） | ✅ | 生成侧 |
| `orchestration.dispatch` 的补写 `material`（补页层 prompt + 取舍基线） | ✅ | 生成侧 |
| `topup_expand.material_chunks` / `build_expand_prompt` / `build_table_prompt` | ✅ | 生成侧（幂等，重复调用无副作用） |
| `gates.report._read_materials_dir`（`provenance` / `arithmetic`） | ❌ **禁止** | 那是**放宽门禁**，不是 W1 |

⚠️ `runtime.read_material_texts()` 本身**不剥离** —— `cli.py` 用它做「材料是否够长」
的入口判定（`MIN_MATERIAL_CONTENT_CHARS`），那里必须看原始字节；剥离发生在
**拼接提示词之前**的调用点。

## 规则（三条，全部确定性；与 199 份材料普查脚本逐条一致）

1. **N**：站内导航 / 功能条（含 `showPlayer(` 播放器脚本行、合作网站名单及其换行残留）；
2. **F**：页脚（版权、备案号、举报电话/邮箱、许可证、责任编辑、扫码引导、报社概况…）；
3. **L**：正文末段（最后一条 ≥40 字且以「。」结尾的行）之后、首个页脚行之前的
   **连续 ≥3 条**「1–2 位编号 + 短标题（≤40 字、无句号）」列表 —— 判为「推荐阅读」整段丢。

另有 4 条**换行残留**规则（`NAV_RULES` 里的 4 个整行匹配）：合作网站名单与顶部产品条
在存档里被换行拆开后，会留下 `中共中央党史和文献研究院` 这类 12 字残行 —— 若不清掉，
剥离后首行就变成它，P1-D 只是换了一个串。

## 误报控制（实测）

同一套规则在 199 份材料上的普查：**误报 0**（`063` 是真空材料 = 真阳性；
`142` 剥离 0 行、剥离前后**逐字节相同**）。本模块对「0 行剥离」的输入
**原样返回**（不重排、不动行尾），保证零剥离样本的字节不被本层改动。
"""

from __future__ import annotations

import re
from typing import Any

__all__ = [
    "strip_skeleton",
    "strip_skeleton_report",
    "looks_like_skeleton",
    "strip_for_prompt",
    "strip_enabled",
    "STRIP_ENV",
]

# ---------------------------------------------------------------------------
# 规则表（与 reviews/.../w1-regression-matrix/scripts/scan_skeleton_199.py 同源）
# ---------------------------------------------------------------------------

#: **N** 站内导航 / 页面功能条。逐条给出「为什么算骨架」。
NAV_RULES: tuple[tuple[str, str], ...] = (
    (r"^党政\s*党网", "顶部频道条：党政 党网 · 时政 …"),
    (r"^要闻\s*经济", "顶部频道条：要闻 经济 …"),
    (r"^互动\s*领导留言板", "顶部频道条：互动 领导留言板 …"),
    (r"^观点\s*社论", "顶部频道条：观点 社论 …"),
    (r"^可视化\s*视频", "顶部频道条：可视化 视频 …"),
    (r"^地方\s*京\s*津\s*冀", "顶部频道条：地方 京 津 冀 …"),
    (r"^人工智能\s*传播内容认知", "顶部产品条：人工智能 传播内容认知 …"),
    (r"^合作网站", "页脚合作网站名单（P1-C 的机构名单来源）"),
    (r"^中共中央党史和文献研究院$", "合作网站名单的换行残留"),
    (r"^文化企业社会责任报告发布平台$", "合作网站名单的换行残留"),
    (r"^“人民消费”中消协教育课堂$", "合作网站名单的换行残留"),
    (r"^传播内容认知全国重点实验室$", "顶部产品条的换行残留"),
    (r"^showPlayer\(", "播放器脚本行（P1-D 的「材料开篇」来源之一）"),
    (r"scriptId\s*:", "播放器脚本行"),
    (r"videoInfo\s*:", "播放器脚本行"),
)

#: **F** 页脚。逐条给出理由。
FOOTER_RULES: tuple[tuple[str, str], ...] = (
    (r"^人民日报社概况", "页脚：报社概况栏目"),
    (r"举报电话", "页脚：举报电话"),
    (r"举报邮箱", "页脚：举报邮箱"),
    (r"^人民网服务邮箱", "页脚：服务邮箱"),
    (r"违法和不良信息", "页脚：违法和不良信息声明"),
    (r"互联网新闻信息服务许可证", "页脚：许可证号"),
    (r"信息网络传播视听节目许可证", "页脚：许可证号"),
    (r"网络文化经营许可证", "页脚：许可证号"),
    (r"增值电信业务经营许可证", "页脚：许可证号"),
    (r"广播电视节目制作经营许可证", "页脚：许可证号"),
    (r"网络出版服务许可证", "页脚：许可证号"),
    (r"京ICP", "页脚：ICP 备案号"),
    (r"京公网安备", "页脚：公安备案号"),
    (r"版权所有", "页脚：版权声明"),
    (r"Copyright\s*©", "页脚：版权声明（英文）"),
    (r"^关注\s*微信微博快手", "页脚：关注引导条"),
    (r"^责任编辑", "页脚：责任编辑署名"),
    (r"^扫一扫", "页脚：扫码引导"),
)

_NAV_RE: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), why) for pattern, why in NAV_RULES
)
_FOOTER_RE: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), why) for pattern, why in FOOTER_RULES
)

#: **L** 正文后的连续编号资讯列表。
#:   · 1–2 位编号 + 紧跟非数字字符（避免把 `2026年` / `12380` 当编号）
#:   · 行长 ≤ 40、无句号（标题而非正文）
#:   · 只有**连续 ≥3 行**才整体判为列表（避免误杀正文里偶发的编号行）
DIGEST_HEAD = re.compile(r"^\d{1,2}(?=[^\d])\s*\S")
DIGEST_MAX_LEN = 40
DIGEST_MIN_RUN = 3


def _is_digest_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped or len(stripped) > DIGEST_MAX_LEN or "。" in stripped:
        return False
    return bool(DIGEST_HEAD.match(stripped))


def _last_body_index(lines: list[str]) -> int:
    """最后一条「长正文行」：≥40 字且以句号结尾。之后才允许判推荐列表。"""
    last = -1
    for index, line in enumerate(lines):
        stripped = line.strip()
        if len(stripped) >= 40 and stripped.endswith("。"):
            last = index
    return last


def _tail_only(run: list[int], lines: list[str], drop: dict[int, str]) -> bool:
    """列表必须位于材料尾部：其后的所有非空行只能是已判定的页脚行（F）。

    防止把正文 / 财报里的连续编号行（如 142 的「1.重新计量…」）当推荐列表剥掉。
    """
    for index in range(run[-1] + 1, len(lines)):
        if not lines[index].strip():
            continue
        if drop.get(index) == "F":
            continue
        return False
    return True


def _classify(text: str) -> dict[int, str]:
    """返回 `{行号: 类别}`，类别 ∈ `N` / `F` / `L`。"""
    lines = text.splitlines()
    drop: dict[int, str] = {}

    # N / F：逐行关键词（只对非空行）
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        for regex, _why in _NAV_RE:
            if regex.search(stripped):
                drop[index] = "N"
                break
        if index in drop:
            continue
        for regex, _why in _FOOTER_RE:
            if regex.search(stripped):
                drop[index] = "F"
                break

    # L：正文末行之后、第一条页脚行之前的连续编号行
    last_body = _last_body_index(lines)
    if last_body >= 0:
        first_footer = min(
            (index for index, cls in drop.items() if cls == "F"), default=len(lines)
        )
        index = last_body + 1
        while index < first_footer:
            if index in drop or not _is_digest_line(lines[index]):
                index += 1
                continue
            cursor, run = index, []
            while cursor < first_footer:
                if cursor in drop or not lines[cursor].strip():
                    # 空行/已判定骨架行不打断列表：材料每条之间有空行
                    cursor += 1
                    continue
                if _is_digest_line(lines[cursor]):
                    run.append(cursor)
                    cursor += 1
                    continue
                break
            if len(run) >= DIGEST_MIN_RUN and _tail_only(run, lines, drop):
                for position in run:
                    drop[position] = "L"
                index = cursor
            else:
                index = cursor + 1
    return drop


def looks_like_skeleton(text: str) -> bool:
    """该材料是否含任何被判定的骨架行（供调用方决定是否记录统计）。"""
    return bool(_classify(text or ""))


def strip_skeleton_report(text: str) -> tuple[str, dict[str, Any]]:
    """剥离骨架并返回 `(清理后文本, 统计)`。

    统计形状（供 `run.log` / 复算用，**不是判据**）：

        {"dropped": 9, "N": 3, "F": 5, "L": 1, "kept_chars": 812, "raw_chars": 990}

    ★**零剥离时返回原对象**（`cleaned is text`）—— 保证「没有骨架的材料」
    在生成侧与本层引入前**逐字节相同**（142 类样本的零损伤断言）。
    """
    raw = text or ""
    drop = _classify(raw)
    if not drop:
        return text, {
            "dropped": 0,
            "N": 0,
            "F": 0,
            "L": 0,
            "kept_chars": len(raw),
            "raw_chars": len(raw),
        }
    lines = raw.splitlines()
    kept = "\n".join(line for index, line in enumerate(lines) if index not in drop)
    # ★剥离后**去掉首尾空行**：网页存档的导航块后面常跟一整串空行，
    #   若保留，「材料开篇」会取到空行（P1-D 只是从「导航条」换成「空串」）。
    #   只在**确有剥离**时做（零剥离仍逐字节原样返回）。
    kept = kept.strip("\n")
    stats = {
        "dropped": len(drop),
        "N": sum(1 for cls in drop.values() if cls == "N"),
        "F": sum(1 for cls in drop.values() if cls == "F"),
        "L": sum(1 for cls in drop.values() if cls == "L"),
        "kept_chars": len(kept),
        "raw_chars": len(raw),
    }
    return kept, stats


#: ★ki7b 生产开关（2026-11-05 实测后加）：**默认关闭**。
#:
#: 关掉的理由不是「剥离错了」，而是**模型还没准备好**：ki7b 全量 199 实测，
#: 开启后 buildable 192→189、deliverable 143→137，其中 4 例 pptx 退化为
#: `exit 3`（模型对清洗后的短材料返回空 items）——那是硬 UX 退化，用户拿不到产物。
#: 单变量对照（基线代码 + 预清洗材料）逐例复现同一结果，证明退化来自材料本身，
#: 不是注入代码写错。故：能力与证据保留，默认不启用；ki7c 修好「短材料空 items
#: 兜底」后，把 `BONSAI_MATERIAL_STRIP=1` 打开即可，无需改代码。
STRIP_ENV = "BONSAI_MATERIAL_STRIP"

_TRUTHY = frozenset({"1", "true", "yes", "on"})


def strip_enabled() -> bool:
    """W1 是否启用（读环境变量 `BONSAI_MATERIAL_STRIP`，默认 **False**）。"""
    import os

    return str(os.environ.get(STRIP_ENV, "")).strip().lower() in _TRUTHY


def strip_for_prompt(text: str) -> str:
    """★**生成侧材料的唯一入口**：开关关闭时原样返回（`is` 同一对象）。

    所有注入点都调它，不直接调 `strip_skeleton` —— 这样「开/关」只有一处判据，
    两臂可以钉在**同一个 commit** 上对比（ki7b 的复现口径）。
    """
    if not text or not strip_enabled():
        return text
    return strip_skeleton(text)


def strip_skeleton(text: str) -> str:
    """剥离材料骨架（生成侧专用）。零剥离时**原样返回**同一个字符串对象。"""
    return strip_skeleton_report(text)[0]
