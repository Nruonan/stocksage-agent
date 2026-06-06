"""Convert LangChain stream chunks to the existing NDJSON event contract."""

from __future__ import annotations

from typing import Any, Iterator


def chunk_to_events(chunk: Any) -> list[dict]:
    """Map one LangChain stream chunk to StockSage UI events."""
    if not isinstance(chunk, dict):
        text = _message_text(chunk)
        return [{"type": "delta", "content": text}] if text else []

    chunk_type = chunk.get("type")
    data = chunk.get("data")

    if chunk_type == "messages":
        token = data[0] if isinstance(data, (list, tuple)) and data else data
        text = _message_text(token)
        return [{"type": "delta", "content": text}] if text else []

    if chunk_type == "updates":
        return _updates_to_events(data)

    if chunk_type == "custom" and data:
        return [{"type": "status", "content": str(data)}]

    text = _message_text(data or chunk)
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
        tool_calls = getattr(message, "tool_calls", None)
        if tool_calls:
            names = ", ".join(str(call.get("name", "")) for call in tool_calls if isinstance(call, dict))
            events.append({"type": "status", "content": f"正在调用工具: {names or source}"})
            continue
        if source == "tools" or message.__class__.__name__.lower().endswith("toolmessage"):
            text = _message_text(message)
            events.append({"type": "status", "content": f"工具返回: {_shorten(text)}"})
    return events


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


def _shorten(text: str, limit: int = 120) -> str:
    t = (text or "").strip().replace("\n", " ")
    return t if len(t) <= limit else t[:limit] + "..."

