r"""真表格 / 真图形门禁（FR-016 / 契约检查项 `real_table`）。

## 为什么需要它（旧项目最刺眼的缺陷）

旧项目实测（`/data/minicpm-agent拉取/reports/DELIVERY.md:59`）：

```
表类 48/48 真表格（基线 0/344）、管道符 0（基线 40/344）
```

**基线 0/344** —— 344 份标注为"表格"的 docx 里，**没有一份**含真表格对象；
40 份把 markdown 表格的**管道符 `|` 直接泄漏进了正文**
（`experiments/needle_v4/EXPERIMENTS.md:119`：`0/344 真表格（40 份 markdown 管道符泄漏）`）。
读者在 Word 里看到的是 `季度 | 收入 | 毛利率` 这样一行纯文本，**不是表格**。

FR-016 因此明确："请求要求表格/图表时，必须产出**真表格对象 / 真图形**，
不得用纯文本伪装。"

## 判据：查 OOXML 原文，而不是问写入器

"真表格"在 OOXML 里有**唯一确定的物证**：

| 期望 | OOXML 物证 | 检查方式 |
|---|---|---|
| 真表格 | `<p:graphicFrame>` 内嵌 `<a:tbl>` | zip 内读 `ppt/slides/slideN.xml`，找 `a:tbl` |
| 真图形 | `<p:graphicFrame>` 的 `graphicData@uri` 指向 chart part | 同上，另经 `_rels` 找 `ppt/charts/chartN.xml` |

**为什么不用 `python-pptx` 的 `shape.has_table`**：那是"写入器自己写的它自己读"，
写入器若有缺陷（比如把表格写成文本框），它同样会一致地读错。
本项目已因此踩过坑 —— `plan.md` R-13 记录的"契约旁路"就是这个模式。
读 **zip 里的 XML 原文**是独立于写入器的第二条证据链
（与 `pptx_writer.read_slide_xml_views()` 同思路）。

## 假表格怎么抓（FR-016 的另一半）

真正的违约形态不是"有真表格"，而是**该有表格时没有**。三种可判定的伪装：

1. **管道符表格**（旧项目 40/344 的真身）：某页文本里出现 markdown 表格分隔行
   `|---|---|` 或"同一行里 ≥2 个 `|` 且存在对齐分隔"，却**没有** `<a:tbl>`。
2. **制表符/多空格对齐**：一行里用 `\t` 或连续 3+ 空格分成 ≥3 列，且该页无 `<a:tbl>`。
   —— 这是"用等宽字体假装表格"的形态。
3. **table 页没有表格**：页型 `kind == "table"`（写入器按 C-7 流程给页型打了标）
   却没有 `<a:tbl>` —— 页型声明与产物不符。

对应地，**chart 页没有真图形**也算 `real_table` 违约（同一 FR-016，同一检查项）。

## 适用性（**不适用就必须 not_checked，不能 not_applicable 之外自造状态**）

契约 `CheckResult.status` 只有 `pass`/`fail`/`not_checked` 三种，**没有"不适用"**。
所以：

- 产物**不是 pptx/docx/xlsx** → `not_checked`，但**理由分两类，不得混为一谈**（R-54 的教训）：
  - **`.svg`** → **概念不适用**：矢量图形没有文档流的"表格/单元格/页"，
    本判据对它**永远不会有**（**不是**"等 T053"）。⚠️ 但 `.svg` 的 `<text>` 层
    **可以**承载伪装表格，而本判据不读它 → **该盲区当前无门禁兜底**，如实记录。
  - **`.xlsx`** → **★已实现**（task-58，见 `inspect_xlsx` / `_check_xlsx`）。
    ⚠️ 本模块的注释曾经写着「本判据对 xlsx 尚未实现」，**那句现在是假话** ——
    **R-79 的又一次实例**（交付一件东西，会让别人文件里以"它还没做"为前提的
    理由文本同时失效）。故此处按**当前真实状态**改写。
  **两者都不得返回 pass**（宪法 6.5 fail-closed）。
- **docx** → **已实现**（`_check_docx`，全文档口径）：`<w:tbl>`==0 且正文出现 markdown
  管道伪装 → `fail`；有真表格 → pass **但留痕**（R-53 已知盲区）；两者皆无 → `not_checked`
  **并报扫描量**（R-54）。
- **xlsx** → **已实现**（`_check_xlsx`，逐工作表口径）：读 `xl/worksheets/sheetN.xml`
  的 `<row>/<c>` 原文，判「工作簿里有没有真表格**网格**」；某格的文本本身是
  markdown/空白对齐表格 ⇒ `fail`。**xlsx 侧不复刻 docx 的 R-53 盲区**（见 `_check_xlsx`）。
- **没有页型信息**（拿不到 `cSld@name`）→ 仍可判"存在真表格/真图形"，
  但**无法判定"该有没有"** → 视情况 `not_checked`（见 `check()` 的分支注释）。

## fail-closed

- 产物不存在 / 不是合法 zip / 读不出 slide xml → **`not_checked`**（不得当 pass）。
- 产物不存在时**绝不**返回 `pass`（那等于"没检查就放行"）。
"""

from __future__ import annotations

import re
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from bonsai_office.config import XLSX_MIN_TABLE_COLUMNS, XLSX_MIN_TABLE_ROWS
from bonsai_office.gates.placeholder import make_check_result

#: 契约 `CheckResult.name` 枚举值。
CHECK_NAME = "real_table"

#: OOXML 命名空间（本模块按**原文**解析，故显式写全，不依赖 python-pptx）。
_P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

_A_TBL = "{%s}tbl" % _A_NS

#: WordprocessingML（docx）命名空间 —— 同样按**原文**解析，不依赖 `python-docx`。
#: ⚠️ 只读 zip 原文这件事是**结构性**的，不是纪律：`docx_writer.read_doc_xml_views`
#: 会把 `<w:tbl>` 摊平成文本行，**承载不了结构物证**（见 R-51 的记录）。
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W_BODY = "{%s}body" % _W_NS
_W_T = "{%s}t" % _W_NS
_W_TBL = "{%s}tbl" % _W_NS

#: 本判据**不扫**的 docx 部件（R-51：必须报告"判据没覆盖什么"，
#: 否则将来写入器加了页眉页脚，报告不会暴露"判据没跟上"）。
_UNSCANNED_DOCX_PART_RE = re.compile(
    r"^word/(?:header\d*|footer\d*|footnotes|endnotes)\.xml$"
)

