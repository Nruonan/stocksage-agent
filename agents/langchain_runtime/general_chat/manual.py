"""On-demand loading of the analysis manuals under `skills/个股分析/` (#42).

按 answer_shape 与维度选篇，只注入相关章节；按文件 mtime 缓存，改手册无需重启。
`quick_quote` 不注入任何手册，避免为一行行情塞进整套方法论。
"""

from __future__ import annotations

from pathlib import Path

from agents.text_truncation import truncate_at_natural_boundary

_MANUAL_DIR = Path(__file__).resolve().parents[3] / "skills" / "个股分析"
_MAX_CHARS = 6000
# 手册篇幅上限（单次注入总量）
_SHAPE_TO_FILES = {
    "stock_analysis": ("01-analysis-flow.md", "03-pitfalls.md"),
    "research": ("01-analysis-flow.md", "02-source-grading.md"),
    "explain": ("02-source-grading.md",),
    "chat": (),
    "quick_quote": (),
}
# (mtime, 内容) 缓存
_CACHE: dict[str, tuple[float, str]] = {}


def load_manual(answer_shape: str, dims: list[str] | None = None) -> str:
    """返回拼接后的手册文本；无匹配或读取失败返回空串。"""
    files = _files_for(answer_shape, dims or [])
    if not files:
        return ""
    parts = [text for text in (_read(name) for name in files) if text]
    if not parts:
        return ""
    merged = "\n\n---\n\n".join(parts)
    return truncate_at_natural_boundary(merged, _MAX_CHARS, "\n\n…（手册已截断）")


def _files_for(answer_shape: str, dims: list[str]) -> tuple[str, ...]:
    shape = (answer_shape or "").strip()
    files = list(_SHAPE_TO_FILES.get(shape, ()))
    # 风险维度必带误区拦截，即使 shape 未显式声明
    if "risk" in dims and "03-pitfalls.md" not in files:
        files.append("03-pitfalls.md")
    return tuple(files)


def _read(name: str) -> str:
    path = _MANUAL_DIR / name
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return ""
    cached = _CACHE.get(name)
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    text = _strip_front_matter(text)
    _CACHE[name] = (mtime, text)
    return text


def _strip_front_matter(text: str) -> str:
    if not text.startswith("---"):
        return text.strip()
    parts = text.split("---", 2)
    return parts[2].strip() if len(parts) == 3 else text.strip()
