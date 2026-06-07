"""
会话洞察与投资记忆服务。

使用规则提取并写入 session_insights 表，保留来源 ID，供聊天上下文和偏好页读取。
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from typing import Any

from sqlalchemy import select

from app.models.conversation import ConversationMessage
from app.models.database import async_session_factory
from app.models.history_models import AnalysisHistory
from app.models.session_insight import SessionInsight


_STOCK_RE = re.compile(r"(?<!\d)(?:[036]\d{5})(?!\d)")
_QUESTION_RE = re.compile(r"([^。！？!?]*[？?])")
_THEME_KEYWORDS = (
    "分红",
    "估值",
    "成长",
    "回撤",
    "风险",
    "财报",
    "现金流",
    "ROE",
    "PE",
    "PB",
    "AI",
    "新能源",
    "半导体",
    "白酒",
    "银行",
)
_RISK_SIGNALS = {
    "conservative": ("保守", "低风险", "稳健", "分红", "回撤"),
    "aggressive": ("激进", "高风险", "短线", "追涨", "高弹性"),
    "moderate": ("均衡", "中长期", "性价比", "估值"),
}


def _trim(text: str, limit: int = 180) -> str:
    raw = re.sub(r"\s+", " ", text or "").strip()
    if len(raw) <= limit:
        return raw
    return raw[:limit] + "..."


def _extract_stock_codes(texts: list[str]) -> list[str]:
    counter: Counter[str] = Counter()
    for text in texts:
        counter.update(_STOCK_RE.findall(text or ""))
    return [code for code, _ in counter.most_common(12)]


def _extract_themes(texts: list[str]) -> list[str]:
    counter: Counter[str] = Counter()
    joined = "\n".join(texts)
    for kw in _THEME_KEYWORDS:
        if kw.lower() in joined.lower():
            counter[kw] += joined.lower().count(kw.lower())
    return [kw for kw, _ in counter.most_common(12)]


def _extract_questions(texts: list[str]) -> list[str]:
    questions: list[str] = []
    seen: set[str] = set()
    for text in texts:
        for match in _QUESTION_RE.findall(text or ""):
            q = _trim(match, 120)
            if q and q not in seen:
                seen.add(q)
                questions.append(q)
            if len(questions) >= 8:
                return questions
    return questions


def _infer_risk_profile(texts: list[str]) -> str:
    joined = "\n".join(texts)
    scores: Counter[str] = Counter()
    for label, keywords in _RISK_SIGNALS.items():
        for kw in keywords:
            if kw in joined:
                scores[label] += joined.count(kw)
    if not scores:
        return "unknown"
    return scores.most_common(1)[0][0]


def _source_id(prefix: str, value: Any) -> str:
    return f"{prefix}:{value}"


async def rebuild_user_insights(user_id: str = "default", *, limit: int = 80) -> dict:
    """从最近会话消息与历史分析重建用户洞察。"""
    clean_user = (user_id or "default").strip() or "default"
    async with async_session_factory() as db:
        message_stmt = (
            select(ConversationMessage)
            .where(ConversationMessage.user_id == clean_user)
            .order_by(ConversationMessage.created_at.desc())
            .limit(limit)
        )
        history_stmt = (
            select(AnalysisHistory)
            .where(AnalysisHistory.user_id == clean_user)
            .order_by(AnalysisHistory.created_at.desc())
            .limit(limit)
        )
        messages = list((await db.execute(message_stmt)).scalars().all())
        histories = list((await db.execute(history_stmt)).scalars().all())

    texts: list[str] = []
    sources: list[str] = []
    for msg in messages:
        texts.append(msg.content or "")
        sources.append(_source_id("conversation_message", msg.id))
    for item in histories:
        texts.append(" ".join(filter(None, [item.title, item.stock_code, item.stock_name, item.content])))
        sources.append(_source_id("analysis_history", item.id))

    stock_codes = _extract_stock_codes(texts)
    themes = _extract_themes(texts)
    questions = _extract_questions(texts)
    risk_profile = _infer_risk_profile(texts)
    summary_parts = []
    if stock_codes:
        summary_parts.append(f"关注标的: {', '.join(stock_codes[:6])}")
    if themes:
        summary_parts.append(f"关注主题: {', '.join(themes[:6])}")
    if risk_profile != "unknown":
        summary_parts.append(f"风险偏好线索: {risk_profile}")

    summary = "；".join(summary_parts) if summary_parts else "暂无足够会话材料形成稳定洞察"

    async with async_session_factory() as db:
        result = await db.execute(select(SessionInsight).where(SessionInsight.user_id == clean_user))
        record = result.scalar_one_or_none()
        if record is None:
            record = SessionInsight(user_id=clean_user)
            db.add(record)

        record.summary = summary
        record.focus_stocks = SessionInsight.dumps_list(stock_codes)
        record.themes = SessionInsight.dumps_list(themes)
        record.risk_profile_signal = risk_profile
        record.follow_up_questions = SessionInsight.dumps_list(questions)
        record.source_ids = SessionInsight.dumps_list(sources[:160])
        record.updated_at = datetime.now()
        await db.commit()
        await db.refresh(record)
        return {"success": True, "insight": record.to_dict()}


async def get_user_insights(user_id: str = "default") -> dict:
    clean_user = (user_id or "default").strip() or "default"
    async with async_session_factory() as db:
        result = await db.execute(select(SessionInsight).where(SessionInsight.user_id == clean_user))
        record = result.scalar_one_or_none()
        return {"success": True, "insight": record.to_dict() if record else None}


async def clear_user_insights(user_id: str = "default") -> dict:
    clean_user = (user_id or "default").strip() or "default"
    async with async_session_factory() as db:
        result = await db.execute(select(SessionInsight).where(SessionInsight.user_id == clean_user))
        record = result.scalar_one_or_none()
        existed = record is not None
        if record is not None:
            await db.delete(record)
            await db.commit()
    return {"success": True, "cleared": existed}


def build_context_text(user_id: str = "default", *, max_chars: int = 1000) -> str:
    try:
        from app.services import history_service

        result = history_service.run_async_history_call(get_user_insights(user_id))
    except Exception:
        result = {"success": False, "insight": None}
    insight = (result.get("insight") or {})
    if not insight:
        return ""
    lines = [
        "以下是系统从历史会话中提取的长期投资记忆，请作为个性化上下文参考，不要当作事实证据：",
        f"- 摘要: {insight.get('summary') or '暂无'}",
    ]
    if insight.get("focus_stocks"):
        lines.append(f"- 关注标的: {', '.join(insight['focus_stocks'][:8])}")
    if insight.get("themes"):
        lines.append(f"- 关注主题: {', '.join(insight['themes'][:8])}")
    if insight.get("follow_up_questions"):
        lines.append(f"- 待跟踪问题: {'；'.join(insight['follow_up_questions'][:3])}")
    lines.append(f"- 更新时间: {insight.get('updated_at') or '未知'}")
    text = "\n".join(lines)
    return text[:max_chars]