#: SpreadsheetML（xlsx）命名空间 —— 同样按 **zip 原文** 解析。
#:
#: ## ★为什么 xlsx 也**不**复用 `xlsx_writer.read_sheet_views()`
#:
#: 本模块开头那条原则在这里**恰好反过来**适用：
#:
#: > 「**为什么不用 `python-pptx` 的 `shape.has_table`**：那是"写入器自己写的它自己读"，
#: > 写入器若有缺陷…它同样会一致地读错。」
#:
#: `xlsx_writer.render_sheet()` 用 **openpyxl 写**，而 `read_sheet_views()` 用
#: **openpyxl 读** —— **同一个库**。若该库对某结构（如 `inlineStr` 单元格、
#: 合并单元格、公式缓存值）有读写一致的偏差，两条链会**一起错**，
#: 而判据仍会绿（**R-90：同错同绿**）。⇒ 本模块走**原文**这条独立链。
#:
#: ⚠️ 但 `read_sheet_views()` 仍被本判据的**前提**使用（测试里断言两条链一致），
#: 且它确实是"从落盘文件回读"，只是**与写入器共用实现**，故不作为本判据的物证源。
_S_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_S_ROW = "{%s}row" % _S_NS
_S_C = "{%s}c" % _S_NS
_S_V = "{%s}v" % _S_NS
_S_IS = "{%s}is" % _S_NS
_S_T = "{%s}t" % _S_NS
_S_SHEET = "{%s}sheet" % _S_NS
_SI = "{%s}si" % _S_NS

#: `xl/workbook.xml` 里 `<sheet>` 的关系命名空间属性名（`r:id`）。
_R_ID = "{%s}id" % _R_NS

#: `graphicData@uri` 的后缀（与 `pptx_writer` 同口径）。
_URI_TABLE = "table"
_URI_CHART = "chart"

#: Markdown 表格分隔行：`|---|---|`、`:--:`、`--- | ---`。
_ALIGN_ROW_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")

#: 用制表符或多空格分列的一行（≥2 个分隔符 = ≥3 列）。
#: 要求每列都有非空内容，避免把"缩进"和"省略号"误判成表格。
_COLUMN_SPLIT_RE = re.compile(r"\t+|\s{3,}")


def _slide_parts(archive: zipfile.ZipFile) -> list[tuple[str, str]]:
    """按页码顺序返回 `(slide part 名, rels part 名)`。"""
    names = [
        n for n in archive.namelist()
        if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)
    ]
    names.sort(key=lambda n: int(re.search(r"(\d+)", n.split("/")[-1]).group(1)))
    return [
        (n, f"ppt/slides/_rels/{n.split('/')[-1]}.rels") for n in names
    ]


def _decode_csld_name(raw: str | None) -> tuple[str, str]:
    """解析 `cSld@name` → `(slide_kind, layout_name)`。

    ⚠️ **必须复用 `pptx_writer.decode_csld_name()`，不要自己写一份**。
    首版本函数按 `pptx-<kind>-<layout>` 的分隔符猜测格式，而写入器真实格式是
    `<kind>/<layout>`（`CSLD_NAME_SEP = "/"`）—— 结果 `"table/title_table"`
    被解析成 kind=`"table/title_table"`，判据①（页型声明 vs 物证）
    **永远不会触发**。这是负对照 `test_declared_table_page_without_table_fails`
    当场抓出来的：删掉 `<a:tbl>` 后门禁仍判 `not_checked` 而非 `fail`。

    这类"两处各写一份解析"正是旧项目五处词表漂移的同型缺陷，故此处**委托**而非重写。
    """
    from bonsai_office.artifacts.pptx_writer import decode_csld_name

    return decode_csld_name(raw)


def _has_real_chart(archive: zipfile.ZipFile, rels_part: str) -> bool:
    """该页是否通过 `_rels` 连到真实 chart part（`ppt/charts/chartN.xml` 存在）。"""
    try:
        rels_xml = archive.read(rels_part)
    except KeyError:
        return False
    from lxml import etree

    try:
        root = etree.fromstring(rels_xml)
    except Exception:  # noqa: BLE001 —— rels 坏掉 = 无法确认，按"没有"处理并由上层判
        return False
    for rel in root.iter("{%s}Relationship" % _REL_NS):
        if rel.get("Type", "").endswith(_URI_CHART):
            target = rel.get("Target", "")
            if not target:
                continue
            # Target 是相对 slide 的路径（如 `../charts/chart1.xml`）
            resolved = target.replace("../", "ppt/").lstrip("/")
            if resolved in archive.namelist():
                return True
    return False


def _looks_like_fake_table(fields: Sequence[str]) -> list[str]:
    """在一页的文本字段里找**用纯文本伪装的表格**。返回命中原文列表。"""
    hits: list[str] = []
    for field in fields:
        text = field or ""
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            # ① Markdown 对齐分隔行（`|---|---|`）—— 旧项目 40/344 的物证形态
            if _ALIGN_ROW_RE.match(stripped):
                hits.append(f"markdown 表格分隔行：{stripped[:60]!r}")
                continue
            # ② 同一行 ≥2 个管道符且两侧都有内容 = markdown 行
            if stripped.count("|") >= 2 and _pipe_columns(stripped) >= 3:
                hits.append(f"管道符伪装表格：{stripped[:60]!r}")
                continue
            # ③ 制表符/多空格分成 ≥3 列且都有内容
            cells = [c for c in _COLUMN_SPLIT_RE.split(stripped) if c.strip()]
            if len(cells) >= 3 and _COLUMN_SPLIT_RE.search(stripped):
                hits.append(f"空白对齐伪装表格：{stripped[:60]!r}")
    return list(dict.fromkeys(hits))


def _pipe_columns(line: str) -> int:
    """管道符分列后的**非空列数**（首尾的空列不计）。"""
    parts = line.split("|")
    if parts and not parts[0].strip():
        parts = parts[1:]
    if parts and not parts[-1].strip():
        parts = parts[:-1]
    return sum(1 for p in parts if p.strip())


def inspect_pptx(path: Path) -> dict[str, Any] | None:
    """读取 pptx 的 OOXML 原文，返回逐页物证。`None` = 无法读取。

    返回结构：
        {"pages": [{"index": int, "kind": str, "tables": int, "charts": int,
                    "fake_table_hits": [str], "fields": [str]}, ...]}
    """
    if not path.exists() or not path.is_file():
        return None
    if path.suffix.lower() != ".pptx":
        return None

    from lxml import etree

    try:
        with zipfile.ZipFile(path) as archive:
            pages: list[dict[str, Any]] = []
            for index, (slide_part, rels_part) in enumerate(_slide_parts(archive)):
                try:
                    root = etree.fromstring(archive.read(slide_part))
                except Exception:  # noqa: BLE001
                    return None

                csld = root.find("{%s}cSld" % _P_NS)
                kind, _layout = _decode_csld_name(
                    csld.get("name") if csld is not None else None
                )

                tables = len(root.findall(".//" + _A_TBL))
                charts = 1 if _has_real_chart(archive, rels_part) else 0

                # 收集本页全部 `<a:t>` 文本（**只有真会渲染的文本节点**）
                fields: list[str] = []
                for node in root.iter():
                    if not isinstance(node.tag, str):
                        continue
                    if node.tag.rsplit("}", 1)[-1] == "t" and node.text and node.text.strip():
                        fields.append(node.text)

                pages.append(
                    {
                        "index": index,
                        "kind": kind,
                        "tables": tables,
                        "charts": charts,
                        "fake_table_hits": _looks_like_fake_table(fields),
                        "fields": fields,
                    }
                )
            return {"pages": pages}
    except (zipfile.BadZipFile, OSError):
        return None


