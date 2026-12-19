"""内置示例（一键试用）：不需要用户准备材料也能跑通一次真实生成。"""

from __future__ import annotations

from pathlib import Path

#: key → (显示名, 一句话说明, 声明产物类型)
#:
#: ⚠️ 说明里**不写材料份数**：份数由 `materials/` 实际内容决定，前端另有
#: 「N 份示例材料」标签。写死数字会出现「卡片说两份、实际一份」的自相矛盾
#: （deck 示例为规避 2B 模型的双材料退化只保留 txt，实测见 samples/deck/extra/README.md）。
SAMPLE_SPECS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "quarterly-report": ("季度总结 Word", "材料 → 分节报告 + 数字溯源", ("docx",)),
    "deck": ("经营汇报 PPT", "材料 → 汇报演示 + 详细要点", ("pptx",)),
    "chart": ("季度对比图", "CSV → 柱状对比图", ("chart",)),
}


def samples_root() -> Path:
    return Path(__file__).resolve().parent / "samples"


def _materials(directory: Path) -> list[tuple[str, bytes]]:
    materials_dir = directory / "materials"
    found: list[tuple[str, bytes]] = []
    if materials_dir.is_dir():
        for path in sorted(materials_dir.rglob("*")):
            if path.is_file():
                found.append((path.relative_to(materials_dir).as_posix(), path.read_bytes()))
    return found


def load_sample(key: str) -> dict[str, object] | None:
    """读一个示例：请求文本 + 材料字节（只读，不改动磁盘上的样例）。"""
    if not key or key.startswith(".") or "/" in key or "\\" in key:
        return None
    if key not in SAMPLE_SPECS:
        return None
    directory = samples_root() / key
    request_file = directory / "request.txt"
    if not request_file.is_file():
        return None
    label, hint, expect = SAMPLE_SPECS[key]
    return {
        "key": key,
        "label": label,
        "hint": hint,
        "request": request_file.read_text(encoding="utf-8").strip(),
        "expect": list(expect),
        "materials": _materials(directory),
    }


def list_samples() -> list[dict[str, object]]:
    """给前端渲染示例卡片（含请求文本，便于「填入而不直接跑」）。"""
    items: list[dict[str, object]] = []
    for key in SAMPLE_SPECS:
        sample = load_sample(key)
        if sample is None:
            continue
        items.append(
            {
                "key": sample["key"],
                "label": sample["label"],
                "hint": sample["hint"],
                "expect": sample["expect"],
                "request": sample["request"],
                "materials": [name for name, _ in sample["materials"]],
            }
        )
    return items
