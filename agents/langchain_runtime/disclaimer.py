"""Disclaimer injection — compliance guard that does not rely on prompt compliance.

流式回答在出口处统一判定一次，避免逐 chunk 判断导致的半句截断与重复注入。
"""

from __future__ import annotations

DISCLAIMER_TEXT = "以上内容仅供参考，不构成投资建议。"
# 模型自带文案可能略有差异，命中任一即视为已声明
_DISCLAIMER_MARKERS = ("不构成投资建议", "不构成任何投资建议", "不构成买卖建议")


def has_disclaimer(text: str) -> bool:
    return any(marker in (text or "") for marker in _DISCLAIMER_MARKERS)


def disclaimer_delta() -> str:
    """出口追加用的 delta 片段（带空行，接在正文之后）。"""
    return f"\n\n> {DISCLAIMER_TEXT}"


def ensure_disclaimer(text: str) -> str:
    """幂等追加免责声明；已含则原样返回。"""
    if has_disclaimer(text):
        return text
    body = (text or "").rstrip()
    if not body:
        return DISCLAIMER_TEXT
    return f"{body}\n\n> {DISCLAIMER_TEXT}"