def inspect_docx(path: Path) -> dict[str, Any] | None:
    """读取 docx 的 OOXML 原文，返回物证。`None` = 无法读取。

    ⚠️ **这是独立于 `docx_writer` 的第二条证据链，且是【结构性】独立**：
    `docx_writer.read_doc_xml_views()` 把 `<w:tbl>` **摊平成文本行**
    （`rows = _xml_table_rows(child)` 后 `extend` 进 `fields`），
    其返回类型 `DocRoundTripView` 也只有 `index/kind/title/paragraphs/text`
    —— **承载不了"这里有个真表格对象"这个结构事实**。
    故本函数**不复用**它，而是自己读 zip 原文（与 `inspect_pptx` 同思路）。

    返回结构：
        {"total_tables": int,          # 全文档 `<w:tbl>` 计数（**全文档口径**）
         "texts": [str],               # 全部非空 `<w:t>` 文本（**只扫 document.xml**）
         "unscanned_parts": [str],     # 存在但未扫的 header/footer/footnote 部件
         "fake_table_hits": [str]}     # 纯文本伪装表格的命中原文
    """
    if not path.exists() or not path.is_file():
        return None
    if path.suffix.lower() != ".docx":
        return None

    from lxml import etree

    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if "word/document.xml" not in names:
                return None
            root = etree.fromstring(archive.read("word/document.xml"))
    except (zipfile.BadZipFile, OSError, etree.XMLSyntaxError):
        return None
    except Exception:  # noqa: BLE001 —— 任何解析异常都按"读不出"处理（fail-closed）
        return None

    total_tables = len(root.findall(".//" + _W_TBL))
    texts = [
        node.text
        for node in root.iter(_W_T)
        if node.text and node.text.strip()
    ]
    # ⚠️ R-51：如实报告"判据没覆盖哪些部件"（当前写入器不产页眉页脚，
    # 但将来若加了，报告会自动暴露这一点，而不是静默地继续只扫正文）。
    unscanned = sorted(n for n in names if _UNSCANNED_DOCX_PART_RE.match(n))

    # ⚠️ R-53：**豁免条件必须与要抓的缺陷条件区分**。
    # "全文档存在 `<w:tbl>`" 是**充分**豁免吗？**不是** —— 实测可造出
    # 「有 1 个真表格 **且** 另有 markdown 管道文本原样印给读者」的产物
    # （`<w:tbl>=1` 且含 `|` 的 `<w:t>` = 3）。故此处**必须**在豁免时留下痕迹，
    # 否则就是 R-41 所说的"不留痕的判定"。
    fake_hits: list[str] = []
    if total_tables == 0:
        for text in texts:
            fake_hits.extend(_looks_like_fake_table([text]))
        fake_hits = list(dict.fromkeys(fake_hits))

    return {
        "total_tables": total_tables,
        "texts": texts,
        "unscanned_parts": unscanned,
        "fake_table_hits": fake_hits,
    }


def _sheet_parts(archive: zipfile.ZipFile) -> list[tuple[str, str]]:
    """按**工作簿里的顺序**返回 `(工作表名, sheet part 名)`（T058）。

    ⚠️ 不能靠"`sheet1.xml` 就是第 1 张表" —— 那个编号由写入器分配，
    与工作簿里的呈现顺序、以及用户看到的名字都**没有保证关系**。
    故按 OOXML 的正规路径走：`xl/workbook.xml` 的 `<sheet name r:id>` +
    `xl/_rels/workbook.xml.rels` 的 `Id → Target` 映射。
    """
    from lxml import etree

    if "xl/workbook.xml" not in archive.namelist():
        return []
    root = etree.fromstring(archive.read("xl/workbook.xml"))

    targets: dict[str, str] = {}
    rels_part = "xl/_rels/workbook.xml.rels"
    if rels_part in archive.namelist():
        rels = etree.fromstring(archive.read(rels_part))
        for rel in rels.iter("{%s}Relationship" % _REL_NS):
            rid, target = rel.get("Id", ""), rel.get("Target", "")
            if rid and target:
                targets[rid] = target

    parts: list[tuple[str, str]] = []
    for sheet in root.iter(_S_SHEET):
        name = sheet.get("name", "")
        target = targets.get(sheet.get(_R_ID, ""), "")
        if not target:
            continue
        # Target 相对 `xl/`（如 `worksheets/sheet1.xml`，也可能是 `/xl/...` 绝对形式）
        part = target.lstrip("/") if target.startswith("/") else "xl/" + target
        part = part.replace("xl/../", "")
        if part in archive.namelist():
            parts.append((name, part))
    return parts


def _shared_strings(archive: zipfile.ZipFile) -> list[str]:
    """`xl/sharedStrings.xml` 的文本表（**没有该部件时返回空表**）。

    ⚠️ 本仓库的写入器产 `inlineStr`（实测真实产物**无** sharedStrings 部件），
    但 `real_table` 读的是**任意** xlsx —— 模型/其他工具产出的工作簿可能用共享字符串。
    只处理 `inlineStr` 会把那些产物**全部读成空** ⇒ 判据对它们静默失效。
    """
    from lxml import etree

    part = "xl/sharedStrings.xml"
    if part not in archive.namelist():
        return []
    root = etree.fromstring(archive.read(part))
    values: list[str] = []
    for si in root.iter(_SI):
        values.append("".join(node.text or "" for node in si.iter(_S_T)))
    return values


def _cell_text(cell: Any, shared: Sequence[str]) -> str:
    """取一个 `<c>` 单元格的**显示文本**（覆盖四种存储形态）。"""
    kind = cell.get("t", "")
    if kind == "inlineStr":
        node = cell.find(_S_IS)
        if node is None:
            return ""
        return "".join(text.text or "" for text in node.iter(_S_T))
    value = cell.find(_S_V)
    raw = "" if value is None or value.text is None else value.text
    if kind == "s":
        # 共享字符串：`<v>` 是**索引**
        try:
            index = int(raw)
        except (TypeError, ValueError):
            return ""
        return shared[index] if 0 <= index < len(shared) else ""
    return raw


