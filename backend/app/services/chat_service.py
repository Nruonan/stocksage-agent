"""
AI 对话助手服务层 — 协调者 Agent NDJSON 事件迭代（实现方案约定）
"""

import logging
from typing import Any, Iterator, List

from app.services import history_service, record_service
from app.models.database import async_session_factory
from app.services import preference_service
from app.services import session_insight_service


logger = logging.getLogger(__name__)


def iter_chat_stream_events(
    message: str,
    stock_code: str = "",
    stock_name: str = "",
    history: List[Any] | None = None,
    selected_tools: list[str] | None = None,
    user_id: str = "default",
    session_id: int | None = None,
    general_chat: bool = False,
) -> Iterator[dict]:
    """产出与 POST /api/v1/chat/stream 一致的 NDJSON 事件字典。"""
    from agents.agent_system import get_agent_system

    asys = get_agent_system()
    text = message
    code = (stock_code or "").strip()
    name = (stock_name or "").strip()
    if (code or name).strip() and not general_chat:
        text = f"[股票: {name}({code})] {message}"

    session_result = history_service.run_async_history_call(
        record_service.get_or_create_conversation_session(
            user_id=user_id,
            stock_code=code or None,
            stock_name=name or None,
            title_seed=message,
            session_id=session_id,
        )
    )
    active_session_id = None
    if session_result.get("success"):
        active_session_id = session_result["session"]["id"]
        yield {
            "type": "meta",
            "session_id": active_session_id,
            "stock_code": code,
            "stock_name": name,
        }
    else:
        logger.warning("创建对话会话失败: user=%s error=%s", user_id, session_result.get("error"))

    conversation_context = history_service.run_async_history_call(
        record_service.get_recent_conversation_context_messages(
            user_id=user_id,
            session_id=active_session_id,
        )
    )
    preference_context = _load_preference_context(user_id)
    db_context = history_service.run_async_history_call(
        history_service.get_chat_context_messages(user_id=user_id, stock_code=code or None)
    )
    if active_session_id is not None:
        save_user_result = history_service.run_async_history_call(
            record_service.save_conversation_message(
                session_id=active_session_id,
                user_id=user_id,
                role="user",
                content=message,
                stock_code=code or None,
                stock_name=name or None,
            )
        )
        if not save_user_result.get("success"):
            logger.warning("保存用户对话消息失败: session=%s error=%s", active_session_id, save_user_result.get("error"))

    merged_history = list(history or [])
    if preference_context:
        merged_history.append({"role": "system", "content": preference_context})
    insight_context = session_insight_service.build_context_text(user_id)
    if insight_context:
        merged_history.append({"role": "system", "content": insight_context})
    merged_history.extend(conversation_context or [])
    merged_history.extend(db_context or [])

    assistant_parts: list[str] = []
    summary_parts: list[str] = []
    stream = (
        asys.general_chat_stream(text, merged_history, selected_tools=selected_tools or [])
        if general_chat
        else asys.chat_stream(text, merged_history)
    )
    for event in stream:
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
        if active_session_id is not None:
            save_assistant_result = history_service.run_async_history_call(
                record_service.save_conversation_message(
                    session_id=active_session_id,
                    user_id=user_id,
                    role="assistant",
                    content=assistant_text,
                    stock_code=code or None,
                    stock_name=name or None,
                )
            )
            if not save_assistant_result.get("success"):
                logger.warning(
                    "保存助手对话消息失败: session=%s error=%s",
                    active_session_id,
                    save_assistant_result.get("error"),
                )
        save_kwargs = {
            "analysis_type": "chat",
            "content": content,
            "stock_code": code or None,
            "stock_name": name or None,
            "title": f"{name or code or '通用金融'} AI 对话",
        }
        if user_id != "default":
            save_kwargs["user_id"] = user_id
        history_service.run_async_history_call(
            history_service.save_analysis(**save_kwargs)
        )
        try:
            history_service.run_async_history_call(
                session_insight_service.rebuild_user_insights(user_id)
            )
        except Exception as exc:
            logger.debug("重建会话洞察失败: user=%s error=%s", user_id, exc)


def iter_general_chat_stream_events(
    message: str,
    history: List[Any] | None = None,
    selected_tools: list[str] | None = None,
    user_id: str = "default",
    session_id: int | None = None,
) -> Iterator[dict]:
    """通用金融聊天流：独立于股票 Agent 路由。"""
    yield from iter_chat_stream_events(
        message=message,
        stock_code="",
        stock_name="",
        history=history,
        selected_tools=selected_tools or [],
        user_id=user_id,
        session_id=session_id,
        general_chat=True,
    )


async def _get_preference_context(user_id: str) -> str:
    async with async_session_factory() as db:
        return await preference_service.get_preference_context(db, user_id=user_id)


def _load_preference_context(user_id: str) -> str:
    try:
        return (history_service.run_async_history_call(_get_preference_context(user_id)) or "").strip()
    except Exception as exc:
        logger.debug("读取用户偏好上下文失败: user=%s error=%s", user_id, exc)
        return ""
