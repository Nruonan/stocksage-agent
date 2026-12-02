"""Context trimming helpers for LangChain agents."""

from __future__ import annotations

from typing import Any


def compact_history(history: list[Any] | None, max_messages: int = 8, max_chars: int = 6000) -> list[Any]:
    """Keep pinned system blocks plus the most recent turns before model calls.

    System messages (user preferences, long-term memory, historical analysis摘要)
    are hoisted to the front and never trimmed away by the message window; only the
    non-system dialogue is windowed by ``max_messages``.
    """
    if not history:
        return []

    pinned: list[Any] = []
    dialogue: list[Any] = []
    for item in history:
        if _is_system(item):
            pinned.append(item)
        else:
            dialogue.append(item)

    kept = pinned + (dialogue[-max_messages:] if max_messages > 0 else [])
    per_message_limit = max(1, max_chars // max(1, len(kept)))

    compacted: list[Any] = []
    for item in kept:
        if isinstance(item, dict):
            copied = dict(item)
            content = str(copied.get("content") or "")
            copied["content"] = _trim(content, per_message_limit)
            compacted.append(copied)
        else:
            compacted.append(item)
    return compacted


def _is_system(item: Any) -> bool:
    return isinstance(item, dict) and item.get("role") == "system"


def _trim(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "\n…（上下文已压缩）"