def inspect_xlsx(path: Path) -> dict[str, Any] | None:
    """读取 xlsx 的 OOXML 原文，返回**逐工作表**的结构物证。`None` = 无法读取。

    ## 返回结构

    ```python
    {"total_sheets": int,
     "sheets": [{"name": str, "part": str,
                 "rows": int,          # `<row>` 元素总数（含空行）
                 "nonempty_rows": int, # 至少有一个非空单元格的行数
                 "max_columns": int,   # 各非空行中**非空单元格数**的最大值
                 "cells": int,         # `<c>` 元素总数
                 "has_grid": bool,     # ≥XLSX_MIN_TABLE_ROWS 行 × ≥XLSX_MIN_TABLE_COLUMNS 列
                 "fake_table_hits": [str]}],  # 该表**单元格文本**里的伪装表格命中
     "texts": [str]}                      # 全部非空单元格文本（供上层判据复用）
    ```

    ## 为什么 `max_columns` 数的是「非空单元格」而不是「最大列号」

    一个表在 A 列与 C 列各有值、B 列空 —— 它**有 2 列数据**，不是 3 列。
    数列号会把"格式残留出来的空格"算成列宽，与"内容量"这个问题的语义不符。

    ## R-51：本函数**不扫**什么

    只读 `xl/worksheets/*.xml` 的单元格文本。**不读**：批注（`comments*.xml`）、
    图表（`xl/charts/*`）、图片、条件格式。⇒ "表格内容被塞进**批注或图表**里"
    这一形态本判据**看不见**（当前无门禁兜底，如实记录）。
    """
    if not path.exists() or not path.is_file():
        return None
    if path.suffix.lower() != ".xlsx":
        return None

    from lxml import etree

    try:
        with zipfile.ZipFile(path) as archive:
            parts = _sheet_parts(archive)
            if not parts:
                return None
            shared = _shared_strings(archive)
            sheets: list[dict[str, Any]] = []
            all_texts: list[str] = []
            for name, part in parts:
                try:
                    root = etree.fromstring(archive.read(part))
                except Exception:  # noqa: BLE001 —— 单张表坏了 = 整体读不出（fail-closed）
                    return None
                rows = list(root.iter(_S_ROW))
                nonempty_rows = 0
                max_columns = 0
                cells = 0
                fake_hits: list[str] = []
                for row in rows:
                    texts = [
                        _cell_text(cell, shared)
                        for cell in row.iter(_S_C)
                    ]
                    cells += len(texts)
                    nonempty = [t for t in texts if t.strip()]
                    if nonempty:
                        nonempty_rows += 1
                        max_columns = max(max_columns, len(nonempty))
                        all_texts.extend(nonempty)
                        # ★逐**单元格**判伪装（不是逐行拼接）——
                        # "表格被塞进一个格子里"在 xlsx 上就是这个形态。
                        fake_hits.extend(_looks_like_fake_table(nonempty))
                sheets.append({
                    "name": name,
                    "part": part,
                    "rows": len(rows),
                    "nonempty_rows": nonempty_rows,
                    "max_columns": max_columns,
                    "cells": cells,
                    "has_grid": (
                        nonempty_rows >= XLSX_MIN_TABLE_ROWS
                        and max_columns >= XLSX_MIN_TABLE_COLUMNS
                    ),
                    "fake_table_hits": list(dict.fromkeys(fake_hits)),
                })
    except (zipfile.BadZipFile, OSError, etree.XMLSyntaxError):
        return None
    except Exception:  # noqa: BLE001 —— 任何解析异常都按"读不出"处理（fail-closed）
        return None

    return {
        "total_sheets": len(sheets),
        "sheets": sheets,
        "texts": all_texts,
    }


_CELL_REF_RE = re.compile(r"^(?P<col>[A-Za-z]+)(?P<row>[0-9]+)$")


def _column_index(letters: str) -> int:
    """A1 记法的列字母 → 0 起的列号（`A`→0、`B`→1、`AA`→26）。"""
    index = 0
    for char in letters.upper():
        index = index * 26 + (ord(char) - ord("A") + 1)
    return index - 1


def _cell_number(cell: Any, shared: Sequence[str]) -> float | int | None:
    """一个 `<c>` 的**数值**；非数值（文本/布尔/错误/空）返回 `None`。

    ★为什么必须**只**取数值：`chart_data_points` 用它数"图表数据点"，
    而数据点是数字。表头文字（`片区`/`面积`）不是数据点 —— 把它算进去
    会让一个"只有表头"的图表被读成"有数据"（R-55 假绿）。

    ⚠️ `t="s"`（共享字符串）与 `t="inlineStr"` 是**文本**，一律 `None`；
    这与 `_cell_text()` 的取向**有意不同**（那个要显示文本，这个要数值）。
    """
    kind = cell.get("t", "")
    if kind in ("s", "inlineStr", "str", "b", "e"):
        return None
    value = cell.find(_S_V)
    raw = "" if value is None or value.text is None else value.text
    try:
        number = float(raw)
    except (TypeError, ValueError):
        return None
    # `nan`/`inf` 不是数据点（Excel 里它们是错误值），排除掉
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else number


