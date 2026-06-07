"""
分析历史记录服务 — 管理各类分析报告的历史存储与查询
"""

import asyncio
import logging
import threading
from datetime import date
from typing import Optional

from sqlalchemy import select, func, delete, or_
from app.models.conversation import ConversationMessage, ConversationSession
from app.models.database import async_session_factory
from app.models.history_models import AnalysisHistory


logger = logging.getLogger(__name__)
_history_event_loop: asyncio.AbstractEventLoop | None = None


def set_history_event_loop(loop: asyncio.AbstractEventLoop | None) -> None:
    """注册后端主事件循环，供同步流式生成器安全调度异步写库。"""
    global _history_event_loop
    _history_event_loop = loop


def _get_history_event_loop() -> asyncio.AbstractEventLoop | None:
    if _history_event_loop is None:
        return None
    if _history_event_loop.is_closed() or not _history_event_loop.is_running():
        return None
    return _history_event_loop


def run_async_history_call(coro):
    """在同步流式生成器中执行异步历史服务调用。"""
    target_loop = _get_history_event_loop()
    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None

    if target_loop is not None:
        if current_loop is target_loop:
            coro.close()
            raise RuntimeError("不能在后端主事件循环中同步等待历史写库")
        future = asyncio.run_coroutine_threadsafe(coro, target_loop)
        return future.result()

    if current_loop is None:
        return asyncio.run(coro)

    box = {}

    def _runner():
        new_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(new_loop)
        try:
            box["value"] = new_loop.run_until_complete(coro)
        except Exception as exc:
            box["error"] = exc
        finally:
            new_loop.close()

    thread = threading.Thread(target=_runner)
    thread.start()
    thread.join()
    if "error" in box:
        raise box["error"]
    return box.get("value")


async def save_analysis(
    analysis_type: str,
    content: str,
    user_id: str = "default",
    stock_code: Optional[str] = None,
    stock_name: Optional[str] = None,
    title: Optional[str] = None,
) -> dict:
    """保存分析报告到历史记录"""
    try:
        today = date.today().isoformat()
        async with async_session_factory() as db:
            record = AnalysisHistory(
                user_id=user_id,
                date=today,
                type=analysis_type,
                stock_code=stock_code,
                stock_name=stock_name,
                title=title or f"{analysis_type}_{today}",
                content=content,
            )
            db.add(record)
            await db.commit()
            await db.refresh(record)
            return {"success": True, "id": record.id}
    except Exception as e:
        logger.warning("保存分析历史失败: type=%s stock=%s error=%s", analysis_type, stock_code, e)
        return {"success": False, "error": str(e)}


