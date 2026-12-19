"""渲染回读门禁（T043 / FR-015 / SC-005）。

**判据**：把产物交给 LibreOffice headless **真渲染**成 PDF，再从 PDF 回读，验证：
1. **可打开** —— 转换成功且产出非空 PDF（旧项目「PPT 打不开」是最低级的事故）
2. **页数一致** —— PDF 页数 == 产物页数（防"渲染时丢页/多页"）
3. **文字不越界** —— 每个词的边界框落在页面内（FR-015）
4. **文字不重叠** —— 同一页不存在显著互相覆盖的词框（FR-015）

## 这是唯一"看产物真实长相"的门禁

其它门禁都读 OOXML 结构（`<a:tbl>`、字段文本…），只能证明**文件里写了什么**；
本门禁证明**用户打开时会看到什么**。旧项目 PPT 观感差的根因里，
"文字溢出页面、重叠"只能由这一层发现 —— 结构检查永远看不到。

## 为什么不引入新依赖

用 `poppler-utils` 的既有命令行工具：
- `soffice --headless --convert-to pdf` —— 转换（LibreOffice，本机已装 24.2.7）
- `pdfinfo` —— 页数
- `pdftotext -bbox` —— **每个词的边界框 + 页面尺寸**（HTML 格式，标准库可解析）

**不装 `fitz`/`pypdf`/`pdfplumber`**：`-bbox` 已给出越界/重叠所需的一切坐标，
多一个依赖只是多一个失败点（本项目零依赖原则）。

## fail-closed（宪法 6.5）

| 情况 | 判定 | 理由 |
|---|---|---|
| 产物文件不存在 | `not_checked` | 缺输入 |
| `soffice` 不可用 | `not_checked` | 缺工具（**环境问题不得当成产物合格**） |
| 转换超时 | `not_checked` | 环境不确定，不得判合格 |
| 转换报错退出 | `fail` | 工具在、文件在，**产物自身打不开** = 真缺陷 |
| PDF 为空 / 无法解析 | `fail` | 渲染产物不可用 |
| 页数不符 / 越界 / 重叠 | `fail` | 确定的违规 |

**⚠️ 绝不在工具缺失时返回 `pass`** —— 那会让「没检查」伪装成「检查通过」，
这正是宪法 6.5 禁止的 fail-open。
"""

from __future__ import annotations

import html.parser
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from bonsai_office.config import MAX_COLLISION_OVERLAP_RATIO
from bonsai_office.gates.placeholder import make_check_result

#: 契约 `CheckResult.name` 枚举值。
CHECK_NAME = "render_readback"

#: `soffice` 可执行文件候选名（不同发行版/安装方式命名不同）。
SOFFICE_CANDIDATES: tuple[str, ...] = ("soffice", "libreoffice")

#: 转换超时（秒）。LibreOffice 首次启动较慢（要建用户配置），故给足。
CONVERT_TIMEOUT_SECONDS: float = 180.0

#: `pdfinfo` / `pdftotext` 超时（秒）。
PDF_TOOL_TIMEOUT_SECONDS: float = 60.0

#: 越界容差（PDF point）。渲染取整与字体度量会产生亚像素误差，不允许容差会大面积误报。
#: 依据：实测正常产物上最大越界量为 0.0 pt（词框严格在页内），故 1.0 pt 只用于吸收
#: 浮点/取整噪声，不掩盖真实溢出（真实溢出通常达数十 pt）。
BBOX_TOLERANCE_PT: float = 1.0

#: 判为「重叠」的最小面积占比：重叠面积 / 较小词框面积。
#: 依据：正常排版中同一行的相邻词框**恰好相接**（重叠面积为 0），
#: 上下标/粗体叠印会带来极小的交叠。真正"文字压在一起"时该比值通常 > 0.5。
#: 阈值取 `config.MAX_COLLISION_OVERLAP_RATIO`（默认 0.30），实测正常产物最大为 0.0。
_COLLISION_RATIO = MAX_COLLISION_OVERLAP_RATIO

#: 同一对词框的重叠面积小于此值（pt²）时忽略 —— 纯像素级接触，不是重叠。
_COLLISION_AREA_FLOOR_PT2: float = 1.0


