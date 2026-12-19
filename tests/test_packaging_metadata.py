"""P-1 打包元数据哨兵 —— SPEC 004 v0.1.6 §6.1 FR-A-01/02/06/08（R-9 伴生）。

## 为什么需要这个文件

`pyproject.toml` 是「干净 venv 能装出产品」的唯一入口，而它坏掉的方式通常是**静默**的：

* console script 指向不存在的函数（`bonsai_office.cli:cli` 而非 `main`）；
* `package-dir` 从 `src` 飘走，装出来的包 `import bonsai_office` 直接炸；
* 依赖表漏掉运行期 `import` —— D-7 的 `filelock` 就是这么漏的
  （`model/resident.py:225` 在函数内 `from filelock import FileLock`，静态扫描最容易漏）。

这些都不会让既有测试变红，只会在发版当天的 `pip install` 上爆。所以在源码树里放一道
轻量哨兵，把「元数据被改坏」变成一次 `pytest` 就能发现的事。

## 为什么用文本正则，不用 tomllib

FR-A-06 要求「不依赖第三方 TOML 解析器」。`tomllib` 虽是标准库，但需要 Python 3.11+，
而本包 `requires-python = ">=3.10"` —— 用它等于制造「装得上但测试起不来」的新缺口。
因此这里对 `pyproject.toml` 原文逐节取块再匹配，Python 3.10 也能跑。

## A-1 的教训（FR-A-08）

`.gitignore:2` 的裸 `artifacts/` 把 `src/bonsai_office/artifacts/` 一并忽略了，9 个源文件
从未入库：工作区 `pip install -e .` 能过，干净 clone 却 `import bonsai_office.artifacts`
失败，R-1 会假绿。所以本文件同时守三件事：9 个模块**在磁盘上**、**不被 .gitignore 吞掉**、
**已被 git 跟踪**。
"""
from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = REPO_ROOT / "pyproject.toml"
GITIGNORE = REPO_ROOT / ".gitignore"
ARTIFACTS_DIR = REPO_ROOT / "src" / "bonsai_office" / "artifacts"

# SPEC 004 §6.1 A-1 实测清单（工作区 9 个 .py，tracked 0 个）。顺序固定，便于 diff。
EXPECTED_ARTIFACT_MODULES = (
    "__init__.py",
    "aggregation.py",
    "chart.py",
    "chart_categories.py",
    # 2026-11-14：图表类目从**材料表头**补全（`dispatch` 适配后、写入前）。
    # 与 `chart_categories.py` 分工不同：那个管「缺失时如何如实留痕」，
    # 这个管「材料里本来就有、照抄即可」。两条都不编造。
    "chart_derive.py",
    "content.py",
    "docx_writer.py",
    "pptx_design.py",
    "pptx_lint.py",
    "pptx_writer.py",
    "slots.py",
    "xlsx_writer.py",
)

# SPEC 004 §6.2 依赖表（含 D-7 补的 filelock）。值是「本仓库实测过的下限」。
REQUIRED_DEPENDENCIES = {
    "python-docx": (1, 2),
    "python-pptx": (1, 0),
    "openpyxl": (3, 1),
    "pydantic": (2,),
    "lxml": (5,),
    "filelock": (4, 1, 0),
}


# --------------------------------------------------------------------------- #
# 读取与解析
# --------------------------------------------------------------------------- #
def _read(path: Path) -> str:
    assert path.exists(), f"{path} 不存在"
    return path.read_text(encoding="utf-8")


def section(text: str, name: str) -> str:
    """取 TOML 里 `[name]` 这一段（到下一个表头为止）。

    只做「逐节切块」，不做完整 TOML 解析 —— 满足 FR-A-06 的无第三方依赖要求。
    """
    pattern = re.compile(
        rf"^\[{re.escape(name)}\]\s*$(.*?)(?=^\[|\Z)", re.MULTILINE | re.DOTALL
    )
    match = pattern.search(text)
    if match is None:
        pytest.fail(f"pyproject.toml 缺少 [{name}] 段")
    return match.group(1)


