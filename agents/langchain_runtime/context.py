"""Context trimming helpers for LangChain agents."""

from __future__ import annotations

from typing import Any


def compact_history(history: list[Any] | None, max_messages: int = 8, max_chars: int = 6000) -> list[Any]:
    """Keep recent messages and trim oversized content before model calls."""
    if not history:
        return []
    compacted: list[Any] = []
    for item in history[-max_messages:]:
        if isinstance(item, dict):
            copied = dict(item)
            content = str(copied.get("content") or "")
            copied["content"] = _trim(content, max_chars // max(1, max_messages))
            compacted.append(copied)
        else:
            compacted.append(item)
    return compacted


def _trim(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "\n…（上下文已压缩）"

