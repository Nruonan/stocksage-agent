"""
统一历史全文检索服务。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import or_, select

from app.models.analysis_run import AnalysisArtifact, AnalysisRun
from app.models.conversation import ConversationMessage, ConversationSession
from app.models.database import async_session_factory
from app.models.history_models import AnalysisHistory
from app.services.stock_file_cache import get_stock_file_cache


MAX_QUERY_LEN = 80
MAX_LIMIT = 50
SNIPPET_RADIUS = 80


def _normalize_query(query: str) -> str:
    return (query or "").strip()[:MAX_QUERY_LEN]


def _snippet(text: str, keyword: str, radius: int = SNIPPET_RADIUS) -> str:
    raw = text or ""
    if not raw:
        return ""
    low = raw.lower()
    idx = low.find(keyword.lower())
    if idx < 0:
        return raw[: radius * 2].strip()
    start = max(0, idx - radius)
    end = min(len(raw), idx + len(keyword) + radius)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(raw) else ""
    return f"{prefix}{raw[start:end].strip()}{suffix}"


def _parse_date(value: str | None, *, end_of_day: bool = False) -> datetime | None:
    if not value:
        return None
    suffix = "T23:59:59" if end_of_day else "T00:00:00"
    try:
        parsed = datetime.fromisoformat(value)
        if end_of_day and len(value.strip()) == 10:
            return parsed.replace(hour=23, minute=59, second=59)
        return parsed
    except ValueError:
        try:
            return datetime.fromisoformat(f"{value}{suffix}")
        except ValueError:
            return None


def _match_field(title: str, content: str, stock_code: str | None, analysis_type: str | None, keyword: str) -> str:
    low = keyword.lower()
    for field, value in (
        ("title", title),
        ("content", content),
        ("stock_code", stock_code or ""),
        ("type", analysis_type or ""),
    ):
        if low in str(value or "").lower():
            return field
    return "content"


def _record_result(
    *,
    source_type: str,
    source_id: str,
    title: str,
    content: str,
    keyword: str,
    created_at: Any = None,
    stock_code: str | None = None,
    analysis_type: str | None = None,
    extra: dict | None = None,
) -> dict:
    matched_field = _match_field(title, content, stock_code, analysis_type, keyword)
    snippet = _snippet(content or title or "", keyword)
    return {
        "source_type": source_type,
        "source_id": source_id,
        "title": title or source_id,
        "snippet": snippet,
        "matched_field": matched_field,
        "highlights": [{"field": matched_field, "snippet": snippet}],
        "created_at": created_at.isoformat() if hasattr(created_at, "isoformat") else created_at,
        "stock_code": stock_code,
        "analysis_type": analysis_type,
        "extra": extra or {},
    }


async def search_all(
    query: str,
    *,
    user_id: str = "default",
    stock_code: Optional[str] = None,
    analysis_type: Optional[str] = None,
    source: str = "all",
    limit: int = 20,
    page: int = 1,
    page_size: int = 20,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> dict:
    """搜索 analysis_history、conversation_messages、analysis_artifacts 和文件缓存。"""
    keyword = _normalize_query(query)
    if not keyword:
        return {"success": False, "error": "请输入搜索关键词", "items": [], "total": 0}

    safe_limit = max(1, min(int(limit or 20), MAX_LIMIT))
    safe_page = max(1, int(page or 1))
    safe_page_size = max(1, min(int(page_size or safe_limit), safe_limit))
    source_filter = (source or "all").strip().lower()
    start_dt = _parse_date(date_from)
    end_dt = _parse_date(date_to, end_of_day=True)
    items: list[dict] = []

    if source_filter in {"all", "history"}:
        items.extend(
            await _search_history(
                keyword,
                user_id=user_id,
                stock_code=stock_code,
                analysis_type=analysis_type,
                limit=safe_limit,
                start_dt=start_dt,
                end_dt=end_dt,
            )
        )

    if source_filter in {"all", "history", "conversation", "session", "chat"}:
        items.extend(
            await _search_conversation_sessions(
                keyword,
                user_id=user_id,
                stock_code=stock_code,
                analysis_type=analysis_type,
                limit=safe_limit,
                start_dt=start_dt,
                end_dt=end_dt,
            )
        )

    if source_filter in {"all", "artifact", "artifacts"}:
        items.extend(
            await _search_artifacts(
                keyword,
                user_id=user_id,
                stock_code=stock_code,
                analysis_type=analysis_type,
                limit=safe_limit,
                start_dt=start_dt,
                end_dt=end_dt,
            )
        )

    if source_filter in {"all", "cache"}:
        items.extend(
            _search_cache(
                keyword,
                stock_code=stock_code,
                data_type=analysis_type,
                limit=safe_limit,
                start_dt=start_dt,
                end_dt=end_dt,
            )
        )

    items.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    total = len(items)
    page_start = (safe_page - 1) * safe_page_size
    page_end = page_start + safe_page_size
    return {
        "success": True,
        "query": keyword,
        "items": items[page_start:page_end],
        "total": total,
        "limit": safe_limit,
        "page": safe_page,
        "page_size": safe_page_size,
        "total_pages": (total + safe_page_size - 1) // safe_page_size if safe_page_size else 0,
        "sources": ["history", "conversation", "artifact", "cache"] if source_filter == "all" else [source_filter],
    }


async def _search_history(
    keyword: str,
    *,
    user_id: str,
    stock_code: Optional[str],
    analysis_type: Optional[str],
    limit: int,
    start_dt: datetime | None,
    end_dt: datetime | None,
) -> list[dict]:
    like = f"%{keyword}%"
    conditions = [
        AnalysisHistory.user_id == user_id,
        or_(
            AnalysisHistory.title.ilike(like),
            AnalysisHistory.content.ilike(like),
            AnalysisHistory.stock_code.ilike(like),
            AnalysisHistory.type.ilike(like),
        ),
    ]
    if stock_code:
        conditions.append(AnalysisHistory.stock_code == stock_code)
    if analysis_type == "chat":
        return []
    if analysis_type and analysis_type not in {"quote", "financial", "profile", "holders", "sentiment", "news"}:
        conditions.append(AnalysisHistory.type == analysis_type)
    else:
        conditions.append(AnalysisHistory.type != "chat")
    if start_dt is not None:
        conditions.append(AnalysisHistory.created_at >= start_dt)
    if end_dt is not None:
        conditions.append(AnalysisHistory.created_at <= end_dt)

    async with async_session_factory() as db:
        stmt = select(AnalysisHistory).where(*conditions).order_by(AnalysisHistory.created_at.desc()).limit(limit)
        result = await db.execute(stmt)
        return [
            _record_result(
                source_type="history",
                source_id=str(row.id),
                title=row.title or row.type,
                content=row.content or "",
                keyword=keyword,
                created_at=row.created_at,
                stock_code=row.stock_code,
                analysis_type=row.type,
            )
            for row in result.scalars().all()
        ]


async def _search_conversation_sessions(
    keyword: str,
    *,
    user_id: str,
    stock_code: Optional[str],
    analysis_type: Optional[str],
    limit: int,
    start_dt: datetime | None,
    end_dt: datetime | None,
) -> list[dict]:
    """按 session 聚合聊天命中，避免一问一答拆成多条搜索结果。"""
    if analysis_type and analysis_type != "chat":
        return []

    like = f"%{keyword}%"
    conditions = [
        ConversationMessage.user_id == user_id,
        ConversationSession.user_id == user_id,
        or_(
            ConversationMessage.content.ilike(like),
            ConversationMessage.stock_code.ilike(like),
            ConversationMessage.stock_name.ilike(like),
            ConversationSession.title.ilike(like),
            ConversationSession.stock_code.ilike(like),
            ConversationSession.stock_name.ilike(like),
        ),
    ]
    if stock_code:
        conditions.append(or_(ConversationMessage.stock_code == stock_code, ConversationSession.stock_code == stock_code))
    if start_dt is not None:
        conditions.append(ConversationMessage.created_at >= start_dt)
    if end_dt is not None:
        conditions.append(ConversationMessage.created_at <= end_dt)

    async with async_session_factory() as db:
        stmt = (
            select(ConversationSession, ConversationMessage)
            .join(ConversationMessage, ConversationMessage.session_id == ConversationSession.id)
            .where(*conditions)
            .order_by(ConversationMessage.created_at.desc())
            .limit(limit * 8)
        )
        result = await db.execute(stmt)
        grouped: dict[int, dict] = {}
        for session, message in result.all():
            if session.id is None:
                continue
            box = grouped.setdefault(
                session.id,
                {
                    "session": session,
                    "messages": [],
                    "latest": message.created_at,
                },
            )
            box["messages"].append(message)
            if message.created_at and (box["latest"] is None or message.created_at > box["latest"]):
                box["latest"] = message.created_at

        items: list[dict] = []
        for session_id, box in grouped.items():
            session = box["session"]
            messages = box["messages"]
            snippets = []
            for msg in messages[:3]:
                role = "用户" if msg.role == "user" else "助手" if msg.role == "assistant" else msg.role
                snippets.append(f"{role}: {_snippet(msg.content or '', keyword, radius=60)}")
            content = "\n".join(snippets) or session.title
            items.append(
                _record_result(
                    source_type="conversation_session",
                    source_id=str(session_id),
                    title=session.title or "AI 对话",
                    content=content,
                    keyword=keyword,
                    created_at=box["latest"] or session.updated_at or session.created_at,
                    stock_code=session.stock_code,
                    analysis_type="chat",
                    extra={
                        "session_id": session_id,
                        "stock_name": session.stock_name,
                        "matched_message_count": len(messages),
                    },
                )
            )

        items.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
        return items[:limit]


async def get_conversation_session_detail(session_id: int, *, user_id: str) -> dict:
    """读取同一 user_id + session_id 下的完整会话消息。"""
    async with async_session_factory() as db:
        session_result = await db.execute(
            select(ConversationSession).where(
                ConversationSession.id == session_id,
                ConversationSession.user_id == user_id,
            )
        )
        session = session_result.scalar_one_or_none()
        if session is None:
            return {"success": False, "error": "会话不存在"}

        message_result = await db.execute(
            select(ConversationMessage)
            .where(
                ConversationMessage.session_id == session_id,
                ConversationMessage.user_id == user_id,
            )
            .order_by(ConversationMessage.created_at.asc())
        )
        messages = [msg.to_dict() for msg in message_result.scalars().all()]
        content_parts = []
        for msg in messages:
            role = "用户" if msg["role"] == "user" else "助手" if msg["role"] == "assistant" else msg["role"]
            created = msg.get("created_at") or ""
            content_parts.append(f"## {role} {created}\n{msg.get('content') or ''}")

        return {
            "success": True,
            "session": session.to_dict(),
            "messages": messages,
            "content": "\n\n".join(content_parts),
        }


async def _search_artifacts(
    keyword: str,
    *,
    user_id: str,
    stock_code: Optional[str],
    analysis_type: Optional[str],
    limit: int,
    start_dt: datetime | None,
    end_dt: datetime | None,
) -> list[dict]:
    like = f"%{keyword}%"
    conditions = [
        AnalysisRun.user_id == user_id,
        or_(
            AnalysisArtifact.title.ilike(like),
            AnalysisArtifact.content.ilike(like),
            AnalysisRun.title.ilike(like),
            AnalysisRun.stock_code.ilike(like),
            AnalysisRun.analysis_type.ilike(like),
        ),
    ]
    if stock_code:
        conditions.append(AnalysisRun.stock_code == stock_code)
    if analysis_type and analysis_type not in {"quote", "financial", "profile", "holders", "sentiment", "news"}:
        conditions.append(AnalysisRun.analysis_type == analysis_type)
    if start_dt is not None:
        conditions.append(AnalysisArtifact.created_at >= start_dt)
    if end_dt is not None:
        conditions.append(AnalysisArtifact.created_at <= end_dt)

    async with async_session_factory() as db:
        stmt = (
            select(AnalysisArtifact, AnalysisRun)
            .join(AnalysisRun, AnalysisArtifact.run_id == AnalysisRun.id)
            .where(*conditions)
            .order_by(AnalysisArtifact.created_at.desc())
            .limit(limit)
        )
        result = await db.execute(stmt)
        return [
            _record_result(
                source_type="artifact",
                source_id=str(artifact.id),
                title=artifact.title or run.title,
                content=artifact.content or "",
                keyword=keyword,
                created_at=artifact.created_at,
                stock_code=run.stock_code,
                analysis_type=run.analysis_type,
                extra={"run_id": run.id, "artifact_type": artifact.artifact_type},
            )
            for artifact, run in result.all()
        ]


def _within_date(value: Any, start_dt: datetime | None, end_dt: datetime | None) -> bool:
    if start_dt is None and end_dt is None:
        return True
    parsed = _parse_date(str(value or ""))
    if parsed is None:
        return False
    if start_dt is not None and parsed < start_dt:
        return False
    if end_dt is not None and parsed > end_dt:
        return False
    return True


def _search_cache(
    keyword: str,
    *,
    stock_code: Optional[str],
    data_type: Optional[str],
    limit: int,
    start_dt: datetime | None,
    end_dt: datetime | None,
) -> list[dict]:
    fc = get_stock_file_cache()
    cache_type = data_type if data_type in {"quote", "financial", "profile", "holders", "sentiment", "news"} else None
    raw_results = fc.grep_search(keyword, cache_type)
    items = []
    for item in raw_results:
        if stock_code and item.get("stock_code") != stock_code:
            continue
        if not _within_date(item.get("cached_at"), start_dt, end_dt):
            continue
        lines = item.get("matched_lines") or []
        content = "\n".join(str(line) for line in lines)
        items.append(
            _record_result(
                source_type="cache",
                source_id=f"{item.get('stock_code')}:{item.get('data_type')}",
                title=f"{item.get('stock_code')} {item.get('data_type')} 缓存",
                content=content,
                keyword=keyword,
                created_at=item.get("cached_at") or datetime.min.isoformat(),
                stock_code=item.get("stock_code"),
                analysis_type=item.get("data_type"),
                extra={
                    "file_path": item.get("file_path"),
                    "match_count": item.get("match_count"),
                    "matched_lines": lines[:5],
                },
            )
        )
        if len(items) >= limit:
            break
    return items