def dependencies_of(project_block: str) -> dict[str, tuple[int, ...]]:
    """把 `dependencies = [ "python-docx>=1.2", ... ]` 解析成 {包名: 下限元组}。

    只扫数组内部 —— `[project]` 段里还有 description 等其它带引号的字段，不能一把抓。
    """
    array = re.search(
        r"^dependencies\s*=\s*\[(.*?)\]", project_block, re.MULTILINE | re.DOTALL
    )
    assert array is not None, "[project] 段缺 dependencies = [...]"
    result: dict[str, tuple[int, ...]] = {}
    for raw in re.findall(r'"([^"]+)"', array.group(1)):
        spec = raw.strip()
        match = re.match(r"^([A-Za-z0-9_.\-]+)\s*(?:>=\s*([0-9][0-9.]*))?$", spec)
        assert match is not None, f"依赖声明写成了无法判定的形式：{spec!r}"
        name, floor = match.group(1).lower(), match.group(2)
        result[name] = tuple(int(part) for part in floor.split(".")) if floor else ()
    return result


def _pad(version: tuple[int, ...], width: int) -> tuple[int, ...]:
    return version + (0,) * (width - len(version))


# --------------------------------------------------------------------------- #
# FR-A-01：pyproject.toml 存在 + 构建后端 + 身份 + src 布局
# --------------------------------------------------------------------------- #
def test_pyproject_exists_at_repo_root() -> None:
    assert PYPROJECT.is_file(), f"仓库根缺 pyproject.toml：{PYPROJECT}"
    assert PYPROJECT.stat().st_size > 0


def test_build_system_requires_setuptools_68_and_setuptools_backend() -> None:
    build = section(_read(PYPROJECT), "build-system")
    assert re.search(r'requires\s*=\s*\[\s*"setuptools>=68"\s*\]', build), build
    assert 'build-backend = "setuptools.build_meta"' in build, build


def test_project_identity_is_pep621() -> None:
    project = section(_read(PYPROJECT), "project")
    assert re.search(r'^name\s*=\s*"locus-office"\s*$', project, re.MULTILINE), project
    assert re.search(r'^version\s*=\s*"0\.5\.0"\s*$', project, re.MULTILINE), project
    assert re.search(r'^requires-python\s*=\s*">=3\.10"\s*$', project, re.MULTILINE), project


def test_package_dir_points_at_src() -> None:
    text = _read(PYPROJECT)
    legacy = section(text, "tool.setuptools")
    assert re.search(r'package-dir\s*=\s*\{\s*""\s*=\s*"src"\s*\}', legacy), legacy
    find = section(text, "tool.setuptools.packages.find")
    assert re.search(r'where\s*=\s*\[\s*"src"\s*\]', find), find
    assert re.search(r'include\s*=\s*\[\s*"bonsai_office\*"\s*\]', find), find


# --------------------------------------------------------------------------- #
# FR-A-02：console script 入口
# --------------------------------------------------------------------------- #
def test_console_script_points_to_cli_main() -> None:
    scripts = section(_read(PYPROJECT), "project.scripts")
    assert re.search(
        r'^\s*locus-cli\s*=\s*"bonsai_office\.cli:main"\s*$', scripts, re.MULTILINE
    ), scripts


# --------------------------------------------------------------------------- #
# D-7：依赖表覆盖源码里的第三方 import（漏一个就是干净 venv 里的 ImportError）
# --------------------------------------------------------------------------- #
def test_dependencies_cover_runtime_third_party_imports() -> None:
    declared = dependencies_of(section(_read(PYPROJECT), "project"))
    missing = sorted(set(REQUIRED_DEPENDENCIES) - set(declared))
    assert not missing, f"依赖表缺：{missing}（D-7 教训：filelock 就漏过一次）"

    too_low = {}
    for name, floor in REQUIRED_DEPENDENCIES.items():
        declared_floor = declared[name]
        if not declared_floor:  # 未写下限 ⇒ 视为不满足
            too_low[name] = {"declared": "无下限", "required": floor}
            continue
        width = max(len(floor), len(declared_floor))
        if _pad(declared_floor, width) < _pad(floor, width):
            too_low[name] = {"declared": declared_floor, "required": floor}
    assert not too_low, f"依赖下限低于实测可用版本：{too_low}"