def read_sheet_cells(path: Path) -> dict[str, dict[str, Any]] | None:
    """★`chart_data_points` 的 xlsx 提供者：**逐工作表**返回按位置排布的单元格**数值**。

    `None` = 无法读取（上层按宪法 6.5 fail-closed 记 `not_checked`）。

    ## 返回结构

    ```python
    {"<工作表名>": {"grid": [[值, ...], ...]}}   # grid[行-1][列-1]，缺格为 None
    ```

    ## ★为什么需要它（R-111 的第三个实例 —— Lead 补写）

    `gates/chart_data_points.py` 的 xlsx 分支（`_range_cells`）**早就写好了**，
    它的分析也是对的：openpyxl 的图表 part 里**只有引用**（`<numRef><f>`），
    真身在**工作表单元格**里 ⇒ 必须解引用去数，照搬 pptx 的 `numCache` 路径
    会把每个 xlsx 图表读成 0 个点 ⇒ 凭空 `fail`（R-55 误杀）。

    **但它调用的是 `real_table.read_sheet_cells(path)` —— 这个函数【不存在】。**
    而 `inspect_sheet_charts()` 外面包着 `except Exception: return None`，
    于是 `AttributeError` 被**吞成"读不出"** ⇒ 上层记 `not_checked`
    ⇒ **xlsx 仍不可交付，且没有任何测试会因此变红。**

    ⇒ 这是 **R-92 家族**：宽 `except` 把**编程错误**（AttributeError）
    伪装成**数据状况**（读不出）。两者的处置完全不同（前者该崩、后者该记 not_checked）。

    ## ★R-50：本函数**不新造**解析

    - 部件枚举 → `_sheet_parts()`（已有的工作表名 → part 映射）
    - 文本取值 → `_shared_strings()` + `_cell_text()`（已有的四种存储形态）
    - 本函数只**新增**一件事：把 `<c r="B2">` 的**位置**解析出来排成二维表。
      `inspect_xlsx()` 只报"行数/列数/文本"，**不带位置**，无法回答
      `'数据'!$B$2:$B$4` 这个引用指的是哪几个格子。

    ## R-51：本函数**不扫**什么

    只读 `xl/worksheets/*.xml`。**不读**批注、图表、图片 —— 与 `inspect_xlsx` 同界。
    """
    from lxml import etree

    if not path.exists() or not path.is_file():
        return None
    if path.suffix.lower() != ".xlsx":
        return None

    try:
        with zipfile.ZipFile(path) as archive:
            parts = _sheet_parts(archive)
            if not parts:
                return None
            shared = _shared_strings(archive)
            sheets: dict[str, dict[str, Any]] = {}
            for name, part in parts:
                try:
                    root = etree.fromstring(archive.read(part))
                except Exception:  # noqa: BLE001 —— 单张表坏了 = 整体读不出（fail-closed）
                    return None
                grid: list[list[Any]] = []
                for row in root.iter(_S_ROW):
                    # ★行号用 `r` 属性（可跳行）；缺失则按出现顺序追加
                    raw_row = row.get("r", "")
                    try:
                        row_index = int(raw_row) - 1
                    except (TypeError, ValueError):
                        row_index = len(grid)
                    while len(grid) <= row_index:
                        grid.append([])
                    target = grid[row_index]
                    for cell in row.iter(_S_C):
                        ref = _CELL_REF_RE.match(cell.get("r", "") or "")
                        if ref is None:
                            column_index = len(target)
                        else:
                            column_index = _column_index(ref.group("col"))
                        while len(target) <= column_index:
                            target.append(None)
                        target[column_index] = _cell_number(cell, shared)
                sheets[name] = {"grid": grid}
    except (zipfile.BadZipFile, OSError, etree.XMLSyntaxError):
        return None
    except Exception:  # noqa: BLE001 —— 任何解析异常都按"读不出"处理（fail-closed）
        return None

    return sheets


def _unscanned_note(info: dict[str, Any]) -> str:
    """R-51：如实记明判据**没扫**哪些部件（有才写）。"""
    parts = info["unscanned_parts"]
    if not parts:
        return ""
    return (
        f"；⚠️ 检测范围**不含**页眉/页脚/脚注（{len(parts)} 个部件未扫："
        f"{'、'.join(parts[:4])}{'…' if len(parts) > 4 else ''}）"
    )


def _check_docx(
    path: Path,
    *,
    request: str | None = None,
    constraints: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """docx 的真表格判定（FR-016）。

    **判据（全文档口径）**：全文档 `<w:tbl>` == 0 **且** 正文 `<w:t>` 里出现
    纯文本伪装表格 → `fail`。

    ## 为什么用「全文档」而不是「逐节」

    pptx 侧能用「逐页」是因为**页型声明可靠**（写在 `cSld@name` 里）。
    docx 侧**不可靠**：`doc_from_item` 有意把块统一折进 `content`
    （见 `R-52`：`KIND_STYLES` 声明了 6 种，生产路径只产 `content`/`cover`），
    故"声明 `table` 的节"在真实产物里**不存在** → 逐节判据永不触发（`R-51`）。
    **全文档口径反而【不依赖声明】**，与判据本身的定位一致。

    ## R-53：豁免必须留痕

    「全文档有 `<w:tbl>`」**不是**充分豁免 —— 实测可造出
    「有 1 个真表格 **且** 另有 markdown 管道文本原样印给读者」的产物。
    故豁免时**必须**在 detail 里写明"已跳过伪装检测"，让盲区可见，
    而不是静默返回 `pass`（`R-41`：不留痕的判定最危险）。
    """
    info = inspect_docx(path)
    if info is None:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"产物不是可解析的 docx（zip/OOXML 读取失败）：{path}",
        )

    total_tables = info["total_tables"]
    fake_hits = info["fake_table_hits"]
    unscanned = _unscanned_note(info)

    if total_tables == 0 and fake_hits:
        # 定位到**块级**：docx 没有"页"的概念（分页由排版引擎决定）。
        hits = [f"正文{h}" for h in fake_hits]
        return make_check_result(
            CHECK_NAME,
            "fail",
            f"命中 {len(hits)} 处纯文本伪装表格（FR-016：不得用纯文本伪装）"
            f"（全文档 `<w:tbl>` = 0，即无任何真表格对象）{unscanned}",
            hits,
        )

    if total_tables > 0:
        # ⚠️ R-53：豁免**必须留痕** —— 否则就是"静默盲区"。
        return make_check_result(
            CHECK_NAME,
            "pass",
            f"含 {total_tables} 个 `<w:tbl>` 真表格对象（FR-016）"
            f"；⚠️ 因存在真表格对象，已**跳过**纯文本伪装检测（R-53："
            f"实测『有真表格 + 另有 markdown 管道文本』可以同时存在，"
            f"本次未能区分，属本判据的已知盲区）{unscanned}",
        )

    # 全文档既无真表格、也无伪装文本：**不是 pass** —— 无法区分
    # 「本就无需表格」与「请求要了表格但没产出」。缺"请求是否要求表格"这一输入。
    #
    # ⚠️ **R-54（由本任务的 R-24② 负对照发现）**：`texts` 为空时**必须**说清
    # "扫了 0 个文本节点"，否则 detail 会把「抽取器坏了/文档无文本」与
    # 「扫了很多文本、确实没有伪装」说成同一句话。
    # 实测：把文本抽取改成恒返回 `[]` → 状态仍是 `not_checked`（fail-closed ✅）
    # 但 detail 说"缺少请求是否要求表格这一输入"—— **理由是错的**，
    # 真实原因是抽取器失效。这正是 R-25「红的原因不是那条防线」在非 fail 状态上的变体：
    # **状态正确、理由错误**，读者会去补"请求输入"而永远修不好它。
    scanned = len(info["texts"])
    scan_note = (
        f"★本次扫描了 **0** 个 `<w:t>` 文本节点（抽取器可能失效，或文档确实无文本）"
        if scanned == 0
        else f"（本次扫描 {scanned} 个 `<w:t>` 文本节点，均未命中伪装）"
    )
    # ★R-276（外部审查 B-7）：**请求输入已经接上了**，不再无条件 not_checked。
    #   判定表：
    #     请求要求表格 + 无真表 + 无伪装 ⇒ **fail**（要了没产出）
    #     请求未要求表格 / 没给请求          ⇒ not_checked（fail-closed，**绝不 pass**）
    # ★R-329（外部独立审查 P1-5）：**三态必须是唯一判据**。
    #   旧实现先调 `_request_wants_table()`（只看"表格"等关键词、**不识别否定词**）
    #   并**提前 return fail**，于是"不需要表格 / 不要表格 / 无需表格"这三种
    #   明确不要表的请求，只要文档里没有表就被判 **fail** —— 惩罚正确行为，
    #   而 R-292 的三态识别**根本没有机会执行**。
    #   实测（审查方提供）：`_request_table_intent` 三个都是 `declines`，
    #   但真实无表 docx 的 `check()` 三个都是 `fail`。
    #   ⇒ 现在只认 `_request_table_intent`，`wants` 才 fail。
    _intent = _request_table_intent(request, constraints)
    if _intent == "wants":
        return make_check_result(
            CHECK_NAME,
            "fail",
            f"请求要求产出表格（意图=wants），但全文档 `<w:tbl>` = 0 "
            f"且无纯文本伪装表格 ⇒ **要了却没产出**（FR-016）。{scan_note}{unscanned}",
        )
    if request is None:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"全文档既无 `<w:tbl>` 也无纯文本伪装表格：**未提供请求**"
            f"（缺少「请求是否要求表格」这一输入），"
            f"无法区分「本就无需表格」与「要了却没产出」。"
            f"{scan_note}"
            f"按宪法 6.5 fail-closed 记为未检查，不得视为通过{unscanned}",
        )
    return make_check_result(
        CHECK_NAME,
        "pass",
        f"请求未要求表格（意图={_intent}）⇒ 产物无表格不是缺陷（R-292）。"
        f"FR-016 的判据目标是「不得用纯文本伪装表格」，本次已核验该要求成立。"
        f"{scan_note}{unscanned}",
    )