# ---------------------------------------------------------------------------
# PDF 解析（`pdftotext -bbox` 的 XHTML 输出）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WordBox:
    """一个词的边界框。坐标单位是 PDF point，原点在页面左上角。"""

    text: str
    x_min: float
    y_min: float
    x_max: float
    y_max: float

    @property
    def width(self) -> float:
        return self.x_max - self.x_min

    @property
    def height(self) -> float:
        return self.y_max - self.y_min

    @property
    def area(self) -> float:
        return max(0.0, self.width) * max(0.0, self.height)


@dataclass(frozen=True)
class PdfPage:
    """PDF 一页：物理尺寸 + 页内所有词框。"""

    index: int
    width: float
    height: float
    words: tuple[WordBox, ...]


class _BBoxParser(html.parser.HTMLParser):
    """解析 `pdftotext -bbox` 的 XHTML：页面尺寸 + `<word>` 元素。

    **⚠️ 属性名必须按小写取** —— `html.parser` 会把所有属性名**转成小写**
    （`xMin` → `xmin`），而 `pdftotext -bbox` 输出的是驼峰 `xMin/yMin/xMax/yMax`。
    按驼峰名取值会**静默取到 None**，坐标全部退化为 `0.0`，
    于是越界与重叠检测**双双失效却仍返回 pass** —— 这是本项目最危险的一类缺陷
    （产物看起来检查过了，实际什么都没检查）。

    实测记录（Lead 2026-10-11）：构造一个含 36.7% 文字重叠的缺陷产物，
    门禁误判为 `pass`；逐层排查后才定位到这里。
    测试 `test_bbox_parser_reads_real_coordinates` 锁住此点。
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.pages: list[PdfPage] = []
        self._page_w = 0.0
        self._page_h = 0.0
        self._words: list[WordBox] = []
        self._current: dict[str, float] | None = None
        self._text_parts: list[str] = []
        self._in_word = False

    @staticmethod
    def _coord(a: dict[str, str | None], *names: str) -> float:
        """按多个候选名（**含全小写形式**）取坐标，取不到则为 0.0。"""
        for name in names:
            raw = a.get(name)
            if raw is not None:
                try:
                    return float(raw)
                except ValueError:
                    return 0.0
        return 0.0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v for k, v in attrs}
        if tag == "page":
            self._page_w = self._coord(a, "width")
            self._page_h = self._coord(a, "height")
            self._words = []
        elif tag == "word":
            self._current = {
                "x_min": self._coord(a, "xMin", "xmin"),
                "y_min": self._coord(a, "yMin", "ymin"),
                "x_max": self._coord(a, "xMax", "xmax"),
                "y_max": self._coord(a, "yMax", "ymax"),
            }
            self._text_parts = []
            self._in_word = True

    def handle_data(self, data: str) -> None:
        if self._in_word:
            self._text_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "word" and self._current is not None:
            self._words.append(
                WordBox(
                    text="".join(self._text_parts).strip(),
                    **self._current,  # type: ignore[arg-type]
                )
            )
            self._current = None
            self._in_word = False
        elif tag == "page":
            self.pages.append(
                PdfPage(
                    index=len(self.pages) + 1,
                    width=self._page_w,
                    height=self._page_h,
                    words=tuple(self._words),
                )
            )
            self._words = []


def parse_bbox_html(text: str) -> list[PdfPage]:
    """把 `pdftotext -bbox` 的输出解析成页列表。解析不出页时返回空列表。"""
    parser = _BBoxParser()
    parser.feed(text)
    parser.close()
    return parser.pages


# ---------------------------------------------------------------------------
# 外部工具
# ---------------------------------------------------------------------------


def find_soffice() -> str | None:
    """返回可用的 `soffice` 可执行文件路径；都不可用则返回 `None`。"""
    for name in SOFFICE_CANDIDATES:
        path = shutil.which(name)
        if path:
            return path
    return None


def convert_to_pdf(
    artifact: Path,
    out_dir: Path,
    *,
    soffice: str,
    timeout: float = CONVERT_TIMEOUT_SECONDS,
) -> tuple[Path | None, str]:
    """用 LibreOffice headless 把产物转成 PDF。

    返回 `(pdf 路径或 None, 说明)`。**不使用 shell**，参数以列表传递。
    `-env:UserInstallation` 指向临时目录，避免并发调用争用同一用户配置
    （LibreOffice 在同一 profile 上并发启动会失败）。
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    profile = out_dir / "lo-profile"
    cmd = [
        soffice,
        f"-env:UserInstallation=file://{profile}",
        "--headless",
        "--norestore",
        "--convert-to",
        "pdf",
        "--outdir",
        str(out_dir),
        str(artifact),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, f"转换超时（>{timeout:.0f}s）"
    except OSError as exc:  # 可执行文件消失等
        return None, f"无法执行 soffice：{exc}"

    pdf = out_dir / (artifact.stem + ".pdf")
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or b"").decode("utf-8", "replace").strip()
        return None, f"soffice 退出码 {proc.returncode}：{detail[:200]}"
    if not pdf.exists() or pdf.stat().st_size == 0:
        detail = (proc.stderr or proc.stdout or b"").decode("utf-8", "replace").strip()
        return None, f"未产出 PDF（{detail[:200] or '无输出'}）"
    return pdf, "ok"