# --------------------------------------------------------------------------- #
# FR-A-08 / R-9：9 个 artifacts 源文件在磁盘上、没被 .gitignore 吞掉、已被跟踪
# --------------------------------------------------------------------------- #
def test_nine_artifact_modules_present_on_disk() -> None:
    assert ARTIFACTS_DIR.is_dir(), f"缺目录：{ARTIFACTS_DIR}"
    found = tuple(sorted(path.name for path in ARTIFACTS_DIR.glob("*.py")))
    assert found == tuple(sorted(EXPECTED_ARTIFACT_MODULES)), (
        "artifacts 目录内容与 SPEC 004 §6.1 A-1 清单不一致："
        f"多出 {sorted(set(found) - set(EXPECTED_ARTIFACT_MODULES))}，"
        f"缺少 {sorted(set(EXPECTED_ARTIFACT_MODULES) - set(found))}"
    )


def test_artifacts_package_is_importable_when_installed() -> None:
    """装好之后 `bonsai_office.artifacts` 必须能找到 —— A-1 的原始症状就是找不到。

    未安装且未设 `PYTHONPATH=src` 时跳过：那是 R-1/R-2/R-10 的判定范围，
    本文件只守元数据与文件清单，避免在裸源码树上制造假红。
    """
    if importlib.util.find_spec("bonsai_office") is None:
        pytest.skip("bonsai_office 不可导入（未安装且未设 PYTHONPATH=src）")
    assert importlib.util.find_spec("bonsai_office.artifacts") is not None


def test_gitignore_anchors_root_artifacts_only() -> None:
    lines = [line.strip() for line in _read(GITIGNORE).splitlines()]
    live = [line for line in lines if line and not line.startswith("#")]
    assert "/artifacts/" in live, f"根锚点 /artifacts/ 不在 .gitignore：{live}"
    assert "artifacts/" not in live, (
        "裸 artifacts/ 会把 src/bonsai_office/artifacts/ 一并忽略（A-1 真因）"
    )
    for extra in ("*.egg-info/", "build/", "dist/"):
        assert extra in live, f".gitignore 缺安装产物规则 {extra}"


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    if shutil.which("git") is None or not (REPO_ROOT / ".git").exists():
        pytest.skip("非 git 检出（如 git archive 副本），git 断言不适用")
    return subprocess.run(
        ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=False
    )


def test_artifacts_sources_are_not_gitignored() -> None:
    for name in EXPECTED_ARTIFACT_MODULES:
        result = _git("check-ignore", "--no-index", f"src/bonsai_office/artifacts/{name}")
        assert result.returncode == 1, (
            f"{name} 被 .gitignore 命中：{result.stdout.strip()}（应为未被忽略，rc=1）"
        )


def test_root_artifacts_dir_stays_ignored() -> None:
    """根 artifacts/ 是模型产物目录，必须仍然被忽略 —— 不要把锚点改成宽匹配。"""
    result = _git("check-ignore", "--no-index", "artifacts/models/MANIFEST.md")
    assert result.returncode == 0, "根 artifacts/ 不再被忽略，模型产物会入库"


def test_artifact_sources_are_tracked_by_git() -> None:
    """产物模块必须全部入库，**且与这张名单逐字一致**。

    ★2026-11-14：旧断言写死 `len == 9`，`chart_derive.py` 加进来后一直是红的
    （交付说明里还把它当「环境问题」）。现在改成名单比对：新增模块必须登记，
    否则这条照样失败 —— 但失败原因会是「名单里有、git 里没有」而不是一个数字。
    """
    expected = {
        "__init__.py",
        "aggregation.py",
        "chart.py",
        "chart_categories.py",
        "chart_derive.py",
        "content.py",
        "docx_writer.py",
        "pptx_design.py",
    "pptx_lint.py",
    "pptx_writer.py",
        "slots.py",
        "xlsx_writer.py",
    }
    result = _git("ls-files", "src/bonsai_office/artifacts")
    tracked = {Path(line).name for line in result.stdout.splitlines() if line.strip()}
    assert tracked == expected, (
        f"产物模块名单不一致：git 有而名单没有 {sorted(tracked - expected)}；"
        f"名单有而 git 没有 {sorted(expected - tracked)}"
    )
