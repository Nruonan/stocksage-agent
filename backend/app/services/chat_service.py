"""
AI 对话助手服务层 — 协调者 Agent NDJSON 事件迭代（实现方案约定）
"""

from typing import Any, Iterator, List

from app.services import history_service


def iter_chat_stream_events(
    message: str,
    stock_code: str = "",
    stock_name: str = "",
    history: List[Any] | None = None,
    user_id: str = "default",
) -> Iterator[dict]:
    """产出与 POST /api/v1/chat/stream 一致的 NDJSON 事件字典。"""
    from agents.agent_system import get_agent_system

    asys = get_agent_system()
    text = message
    code = (stock_code or "").strip()
    name = (stock_name or "").strip()
    if (code or name).strip():
        text = f"[股票: {name}({code})] {message}"

    db_context = history_service.run_async_history_call(
        history_service.get_chat_context_messages(user_id=user_id, stock_code=code or None)
    )
    merged_history = list(history or [])
    merged_history.extend(db_context or [])

    assistant_parts: list[str] = []
    summary_parts: list[str] = []
    for event in asys.chat_stream(text, merged_history):
        if isinstance(event, dict):
            if event.get("type") == "delta":
                assistant_parts.append(event.get("content") or event.get("text") or "")
            elif event.get("type") == "summary":
                summary_parts.append(event.get("content") or event.get("text") or "")
        yield event

    assistant_text = "".join(assistant_parts).strip()
    if assistant_text:
        content = f"## 用户问题\n{message}\n\n## 助手回答\n{assistant_text}"
        summary_text = "\n".join(part.strip() for part in summary_parts if part and part.strip())
        if summary_text:
            content += f"\n\n**总结**: {summary_text}"
        save_kwargs = {
            "analysis_type": "chat",
            "content": content,
            "stock_code": code or None,
            "stock_name": name or None,
            "title": f"{name or code or 'AI'} AI 对话",
        }
        if user_id != "default":
            save_kwargs["user_id"] = user_id
        history_service.run_async_history_call(
            history_service.save_analysis(**save_kwargs)
        )
