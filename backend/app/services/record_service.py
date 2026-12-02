"""
细粒度数据库记录服务。

Phase 2：conversation_sessions / conversation_messages
Phase 3：analysis_runs / analysis_events / analysis_artifacts
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any, Optional

from sqlalchemy import func, select

from app.models.analysis_run import AnalysisArtifact, AnalysisEvent, AnalysisRun
from app.models.conversation import ConversationMessage, ConversationSession
from app.models.database import async_session_factory


logger = logging.getLogger(__name__)
PERSISTED_ANALYSIS_EVENT_TYPES = {"meta", "status", "thinking", "summary", "error", "done"}


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _trim_title(text: str, fallback: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return fallback
    return raw[:256]


def _chat_session_title(text: str, fallback: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return fallback
    return raw[:10]


def _estimate_token_count(content: str) -> int:
    """粗估 token：中日韩字符按 1 字 1 token，其余字符按 4 字符 1 token。"""
    if not content:
        return 0
    cjk = sum(1 for ch in content if _is_cjk(ch))
    other = len(content) - cjk
    return max(1, cjk + (other + 3) // 4)


def _is_cjk(ch: str) -> bool:
    code = ord(ch)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3000 <= code <= 0x303F
        or 0xFF00 <= code <= 0xFFEF
    )


def event_content(event: Any) -> str:
    if not isinstance(event, dict):
        return str(event)
    return str(event.get("content") or event.get("text") or event.get("message") or "")


def should_persist_analysis_event(event: Any) -> bool:
    """只保存关键过程事件；delta 正文由 analysis_artifacts 保存完整结果。"""
    if not isinstance(event, dict):
        return False
    event_type = str(event.get("type") or "message").strip().lower()
    return event_type in PERSISTED_ANALYSIS_EVENT_TYPES


async def get_or_create_conversation_session(
    user_id: str,
    stock_code: Optional[str] = None,
    stock_name: Optional[str] = None,
    title_seed: Optional[str] = None,
    session_id: Optional[int] = None,
) -> dict:
    """获取指定会话，或创建一个新的 active 会话。"""
    try:
        async with async_session_factory() as db:
            if session_id is not None:
                result = await db.execute(
                    select(ConversationSession).where(
                        ConversationSession.id == session_id,
                        ConversationSession.user_id == user_id,
                    )
                )
                existing = result.scalar_one_or_none()
                if existing is not None:
                    return {"success": True, "session": existing.to_dict()}

            stock = (stock_code or "").strip() or None
            name = (stock_name or "").strip() or None
            fallback_title = f"{name or stock} AI 对话" if (name or stock) else "AI 对话"
            session = ConversationSession(
                user_id=user_id,
                title=_chat_session_title(title_seed or "", fallback_title),
                stock_code=stock,
                stock_name=name,
                status="active",
            )
            db.add(session)
            await db.commit()
            await db.refresh(session)
            return {"success": True, "session": session.to_dict()}
    except Exception as exc:
        logger.warning("保存对话会话失败: user=%s stock=%s error=%s", user_id, stock_code, exc)
        return {"success": False, "error": str(exc)}


async def save_conversation_message(
    session_id: int,
    user_id: str,
    role: str,
    content: str,
    stock_code: Optional[str] = None,
    stock_name: Optional[str] = None,
) -> dict:
    """保存一条对话消息。"""
    try:
        async with async_session_factory() as db:
            message = ConversationMessage(
                session_id=session_id,
                user_id=user_id,
                role=role,
                content=content,
                stock_code=(stock_code or "").strip() or None,
                stock_name=(stock_name or "").strip() or None,
                token_count=_estimate_token_count(content),
            )
            db.add(message)
            session = await db.get(ConversationSession, session_id)
            if session is not None:
                session.updated_at = func.now()
            await db.commit()
            await db.refresh(message)
            return {"success": True, "message": message.to_dict()}
    except Exception as exc:
        logger.warning("保存对话消息失败: session=%s role=%s error=%s", session_id, role, exc)
        return {"success": False, "error": str(exc)}


async def get_recent_conversation_context_messages(
    user_id: str,
    session_id: Optional[int] = None,
    limit: int = 10,
) -> list[dict]:
    """读取当前会话最近消息，转换为 Agent history。"""
    try:
        if session_id is None:
            return []
        async with async_session_factory() as db:
            stmt = (
                select(ConversationMessage)
                .where(
                    ConversationMessage.user_id == user_id,
                    ConversationMessage.session_id == session_id,
                )
                .order_by(ConversationMessage.created_at.desc())
                .limit(limit)
            )
            result = await db.execute(stmt)
            records = list(reversed(result.scalars().all()))
            return [{"role": item.role, "content": item.content} for item in records]
    except Exception as exc:
        logger.warning("读取对话消息上下文失败: session=%s error=%s", session_id, exc)
        return []


async def create_analysis_run(
    analysis_type: str,
    user_id: str,
    title: str,
    stock_code: Optional[str] = None,
    stock_name: Optional[str] = None,
    request_payload: Optional[dict] = None,
    session_id: Optional[int] = None,
) -> dict:
    """创建一次分析任务记录。"""
    try:
        async with async_session_factory() as db:
            run = AnalysisRun(
                user_id=user_id,
                session_id=session_id,
                analysis_type=analysis_type,
                stock_code=(stock_code or "").strip() or None,
                stock_name=(stock_name or "").strip() or None,
                title=_trim_title(title, f"{analysis_type} 分析"),
                status="running",
                request_payload=_json_dumps(request_payload or {}),
            )
            db.add(run)
            await db.commit()
            await db.refresh(run)
            return {"success": True, "run": run.to_dict()}
    except Exception as exc:
        logger.warning("创建分析任务失败: type=%s stock=%s error=%s", analysis_type, stock_code, exc)
        return {"success": False, "error": str(exc)}


async def save_analysis_event(run_id: int, event_index: int, event: dict) -> dict:
    """保存一条分析流式事件。"""
    try:
        if not should_persist_analysis_event(event):
            return {"success": True, "skipped": True, "event": None}
        event_type = str(event.get("type") or "message")[:32] if isinstance(event, dict) else "message"
        async with async_session_factory() as db:
            record = AnalysisEvent(
                run_id=run_id,
                event_index=event_index,
                event_type=event_type,
                content=event_content(event),
                raw_event=_json_dumps(event),
            )
            db.add(record)
            await db.commit()
            await db.refresh(record)
            return {"success": True, "event": record.to_dict()}
    except Exception as exc:
        logger.warning("保存分析事件失败: run=%s index=%s error=%s", run_id, event_index, exc)
        return {"success": False, "error": str(exc)}


async def save_analysis_artifact(
    run_id: int,
    title: str,
    content: str,
    artifact_type: str = "markdown",
) -> dict:
    """保存分析最终产物。"""
    try:
        async with async_session_factory() as db:
            artifact = AnalysisArtifact(
                run_id=run_id,
                artifact_type=artifact_type,
                title=_trim_title(title, "分析产物"),
                content=content,
                content_hash=hashlib.sha256(content.encode("utf-8")).hexdigest(),
            )
            db.add(artifact)
            await db.commit()
            await db.refresh(artifact)
            return {"success": True, "artifact": artifact.to_dict()}
    except Exception as exc:
        logger.warning("保存分析产物失败: run=%s type=%s error=%s", run_id, artifact_type, exc)
        return {"success": False, "error": str(exc)}


async def finish_analysis_run(run_id: int, status: str, error_message: Optional[str] = None) -> dict:
    """更新分析任务结束状态。"""
    try:
        async with async_session_factory() as db:
            run = await db.get(AnalysisRun, run_id)
            if run is None:
                return {"success": False, "error": "分析任务不存在"}
            run.status = status
            run.error_message = error_message
            run.finished_at = func.now()
            await db.commit()
            await db.refresh(run)
            return {"success": True, "run": run.to_dict()}
    except Exception as exc:
        logger.warning("更新分析任务失败: run=%s status=%s error=%s", run_id, status, exc)
        return {"success": False, "error": str(exc)}
