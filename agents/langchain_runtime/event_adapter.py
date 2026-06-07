"""Convert LangChain stream chunks to the existing NDJSON event contract."""

from __future__ import annotations

from typing import Any, Iterator


def chunk_to_events(chunk: Any) -> list[dict]:
    """Map one LangChain stream chunk to StockSage UI events."""
    if not isinstance(chunk, dict):
        if _is_tool_or_tool_call_message(chunk):
            return []
        text = _message_text(chunk)
        return [{"type": "delta", "content": text}] if text else []

    chunk_type = chunk.get("type")
    data = chunk.get("data")

    if chunk_type == "messages":
        token = data[0] if isinstance(data, (list, tuple)) and data else data
        if _is_tool_or_tool_call_message(token):
            return []
        text = _message_text(token)
        return [{"type": "delta", "content": text}] if text else []

    if chunk_type == "updates":
        return _updates_to_events(data)

    if chunk_type == "custom" and data:
        return [{"type": "status", "content": str(data)}]

    fallback_message = data or chunk
    if _is_tool_or_tool_call_message(fallback_message):
        return []
    text = _message_text(fallback_message)
    return [{"type": "delta", "content": text}] if text else []


def stream_to_events(chunks: Iterator[Any]) -> Iterator[dict]:
    for chunk in chunks:
        for event in chunk_to_events(chunk):
            yield event


def final_text_from_result(result: Any) -> str:
    """Extract final assistant text from a LangChain agent result."""
    if isinstance(result, dict):
        structured = result.get("structured_response")
        if structured is not None:
            return str(structured)
        messages = result.get("messages") or []
        if messages:
            return _message_text(messages[-1])
    return _message_text(result)


def _updates_to_events(data: Any) -> list[dict]:
    if not isinstance(data, dict):
        return []

    events: list[dict] = []
    for source, update in data.items():
        if not isinstance(update, dict):
            continue
        messages = update.get("messages") or []
        if not messages:
            continue
        message = messages[-1]
        if _has_tool_calls(message):
            events.append({"type": "status", "content": "正在获取外部信息..."})
            continue
        if source == "tools" or _is_tool_message(message):
            text = _message_text(message)
            if text:
                events.append({"type": "status", "content": text})
            continue
    return events


def _is_tool_or_tool_call_message(message: Any) -> bool:
    return _is_tool_message(message) or _has_tool_calls(message)


def _is_tool_message(message: Any) -> bool:
    if message is None:
        return False
    class_name = message.__class__.__name__.lower()
    if class_name.endswith("toolmessage"):
        return True
    message_type = getattr(message, "type", "")
    return str(message_type).lower() == "tool"


def _has_tool_calls(message: Any) -> bool:
    return bool(getattr(message, "tool_calls", None))


def _message_text(message: Any) -> str:
    if message is None:
        return ""
    text = getattr(message, "text", None)
    if text:
        return str(text)
    content = getattr(message, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                parts.append(str(item.get("text") or item.get("content") or ""))
            else:
                parts.append(str(item))
        return "".join(parts)
    blocks = getattr(message, "content_blocks", None)
    if isinstance(blocks, list):
        parts = []
        for block in blocks:
            if isinstance(block, dict):
                parts.append(str(block.get("text") or block.get("content") or ""))
            else:
                parts.append(str(block))
        return "".join(parts)
    if isinstance(message, str):
        return message
    return ""