async def get_chat_context_messages(
    user_id: str = "default",
    stock_code: Optional[str] = None,
    recent_chat_limit: int = 3,
    stock_analysis_limit: int = 3,
    max_chars: int = 4000,
) -> list[dict]:
    """读取最近历史记录，压缩为可传给 coordinator 的上下文消息。"""
    try:
        records: list[AnalysisHistory] = []
        seen_ids: set[int] = set()
        async with async_session_factory() as db:
            chat_stmt = (
                select(AnalysisHistory)
                .where(AnalysisHistory.user_id == user_id, AnalysisHistory.type == "chat")
                .order_by(AnalysisHistory.created_at.desc())
                .limit(recent_chat_limit)
            )
            chat_result = await db.execute(chat_stmt)
            for record in chat_result.scalars().all():
                records.append(record)
                if record.id is not None:
                    seen_ids.add(record.id)

            if stock_code:
                stock_stmt = (
                    select(AnalysisHistory)
                    .where(
                        AnalysisHistory.user_id == user_id,
                        AnalysisHistory.stock_code == stock_code,
                        or_(
                            AnalysisHistory.type == "sentiment",
                            AnalysisHistory.type == "data_analysis",
                            AnalysisHistory.type == "buffett",
                        ),
                    )
                    .order_by(AnalysisHistory.created_at.desc())
                    .limit(stock_analysis_limit)
                )
                stock_result = await db.execute(stock_stmt)
                for record in stock_result.scalars().all():
                    if record.id is not None and record.id in seen_ids:
                        continue
                    records.append(record)

        if not records:
            return []

        snippets = []
        per_record_limit = max(300, max_chars // max(1, len(records)))
        for record in records:
            title = record.title or record.type
            stock = ""
            if record.stock_code:
                stock = f" | 股票: {record.stock_name or ''}({record.stock_code})"
            content = _trim_text(record.content or "", per_record_limit)
            snippets.append(
                f"- 类型: {record.type} | 标题: {title}{stock} | 时间: {record.created_at}\n{content}"
            )

        context = "以下是数据库中可用于本轮对话的历史记录摘要，请仅作为上下文参考：\n" + "\n\n".join(snippets)
        return [{"role": "system", "content": _trim_text(context, max_chars)}]
    except Exception as e:
        logger.warning("读取聊天历史上下文失败: stock=%s error=%s", stock_code, e)
        return []


def _trim_text(text: str, limit: int) -> str:
    raw = text or ""
    if len(raw) <= limit:
        return raw
    return raw[:limit] + "\n…（历史上下文已压缩）"


async def get_history_list(
    analysis_type: Optional[str] = None,
    user_id: str = "default",
    limit: int = 20,
) -> dict:
    """获取历史记录列表"""
    try:
        async with async_session_factory() as db:
            conditions = [AnalysisHistory.user_id == user_id]
            if analysis_type:
                conditions.append(AnalysisHistory.type == analysis_type)

            stmt = select(AnalysisHistory).where(*conditions).order_by(
                AnalysisHistory.created_at.desc()
            ).limit(limit)
            result = await db.execute(stmt)
            records = result.scalars().all()

            count_stmt = select(func.count()).select_from(AnalysisHistory).where(*conditions)
            total = (await db.execute(count_stmt)).scalar()

            return {
                "success": True,
                "items": [r.to_dict() for r in records],
                "total": total or 0,
            }
    except Exception as e:
        return {"success": False, "items": [], "total": 0, "error": str(e)}


def _session_display_title(first_user_message: str | None, fallback: str | None) -> str:
    raw = (first_user_message or "").strip()
    if raw:
        return raw[:10]
    fallback_text = (fallback or "").strip()
    return fallback_text[:10] if fallback_text else "AI 对话"


async def get_chat_session_list(user_id: str = "default", limit: int = 20) -> dict:
    """按 user_id + session_id 聚合获取聊天历史默认列表。"""
    try:
        safe_limit = max(1, min(int(limit or 20), 100))
        async with async_session_factory() as db:
            stmt = (
                select(ConversationSession)
                .where(ConversationSession.user_id == user_id)
                .order_by(ConversationSession.updated_at.desc())
                .limit(safe_limit)
            )
            result = await db.execute(stmt)
            sessions = result.scalars().all()

            count_stmt = select(func.count()).select_from(ConversationSession).where(
                ConversationSession.user_id == user_id
            )
            total = (await db.execute(count_stmt)).scalar() or 0

            items = []
            for session in sessions:
                first_user_stmt = (
                    select(ConversationMessage)
                    .where(
                        ConversationMessage.user_id == user_id,
                        ConversationMessage.session_id == session.id,
                        ConversationMessage.role == "user",
                    )
                    .order_by(ConversationMessage.created_at.asc())
                    .limit(1)
                )
                first_user = (await db.execute(first_user_stmt)).scalar_one_or_none()

                recent_stmt = (
                    select(ConversationMessage)
                    .where(
                        ConversationMessage.user_id == user_id,
                        ConversationMessage.session_id == session.id,
                    )
                    .order_by(ConversationMessage.created_at.desc())
                    .limit(2)
                )
                recent_messages = list(reversed((await db.execute(recent_stmt)).scalars().all()))
                snippet_parts = []
                for msg in recent_messages:
                    role = "用户" if msg.role == "user" else "助手" if msg.role == "assistant" else msg.role
                    snippet_parts.append(f"{role}: {(msg.content or '').strip()[:80]}")

                items.append(
                    {
                        "source_type": "conversation_session",
                        "source_id": str(session.id),
                        "analysis_type": "chat",
                        "title": _session_display_title(first_user.content if first_user else None, session.title),
                        "snippet": "\n".join(snippet_parts),
                        "created_at": session.updated_at.isoformat() if session.updated_at else None,
                        "stock_code": session.stock_code,
                        "stock_name": session.stock_name,
                        "extra": {
                            "session_id": session.id,
                            "first_user_message_id": first_user.id if first_user else None,
                        },
                    }
                )

            return {"success": True, "items": items, "total": total}
    except Exception as e:
        return {"success": False, "items": [], "total": 0, "error": str(e)}


async def get_history_detail(record_id: int, user_id: str = "default") -> dict:
    """获取单条历史记录详情"""
    try:
        async with async_session_factory() as db:
            stmt = select(AnalysisHistory).where(
                AnalysisHistory.id == record_id,
                AnalysisHistory.user_id == user_id,
            )
            result = await db.execute(stmt)
            record = result.scalar_one_or_none()
            if not record:
                return {"success": False, "error": "记录不存在"}
            return {"success": True, "record": record.to_dict()}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def delete_history(record_id: int, user_id: str = "default") -> dict:
    """删除单条历史记录"""
    try:
        async with async_session_factory() as db:
            stmt = select(AnalysisHistory).where(
                AnalysisHistory.id == record_id,
                AnalysisHistory.user_id == user_id,
            )
            result = await db.execute(stmt)
            record = result.scalar_one_or_none()
            if not record:
                return {"success": False, "error": "记录不存在"}
            await db.delete(record)
            await db.commit()
            return {"success": True, "message": "已删除"}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def clear_today_history(analysis_type: Optional[str] = None, user_id: str = "default") -> dict:
    """清空今日历史记录"""
    try:
        today = date.today().isoformat()
        async with async_session_factory() as db:
            conditions = [AnalysisHistory.user_id == user_id, AnalysisHistory.date == today]
            if analysis_type:
                conditions.append(AnalysisHistory.type == analysis_type)
            stmt = delete(AnalysisHistory).where(*conditions)
            result = await db.execute(stmt)
            await db.commit()
            return {"success": True, "count": result.rowcount}
    except Exception as e:
        return {"success": False, "error": str(e)}
