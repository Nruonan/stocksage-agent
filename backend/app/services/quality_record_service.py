"""数据质量记录与聚合查询服务。"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import desc, select

from app.config import settings
from app.models.database import async_session_factory
from app.models.quality import QualityCheckResult


logger = logging.getLogger(__name__)
_quality_record_event_loop: asyncio.AbstractEventLoop | None = None


def set_quality_record_event_loop(loop: asyncio.AbstractEventLoop | None) -> None:
    """注册后端主事件循环，供同步服务安全调度异步质量记录写库。"""
    global _quality_record_event_loop
    _quality_record_event_loop = loop


def _get_quality_record_event_loop() -> asyncio.AbstractEventLoop | None:
    if _quality_record_event_loop is None:
        return None
    if _quality_record_event_loop.is_closed() or not _quality_record_event_loop.is_running():
        return None
    return _quality_record_event_loop


def _enabled() -> bool:
    return str(getattr(settings, "QUALITY_RECORD_ENABLED", True)).lower() not in {"0", "false", "no"}


def _json_dumps(value: Any) -> str:
    return json.dumps(value if value is not None else [], ensure_ascii=False, default=str)


def _json_loads(value: Any, fallback: Any) -> Any:
    if value is None or value == "":
        return fallback
    try:
        return json.loads(value)
    except Exception:
        return fallback


def _clean_stock_code(stock_code: str | None, identifier: str | None = None) -> str | None:
    raw = (stock_code or identifier or "").strip().upper()
    if 4 <= len(raw) <= 16 and any(ch.isdigit() for ch in raw):
        return raw
    return None


def _normalize_record(record: QualityCheckResult) -> dict:
    data = record.to_dict()
    data["warnings"] = _json_loads(data.get("warnings"), [])
    data["missing_fields"] = _json_loads(data.get("missing_fields"), [])
    data["issue_codes"] = _json_loads(data.get("issue_codes"), [])
    data["staleness"] = _json_loads(data.get("staleness"), {})
    data["meta"] = _json_loads(data.get("meta"), {})
    return data


def _run_async(coro):
    target_loop = _get_quality_record_event_loop()
    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None

    if target_loop is not None:
        if current_loop is target_loop:
            coro.close()
            raise RuntimeError("不能在后端主事件循环中同步等待质量记录写库")
        future = asyncio.run_coroutine_threadsafe(coro, target_loop)
        return future.result()

    if current_loop is None:
        return asyncio.run(coro)

    coro.close()
    raise RuntimeError("未注册质量记录事件循环，不能从异步上下文同步等待数据库操作")


async def record_quality_check(
    quality: dict,
    *,
    stock_code: str | None = None,
    payload_meta: dict | None = None,
) -> dict:
    """保存单条质量检查结果。"""
    if not isinstance(quality, dict):
        raise TypeError("quality must be a dict")
    if not _enabled():
        return {"success": True, "skipped": True, "record": None}

    identifier = str(quality.get("identifier") or "").strip() or None
    record = QualityCheckResult(
        stock_code=_clean_stock_code(stock_code, identifier),
        identifier=identifier,
        data_type=str(quality.get("data_type") or "unknown")[:32],
        source=str(quality.get("source") or "unknown")[:64],
        quality_score=int(quality.get("quality_score") or 0),
        quality_level=str(quality.get("quality_level") or "low")[:16],
        status=str(quality.get("status") or "unusable")[:16],
        action=str(quality.get("action") or "block")[:32],
        severity=str(quality.get("severity") or "high")[:16],
        warnings=_json_dumps(quality.get("warnings") or []),
        missing_fields=_json_dumps(quality.get("missing_fields") or []),
        issue_codes=_json_dumps(quality.get("issue_codes") or []),
        staleness=_json_dumps(quality.get("staleness") or {}),
        meta=_json_dumps(payload_meta or {}),
    )
    async with async_session_factory() as db:
        db.add(record)
        await db.commit()
        await db.refresh(record)
        return {"success": True, "record": _normalize_record(record)}


def record_quality_check_safe(
    quality: dict,
    *,
    stock_code: str | None = None,
    payload_meta: dict | None = None,
) -> dict:
    """同步 safe 写入入口；失败只返回错误，不影响主业务链路。"""
    try:
        return _run_async(record_quality_check(quality, stock_code=stock_code, payload_meta=payload_meta))
    except Exception as exc:
        logger.warning("保存质量检查记录失败: stock=%s error=%s", stock_code, exc)
        return {"success": False, "error": str(exc)}


async def list_quality_issues_async(
    *,
    stock_code: str | None = None,
    data_type: str | None = None,
    source: str | None = None,
    status: str | None = None,
    level: str | None = None,
    days: int = 7,
    limit: int = 50,
) -> dict:
    safe_days = max(1, min(int(days or 7), 365))
    safe_limit = max(1, min(int(limit or 50), 200))
    since = datetime.now() - timedelta(days=safe_days)
    filters = [QualityCheckResult.created_at >= since]

    if stock_code:
        filters.append(QualityCheckResult.stock_code == stock_code.strip().upper())
    if data_type:
        filters.append(QualityCheckResult.data_type == data_type.strip())
    if source:
        filters.append(QualityCheckResult.source == source.strip())
    if status:
        filters.append(QualityCheckResult.status == status.strip())
    else:
        filters.append(QualityCheckResult.status != "usable")
    if level:
        filters.append(QualityCheckResult.quality_level == level.strip())

    async with async_session_factory() as db:
        stmt = (
            select(QualityCheckResult)
            .where(*filters)
            .order_by(desc(QualityCheckResult.created_at))
            .limit(safe_limit)
        )
        result = await db.execute(stmt)
        items = [_normalize_record(item) for item in result.scalars().all()]
        return {"success": True, "items": items, "total": len(items), "days": safe_days}


def list_quality_issues(**kwargs) -> dict:
    try:
        return _run_async(list_quality_issues_async(**kwargs))
    except Exception as exc:
        logger.warning("查询质量问题失败: error=%s", exc)
        return {"success": False, "items": [], "total": 0, "error": str(exc)}


async def list_recent_quality_records_async(*, stock_code: str, limit: int = 20) -> dict:
    safe_limit = max(1, min(int(limit or 20), 100))
    async with async_session_factory() as db:
        stmt = (
            select(QualityCheckResult)
            .where(QualityCheckResult.stock_code == stock_code.strip().upper())
            .order_by(desc(QualityCheckResult.created_at))
            .limit(safe_limit)
        )
        result = await db.execute(stmt)
        items = [_normalize_record(item) for item in result.scalars().all()]
        return {"success": True, "items": items, "total": len(items)}


def list_recent_quality_records(*, stock_code: str, limit: int = 20) -> dict:
    try:
        return _run_async(list_recent_quality_records_async(stock_code=stock_code, limit=limit))
    except Exception as exc:
        logger.warning("查询近期质量记录失败: stock=%s error=%s", stock_code, exc)
        return {"success": False, "items": [], "total": 0, "error": str(exc)}


async def _recent_records_async(
    *,
    stock_code: str | None = None,
    days: int = 7,
    limit: int = 500,
) -> list[dict]:
    safe_days = max(1, min(int(days or 7), 365))
    safe_limit = max(1, min(int(limit or 500), 5000))
    since = datetime.now() - timedelta(days=safe_days)
    filters = [QualityCheckResult.created_at >= since]
    if stock_code:
        filters.append(QualityCheckResult.stock_code == stock_code.strip().upper())

    async with async_session_factory() as db:
        stmt = (
            select(QualityCheckResult)
            .where(*filters)
            .order_by(desc(QualityCheckResult.created_at))
            .limit(safe_limit)
        )
        result = await db.execute(stmt)
        return [_normalize_record(item) for item in result.scalars().all()]


def _record_day(item: dict) -> str:
    raw = item.get("created_at")
    if not raw:
        return datetime.now().date().isoformat()
    try:
        return datetime.fromisoformat(str(raw)).date().isoformat()
    except ValueError:
        return str(raw)[:10]


def _avg_score(items: list[dict]) -> int:
    if not items:
        return 0
    return round(sum(int(item.get("quality_score") or 0) for item in items) / len(items))


def _worst_status(items: list[dict]) -> str:
    rank = {"usable": 0, "degraded": 1, "unusable": 2}
    worst = "usable"
    for item in items:
        status = str(item.get("status") or "usable")
        if rank.get(status, 0) > rank.get(worst, 0):
            worst = status
    return worst


async def get_stock_quality_trend_async(stock_code: str, *, days: int = 30) -> dict:
    code = (stock_code or "").strip().upper()
    records = await _recent_records_async(stock_code=code, days=days, limit=1000)
    grouped: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for item in records:
        grouped[(_record_day(item), str(item.get("data_type") or "unknown"))].append(item)

    items = []
    for (day, data_type), bucket in sorted(grouped.items(), reverse=True):
        issue_counter: Counter[str] = Counter()
        for record in bucket:
            issue_counter.update(record.get("issue_codes") or [])
        items.append(
            {
                "date": day,
                "data_type": data_type,
                "check_count": len(bucket),
                "average_score": _avg_score(bucket),
                "worst_status": _worst_status(bucket),
                "low_quality_count": sum(1 for item in bucket if item.get("status") != "usable"),
                "top_issue_codes": [
                    {"issue_code": code, "count": count}
                    for code, count in issue_counter.most_common(5)
                ],
            }
        )

    return {"success": True, "stock_code": code, "days": days, "items": items, "total": len(items)}


def get_stock_quality_trend(stock_code: str, *, days: int = 30) -> dict:
    try:
        return _run_async(get_stock_quality_trend_async(stock_code, days=days))
    except Exception as exc:
        logger.warning("查询质量趋势失败: stock=%s error=%s", stock_code, exc)
        return {"success": False, "stock_code": stock_code, "items": [], "total": 0, "error": str(exc)}


async def get_quality_summary_async(*, days: int = 1) -> dict:
    safe_days = max(1, min(int(days or 1), 365))
    records = await _recent_records_async(days=safe_days, limit=5000)
    status_counts: Counter[str] = Counter(str(item.get("status") or "usable") for item in records)
    data_type_counts: Counter[str] = Counter(str(item.get("data_type") or "unknown") for item in records)
    issue_counts: Counter[str] = Counter()
    fallback_count = 0
    for item in records:
        issue_codes = item.get("issue_codes") or []
        issue_counts.update(issue_codes)
        if item.get("action") == "fallback" or "QUOTA_EXHAUSTED_FALLBACK" in issue_codes:
            fallback_count += 1

    return {
        "success": True,
        "days": safe_days,
        "check_count": len(records),
        "low_quality_count": sum(1 for item in records if item.get("status") != "usable"),
        "status_counts": dict(status_counts),
        "data_type_counts": dict(data_type_counts),
        "fallback_count": fallback_count,
        "average_score": _avg_score(records),
        "most_common_issues": [
            {"issue_code": code, "count": count}
            for code, count in issue_counts.most_common(10)
        ],
        "failed_data_types": [
            {"data_type": data_type, "count": count}
            for data_type, count in data_type_counts.most_common(10)
        ],
    }


def get_quality_summary(*, days: int = 1) -> dict:
    try:
        return _run_async(get_quality_summary_async(days=days))
    except Exception as exc:
        logger.warning("查询质量摘要失败: error=%s", exc)
        return {"success": False, "error": str(exc)}


def build_quality_prompt_context(stock_code: str, *, limit: int = 8) -> str:
    records = list_recent_quality_records(stock_code=stock_code, limit=limit).get("items", [])
    if not records:
        return ""

    lines = ["数据质量摘要："]
    for item in records[:limit]:
        warnings = item.get("warnings") or []
        issue_codes = item.get("issue_codes") or []
        detail = warnings[:2] if warnings else issue_codes[:3]
        suffix = f", warnings=[{'；'.join(detail)}]" if detail else ""
        lines.append(
            f"- {item.get('data_type')}: {item.get('status')}, "
            f"score={item.get('quality_score')}, action={item.get('action')}{suffix}"
        )

    lines.extend(
        [
            "",
            "质量约束：",
            "- 不得把 unusable 数据作为事实依据。",
            "- 对 degraded 数据必须说明局限性。",
            "- 若资讯、行情或财务为空，只能说明未取得有效数据，不能反向推断没有风险。",
        ]
    )
    return "\n".join(lines)


def _alert_from_record(item: dict) -> dict | None:
    issue_codes = set(item.get("issue_codes") or [])
    score = int(item.get("quality_score") or 0)
    status = str(item.get("status") or "")
    alert_type = ""
    title = ""

    if "NEWS_ITEMS_EMPTY" in issue_codes:
        alert_type = "news_empty"
        title = "资讯为空"
    elif "QUOTA_EXHAUSTED_FALLBACK" in issue_codes:
        alert_type = "quota_fallback"
        title = "额度耗尽并使用降级缓存"
    elif "CACHE_STALE" in issue_codes:
        alert_type = "cache_stale"
        title = "缓存已过期"
    elif status == "unusable":
        alert_type = "data_unusable"
        title = "数据不可用"
    elif score < 60:
        alert_type = "low_score"
        title = "质量分过低"

    if not alert_type:
        return None

    warnings = item.get("warnings") or []
    message = "；".join(warnings[:2]) if warnings else title
    return {
        "alert_type": alert_type,
        "title": title,
        "message": message,
        "stock_code": item.get("stock_code"),
        "data_type": item.get("data_type"),
        "source": item.get("source"),
        "status": item.get("status"),
        "action": item.get("action"),
        "severity": item.get("severity") or ("high" if status == "unusable" else "medium"),
        "quality_score": item.get("quality_score"),
        "issue_codes": item.get("issue_codes") or [],
        "created_at": item.get("created_at"),
    }


async def list_quality_alerts_async(
    *,
    stock_codes: list[str] | None = None,
    days: int = 7,
    limit: int = 100,
) -> dict:
    safe_days = max(1, min(int(days or 7), 365))
    safe_limit = max(1, min(int(limit or 100), 500))
    codes = {
        str(code).strip().upper()
        for code in (stock_codes or [])
        if str(code).strip()
    }
    records = await _recent_records_async(days=safe_days, limit=max(safe_limit * 5, 500))
    alerts = []
    seen: set[tuple[str, str, str]] = set()
    for item in records:
        stock_code = str(item.get("stock_code") or "").upper()
        if codes and stock_code not in codes:
            continue
        alert = _alert_from_record(item)
        if alert is None:
            continue
        key = (
            str(alert.get("stock_code") or ""),
            str(alert.get("data_type") or ""),
            str(alert.get("alert_type") or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        alerts.append(alert)
        if len(alerts) >= safe_limit:
            break

    return {"success": True, "items": alerts, "total": len(alerts), "days": safe_days}


def list_quality_alerts(
    *,
    stock_codes: list[str] | None = None,
    days: int = 7,
    limit: int = 100,
) -> dict:
    try:
        return _run_async(list_quality_alerts_async(stock_codes=stock_codes, days=days, limit=limit))
    except Exception as exc:
        logger.warning("查询质量告警失败: error=%s", exc)
        return {"success": False, "items": [], "total": 0, "error": str(exc)}