def _check_xlsx(
    path: Path,
    *,
    request: str | None = None,
    constraints: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """xlsx 的真表格判定（FR-016，T058 / 开发者裁定 B）。

    ## 判据（**逐工作表**口径）

    | 工作簿里的实际情况 | 判定 |
    |---|---|
    | 某格文本**本身**是 markdown / 空白对齐表格 | **`fail`**（用纯文本伪装，FR-016） |
    | ≥1 张工作表有**真网格**（≥`XLSX_MIN_TABLE_ROWS` 行 × ≥`XLSX_MIN_TABLE_COLUMNS` 列） | `pass`（并报逐表物证） |
    | 无网格、也无伪装文本 | `not_checked`（无法区分"本就无需表格"与"要了却没产出"） |
    | zip/OOXML 读不出 | `not_checked`（fail-closed） |

    ## ★为什么 xlsx **不复刻** docx 的 R-53 盲区

    docx 侧的做法是：**全文档有 `<w:tbl>` ⇒ 整体跳过伪装检测**，只留一句痕迹。
    它的理由是"`<w:tbl>` 存在是**充分**豁免吗？不是" —— 明知不充分，仍选择跳过。

    xlsx 侧**不这样做**，因为：
    1. **物证粒度更细**：docx 只能"全文档"一个口径（节型声明不可靠，见 `_check_docx`），
       而工作簿天然按**工作表**分隔 ⇒ 逐表判不会把"某张表里有伪装"牵连到别处。
    2. **载体不同**：在电子表格里，**所有内容本来就在单元格里**，
       "一格文本伪装成表格"是这个载体上 FR-016 的**唯一真实形态**；
       若因为"别处有真网格"就放行它，等于说"只要有真表，假的也算数"。
    3. **代价不对称**（宪法 6.3/6.5）：放行一个伪装表格 = 读者在表格里看到
       `季度 | 收入 | 毛利率` 这样一行纯文本 —— 正是 FR-016 要拦的旧项目形态。

    ⚠️ **R-55 反向风险（如实记录）**：本判据**不豁免**，故一个"有真网格
    **且**某格文本恰好含 ≥3 段空白对齐文本"的产物会被拒。判据本身
    （`_looks_like_fake_table`，与 docx 共用）要求 ≥2 个管道符且 ≥3 个非空管道列、
    或 ≥3 段被 `\\t`/3+ 空格分开的文本 —— 实测本项目真实基线 xlsx **0 命中**。
    若将来发现误杀，**要改的是共用判据或加一条显式豁免**，
    **不是**把整表豁免回来（那会连"全是伪装"的产物一起放行）。
    """
    info = inspect_xlsx(path)
    if info is None:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"产物不是可解析的 xlsx（zip/OOXML 读取失败）：{path}",
        )

    sheets = info["sheets"]
    if not sheets:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"xlsx 内没有任何工作表 part（或 `xl/workbook.xml` 缺失），无法判定：{path}",
        )

    grid_sheets = [s for s in sheets if s["has_grid"]]
    fake_hits: list[str] = []
    for sheet in sheets:
        for hit in sheet["fake_table_hits"]:
            fake_hits.append(f"工作表「{sheet['name']}」{hit}")

    # —— 判据 ①：纯文本伪装（**不因别处有真网格而豁免**，见 docstring）
    if fake_hits:
        return make_check_result(
            CHECK_NAME,
            "fail",
            f"命中 {len(fake_hits)} 处纯文本伪装表格（FR-016：不得用纯文本伪装）"
            f"（全工作簿实测工作表 {len(sheets)} 张，其中真网格 {len(grid_sheets)} 张）",
            fake_hits,
        )

    if grid_sheets:
        # ★R-54：`pass` 必须报**扫描量** —— 否则读者无从判断"扫了 1 张还是 40 张"。
        names = "、".join(s["name"] for s in grid_sheets[:4])
        return make_check_result(
            CHECK_NAME,
            "pass",
            f"全工作簿 {len(sheets)} 张工作表中，{len(grid_sheets)} 张含真表格网格"
            f"（FR-016：≥{XLSX_MIN_TABLE_ROWS} 行 × ≥{XLSX_MIN_TABLE_COLUMNS} 列；"
            f"工作表名：{names}{'…' if len(grid_sheets) > 4 else ''}）"
            f"；已逐表检测单元格文本里的伪装表格（{len(sheets)} 张全扫，0 命中）"
            f"；⚠️ 检测范围不含批注 / 图表 / 图片（R-51 已知边界）",
        )

    # 无网格、也无伪装文本：**不是 pass** —— 与 pptx 侧同一条理由：
    # 无法区分「本就无需表格」与「请求要了表格但没产出」。
    scanned = sum(s["cells"] for s in sheets)
    # ★R-292：按请求意图三态判定（详见 `_request_table_intent`）
    _intent = _request_table_intent(request, constraints)
    if request is None:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"全工作簿 {len(sheets)} 张工作表、{scanned} 个单元格，"
            f"均无真表格网格（≥{XLSX_MIN_TABLE_ROWS} 行 × ≥{XLSX_MIN_TABLE_COLUMNS} 列），"
            "也无纯文本伪装表格：**未提供请求**（缺少「请求是否要求表格」这一输入），"
            "无法区分「本就无需表格」与「要了却没产出」。"
            "按宪法 6.5 fail-closed 记为未检查，不得视为通过",
        )
    if _intent == "wants":
        return make_check_result(
            CHECK_NAME,
            "fail",
            f"请求要求产出表格，但全工作簿 {len(sheets)} 张工作表、{scanned} 个单元格"
            f"均无真表格网格（≥{XLSX_MIN_TABLE_ROWS} 行 × ≥{XLSX_MIN_TABLE_COLUMNS} 列）"
            "⇒ **要了却没产出**（FR-016）",
        )
    return make_check_result(
        CHECK_NAME,
        "pass",
        f"请求未要求表格（意图={_intent}）⇒ 全工作簿 {len(sheets)} 张工作表无真表格网格"
        f"不是缺陷（R-292）。FR-016 的判据目标是「不得用纯文本伪装表格」，"
        f"本次已核验 {scanned} 个单元格均无伪装",
    )


