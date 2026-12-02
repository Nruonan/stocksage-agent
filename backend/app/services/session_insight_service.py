"""
会话洞察与投资记忆服务。

使用规则提取并写入 session_insights 表，保留来源 ID，供聊天上下文和偏好页读取。
重建按「上次已记录来源的最新 ID」做增量，不再每轮全量重扫最近 80 条消息与历史。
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
from app.models.session_insight import SessionInsight, _loads_list


_STOCK_RE = re.compile(r"(?<!\d)(?:[036]\d{5})(?!\d)")
# 多市场标的在库内以 storage_code 形式出现（见 services/market_code.py：hk00700 / usAAPL），
# 只认这种带市场前缀的规范写法。不猜裸字母 ticker —— 会和 ROE / PE / AI 等主题词直接冲突。
_PREFIXED_CODE_RE = re.compile(r"(?<![A-Za-z0-9])(?:hk\d{1,5}|us[A-Z][A-Z0-9.\-]{0,9})(?![A-Za-z0-9])")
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

_CONV_SOURCE_PREFIX = "conversation_message"
_HIST_SOURCE_PREFIX = "analysis_history"
_MAX_SOURCE_IDS = 160


def _trim(text: str, limit: int = 180) -> str:
    raw = re.sub(r"\s+", " ", text or "").strip()
    if len(raw) <= limit:
        return raw
    return raw[:limit] + "..."


def _extract_stock_codes(texts: list[str]) -> list[str]:
    counter: Counter[str] = Counter()
    for text in texts:
        raw = text or ""
        counter.update(_STOCK_RE.findall(raw))
        counter.update(_PREFIXED_CODE_RE.findall(raw))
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


def _source_watermarks(source_ids: list[str]) -> tuple[int, int]:
    """从上次记录的来源 ID 取增量水位：(已处理的最新会话消息 id, 最新分析历史 id)。"""
    conv_id = 0
    hist_id = 0
    for item in source_ids or []:
        prefix, _, raw = str(item).partition(":")
        if not raw.isdigit():
            continue
        if prefix == _CONV_SOURCE_PREFIX:
            conv_id = max(conv_id, int(raw))
        elif prefix == _HIST_SOURCE_PREFIX:
            hist_id = max(hist_id, int(raw))
    return conv_id, hist_id


def _merge_items(new_items: list[str], old_items: list[str], cap: int) -> list[str]:
    """新发现优先、旧值兜底，去重后限长。"""
    merged: list[str] = []
    seen: set[str] = set()
    for item in [*(new_items or []), *(old_items or [])]:
        text = str(item or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        merged.append(text)
        if len(merged) >= cap:
            break
    return merged


def _build_summary(stock_codes: list[str], themes: list[str], risk_profile: str) -> str:
    parts = []
    if stock_codes:
        parts.append(f"关注标的: {', '.join(stock_codes[:6])}")
    if themes:
        parts.append(f"关注主题: {', '.join(themes[:6])}")
    if risk_profile != "unknown":
        parts.append(f"风险偏好线索: {risk_profile}")
    return "；".join(parts) if parts else "暂无足够会话材料形成稳定洞察"


async def rebuild_user_insights(user_id: str = "default", *, limit: int = 80) -> dict:
    """按水位增量重建用户洞察。

    只处理 id 大于上次已记录来源的最新记录，成本与新增消息数成正比；
    旧的关注标的 / 主题 / 待跟踪问题按「新发现优先」合并保留，粒度不会因增量而丢失。
    """
    clean_user = (user_id or "default").strip() or "default"

    async with async_session_factory() as db:
        existing = (
            await db.execute(select(SessionInsight).where(SessionInsight.user_id == clean_user))
        ).scalar_one_or_none()

    old_sources = _loads_list(existing.source_ids) if existing is not None else []
    conv_mark, hist_mark = _source_watermarks(old_sources)

    async with async_session_factory() as db:
        message_stmt = (
            select(ConversationMessage)
            .where(
                ConversationMessage.user_id == clean_user,
                ConversationMessage.id > conv_mark,
            )
            .order_by(ConversationMessage.id.asc())
            .limit(limit)
        )
        history_stmt = (
            select(AnalysisHistory)
            .where(
                AnalysisHistory.user_id == clean_user,
                AnalysisHistory.id > hist_mark,
            )
            .order_by(AnalysisHistory.id.asc())
            .limit(limit)
        )
        messages = list((await db.execute(message_stmt)).scalars().all())
        histories = list((await db.execute(history_stmt)).scalars().all())

    if existing is not None and not messages and not histories:
        return {"success": True, "insight": existing.to_dict(), "skipped": True}

    texts: list[str] = []
    new_sources: list[str] = []
    for msg in messages:
        texts.append(msg.content or "")
        new_sources.append(_source_id(_CONV_SOURCE_PREFIX, msg.id))
    for item in histories:
        texts.append(" ".join(filter(None, [item.title, item.stock_code, item.stock_name, item.content])))
        new_sources.append(_source_id(_HIST_SOURCE_PREFIX, item.id))

    new_risk = _infer_risk_profile(texts)
    stock_codes = _merge_items(
        _extract_stock_codes(texts),
        _loads_list(existing.focus_stocks) if existing is not None else [],
        12,
    )
    themes = _merge_items(
        _extract_themes(texts),
        _loads_list(existing.themes) if existing is not None else [],
        12,
    )
    questions = _merge_items(
        _extract_questions(texts),
        _loads_list(existing.follow_up_questions) if existing is not None else [],
        8,
    )
    # 本轮材料没有风险线索时沿用旧判断，避免一次「无信号」把已有画像清空
    risk_profile = new_risk
    if risk_profile == "unknown" and existing is not None:
        risk_profile = existing.risk_profile_signal or "unknown"
    sources = _merge_items(new_sources, old_sources, _MAX_SOURCE_IDS)

    async with async_session_factory() as db:
        record = await db.get(SessionInsight, existing.id) if existing is not None else None
        if record is None:
            record = SessionInsight(user_id=clean_user)
            db.add(record)

        record.summary = _build_summary(stock_codes, themes, risk_profile)
        record.focus_stocks = SessionInsight.dumps_list(stock_codes)
        record.themes = SessionInsight.dumps_list(themes)
        record.risk_profile_signal = risk_profile
        record.follow_up_questions = SessionInsight.dumps_list(questions)
        record.source_ids = SessionInsight.dumps_list(sources)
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
