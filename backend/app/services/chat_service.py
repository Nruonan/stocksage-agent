"""
AI 对话助手服务层 — 协调者 Agent NDJSON 事件迭代（实现方案约定）

一轮对话顺序固定为：建/取会话 → 占会话锁 → 装载上下文 → 落用户消息 → 流式生成 →
finally 中落助手消息与分析历史（异常/取消时保留已生成的部分）。
"""

import logging
import re
import threading
from typing import Any, Iterator, List

from app.services import history_service, record_service
from app.models.database import async_session_factory
from app.services import preference_service
from app.services import session_insight_service


logger = logging.getLogger(__name__)

# 会话级互斥：同一会话同时只允许一轮生成，避免并发交错落库/上下文互相污染。
# 条目带引用计数：只回收 refs==0 且未被占用的锁，防止"已取出但尚未 acquire"
# 的锁被清理分支弹出，导致同一会话拿到两把不同的锁并行两轮。
_SESSION_LOCKS: dict[int, "_SessionLockEntry"] = {}
_SESSION_LOCKS_GUARD = threading.Lock()
_SESSION_LOCKS_MAX = 256


class _SessionLockEntry:
    __slots__ = ("lock", "refs")

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.refs = 0


def _acquire_session_lock(session_id: int) -> threading.Lock | None:
    """非阻塞占用会话锁；已被占用返回 None。acquire 与锁表维护在同一把 guard 内。"""
    with _SESSION_LOCKS_GUARD:
        entry = _SESSION_LOCKS.get(session_id)
        if entry is None:
            entry = _SESSION_LOCKS[session_id] = _SessionLockEntry()
        if not entry.lock.acquire(blocking=False):
            return None
        entry.refs += 1
        if len(_SESSION_LOCKS) > _SESSION_LOCKS_MAX:
            _prune_session_locks()
    return entry.lock


def _release_session_lock(lock: threading.Lock) -> None:
    with _SESSION_LOCKS_GUARD:
        for session_id, entry in list(_SESSION_LOCKS.items()):
            if entry.lock is not lock:
                continue
            entry.refs -= 1
            if entry.refs <= 0:
                _SESSION_LOCKS.pop(session_id, None)
            break
        lock.release()