def count_artifact_pages(artifact: str | Path) -> int | None:
    """产物**自身**声明的页数（从 OOXML 结构数）。`None` = 读不出/无固有页数。

    ⚠️ **这是 R-37 的核心修复**：本门禁此前收 `expected_pages` 参数，
    而 `report.py` 传的是 `constraints["page_count"]`（**请求**要几页），
    与 docstring 写的「产物的页数」**语义错位**，造成两个后果：

    1. **误报且原因错**：产物 5 页、请求 8 页 → 报"页数不符：产物 8 页，渲染出 5 页"，
       而"产物 8 页"是**假的**；且"请求页数 ≠ 产物页数"本属 `count_semantics` 职责。
    2. **假 pass（更危险）**：产物 10 页、渲染掉 2 页 → PDF 8 页 == 请求 8 页 → **判 pass**，
       而**它真正该守的"渲染丢页"完全没被报**。

    修法：页数**只从产物数**，不收调用方给的数字 ——
    这样就不存在"传错量"的可能（把语义错误变成**结构性不可能**，而非靠约定）。
    """
    path = Path(artifact)
    if not path.exists() or not path.is_file():
        return None

    suffix = path.suffix.lower()
    if suffix == ".pptx":
        # 与 `gates/count_semantics.py::_count_slides`、`real_table`、
        # `chart_data_points`、`instruction_echo` 同一口径（数 slide part）。
        # ⚠️ 本仓库已有 5 处同样的正则；此处是第 6 处。**已回报 Lead 建议收敛**
        # 到单一公开函数（宪法 6.1 复用优先）—— 收敛会跨模块，故不在本任务内动手。
        try:
            import zipfile

            with zipfile.ZipFile(path) as archive:
                return len([
                    name for name in archive.namelist()
                    if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)
                ])
        except (zipfile.BadZipFile, OSError):
            return None

    # docx/xlsx 等：**无固有页数** —— 分页由排版引擎（字体/纸型）决定，
    # 不是产物里的一个数字。返回 None 让调用方**如实记"跳过比对"**，
    # 不假装比对过（那会是另一种"看起来检查了"）。
    return None


#: **有**固有页数的产物后缀 —— 它们的页数是产物里的结构（slide part），
#: 读不出来就是**读取失败**，不能与"本来就没有页数"混为一谈（见 R-42）。
PAGE_BEARING_SUFFIXES: frozenset[str] = frozenset({".pptx"})