#: ★R-276（外部审查 B-7）：请求里出现这些词 ⇒ 「要求产出真表格」。
#: 只用于**把 not_checked 降级为 fail**（原本无法区分「本就无需表格」与「要了没产出」），
#: 不用于放宽任何已有判定。
_TABLE_INTENT_MARKERS = (
    "表格", "表一", "表单", "台账", "清单", "明细", "对照表", "统计表",
    "一览表", "数据表", "工作表", "横表", "竖表",
)


#: ★R-292：否定词。用户明确说"不要表格"时，**不能**把"没有表格"判成缺陷。
_NEGATION_MARKERS = (
    "不需要表格", "不用表格", "无需表格", "不要表格", "不必表格",
    "不需要表", "不用表", "无需表", "不要表", "不必加表", "不加表",
    "不需要台账", "不要台账", "不需要清单", "不要清单",
)


def _request_table_intent(
    request: str | None, constraints: Mapping[str, Any] | None
) -> str:
    """请求对"表格"的意图：`"wants"` / `"declines"` / `"unknown"`（★R-292）。

    ## 为什么需要三态，而不是一个 bool

    `_request_wants_table()` 是**宽松向**的：它只回答"能不能据此判 fail"。
    但 R-292 要回答的是另一个问题：**"请求根本没要表时，产物没表算不算缺陷？"**

    | 意图 | 含义 | 判定 |
    |---|---|---|
    | `wants` | 请求明确要表格 | 无表 ⇒ **fail**（要了没产出，FR-016 要拦的正是这个） |
    | `declines` | 请求**明确不要**表格 | 无表 ⇒ **pass**（用户要求的就是这样） |
    | `unknown` | 请求没提表格 | 无表 ⇒ **pass**（没被要求的东西，没有不算缺陷） |

    ## ⚠️ 为什么必须单独处理否定

    实测 `_TABLE_INTENT_MARKERS` 含 `"表格"`，于是
    **"不需要表格" 也会被判成 `wants`** ⇒ 用户明确不要表、模型确实没给表，
    却被判 `fail`/`not_checked` —— **惩罚正确行为**。
    这是 R-19 家族（判据作用的对象不是我以为的对象）在"意图识别"上的变种。

    ## ⚠️ 为什么 `request is None` 必须仍是 `not_checked`

    没有请求就**没有任何依据**说"没表是对的"。此时保持 fail-closed
    （调用方见 `check()` 里对 `request is None` 的处理），宁可拦住不可放过。
    """
    if constraints:
        for key in ("table", "tables", "has_table", "requires_table", "real_table"):
            if constraints.get(key):
                return "wants"
    if request:
        # 否定优先：先看有没有"明确不要"，再看有没有"要"
        for neg in _NEGATION_MARKERS:
            if neg in request:
                return "declines"
        if any(marker in request for marker in _TABLE_INTENT_MARKERS):
            return "wants"
    return "unknown"


def _request_wants_table(request: str | None, constraints: Mapping[str, Any] | None) -> bool:
    """请求是否明确要求「表格」。

    ⚠️ 只在**宽松向**使用：返回 True ⇒ 允许把 `not_checked` 判成 `fail`；
    返回 False ⇒ 维持 `not_checked`（fail-closed），**绝不因此判 pass**。
    """
    if constraints:
        for key in ("table", "tables", "has_table", "requires_table", "real_table"):
            if constraints.get(key):
                return True
        for value in constraints.values():
            if isinstance(value, str) and any(m in value for m in _TABLE_INTENT_MARKERS):
                return True
    if request and any(marker in request for marker in _TABLE_INTENT_MARKERS):
        return True
    return False