def _prune_session_locks() -> None:
    """回收空闲锁；调用方必须持有 _SESSION_LOCKS_GUARD。"""
    for session_id, entry in list(_SESSION_LOCKS.items()):
        if entry.refs <= 0 and not entry.lock.locked():
            _SESSION_LOCKS.pop(session_id, None)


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
    """产出 WS /api/v1/chat/ws 使用的事件字典。"""
    from agents.agent_system import get_agent_system

    asys = get_agent_system()
    text = message
    code = (stock_code or "").strip()
    name = (stock_name or "").strip()
    if code or name:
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
    session_stock_code = ""
    session_stock_name = ""
    if session_result.get("success"):
        session = session_result["session"]
        active_session_id = session["id"]
        # #25：会话标的只用于指代句继承，不写入 text/落库，避免"大盘怎么样"被当成个股
        session_stock_code = (session.get("stock_code") or "").strip()
        session_stock_name = (session.get("stock_name") or "").strip()
        yield {
            "type": "meta",
            "session_id": active_session_id,
            "stock_code": code,
            "stock_name": name,
        }
    else:
        logger.warning("创建对话会话失败: user=%s error=%s", user_id, session_result.get("error"))

    session_lock = None
    if active_session_id is not None:
        session_lock = _acquire_session_lock(active_session_id)
        if session_lock is None:
            yield {
                "type": "error",
                "code": "session_busy",
                "content": "当前会话正在生成回答，请稍候再试",
                "message": "当前会话正在生成回答，请稍候再试",
            }
            return

    assistant_parts: list[str] = []
    summary_parts: list[str] = []
    try:
        merged_history = _build_merged_history(
            history=history,
            user_id=user_id,
            session_id=active_session_id,
            stock_code=code,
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
                logger.warning(
                    "保存用户对话消息失败: session=%s error=%s",
                    active_session_id,
                    save_user_result.get("error"),
                )

        stream = (
            asys.general_chat_stream(
                text,
                merged_history,
                selected_tools=selected_tools or [],
                session_entity=_session_entity(
                    code or session_stock_code, name or session_stock_name
                ),
            )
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
    finally:
        # 流被异常/取消/断连截断时也要落库，避免留下「只有提问没有回答」的脏记录
        try:
            _persist_turn(
                user_id=user_id,
                session_id=active_session_id,
                message=message,
                stock_code=code,
                stock_name=name,
                assistant_parts=assistant_parts,
                summary_parts=summary_parts,
            )
        except Exception as exc:
            logger.warning("保存本轮对话失败: session=%s error=%s", active_session_id, exc)
        if session_lock is not None:
            _release_session_lock(session_lock)


def _session_entity(code: str, name: str):
    """把会话标的包装成 StockEntity，供快通道指代句继承；无代码返回 None。"""
    target = (code or "").strip()
    if not target:
        return None
    from agents.langchain_runtime.general_chat.entities import StockEntity

    return StockEntity(code=target, name=(name or "").strip(), confidence=0.85, source="session")


def iter_general_chat_stream_events(
    message: str,
    history: List[Any] | None = None,
    selected_tools: list[str] | None = None,
    user_id: str = "default",
    session_id: int | None = None,
    stock_code: str = "",
    stock_name: str = "",
) -> Iterator[dict]:
    """通用金融聊天流：独立于股票 Agent 路由；携带标的时按个股上下文回答。"""
    yield from iter_chat_stream_events(
        message=message,
        stock_code=stock_code,
        stock_name=stock_name,
        history=history,
        selected_tools=selected_tools or [],
        user_id=user_id,
        session_id=session_id,
        general_chat=True,
    )


def iter_deep_research_stream_events(
    message: str,
    stock_code: str = "",
    stock_name: str = "",
    history: List[Any] | None = None,
    user_id: str = "default",
    session_id: int | None = None,
    horizon: str = "mid",
    style: str = "稳健",
    deadline_seconds: int = 180,
) -> Iterator[dict]:
    """深通道（多智能体深度研究）事件流。

    与快通道共用会话创建/落库/会话锁逻辑，生成段换成 deep_research 编排器；
    history 不注入编排器——深通道每次都是独立命题，评分与结论只由当轮证据决定。
    """
    from agents.agent_system import get_agent_system

    code = (stock_code or "").strip()
    name = (stock_name or "").strip()
    if not code and message:
        # 允许直接在消息里给 6 位代码（如「600519 深度分析」）
        match = re.search(r"(?<!\d)([03456]\d{5})(?!\d)", message)
        if match:
            code = match.group(1)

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

    session_lock = None
    if active_session_id is not None:
        session_lock = _acquire_session_lock(active_session_id)
        if session_lock is None:
            yield {
                "type": "error",
                "code": "session_busy",
                "content": "当前会话正在生成回答，请稍候再试",
                "message": "当前会话正在生成回答，请稍候再试",
            }
            return

    assistant_parts: list[str] = []
    try:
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
                logger.warning(
                    "保存用户对话消息失败: session=%s error=%s",
                    active_session_id,
                    save_user_result.get("error"),
                )

        question = message
        if code and not message.strip():
            question = f"深度分析 {name or code}"
        stream = get_agent_system().deep_research_stream(
            code=code,
            question=question,
            user_id=user_id,
            horizon=horizon,
            style=style,
            deadline_seconds=deadline_seconds,
        )
        for event in stream:
            if isinstance(event, dict) and event.get("type") == "delta":
                assistant_parts.append(event.get("content") or "")
            yield event
    finally:
        try:
            _persist_turn(
                user_id=user_id,
                session_id=active_session_id,
                message=message,
                stock_code=code,
                stock_name=name,
                assistant_parts=assistant_parts,
                summary_parts=[],
            )
        except Exception as exc:
            logger.warning("保存本轮对话失败: session=%s error=%s", active_session_id, exc)
        if session_lock is not None:
            _release_session_lock(session_lock)


def _build_merged_history(
    *,
    history: List[Any] | None,
    user_id: str,
    session_id: int | None,
    stock_code: str,
) -> list[Any]:
    """拼装送给模型的历史。

    偏好、长期记忆、历史分析摘要放在最前面（下游 compact_history 会固定保留开头 system 段）；
    对话上下文只取一个权威来源：有服务端会话消息时用会话消息，否则回落到前端传入的 history，
    避免同一轮问答被重复注入。
    """
    merged: list[Any] = []

    preference_context = _load_preference_context(user_id)
    if preference_context:
        merged.append({"role": "system", "content": preference_context})
    insight_context = _load_insight_context(user_id)
    if insight_context:
        merged.append({"role": "system", "content": insight_context})

    db_context = history_service.run_async_history_call(
        history_service.get_chat_context_messages(
            user_id=user_id,
            stock_code=stock_code or None,
            session_id=session_id,
        )
    )
    merged.extend(db_context or [])

    conversation_context = history_service.run_async_history_call(
        record_service.get_recent_conversation_context_messages(
            user_id=user_id,
            session_id=session_id,
        )
    )
    if conversation_context:
        merged.extend(conversation_context)
    else:
        merged.extend(item for item in (history or []) if isinstance(item, dict))
    return merged


def _persist_turn(
    *,
    user_id: str,
    session_id: int | None,
    message: str,
    stock_code: str,
    stock_name: str,
    assistant_parts: list[str],
    summary_parts: list[str],
) -> None:
    """落库本轮助手回答与分析历史；只保存已经生成出来的内容。"""
    assistant_text = "".join(assistant_parts).strip()
    if not assistant_text:
        return

    if session_id is not None:
        save_assistant_result = history_service.run_async_history_call(
            record_service.save_conversation_message(
                session_id=session_id,
                user_id=user_id,
                role="assistant",
                content=assistant_text,
                stock_code=stock_code or None,
                stock_name=stock_name or None,
            )
        )
        if not save_assistant_result.get("success"):
            logger.warning(
                "保存助手对话消息失败: session=%s error=%s",
                session_id,
                save_assistant_result.get("error"),
            )

    content = f"## 用户问题\n{message}\n\n## 助手回答\n{assistant_text}"
    summary_text = "\n".join(part.strip() for part in summary_parts if part and part.strip())
    if summary_text:
        content += f"\n\n**总结**: {summary_text}"

    save_kwargs = {
        "analysis_type": "chat",
        "content": content,
        "stock_code": stock_code or None,
        "stock_name": stock_name or None,
        "title": f"{stock_name or stock_code or '通用金融'} AI 对话",
    }
    if user_id != "default":
        save_kwargs["user_id"] = user_id
    history_service.run_async_history_call(history_service.save_analysis(**save_kwargs))

    try:
        history_service.run_async_history_call(
            session_insight_service.rebuild_user_insights(user_id)
        )
    except Exception as exc:
        logger.warning("重建会话洞察失败: user=%s error=%s", user_id, exc)


async def _get_preference_context(user_id: str) -> str:
    async with async_session_factory() as db:
        return await preference_service.get_preference_context(db, user_id=user_id)


def _load_preference_context(user_id: str) -> str:
    try:
        return (history_service.run_async_history_call(_get_preference_context(user_id)) or "").strip()
    except Exception as exc:
        logger.warning("读取用户偏好上下文失败: user=%s error=%s", user_id, exc)
        return ""


def _load_insight_context(user_id: str) -> str:
    try:
        return (session_insight_service.build_context_text(user_id) or "").strip()
    except Exception as exc:
        logger.warning("读取会话洞察上下文失败: user=%s error=%s", user_id, exc)
        return ""