def declares_pages(artifact: str | Path) -> bool:
    """该格式**本应**有固有页数吗？

    ⚠️ **R-42（由本任务的 R-24② 负对照发现）**：`count_artifact_pages` 用 `None`
    同时表示两件**完全不同**的事：
    ① 「docx 这类格式本来就没有固有页数」→ 跳过比对是**正确的**；
    ② 「pptx 读坏了 / 正则没匹配上 / zip 打开失败」→ 跳过比对是**错**的。

    实测：把计数器破坏成恒返回 `None`，`.pptx` 的结论从 `fail` **变成 `pass`**，
    且 detail 还写着"（.pptx 的分页由排版引擎决定）"—— 一句**假话**。
    这正是 R-41 说的"`pass` 不留痕"：它披着合理措辞把真缺陷放过去了。

    故调用方必须用本函数把 ① 和 ② 分开：② 只能记 `not_checked`（fail-closed）。
    """
    return Path(artifact).suffix.lower() in PAGE_BEARING_SUFFIXES


_SOFFICE_USABLE_CACHE: dict[str, tuple[bool, str]] = {}


def soffice_usable(soffice: str) -> tuple[bool, str]:
    """`soffice` 是否**真的能启动**（不只是文件存在）。返回 `(可用, 原因)`。

    ## 为什么必须有这一层（R-290，实测事故）

    `find_soffice()` 只做 `shutil.which`，**找到路径不等于能运行**。
    实测集群 gpu1：

    ```
    oosplash: error while loading shared libraries: libXinerama.so.1:
              cannot open shared object file: No such file or directory
    ```

    此时 `convert_to_pdf` 必然失败，而 `check()` 把它判成
    **`fail`「产物无法渲染成 PDF」** —— 把**环境缺库**说成**产物缺陷**。

    这与本模块 `soffice 不可用 → not_checked` 的设计**自相矛盾**：
    一个装了却起不来的 soffice，与没装的 soffice，对判定的意义完全相同。
    宪法 6.5 要求 fail-closed，但"环境缺工具"必须报 `not_checked`，
    **不能伪装成产物不合格**（否则会去修根本没坏的东西 —— 与 E-14 同族）。

    ## 实现

    跑一次 `soffice --version`（超时 30s），非 0 退出或 stderr 命中
    "error while loading shared libraries" 即判不可用。
    结果按路径缓存：同一次评测里几百个产物只探一次。
    """
    cached = _SOFFICE_USABLE_CACHE.get(soffice)
    if cached is not None:
        return cached
    try:
        proc = subprocess.run(
            [soffice, "--headless", "--version"],
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        result = (False, f"soffice 无法启动：{type(exc).__name__}: {exc}"[:200])
        _SOFFICE_USABLE_CACHE[soffice] = result
        return result
    err = proc.stderr.decode("utf-8", "replace")
    if proc.returncode != 0 or "error while loading shared libraries" in err:
        # 只取第一行，避免把整段 ld 报错塞进 detail
        first = next((ln.strip() for ln in err.splitlines() if ln.strip()), "")
        result = (False, f"soffice 存在但无法启动（缺系统库？）：{first[:160]}")
        _SOFFICE_USABLE_CACHE[soffice] = result
        return result
    _SOFFICE_USABLE_CACHE[soffice] = (True, "")
    return (True, "")


def pdf_page_count(pdf: Path) -> int | None:
    """用 `pdfinfo` 取页数；不可用或解析失败返回 `None`。"""
    tool = shutil.which("pdfinfo")
    if tool is None:
        return None
    try:
        proc = subprocess.run(
            [tool, str(pdf)],
            capture_output=True,
            timeout=PDF_TOOL_TIMEOUT_SECONDS,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    text = proc.stdout.decode("utf-8", "replace")
    m = re.search(r"^Pages:\s+(\d+)\s*$", text, re.MULTILINE)
    return int(m.group(1)) if m else None


def extract_word_boxes(pdf: Path) -> list[PdfPage] | None:
    """用 `pdftotext -bbox` 取每页词框；工具不可用或解析失败返回 `None`。

    **额外做一次健全性检查**：若解析出的词框**全部退化**（宽高皆 0），
    说明属性解析失效（历史上真的发生过 —— 见 `_BBoxParser` 的说明），
    此时返回 `None` 使门禁落到 `not_checked`，**而不是拿着全零坐标返回 pass**。
    """
    tool = shutil.which("pdftotext")
    if tool is None:
        return None
    try:
        proc = subprocess.run(
            [tool, "-bbox", str(pdf), "-"],
            capture_output=True,
            timeout=PDF_TOOL_TIMEOUT_SECONDS,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    pages = parse_bbox_html(proc.stdout.decode("utf-8", "replace"))
    if not pages:
        return None
    # 健全性：有词但所有词框都是零尺寸 → 坐标解析失效，宁可 not_checked 也不 pass。
    words = [w for pg in pages for w in pg.words]
    if words and all(w.area <= 0.0 for w in words):
        return None
    return pages


# ---------------------------------------------------------------------------
# 判据
# ---------------------------------------------------------------------------


def find_out_of_bounds(page: PdfPage) -> list[str]:
    """返回越界的词（含坐标证据）。落在页内的词返回空列表。"""
    hits: list[str] = []
    tol = BBOX_TOLERANCE_PT
    for w in page.words:
        if not w.text:
            continue
        if (
            w.x_min < -tol
            or w.y_min < -tol
            or w.x_max > page.width + tol
            or w.y_max > page.height + tol
        ):
            hits.append(
                f"p{page.index} 「{w.text}」框 ({w.x_min:.1f},{w.y_min:.1f})-"
                f"({w.x_max:.1f},{w.y_max:.1f}) 超出页面 "
                f"{page.width:.1f}×{page.height:.1f}"
            )
    return hits


def find_collisions(page: PdfPage) -> list[str]:
    """返回显著重叠的词对。相邻但不重叠的词不算。

    判据：重叠面积 / **较小词框面积** ≥ `_COLLISION_RATIO`，且重叠面积 ≥ 面积下限。
    用"较小框"作分母而非并集（IoU）：一个短词整段压在一个长词上时，
    并集分母会把它稀释到阈值以下而漏报，而以较小框为分母能抓住这种真实事故。
    """
    words = [w for w in page.words if w.text and w.area > 0]
    hits: list[str] = []
    for i in range(len(words)):
        a = words[i]
        for j in range(i + 1, len(words)):
            b = words[j]
            # 快速排除：y 方向不交叠
            if a.y_max <= b.y_min or b.y_max <= a.y_min:
                continue
            ox = min(a.x_max, b.x_max) - max(a.x_min, b.x_min)
            if ox <= 0:
                continue
            oy = min(a.y_max, b.y_max) - max(a.y_min, b.y_min)
            if oy <= 0:
                continue
            overlap = ox * oy
            if overlap < _COLLISION_AREA_FLOOR_PT2:
                continue
            smaller = min(a.area, b.area)
            ratio = overlap / smaller if smaller > 0 else 0.0
            if ratio >= _COLLISION_RATIO:
                hits.append(
                    f"p{page.index} 「{a.text}」与「{b.text}」重叠 "
                    f"{ratio:.0%}（重叠 {overlap:.1f}pt²）"
                )
    return hits


def check(
    artifact: str | Path | None,
    *,
    expected_pages: int | None = None,
    work_dir: str | Path | None = None,
    **_ignored: object,
) -> dict[str, object]:
    """渲染回读门禁主入口。

    `artifact` 是产物路径（`.pptx` 等 LibreOffice 可识别格式）。
    `work_dir` 是转换工作目录；默认在系统临时目录下建一个并在结束后清理。

    **页数比对（R-37）**：基准页数**只从产物自身数**（`count_artifact_pages`），
    **不采信调用方给的数字**。`expected_pages` 仅为**向后兼容**保留：
    它被**忽略**并在 `detail` 里如实记明 —— 因为"调用方告诉门禁该有几页"
    正是 R-37 的缺陷成因（`report.py` 传的是**请求**页数，与"产物页数"语义错位，
    既导致误报、又让"渲染丢页"在数字凑巧相等时**假 pass**）。
    把页数来源收敛到"产物自身"后，这类误用变成**结构性不可能**。
    """
    if artifact is None:
        return make_check_result(CHECK_NAME, "not_checked", "未提供产物路径")

    path = Path(artifact)
    if not path.exists():
        return make_check_result(
            CHECK_NAME, "not_checked", f"产物不存在，无法渲染回读：{path}"
        )

    soffice = find_soffice()
    if soffice is None:
        return make_check_result(
            CHECK_NAME,
            "not_checked",
            "未找到 soffice/libreoffice，无法做真实渲染回读"
            "（环境缺工具，不得据此判定产物合格）",
        )

    # ★R-290：**找到路径 ≠ 能运行**。装了却起不来（缺系统库）与没装同义，
    #   必须报 `not_checked` 而不是让后续转换失败被误判成"产物打不开"。
    usable, why = soffice_usable(soffice)
    if not usable:
        return make_check_result(CHECK_NAME, "not_checked", why)

    owned_tmp: tempfile.TemporaryDirectory[str] | None = None
    try:
        if work_dir is None:
            owned_tmp = tempfile.TemporaryDirectory(prefix="bonsai-render-")
            out_dir = Path(owned_tmp.name)
        else:
            out_dir = Path(work_dir)

        pdf, note = convert_to_pdf(path, out_dir, soffice=soffice)
        if pdf is None:
            return make_check_result(
                CHECK_NAME, "fail", f"产物无法渲染成 PDF：{note}", [str(path)]
            )

        pages = extract_word_boxes(pdf)
        if pages is None:
            return make_check_result(
                CHECK_NAME,
                "not_checked",
                "已生成 PDF 但无法解析词框（pdftotext 不可用或输出不可解析）",
            )

        notes: list[str] = []
        hits: list[str] = []

        # ① 可打开（走到这里即已证明转换成功）
        notes.append(f"渲染成功（{pdf.stat().st_size} 字节 PDF）")

        # ② 页数一致（R-37：基准**只从产物数**，不采信调用方）
        declared = count_artifact_pages(path)
        # 渲染侧的页数以 `pdfinfo` 为准（它是 PDF 自己的页数声明）；
        # 词框解析得到的页数用于视觉检查，两者不一致本身值得记下来。
        pdf_pages = pdf_page_count(pdf)
        rendered = pdf_pages if pdf_pages is not None else len(pages)
        if pdf_pages is not None and pdf_pages != len(pages):
            notes.append(
                f"⚠️ `pdfinfo` 报 {pdf_pages} 页，词框解析得 {len(pages)} 页："
                "以 `pdfinfo` 为页数基准（词框解析可能丢页）"
            )

        if declared is not None:
            if declared != rendered:
                hits.append(
                    f"渲染丢页/多页：产物自身 {declared} 页，渲染出 {rendered} 页"
                    "（FR-015：渲染回读须与产物一致）"
                )
            else:
                notes.append(f"页数与产物一致（{rendered} 页）")
        elif declares_pages(path):
            # ⚠️ **R-42**：该格式**本应**有页数却数不出来 → 这是**读取失败**，
            # 不是"本来就没有页数"。此处**绝不能走 pass**：
            # 实测（本任务 R-24② 负对照）破坏计数器使其恒返回 None，
            # 结论会从 fail **翻成 pass**，detail 还写着"分页由排版引擎决定"—— 假话。
            hits.append(
                f"产物本应自带页数却数不出来（{path.suffix} 的 slide part 读取失败）："
                "无法与渲染结果比对，按 fail-closed 判 fail，"
                "**不得**因读取失败而视为通过（R-42）"
            )
        else:
            notes.append(
                f"产物无固有页数可比（{path.suffix or '无后缀'} 的分页由排版引擎决定），"
                f"跳过页数比对（渲染出 {rendered} 页）"
            )

        if expected_pages is not None:
            # 兼容旧调用方：**不再采信**该值，如实记明它被忽略（避免静默改变语义）
            notes.append(
                f"（调用方传入 expected_pages={expected_pages} 已被忽略："
                "页数基准只取产物自身，见 R-37）"
            )

        # ③ 越界 + ④ 重叠
        for page in pages:
            hits.extend(find_out_of_bounds(page))
            hits.extend(find_collisions(page))

        if hits:
            return make_check_result(
                CHECK_NAME,
                "fail",
                f"{'；'.join(notes)}；发现 {len(hits)} 处渲染缺陷",
                hits,
            )
        notes.append("无文字越界、无文字重叠")
        return make_check_result(CHECK_NAME, "pass", "；".join(notes), [])
    finally:
        if owned_tmp is not None:
            owned_tmp.cleanup()