def check(
    artifact: Any = None,
    *,
    artifact_path: str | Path | None = None,
    kind: str | None = None,
    request: str | None = None,
    constraints: Mapping[str, Any] | None = None,
    **_ignored: Any,
) -> dict[str, Any]:
    """检查项 `real_table` 主入口（FR-016）。

    dispatch 会以 `artifact_path=`/`path=`/`kind=` 调用，故两者都接受；
    `artifact_path` 优先（它是 dispatch 明确传的产物路径）。
    """
    target = artifact_path if artifact_path is not None else artifact
    if target is None:
        return make_check_result(CHECK_NAME, "not_checked", "未提供产物路径")

    path = Path(target)
    if not path.exists():
        return make_check_result(
            CHECK_NAME, "not_checked", f"产物不存在，无法判定真表格/真图形：{path}"
        )

    suffix = path.suffix.lower()
    if suffix == ".docx":
        return _check_docx(path, request=request, constraints=constraints)

    if suffix == ".xlsx":
        # ★task-58 / 开发者裁定 B：xlsx 的判据已实现（原为 not_checked ⇒ R-83 拒交）。
        return _check_xlsx(path, request=request, constraints=constraints)

    if suffix == ".svg":
        # **③ 明确的能力边界**（task-26）：`.svg` 与 docx/xlsx **不是同一类"待补齐"**。
        #
        # ⚠️ **R-54 的同一问题：原来的措辞理由错。** 旧文案把 `.svg` 与 docx/xlsx 混为
        # "写入器就绪后补齐（T049/T053）"，读者会以为"等 T053 就好了"。
        # 事实是：`.svg` 是**矢量图形**，没有文档流的"表格/单元格/页"概念 ——
        # **本检查项的判据对它不是"尚未实现"，而是"该概念不适用"**。
        # 这两件事对读者的含义完全不同：前者"等着"，后者"永远不会有"。
        #
        # ⚠️ 仍**不返回 pass**：`.svg` 里就**可能**被塞进 `<text>` 假表格
        # （旧项目 40/344 的缺陷形态在图形载体上同样可出现），
        # 而本判据不读 SVG 的文本层 → 判 pass 即 fail-open（宪法 6.5）。
        # **兜底者**：`.svg` 的内容层由 `provenance`（数字溯源）+ 适配层负责；
        # 但"SVG 文本层里有无伪装表格"**当前无人负责** —— 这是如实记录的能力边界。
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            "`.svg` 是矢量图形，没有文档流的「表格/单元格/页」概念 —— "
            "本检查项的「真表格 vs 纯文本伪装」判据对 `.svg` **概念不适用**"
            "（**不是**「待 T053 写入器补齐」，那个理由只对 docx/xlsx 成立，"
            "且 docx 现已实现）。"
            "⚠️ 仍需注意：SVG 的 `<text>` 文本层**可以**承载伪装表格文本，"
            "而本判据不读它 —— 该盲区**当前无门禁兜底**，如实记为未检查，"
            "按宪法 6.5 fail-closed 不得视为通过",
        )

    if suffix != ".pptx":
        # **诚实的能力边界**：本检查项当前实现了 pptx / docx / xlsx 三种载体的判定。
        # 不返回 pass —— 那会让未知载体的"纯文本假表格"直接放行
        # （而那正是旧项目 0/344 的缺陷形态）。
        #
        # ★R-79 的两条教训（本段文字**两次**变成过假话，故在此固化）：
        #   ① 原文写「（T053 写入器就绪后补齐）」—— task-37 交付后**那句话变成假话**，
        #      而测试仍会绿（理由只指向真实状态，不指向某个任务的交付）。
        #   ② 原文写「只实现了 pptx/docx … **xlsx 的真表格判定尚未实现**」——
        #      **task-58 实现 xlsx 之后，这句话又变成假话**。
        #      ⇒ **交付一件东西，会让别人文件里以"它还没做"为前提的理由文本失效**，
        #        而**没有任何断言会因此变红**。这是 R-79 的完整形态。
        #      ⇒ 故本段**只描述当前真实状态**，且由
        #        `tests/test_gates_real_table_xlsx.py` 的前提断言守着
        #        （xlsx 分支已实现 ⇒ 本段文字不得再声称 xlsx 未实现）。
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            f"本检查项目前实现了 pptx / docx / xlsx 三种载体的真表格判定，"
            f"收到 {suffix or '（无后缀）'}：本判据对该载体**尚未实现**"
            "（⚠️ 指的是**本判据**未实现，**不是**「等某个任务交付」——"
            "三种写入器均已交付，但本判据对其它载体仍无判定）。"
            "按宪法 6.5 fail-closed 记为未检查，不得视为通过",
        )

    info = inspect_pptx(path)
    if info is None:
        return make_check_result(
            CHECK_NAME, "not_checked", f"产物不是可解析的 pptx（zip/OOXML 读取失败）：{path}"
        )

    pages = info["pages"]
    if not pages:
        return make_check_result(
            CHECK_NAME, "not_checked", f"pptx 内没有任何 slide part，无法判定：{path}"
        )

    total_tables = sum(p["tables"] for p in pages)
    total_charts = sum(p["charts"] for p in pages)

    hits: list[str] = []
    # —— 判据 ①：页型声明为 table/chart 却没有对应真对象
    for page in pages:
        page_no = page["index"] + 1
        if page["kind"] == "table" and page["tables"] == 0:
            hits.append(
                f"第{page_no}页页型为 table，但 OOXML 内无 `<a:tbl>` 真表格对象"
                "（FR-016：不得用纯文本伪装）"
            )
        if page["kind"] == "chart" and page["charts"] == 0:
            hits.append(
                f"第{page_no}页页型为 chart，但未连到任何 chart part 真图形"
                "（FR-016：不得用截图/文字描述顶替）"
            )

    # —— 判据 ②：该页没有真表格，却出现纯文本伪装的表格
    for page in pages:
        if page["tables"] == 0 and page["fake_table_hits"]:
            page_no = page["index"] + 1
            for hit in page["fake_table_hits"]:
                hits.append(f"第{page_no}页 无真表格对象，却出现{hit}")

    if hits:
        return make_check_result(
            CHECK_NAME,
            "fail",
            f"命中 {len(hits)} 处真表格/真图形违约（FR-016）"
            f"（全 deck 实测 `<a:tbl>` {total_tables} 个、chart part {total_charts} 个）",
            hits,
        )

    if total_tables == 0 and total_charts == 0:
        # ★R-292：按请求意图三态判定。旧实现一律 `not_checked`，
        #   等于「用户没要表」也拦住 —— 惩罚正确行为。
        _intent = _request_table_intent(request, constraints)
        _wants_chart = bool(
            request and any(m in request for m in ("图表", "图形", "chart", "柱状", "折线", "饼图"))
        )
        if request is None:
            return make_check_result(
                CHECK_NAME,
                "not_checked",
                "全 deck 既无 `<a:tbl>` 也无 chart part：**未提供请求**"
                "（缺少「请求是否要求表格/图表」这一输入），"
                "无法区分「本就无需表格」与「要了却没产出」。"
                "按宪法 6.5 fail-closed 记为未检查，不得视为通过",
            )
        if _intent == "wants" or _wants_chart:
            return make_check_result(
                CHECK_NAME,
                "fail",
                "请求要求产出表格/图表，但全 deck 既无 `<a:tbl>` 也无 chart part"
                "⇒ **要了却没产出**（FR-016）",
            )
        return make_check_result(
            CHECK_NAME,
            "pass",
            f"请求未要求表格/图表（意图={_intent}）⇒ 全 deck 无表格无图形不是缺陷（R-292）。"
            f"FR-016 的判据目标是「不得用纯文本伪装表格」，本次已逐页核验无伪装",
        )

    notes = [f"{len(pages)} 页，`<a:tbl>` {total_tables} 个，chart part {total_charts} 个"]
    table_pages = [p["index"] + 1 for p in pages if p["tables"]]
    chart_pages = [p["index"] + 1 for p in pages if p["charts"]]
    if table_pages:
        notes.append("真表格页：" + "、".join(f"第{n}页" for n in table_pages))
    if chart_pages:
        notes.append("真图形页：" + "、".join(f"第{n}页" for n in chart_pages))
    notes.append("页型声明与 OOXML 物证一致，且无纯文本伪装表格")
    return make_check_result(CHECK_NAME, "pass", "；".join(notes))
